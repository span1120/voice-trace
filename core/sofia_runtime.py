"""SOFIA-RawNet2 歌声专项运行时：只加载论文开源的单分支 RawNet2 专家。

权重与结构对应 homura23/SOFIA 的 `config/sofia_v1_rawnet.yaml`：
  RawNet2(ASVspoof2019 预训练, epoch_49.pth) → 1024 维嵌入
  → L2 normalize → BranchProjector(1024→256) → FusionNetwork(256→512→256, L2)
  → SoftmaxHead(256→2)，label 1 = AI 合成歌曲。

不依赖 SOFIA 完整仓库，只动态加载 `models/SOFIA/model.py` 中的 RawNet 定义。
"""
from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

log = logging.getLogger("voicetrace.sofia")


class _BranchProjector(nn.Module):
    def __init__(self, in_dim: int = 1024, out_dim: int = 256, dropout: float = 0.1) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, out_dim),
            nn.LayerNorm(out_dim),
            nn.GELU(),
            nn.Dropout(dropout),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class _FusionNetwork(nn.Module):
    def __init__(self, in_dim: int = 256, hidden: int = 512, out_dim: int = 256, dropout: float = 0.1) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden),
            nn.LayerNorm(hidden),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden, out_dim),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class _SoftmaxHead(nn.Module):
    def __init__(self, in_dim: int = 256, num_classes: int = 2) -> None:
        super().__init__()
        self.fc = nn.Linear(in_dim, num_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.fc(x)


def _load_rawnet_class(model_py: Path):
    spec = importlib.util.spec_from_file_location("voicetrace_sofia_rawnet", str(model_py))
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 RawNet 定义：{model_py}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["voicetrace_sofia_rawnet"] = mod
    spec.loader.exec_module(mod)
    return getattr(mod, "RawNet")


class SofiaRawNet:
    """输入 (N, 64600) 16 kHz 人声窗口，输出 P(AI 合成歌曲)。"""

    def __init__(self, sofia_dir: Path, device: str | torch.device, batch_size: int = 8) -> None:
        self.dir = Path(sofia_dir)
        self.device = torch.device(device)
        self.batch_size = batch_size
        self._load()

    def _load(self) -> None:
        import yaml

        d = self.dir
        ckpt_path = d / "sofia_rawnet.pt"
        rawnet_path = d / "epoch_49.pth"
        model_py = d / "model.py"
        cfg_path = d / "model_config_RawNet.yaml"
        for p in (ckpt_path, rawnet_path, model_py, cfg_path):
            if not p.exists():
                raise FileNotFoundError(f"SOFIA 缺少文件：{p.name}")

        d_args: dict[str, Any] = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))["model"]
        # RawNet.__init__ 会原地修改 filts[2][0]，复制一份避免副作用
        d_args = {**d_args, "filts": [list(x) if isinstance(x, list) else x for x in d_args["filts"]]}
        RawNet = _load_rawnet_class(model_py)
        self.rawnet = RawNet(d_args=d_args, device=self.device).to(self.device)
        try:
            state = torch.load(str(rawnet_path), map_location="cpu", weights_only=False)
        except TypeError:
            state = torch.load(str(rawnet_path), map_location="cpu")
        if isinstance(state, dict):
            state = state.get("state_dict") or state.get("model_state_dict") or state
        state = {k.replace("module.", "", 1) if k.startswith("module.") else k: v for k, v in state.items()}
        missing, unexpected = self.rawnet.load_state_dict(state, strict=False)
        if missing or unexpected:
            log.warning("SOFIA RawNet state: missing=%d unexpected=%d", len(missing), len(unexpected))
            if len(missing) > 4:
                raise RuntimeError(f"RawNet 权重不匹配：缺失 {len(missing)} 个参数（示例 {missing[:4]}）")
        self.rawnet.eval()

        self.projector = _BranchProjector(1024, 256, 0.1).to(self.device)
        self.fusion = _FusionNetwork(256, 512, 256, 0.1).to(self.device)
        self.head = _SoftmaxHead(256, 2).to(self.device)
        try:
            ck = torch.load(str(ckpt_path), map_location="cpu", weights_only=False)
        except TypeError:
            ck = torch.load(str(ckpt_path), map_location="cpu")
        self.projector.load_state_dict({k.replace("projectors.rawnet.", ""): v for k, v in ck["fusion"].items() if k.startswith("projectors.rawnet.")})
        self.fusion.load_state_dict({k.replace("fusion.", ""): v for k, v in ck["fusion"].items() if k.startswith("fusion.")})
        self.head.load_state_dict(ck["head"])
        for m in (self.projector, self.fusion, self.head):
            m.eval()
        log.info("SOFIA-RawNet2 已加载（epoch=%s）", ck.get("epoch"))

    @torch.inference_mode()
    def predict(self, windows: np.ndarray) -> np.ndarray:
        arr = np.asarray(windows, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr[None, :]
        n = arr.shape[0]
        out: list[np.ndarray] = []
        for i in range(0, n, self.batch_size):
            w = arr[i:i + self.batch_size].astype(np.float64)
            # 与 SOFIA 预处理一致：peak normalize（每个窗口独立归一化到 1.0）
            peak = np.max(np.abs(w), axis=1, keepdims=True)
            w = (w / np.clip(peak, 1e-9, None)).astype(np.float32)
            x = torch.from_numpy(w).to(self.device)
            _, emb = self.rawnet(x, return_embedding=True)  # [B, 1024]
            z = F.normalize(emb.float(), dim=1, eps=1e-6)
            z = self.projector(z)
            z = self.fusion(z)
            z = F.normalize(z, dim=1, eps=1e-6)
            logits = self.head(z)
            probs = torch.softmax(logits.float(), dim=1)[:, 1]  # label 1 = AI 合成歌曲
            out.append(probs.detach().cpu().numpy())
        return np.concatenate(out).astype(np.float64) if out else np.zeros(0, dtype=np.float64)


def load_raw_net_sofia(sofia_dir: Path, device: str | torch.device) -> SofiaRawNet:
    return SofiaRawNet(sofia_dir, device)