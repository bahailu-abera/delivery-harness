import hashlib
import json
import os
import tempfile
from pathlib import Path

from delivery_harness.models.product import BuildBatch


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def file_hashes(snapshot):
    return {
        path: hashlib.sha256(content.encode("utf-8")).hexdigest()
        for path, content in snapshot.items()
    }


def atomic_json(path: Path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".checkpoint-", delete=False,
        ) as temporary:
            temp_name = temporary.name
            json.dump(value, temporary, ensure_ascii=False, sort_keys=True)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temp_name, path)
    finally:
        if temp_name is not None:
            Path(temp_name).unlink(missing_ok=True)


class BuildCheckpoint:
    def __init__(self, path, mold, plan, workspace):
        self.path = Path(path)
        self.workspace = workspace
        self.tasks = plan.tasks
        self.fingerprint = digest({
            "mold": mold.model_dump(mode="json"),
            "plan": plan.model_dump(mode="json"),
        })
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state["fingerprint"] != self.fingerprint:
                raise RuntimeError("Builder checkpoint belongs to a different mold or plan")
        else:
            self.state = {
                "fingerprint": self.fingerprint,
                "completed": [],
                "files": file_hashes(workspace.snapshot()),
                "pending": None,
            }
            self.save()
        completed = self.state["completed"]
        if completed != [task.id for task in self.tasks[:len(completed)]]:
            raise RuntimeError("Invalid completed task prefix")
        if self.state["pending"] is not None:
            self.finish_pending()
        elif file_hashes(workspace.snapshot()) != self.state["files"]:
            raise RuntimeError("Workspace changed outside its builder checkpoint")

    def save(self):
        atomic_json(self.path, self.state)

    def done(self, task):
        return task.id in self.state["completed"]

    def apply(self, task, batch):
        index = len(self.state["completed"])
        if index >= len(self.tasks) or self.tasks[index].id != task.id:
            raise RuntimeError("Builder task is out of sequence")
        before = file_hashes(self.workspace.snapshot())
        if before != self.state["files"]:
            raise RuntimeError("Workspace changed before task application")
        projected = self.workspace.apply(
            batch.operations, allowed_paths=set(task.files), dry_run=True,
        )
        self.state["pending"] = {
            "task_id": task.id,
            "batch": batch.model_dump(mode="json"),
            "after": file_hashes(projected),
        }
        self.save()
        try:
            self.finish_pending()
        except (ValueError, SyntaxError) as exc:
            raise RuntimeError("Pending task requires reconciliation") from exc

    def finish_pending(self):
        pending = self.state["pending"]
        index = len(self.state["completed"])
        if index >= len(self.tasks) or pending["task_id"] != self.tasks[index].id:
            raise RuntimeError("Invalid pending task")
        task = self.tasks[index]
        before, after = self.state["files"], pending["after"]
        current = file_hashes(self.workspace.snapshot())
        # Each file must be either its pre-write or post-write contents.
        # Anything else indicates external changes or corrupt data; fail closed.
        for path in set(before) | set(after) | set(current):
            if current.get(path) not in (before.get(path), after.get(path)):
                raise RuntimeError("Workspace diverged during pending task")
        batch = BuildBatch.model_validate(pending["batch"])
        self.workspace.apply(batch.operations, allowed_paths=set(task.files))
        if file_hashes(self.workspace.snapshot()) != after:
            raise RuntimeError("Task application did not match journal")
        self.state["completed"].append(task.id)
        self.state["files"] = after
        self.state["pending"] = None
        self.save()
