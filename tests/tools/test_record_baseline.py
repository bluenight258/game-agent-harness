"""测试 tools.record_baseline 中的 pytest 汇总解析逻辑。"""

from __future__ import annotations

import pytest

from tools.record_baseline import parse_pytest_collected, parse_pytest_summary


def test_parse_full_summary() -> None:
    """验证完整汇总行（含 passed/skipped/deselected/xfailed）的解析与缺省零值。"""
    s = "== 1490 passed, 12 skipped, 6 deselected, 1 xfailed in 312.40s =="
    r = parse_pytest_summary(s)
    assert r["passed"] == 1490 and r["skipped"] == 12 and r["deselected"] == 6 and r["xfailed"] == 1
    assert r["failed"] == 0 and r["errors"] == 0 and r["xpassed"] == 0


def test_parse_failed_and_errors() -> None:
    """验证无两侧等号装饰及复数 errors 的解析。"""
    r = parse_pytest_summary("3 failed, 190 passed, 2 errors in 40.1s")
    assert (r["failed"], r["passed"], r["errors"]) == (3, 190, 2)


def test_parse_rejects_text_without_summary() -> None:
    """验证不包含合法 pytest 汇总行时抛出 ValueError。"""
    with pytest.raises(ValueError):
        parse_pytest_summary("no summary here")


def test_parse_singular_error_xpassed_and_warnings() -> None:
    """验证兼容单数 1 error、xpassed，并自动忽略 warning/warnings 非计数字段。"""
    s = "==== 180 passed, 2 xpassed, 1 warning, 1 error in 12.05s ===="
    r = parse_pytest_summary(s)
    assert r == {
        "passed": 180,
        "failed": 0,
        "skipped": 0,
        "deselected": 0,
        "xfailed": 0,
        "xpassed": 2,
        "errors": 1,
    }


def test_parse_multiline_ansi_and_hms_duration() -> None:
    """验证多行输出取最后一条汇总行，且兼容 ANSI 颜色码与超 60 秒的时分秒括号。"""
    stdout = "\n".join(
        [
            "........................................ [ 50%]",
            "........................................ [100%]",
            "=========================== short test summary info ===========================",
            "SKIPPED [2] tests/test_live.py:10: live engine not running",
            "\x1b[32m================== \x1b[1m1506 passed\x1b[0m\x1b[32m, 2 skipped, 4 warnings in 65.23s (0:01:05) ==================\x1b[0m",
            "",
        ]
    )
    r = parse_pytest_summary(stdout)
    assert r["passed"] == 1506
    assert r["skipped"] == 2
    assert r["failed"] == 0
    assert r["errors"] == 0


@pytest.mark.parametrize(
    "bad_text",
    [
        "",
        "   \n  ",
        "== no tests ran in 0.01s ==",
        "processed 15 items in 2.30s",
        "10 apples, 2 oranges in 1.00s",
    ],
)
def test_parse_rejects_invalid_or_empty_outputs(bad_text: str) -> None:
    """验证空文本、无测试运行或伪汇总行均被拒绝。"""
    with pytest.raises(ValueError):
        parse_pytest_summary(bad_text)


@pytest.mark.parametrize(
    ("collect_stdout", "expected_total"),
    [
        ("collected 1508 items\n", 1508),
        ("tests/test_a.py::test_1\n\n195 tests collected in 0.25s\n", 195),
        ("1502/1508 tests collected (6 deselected) in 0.40s\n", 1508),
    ],
)
def test_parse_pytest_collected_formats(collect_stdout: str, expected_total: int) -> None:
    """验证兼容 pytest 默认与 -q 模式的 --collect-only 收集计数行。"""
    assert parse_pytest_collected(collect_stdout) == expected_total

