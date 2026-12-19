import asyncio
import hashlib
import json
import logging

import httpx

from pathlib import Path

from delivery_harness.agents.llm import (
    LLMClient,
    TokenUsage,
    TemporaryLLMError,
    LLMOutputError,
)

from delivery_harness.agents.discovery import (
    DiscoveryAgent,
)

from delivery_harness.agents.mold_generator import (
    MoldGenerator,
)

from delivery_harness.agents.planner import (
    PlannerAgent,
)

from delivery_harness.agents.builder import (
    BuilderAgent,
    BuildTaskExhausted,
)

from delivery_harness.agents.examiner import (
    ExaminerAgent,
)

from delivery_harness.communication.world_client import (
    WorldClient,
)

from delivery_harness.models.contract import (
    SubmitOrderRequest,
    OrderStatusResponse,
)

from delivery_harness.models.mold import DiscoveryResult, ProductMold

from delivery_harness.models.product import (
    ImplementationPlan,
)

from delivery_harness.models.verification import (
    VerificationSuite,
    VerificationReport,
)

from delivery_harness.orchestration.order_manager import (
    OrderManager,
)

from delivery_harness.orchestration.stage_router import (
    StageRouter,
)

from delivery_harness.infrastructure.repository import (
    RepositoryManager,
)

from delivery_harness.infrastructure.build_checkpoint import digest, atomic_json, file_hashes
from delivery_harness.infrastructure.builder_preflight import repair_until_healthy, changes

from delivery_harness.infrastructure.sandbox import (
    Workspace,
)

from delivery_harness.infrastructure.deployment.process_backend import (
    ProcessBackend,
)

from delivery_harness.infrastructure.deployment.manager import (
    DeploymentManager,
)

from delivery_harness.verification.runner import (
    VerificationRunner, suite_digest,
)

from delivery_harness.verification.suite_validation import validate_suite

from delivery_harness.verification.gate import (
    ReleaseGate,
    ReleaseRejected,
)

from delivery_harness.storage.ledger import (
    ExecutionLedger,
)


logger = logging.getLogger(__name__)


class Pipeline:

    def __init__(
        self,
        settings,
        orders: OrderManager,
        ledger: ExecutionLedger,
        llm: LLMClient,
    ):

        self.settings = settings
        self.orders = orders
        self.ledger = ledger
        self.llm = llm

        self.router = StageRouter(settings)

        self.backend = ProcessBackend(settings)

        self.deployment = DeploymentManager(
            settings=settings,
            database=orders.db,
            backend=self.backend,
        )

    @staticmethod
    def safe_id(value: str) -> str:

        return hashlib.sha256(
            value.encode()
        ).hexdigest()[:24]

    def product_directory(
        self,
        product_id: str,
    ) -> Path:

        directory = (
            Path(self.settings.data_dir)
            / "products"
            / self.safe_id(product_id)
        )

        directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        return directory

    @staticmethod
    def write_json(
        path: Path,
        data: dict,
    ):

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        temporary = path.with_suffix(".tmp")

        temporary.write_text(
            json.dumps(
                data,
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        temporary.replace(path)

    @staticmethod
    def record_usage(
        execution,
        usage,
    ):

        execution.input_tokens = (
            usage.input_tokens
            if usage.complete
            else None
        )

        execution.output_tokens = (
            usage.output_tokens
            if usage.complete
            else None
        )

    async def status(
        self,
        order,
        state,
        stage,
        note,
        release=None,
    ):

        await self.orders.update_status(
            order.storage_order_id,
            OrderStatusResponse(
                state=state,
                stage=stage,
                note=note,
                release=release,
            ),
        )

    async def execute(
        self,
        order: SubmitOrderRequest,
    ):

        product_id = order.product_id

        if not product_id:
            raise ValueError(
                "Product ID missing"
            )

        logger.info(
            "Pipeline started: order=%s product=%s",
            order.order_id,
            product_id,
        )

        directory = self.product_directory(
            product_id
        )

        order_directory = (
            directory
            / "orders"
            / self.safe_id(order.storage_order_id)
        )

        previous_mold = None

        if order.kind == "change":

            product = await self.orders.db.fetchone(
                """
                SELECT active_version
                FROM products
                WHERE product_id = ?
                """,
                (product_id,),
            )

            if (
                not product
                or not product["active_version"]
            ):
                raise RuntimeError(
                    "No active release to change"
                )

            version = product["active_version"]

            previous_mold = json.loads(
                (
                    directory
                    / "molds"
                    / f"{version}.json"
                ).read_text(encoding="utf-8")
            )

        world = WorldClient(
            order.world,
            role="factory",
        )

        # DISCOVERY — resume from the completed, run-scoped checkpoint.

        discovery_path = order_directory / "discovery.json"

        if discovery_path.exists():
            discovery = DiscoveryResult.model_validate_json(
                discovery_path.read_text(encoding="utf-8")
            )

            if (
                discovery.order_id != order.order_id
                or discovery.product_id != product_id
                or discovery.request_text != order.request_text
                or discovery.virtual_now != order.virtual_now
            ):
                raise RuntimeError(
                    "Discovery checkpoint does not match this order"
                )

            logger.info(
                "Discovery checkpoint reused: order=%s interviews=%d",
                order.order_id,
                len(discovery.interviews),
            )

            await self.status(
                order,
                "discovering",
                "discovery",
                "Reused completed discovery checkpoint",
            )

        else:

            await self.status(
                order,
                "discovering",
                "discovery",
                "Interviewing client employees",
            )

            route = self.router.route("discovery")

            discovery_agent = DiscoveryAgent(
                database=self.orders.db,
                llm=self.llm,
                model=route.model,
                max_questions=(
                    self.settings.max_discovery_questions
                ),
            )

            usage = TokenUsage(stage="discovery", run_id=order.run_id, order_id=order.storage_order_id)

            async with self.ledger.record(
                order_id=order.storage_order_id,
                product_id=product_id,
                stage=route.stage,
                harness=route.harness,
                model=route.model,
            ) as execution:

                try:

                    discovery = await discovery_agent.run(
                        order=order,
                        world=world,
                        usage=usage,
                        previous_mold=previous_mold,
                    )

                    self.write_json(
                        order_directory / "discovery.json",
                        discovery.model_dump(mode="json"),
                    )

                finally:
                    self.record_usage(execution, usage)

        # MOLD GENERATION — resume from a validated checkpoint.

        mold_path = order_directory / "mold.json"

        if mold_path.exists():
            mold = ProductMold.model_validate_json(
                mold_path.read_text(encoding="utf-8")
            )

            if (
                mold.order_id != order.order_id
                or mold.run_id != order.run_id
                or mold.product_id != product_id
                or mold.client_name != order.client_name
                or mold.order_kind != order.kind
                or mold.version != MoldGenerator.next_version(previous_mold)
            ):
                raise RuntimeError(
                    "Mold checkpoint does not match this order"
                )

            errors = MoldGenerator.validation_errors(
                mold, discovery, previous_mold
            )
            if errors:
                raise ValueError(
                    "Mold checkpoint failed validation: "
                    + "; ".join(errors[:10])
                )

            logger.info(
                "Mold checkpoint reused: order=%s version=%s",
                order.order_id,
                mold.version,
            )

            await self.status(
                order,
                "discovering",
                "mold",
                "Reused validated mold checkpoint",
            )

        else:

            await self.status(
                order,
                "discovering",
                "mold",
                "Generating product specification",
            )

            route = self.router.route("mold")

            generator = MoldGenerator(
                llm=self.llm,
                model=route.model,
            )

            usage = TokenUsage(stage="mold", run_id=order.run_id, order_id=order.storage_order_id)

            async with self.ledger.record(
                order_id=order.storage_order_id,
                product_id=product_id,
                stage=route.stage,
                harness=route.harness,
                model=route.model,
            ) as execution:

                try:

                    mold = await generator.generate(
                        order=order,
                        discovery=discovery,
                        usage=usage,
                        previous_mold=previous_mold,
                    )

                    self.write_json(
                        order_directory / "mold.json",
                        mold.model_dump(mode="json"),
                    )

                finally:
                    self.record_usage(execution, usage)

        # BUILD APPLICATION

        repository, commit_sha = (
            await self.build_product(
                order,
                mold,
            )
        )

        # BUILDER PREFLIGHT — existing interrupted business repairs are resumed
        # by verify_with_repairs before their next check.
        if not (self.preflight_holdout_directory(order) / "repair-pending.json").exists():
            commit_sha = await self.ensure_builder_preflight(order, mold, repository, commit_sha)

        # INDEPENDENT EXAMINATION

        suite, holdout_directory = (
            await self.prepare_holdouts(
                order,
                mold,
            )
        )

        # VERIFICATION AND REPAIR

        commit_sha, report = (
            await self.verify_with_repairs(
                order=order,
                mold=mold,
                repository=repository,
                commit_sha=commit_sha,
                suite=suite,
                holdout_directory=holdout_directory,
            )
        )

        # DEPLOYMENT AND RELEASE

        await self.deploy_product(
            order=order,
            mold=mold,
            repository=repository,
            commit_sha=commit_sha,
            world=world,
        )

    async def build_product(
        self,
        order,
        mold,
    ):

        product_id = order.product_id

        await self.status(
            order,
            "building",
            "repository",
            "Preparing product repository",
        )

        base_commit = None

        if order.kind == "change":

            active_release = (
                await self.orders.db.fetchone(
                    """
                    SELECT r.commit_sha
                    FROM releases r
                    JOIN products p
                      ON p.product_id = r.product_id
                     AND p.active_version = r.version
                    WHERE p.product_id = ?
                    """,
                    (product_id,),
                )
            )

            if not active_release:
                raise RuntimeError(
                    "Active release not found"
                )

            base_commit = active_release[
                "commit_sha"
            ]

            if not base_commit:
                raise RuntimeError(
                    "Active release commit missing"
                )

        manager = RepositoryManager(
            self.settings
        )

        async with self.ledger.record(
            order_id=order.storage_order_id,
            product_id=product_id,
            stage="repository",
            harness="git-repository-manager",
        ) as execution:

            repository = await manager.prepare(
                product_id=product_id,
                order_id=order.order_id,
                run_id=order.run_id,
                version=mold.version,
                base_commit=base_commit,
            )

            repository_mold_path = repository.path / "mold.json"
            mold_payload = mold.model_dump(mode="json")
            repository_mold_matches = (
                repository_mold_path.exists()
                and json.loads(repository_mold_path.read_text(encoding="utf-8")) == mold_payload
            )
            if (
                repository_mold_path.exists()
                and not repository_mold_matches
                and order.kind == "new_product"
            ):
                raise RuntimeError("Existing repository mold differs from order checkpoint")
            if not repository_mold_matches:
                self.write_json(repository_mold_path, mold_payload)

            (repository.path / ".gitignore").write_text(
                ".env\n"
                ".venv/\n"
                "__pycache__/\n"
                "*.pyc\n"
                "*.db\n"
                "*.db-wal\n"
                "*.db-shm\n"
                ".pytest_cache/\n"
                "state/\n",
                encoding="utf-8",
            )

            if not repository_mold_matches:
                execution.commit_sha = await manager.commit_and_push(
                    repository, run_id=order.run_id, stage="record product mold",
                )

            await self.orders.db.execute(
                """
                UPDATE products
                SET repo_url = ?
                WHERE product_id = ?
                """,
                (
                    repository.repo_url,
                    product_id,
                ),
            )

        workspace = Workspace(
            repository.path
        )

        # PLANNING — retain a validated, mold-bound plan.

        order_directory = (
            self.product_directory(product_id)
            / "orders" / self.safe_id(order.storage_order_id)
        )
        plan_path = order_directory / "plan_checkpoint.json"
        repo_plan_path = repository.path / "plan.json"
        mold_digest = digest(mold.model_dump(mode="json"))

        if plan_path.exists():
            envelope = json.loads(plan_path.read_text(encoding="utf-8"))
            if envelope["mold_sha256"] != mold_digest:
                raise RuntimeError("Plan checkpoint belongs to a different mold")
            plan = ImplementationPlan.model_validate(envelope["plan"])
            PlannerAgent.validate(plan, mold)
            logger.info("Plan checkpoint reused: order=%s", order.order_id)

        elif (
            order.kind == "new_product" and repository_mold_matches
            and repo_plan_path.exists()
        ):
            # Import the old format once, only for a new-product workspace
            # whose existing mold matches this exact order.
            plan = ImplementationPlan.model_validate_json(
                repo_plan_path.read_text(encoding="utf-8")
            )
            PlannerAgent.validate(plan, mold)
            self.write_json(plan_path, {
                "mold_sha256": mold_digest,
                "plan": plan.model_dump(mode="json"),
            })
            logger.info("Existing validated repository plan adopted: order=%s", order.order_id)

        else:
            await self.status(
                order, "building", "planning", "Generating implementation plan"
            )
            route = self.router.route("planning")
            planner = PlannerAgent(llm=self.llm, model=route.model)
            usage = TokenUsage(stage="planning", run_id=order.run_id, order_id=order.storage_order_id)
            async with self.ledger.record(
                order_id=order.storage_order_id, product_id=product_id,
                stage=route.stage, harness=route.harness, model=route.model,
            ) as execution:
                try:
                    plan = await planner.run(
                        mold=mold, usage=usage,
                        existing_files=list(workspace.snapshot()),
                    )
                    self.write_json(plan_path, {
                        "mold_sha256": mold_digest,
                        "plan": plan.model_dump(mode="json"),
                    })
                    self.write_json(repo_plan_path, plan.model_dump(mode="json"))
                    execution.commit_sha = await manager.commit_and_push(
                        repository, run_id=order.run_id,
                        stage="record implementation plan",
                    )
                finally:
                    self.record_usage(execution, usage)

        self.write_json(repo_plan_path, plan.model_dump(mode="json"))

        # Resume a committed, unapproved candidate belonging to this
        # order. Repairs intentionally change the original build journal's
        # file hashes, so do not replay that journal over a repaired commit.
        candidate = await self.orders.db.fetchone(
            """
            SELECT order_id, commit_sha, status FROM releases
            WHERE product_id = ? AND version = ?
            """,
            (product_id, mold.version),
        )
        if candidate and candidate["status"] in ("candidate", "rejected"):
            if candidate["order_id"] != order.storage_order_id:
                raise RuntimeError("Candidate belongs to a different order")
            journal = self.preflight_path(order)
            if journal.exists():
                saved = json.loads(journal.read_text(encoding="utf-8"))
                if saved.get("phase") == "ready":
                    if (self.preflight_holdout_directory(order) / "repair-pending.json").exists():
                        raise RuntimeError("Conflicting startup and business repair journals")
                    # Reopen a rejected legacy candidate before publishing its repair.
                    if candidate["status"] == "rejected":
                        await self.orders.db.execute(
                            "UPDATE releases SET status='candidate' WHERE product_id=? AND version=? AND order_id=? AND status='rejected'",
                            (product_id, mold.version, order.storage_order_id),
                        )
                    sha = await self.ensure_builder_preflight(order, mold, repository, candidate["commit_sha"])
                    return repository, sha
            head = await manager.git(repository.path, "rev-parse", "HEAD")
            dirty = await manager.git(repository.path, "status", "--porcelain")
            repair_dir = (
                Path(self.settings.data_dir) / "holdouts"
                / self.safe_id(product_id) / self.safe_id(order.storage_order_id)
            )
            pending_file = repair_dir / "repair-pending.json"
            journal_file = repair_dir / "repair-checkpoint.json"
            if head != candidate["commit_sha"]:
                raise RuntimeError("Candidate workspace differs from recorded commit")
            if dirty:
                if not (pending_file.exists() and journal_file.exists()):
                    raise RuntimeError("Unjournaled candidate changes require reconciliation")
                pending = json.loads(pending_file.read_text(encoding="utf-8"))
                if pending.get("base_sha") != head:
                    raise RuntimeError("Repair journal belongs to another candidate")
                logger.info("Pending repair workspace detected: order=%s", order.order_id)
            if candidate["status"] == "rejected":
                updated = await self.orders.db.execute(
                    """
                    UPDATE releases SET status='candidate'
                    WHERE product_id=? AND version=? AND order_id=?
                      AND commit_sha=? AND status='rejected'
                    """,
                    (product_id, mold.version, order.storage_order_id, head),
                )
                if updated != 1:
                    raise RuntimeError("Could not reopen rejected candidate")
            logger.info("Committed candidate reused: order=%s sha=%s", order.order_id, head)
            # Reuse code only; the independent suite and release gate run again.
            return repository, head

        # IMPLEMENTATION

        await self.status(
            order,
            "building",
            "implementation",
            "Generating application code",
        )

        route = self.router.route("building")

        builder = BuilderAgent(
            llm=self.llm,
            model=route.model,
            max_attempts=(
                self.settings.max_build_attempts
            ),
        )

        usage = TokenUsage(stage="building", run_id=order.run_id, order_id=order.storage_order_id)

        async with self.ledger.record(
            order_id=order.storage_order_id,
            product_id=product_id,
            stage=route.stage,
            harness=route.harness,
            model=route.model,
        ) as execution:

            try:

                await builder.run(
                    mold=mold,
                    plan=plan,
                    workspace=workspace,
                    usage=usage,
                    checkpoint_path=order_directory / "builder_checkpoint.json",
                )

                commit_sha = (
                    await manager.commit_and_push(
                        repository,
                        run_id=order.run_id,
                        stage="implement application",
                    )
                )

                execution.commit_sha = commit_sha

            finally:
                self.record_usage(execution, usage)

        await self.orders.db.execute(
            """
            INSERT INTO releases (
                product_id,
                version,
                order_id,
                commit_sha,
                status
            )
            VALUES (?, ?, ?, ?, 'candidate')
            ON CONFLICT(product_id, version)
            DO UPDATE SET
                order_id = excluded.order_id,
                commit_sha = excluded.commit_sha,
                status = 'candidate'
            WHERE releases.status = 'candidate'
            """,
            (
                product_id,
                mold.version,
                order.storage_order_id,
                commit_sha,
            ),
        )

        directory = self.product_directory(
            product_id
        )

        self.write_json(
            directory
            / "molds"
            / f"{mold.version}.json",
            mold.model_dump(mode="json"),
        )

        return repository, commit_sha

    def preflight_holdout_directory(self, order):
        return (Path(self.settings.data_dir) / "holdouts"
                / self.safe_id(order.product_id) / self.safe_id(order.storage_order_id))

    def preflight_path(self, order):
        return (self.product_directory(order.product_id) / "orders"
                / self.safe_id(order.storage_order_id) / "builder-preflight.json")

    async def ensure_builder_preflight(self, order, mold, repository, commit_sha):
        """Resume private startup repairs, then publish only a healthy candidate."""
        path = self.preflight_path(order)
        manager = RepositoryManager(self.settings)
        workspace = Workspace(repository.path)
        plan = ImplementationPlan.model_validate_json(
            (repository.path / "plan.json").read_text(encoding="utf-8"))
        identity = digest({"mold": mold.model_dump(mode="json"),
                           "plan": plan.model_dump(mode="json")})
        current = workspace.snapshot()
        head = await manager.git(repository.path, "rev-parse", "HEAD")
        dirty = set((await manager.git(repository.path, "diff", "--name-only", "HEAD")).splitlines())
        dirty.update((await manager.git(repository.path, "ls-files", "--others", "--exclude-standard")).splitlines())
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        if state and state.get("identity") != identity:
            raise RuntimeError("Preflight journal belongs to a different mold or plan")
        if state and state["phase"] == "complete":
            if state["commit_sha"] == commit_sha:
                if head != commit_sha or dirty or file_hashes(current) != state["after"]:
                    raise RuntimeError("Preflight-approved candidate changed")
                logger.info("Builder preflight checkpoint reused: order=%s sha=%s", order.order_id, commit_sha)
                return commit_sha
            state = None
        if state is None:
            if head != commit_sha or dirty:
                raise RuntimeError("Preflight requires a clean committed candidate")
            state = {"identity": identity, "phase": "repairing", "base_sha": commit_sha,
                     "before": file_hashes(current), "files": current, "round": 0}
            atomic_json(path, state)
        base = state["base_sha"]
        if state["phase"] == "repairing":
            if base != commit_sha or head != base or dirty or file_hashes(current) != state["before"]:
                raise RuntimeError("Candidate changed during private preflight repair")
            # Use existing retry-safe stage names, paid routing and ledger.
            await self.status(order, "building", "repair", "Builder startup preflight")
            route = self.router.route("building")
            usage = TokenUsage(role="repair", stage="repair", run_id=order.run_id,
                               order_id=order.storage_order_id)
            async with self.ledger.record(
                order_id=order.storage_order_id, product_id=order.product_id,
                stage="builder_preflight", harness=route.harness, model=route.model,
            ) as execution:
                try:
                    state = await repair_until_healthy(
                        self.backend, self.llm, route.model, mold, plan, state,
                        path, usage, self.settings.max_startup_repairs,
                    )
                finally:
                    self.record_usage(execution, usage)
        if state["phase"] != "ready":
            raise RuntimeError("Invalid startup repair journal")
        after = file_hashes(state["files"])
        before = state["before"]
        changed = {p for p in set(before) | set(after) if before.get(p) != after.get(p)}
        planned = {p for task in plan.tasks for p in task.files}
        if not changed <= planned or not changed <= set(before) or not changed <= set(after):
            raise RuntimeError("Unexpected startup repair changes")
        current = workspace.snapshot()
        current_hashes = file_hashes(current)
        for p in set(before) | set(after) | set(current_hashes):
            if current_hashes.get(p) not in (before.get(p), after.get(p)):
                raise RuntimeError("Candidate diverged during preflight publication")
        if head != base:
            parent = await manager.git(repository.path, "rev-parse", "HEAD^")
            if parent != base or dirty or current_hashes != after:
                raise RuntimeError("Unexpected commit during preflight publication")
        elif not dirty <= changed:
            raise RuntimeError("Unrelated changes during preflight publication")
        if commit_sha not in (base, head):
            raise RuntimeError("Preflight release commit mismatch")
        if changed:
            workspace.apply(changes(current, state["files"]), allowed_paths=changed)
            if file_hashes(workspace.snapshot()) != after:
                raise RuntimeError("Preflight publication differs from tested source")
            new_sha = await manager.commit_and_push(
                repository, run_id=order.run_id, stage="repair startup contract")
        else:
            new_sha = base
        if commit_sha != new_sha:
            updated = await self.orders.db.execute(
                """UPDATE releases SET commit_sha=?
                   WHERE product_id=? AND version=? AND order_id=?
                   AND status='candidate' AND commit_sha=?""",
                (new_sha, order.product_id, mold.version, order.storage_order_id, commit_sha),
            )
            if updated != 1:
                raise RuntimeError("Startup repair release update failed")
        progress_path = self.preflight_holdout_directory(order) / "verification-progress.json"
        if progress_path.exists():
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
            if progress.get("candidate_sha") not in (base, new_sha):
                raise RuntimeError("Verification progress belongs to another candidate")
            progress["candidate_sha"] = new_sha
            atomic_json(progress_path, progress)
        atomic_json(path, {"identity": identity, "phase": "complete",
                          "commit_sha": new_sha, "after": after})
        logger.info("Builder preflight passed: order=%s sha=%s repairs=%d",
                    order.order_id, new_sha, state["round"])
        return new_sha

    async def prepare_holdouts(
        self,
        order,
        mold,
    ):

        directory = (
            Path(self.settings.data_dir)
            / "holdouts"
            / self.safe_id(order.product_id)
            / self.safe_id(order.storage_order_id)
        )

        directory.mkdir(
            parents=True,
            exist_ok=True,
            mode=0o700,
        )

        suite_path = directory / "suite.json"

        if suite_path.exists():

            suite = (
                VerificationSuite.model_validate_json(
                    suite_path.read_text(
                        encoding="utf-8"
                    )
                )
            )

            defects = validate_suite(mold, suite)
            if not defects:
                logger.info("Validated holdout suite reused: order=%s", order.order_id)
                return suite, directory

            # Invalidate only objective structural defects, never low scores.
            # Archive original suite/reports separately for auditability.
            import shutil
            import time
            archive = directory / f"invalid-suite-{time.time_ns()}"
            archive.mkdir(mode=0o700)
            for path in [suite_path, *directory.glob("report-*.json")]:
                if path.is_file():
                    shutil.copy2(path, archive / path.name)
            self.write_json(archive / "structural-defects.json", {"defects": defects})
            suite_path.unlink()
            logger.warning(
                "Saved holdout suite structurally invalid: order=%s defects=%d",
                order.order_id, len(defects),
            )

        await self.status(
            order,
            "testing",
            "examining",
            "Generating independent checks",
        )

        route = self.router.route("examining")

        examiner = ExaminerAgent(
            llm=self.llm,
            model=route.model,
        )

        usage = TokenUsage(role="examiner", stage="examining", run_id=order.run_id, order_id=order.storage_order_id)

        async with self.ledger.record(
            order_id=order.storage_order_id,
            product_id=order.product_id,
            stage=route.stage,
            harness=route.harness,
            model=route.model,
        ) as execution:

            try:

                suite = await examiner.generate(
                    mold=mold,
                    usage=usage,
                )

                self.write_json(
                    suite_path,
                    suite.model_dump(mode="json"),
                )

                suite_path.chmod(0o600)

            finally:
                self.record_usage(execution, usage)

        logger.info(
            "Holdout suite created: "
            "order=%s cases=%d",
            order.order_id,
            len(suite.cases),
        )

        return suite, directory

    async def verify_product(
        self,
        order,
        mold,
        repository,
        commit_sha,
        suite,
        directory,
        attempt=1,
    ):

        await self.status(
            order,
            "testing",
            "verification",
            f"Running independent checks: {attempt}",
        )

        runner = VerificationRunner(
            backend=self.backend
        )

        gate = ReleaseGate()

        manager = RepositoryManager(
            self.settings
        )

        async with self.ledger.record(
            order_id=order.storage_order_id,
            product_id=order.product_id,
            stage="verification",
            harness="deterministic-runner",
        ) as execution:

            execution.commit_sha = commit_sha

            actual_sha = await manager.git(
                repository.path,
                "rev-parse",
                "HEAD",
            )

            dirty = await manager.git(
                repository.path,
                "status",
                "--porcelain",
            )

            if actual_sha != commit_sha or dirty:
                raise RuntimeError(
                    "Candidate workspace changed"
                )

            await self.backend.prepare_verification(
                repository=repository,
                mold=mold,
                commit_sha=commit_sha,
            )

            report = await runner.run(
                repository=repository,
                mold=mold,
                suite=suite,
                commit_sha=commit_sha,
            )

            self.write_json(
                directory
                / f"report-{attempt}.json",
                report.model_dump(mode="json"),
            )

            gate.approve(
                mold=mold,
                suite=suite,
                report=report,
                commit_sha=commit_sha,
            )

            artifact = (
                self.backend.verification_artifact
            )

            # Ensure the tested artifact has not
            # changed before recording approval.
            self.backend.load_artifact(
                artifact_id=artifact.artifact_id,
                product_id=order.product_id,
                version=mold.version,
                commit_sha=commit_sha,
            )

            updated = await self.orders.db.execute(
                """
                UPDATE releases
                SET status = 'verified',
                    artifact_id = ?
                WHERE product_id = ?
                  AND version = ?
                  AND commit_sha = ?
                  AND status = 'candidate'
                """,
                (
                    artifact.artifact_id,
                    order.product_id,
                    mold.version,
                    commit_sha,
                ),
            )

            if updated != 1:
                raise RuntimeError(
                    "Verified release update failed"
                )

        return report

    @staticmethod
    def repair_feedback_for(report, plan):
        failed_rules = sorted({
            rule_id
            for result in report.results
            if not result.passed
            for rule_id in result.rule_ids
        } | set(report.missing_rules))

        # Share rule IDs and public interface failure categories only.
        # Do not disclose hidden fixtures, expected arguments or case IDs.
        failures = [result for result in report.results if not result.passed]
        interface_errors = {
            error for result in failures for error in result.errors
            if error in ("HTTP 422 on /deliver", "HTTP 404 on /deliver",
                         "HTTP 405 on /deliver")
        }
        interface_only = bool(failures) and all(
            any(error in interface_errors for error in result.errors)
            for result in failures
        )
        if interface_only:
            repair_tasks = [
                task.id for task in plan.tasks if "app/main.py" in task.files
            ]
            instruction = (
                "Correct the public /deliver HTTP contract in the entrypoint. "
                "Use the authoritative interface in the builder prompt. "
                "Preserve the existing business handlers; do not fake success."
            )
        else:
            runtime_paths = {"app/main.py", "app/handlers.py",
                             "app/state.py", "app/world_client.py"}
            repair_tasks = [
                task.id for task in plan.tasks
                if set(task.rule_ids) & set(failed_rules)
                or set(task.files) & runtime_paths
            ]
            instruction = (
                "Correct the underlying failed business requirements and "
                "public HTTP/MCP integration. Inspect existing files and "
                "actual world tool schemas. Preserve unrelated behavior."
            )
        # Include only actual invocation failure categories and public
        # schema diagnostics, never expected counts, fixture contents,
        # hidden delivery inputs, expected argument values or case IDs.
        observed_prefixes = (
            "Invalid tool arguments: ",
            "Missing required arguments: ",
            "Missing idempotency key: ",
            "Unknown tool: ",
            "Forbidden tool called: ",
            "Unexpected tool invocation: ",
            "Unexpected mutating call: ",
        )
        observed_errors = sorted({
            error for result in failures for error in result.errors
            if error.startswith(observed_prefixes)
        })
        feedback = {
            "failed_rule_ids": failed_rules,
            "public_interface_errors": sorted(interface_errors),
            "observed_tool_errors": observed_errors,
            "delivery_status_mismatch": any(
                "Unexpected delivery status" in result.errors
                for result in failures
            ),
            "repair_task_ids": repair_tasks,
            "instruction": instruction + (
                " Resolve observed tool errors using only public mold rules "
                "and public tool schemas. A fixture mismatch does not itself "
                "prove an operation is forbidden; do not suppress required "
                "operations or tailor code to private tests."
            ),
        }
        return feedback

    async def resume_candidate_repair(
        self, order, mold, repository, plan, suite, directory, manifest,
    ):
        manager = RepositoryManager(self.settings)
        workspace = Workspace(repository.path)
        base = manifest["base_sha"]
        attempt = manifest["attempt"]
        feedback = manifest["feedback"]
        if manifest["suite_digest"] != suite_digest(suite):
            raise RuntimeError("Repair checkpoint belongs to another suite")
        head = await manager.git(repository.path, "rev-parse", "HEAD")
        if head != base:
            raise RuntimeError("Repair checkpoint belongs to another commit")
        selected = set(feedback["repair_task_ids"])
        if not selected or not selected.issubset({task.id for task in plan.tasks}):
            raise RuntimeError("Invalid repair task selection")
        allowed = {path for task in plan.tasks if task.id in selected for path in task.files}
        dirty = set((await manager.git(repository.path, "diff", "--name-only", "HEAD")).splitlines())
        dirty.update((await manager.git(repository.path, "ls-files", "--others", "--exclude-standard")).splitlines())
        if not dirty.issubset(allowed):
            raise RuntimeError("Repair workspace contains unrelated changes")
        journal = directory / "repair-checkpoint.json"
        if dirty and not journal.exists():
            raise RuntimeError("Repair has unjournaled changes")
        await self.status(order, "building", "repair", f"Repairing candidate {attempt}")
        route = self.router.route("building")
        builder = BuilderAgent(llm=self.llm, model=route.model, max_attempts=self.settings.max_build_attempts)
        # Repair candidates can use a different provider/model from initial build.
        # Rotation is deterministic so a resumed repair uses the same preference.
        usage = TokenUsage(role="repair", stage="repair", run_id=order.run_id, order_id=order.storage_order_id, rotation=max(0, attempt - 1), repair_round=attempt)
        preferred = self.llm.candidates(route.model, "repair", usage.rotation, usage)
        logger.info("Repair model preference: order=%s round=%s models=%s",
                    order.order_id, attempt, preferred)
        async with self.ledger.record(
            order_id=order.storage_order_id, product_id=order.product_id,
            stage="repair", harness=route.harness, model=preferred[0] if preferred else route.model,
        ) as execution:
            try:
                await builder.run(
                    mold=mold, plan=plan, workspace=workspace, usage=usage,
                    repair_feedback=feedback, checkpoint_path=journal,
                )
                commit = await manager.commit_and_push(
                    repository, run_id=order.run_id, stage=f"repair candidate {attempt}",
                )
                execution.commit_sha = commit
                updated = await self.orders.db.execute(
                    """
                    UPDATE releases SET commit_sha=?
                    WHERE product_id=? AND version=? AND order_id=?
                      AND status='candidate' AND commit_sha=?
                    """,
                    (commit, order.product_id, mold.version, order.storage_order_id, base),
                )
                if updated != 1:
                    raise RuntimeError("Candidate update failed")
                # Persist the next verification round before deleting repair metadata.
                # The new candidate is still unverified.
                atomic_json(directory / "verification-progress.json", {
                    "suite_digest": suite_digest(suite),
                    "candidate_sha": commit,
                    "next_attempt": attempt + 1,
                })
                (directory / "repair-pending.json").unlink()
                journal.unlink(missing_ok=True)
                return await self.ensure_builder_preflight(order, mold, repository, commit)
            finally:
                self.record_usage(execution, usage)

    async def verify_with_repairs(
        self,
        order,
        mold,
        repository,
        commit_sha,
        suite,
        holdout_directory,
    ):

        max_attempts = self.settings.max_verification_attempts

        plan = (
            ImplementationPlan.model_validate_json(
                (
                    repository.path / "plan.json"
                ).read_text(encoding="utf-8")
            )
        )

        pending_path = holdout_directory / "repair-pending.json"
        journal_path = holdout_directory / "repair-checkpoint.json"
        progress_path = holdout_directory / "verification-progress.json"
        current_suite_digest = suite_digest(suite)
        first_attempt = 1
        if progress_path.exists():
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
            if progress.get("suite_digest") == current_suite_digest:
                if progress.get("candidate_sha") != commit_sha:
                    raise RuntimeError("Verification progress belongs to another candidate")
                first_attempt = int(progress["next_attempt"])
                if first_attempt < 1:
                    raise RuntimeError("Invalid verification round")
                logger.info("Verification round checkpoint reused: order=%s round=%d",
                            order.order_id, first_attempt)
        if pending_path.exists():
            manifest = json.loads(pending_path.read_text(encoding="utf-8"))
            if manifest["base_sha"] != commit_sha:
                raise RuntimeError("Pending repair base commit does not match candidate")
            if not 1 <= manifest["attempt"] < max_attempts:
                raise RuntimeError("Pending repair has invalid attempt")
            logger.info("Resuming interrupted repair: order=%s attempt=%s",
                        order.order_id, manifest["attempt"])
            commit_sha = await self.resume_candidate_repair(
                order, mold, repository, plan, suite, holdout_directory, manifest,
            )
            first_attempt = manifest["attempt"] + 1
        elif journal_path.exists():
            raise RuntimeError("Orphan repair journal requires reconciliation")

        for attempt in range(
            first_attempt,
            max_attempts + 1,
        ):

            logger.info("Verification round: order=%s round=%d/%d",
                        order.order_id, attempt, max_attempts)
            atomic_json(progress_path, {
                "suite_digest": current_suite_digest,
                "candidate_sha": commit_sha,
                "next_attempt": attempt,
            })
            try:

                report = await self.verify_product(
                    order=order,
                    mold=mold,
                    repository=repository,
                    commit_sha=commit_sha,
                    suite=suite,
                    directory=holdout_directory,
                    attempt=attempt,
                )

                return commit_sha, report

            except ReleaseRejected as exc:

                logger.warning("Verification rejected: order=%s round=%d/%d",
                               order.order_id, attempt, max_attempts)
                if attempt == max_attempts:

                    await self.orders.db.execute(
                        """
                        UPDATE releases
                        SET status = 'rejected'
                        WHERE product_id = ?
                          AND version = ?
                          AND order_id = ?
                          AND commit_sha = ?
                          AND status = 'candidate'
                        """,
                        (
                            order.product_id,
                            mold.version,
                            order.storage_order_id,
                            commit_sha,
                        ),
                    )

                    raise ReleaseRejected(
                        f"Verification failed after {max_attempts} rounds; candidate not released"
                    ) from exc

            report = (
                VerificationReport.model_validate_json(
                    (
                        holdout_directory
                        / f"report-{attempt}.json"
                    ).read_text(encoding="utf-8")
                )
            )

            if report.commit_sha != commit_sha or report.suite_digest != current_suite_digest:
                raise RuntimeError("Rejected report does not match candidate or suite")
            if report.passed:
                raise ReleaseRejected("Verification gate rejected report integrity")
            feedback = self.repair_feedback_for(report, plan)
            # If targeted repairs have not worked, widen the next repair to
            # all planned tasks and revisit cross-file assumptions. Keep the
            # same holdout suite and never pass private fixtures to the builder.
            repeated = False
            previous_path = holdout_directory / f"report-{attempt - 1}.json"
            if attempt >= 2 and previous_path.exists():
                previous = VerificationReport.model_validate_json(
                    previous_path.read_text(encoding="utf-8")
                )
                if previous.suite_digest == current_suite_digest:
                    old_feedback = self.repair_feedback_for(previous, plan)
                    repeated = all(old_feedback[key] == feedback[key] for key in (
                        "failed_rule_ids", "public_interface_errors",
                        "observed_tool_errors", "delivery_status_mismatch",
                    ))
            if repeated or attempt % 3 == 0:
                feedback["repair_task_ids"] = [task.id for task in plan.tasks]
                feedback["instruction"] += (
                    " Previous repair(s) did not produce an approved candidate. "
                    "Re-evaluate cross-file contracts and the affected public requirements. "
                    "Prefer correcting root causes over repeating the previous edits."
                )
            logger.info("Repair scope: order=%s tasks=%s interface_errors=%s",
                        order.order_id, feedback["repair_task_ids"],
                        feedback["public_interface_errors"])
            if not feedback["repair_task_ids"]:
                feedback["repair_task_ids"] = [task.id for task in plan.tasks]
            manifest = {
                "base_sha": commit_sha,
                "suite_digest": suite_digest(suite),
                "attempt": attempt,
                "feedback": feedback,
            }
            if pending_path.exists() or journal_path.exists():
                raise RuntimeError("Existing repair checkpoint requires reconciliation")
            atomic_json(pending_path, manifest)
            commit_sha = await self.resume_candidate_repair(
                order, mold, repository, plan, suite, holdout_directory, manifest,
            )

        raise ReleaseRejected(
            "Verification attempts exhausted"
        )

    async def deploy_product(
        self,
        order,
        mold,
        repository,
        commit_sha,
        world,
    ):

        await self.status(
            order,
            "deploying",
            "deployment",
            "Starting verified application",
        )

        async with self.ledger.record(
            order_id=order.storage_order_id,
            product_id=order.product_id,
            stage="deployment",
            harness="process-deployment-backend",
        ) as execution:

            execution.commit_sha = commit_sha

            instance = await self.deployment.deploy(
                order=order,
                mold=mold,
                commit_sha=commit_sha,
            )

        async with self.ledger.record(
            order_id=order.storage_order_id,
            product_id=order.product_id,
            stage="release",
            harness="factory-world-client",
        ) as execution:

            execution.commit_sha = commit_sha

            if order.kind == "new_product":

                result = await world.call(
                    "mark_build_complete",
                    {
                        "order_id": order.order_id,
                        "release": {
                            "product_id": (
                                order.product_id
                            ),
                            "version": mold.version,
                            "repo_url": (
                                repository.repo_url
                            ),
                            "commit_sha": commit_sha,
                            "notes": (
                                "Independent checks "
                                "passed; application "
                                "healthy"
                            ),
                        },
                    },
                )

            else:

                result = await world.call(
                    "report_change_live",
                    {
                        "order_id": order.order_id,
                        "version": mold.version,
                        "commit_sha": commit_sha,
                    },
                )

            if not isinstance(result, dict):

                raise RuntimeError(
                    "Unexpected release acknowledgement"
                )

            if (
                result.get("order_id") != order.order_id
                or result.get("version") != mold.version
            ):

                raise RuntimeError(
                    "Release acknowledgement mismatch"
                )

        await self.status(
            order,
            "live",
            "released",
            "Application is live",
            release=mold.version,
        )

        logger.info(
            "Release completed: "
            "product=%s version=%s port=%s",
            order.product_id,
            mold.version,
            instance.port,
        )

        return instance

    @staticmethod
    def transient_error(exc):
        if isinstance(exc, BaseExceptionGroup):
            return bool(exc.exceptions) and all(
                Pipeline.transient_error(child) for child in exc.exceptions
            )
        return isinstance(exc, (TemporaryLLMError, LLMOutputError, BuildTaskExhausted, TimeoutError, httpx.TransportError))

    async def run(self):

        logger.info(
            "Pipeline worker started"
        )

        await self.orders.recover_interrupted()

        while True:

            order = await self.orders.next_order()

            try:

                await self.execute(order)

            except asyncio.CancelledError:
                raise

            except Exception as exc:

                logger.exception(
                    "Pipeline failed: order=%s",
                    order.order_id,
                )

                if self.transient_error(exc):
                    if await self.orders.schedule_retry(order, type(exc).__name__):
                        continue
                # ReleaseRejected is a bounded order-level failure; worker
                # stays alive and preserves all artifacts for inspection.

                row = await self.orders.db.fetchone(
                    "SELECT stage FROM orders WHERE order_id=?",
                    (order.storage_order_id,),
                )
                await self.orders.update_status(
                    order.storage_order_id,
                    OrderStatusResponse(
                        state="failed",
                        stage=row["stage"] if row else None,
                        note=(
                            f"Verification rejected after repair budget; no release"
                            if isinstance(exc, ReleaseRejected)
                            else f"Pipeline failure: {type(exc).__name__}"
                        ),
                    ),
                )

    async def close(self):

        await self.backend.close()
