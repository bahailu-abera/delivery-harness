from typing import Literal

from pydantic import BaseModel, Field


class PlannedFile(BaseModel):

    path: str
    purpose: str
    requirements: list[str]


class ImplementationTask(BaseModel):

    id: str
    description: str
    files: list[str]
    rule_ids: list[str]
    dependencies: list[str]


class ImplementationPlan(BaseModel):

    architecture: str

    files: list[PlannedFile]

    tasks: list[ImplementationTask]

    state_design: list[str]

    error_handling: list[str]

    dependency_requirements: list[str]


class FileOperation(BaseModel):

    operation: Literal[
        "write",
        "delete",
    ]

    path: str

    content: str = ""


class BuildBatch(BaseModel):

    operations: list[FileOperation] = Field(
        min_length=1
    )

    summary: str
