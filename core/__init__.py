"""声鉴 VoiceTrace 核心包。

macOS 上默认允许 PyTorch MPS 自动回退到 CPU 算子，必须在导入 torch 之前设置。
"""
from __future__ import annotations

import os
import sys

if sys.platform == "darwin":
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
