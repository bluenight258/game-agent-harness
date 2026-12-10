"""人工搭白模计时与多人盲评汇总工具（`gah_evals.human`）单元测试。"""

from __future__ import annotations

import ast
import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from PIL import Image
import pytest

import gah_evals.human as human_pkg
from gah_evals.human.blind_eval import (
    LOW_RATER_WARNING,
    RATING_CSV_COLUMNS,
    aggregate_ratings,
    make_blind_pack,
)
from gah_evals.human.timing import (
    VALID_ENGINES,
    record_timing,
)

TESTS_DIR = Path(__file__).resolve().parent
PKG_ROOT = TESTS_DIR.parent
REPO_ROOT = PKG_ROOT.parents[1]
HUMAN_SRC_DIR = PKG_ROOT / "src" / "gah_evals" / "human"
TEMPLATE_CSV_PATH = REPO_ROOT / "docs" / "experiments" / "human_rating_sheet_template.csv"

CONDITIONS: tuple[str, ...] = (
    "a_text",
    "b_sketch_png",
    "c_primitives",
    "d_engine_sync",
)


def _assert_clean_utf8_lf_no_tilde(path: Path) -> str:
    """断言文件为 UTF-8 无 BOM、纯 LF 换行、不含裸半角波浪号，并返回解码文本。"""
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"文件含 UTF-8 BOM：{path}"
    assert b"\r" not in raw, f"文件含 CR/CRLF 换行符：{path}"
    text = raw.decode("utf-8")
    assert "\x7e" not in text, f"文件含裸半角波浪号：{path}"
    return text


def _subprocess_env() -> dict[str, str]:
    """构造可导入 `gah_evals` 的子进程环境变量。"""
    env = dict(os.environ)
    src_paths = [
        str(PKG_ROOT / "src"),
        str(REPO_ROOT / "packages" / "gah_core" / "src"),
        str(REPO_ROOT / "packages" / "gah_ir" / "src"),
    ]
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(src_paths + ([existing] if existing else []))
    env["PYTHONUTF8"] = "1"
    return env


def _write_key_json(
    path: Path,
    mapping: dict[str, str] | None = None,
    *,
    seed: int = 2026,
) -> Path:
    """写出标准盲评密钥 JSON 文件。"""
    panel_to_condition = mapping or {
        "1": "a_text",
        "2": "b_sketch_png",
        "3": "c_primitives",
        "4": "d_engine_sync",
    }
    payload = {
        "schema_version": 1,
        "seed": seed,
        "panel_to_condition": panel_to_condition,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path.write_bytes(text.encode("utf-8"))
    return path


def _write_rating_csv(
    path: Path,
    rater_id: str,
    panel_ranks: list[tuple[str | int, int]],
    *,
    with_bom: bool = False,
    comment_header: str | None = None,
) -> Path:
    """按标准表头写出单份评审评分 CSV。"""
    lines: list[str] = []
    if comment_header:
        lines.append(f"# {comment_header}")
    lines.append("rater_id,panel_no,rank")
    for panel_no, rank in panel_ranks:
        lines.append(f"{rater_id},{panel_no},{rank}")
    content = "\n".join(lines) + "\n"
    raw = content.encode("utf-8-sig" if with_bom else "utf-8")
    path.write_bytes(raw)
    return path


def _make_sample_condition_images(base_dir: Path) -> dict[str, Path]:
    """创建 4 张不同颜色与尺寸的测试图像用于匿名拼图。"""
    base_dir.mkdir(parents=True, exist_ok=True)
    specs: list[tuple[str, tuple[int, int], tuple[int, int, int] | tuple[int, int, int, int], str]] = [
        ("a_text", (200, 120), (190, 40, 40), "RGB"),
        ("b_sketch_png", (160, 160), (40, 150, 60), "RGB"),
        ("c_primitives", (240, 135), (45, 95, 200, 220), "RGBA"),
        ("d_engine_sync", (180, 120), (210, 165, 35), "RGB"),
    ]
    paths: dict[str, Path] = {}
    for cond, size, color, mode in specs:
        img = Image.new(mode, size, color)
        img_path = base_dir / f"{cond}_capture.png"
        img.save(img_path, format="PNG")
        paths[cond] = img_path
    return paths


# ---------------------------------------------------------------------------
# 计划规定的 6 条核心测试
# ---------------------------------------------------------------------------


def test_kendall_w_perfect_agreement(tmp_path: Path) -> None:
    """3 位评审排名完全一致时，Kendall 和谐系数 W 必须等于 1.0。"""
    key_path = _write_key_json(
        tmp_path / "blind_key.json",
        {
            "1": "d_engine_sync",
            "2": "c_primitives",
            "3": "b_sketch_png",
            "4": "a_text",
        },
    )
    csv_paths = [
        _write_rating_csv(
            tmp_path / f"rater_{idx}.csv",
            f"R{idx}",
            [(1, 1), (2, 2), (3, 3), (4, 4)],
        )
        for idx in (1, 2, 3)
    ]

    result = aggregate_ratings(csv_paths, key_path)

    assert result["n_raters"] == 3
    assert math.isclose(result["kendall_w"], 1.0, abs_tol=1e-12)
    assert result["mean_rank"] == {
        "a_text": 4.0,
        "b_sketch_png": 3.0,
        "c_primitives": 2.0,
        "d_engine_sync": 1.0,
    }
    assert "warning" not in result


def test_kendall_w_known_value(tmp_path: Path) -> None:
    """3 位评审 4 个对象排名 [1,2,3,4]、[2,1,3,4]、[1,3,2,4] 时，W 必须等于 0.7778（abs_tol=1e-4）。"""
    key_path = _write_key_json(tmp_path / "blind_key.json")
    rankings = [
        ("R1", [(1, 1), (2, 2), (3, 3), (4, 4)]),
        ("R2", [(1, 2), (2, 1), (3, 3), (4, 4)]),
        ("R3", [(1, 1), (2, 3), (3, 2), (4, 4)]),
    ]
    csv_paths = [
        _write_rating_csv(tmp_path / f"{rater_id}.csv", rater_id, ranks)
        for rater_id, ranks in rankings
    ]

    result = aggregate_ratings(csv_paths, key_path)

    assert result["n_raters"] == 3
    assert math.isclose(result["kendall_w"], 0.7778, abs_tol=1e-4)
    assert math.isclose(result["mean_rank"]["a_text"], 4 / 3, abs_tol=1e-6)
    assert math.isclose(result["mean_rank"]["b_sketch_png"], 6 / 3, abs_tol=1e-6)
    assert math.isclose(result["mean_rank"]["c_primitives"], 8 / 3, abs_tol=1e-6)
    assert math.isclose(result["mean_rank"]["d_engine_sync"], 12 / 3, abs_tol=1e-6)
    assert "warning" not in result


def test_warning_when_fewer_than_three_raters(tmp_path: Path) -> None:
    """评审人数为 2 时必须含 warning='评审人数少于 3'；达到 3 人时不含该告警。"""
    key_path = _write_key_json(tmp_path / "blind_key.json")
    r1 = _write_rating_csv(tmp_path / "r1.csv", "R1", [(1, 1), (2, 2), (3, 3), (4, 4)])
    r2 = _write_rating_csv(tmp_path / "r2.csv", "R2", [(1, 2), (2, 1), (3, 3), (4, 4)])
    r3 = _write_rating_csv(tmp_path / "r3.csv", "R3", [(1, 1), (2, 2), (3, 4), (4, 3)])

    res_two = aggregate_ratings([r1, r2], key_path)
    assert res_two["n_raters"] == 2
    assert res_two.get("warning") == "评审人数少于 3"
    assert res_two["warning"] == LOW_RATER_WARNING

    res_one = aggregate_ratings([r1], key_path)
    assert res_one["n_raters"] == 1
    assert res_one.get("warning") == "评审人数少于 3"

    res_three = aggregate_ratings([r1, r2, r3], key_path)
    assert res_three["n_raters"] == 3
    assert "warning" not in res_three


def test_timing_rejects_non_positive_seconds(tmp_path: Path) -> None:
    """0、负数、NaN 与无穷大秒数在 API 与 CLI 两侧均被拒绝，且绝不写出记录文件。"""
    out_path = tmp_path / "human_graybox_timing.json"

    for bad_seconds in (0, 0.0, -5, -0.01, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            record_timing(
                engine="ue",
                scene="cyber_vault",
                participant="P01",
                seconds=bad_seconds,
                out_path=out_path,
            )
        assert not out_path.exists(), f"非法秒数 {bad_seconds!r} 不得写出记录文件"

    # CLI 侧同样必须非零退出且拒绝写出
    for bad_arg in ("0", "-5", "nan", "inf"):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "gah_evals.human.timing",
                "--engine",
                "ue",
                "--scene",
                "cyber_vault",
                "--participant",
                "P01",
                "--seconds",
                bad_arg,
                "--out",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_subprocess_env(),
            check=False,
        )
        assert proc.returncode != 0, f"CLI 对非法秒数 {bad_arg!r} 必须返回非零退出码"
        assert not out_path.exists(), f"CLI 拒绝非法秒数 {bad_arg!r} 时不得创建输出文件"


def test_timing_appends_not_overwrites(tmp_path: Path) -> None:
    """连续记录两条计时数据时两条均保留不覆盖，并正确重算汇总统计。"""
    out_path = tmp_path / "human_graybox_timing.json"

    first = record_timing(
        engine="ue",
        scene="cyber_vault",
        participant="P01",
        seconds=412,
        notes="首次手动白模",
        out_path=out_path,
    )
    assert len(first["records"]) == 1
    assert first["summary"]["count"] == 1
    assert math.isclose(first["summary"]["mean_seconds"], 412.0, abs_tol=1e-9)
    assert first["summary"]["sd_seconds"] is None

    second = record_timing(
        engine="godot",
        scene="tingyu_courtyard",
        participant="P02",
        seconds=420,
        notes="二次计时",
        out_path=out_path,
    )
    assert len(second["records"]) == 2
    assert second["records"][0]["participant"] == "P01"
    assert second["records"][0]["engine"] == "ue"
    assert math.isclose(second["records"][0]["seconds"], 412.0, abs_tol=1e-9)
    assert second["records"][1]["participant"] == "P02"
    assert second["records"][1]["engine"] == "godot"
    assert math.isclose(second["records"][1]["seconds"], 420.0, abs_tol=1e-9)

    assert second["summary"]["count"] == 2
    assert math.isclose(second["summary"]["mean_seconds"], 416.0, abs_tol=1e-6)
    expected_sd = math.sqrt(((412.0 - 416.0) ** 2 + (420.0 - 416.0) ** 2) / 1)
    assert math.isclose(second["summary"]["sd_seconds"], expected_sd, abs_tol=1e-5)

    # 校验落盘文件内容与格式规范
    raw_text = _assert_clean_utf8_lf_no_tilde(out_path)
    saved = json.loads(raw_text)
    assert len(saved["records"]) == 2
    assert saved["summary"]["count"] == 2


def test_blind_pack_deterministic_by_seed(tmp_path: Path) -> None:
    """同一 seed 两次调用生成的映射与 quad.png 逐字节完全一致，且 quad.png 为合法 PNG。"""
    img_dir = tmp_path / "inputs"
    images = _make_sample_condition_images(img_dir)

    out_a = tmp_path / "pack_a"
    out_b = tmp_path / "pack_b"
    # 故意以不同字典插入顺序传入，验证内部先 sorted(images.keys()) 再打乱
    reversed_images = {k: images[k] for k in reversed(list(images.keys()))}

    res_a = make_blind_pack(images, seed=2026, out_dir=out_a)
    res_b = make_blind_pack(reversed_images, seed=2026, out_dir=out_b)

    assert set(res_a.keys()) == {"quad", "key"}
    assert res_a["quad"].name == "quad.png"
    assert res_a["key"].name == "blind_key.json"

    quad_bytes_a = res_a["quad"].read_bytes()
    quad_bytes_b = res_b["quad"].read_bytes()
    assert quad_bytes_a == quad_bytes_b
    assert quad_bytes_a.startswith(b"\x89PNG\r\n\x1a\n")

    key_bytes_a = res_a["key"].read_bytes()
    key_bytes_b = res_b["key"].read_bytes()
    assert key_bytes_a == key_bytes_b

    key_data = json.loads(_assert_clean_utf8_lf_no_tilde(res_a["key"]))
    assert key_data["seed"] == 2026
    assert set(key_data["panel_to_condition"].keys()) == {"1", "2", "3", "4"}
    assert set(key_data["panel_to_condition"].values()) == set(CONDITIONS)

    # 使用 Pillow 校验 quad.png 完整性与合法性
    with Image.open(res_a["quad"]) as quad_img:
        quad_img.verify()
    with Image.open(res_a["quad"]) as quad_img:
        assert quad_img.format == "PNG"
        assert quad_img.width > 0 and quad_img.height > 0

    # quad.png 原始字节绝不可泄露任何条件名或源文件名
    for secret in CONDITIONS:
        assert secret.encode("utf-8") not in quad_bytes_a


# ---------------------------------------------------------------------------
# 补充边界校验、CLI 端到端与规范卫兵测试
# ---------------------------------------------------------------------------


def test_timing_validation_and_cli_roundtrip(tmp_path: Path) -> None:
    """校验引擎白名单、参与者非空、无默认秒数以及 CLI 端到端追加写入。"""
    out_path = tmp_path / "cli_timing.json"

    assert set(VALID_ENGINES) == {"ue", "godot"}

    with pytest.raises(ValueError):
        record_timing(engine="unity", scene="cyber_vault", participant="P01", seconds=100, out_path=out_path)
    with pytest.raises(ValueError):
        record_timing(engine="ue", scene="cyber_vault", participant="   ", seconds=100, out_path=out_path)
    with pytest.raises(ValueError):
        record_timing(engine="ue", scene="", participant="P01", seconds=100, out_path=out_path)
    with pytest.raises(ValueError):
        record_timing(engine="ue", scene="cyber_vault", participant="P01", seconds=True, out_path=out_path)  # type: ignore[arg-type]
    assert not out_path.exists()

    # 缺少 --seconds 必须直接报错（无任何默认秒数）
    proc_missing = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.human.timing",
            "--engine",
            "ue",
            "--scene",
            "cyber_vault",
            "--participant",
            "P01",
            "--out",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_subprocess_env(),
        check=False,
    )
    assert proc_missing.returncode != 0
    assert not out_path.exists()

    # 正常两次 CLI 调用追加写入
    for participant, secs, notes in (("P01", "412", "首测"), ("P02", "450.5", "复测")):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "gah_evals.human.timing",
                "--engine",
                "ue",
                "--scene",
                "cyber_vault",
                "--participant",
                participant,
                "--seconds",
                secs,
                "--notes",
                notes,
                "--out",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_subprocess_env(),
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stderr == "", f"正常 CLI 执行不应输出 stderr 警告：{proc.stderr!r}"
        out_json = json.loads(proc.stdout)
        assert out_json["ok"] is True
        assert "count" in out_json and "mean_seconds" in out_json and "sd_seconds" in out_json

    saved = json.loads(_assert_clean_utf8_lf_no_tilde(out_path))
    assert saved["summary"]["count"] == 2
    assert len(saved["records"]) == 2
    assert saved["records"][0]["notes"] == "首测"
    assert saved["records"][1]["notes"] == "复测"


def test_blind_pack_and_aggregate_validation_errors(tmp_path: Path) -> None:
    """校验 4 条件数量、非法排名、缺面板、重复评审 ID 与零评审等异常拦截。"""
    img_dir = tmp_path / "imgs"
    images = _make_sample_condition_images(img_dir)

    # 非 4 个条件必须报错
    three_imgs = {k: images[k] for k in CONDITIONS[:3]}
    with pytest.raises(ValueError):
        make_blind_pack(three_imgs, seed=42, out_dir=tmp_path / "bad3")

    # 缺失图像文件必须报错
    missing_imgs = dict(images)
    missing_imgs["a_text"] = tmp_path / "does_not_exist.png"
    with pytest.raises(FileNotFoundError):
        make_blind_pack(missing_imgs, seed=42, out_dir=tmp_path / "missing")

    key_path = _write_key_json(tmp_path / "key.json")

    # m == 0 必须抛 ValueError
    with pytest.raises(ValueError):
        aggregate_ratings([], key_path)

    # 重复排名
    dup_rank = _write_rating_csv(tmp_path / "dup.csv", "R1", [(1, 1), (2, 1), (3, 3), (4, 4)])
    with pytest.raises(ValueError):
        aggregate_ratings([dup_rank], key_path)

    # 越界排名
    oob_rank = _write_rating_csv(tmp_path / "oob.csv", "R1", [(1, 0), (2, 2), (3, 3), (4, 4)])
    with pytest.raises(ValueError):
        aggregate_ratings([oob_rank], key_path)

    # 缺少面板
    missing_panel = _write_rating_csv(tmp_path / "miss_panel.csv", "R1", [(1, 1), (2, 2), (3, 3)])
    with pytest.raises(ValueError):
        aggregate_ratings([missing_panel], key_path)

    # 不同 CSV 重复 rater_id
    r1a = _write_rating_csv(tmp_path / "r1a.csv", "R1", [(1, 1), (2, 2), (3, 3), (4, 4)])
    r1b = _write_rating_csv(tmp_path / "r1b.csv", "R1", [(1, 4), (2, 3), (3, 2), (4, 1)])
    with pytest.raises(ValueError):
        aggregate_ratings([r1a, r1b], key_path)

    # 空模板 CSV（无评分行）传入汇总必须报错
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_bytes(b"rater_id,panel_no,rank\n")
    with pytest.raises(ValueError):
        aggregate_ratings([empty_csv], key_path)

    # 带 BOM 与注释行的合法评审 CSV 应能正确解析
    bom_csv = _write_rating_csv(
        tmp_path / "bom_r1.csv",
        "R1",
        [(1, 1), (2, 2), (3, 3), (4, 4)],
        with_bom=True,
        comment_header="Excel 导出的带注释评审表",
    )
    res_bom = aggregate_ratings([bom_csv], key_path)
    assert res_bom["n_raters"] == 1
    assert res_bom["warning"] == "评审人数少于 3"


def test_blind_eval_cli_pack_and_aggregate(tmp_path: Path) -> None:
    """端到端校验 `python -m gah_evals.human.blind_eval pack` 与 `aggregate` 子命令。"""
    images = _make_sample_condition_images(tmp_path / "inputs")
    pack_dir = tmp_path / "pack_out"

    pack_cmd = [
        sys.executable,
        "-m",
        "gah_evals.human.blind_eval",
        "pack",
        "--seed",
        "2026",
        "--out-dir",
        str(pack_dir),
    ]
    for cond in CONDITIONS:
        pack_cmd.extend(["--image", f"{cond}={images[cond]}"])

    pack_proc = subprocess.run(
        pack_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_subprocess_env(),
        check=False,
    )
    assert pack_proc.returncode == 0, pack_proc.stderr
    assert pack_proc.stderr == "", f"blind_eval pack 不应输出 stderr 警告：{pack_proc.stderr!r}"
    pack_res = json.loads(pack_proc.stdout)
    assert Path(pack_res["quad"]).is_file()
    assert Path(pack_res["key"]).is_file()

    # 构造 3 份合法评审 CSV 并运行 aggregate 子命令
    r1 = _write_rating_csv(tmp_path / "cli_r1.csv", "R1", [(1, 1), (2, 2), (3, 3), (4, 4)])
    r2 = _write_rating_csv(tmp_path / "cli_r2.csv", "R2", [(1, 2), (2, 1), (3, 3), (4, 4)])
    r3 = _write_rating_csv(tmp_path / "cli_r3.csv", "R3", [(1, 1), (2, 3), (3, 2), (4, 4)])
    summary_out = tmp_path / "blind_summary.json"

    agg_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.human.blind_eval",
            "aggregate",
            "--key",
            str(pack_res["key"]),
            "--ratings",
            str(r1),
            str(r2),
            str(r3),
            "--out",
            str(summary_out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_subprocess_env(),
        check=False,
    )
    assert agg_proc.returncode == 0, agg_proc.stderr
    assert agg_proc.stderr == "", f"blind_eval aggregate 不应输出 stderr 警告：{agg_proc.stderr!r}"
    agg_res = json.loads(agg_proc.stdout)
    assert agg_res["n_raters"] == 3
    assert math.isclose(agg_res["kendall_w"], 0.7778, abs_tol=1e-4)
    assert "warning" not in agg_res
    assert json.loads(_assert_clean_utf8_lf_no_tilde(summary_out)) == agg_res


def test_human_rating_sheet_template_csv_clean_and_empty() -> None:
    """盲评评分表模板仅含标准表头，绝不含任何虚构真人评分行，且格式纯净。"""
    assert TEMPLATE_CSV_PATH.is_file(), f"缺少评分表模板：{TEMPLATE_CSV_PATH}"
    text = _assert_clean_utf8_lf_no_tilde(TEMPLATE_CSV_PATH)
    non_comment_lines = [
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    reader = csv.DictReader(non_comment_lines)
    assert tuple(reader.fieldnames or ()) == RATING_CSV_COLUMNS
    rows = list(reader)
    assert rows == [], "评分表模板严禁预填任何虚假真人评分行"


def test_human_package_hygiene_no_legacy_judges_and_clean_encoding() -> None:
    """校验 `gah_evals.human` 全模块不导入 `legacy_judges`、编码纯 LF 且导出完整。"""
    assert hasattr(human_pkg, "record_timing")
    assert hasattr(human_pkg, "make_blind_pack")
    assert hasattr(human_pkg, "aggregate_ratings")

    py_files = sorted(HUMAN_SRC_DIR.glob("*.py"))
    assert {p.name for p in py_files} >= {"__init__.py", "timing.py", "blind_eval.py"}

    for py_path in [*py_files, Path(__file__)]:
        source = _assert_clean_utf8_lf_no_tilde(py_path)
        tree = ast.parse(source, filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "legacy_judges" not in alias.name
            elif isinstance(node, ast.ImportFrom):
                assert "legacy_judges" not in (node.module or "")
