from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class ApplicationArtifact:
    product_id: str
    version: str
    commit_sha: str
    artifact_id: str
    path: Path


@dataclass(frozen=True)
class ApplicationInstance:
    instance_id: str
    product_id: str
    version: str
    internal_url: str
    pid: int
    port: int
    log_path: Path


class DeploymentBackend(Protocol):

    async def build(
        self,
        source: Path,
        product_id: str,
        version: str,
        commit_sha: str,
    ) -> ApplicationArtifact:
        ...

    async def start(
        self,
        artifact: ApplicationArtifact,
        world_url: str,
        world_token: str,
        state_directory: Path,
    ) -> ApplicationInstance:
        ...

    async def wait_healthy(
        self,
        instance: ApplicationInstance,
    ) -> None:
        ...

    async def stop(
        self,
        instance: ApplicationInstance,
    ) -> None:
        ...

    async def close(self) -> None:
        ...
