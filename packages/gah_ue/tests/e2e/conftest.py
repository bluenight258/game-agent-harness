"""Shared pytest configuration and opaque-box isolation fixtures for tests/e2e."""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"

if SRC_ROOT.is_dir() and str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

UE5_ROOT = Path(r"C:\UE58")
UNREAL_EDITOR_CMD = UE5_ROOT / "Engine" / "Binaries" / "Win64" / "UnrealEditor-Cmd.exe"
UBT_EXE = UE5_ROOT / "Engine" / "Binaries" / "DotNET" / "UnrealBuildTool" / "UnrealBuildTool.exe"
UE_PYTHON = UE5_ROOT / "Engine" / "Binaries" / "ThirdParty" / "Python3" / "Win64" / "python.exe"
HOST_PYTHON = Path(r".\.venv\Scripts\python.exe")

REQUIRED_UE5_PLUGINS = (
    "PythonScriptPlugin",
    "EditorScriptingUtilities",
    "RemoteControl",
    "ModelContextProtocol",
)

FEATURE_DESCRIPTIONS = {
    "f01": "F-01 Five-layer orchestration and schema/intent validation",
    "f02": "F-02 Multi-route UE5 adapters (Sim, Headless, LiveBridge)",
    "f03": "F-03 Single-channel FIFO serial command dispatcher",
    "f04": "F-04 Transaction undo and dirty package persistence middleware",
    "f05": "F-05 Silent no-op write-readback verifier",
    "f06": "F-06 Risk tier gate, /Source/ lock, ASK gate, budgets & breaker",
    "f07": "F-07 Persistent disk state and cold-reset engine",
    "f08": "F-08 Tool Search meta-tools and 4-level Blueprint serialization",
    "f09": "F-09 Hidden system tools HTTP channel (0 MCP tokens)",
    "f10": "F-10 Source control and OFPA lock enforcement",
    "f11": "F-11 Dual-track C++ build router and shared build lease",
    "f12": "F-12 500-line thread-safe log ring and external process watchdog",
    "f13": "F-13 Four-layer automated verification gate pipeline",
    "f14": "F-14 AAIF AGENTS.md, SKILL.md bundles, docs & validator",
    "f15": "F-15 Golden eval suite and reproducible ablation runner",
    "f16": "F-16 Paper methodology, ADRs and code/results consistency",
}


def _ensure_src_sys_path() -> None:
    if not SRC_ROOT.is_dir():
        return
    src_str = str(SRC_ROOT)
    src_norm = os.path.normcase(os.path.abspath(src_str))
    sys.path[:] = [
        p for p in sys.path if os.path.normcase(os.path.abspath(p)) != src_norm
    ]
    sys.path.insert(0, src_str)
    existing_pp = os.environ.get("PYTHONPATH", "")
    pp_entries = [p for p in existing_pp.split(os.pathsep) if p] if existing_pp else []
    filtered_pp = [
        p for p in pp_entries if os.path.normcase(os.path.abspath(p)) != src_norm
    ]
    os.environ["PYTHONPATH"] = os.pathsep.join([src_str, *filtered_pp])


_ensure_src_sys_path()


def _is_ue5_live_enabled(config: pytest.Config) -> bool:
    cli_flag = bool(config.getoption("--run-ue5-live", default=False))
    env_flag = os.environ.get("UE5_E2E_LIVE", "").strip() == "1"
    return cli_flag or env_flag


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-ue5-live",
        action="store_true",
        default=False,
        help="Execute @pytest.mark.ue5_live tests against real C:\\UE58\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe",
    )


def pytest_configure(config: pytest.Config) -> None:
    _ensure_src_sys_path()
    markers = [
        "selfcheck: E2E harness infrastructure self-check meta-tests (no src/ue_harness dependency)",
        "tier1: Tier 1 Category-Partition E2E tests (F-01..F-16)",
        "tier2: Tier 2 Boundary Value Analysis E2E tests (F-01..F-16)",
        "tier3: Tier 3 Cross-Feature Pairwise Combinatorial E2E tests",
        "tier4: Tier 4 Real-World Application Scenario E2E tests",
        "ue5_live: Requires real C:\\UE58 UnrealEditor-Cmd.exe execution (opt-in via --run-ue5-live or UE5_E2E_LIVE=1)",
    ]
    for marker_name, desc in FEATURE_DESCRIPTIONS.items():
        markers.append(f"{marker_name}: {desc}")
    for line in markers:
        config.addinivalue_line("markers", line)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _is_ue5_live_enabled(config):
        return
    skip_live = pytest.mark.skip(
        reason="Pass --run-ue5-live or set UE5_E2E_LIVE=1 to execute real UE 5.8.4 tests"
    )
    for item in items:
        if item.get_closest_marker("ue5_live") is not None:
            item.add_marker(skip_live)


def pytest_runtest_setup(item: pytest.Item) -> None:
    _ensure_src_sys_path()
    if item.get_closest_marker("ue5_live") is not None and _is_ue5_live_enabled(item.config):
        if not UNREAL_EDITOR_CMD.is_file():
            pytest.fail(
                f"Live UE5 execution requested (--run-ue5-live / UE5_E2E_LIVE=1), "
                f"but UnrealEditor-Cmd.exe is missing at: {UNREAL_EDITOR_CMD}",
                pytrace=False,
            )


@pytest.fixture(scope="session", autouse=True)
def _isolate_loopback_proxy_env() -> Iterator[None]:
    """Ensure 127.0.0.1/localhost E2E traffic bypasses host HTTP/HTTPS proxies."""
    proxy_keys = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy")
    no_proxy_keys = ("NO_PROXY", "no_proxy")
    saved: dict[str, str | None] = {
        k: os.environ.get(k) for k in (*proxy_keys, *no_proxy_keys)
    }
    for key in proxy_keys:
        os.environ.pop(key, None)
    for key in no_proxy_keys:
        existing = [x.strip() for x in os.environ.get(key, "").split(",") if x.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in existing:
                existing.append(host)
        os.environ[key] = ",".join(existing)
    try:
        yield
    finally:
        for key, prev in saved.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Return the ue5_agent_harness workspace root path."""
    return REPO_ROOT


@pytest.fixture(scope="function")
def isolated_workspace(tmp_path: Path) -> Path:
    """Create an isolated temporary UE5 + harness workspace on disk."""
    ws = tmp_path / "ws"
    (ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
    (ws / "Source" / "HarnessSandbox").mkdir(parents=True, exist_ok=True)
    (ws / "Content" / "__ExternalActors__" / "Maps" / "WP" / "A" / "B1").mkdir(
        parents=True, exist_ok=True
    )
    (ws / "Content" / "__ExternalObjects__" / "Maps" / "WP" / "C" / "D2").mkdir(
        parents=True, exist_ok=True
    )
    (ws / "Config").mkdir(parents=True, exist_ok=True)
    (ws / "Saved" / "Logs").mkdir(parents=True, exist_ok=True)

    (ws / "Config" / "DefaultEngine.ini").write_text(
        "[/Script/Engine.Engine]\n"
        "+ActiveGameNameRedirects=(OldGameName=\"TP_BlankBP\",NewGameName=\"/Script/HarnessSandbox\")\n"
        "[/Script/RemoteControlCommon.RemoteControlSettings]\n"
        "bAllowConsoleCommandRemoteExecution=True\n",
        encoding="utf-8",
    )

    uproject_payload = {
        "FileVersion": 3,
        "EngineAssociation": "5.8",
        "Category": "",
        "Description": "Isolated E2E HarnessSandbox project",
        "Plugins": [{"Name": name, "Enabled": True} for name in REQUIRED_UE5_PLUGINS],
    }
    (ws / "HarnessSandbox.uproject").write_text(
        json.dumps(uproject_payload, indent=2),
        encoding="utf-8",
    )
    return ws


@pytest.fixture(scope="function")
def free_loopback_port() -> Iterator[int]:
    """Allocate an ephemeral free TCP port bound strictly to 127.0.0.1."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    finally:
        sock.close()
    yield port


@pytest.fixture(scope="session")
def e2e_schema_validators() -> SimpleNamespace:
    """Independent jsonschema validators derived from PROJECT.md contracts."""
    from tests.e2e._e2e_helpers import build_schema_validators

    return build_schema_validators()


@pytest.fixture(scope="session")
def ue5_paths(pytestconfig: pytest.Config) -> SimpleNamespace:
    """Read-only UE 5.8.4 and host Python paths."""
    return SimpleNamespace(
        ue5_root=UE5_ROOT,
        unreal_editor_cmd=UNREAL_EDITOR_CMD,
        ubt_exe=UBT_EXE,
        ue_python=UE_PYTHON,
        host_python=HOST_PYTHON,
        live_enabled=_is_ue5_live_enabled(pytestconfig),
    )
