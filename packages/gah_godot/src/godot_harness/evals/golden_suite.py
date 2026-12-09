"""Godot 4.x 黄金评测任务加载与契约校验器 (`golden_suite.py`)。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

DEFAULT_GOLDEN_TASKS_REL = Path("evals") / "golden_tasks.json"

REQUIRED_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "scene_3d",
    "scene_2d",
    "gdscript_exec",
    "visual_qa",
    "bidirectional_sync",
    "tool_search",
)


@dataclass
class GoldenTask:
    """单条 Godot Agent Harness 黄金评估任务定义。"""

    id: str
    title: str
    domain: str
    toolset: str
    action: str
    arguments: dict[str, Any] = field(default_factory=dict)
    expected_success: bool = True
    expected_behavior: str = "succeed"
    inject_silent_noop: bool = False
    force_persistent_failure: bool = False
    batch_count: int = 1
    is_homogeneous: bool = False
    approval_token: str | None = None
    seed_state: dict[str, Any] = field(default_factory=dict)
    assertions: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> GoldenTask:
        if not isinstance(raw, dict):
            raise ValueError(f"Golden task must be a JSON object, got {type(raw).__name__}.")
        task_id = raw.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError(f"Golden task missing non-empty string 'id': {raw!r}")

        title = str(raw.get("title") or task_id).strip()
        domain = str(raw.get("domain") or "scene_3d").strip()
        toolset = str(raw.get("toolset") or "scene_3d").strip()
        action = str(raw.get("action") or "set_node_3d_transform").strip()

        raw_args = raw.get("arguments")
        if raw_args is None:
            arguments: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            arguments = dict(raw_args)
        else:
            raise ValueError(f"Task '{task_id}' 'arguments' must be an object.")

        raw_seed = raw.get("seed_state")
        seed_state = dict(raw_seed) if isinstance(raw_seed, dict) else {}

        raw_assert = raw.get("assertions")
        assertions = dict(raw_assert) if isinstance(raw_assert, dict) else {}

        expected_success = bool(raw.get("expected_success", True))
        default_behavior = "succeed" if expected_success else "block_guardrail"
        expected_behavior = str(raw.get("expected_behavior") or default_behavior).strip()

        batch_count_raw = raw.get("batch_count", 1)
        if (
            isinstance(batch_count_raw, bool)
            or not isinstance(batch_count_raw, int)
            or batch_count_raw < 1
        ):
            raise ValueError(f"Task '{task_id}' invalid batch_count: {batch_count_raw!r}")

        approval = raw.get("approval_token")
        if approval is not None and not isinstance(approval, str):
            approval = str(approval)

        return cls(
            id=task_id.strip(),
            title=title,
            domain=domain,
            toolset=toolset,
            action=action,
            arguments=arguments,
            expected_success=expected_success,
            expected_behavior=expected_behavior,
            inject_silent_noop=bool(raw.get("inject_silent_noop", False)),
            force_persistent_failure=bool(raw.get("force_persistent_failure", False)),
            batch_count=batch_count_raw,
            is_homogeneous=bool(raw.get("is_homogeneous", False)),
            approval_token=approval,
            seed_state=seed_state,
            assertions=assertions,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_golden_task_list(
    raw_items: list[dict[str, Any]],
    *,
    min_tasks: int = 18,
    require_domains: bool = False,
) -> list[GoldenTask]:
    """校验 18 项黄金任务列表（数量下限、非空唯一 ID 与可选域覆盖）。"""
    if not isinstance(raw_items, list):
        raise ValueError("Golden tasks payload must be a JSON list or {'tasks': [...]}.")
    if len(raw_items) < min_tasks:
        raise ValueError(
            f"Golden suite requires >= {min_tasks} tasks, got {len(raw_items)}."
        )

    tasks: list[GoldenTask] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        task = GoldenTask.from_dict(item)
        if task.id in seen_ids:
            raise ValueError(f"Duplicate golden task ID detected: '{task.id}'.")
        seen_ids.add(task.id)
        tasks.append(task)

    if require_domains:
        corpus = json.dumps([t.to_dict() for t in tasks], ensure_ascii=False).lower()
        missing_domains = [
            kw
            for kw in REQUIRED_DOMAIN_KEYWORDS
            if kw not in corpus and kw.replace("_", " ") not in corpus
        ]
        if missing_domains:
            raise ValueError(
                f"Golden suite missing required domain keywords: {missing_domains}."
            )

    return tasks


def load_golden_tasks(
    path: str | Path | None = None,
    *,
    tasks_path: str | Path | None = None,
    min_tasks: int = 18,
    require_domains: bool = False,
) -> list[GoldenTask]:
    """从 JSON 文件加载并校验黄金评估集。"""
    resolved = tasks_path if tasks_path is not None else path
    if resolved is None:
        resolved = Path(__file__).resolve().parents[3] / DEFAULT_GOLDEN_TASKS_REL
    target = Path(resolved)
    if not target.is_file():
        raise FileNotFoundError(f"Golden tasks file not found: {target}")

    try:
        raw_text = target.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in golden tasks file '{target}': {exc}") from exc

    if isinstance(payload, dict) and "tasks" in payload:
        items = payload["tasks"]
    elif isinstance(payload, list):
        items = payload
    else:
        raise ValueError(
            f"Golden tasks file '{target}' must contain a list or object with 'tasks' key."
        )

    return validate_golden_task_list(
        items,
        min_tasks=min_tasks,
        require_domains=require_domains,
    )


class GoldenSuite:
    """黄金评估集加载与结构验证入口（别名 GoldenEvalSuite）。"""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        tasks_path: str | Path | None = None,
        min_tasks: int = 18,
        require_domains: bool = False,
    ) -> None:
        self.path = (
            Path(tasks_path if tasks_path is not None else path)
            if (tasks_path or path)
            else None
        )
        self.min_tasks = int(min_tasks)
        self.require_domains = bool(require_domains)

    def load(
        self,
        path: str | Path | None = None,
        *,
        tasks_path: str | Path | None = None,
    ) -> list[GoldenTask]:
        chosen = (
            tasks_path
            if tasks_path is not None
            else (path if path is not None else self.path)
        )
        return load_golden_tasks(
            chosen,
            min_tasks=self.min_tasks,
            require_domains=self.require_domains,
        )

    def validate(
        self,
        path: str | Path | None = None,
        *,
        tasks_path: str | Path | None = None,
    ) -> list[GoldenTask]:
        return self.load(path=path, tasks_path=tasks_path)


GoldenEvalSuite = GoldenSuite
