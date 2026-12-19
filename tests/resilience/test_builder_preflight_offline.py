"""Offline tests using the real read/edit and preflight code; no model APIs."""
import asyncio
import json
import ast
import subprocess
from contextlib import asynccontextmanager
import os
import socket
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from pydantic import BaseModel, Field
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from delivery_harness.models.product import FileOperation as Op, BuildBatch as Batch
class Task(BaseModel):
    id: str = "T1"
    files: list[str]
    rule_ids: list[str] = []
    dependencies: list[str] = []
    description: str = "integration"
class Plan(BaseModel):
    tasks: list[Task]
class Mold(BaseModel):
    product_id: str = "test"
    version: str = "1"
    business_rules: list = []
    tool_schemas: list = []

from delivery_harness.agents.builder_context import BuilderAction, generate_batch
from delivery_harness.infrastructure.builder_preflight import (
    smoke, repair_until_healthy, import_diagnostics, StartupRejected,
)

class Backend:
    """Launch genuine Uvicorn for this small test app, not the production backend."""
    def __init__(self, root):
        self.root = root
        self.stopped = 0
    async def build(self, source, **kwargs):
        return source
    async def start(self, artifact, world_url, world_token, state_directory):
        assert world_token == "debug-token"
        assert world_url == "http://127.0.0.1:9"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        log = self.root / ("app-" + str(port) + ".log")
        with log.open("wb") as out:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(port),
                cwd=artifact, stdout=out, stderr=out,
                env={"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"},
            )
        return NS(process=process, log_path=log, internal_url=f"http://127.0.0.1:{port}")
    async def wait_healthy(self, instance):
        import httpx
        async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
            for _ in range(100):
                if instance.process.returncode is not None:
                    raise RuntimeError("Application exited during startup")
                try:
                    if (await client.get(instance.internal_url + "/health")).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(.05)
        raise RuntimeError("Readiness timed out")
    async def stop(self, instance):
        self.stopped += 1
        if instance.process.returncode is None:
            instance.process.terminate()
        await instance.process.wait()

MAIN = """from fastapi import FastAPI
from app.state import get_db
app = FastAPI()
@app.get('/health')
async def health(): return {'status': 'healthy'}
@app.post('/deliver')
async def deliver(): return {}
@app.post('/webhooks')
async def webhook(): return {}
"""
BAD = {"app/__init__.py":"","app/main.py":MAIN,"app/state.py":"def get_db_connection(): pass\n"}
GOOD_STATE = "def get_db(): pass\n"

class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.backend = Backend(self.root)
        self.mold = Mold()
        self.plan = Plan(tasks=[Task(files=list(BAD))])
        self.usage = NS(complexity="hard", task_attempt=0)

    async def test_real_process_import_failure_then_repair(self):
        state = {"phase":"repairing","files":dict(BAD),"round":0}
        journal = self.root / "journal.json"
        error = await smoke(self.backend, self.mold, BAD)
        self.assertIn("ImportError", error)
        self.assertIn("get_db", error)
        llm = NS(generate=AsyncMock(side_effect=[
            BuilderAction(read_files=["app/state.py", "app/main.py"]),
            BuilderAction(operations=[Op(operation="write",path="app/state.py",content=GOOD_STATE)]),
        ]))
        result = await repair_until_healthy(self.backend,llm,"test",self.mold,self.plan,
                                             state,journal,self.usage,2)
        self.assertEqual(result["phase"],"ready")
        self.assertEqual(result["round"],1)
        first, second = llm.generate.call_args_list
        self.assertIn("ImportError", first.kwargs["data"]["previous_error"])
        self.assertEqual(first.kwargs["data"]["existing_files"],{})
        self.assertIn("app/state.py", second.kwargs["data"]["existing_files"])
        self.assertEqual(BAD["app/state.py"],"def get_db_connection(): pass\n")
        self.assertEqual(self.backend.stopped,3)

    async def test_unauthorized_read(self):
        llm = NS(generate=AsyncMock(return_value=BuilderAction(read_files=["../../.env"])))
        with self.assertRaisesRegex(ValueError,"allowlisted"):
            await generate_batch(llm,"test","",self.mold,self.plan,BAD,
                                 {"app/state.py"},None,self.usage,startup=True)

    async def test_cannot_edit_unread_or_unassigned(self):
        for path, allowed in [("app/state.py",{"app/state.py"}),("app/main.py",{"app/state.py"})]:
            llm = NS(generate=AsyncMock(return_value=BuilderAction(
                operations=[Op(operation="write",path=path,content="pass")])))
            with self.assertRaises(ValueError):
                await generate_batch(llm,"test","",self.mold,self.plan,BAD,allowed,
                                     None,self.usage,startup=True)

    async def test_normal_build_uses_small_context(self):
        files = {**BAD, "app/large.py": "x = 'large'\n" * 5000}
        action = BuilderAction(operations=[Op(operation="write",path="app/state.py",content=GOOD_STATE)])
        llm = NS(generate=AsyncMock(return_value=action))
        await generate_batch(llm,"test","",self.mold,self.plan,files,
                             {"app/state.py"},self.plan.tasks[0],self.usage)
        self.assertEqual(set(llm.generate.call_args.kwargs["data"]["existing_files"]),{"app/state.py"})

    async def test_resume_private_repair_after_outage(self):
        state={"phase":"repairing","files":dict(BAD),"round":0}
        journal=self.root/"journal.json"
        first=Batch(operations=[Op(operation="write",path="app/state.py",content="def other(): pass\n")],summary="edit")
        with patch("delivery_harness.infrastructure.builder_preflight.smoke",new=AsyncMock(side_effect=["bad","still bad"])), \
             patch("delivery_harness.infrastructure.builder_preflight.generate_batch",new=AsyncMock(side_effect=[first,RuntimeError("offline")])):
            with self.assertRaisesRegex(RuntimeError,"offline"):
                await repair_until_healthy(self.backend,None,"test",self.mold,self.plan,state,journal,self.usage,4)
        resumed=json.loads(journal.read_text())
        self.assertEqual(resumed["round"],1)
        self.assertEqual(resumed["files"]["app/state.py"],"def other(): pass\n")

    async def test_repair_exhaustion_keeps_candidate_unreleased(self):
        journal=self.root/"journal.json"
        with patch("delivery_harness.infrastructure.builder_preflight.smoke",new=AsyncMock(return_value="bad")):
            with self.assertRaises(StartupRejected):
                await repair_until_healthy(self.backend,None,"test",self.mold,self.plan,
                    {"phase":"repairing","round":0,"files":dict(BAD)},journal,self.usage,0)
        self.assertEqual(json.loads(journal.read_text())["phase"],"repairing")

    def test_advisory(self):
        self.assertIn("get_db",import_diagnostics(BAD)[0])

class PublicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconcile_commit_after_database_interruption(self):
        from delivery_harness.infrastructure.sandbox import Workspace
        from delivery_harness.infrastructure.build_checkpoint import file_hashes, digest, atomic_json
        from delivery_harness.infrastructure.builder_preflight import changes
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            repo=root/"repo"
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(["git","-C",str(repo),*args],stderr=subprocess.DEVNULL,text=True).strip()
            git("init")
            git("config","user.name","Test")
            git("config","user.email","test@example.invalid")
            ws=Workspace(repo)
            ws.apply(changes({},BAD),allowed_paths=set(BAD))
            plan=Plan(tasks=[Task(files=list(BAD))])
            mold=Mold()
            (repo/"plan.json").write_text(plan.model_dump_json())
            git("add",".")
            git("commit","-m","base")
            base=git("rev-parse","HEAD")
            before=file_hashes(ws.snapshot())
            repaired={**BAD,"app/state.py":GOOD_STATE}
            journal=root/"preflight.json"
            atomic_json(journal,{"phase":"ready","base_sha":base,"round":1,
                       "before":before,"files":repaired,
                       "identity":digest({"mold":mold.model_dump(mode="json"),"plan":plan.model_dump(mode="json")})})
            # Simulate crash after Git commit, before SQLite release update.
            ws.apply(changes(BAD,repaired),allowed_paths={"app/state.py"})
            git("add",".")
            git("commit","-m","repair")
            repaired_sha=git("rev-parse","HEAD")
            directory=root/"holdout"; directory.mkdir()
            atomic_json(directory/"verification-progress.json",
                        {"candidate_sha":base,"suite_digest":"unchanged","next_attempt":6})
            class Manager:
                def __init__(self,settings): pass
                async def git(self,path,*args): return git(*args)
                async def commit_and_push(self,*args,**kw): return git("rev-parse","HEAD")
            source=Path(__file__).resolve().parents[2]/"src/delivery_harness/orchestration/pipeline.py"
            tree=ast.parse(source.read_text())
            pipeline=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="Pipeline")
            method=next(n for n in pipeline.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="ensure_builder_preflight")
            gl={"Workspace":Workspace,"RepositoryManager":Manager,"ImplementationPlan":Plan,
                "json":json,"digest":digest,"file_hashes":file_hashes,"changes":changes,"atomic_json":atomic_json,
                "logger":NS(info=lambda *a:None)}
            exec(compile(ast.Module(body=[method],type_ignores=[]),str(source),"exec"),gl)
            db=NS(execute=AsyncMock(return_value=1))
            obj=NS(preflight_path=lambda order:journal,preflight_holdout_directory=lambda order:directory,
                   settings=NS(),orders=NS(db=db))
            order=NS(product_id="test",storage_order_id="order",run_id="run",order_id="order")
            result=await gl["ensure_builder_preflight"](obj,order,mold,NS(path=repo),base)
            self.assertEqual(result,repaired_sha)
            self.assertEqual(json.loads(journal.read_text())["phase"],"complete")
            progress=json.loads((directory/"verification-progress.json").read_text())
            self.assertEqual(progress["candidate_sha"],repaired_sha)
            self.assertEqual(progress["next_attempt"],6)
            self.assertEqual(progress["suite_digest"],"unchanged")
            self.assertEqual(db.execute.call_args.args[1][-1],base)

if __name__=="__main__":
    unittest.main(verbosity=2)
