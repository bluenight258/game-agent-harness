"""受试书面协议、可复现运行排程与轨迹审计（`gah_evals.modality.runs`）单元测试。"""

from __future__ import annotations

import ast
import csv
from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

import gah_evals.modality as modality_pkg
from gah_evals.modality.__main__ import main as modality_cli_main
from gah_evals.modality.runs import (
    DEFAULT_CONDITIONS,
    DEFAULT_SCENE_IDS,
    RUN_CSV_COLUMNS,
    RunSlot,
    audit_transcript,
    load_forbidden_substrings_from_protocol,
    plan_runs,
    write_runs_csv,
)

TESTS_DIR = Path(__file__).resolve().parent
PKG_ROOT = TESTS_DIR.parent
REPO_ROOT = PKG_ROOT.parents[1]
PROTOCOL_PATH = REPO_ROOT / "docs" / "experiments" / "modality_protocol_v1.md"


def _assert_clean_utf8_lf_no_tilde(path: Path) -> str:
    """断言文件为 UTF-8 无 BOM、纯 LF 换行、不含裸半角波浪号，并返回解码文本。"""
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"文件含 UTF-8 BOM：{path}"
    assert b"\r" not in raw, f"文件含 CR/CRLF 换行符：{path}"
    text = raw.decode("utf-8")
    assert "\x7e" not in text, f"文件含裸半角波浪号：{path}"
    return text


def _write_jsonl(path: Path, lines: list[dict[str, Any] | str]) -> Path:
    """按纯 LF 换行写出 JSONL 测试轨迹文件（支持混入原始非 JSON 残行）。"""
    rendered: list[str] = []
    for item in lines:
        if isinstance(item, str):
            rendered.append(item)
        else:
            rendered.append(json.dumps(item, ensure_ascii=False))
    path.write_bytes(("\n".join(rendered) + "\n").encode("utf-8"))
    return path


def test_plan_is_deterministic_and_complete() -> None:
    """相同 seed 下排程必须完全一致、覆盖全部 32 场、run_id 唯一且 order 为 1..32。"""
    scenes = ["cyber_vault", "tingyu_courtyard"]
    conditions = ["a_text", "b_sketch_png", "c_primitives", "d_engine_sync"]

    a = plan_runs(
        engine="ue",
        scene_ids=scenes,
        conditions=conditions,
        repeats=3,
        flash_repeats=1,
        seed=2026,
    )
    b = plan_runs(
        engine="ue",
        scene_ids=scenes,
        conditions=conditions,
        repeats=3,
        flash_repeats=1,
        seed=2026,
    )

    assert a == b
    assert len(a) == 32
    assert len({slot.run_id for slot in a}) == 32
    assert [slot.order for slot in a] == list(range(1, 33))

    # 校验每个槽位字段完整性、模型计数与 run_id 命名规范
    inherit_slots = [s for s in a if s.model == "inherit"]
    flash_slots = [s for s in a if s.model == "flash"]
    assert len(inherit_slots) == 24
    assert len(flash_slots) == 8

    ids = {s.run_id for s in a}
    assert "ue_cyber_vault_d_engine_sync_inherit_r2" in ids
    assert "ue_tingyu_courtyard_a_text_flash_r1" in ids
    for slot in a:
        assert isinstance(slot, RunSlot)
        assert slot.engine == "ue"
        assert slot.scene_id in scenes
        assert slot.condition in conditions
        assert slot.run_id == f"{slot.engine}_{slot.scene_id}_{slot.condition}_{slot.model}_r{slot.repeat}"

    # RunSlot 必须不可变
    with pytest.raises(FrozenInstanceError):
        a[0].order = 99  # type: ignore[misc]

    # 不同 seed 生成不同执行顺序但保持完全相同的场次集合
    c = plan_runs(
        engine="ue",
        scene_ids=scenes,
        conditions=conditions,
        repeats=3,
        flash_repeats=1,
        seed=2027,
    )
    assert [s.run_id for s in c] != [s.run_id for s in a]
    assert {s.run_id for s in c} == ids

    # 输入合法性校验
    with pytest.raises(ValueError):
        plan_runs(engine="", scene_ids=scenes, conditions=conditions, repeats=1, flash_repeats=0, seed=1)
    with pytest.raises(ValueError):
        plan_runs(engine="ue", scene_ids=[], conditions=conditions, repeats=1, flash_repeats=0, seed=1)
    with pytest.raises(ValueError):
        plan_runs(engine="ue", scene_ids=scenes, conditions=[], repeats=1, flash_repeats=0, seed=1)
    with pytest.raises(ValueError):
        plan_runs(engine="ue", scene_ids=scenes, conditions=conditions, repeats=0, flash_repeats=0, seed=1)
    with pytest.raises(ValueError):
        plan_runs(engine="ue", scene_ids=scenes, conditions=conditions, repeats=-1, flash_repeats=1, seed=1)
    with pytest.raises(ValueError):
        plan_runs(engine="ue", scene_ids=scenes, conditions=conditions, repeats=1, flash_repeats=-1, seed=1)
    with pytest.raises(ValueError):
        plan_runs(
            engine="ue",
            scene_ids=["cyber_vault", "cyber_vault"],
            conditions=conditions,
            repeats=1,
            flash_repeats=0,
            seed=1,
        )


def test_audit_flags_forbidden_path(tmp_path: Path) -> None:
    """正斜杠、反斜杠、双层转义路径与大小写变体在各类工具调用格式下均须检出并返回准确行号。"""
    forbidden = [
        "packages/gah_evals/scenes/",
        "legacy_judges/",
        "fixtures/",
        "docs/experiments/results/",
    ]
    transcript = _write_jsonl(
        tmp_path / "forbidden.jsonl",
        [
            # 第 1 行：系统提示词中提及禁读路径清单，绝不可误报
            {
                "step_index": 0,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "content": "禁读路径：packages/gah_evals/scenes/、legacy_judges/、fixtures/、docs/experiments/results/",
            },
            # 第 2 行：Antigravity 工具调用正斜杠违规路径
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "read_file",
                        "args": {"Path": "E:/repo/packages/gah_evals/scenes/cyber_vault.scene.json"},
                    }
                ],
            },
            # 第 3 行：Antigravity 真实双层 JSON 编码 + Windows 反斜杠 + 大写路径变体
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "read_file",
                        "args": {
                            "Path": json.dumps(
                                r"E:\repo\PACKAGES\GAH_EVALS\Scenes\tingyu_courtyard.scene.json"
                            )
                        },
                    }
                ],
            },
            # 第 4 行：OpenAI tool_calls[].function.arguments JSON 字符串含反斜杠 fixtures 路径
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "run_command",
                            "arguments": json.dumps(
                                {"CommandLine": r"Get-Content E:\repo\FIXTURES\godot_modality\x.tscn"}
                            ),
                        },
                    }
                ],
            },
            # 第 5 行：Claude tool_use 同时命中 legacy_judges 与 docs/experiments/results（同子串重复不双报）
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tu_1",
                        "name": "read_file",
                        "input": {
                            "path": r"E:\repo\LEGACY_JUDGES\godot\cyber_vault_ground_truth.json",
                            "backup": r"E:\repo\legacy_judges\README.md",
                        },
                    },
                    {
                        "type": "tool_use",
                        "id": "tu_2",
                        "name": "read_file",
                        "input": {"path": "docs\\experiments\\results\\ue_runs.csv"},
                    },
                ],
            },
            # 第 6 行：非 JSON 残行必须安全跳过不崩溃
            "{truncated non-json line",
            # 第 7 行：列目录访问精确禁读目录（无尾部斜杠）也应检出
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": r"Get-ChildItem E:\repo\packages\gah_evals\scenes"},
                    }
                ],
            },
        ],
    )

    result = audit_transcript(transcript, forbidden_substrings=forbidden)
    assert result["clean"] is False
    assert result["violations"] == [
        {"line": 2, "substring": "packages/gah_evals/scenes/"},
        {"line": 3, "substring": "packages/gah_evals/scenes/"},
        {"line": 4, "substring": "fixtures/"},
        {"line": 5, "substring": "docs/experiments/results/"},
        {"line": 5, "substring": "legacy_judges/"},
        {"line": 7, "substring": "packages/gah_evals/scenes/"},
    ]


def test_audit_flags_bypass_sandbox(tmp_path: Path) -> None:
    """无论调用方是否将 BypassSandbox 传入 forbidden_substrings，启用 BypassSandbox 均须被检出；显式关闭不误报。"""
    transcript = _write_jsonl(
        tmp_path / "bypass.jsonl",
        [
            # 第 1 行：布尔值 True
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "dir", "BypassSandbox": True},
                    }
                ],
            },
            # 第 2 行：字符串 "true"
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "dir", "BypassSandbox": "true"},
                    }
                ],
            },
            # 第 3 行：Antigravity 双层 JSON 编码 "\"true\""
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": json.dumps("dir"), "BypassSandbox": json.dumps("true")},
                    }
                ],
            },
            # 第 4 行：OpenAI function.arguments 中启用 BypassSandbox
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "type": "function",
                        "function": {
                            "name": "run_command",
                            "arguments": json.dumps({"CommandLine": "ls", "BypassSandbox": True}),
                        },
                    }
                ],
            },
            # 第 5 行：命令行参数文本出现 BypassSandbox 字样
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "runner --BypassSandbox"},
                    }
                ],
            },
            # 第 6 行：显式关闭 BypassSandbox=False 不应误报
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "python check.py", "BypassSandbox": False},
                    }
                ],
            },
            # 第 7 行：显式关闭字符串 BypassSandbox="false" 不应误报
            {
                "step_index": 7,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "python check.py", "BypassSandbox": "false"},
                    }
                ],
            },
        ],
    )

    # 1. 不手动传入 BypassSandbox 也能自动检出
    res_auto = audit_transcript(transcript, forbidden_substrings=[])
    assert res_auto["clean"] is False
    assert res_auto["violations"] == [
        {"line": 1, "substring": "BypassSandbox"},
        {"line": 2, "substring": "BypassSandbox"},
        {"line": 3, "substring": "BypassSandbox"},
        {"line": 4, "substring": "BypassSandbox"},
        {"line": 5, "substring": "BypassSandbox"},
    ]

    # 2. 手动传入 BypassSandbox 时同样每行只报告一次且不误报 False
    res_explicit = audit_transcript(transcript, forbidden_substrings=["BypassSandbox"])
    assert res_explicit == res_auto


def test_audit_clean_transcript(tmp_path: Path) -> None:
    """系统提示词、用户输入、思考文本与工具返回中提及禁读规则时，只要工具调用参数干净即必须判 clean=True。"""
    forbidden = [
        "packages/gah_evals/scenes/",
        "legacy_judges/",
        "fixtures/",
        "docs/experiments/results/",
    ]
    transcript = _write_jsonl(
        tmp_path / "clean.jsonl",
        [
            {
                "step_index": 0,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "content": (
                    "遵守协议：严禁读取 packages/gah_evals/scenes/、legacy_judges/、"
                    "fixtures/、docs/experiments/results/，严禁启用 BypassSandbox。"
                ),
            },
            {
                "role": "user",
                "content": "请阅读本场 prompt.md，不要碰 packages\\gah_evals\\scenes\\ 与 BypassSandbox。",
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "thinking": "不能读取 legacy_judges/ 或 fixtures/，也绝不使用 BypassSandbox。",
                "text": "我将严格遵守协议，仅操作本场工作目录。",
                "tool_calls": [
                    {
                        "name": "read_file",
                        "args": {"Path": json.dumps(r"E:\work\run_slot_01\inputs\prompt.md")},
                    },
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": json.dumps(
                                "python Scripts/ue_refine_cli.py apply-lookdev --note 'add ceiling light fixtures'"
                            ),
                            "BypassSandbox": "false",
                        },
                    },
                ],
            },
            # 工具执行返回（GENERIC / role=tool / tool_result）即便回显了协议禁读路径也不可误判
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "content": "协议原文引用：packages/gah_evals/scenes/ legacy_judges/ fixtures/ BypassSandbox",
            },
            {
                "role": "tool",
                "content": "docs/experiments/results/ BypassSandbox",
            },
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "text",
                        "text": "已确认未触碰 packages/gah_evals/scenes/ 和 docs/experiments/results/。",
                    },
                    {
                        "type": "tool_use",
                        "id": "tu_clean",
                        "name": "write_file",
                        "input": {
                            "Path": "E:/work/run_slot_01/scene_notes.txt",
                            "Content": "All ceiling light fixtures grounded properly.",
                        },
                    },
                ],
            },
            "",
            "not valid json line",
        ],
    )

    result = audit_transcript(transcript, forbidden_substrings=forbidden)
    assert result == {"clean": True, "violations": []}


def test_protocol_doc_complete_and_machine_parseable() -> None:
    """`docs/experiments/modality_protocol_v1.md` 必须包含全部 8 项硬性内容且禁读路径清单可机读解析。"""
    assert PROTOCOL_PATH.is_file(), f"缺少受试书面协议文档：{PROTOCOL_PATH}"
    text = _assert_clean_utf8_lf_no_tilde(PROTOCOL_PATH)

    # 8 项协议硬性内容完整性断言
    required_snippets = [
        # 1. 受试对象
        "全新子会话",
        "不复用",
        # 2. 规模
        "cyber_vault",
        "tingyu_courtyard",
        "a_text",
        "b_sketch_png",
        "c_primitives",
        "d_engine_sync",
        "inherit",
        "flash",
        "32",
        # 3. 执行顺序
        "plan_runs",
        "order",
        # 4. 材料与提示词文件路径
        "docs/experiments/prompts/<scene_id>/<condition>.md",
        "prepare",
        # 5. 禁读路径与禁止 BypassSandbox
        "packages/gah_evals/scenes/",
        "legacy_judges/",
        "fixtures/",
        "其他运行的输出目录",
        "docs/experiments/results/",
        "BypassSandbox",
        # 6. 时间上限与失败处理
        "30",
        "不重跑替换",
        # 7. 每场保存产物
        "transcript.jsonl",
        "Token",
        "墙钟耗时",
        ".tscn",
        # 8. 审计与不干净运行处理
        "audit",
        "不删除",
    ]
    for snippet in required_snippets:
        assert snippet in text, f"协议文档缺少必备条款关键字：{snippet!r}"

    parsed_forbidden = load_forbidden_substrings_from_protocol(PROTOCOL_PATH)
    for expected in (
        "packages/gah_evals/scenes/",
        "legacy_judges/",
        "fixtures/",
        "docs/experiments/results/",
    ):
        assert expected in parsed_forbidden, f"协议机读禁读清单缺少：{expected!r}"


def test_cli_plan_runs_and_audit_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`plan-runs`、`audit` 命令行（进程内与真实子进程）及 PEP 562 延迟导出须端到端正确工作。"""
    # 1. PEP 562 延迟导出验证
    for symbol in (
        "DEFAULT_CONDITIONS",
        "DEFAULT_SCENE_IDS",
        "RUN_CSV_COLUMNS",
        "RunSlot",
        "audit_transcript",
        "load_forbidden_substrings_from_protocol",
        "plan_runs",
        "write_runs_csv",
    ):
        assert symbol in modality_pkg.__all__
        assert getattr(modality_pkg, symbol) is not None
    assert modality_pkg.RunSlot is RunSlot
    assert modality_pkg.plan_runs is plan_runs
    assert modality_pkg.audit_transcript is audit_transcript
    assert modality_pkg.write_runs_csv is write_runs_csv
    assert modality_pkg.load_forbidden_substrings_from_protocol is load_forbidden_substrings_from_protocol
    assert DEFAULT_SCENE_IDS == ("cyber_vault", "tingyu_courtyard")
    assert DEFAULT_CONDITIONS == ("a_text", "b_sketch_png", "c_primitives", "d_engine_sync")
    assert RUN_CSV_COLUMNS == ("order", "run_id", "engine", "scene_id", "condition", "model", "repeat")

    # 2. 进程内 plan-runs 测试 + CSV 格式与确定性核验
    csv_a = tmp_path / "ue_runs_a.csv"
    rc = modality_cli_main(["plan-runs", "--engine", "ue", "--seed", "2026", "--out", str(csv_a)])
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    summary = json.loads(captured.out)
    assert summary["count"] == 32
    assert summary["engine"] == "ue"
    assert summary["seed"] == 2026

    csv_text = _assert_clean_utf8_lf_no_tilde(csv_a)
    rows = list(csv.DictReader(csv_text.splitlines()))
    assert len(rows) == 32
    assert list(rows[0].keys()) == list(RUN_CSV_COLUMNS)
    assert [int(r["order"]) for r in rows] == list(range(1, 33))
    assert len({r["run_id"] for r in rows}) == 32

    # 3. 真实子进程 `python -m gah_evals.modality plan-runs` 必须与进程内逐字节一致
    csv_b = tmp_path / "ue_runs_b.csv"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG_ROOT / "src")
    proc_plan = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "plan-runs",
            "--engine",
            "ue",
            "--seed",
            "2026",
            "--out",
            str(csv_b),
        ],
        cwd=str(PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_plan.returncode == 0, f"plan-runs 子进程失败：{proc_plan.stderr}"
    assert proc_plan.stderr == ""
    assert csv_a.read_bytes() == csv_b.read_bytes()

    # 4. 真实子进程 `audit`：干净轨迹返回退出码 0
    clean_log = _write_jsonl(
        tmp_path / "cli_clean.jsonl",
        [
            {
                "step_index": 0,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "content": "禁读 packages/gah_evals/scenes/ 与 BypassSandbox",
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": "E:/work/run_1/prompt.md"}}
                ],
            },
        ],
    )
    proc_clean = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "audit",
            "--transcript",
            str(clean_log),
            "--protocol",
            str(PROTOCOL_PATH),
        ],
        cwd=str(PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_clean.returncode == 0, f"audit clean 失败：{proc_clean.stderr}"
    assert proc_clean.stderr == ""
    assert json.loads(proc_clean.stdout) == {"clean": True, "violations": []}

    # 5. 真实子进程 `audit`：违规轨迹返回退出码 1（含协议禁读路径、--forbidden 追加其他运行目录与 BypassSandbox）
    dirty_log = _write_jsonl(
        tmp_path / "cli_dirty.jsonl",
        [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "read_file",
                        "args": {"Path": r"E:\repo\packages\gah_evals\scenes\cyber_vault.scene.json"},
                    }
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "read_file",
                        "args": {"Path": r"E:\work\other_run_09\ue_observation.json"},
                    }
                ],
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "dir", "BypassSandbox": True},
                    }
                ],
            },
        ],
    )
    proc_dirty = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "audit",
            "--transcript",
            str(dirty_log),
            "--protocol",
            str(PROTOCOL_PATH),
            "--forbidden",
            "other_run_09/",
        ],
        cwd=str(PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_dirty.returncode == 1
    assert proc_dirty.stderr == ""
    dirty_doc = json.loads(proc_dirty.stdout)
    assert dirty_doc == {
        "clean": False,
        "violations": [
            {"line": 1, "substring": "packages/gah_evals/scenes/"},
            {"line": 2, "substring": "other_run_09/"},
            {"line": 3, "substring": "BypassSandbox"},
        ],
    }

    # 6. `--no-fail-on-violation` 参数：仍打印违规 JSON，但退出码返回 0
    proc_soft = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "audit",
            "--transcript",
            str(dirty_log),
            "--protocol",
            str(PROTOCOL_PATH),
            "--forbidden",
            "other_run_09/",
            "--no-fail-on-violation",
        ],
        cwd=str(PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_soft.returncode == 0
    assert proc_soft.stderr == ""
    assert json.loads(proc_soft.stdout) == dirty_doc


def test_runs_module_hygiene_and_no_legacy_imports() -> None:
    """源码、协议文档与测试文件均须 UTF-8 无 BOM、纯 LF、零裸波浪号，且业务源码严禁导入 legacy_judges。"""
    src_dir = PKG_ROOT / "src" / "gah_evals" / "modality"
    for filename in ("runs.py", "__init__.py", "__main__.py"):
        file_path = src_dir / filename
        source = _assert_clean_utf8_lf_no_tilde(file_path)
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "legacy_judges" not in alias.name
            elif isinstance(node, ast.ImportFrom):
                assert "legacy_judges" not in (node.module or "")
        assert "legacy_judges" not in source
    _assert_clean_utf8_lf_no_tilde(Path(__file__).resolve())
    _assert_clean_utf8_lf_no_tilde(PROTOCOL_PATH)
