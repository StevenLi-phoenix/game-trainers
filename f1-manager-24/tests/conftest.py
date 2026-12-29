import os
from pathlib import Path

import pytest

# 真实存档的只读副本（自备，不入库）；没有就跳过。测试永远不碰游戏目录。
SAMPLES = Path(os.environ.get("F1M24_SAMPLES", Path(__file__).parent / "samples"))
NAMES = ["autosave.sav", "save0.sav", "save1.sav", "save2.sav"]


@pytest.fixture(params=NAMES)
def sample(request):
    p = SAMPLES / request.param
    if not p.is_file():
        pytest.skip(f"缺少样本 {p}")
    return p
