import os
import tempfile
from pathlib import Path, PurePosixPath

from delivery_harness.models.product import (
    FileOperation,
)


class Workspace:

    MAX_FILE_BYTES = 128_000
    MAX_FILES = 100
    MAX_TOTAL_BYTES = 1_000_000

    ALLOWED_ROOT_FILES = {
        "requirements.txt",
        "README.md",
    }

    ALLOWED_DIRECTORIES = {
        "app",
        "tests",
    }

    ALLOWED_SUFFIXES = {
        ".py",
        ".json",
        ".md",
        ".yaml",
        ".yml",
        ".txt",
    }

    def __init__(self, root: Path):

        self.root = root.resolve()

    def resolve_path(self, relative: str) -> Path:

        if "\\" in relative:
            raise ValueError("Invalid path")

        path = PurePosixPath(relative)

        if path.is_absolute():
            raise ValueError(
                "Absolute paths are forbidden"
            )

        if ".." in path.parts:
            raise ValueError(
                "Path traversal is forbidden"
            )

        if not path.parts:
            raise ValueError("Empty path")

        if any(
            part.startswith(".")
            for part in path.parts
        ):
            raise ValueError(
                "Hidden paths are forbidden"
            )

        if len(path.parts) == 1:

            if relative not in self.ALLOWED_ROOT_FILES:
                raise ValueError(
                    "Forbidden root file"
                )

        else:

            if path.parts[0] not in (
                self.ALLOWED_DIRECTORIES
            ):
                raise ValueError(
                    "Forbidden directory"
                )

            if path.suffix not in (
                self.ALLOWED_SUFFIXES
            ):
                raise ValueError(
                    "Forbidden file extension"
                )

        target = self.root

        for part in path.parts:

            target = target / part

            if target.is_symlink():
                raise ValueError(
                    "Symbolic links are forbidden"
                )

        if not target.resolve().is_relative_to(
            self.root
        ):
            raise ValueError(
                "Path outside workspace"
            )

        return target

    def snapshot(self) -> dict[str, str]:

        files = {}
        total_bytes = 0

        for path in self.root.rglob("*"):

            if not path.is_file():
                continue

            relative = path.relative_to(
                self.root
            ).as_posix()

            try:
                self.resolve_path(relative)

            except ValueError:
                continue

            size = path.stat().st_size

            if size > self.MAX_FILE_BYTES:
                raise RuntimeError(
                    "Workspace file limit exceeded"
                )

            total_bytes += size

            if total_bytes > self.MAX_TOTAL_BYTES:
                raise RuntimeError(
                    "Workspace size limit exceeded"
                )

            files[relative] = path.read_text(
                encoding="utf-8"
            )

            if len(files) > self.MAX_FILES:
                raise RuntimeError(
                    "Workspace file count exceeded"
                )

        return files

    def apply(
        self,
        operations: list[FileOperation],
        allowed_paths: set[str],
        dry_run: bool = False,
    ):

        if len(operations) > self.MAX_FILES:
            raise ValueError(
                "Too many file operations"
            )

        validated = []
        seen = set()

        for operation in operations:

            if operation.path not in allowed_paths:
                raise ValueError(
                    "Operation outside planned files"
                )

            target = self.resolve_path(
                operation.path
            )

            if target in seen:
                raise ValueError(
                    "Duplicate file operation"
                )

            seen.add(target)

            if operation.operation == "write":

                size = len(
                    operation.content.encode("utf-8")
                )

                if size > self.MAX_FILE_BYTES:
                    raise ValueError(
                        "Generated file too large"
                    )

                if target.suffix == ".py":

                    compile(
                        operation.content,
                        str(target),
                        "exec",
                    )

            validated.append(
                (operation, target)
            )

        projected = self.snapshot()

        for operation, target in validated:

            if operation.operation == "write":
                projected[operation.path] = (
                    operation.content
                )
            else:
                projected.pop(
                    operation.path,
                    None,
                )

        if len(projected) > self.MAX_FILES:
            raise ValueError(
                "Workspace file count exceeded"
            )

        total = sum(
            len(content.encode("utf-8"))
            for content in projected.values()
        )

        if total > self.MAX_TOTAL_BYTES:
            raise ValueError(
                "Workspace size exceeded"
            )

        if dry_run:
            return projected

        for operation, target in validated:

            if operation.operation == "delete":

                if target.exists():
                    target.unlink()

            else:

                target.parent.mkdir(
                    parents=True,
                    exist_ok=True,
                )

                # A process interruption must not leave a truncated file.
                temp_name = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="w", encoding="utf-8", dir=target.parent,
                        prefix=".harness-", delete=False,
                    ) as temporary:
                        temp_name = temporary.name
                        temporary.write(operation.content)
                        temporary.flush()
                        os.fsync(temporary.fileno())
                    os.replace(temp_name, target)
                finally:
                    if temp_name is not None:
                        Path(temp_name).unlink(missing_ok=True)

        return projected
