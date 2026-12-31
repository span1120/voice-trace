"""多模型加载与滑窗推理封装。

模型清单：
- AASIST4（W2V-BERT 2.0 + AASIST 图注意力）——主判别器
- Spectra-AASIST3（XLS-R 300M + KAN-AASIST）——独立骨干复核
- AST-ASVspoof5（Audio Spectrogram Transformer）——频谱图架构第三意见
- AST-AudioSet（MIT AST）——内容理解 / 语音 vs 歌声路由
- AST-Music-60s（AI-Music-Detection）——整曲 AI 音乐生成检测（歌曲辅助视角）
- WavLM-Base-Plus-SV——片段级说话人向量（一致性/拼接辅助取证）
- SOFIA-RawNet2（可选，歌声专项）——见 singing.py
"""
from __future__ import annotations

import gc
import importlib.util
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import torch
import torch.nn.functional as F

from . import device as device_utils
from .config import (
    AASIST4_DIR,
    AASIST4_THRESHOLD,
    AASIST4_T,
    AST_SPOOF_DIR,
    AST_MUSIC_DIR,
    AUDIOSET_DIR,
    ENCODER_MAX_SAMPLES,
    HOP_SECONDS,
    MAX_WINDOWS,
    MODEL_CARDS,
    SPECTRA_DIR,
    SPECTRA_T,
    SPECTRA_THRESHOLD,
    SR,
    WAVLM_SV_DIR,
    WIN_SAMPLES,
)

log = logging.getLogger("voicetrace.models")


def sigmoid(x: float) -> float:
    x = float(np.clip(x, -40, 40))
    return 1.0 / (1.0 + float(np.exp(-x)))


def calibrate_p_fake(score: float, threshold: float, temperature: float) -> float:
    """把 bona fide logit 校准为 AI 概率：score==threshold 时恰为 0.5。"""
    return sigmoid((threshold - score) / temperature)


def make_window_starts(n_samples: int, hop_seconds: float = HOP_SECONDS,
                       win_samples: int = WIN_SAMPLES, max_windows: int = MAX_WINDOWS) -> tuple[list[int], bool]:
    """返回窗口起点列表（样本下标）与是否做了长音频抽样。"""
    hop = int(round(hop_seconds * SR))
    if n_samples <= win_samples:
        return [0], False
    starts = list(range(0, n_samples - win_samples + 1, hop))
    last = n_samples - win_samples
    if starts[-1] != last:
        starts.append(last)
    sampled = False
    if len(starts) > max_windows:
        idx = np.linspace(0, len(starts) - 1, max_windows).round().astype(int)
        starts = sorted(set(int(starts[i]) for i in idx))
        sampled = True
    return starts, sampled


def slice_windows(audio: np.ndarray, starts: list[int], win_samples: int = WIN_SAMPLES) -> np.ndarray:
    """按起点切窗；不足一窗时循环补齐（与 AASIST4 官方预处理一致）。"""
    n = len(audio)
    out = np.zeros((len(starts), win_samples), dtype=np.float32)
    for i, s in enumerate(starts):
        if n >= win_samples:
            seg = audio[s:s + win_samples]
            out[i, : len(seg)] = seg
        else:
            reps = win_samples // max(n, 1) + 1
            seg = np.tile(audio, reps)[:win_samples]
            out[i] = seg
    return out


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载模块：{path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class ModelManager:
    def __init__(self) -> None:
        info = device_utils.gpu_info(torch)
        self.cuda_available = bool(info.get("cuda_available"))
        self.mps_available = bool(info.get("mps_available"))
        self.gpu_available = bool(info.get("gpu_available"))
        self.gpu_name = str(info.get("gpu_name") or "CPU")
        self.gpu_vram_mb = int(info.get("gpu_vram_mb") or 0)
        self.memory_label = str(info.get("memory_label") or "显存")
        # 完整版默认自动（CUDA 优先，其次 Apple MPS，最后 CPU）；可用 VOICETRACE_DEVICE=cpu 强制 CPU
        pref = os.environ.get("VOICETRACE_DEVICE", "auto")
        try:
            backend = device_utils.resolve_device(pref, torch, strict=False)
        except Exception:  # noqa: BLE001
            backend = "cpu"
        self.device = torch.device(backend)
        self._cache: dict[str, Any] = {}
        self.errors: dict[str, str] = {}
        self.load_seconds: dict[str, float] = {}
        self._loading: set[str] = set()

    # ------------------------------------------------------------------ #
    # 设备切换（CPU / CUDA / MPS）——切换后清空模型缓存，下次推理按新设备重新加载
    # ------------------------------------------------------------------ #
    def active_device_label(self) -> str:
        return self.gpu_name if self.device.type in ("cuda", "mps") else "CPU"

    def set_device(self, target: str) -> dict[str, Any]:
        """切换推理设备：cpu / auto / cuda / mps / gpu；清空缓存并尽量释放显存/统一内存。"""
        try:
            key = device_utils.normalize_pref(target)
        except ValueError:
            raise ValueError(f"不支持的设备：{target}") from None
        if key == "gpu":
            if not (self.cuda_available or self.mps_available):
                raise RuntimeError("当前没有可用的 CUDA 或 Apple MPS 加速器")
            backend = "cuda" if self.cuda_available else "mps"
        elif key == "cuda":
            if not self.cuda_available:
                raise RuntimeError("当前安装的 PyTorch 不支持 CUDA（CPU 版），无法使用显卡计算")
            backend = "cuda"
        elif key == "mps":
            if not self.mps_available:
                raise RuntimeError("当前设备不支持 Apple Metal / MPS 加速（需要 Apple Silicon Mac）")
            backend = "mps"
        elif key == "auto":
            backend = device_utils.resolve_device("auto", torch, strict=False)
        else:
            backend = "cpu"
        new_dev = torch.device(backend)
        if new_dev == self.device:
            return self.status()
        self._cache.clear()
        self.errors.clear()
        self.load_seconds.clear()
        gc.collect()
        device_utils.empty_cache(self.device, torch)
        self.device = new_dev
        log.info("ModelManager device switched to %s", self.device)
        return self.status()

    # ------------------------------------------------------------------ #
    # 基础加载
    # ------------------------------------------------------------------ #
    def _get(self, key: str, loader: Callable[[], Any]):
        if key in self._cache:
            return self._cache[key]
        t0 = time.time()
        obj = loader()
        self._cache[key] = obj
        self.load_seconds[key] = round(time.time() - t0, 2)
        if self.device.type in ("cuda", "mps"):
            device_utils.empty_cache(self.device, torch)
        return obj

    def available(self, key: str) -> bool:
        try:
            self._get(key, getattr(self, f"_load_{key}"))
            return True
        except Exception as e:  # noqa: BLE001
            self.errors[key] = f"{type(e).__name__}: {e}"
            log.exception("load %s failed", key)
            return False

    def status(self) -> dict[str, Any]:
        def has(d: Path, fn: str = "model.safetensors") -> bool:
            return (d / fn).exists()
        def wavlm_ok() -> bool:
            return (WAVLM_SV_DIR / "model.safetensors").exists() or (WAVLM_SV_DIR / "pytorch_model.bin").exists()
        checks = {
            "aasist4": has(AASIST4_DIR),
            "spectra": has(SPECTRA_DIR),
            "ast_spoof": has(AST_SPOOF_DIR),
            "audioset": has(AUDIOSET_DIR),
            "wavlm_sv": wavlm_ok(),
            "sofia": all((Path(__file__).resolve().parent.parent / "models" / "SOFIA" / fn).exists() for fn in ("sofia_rawnet.pt", "epoch_49.pth", "model.py", "model_config_RawNet.yaml")),
            "ast_music": (AST_MUSIC_DIR / "model.safetensors").exists() and (AST_MUSIC_DIR / "config.json").exists() and (AST_MUSIC_DIR / "preprocessor_config.json").exists(),
        }
        return {
            "device": str(self.device),
            "gpu": self.active_device_label(),
            "gpu_hardware": self.gpu_name,
            "gpu_vram_mb": self.gpu_vram_mb,
            "cuda_available": self.cuda_available,
            "mps_available": self.mps_available,
            "gpu_available": self.gpu_available,
            "device_label": self.active_device_label(),
            "memory_label": self.memory_label,
            "loaded": sorted(self._cache.keys()),
            "files_ready": checks,
            "errors": self.errors,
            "load_seconds": self.load_seconds,
        }

    def warmup(self, keys: list[str] | None = None) -> dict[str, Any]:
        for k in keys or ["aasist4", "spectra", "ast_spoof", "audioset", "wavlm_sv"]:
            self.available(k)
        return self.status()

    # ------------------------------------------------------------------ #
    # AASIST4
    # ------------------------------------------------------------------ #
    def _load_aasist4(self):
        if not (AASIST4_DIR / "model.safetensors").exists():
            raise FileNotFoundError(f"缺少 {AASIST4_DIR / 'model.safetensors'}")
        if str(AASIST4_DIR) not in sys.path:
            sys.path.insert(0, str(AASIST4_DIR))
        mod = _load_module("vt_aasist4_model", AASIST4_DIR / "model.py")
        model = mod.AASIST4.from_pretrained(str(AASIST4_DIR), local_files_only=True)
        model.eval().to(self.device)
        return model

    @torch.inference_mode()
    def score_aasist4(self, windows: np.ndarray, batch_size: int = 6,
                      progress: Callable[[int, int], None] | None = None) -> np.ndarray:
        model = self._get("aasist4", self._load_aasist4)
        # 官方预处理：预加重 0.97
        x = torch.from_numpy(windows.astype(np.float32)).clone()
        x = torch.cat([x[:, :1], x[:, 1:] - 0.97 * x[:, :-1]], dim=1)
        out = []
        n = x.shape[0]
        for s in range(0, n, batch_size):
            batch = x[s:s + batch_size].to(self.device)
            logits = model(batch)[:, 1].float().cpu().numpy()
            out.append(logits)
            if progress:
                progress(min(s + batch_size, n), n)
        return np.concatenate(out).astype(np.float32)

    # ------------------------------------------------------------------ #
    # Spectra-AASIST3
    # ------------------------------------------------------------------ #
    def _load_spectra(self):
        if not (SPECTRA_DIR / "model.safetensors").exists():
            raise FileNotFoundError(f"缺少 {SPECTRA_DIR / 'model.safetensors'}")
        # 防止 SpectraAASIST3.__init__ 去下载 1.2 GB 的 XLS-R 基座：构造空壳配置即可，权重会被 checkpoint 全覆盖
        from transformers import Wav2Vec2Config, Wav2Vec2Model
        xlsr_cfg_path = SPECTRA_DIR / "_xlsr" / "config.json"
        if not xlsr_cfg_path.exists():
            raise FileNotFoundError(f"缺少 {xlsr_cfg_path}")
        cfg = Wav2Vec2Config.from_pretrained(str(xlsr_cfg_path))
        orig_from_pretrained = Wav2Vec2Model.from_pretrained
        try:
            Wav2Vec2Model.from_pretrained = classmethod(lambda cls, *a, **k: cls(cfg))  # type: ignore[assignment]
            mod = _load_module("vt_spectra_model", SPECTRA_DIR / "model.py")
            model = mod.SpectraAASIST3.from_pretrained(str(SPECTRA_DIR), local_files_only=True)
        finally:
            Wav2Vec2Model.from_pretrained = orig_from_pretrained  # type: ignore[assignment]
        model.eval().to(self.device)
        return model

    @torch.inference_mode()
    def score_spectra(self, windows: np.ndarray, batch_size: int = 6,
                      progress: Callable[[int, int], None] | None = None) -> np.ndarray:
        model = self._get("spectra", self._load_spectra)
        x = torch.from_numpy(windows.astype(np.float32))
        out = []
        n = x.shape[0]
        for s in range(0, n, batch_size):
            batch = x[s:s + batch_size].to(self.device)
            logits = model(batch)[:, 1].float().cpu().numpy()
            out.append(logits)
            if progress:
                progress(min(s + batch_size, n), n)
        return np.concatenate(out).astype(np.float32)

    # ------------------------------------------------------------------ #
    # AST-ASVspoof5
    # ------------------------------------------------------------------ #
    def _load_ast_spoof(self):
        from transformers import ASTFeatureExtractor, ASTForAudioClassification
        if not (AST_SPOOF_DIR / "model.safetensors").exists():
            raise FileNotFoundError(f"缺少 {AST_SPOOF_DIR / 'model.safetensors'}")
        extractor = ASTFeatureExtractor.from_pretrained(str(AST_SPOOF_DIR), local_files_only=True)
        model = ASTForAudioClassification.from_pretrained(str(AST_SPOOF_DIR), local_files_only=True)
        model.eval().to(self.device)
        id2label = {int(k): v for k, v in model.config.id2label.items()}
        spoof_idx = 1
        for k, v in id2label.items():
            if any(w in str(v).lower() for w in ("spoof", "fake", "bonafide")):
                if any(w in str(v).lower() for w in ("spoof", "fake")):
                    spoof_idx = k
        return {"model": model, "extractor": extractor, "spoof_idx": spoof_idx, "id2label": id2label}

    @torch.inference_mode()
    def score_ast_spoof(self, windows: np.ndarray, batch_size: int = 8,
                        progress: Callable[[int, int], None] | None = None) -> np.ndarray:
        bundle = self._get("ast_spoof", self._load_ast_spoof)
        model, extractor, spoof_idx = bundle["model"], bundle["extractor"], bundle["spoof_idx"]
        out = []
        n = len(windows)
        for s in range(0, n, batch_size):
            chunk = [w.astype(np.float32) for w in windows[s:s + batch_size]]
            feats = extractor(chunk, sampling_rate=SR, return_tensors="pt", padding=True)
            input_values = feats["input_values"].to(self.device)
            logits = model(input_values=input_values).logits.float()
            p_spoof = F.softmax(logits, dim=-1)[:, spoof_idx].cpu().numpy()
            out.append(p_spoof)
            if progress:
                progress(min(s + batch_size, n), n)
        return np.concatenate(out).astype(np.float32)

    # ------------------------------------------------------------------ #
    # AST-AudioSet 内容理解
    # ------------------------------------------------------------------ #
    def _load_audioset(self):
        from transformers import ASTFeatureExtractor, ASTForAudioClassification
        if not (AUDIOSET_DIR / "model.safetensors").exists():
            raise FileNotFoundError(f"缺少 {AUDIOSET_DIR / 'model.safetensors'}")
        extractor = ASTFeatureExtractor.from_pretrained(str(AUDIOSET_DIR), local_files_only=True)
        model = ASTForAudioClassification.from_pretrained(str(AUDIOSET_DIR), local_files_only=True).eval().to(self.device)
        id2label = {int(k): str(v) for k, v in model.config.id2label.items()}
        return {"model": model, "extractor": extractor, "id2label": id2label}

    @torch.inference_mode()
    def tag_audioset(self, audio16k: np.ndarray, segments: int = 3) -> dict[str, Any]:
        bundle = self._get("audioset", self._load_audioset)
        model, extractor, id2label = bundle["model"], bundle["extractor"], bundle["id2label"]
        n = len(audio16k)
        seg_len = min(n, 10 * SR)
        if n <= seg_len:
            starts = [0]
        else:
            starts = sorted(set(int(x) for x in np.linspace(0, n - seg_len, segments)))
        probs_sum = None
        for s in starts:
            seg = audio16k[s:s + seg_len]
            feats = extractor(seg.astype(np.float32), sampling_rate=SR, return_tensors="pt")
            logits = model(input_values=feats["input_values"].to(self.device)).logits.float()
            probs = torch.sigmoid(logits)[0].cpu().numpy()
            probs_sum = probs if probs_sum is None else probs_sum + probs
        probs = probs_sum / len(starts)
        named = [(id2label[i], float(probs[i])) for i in range(len(probs))]
        top = sorted(named, key=lambda kv: kv[1], reverse=True)[:10]

        def group_stats(patterns: list[str], topk: int) -> tuple[float, float]:
            vals = []
            for label, p in named:
                low = label.lower()
                if any(pat in low for pat in patterns):
                    vals.append(p)
            vals.sort(reverse=True)
            if not vals:
                return 0.0, 0.0
            # 平均值用于细分类整体置信度；最大值保留主类信号（例如 Music=0.94 不应被 4 个低分细类稀释成 0.25）。
            return float(np.mean(vals[:topk])), float(vals[0])

        singing_mean, singing_max = group_stats(
            ["singing", "vocal music", "a capella", "choir", "humming", "rapping",
             "mantra", "yodeling", "chant", "male singing", "female singing"], 3)
        music_mean, music_max = group_stats(
            ["music", "musical", "melody", "soundtrack", "background music"], 5)
        # “Singing” 本身不计入 speech；显式排除含 sing 的类
        speech_vals = []
        for label, p in named:
            low = label.lower()
            if "sing" in low or "choir" in low or "vocal" in low:
                continue
            if any(k in low for k in ["speech", "conversation", "narration", "monologue", "babbling", "whispering"]):
                speech_vals.append(p)
        speech_vals.sort(reverse=True)
        speech_mean = float(np.mean(speech_vals[:3])) if speech_vals else 0.0
        speech_max = float(speech_vals[0]) if speech_vals else 0.0

        # 路由修正（v1.3）：带伴奏的真实演唱/假唱在 AudioSet 里主类常是 Music（0.9+），
        # Singing 细类只有 0.03–0.10；旧逻辑对 music 取细类均值，把 0.94 的 Music 稀释成 0.25，
        # 结果既不是 song 也不是 music，错误落到 speech 路径（不走 Demucs、不用 SOFIA、不做双视角）。
        if singing_mean >= 0.30 or singing_max >= 0.35:
            content = "song"
        elif music_max >= 0.60 and speech_max < 0.25 and singing_max >= 0.03:
            # 伴奏/音乐主导且存在可测歌声细类信号：优先按歌曲路径做分离后复核，避免漏掉被伴奏掩蔽的歌声。
            content = "song"
        elif music_max >= 0.55 and speech_max < 0.35:
            content = "music"
        elif speech_mean >= 0.35 or speech_max >= 0.45:
            content = "speech"
        else:
            content = "speech"
        return {
            "content_type": content,
            "singing": round(singing_mean, 3),
            "music": round(music_mean, 3),
            "speech": round(speech_mean, 3),
            "singing_max": round(singing_max, 3),
            "music_max": round(music_max, 3),
            "speech_max": round(speech_max, 3),
            "top_tags": [{"label": l, "prob": round(p, 3)} for l, p in top],
        }

    # ------------------------------------------------------------------ #
    # AST-Music-60s 整曲 AI 音乐生成检测
    # ------------------------------------------------------------------ #
    def _load_ast_music(self):
        from transformers import ASTFeatureExtractor, ASTForAudioClassification
        req = ("model.safetensors", "config.json")
        missing = [fn for fn in req if not (AST_MUSIC_DIR / fn).exists()]
        if missing:
            raise FileNotFoundError(f"缺少 {AST_MUSIC_DIR} 下的 {', '.join(missing)}")
        # 上游仓库未附带 preprocessor_config.json；缺失时按 60 s / 128 mel / 16 kHz 口径自动补全
        pp = AST_MUSIC_DIR / "preprocessor_config.json"
        if not pp.exists():
            import json
            pp.write_text(json.dumps({
                "do_normalize": True, "feature_size": 1, "num_mel_bins": 128,
                "max_length": 6000, "sampling_rate": 16000,
                "mean": -4.2677393, "std": 4.5689974,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        extractor = ASTFeatureExtractor.from_pretrained(str(AST_MUSIC_DIR), local_files_only=True)
        model = ASTForAudioClassification.from_pretrained(str(AST_MUSIC_DIR), local_files_only=True).eval().to(self.device)
        ai_idx = 1
        for k, v in model.config.id2label.items():
            if any(w in str(v).lower() for w in ("ai", "fake", "generated")):
                ai_idx = int(k)
        return {"model": model, "extractor": extractor, "ai_idx": ai_idx}

    @torch.inference_mode()
    def score_ast_music(self, audio16k: np.ndarray, max_chunks: int = 16) -> dict[str, Any]:
        """整曲 AI 音乐生成检测：60 s 窗口、30 s 步长；不足 60 s 补零；超长最多均匀取 16 窗。

        返回 song 级中位数概率与各分块得分。模型以整曲为输入（不是 4 s 人声窗口），
        因此只在歌曲路径、时长 ≥12 s 时调用；不参与逐窗 4 s 时间轴。
        """
        t0 = time.time()
        bundle = self._get("ast_music", self._load_ast_music)
        model, extractor, ai_idx = bundle["model"], bundle["extractor"], bundle["ai_idx"]
        # FFmpeg 以 f32le 管道输出时不做削波，AAC 等有损编码的过冲样本可超过 ±1.0；
        # AST 的 log-Mel 归一化对输入幅度极敏感（实测同一 144228 片段 0.5% vs 97.7%）。
        # 这里统一按 PCM 规范削波到 [-1, 1]，与离线 WAV/s16 评测口径保持一致。
        y = np.clip(np.asarray(audio16k, dtype=np.float32), -1.0, 1.0)
        win = 60 * SR
        hop = 30 * SR
        n = len(y)
        if n <= win:
            starts = [0]
            segs = [np.pad(y, (0, win - n)) if n < win else y[:win]]
        else:
            starts = list(range(0, n - win + 1, hop))
            last = n - win
            if starts[-1] != last:
                starts.append(last)
            if len(starts) > max_chunks:
                idx = np.linspace(0, len(starts) - 1, max_chunks).round().astype(int)
                starts = sorted(set(int(starts[i]) for i in idx))
            segs = [y[s:s + win] for s in starts]
        chunks: list[dict[str, float]] = []
        probs: list[float] = []
        for s, seg in zip(starts, segs):
            feats = extractor(seg, sampling_rate=SR, return_tensors="pt")
            logits = model(input_values=feats["input_values"].to(self.device)).logits.float()
            p = float(F.softmax(logits, dim=-1)[0, ai_idx].item())
            probs.append(p)
            chunks.append({"start": round(float(s) / SR, 2), "end": round(float(s + win) / SR, 2), "p_ai_pct": round(p * 100, 2)})
        p_song = float(np.median(np.asarray(probs, dtype=np.float64)))
        return {
            "available": True,
            "p_ai": round(p_song, 6),
            "p_ai_pct": round(p_song * 100, 2),
            "chunks": chunks,
            "n_chunks": len(chunks),
            "window_s": 60,
            "hop_s": 30,
            "duration_s": round(n / SR, 2),
            "sampled": len(starts) >= max_chunks and n > win * max_chunks,
            "seconds": round(time.time() - t0, 2),
        }

    # ------------------------------------------------------------------ #
    # WavLM 说话人向量
    # ------------------------------------------------------------------ #
    def _load_wavlm_sv(self):
        from transformers import Wav2Vec2FeatureExtractor, WavLMForXVector
        if not ((WAVLM_SV_DIR / "model.safetensors").exists() or (WAVLM_SV_DIR / "pytorch_model.bin").exists()):
            raise FileNotFoundError(f"缺少 {WAVLM_SV_DIR / 'pytorch_model.bin'}")
        extractor = Wav2Vec2FeatureExtractor.from_pretrained(str(WAVLM_SV_DIR), local_files_only=True)
        model = WavLMForXVector.from_pretrained(str(WAVLM_SV_DIR), local_files_only=True).eval().to(self.device)
        return {"model": model, "extractor": extractor}

    @torch.inference_mode()
    def embed_speaker(self, segments: np.ndarray, batch_size: int = 8) -> np.ndarray:
        bundle = self._get("wavlm_sv", self._load_wavlm_sv)
        model, extractor = bundle["model"], bundle["extractor"]
        out = []
        for s in range(0, len(segments), batch_size):
            chunk = [x.astype(np.float32) for x in segments[s:s + batch_size]]
            feats = extractor(chunk, sampling_rate=SR, return_tensors="pt", padding=True)
            feats = feats.to(self.device)
            with torch.no_grad():
                res = model(**feats)
            emb = res.embeddings if hasattr(res, "embeddings") else res[0]
            emb = F.normalize(emb.float(), dim=-1)
            out.append(emb.cpu().numpy())
        return np.concatenate(out, axis=0)

    # ------------------------------------------------------------------ #
    # 工具
    # ------------------------------------------------------------------ #
    def unload(self, key: str) -> None:
        self._cache.pop(key, None)
        gc.collect()
        if self.device.type in ("cuda", "mps"):
            device_utils.empty_cache(self.device, torch)

    def vram_info(self) -> dict[str, float]:
        if self.device.type not in ("cuda", "mps"):
            return {"allocated_mb": 0.0, "reserved_mb": 0.0, "total_mb": 0.0}
        info = device_utils.memory_info(self.device, torch)
        return {
            "allocated_mb": float(info.get("allocated_mb", 0.0)),
            "reserved_mb": float(info.get("reserved_mb", 0.0)),
            "total_mb": float(info.get("total_mb", 0.0)),
        }