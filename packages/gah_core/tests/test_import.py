"""验证 gah_core 核心包可正常导入且版本号符合预期。"""

from __future__ import annotations

import gah_core


def test_import_gah_core() -> None:
    """验证导入 gah_core 成功且 __version__ 为 0.1.0。"""
    assert gah_core.__version__ == "0.1.0"
