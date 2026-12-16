import asyncio
import hashlib
import os
import shutil
import signal
import socket
import sys
import tempfile
import uuid

from pathlib import Path
from contextlib import (
    asynccontextmanager,
    contextmanager,
)

import httpx
import uvicorn

from delivery_harness.infrastructure.deployment.base import (
    ApplicationArtifact,
    ApplicationInstance,
)

from delivery_harness.verification.mock_server import (
    create_mock_server,
)


class EmbeddedServer(uvicorn.Server):

    @contextmanager
    def capture_signals(self):
        yield

    def install_signal_handlers(self):
        pass


class ProcessBackend:

    def __init__(self, settings):

        self.settings = settings

        self.root = (
            Path(settings.data_dir) / "execution"
        ).resolve()

        self.artifacts = self.root / "artifacts"
        self.logs_directory = self.root / "logs"

        self.artifacts.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.logs_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.processes: dict[
            str,
            asyncio.subprocess.Process,
        ] = {}

        self.verification_artifact = None

    @staticmethod
    def digest_directory(directory: Path) -> str:

        digest = hashlib.sha256()

        for path in sorted(directory.rglob("*")):

            if path.is_symlink():
                raise RuntimeError(
                    "Symbolic links are forbidden"
                )

            if not path.is_file():
                continue

            relative = path.relative_to(
                directory
            ).as_posix().encode()

            content = path.read_bytes()

            digest.update(
                len(relative).to_bytes(8, "big")
            )
            digest.update(relative)

            digest.update(
                len(content).to_bytes(8, "big")
            )
            digest.update(content)

        return digest.hexdigest()

    async def build(
        self,
        source: Path,
        product_id: str,
        version: str,
        commit_sha: str,
    ) -> ApplicationArtifact:

        app_source = source / "app"

        if not app_source.is_dir():
            raise RuntimeError(
                "Application directory missing"
            )

        if app_source.is_symlink():
            raise RuntimeError(
                "Symbolic links are forbidden"
            )

        for path in app_source.rglob("*"):

            if path.is_symlink():
                raise RuntimeError(
                    "Symbolic links are forbidden"
                )

        with tempfile.TemporaryDirectory(
            dir=self.artifacts
        ) as temporary:

            staged = Path(temporary) / "source"

            shutil.copytree(
                app_source,
                staged / "app",
                ignore=shutil.ignore_patterns(
                    "__pycache__",
                    "*.pyc",
                    ".env",
                    ".env.*",
                    "*.db",
                    "*.db-wal",
                    "*.db-shm",
                ),
            )

            digest = self.digest_directory(staged)

            destination = self.artifacts / digest

            if not destination.exists():
                staged.rename(destination)

            elif (
                self.digest_directory(destination)
                != digest
            ):
                raise RuntimeError(
                    "Existing artifact modified"
                )

        return ApplicationArtifact(
            product_id=product_id,
            version=version,
            commit_sha=commit_sha,
            artifact_id=f"sha256:{digest}",
            path=destination,
        )

    def load_artifact(
        self,
        artifact_id: str,
        product_id: str,
        version: str,
        commit_sha: str,
    ) -> ApplicationArtifact:

        prefix, separator, digest = (
            artifact_id.partition(":")
        )

        if (
            prefix != "sha256"
            or not separator
            or len(digest) != 64
            or any(
                c not in "0123456789abcdef"
                for c in digest
            )
        ):
            raise ValueError(
                "Invalid artifact identifier"
            )

        path = self.artifacts / digest

        if not path.is_dir():
            raise RuntimeError(
                "Verified artifact missing"
            )

        if self.digest_directory(path) != digest:
            raise RuntimeError(
                "Verified artifact modified"
            )

        return ApplicationArtifact(
            product_id=product_id,
            version=version,
            commit_sha=commit_sha,
            artifact_id=artifact_id,
            path=path,
        )

    async def start(
        self,
        artifact: ApplicationArtifact,
        world_url: str,
        world_token: str,
        state_directory: Path,
    ) -> ApplicationInstance:

        artifact = self.load_artifact(
            artifact_id=artifact.artifact_id,
            product_id=artifact.product_id,
            version=artifact.version,
            commit_sha=artifact.commit_sha,
        )

        state_directory = state_directory.resolve()

        state_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        instance_id = uuid.uuid4().hex

        log_path = (
            self.logs_directory
            / f"{instance_id}.log"
        )

        listener = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        listener.bind(("127.0.0.1", 0))
        listener.listen(128)

        port = listener.getsockname()[1]

        environment = {
            "PATH": os.environ["PATH"],
            "HOME": str(state_directory),
            "LANG": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PORT": str(port),
            "PRODUCT_ID": artifact.product_id,
            "PRODUCT_VERSION": artifact.version,
            "WORLD_MCP_URL": world_url,
            "WORLD_TOKEN": world_token,
            "PRODUCT_STATE_DIR": str(
                state_directory
            ),
            "TEST_MODE": "true",
        }

        try:

            with log_path.open("ab") as output:

                process = (
                    await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "app.main:app",
                        "--fd",
                        str(listener.fileno()),
                        "--no-access-log",
                        cwd=artifact.path,
                        env=environment,
                        pass_fds=(
                            listener.fileno(),
                        ),
                        stdout=output,
                        stderr=(
                            asyncio.subprocess.STDOUT
                        ),
                        start_new_session=True,
                    )
                )

        finally:
            listener.close()

        self.processes[instance_id] = process

        return ApplicationInstance(
            instance_id=instance_id,
            product_id=artifact.product_id,
            version=artifact.version,
            internal_url=(
                f"http://127.0.0.1:{port}"
            ),
            pid=process.pid,
            port=port,
            log_path=log_path,
        )

    async def wait_healthy(
        self,
        instance: ApplicationInstance,
    ):

        process = self.processes.get(
            instance.instance_id
        )

        if process is None:
            raise RuntimeError(
                "Unknown application instance"
            )

        timeout = getattr(
            self.settings,
            "app_startup_timeout",
            30,
        )

        deadline = (
            asyncio.get_running_loop().time()
            + timeout
        )

        async with httpx.AsyncClient(
            timeout=2,
            trust_env=False,
        ) as client:

            while (
                asyncio.get_running_loop().time()
                < deadline
            ):

                if process.returncode is not None:

                    raise RuntimeError(
                        "Application exited during "
                        "startup; inspect "
                        f"{instance.log_path}"
                    )

                try:

                    response = await client.get(
                        instance.internal_url
                        + "/health"
                    )

                    if (
                        response.status_code == 200
                        and response.json().get(
                            "status"
                        ) == "healthy"
                    ):
                        return

                except (
                    httpx.HTTPError,
                    ValueError,
                ):
                    pass

                await asyncio.sleep(0.25)

        raise RuntimeError(
            "Application readiness timed out"
        )

    async def stop_process(
        self,
        instance_id: str,
    ):

        process = self.processes.get(
            instance_id
        )

        if process is None:
            return

        if process.returncode is None:

            try:

                os.killpg(
                    process.pid,
                    signal.SIGTERM,
                )

            except ProcessLookupError:
                pass

            try:

                await asyncio.wait_for(
                    process.wait(),
                    timeout=getattr(
                        self.settings,
                        "app_shutdown_timeout",
                        5,
                    ),
                )

            except asyncio.TimeoutError:

                try:

                    os.killpg(
                        process.pid,
                        signal.SIGKILL,
                    )

                except ProcessLookupError:
                    pass

                await process.wait()

        self.processes.pop(
            instance_id,
            None,
        )

    async def stop(
        self,
        instance: ApplicationInstance,
    ):

        await self.stop_process(
            instance.instance_id
        )

    async def close(self):

        for instance_id in list(self.processes):

            await self.stop_process(
                instance_id
            )

    async def prepare_verification(
        self,
        repository,
        mold,
        commit_sha: str,
    ):

        self.verification_artifact = await self.build(
            source=repository.path,
            product_id=mold.product_id,
            version=mold.version,
            commit_sha=commit_sha,
        )

    @asynccontextmanager
    async def isolated_app(
        self,
        repository,
        mold,
        world,
    ):

        artifact = self.verification_artifact

        if artifact is None:
            raise RuntimeError(
                "Verification artifact missing"
            )

        instance = None
        server = None
        server_task = None

        listener = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        listener.setblocking(False)

        mock_port = listener.getsockname()[1]

        with tempfile.TemporaryDirectory(
            prefix="factory-verification-",
            dir=self.root,
        ) as temporary:

            state_directory = (
                Path(temporary) / "state"
            )

            try:

                server = EmbeddedServer(
                    uvicorn.Config(
                        create_mock_server(world),
                        log_level="warning",
                        access_log=False,
                        lifespan="off",
                    )
                )

                server_task = asyncio.create_task(
                    server.serve(
                        sockets=[listener]
                    )
                )

                async with asyncio.timeout(10):

                    while not server.started:

                        if server_task.done():

                            await server_task

                            raise RuntimeError(
                                "Mock server exited"
                            )

                        await asyncio.sleep(0.05)

                instance = await self.start(
                    artifact=artifact,
                    world_url=(
                        f"http://127.0.0.1:"
                        f"{mock_port}/mcp"
                    ),
                    world_token=(
                        "verification-token"
                    ),
                    state_directory=state_directory,
                )

                await self.wait_healthy(
                    instance
                )

                yield instance.internal_url

            finally:

                try:

                    if instance:
                        await self.stop(instance)

                finally:

                    if server:
                        server.should_exit = True

                    if server_task:

                        try:

                            await asyncio.wait_for(
                                server_task,
                                timeout=5,
                            )

                        except asyncio.TimeoutError:

                            server_task.cancel()

                            await asyncio.gather(
                                server_task,
                                return_exceptions=True,
                            )

                    listener.close()
