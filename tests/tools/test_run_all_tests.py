"""测试 tools.run_all_tests 中的基线对比与分包测试汇总逻辑。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from tools.run_all_tests import (
    PACKAGE_ORDER,
    PACKAGE_REL_DIRS,
    compare_with_baseline,
    load_package_baselines,
    main,
)


def test_fewer_passed_is_reported() -> None:
    """验证通过数少于基线时产生包含当前值与基线值的问题描述。"""
    issues = compare_with_baseline({"passed": 1400, "failed": 0, "errors": 0}, {"passed": 1490})
    assert len(issues) == 1 and "1400" in issues[0] and "1490" in issues[0]


def test_failures_are_reported_even_if_passed_matches() -> None:
    """验证即使通过数达标，failed 与 errors 也分别独立产生问题项。"""
    issues = compare_with_baseline({"passed": 1490, "failed": 2, "errors": 1}, {"passed": 1490})
    assert len(issues) == 2


def test_clean_run_has_no_issues() -> None:
    """验证通过数不少于基线且零失败零错误时返回空列表。"""
    assert compare_with_baseline({"passed": 1491, "failed": 0, "errors": 0}, {"passed": 1490}) == []


def test_all_three_faults_produce_three_issues() -> None:
    """验证通过数不足、存在失败与存在错误同时发生时产生三条问题。"""
    issues = compare_with_baseline({"passed": 10, "failed": 1, "errors": 2}, {"passed": 20})
    assert len(issues) == 3


def test_cli_only_core_passes_with_mocked_subprocess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """验证 --only core 只调用 core 包目录的 pytest 并打印汇总表返回 0。"""
    core_dir = tmp_path / "packages" / "gah_core"
    core_dir.mkdir(parents=True)
    baseline_path = tmp_path / "docs" / "baseline" / "baseline_v0.5.json"
    baseline_path.parent.mkdir(parents=True)
    baseline_path.write_text(
        json.dumps(
            {
                "ue": {"summary": {"passed": 1506, "failed": 0, "skipped": 2, "errors": 0}},
                "godot": {"summary": {"passed": 195, "failed": 0, "skipped": 0, "errors": 0}},
            }
        ),
        encoding="utf-8",
    )

    called_cwds: list[Path] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        called_cwds.append(Path(str(kwargs["cwd"])))
        assert "-q" in cmd and "no:cacheprovider" in cmd
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout="1 passed in 0.05s\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = main(["--only", "core", "--repo-root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 0
    assert called_cwds == [core_dir]
    assert "core" in out


def test_cli_unparseable_pytest_output_returns_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """验证子进程输出无法解析出 pytest 汇总行时记录问题并返回退出码 1。"""
    core_dir = tmp_path / "packages" / "gah_core"
    core_dir.mkdir(parents=True)
    baseline_path = tmp_path / "docs" / "baseline" / "baseline_v0.5.json"
    baseline_path.parent.mkdir(parents=True)
    baseline_path.write_text(
        json.dumps(
            {
                "ue": {"summary": {"passed": 1506}},
                "godot": {"summary": {"passed": 195}},
            }
        ),
        encoding="utf-8",
    )

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=2,
            stdout="INTERNALERROR> collection crashed before summary\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = main(["--only", "core", "--repo-root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 1
    assert "core" in out


def test_package_order_and_rel_dirs_include_ir_and_evals() -> None:
    """验证分包顺序与相对目录映射包含 core、ir、evals、ue、godot 五个包。"""
    assert PACKAGE_ORDER == ("core", "ir", "evals", "ue", "godot")
    assert PACKAGE_REL_DIRS == {
        "core": "packages/gah_core",
        "ir": "packages/gah_ir",
        "evals": "packages/gah_evals",
        "ue": "packages/gah_ue",
        "godot": "packages/gah_godot",
    }


def test_load_package_baselines_defaults_for_ir_and_evals(tmp_path: Path) -> None:
    """验证 baseline_v0.5.json 缺少 ir 与 evals 时回退到至少 1 条测试通过的默认基线。"""
    baseline_path = tmp_path / "baseline_v0.5.json"
    baseline_path.write_text(
        json.dumps(
            {
                "ue": {"summary": {"passed": 1506, "failed": 0, "skipped": 2, "errors": 0}},
                "godot": {"summary": {"passed": 195, "failed": 0, "skipped": 0, "errors": 0}},
            }
        ),
        encoding="utf-8",
    )
    baselines = load_package_baselines(baseline_path)
    assert baselines["core"] == {"passed": 1}
    assert baselines["ir"] == {"passed": 1}
    assert baselines["evals"] == {"passed": 1}
    assert compare_with_baseline({"passed": 0, "failed": 0, "errors": 0}, baselines["ir"]) != []
    assert compare_with_baseline({"passed": 1, "failed": 0, "errors": 0}, baselines["ir"]) == []


@pytest.mark.parametrize(
    ("pkg_key", "pkg_folder"),
    [("ir", "gah_ir"), ("evals", "gah_evals")],
)
def test_cli_only_ir_and_evals_pass_with_mocked_subprocess(
    pkg_key: str,
    pkg_folder: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """验证 --only ir 与 --only evals 分别只执行对应子包目录的 pytest 并合格返回 0。"""
    target_dir = tmp_path / "packages" / pkg_folder
    target_dir.mkdir(parents=True)
    baseline_path = tmp_path / "docs" / "baseline" / "baseline_v0.5.json"
    baseline_path.parent.mkdir(parents=True)
    baseline_path.write_text(
        json.dumps(
            {
                "ue": {"summary": {"passed": 1506}},
                "godot": {"summary": {"passed": 195}},
            }
        ),
        encoding="utf-8",
    )

    called_cwds: list[Path] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        called_cwds.append(Path(str(kwargs["cwd"])))
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout="4 passed in 0.04s\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = main(["--only", pkg_key, "--repo-root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 0
    assert called_cwds == [target_dir]
    assert pkg_key in out


def test_cli_all_five_packages_detects_baseline_regression(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """验证默认按 core、ir、evals、ue、godot 顺序依次执行，且任一包低于基线时退出码为 1。"""
    for rel in (
        "packages/gah_core",
        "packages/gah_ir",
        "packages/gah_evals",
        "packages/gah_ue",
        "packages/gah_godot",
    ):
        (tmp_path / rel).mkdir(parents=True)
    baseline_path = tmp_path / "docs" / "baseline" / "baseline_v0.5.json"
    baseline_path.parent.mkdir(parents=True)
    baseline_path.write_text(
        json.dumps(
            {
                "ue": {"summary": {"passed": 1506, "failed": 0, "skipped": 2, "errors": 0}},
                "godot": {"summary": {"passed": 195, "failed": 0, "skipped": 0, "errors": 0}},
            }
        ),
        encoding="utf-8",
    )

    mock_outputs = {
        "gah_core": "1 passed in 0.03s\n",
        "gah_ir": "8 passed in 0.04s\n",
        "gah_evals": "3 passed in 0.05s\n",
        "gah_ue": "1505 passed, 3 skipped in 10.00s\n",
        "gah_godot": "195 passed in 2.00s\n",
    }
    visited_order: list[str] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        cwd_path = Path(str(kwargs["cwd"]))
        visited_order.append(cwd_path.name)
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=mock_outputs[cwd_path.name],
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = main(["--repo-root", str(tmp_path)])
    out = capsys.readouterr().out

    assert visited_order == ["gah_core", "gah_ir", "gah_evals", "gah_ue", "gah_godot"]
    assert rc == 1
    assert "1505" in out and "1506" in out

