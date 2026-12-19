"""Start and diagnose candidates before independent examination; never release."""
import ast
import json
import logging
import re
import tempfile
from pathlib import Path

import httpx

from delivery_harness.infrastructure.mcp_probe import transport_diagnostics, probe_candidate

from delivery_harness.agents.builder_context import generate_batch
from delivery_harness.agents.builder import BUILDER_PROMPT, BuildTaskExhausted
from delivery_harness.infrastructure.build_checkpoint import atomic_json, digest
from delivery_harness.infrastructure.sandbox import Workspace
from delivery_harness.models.product import FileOperation

logger = logging.getLogger(__name__)


class StartupRejected(RuntimeError):
    pass


def import_diagnostics(files):
    """Advisory static checks; Python's actual import/startup is authoritative."""
    modules = {p[:-3].replace("/", "."): ast.parse(s, filename=p)
               for p, s in files.items() if p.startswith("app/") and p.endswith(".py")}
    findings = []
    for module, tree in modules.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level or node.module not in modules:
                continue
            target = modules[node.module]
            # Only report clear missing names for ordinary statically defined modules.
            names = set()
            for item in target.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(item.name)
                elif isinstance(item, (ast.Import, ast.ImportFrom)):
                    names.update(a.asname or a.name.split(".")[0] for a in item.names)
                elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    names.update(t.id for t in targets if isinstance(t, ast.Name))
            for alias in node.names:
                if alias.name != "*" and alias.name not in names:
                    findings.append(f"{module}: line {node.lineno}: {node.module} may not export {alias.name}")
    return findings[:20]


def changes(before, after):
    return [FileOperation(operation="write", path=p, content=s)
            for p, s in after.items() if before.get(p) != s]


async def smoke(backend, mold, files):
    """Start the exact source snapshot with dummy credentials and fresh state."""
    for p, s in files.items():
        if p.endswith(".py"):
            try:
                compile(s, p, "exec")
            except SyntaxError as exc:
                return f"SyntaxError: {p}:{exc.lineno}: {exc.msg}"
    transport_error = transport_diagnostics(files)
    if transport_error:
        return transport_error
    advisory = import_diagnostics(files)
    with tempfile.TemporaryDirectory(prefix="builder-preflight-") as tmp:
        root = Path(tmp)
        workspace = Workspace(root / "source")
        workspace.root.mkdir()
        workspace.apply(changes({}, files), allowed_paths=set(files))
        artifact = await backend.build(
            source=workspace.root, product_id=mold.product_id,
            version=mold.version, commit_sha="preflight-" + digest(files),
        )
        instance = None
        try:
            if await probe_candidate(artifact, mold, root / "mcp-probe-state"):
                logger.info("Builder MCP round-trip preflight passed")
            else:
                logger.warning("No eligible zero-argument MCP service; dynamic probe not run")
            instance = await backend.start(
                artifact=artifact, world_url="http://127.0.0.1:9",
                world_token="debug-token", state_directory=root / "state",
            )
            await backend.wait_healthy(instance)
            async with httpx.AsyncClient(base_url=instance.internal_url, timeout=5,
                                         trust_env=False) as client:
                health = await client.get("/health")
                if health.status_code != 200 or health.json().get("status") != "healthy":
                    raise StartupRejected(f"GET /health returned HTTP {health.status_code} or invalid health status")
                schema = await client.get("/openapi.json")
                if schema.status_code == 200:
                    paths = schema.json().get("paths", {})
                    for path in ("/deliver", "/webhooks"):
                        if "post" not in paths.get(path, {}):
                            raise StartupRejected(f"Missing POST {path} in public HTTP interface")
            return None
        except (RuntimeError, httpx.HTTPError, ValueError) as exc:
            # Only this isolated app's startup log, not world or examiner data.
            tail = ""
            if instance is not None:
                try:
                    with Path(instance.log_path).open("rb") as f:
                        f.seek(0, 2)
                        f.seek(max(0, f.tell() - 10000))
                        tail = f.read().decode("utf-8", errors="replace")
                except OSError:
                    pass
            tail = re.sub(r"/data/execution/artifacts/[a-f0-9]+/", "", tail)
            tail = re.sub(r"(?i)(bearer\s+)[^\s]+", r"\1[redacted]", tail)
            return (f"{type(exc).__name__}: {exc}\n" + tail +
                    "\nStatic advisory:\n" + "\n".join(advisory))[-12500:]
        finally:
            if instance is not None:
                await backend.stop(instance)


async def repair_until_healthy(backend, llm, model, mold, plan, initial, journal, usage, limit):
    """Persist every accepted repair in a private checkpoint before running it.
    The source repo is untouched until a complete snapshot starts successfully.
    """
    allowed = {p for t in plan.tasks for p in t.files
               if p in initial["files"] and p.startswith("app/") and p.endswith(".py")}
    if not allowed:
        raise StartupRejected("No planned application files available for repair")
    state = initial
    failures = state.setdefault("startup_failed_models", {})
    def reject(model):
        if model:
            failures[model] = failures.get(model, 0) + 1
            state["startup_last_rejected_model"] = model
        state["startup_validation_failures"] = state.get("startup_validation_failures", 0) + 1
        atomic_json(journal, state)

    while True:
        error = await smoke(backend, mold, state["files"])
        if error is None:
            usage.last_model = state.pop("startup_pending_model", None)
            accept = getattr(llm, "accept_task", None)
            if accept is not None and usage.last_model:
                accept(usage)
            state["phase"] = "ready"
            state["error"] = None
            atomic_json(journal, state)
            return state
        # Charge model validation failure once per attempted edit, even
        # if the pipeline restarts before the next repair.
        failed_model = state.pop("startup_pending_model", None)
        if failed_model:
            reject(failed_model)
        state["error"] = error
        atomic_json(journal, state)
        logger.warning("Builder preflight rejected: repair=%d/%d error=%s",
                       state["round"], limit, error[-900:])
        if state["round"] >= limit:
            raise StartupRejected("Startup repair budget exhausted; see preflight journal")
        usage.task_id = "startup-preflight"
        usage.complexity = "hard"
        usage.task_attempt = state.get("startup_validation_failures", 0)
        usage.rejected_models = dict(failures)
        usage.last_rejected_model = state.get("startup_last_rejected_model")
        usage.repair_round = state["round"] + 1
        # A repair may need to update both sides of an interface atomically.
        correction = state.get("startup_edit_error") or error
        remaining = max(0, max(1, limit) * 3 - state.get("startup_validation_failures", 0))
        if not remaining:
            raise StartupRejected("Persistent startup edit validation budget exhausted")
        for edit_attempt in range(min(3, remaining)):
            try:
                usage.last_model = None
                batch = await generate_batch(
                    llm, model, BUILDER_PROMPT + "\nFix the actual startup failure. "
                    "Inspect both callers and definitions using read actions. "
                    "Do not bypass health, hide errors, weaken business rules, or change test mode.",
                    mold, plan, state["files"], allowed, None, usage, error=correction,
                    startup=True,
                )
                with tempfile.TemporaryDirectory(prefix="preflight-edit-") as tmp:
                    ws = Workspace(Path(tmp))
                    ws.apply(changes({}, state["files"]), allowed_paths=set(state["files"]))
                    projected = ws.apply(batch.operations, allowed_paths=allowed, dry_run=True)
                if projected == state["files"]:
                    raise ValueError("Startup repair made no changes")
                break
            except (ValueError, SyntaxError) as exc:
                correction = error + "\nPrevious edit rejected: " + str(exc)[:1000]
                reject(getattr(usage, "last_model", None))
                state["startup_edit_error"] = correction
                atomic_json(journal, state)
                usage.task_attempt = state.get("startup_validation_failures", 0)
                usage.rejected_models = dict(failures)
                usage.last_rejected_model = state.get("startup_last_rejected_model")
        else:
            raise BuildTaskExhausted("Startup repair could not produce a valid edit")
        state.pop("startup_edit_error", None)
        state["startup_pending_model"] = getattr(usage, "last_model", None)
        state["files"] = projected
        state["round"] += 1
        atomic_json(journal, state)
