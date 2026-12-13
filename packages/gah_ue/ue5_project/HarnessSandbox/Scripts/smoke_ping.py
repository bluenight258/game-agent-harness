"""最小 UE 5.8.4 无头实机 Smoke Ping 脚本。"""

from __future__ import annotations

import json
from pathlib import Path
import sys


def main() -> None:
    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    import unreal  # type: ignore[import-not-found]
    from harness_ue_payloads import ping_state

    payload = ping_state()
    payload["uproject_dir"] = scripts_dir.parent.relative_to(scripts_dir.parents[2]).as_posix()
    out_file = scripts_dir.parent / "Saved" / "smoke_ping_result.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    unreal.log("UE_HARNESS_SMOKE_OK:" + json.dumps(payload, ensure_ascii=False))
    print("UE_HARNESS_SMOKE_OK:" + json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
