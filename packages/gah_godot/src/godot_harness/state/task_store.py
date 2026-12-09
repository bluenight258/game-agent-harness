"""磁盘持久化任务清单存储引擎（双层 SHA-256 防篡改封印 + 原子落盘）。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Literal, NoReturn, Sequence
import weakref

from godot_harness.models import (
    InvalidTaskTransitionError,
    TaskEntry,
    TaskNotFoundError,
    TaskStoreError,
    TaskTamperError,
    TaskValidationError,
)

VALID_STATUSES: tuple[str, ...] = ("pending", "in_progress", "done", "blocked")

_LOCK_REGISTRY_GUARD = threading.Lock()
_TASK_STORE_LOCKS: weakref.WeakValueDictionary[Path, threading.RLock] = (
    weakref.WeakValueDictionary()
)


def _get_task_store_lock(state_dir: Path) -> threading.RLock:
    resolved = state_dir.resolve()
    with _LOCK_REGISTRY_GUARD:
        lock = _TASK_STORE_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _TASK_STORE_LOCKS[resolved] = lock
        return lock


class _MissingTaskManifestError(TaskStoreError, FileNotFoundError):
    """同时满足 FileNotFoundError 与 TaskStoreError 的缺失清单异常。"""


def _compute_immutable_hash(entry: TaskEntry) -> str:
    payload = {
        "id": entry.id,
        "title": entry.title,
        "milestone": entry.milestone,
        "acceptance_criteria": list(entry.acceptance_criteria),
    }
    raw = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _compute_chain_hash(pairs: Sequence[tuple[str, str]]) -> str:
    raw = json.dumps(
        [[task_id, item_hash] for task_id, item_hash in pairs],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.tmp.",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _clone_entry(entry: TaskEntry) -> TaskEntry:
    return TaskEntry(
        id=entry.id,
        title=entry.title,
        milestone=entry.milestone,
        status=entry.status,
        acceptance_criteria=list(entry.acceptance_criteria),
        verified_evidence=entry.verified_evidence,
    )


class TaskStore:
    """
    `.harness/state/tasks.json` 唯一进度真相引擎：
    - 仅允许通过 transition_status() 在验收后翻转状态；
    - 严禁删除、重排或修改既有条目不可变字段；
    - 结合内嵌哈希 + `.tasks_integrity.json` 边车封印检测任意 API 或直接磁盘篡改。
    """

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self._lock = _get_task_store_lock(self.state_dir)

    @property
    def tasks_path(self) -> Path:
        return self.state_dir / "tasks.json"

    @property
    def integrity_path(self) -> Path:
        return self.state_dir / ".tasks_integrity.json"

    @staticmethod
    def _validate_entry(entry: TaskEntry) -> None:
        if not isinstance(entry, TaskEntry):
            raise TaskValidationError("Expected TaskEntry instance.")
        if not isinstance(entry.id, str) or not entry.id.strip():
            raise TaskValidationError("TaskEntry.id must be a non-empty string.")
        if not isinstance(entry.title, str) or not entry.title.strip():
            raise TaskValidationError("TaskEntry.title must be a non-empty string.")
        if not isinstance(entry.milestone, str) or not entry.milestone.strip():
            raise TaskValidationError("TaskEntry.milestone must be a non-empty string.")
        if entry.status not in VALID_STATUSES:
            raise TaskValidationError(
                f"Invalid task status '{entry.status}'; expected one of {VALID_STATUSES}."
            )
        if not isinstance(entry.acceptance_criteria, list) or not all(
            isinstance(item, str) for item in entry.acceptance_criteria
        ):
            raise TaskValidationError(
                "TaskEntry.acceptance_criteria must be a list of strings."
            )
        if entry.status == "done":
            if (
                not isinstance(entry.verified_evidence, str)
                or not entry.verified_evidence.strip()
            ):
                raise TaskValidationError(
                    f"Task '{entry.id}' cannot be marked 'done' without non-empty verified_evidence."
                )

    def _write_sealed_state(self, entries: Sequence[TaskEntry]) -> list[TaskEntry]:
        pairs: list[tuple[str, str]] = []
        serialized_tasks: list[dict[str, Any]] = []
        cloned: list[TaskEntry] = []

        for entry in entries:
            self._validate_entry(entry)
            item_hash = _compute_immutable_hash(entry)
            pairs.append((entry.id, item_hash))
            serialized_tasks.append(
                {
                    "id": entry.id,
                    "title": entry.title,
                    "milestone": entry.milestone,
                    "status": entry.status,
                    "acceptance_criteria": list(entry.acceptance_criteria),
                    "verified_evidence": entry.verified_evidence,
                    "immutable_hash": item_hash,
                }
            )
            cloned.append(_clone_entry(entry))

        integrity_doc: dict[str, Any] = {
            "ordered_ids": [p[0] for p in pairs],
            "ordered_immutable_hashes": [p[1] for p in pairs],
            "chain_hash": _compute_chain_hash(pairs),
        }
        tasks_doc: dict[str, Any] = {
            "schema_version": 1,
            "tasks": serialized_tasks,
            "manifest_integrity": copy.deepcopy(integrity_doc),
        }

        _atomic_write_json(self.integrity_path, integrity_doc)
        _atomic_write_json(self.tasks_path, tasks_doc)
        return cloned

    def initialize(self, entries: Sequence[TaskEntry]) -> list[TaskEntry]:
        """初始化全新的任务清单（已存在清单或边车时严禁覆盖）。"""
        with self._lock:
            if self.tasks_path.exists() or self.integrity_path.exists():
                raise TaskTamperError(
                    "TaskStore is already initialized; re-initializing or overwriting existing manifest is forbidden.",
                    code="TASK_ENTRY_TAMPERED",
                )

            seen_ids: set[str] = set()
            for entry in entries:
                self._validate_entry(entry)
                if entry.id in seen_ids:
                    raise TaskValidationError(f"Duplicate task id '{entry.id}'.")
                seen_ids.add(entry.id)

            return self._write_sealed_state(entries)

    def load(self) -> list[TaskEntry]:
        """冷重置恢复入口：完整校验 JSON 结构、双层防篡改哈希与证据约束。"""
        with self._lock:
            if not self.tasks_path.exists():
                raise _MissingTaskManifestError(
                    f"Task manifest not found: '{self.tasks_path}'.",
                    code="TASK_STORE_ERROR",
                )
            if not self.integrity_path.exists():
                raise TaskTamperError(
                    f"Task integrity sidecar missing: '{self.integrity_path}'.",
                    code="TASK_ENTRY_TAMPERED",
                )

            try:
                raw_tasks = json.loads(self.tasks_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise TaskTamperError(
                    f"Corrupted tasks.json: {exc}",
                    code="TASK_ENTRY_TAMPERED",
                ) from exc

            try:
                raw_sidecar = json.loads(self.integrity_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise TaskTamperError(
                    f"Corrupted .tasks_integrity.json: {exc}",
                    code="TASK_ENTRY_TAMPERED",
                ) from exc

            if not isinstance(raw_tasks, dict) or not isinstance(raw_sidecar, dict):
                raise TaskTamperError("Task manifest and sidecar must be JSON objects.")

            raw_list = raw_tasks.get("tasks")
            manifest_integrity = raw_tasks.get("manifest_integrity")
            if not isinstance(raw_list, list) or not isinstance(manifest_integrity, dict):
                raise TaskTamperError(
                    "tasks.json missing valid 'tasks' list or 'manifest_integrity' block."
                )

            entries: list[TaskEntry] = []
            seen_ids: set[str] = set()
            recomputed_pairs: list[tuple[str, str]] = []

            for idx, item in enumerate(raw_list):
                if not isinstance(item, dict):
                    raise TaskTamperError(f"Task item at index {idx} must be an object.")
                required = {
                    "id",
                    "title",
                    "milestone",
                    "status",
                    "acceptance_criteria",
                    "verified_evidence",
                    "immutable_hash",
                }
                if not required.issubset(item.keys()):
                    raise TaskTamperError(
                        f"Task item at index {idx} missing required fields."
                    )

                entry = TaskEntry(
                    id=item["id"],
                    title=item["title"],
                    milestone=item["milestone"],
                    status=item["status"],
                    acceptance_criteria=list(item["acceptance_criteria"])
                    if isinstance(item["acceptance_criteria"], list)
                    else item["acceptance_criteria"],
                    verified_evidence=item["verified_evidence"],
                )
                try:
                    self._validate_entry(entry)
                except TaskValidationError as exc:
                    raise TaskTamperError(
                        f"Disk tamper or invalid field in task '{item.get('id')}': {exc.message}"
                    ) from exc

                if entry.id in seen_ids:
                    raise TaskTamperError(f"Duplicate task id '{entry.id}' on disk.")
                seen_ids.add(entry.id)

                expected_hash = _compute_immutable_hash(entry)
                if item.get("immutable_hash") != expected_hash:
                    raise TaskTamperError(
                        f"Immutable fields tampered for task '{entry.id}'.",
                        details={"task_id": entry.id},
                    )
                recomputed_pairs.append((entry.id, expected_hash))
                entries.append(entry)

            recomputed_integrity = {
                "ordered_ids": [p[0] for p in recomputed_pairs],
                "ordered_immutable_hashes": [p[1] for p in recomputed_pairs],
                "chain_hash": _compute_chain_hash(recomputed_pairs),
            }

            if manifest_integrity != recomputed_integrity:
                raise TaskTamperError(
                    "manifest_integrity mismatch inside tasks.json (possible deletion, reorder, or edit)."
                )

            if raw_sidecar != recomputed_integrity:
                raise TaskTamperError(
                    "tasks.json diverges from sealed .tasks_integrity.json sidecar (disk tampering detected)."
                )

            return [_clone_entry(e) for e in entries]

    def list_tasks(self) -> list[TaskEntry]:
        return self.load()

    def get_task(self, task_id: str) -> TaskEntry:
        for entry in self.load():
            if entry.id == task_id:
                return entry
        raise TaskNotFoundError(
            f"Task '{task_id}' not found.",
            details={"task_id": task_id},
        )

    def add_task(self, entry: TaskEntry) -> TaskEntry:
        """仅允许在列表末尾追加全新唯一 ID 的任务，保留既有全部条目前缀。"""
        with self._lock:
            self._validate_entry(entry)
            current = self.load()
            if any(e.id == entry.id for e in current):
                raise TaskTamperError(
                    f"Cannot add duplicate task id '{entry.id}'.",
                    details={"task_id": entry.id},
                )
            updated = [*current, _clone_entry(entry)]
            saved = self._write_sealed_state(updated)
            return _clone_entry(saved[-1])

    def transition_status(
        self,
        task_id: str,
        new_status: Literal["pending", "in_progress", "done", "blocked"],
        verified_evidence: str | None = None,
    ) -> TaskEntry:
        """
        唯一允许变更状态的方法：
        - 校验磁盘未被篡改；
        - 不允许将已 'done' 任务静默退回非 'done'；
        - 转入 'done' 必须传入非空且非纯空白的 verified_evidence。
        """
        with self._lock:
            if new_status not in VALID_STATUSES:
                raise TaskValidationError(
                    f"Invalid status '{new_status}'; expected one of {VALID_STATUSES}."
                )

            if new_status == "done":
                if (
                    not isinstance(verified_evidence, str)
                    or not verified_evidence.strip()
                ):
                    raise TaskValidationError(
                        f"Transitioning task '{task_id}' to 'done' requires non-empty verified_evidence."
                    )

            current = self.load()
            target_idx: int | None = None
            for idx, item in enumerate(current):
                if item.id == task_id:
                    target_idx = idx
                    break

            if target_idx is None:
                raise TaskNotFoundError(
                    f"Task '{task_id}' not found.",
                    details={"task_id": task_id},
                )

            target = current[target_idx]
            if target.status == "done" and new_status != "done":
                raise InvalidTaskTransitionError(
                    f"Task '{task_id}' is already 'done' and cannot be reverted to '{new_status}'.",
                    details={
                        "task_id": task_id,
                        "current_status": target.status,
                        "requested_status": new_status,
                    },
                )

            evidence_to_store = (
                verified_evidence
                if verified_evidence is not None
                else target.verified_evidence
            )
            current[target_idx] = TaskEntry(
                id=target.id,
                title=target.title,
                milestone=target.milestone,
                status=new_status,
                acceptance_criteria=list(target.acceptance_criteria),
                verified_evidence=evidence_to_store,
            )
            saved = self._write_sealed_state(current)
            return _clone_entry(saved[target_idx])

    def save_tasks(self, entries: Sequence[TaskEntry]) -> list[TaskEntry]:
        """受保护的批量保存接口：严格比对磁盘权威清单，禁止增删改不可变字段或重排。"""
        with self._lock:
            current = self.load()
            if len(entries) != len(current):
                raise TaskTamperError(
                    f"Task count mismatch ({len(entries)} vs {len(current)}); deletions or unapproved additions via save_tasks are forbidden."
                )

            validated: list[TaskEntry] = []
            for cur, new in zip(current, entries):
                self._validate_entry(new)
                if cur.id != new.id:
                    raise TaskTamperError(
                        f"Task order/id mismatch ('{new.id}' vs '{cur.id}'); reordering or id mutation is forbidden."
                    )
                if (
                    cur.title != new.title
                    or cur.milestone != new.milestone
                    or list(cur.acceptance_criteria) != list(new.acceptance_criteria)
                ):
                    raise TaskTamperError(
                        f"Immutable fields tampered for task '{cur.id}'."
                    )
                if cur.status == "done" and new.status != "done":
                    raise InvalidTaskTransitionError(
                        f"Task '{cur.id}' cannot be reverted from 'done' to '{new.status}'."
                    )
                validated.append(_clone_entry(new))

            return self._write_sealed_state(validated)

    def delete_task(self, task_id: str) -> NoReturn:
        """显式拒绝删除既有任务条目。"""
        raise TaskTamperError(
            f"Deleting task '{task_id}' is strictly forbidden by Harness state rules.",
            details={"task_id": task_id},
        )

    def reorder_tasks(self, ordered_ids: Sequence[str]) -> NoReturn:
        """显式拒绝重排既有任务条目。"""
        raise TaskTamperError(
            "Reordering tasks is strictly forbidden by Harness state rules.",
            details={"ordered_ids": list(ordered_ids)},
        )
