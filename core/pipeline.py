"""检测流水线：解码 → 内容路由 → 人声分离（歌曲）→ 多模型逐窗推理 → 声学取证 → 融合解释。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import time
import traceback
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .audio_io import load_audio_bundle, make_spectrogram_png
from .config import (
    AASIST4_THRESHOLD,
    AASIST4_T,
    APP_VERSION,
    DUAL_VIEW_CONFLICT_WEIGHTS,
    DUAL_VIEW_GATE,
    FUSION_WEIGHTS,
    MODEL_CARDS,
    SINGING_CONSENSUS,
    SINGLE_VIEW_CONSENSUS,
    SPECTRA_T,
    SPECTRA_THRESHOLD,
    SR,
)
from .forensics import analyze_acoustic_forensics, analyze_spectral_ceiling, frame_rms_db, active_mask_from_rms
from .models import ModelManager, calibrate_p_fake, slice_windows, make_window_starts, sigmoid
from .pitch import analyze_pitch_correction, pitch_unavailable
from .scoring import build_speaker_dimension, finalize_result

log = logging.getLogger("voicetrace.pipeline")

EmitFn = Callable[[dict[str, Any]], None]


def _noop_emit(_: dict[str, Any]) -> None:
    pass


def _clean_info(info: dict[str, Any]) -> dict[str, Any]:
    keep = ["duration", "sample_rate", "channels", "channel_layout", "audio_codec", "audio_bitrate",
            "bit_rate", "format_name", "has_video", "video_codec", "width", "height", "fps",
            "is_video", "size_bytes", "extension", "filename", "tags", "stereo_correlation",
            "stereo_identical", "fullband_sr"]
    out = {k: info.get(k) for k in keep if k in info}
    return out


def analyze_speaker_consistency(audio16k: np.ndarray, manager: ModelManager) -> dict[str, Any]:
    """用 2 s 片段 WavLM X-Vector 检查全片音色一致性与切换点。"""
    sr = SR
    seg_len = int(2.0 * sr)
    hop = int(1.0 * sr)
    n = len(audio16k)
    if n < int(3.2 * sr):
        return {"applicable": False, "metrics": [{"label": "可用时长", "value": f"{n/sr:.1f} s", "hint": "至少需要约 3.2 秒才能比较两个片段"}]}
    starts = list(range(0, n - seg_len + 1, hop))
    if not starts:
        return {"applicable": False, "metrics": []}
    # 能量筛选，滤掉大片静音窗口
    seg_rms = np.array([float(np.sqrt(np.mean(audio16k[s:s + seg_len].astype(np.float64) ** 2) + 1e-12)) for s in starts])
    p85 = float(np.percentile(seg_rms, 85)) if len(seg_rms) else 0.0
    thr = max(0.008, 0.22 * p85)
    keep = [i for i, r in enumerate(seg_rms) if r >= thr]
    if len(keep) < 2:
        keep = list(range(len(starts)))
    if len(keep) > 48:
        idx = np.linspace(0, len(keep) - 1, 48).round().astype(int)
        keep = [keep[i] for i in sorted(set(int(x) for x in idx))]
    starts = [starts[i] for i in keep]
    if len(starts) < 2:
        return {"applicable": False, "metrics": []}
    segs = np.stack([audio16k[s:s + seg_len] for s in starts])
    try:
        emb = manager.embed_speaker(segs)  # (N, D) L2 normalized
    except Exception as e:  # noqa: BLE001
        log.warning("speaker embedding failed: %s", e)
        return {"applicable": False, "metrics": [{"label": "状态", "value": "说话人模型不可用", "hint": str(e)[:80]}]}
    centroid = emb.mean(axis=0)
    centroid = centroid / (np.linalg.norm(centroid) + 1e-9)
    sims = emb @ centroid
    mean_sim = float(np.mean(sims))
    p10 = float(np.percentile(sims, 10))
    min_sim = float(np.min(sims))
    adj = np.sum(emb[:-1] * emb[1:], axis=1)
    adj_med = float(np.median(adj)) if len(adj) else 1.0
    adj_min = float(np.min(adj)) if len(adj) else 1.0
    changes = []
    low_thr = min(0.58, adj_med - 0.18)
    j = 0
    while j < len(adj):
        if adj[j] < low_thr:
            # 单点骤降且足够低，或连续低相似
            sustained = (j + 1 < len(adj) and adj[j + 1] < 0.62) or adj[j] < 0.42
            if sustained:
                t = starts[j + 1] / sr
                score_drop = float(1.0 - adj[j])
                changes.append({"time": round(t, 2), "similarity": round(float(adj[j]), 3)})
                j += 1
                while j < len(adj) and adj[j] < 0.62:
                    j += 1
                continue
        j += 1
    changes = changes[:6]
    return {
        "applicable": True,
        "n_segments": int(len(starts)),
        "seg_len": 2.0,
        "mean_sim": round(mean_sim, 4),
        "p10_sim": round(p10, 4),
        "min_sim": round(min_sim, 4),
        "adjacent_median": round(adj_med, 4),
        "adjacent_min": round(adj_min, 4),
        "changes": changes,
        "similarities": [round(float(x), 4) for x in sims],
        "times": [round(s / sr, 2) for s in starts],
    }


def _call_separator(input_path: Path, workdir: Path, emit: EmitFn, pct0: int, pct1: int) -> dict[str, Any]:
    """尝试用 Demucs 分离人声；失败时返回 available=False。"""
    try:
        from .singing import separate_vocals
    except Exception as e:  # noqa: BLE001
        return {"available": False, "error": f"歌声分离模块未安装：{e}"}
    try:
        return separate_vocals(input_path, workdir, emit, pct0, pct1)
    except Exception as e:  # noqa: BLE001
        log.exception("vocal separation failed")
        return {"available": False, "error": f"{type(e).__name__}: {e}"}


def _run_speech_models(
    manager: ModelManager,
    audio16k: np.ndarray,
    starts: list[int],
    emit: EmitFn,
    pct0: int,
    pct1: int,
    enable_sofia: bool = False,
    content_type: str = "speech",
    quiet: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    outputs: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    windows = slice_windows(audio16k, starts)
    span = max(1, pct1 - pct0)
    order = ["aasist4", "spectra"] + (["sofia"] if enable_sofia else [])
    weights = FUSION_WEIGHTS["song" if enable_sofia else "speech"]
    wsum = sum(weights[k] for k in order)
    cursor = 0
    noop = lambda *a, **k: None
    for key in order:
        share = weights[key] / wsum
        s0 = pct0 + int(span * cursor)
        s1 = pct0 + int(span * (cursor + share))
        cursor += share
        card = MODEL_CARDS.get(key, {})
        name = card.get("name", key)
        t0 = time.time()
        try:
            if key == "aasist4":
                if not quiet:
                    emit({"type": "progress", "stage": "aasist4", "pct": s0, "label": f"{name} 逐窗推理 · {len(starts)} 个窗口", "model": key, "model_status": "running"})
                def cb(done, total, s0=s0, s1=s1):
                    if not quiet:
                        emit({"type": "progress", "stage": "aasist4", "pct": s0 + int((s1 - s0) * done / max(total, 1)),
                              "label": f"{name} 逐窗推理 {done}/{total}", "model": key, "model_status": "running"})
                logits = manager.score_aasist4(windows, progress=cb)
                wp = np.array([calibrate_p_fake(float(x), AASIST4_THRESHOLD, AASIST4_T) for x in logits])
                mean_logit = float(np.mean(logits))
                out = {
                    "available": True, "window_p": wp.tolist(), "window_score": [float(x) for x in logits],
                    "p_fake": calibrate_p_fake(mean_logit, AASIST4_THRESHOLD, AASIST4_T),
                    "score_mean": mean_logit, "score_std": float(np.std(logits)), "threshold": AASIST4_THRESHOLD,
                    "threshold_pct": 50.0, "seconds": time.time() - t0, "method": "logit-mean-calibrated",
                }
            elif key == "spectra":
                if not quiet:
                    emit({"type": "progress", "stage": "spectra", "pct": s0, "label": f"{name} 逐窗推理 · {len(starts)} 个窗口", "model": key, "model_status": "running"})
                def cb(done, total, s0=s0, s1=s1):
                    if not quiet:
                        emit({"type": "progress", "stage": "spectra", "pct": s0 + int((s1 - s0) * done / max(total, 1)),
                              "label": f"{name} 逐窗推理 {done}/{total}", "model": key, "model_status": "running"})
                logits = manager.score_spectra(windows, progress=cb)
                wp = np.array([calibrate_p_fake(float(x), SPECTRA_THRESHOLD, SPECTRA_T) for x in logits])
                mean_logit = float(np.mean(logits))
                out = {
                    "available": True, "window_p": wp.tolist(), "window_score": [float(x) for x in logits],
                    "p_fake": calibrate_p_fake(mean_logit, SPECTRA_THRESHOLD, SPECTRA_T),
                    "score_mean": mean_logit, "score_std": float(np.std(logits)), "threshold": SPECTRA_THRESHOLD,
                    "threshold_pct": 50.0, "seconds": time.time() - t0, "method": "logit-mean-calibrated",
                }
            elif key == "ast_spoof":
                emit({"type": "progress", "stage": "ast_spoof", "pct": s0, "label": f"{name} 逐窗推理 · {len(starts)} 个窗口", "model": key, "model_status": "running"})
                def cb(done, total, s0=s0, s1=s1):
                    emit({"type": "progress", "stage": "ast_spoof", "pct": s0 + int((s1 - s0) * done / max(total, 1)),
                          "label": f"{name} 逐窗推理 {done}/{total}", "model": key, "model_status": "running"})
                wp = manager.score_ast_spoof(windows, progress=cb).astype(np.float64)
                wp = np.clip(wp, 1e-4, 1 - 1e-4)
                logits = np.log(wp / (1 - wp))
                mean_logit = float(np.mean(logits))
                out = {
                    "available": True, "window_p": wp.tolist(), "window_score": [float(x) for x in logits],
                    "p_fake": sigmoid(mean_logit),
                    "score_mean": mean_logit, "score_std": float(np.std(logits)), "threshold": None,
                    "threshold_pct": None, "seconds": time.time() - t0, "method": "softmax-spoof-logodds-mean",
                }
            elif key == "sofia":
                if not quiet:
                    emit({"type": "progress", "stage": "sofia", "pct": s0, "label": f"{name} 歌声专项推理", "model": key, "model_status": "running"})
                from .singing import score_sofia_windows
                wp = score_sofia_windows(windows, manager)
                if wp is None:
                    raise RuntimeError("SOFIA 权重或依赖不可用")
                wp = np.clip(np.asarray(wp, dtype=np.float64), 1e-4, 1 - 1e-4)
                logits = np.log(wp / (1 - wp))
                mean_logit = float(np.mean(logits))
                out = {
                    "available": True, "window_p": wp.tolist(), "window_score": [float(x) for x in logits],
                    "p_fake": sigmoid(mean_logit),
                    "score_mean": mean_logit, "score_std": float(np.std(logits)), "threshold": None,
                    "threshold_pct": None, "seconds": time.time() - t0, "method": "softmax-logodds-mean",
                }
            outputs[key] = out
            if not quiet:
                emit({"type": "model_done", "model": key, "name": name, "p_fake_pct": round(float(out["p_fake"]) * 100, 2),
                      "seconds": round(out["seconds"], 2), "n_windows": len(starts), "pct": s1,
                      "window_pct": [round(float(x) * 100, 1) for x in out["window_p"]]})
        except Exception as e:  # noqa: BLE001
            log.exception("model %s failed", key)
            errors.append(f"{name}: {type(e).__name__}: {e}")
            if not quiet:
                emit({"type": "model_error", "model": key, "name": name, "message": f"{type(e).__name__}: {e}"})
    return outputs, errors


def _view_summary(outputs: dict[str, dict[str, Any]], weights: dict[str, float]) -> dict[str, Any] | None:
    """对单个视角（原始混音或分离人声）的模型输出做加权融合摘要。"""
    active = [k for k in weights if k in outputs and outputs[k].get("available") and outputs[k].get("window_p")]
    if not active:
        return None
    wsum = sum(weights[k] for k in active) or 1.0
    n = min(len(outputs[k]["window_p"]) for k in active)
    logits = np.zeros(n, dtype=np.float64)
    models: dict[str, Any] = {}
    for k in active:
        p = np.clip(np.asarray(outputs[k]["window_p"][:n], dtype=np.float64), 1e-4, 1 - 1e-4)
        lm = np.log(p / (1 - p))
        logits += (weights[k] / wsum) * lm
        models[k] = {
            "p_fake_pct": round(float(outputs[k]["p_fake"]) * 100, 2),
            "windows_above_half": int(np.sum(p >= 0.5)),
            "n_windows": int(len(outputs[k]["window_p"])),
            "mean_logit": round(float(np.mean(lm)), 3),
        }
    fused = float(sigmoid(float(np.mean(logits)))) if n else None
    return {"fused_p": fused, "models": models, "n_windows": int(n)}


def _conflict_consensus_outputs(
    voc_outputs: dict[str, dict[str, Any]],
    mix_outputs: dict[str, dict[str, Any]],
    weights: dict[str, float],
    *,
    w_vocals: float | None = None,
    method: str = "dual-view-conflict-weighted",
) -> tuple[dict[str, dict[str, Any]] | None, float | None]:
    """双视角逐模型逐窗 logit 加权融合。

    默认权重是冲突时的保守折中 混音 0.65 / 人声 0.35：原始混音保留了完整演唱语境、
    不经 Demucs，不被分离伪影污染；两视角不一致且没有足够独立证据时不能按单视角定罪。
    「主模型 + 歌声专项一致」模式会传入 w_vocals=0.75 做偏向人声轨的保守 blend
    （method=dual-view-singing-consensus）。
    """
    active = [k for k in weights if k in voc_outputs and k in mix_outputs
              and voc_outputs[k].get("available") and mix_outputs[k].get("available")
              and voc_outputs[k].get("window_p") is not None and mix_outputs[k].get("window_p") is not None]
    if not active:
        return None, None
    w_v = float(DUAL_VIEW_CONFLICT_WEIGHTS["vocals"] if w_vocals is None else w_vocals)
    w_m = float(1.0 - w_v if w_vocals is not None else DUAL_VIEW_CONFLICT_WEIGHTS["mix"])
    wsum_vm = w_v + w_m or 1.0
    w_v, w_m = w_v / wsum_vm, w_m / wsum_vm
    cons_outputs: dict[str, dict[str, Any]] = {}
    for k in active:
        vo, mo = voc_outputs[k], mix_outputs[k]
        pv = np.clip(np.asarray(vo["window_p"], dtype=np.float64), 1e-4, 1 - 1e-4)
        pm = np.clip(np.asarray(mo["window_p"], dtype=np.float64), 1e-4, 1 - 1e-4)
        n = min(len(pv), len(pm))
        pv, pm = pv[:n], pm[:n]
        lv = np.log(pv / (1 - pv))
        lm_ = np.log(pm / (1 - pm))
        lc = w_v * lv + w_m * lm_
        pc = 1.0 / (1.0 + np.exp(-np.clip(lc, -30, 30)))
        sv = np.asarray(vo.get("window_score") or lv, dtype=np.float64)[:n]
        sm = np.asarray(mo.get("window_score") or lm_, dtype=np.float64)[:n]
        sc = w_v * sv + w_m * sm
        cons_outputs[k] = {
            "available": True,
            "window_p": pc.tolist(),
            "window_score": [float(x) for x in sc],
            "p_fake": float(1.0 / (1.0 + math.exp(-float(np.clip(np.mean(lc), -30, 30))))),
            "score_mean": float(np.mean(sc)),
            "score_std": float(np.std(sc)),
            "threshold": vo.get("threshold"),
            "threshold_pct": vo.get("threshold_pct"),
            "seconds": float(vo.get("seconds", 0.0)) + float(mo.get("seconds", 0.0)),
            "method": method,
        }
    wsum = sum(weights[k] for k in active) or 1.0
    n = min(len(cons_outputs[k]["window_p"]) for k in active)
    fl = np.zeros(n, dtype=np.float64)
    for k in active:
        p = np.clip(np.asarray(cons_outputs[k]["window_p"][:n], dtype=np.float64), 1e-4, 1 - 1e-4)
        fl += (weights[k] / wsum) * np.log(p / (1 - p))
    fused = float(sigmoid(float(np.mean(fl)))) if n else None
    return cons_outputs, (round(fused * 100.0, 2) if fused is not None else None)


def _build_dual_view(
    voc_outputs: dict[str, dict[str, Any]],
    mix_outputs: dict[str, dict[str, Any]],
    weights: dict[str, float],
    gate: float,
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]] | None]:
    """双视角交叉取证：原始混音 + Demucs 分离人声。

    四种结果（mode）：
    - envelope：两个视角的融合 P(AI) 均 ≥ gate，启用逐模型 logit 包络（取较强视角）后融合；
    - single-view-consensus：未过门槛，但分离人声轨上 AASIST4（≥70%）与 Spectra（≥65%）
      两个独立骨干一致、逐窗覆盖达标（AASIST4 ≥75%、Spectra ≥60% 的窗口高于 50%）、
      人声融合 ≥75%、混音 ≥20%，保留人声轨结果（典型：AI 人声 + 真实伴奏稀释了混音）；
    - singing-specialist-consensus：未过门槛且不满足 single-view（通常 Spectra 在歌声上偏保守），
      但分离人声轨主模型 AASIST4 极强（≥82%、≥80% 窗口过半）、歌声专项 SOFIA 在「人声轨 ≥58%」
      与「原始混音 ≥52%」双视角一致支持 AI、Spectra ≥45% 未反对、人声融合 ≥80% 且原始混音
      仍偏 AI（≥45%，与人声差 ≥15 个百分点）。按 人声 0.75 / 混音 0.25 逐窗 logit 做保守 blend；
    - conflict-consensus：其余未过门槛的情况，不做单视角定罪，按原始混音 0.65 / 人声 0.35
      的保守 logit 加权折中返回新的 model_outputs（method=dual-view-conflict-weighted）。
    """
    vs = _view_summary(voc_outputs, weights)
    ms = _view_summary(mix_outputs, weights)
    if not vs or not ms or vs.get("fused_p") is None or ms.get("fused_p") is None:
        return None, None
    active = [k for k in weights if k in voc_outputs and k in mix_outputs
              and voc_outputs[k].get("available") and mix_outputs[k].get("available")]
    mix_f = ms["fused_p"] * 100.0
    voc_f = vs["fused_p"] * 100.0
    gate_passed = bool(active) and vs["fused_p"] >= gate and ms["fused_p"] >= gate
    env_outputs: dict[str, dict[str, Any]] | None = None
    env_fused_pct: float | None = None
    chosen_outputs: dict[str, dict[str, Any]] | None = None
    consensus_pct: float | None = None
    mode = "conflict-consensus"
    mode_label = "双视角冲突 · 保守折中"
    single_consensus = False
    singing_consensus = False
    if gate_passed:
        mode = "envelope"
        mode_label = "双视角包络合并"
        env_outputs = {}
        for k in active:
            vo, mo = voc_outputs[k], mix_outputs[k]
            pv = np.clip(np.asarray(vo["window_p"], dtype=np.float64), 1e-4, 1 - 1e-4)
            pm = np.clip(np.asarray(mo["window_p"], dtype=np.float64), 1e-4, 1 - 1e-4)
            n = min(len(pv), len(pm))
            pv, pm = pv[:n], pm[:n]
            env_p = np.maximum(pv, pm)
            lv = np.log(pv / (1 - pv))
            lm_ = np.log(pm / (1 - pm))
            sv = np.asarray(vo.get("window_score") or lv, dtype=np.float64)[:n]
            sm = np.asarray(mo.get("window_score") or lm_, dtype=np.float64)[:n]
            # AASIST4 / Spectra：bona fide logit 越低越像伪造；SOFIA：合成 log-odds 越高越像 AI
            env_s = np.maximum(sv, sm) if k == "sofia" else np.minimum(sv, sm)
            p_fake = float(sigmoid(float(np.mean(np.log(env_p / (1 - env_p))))))
            env_outputs[k] = {
                "available": True,
                "window_p": env_p.tolist(),
                "window_score": [float(x) for x in env_s],
                "p_fake": p_fake,
                "score_mean": float(np.mean(env_s)),
                "score_std": float(np.std(env_s)),
                "threshold": vo.get("threshold"),
                "threshold_pct": vo.get("threshold_pct"),
                "seconds": float(vo.get("seconds", 0.0)) + float(mo.get("seconds", 0.0)),
                "method": "dual-view-logit-envelope",
            }
        wsum = sum(weights[k] for k in active) or 1.0
        n = min(len(env_outputs[k]["window_p"]) for k in active)
        fl = np.zeros(n, dtype=np.float64)
        for k in active:
            p = np.clip(np.asarray(env_outputs[k]["window_p"][:n], dtype=np.float64), 1e-4, 1 - 1e-4)
            fl += (weights[k] / wsum) * np.log(p / (1 - p))
        env_fused_pct = round(float(sigmoid(float(np.mean(fl)))) * 100, 2)
        consensus_pct = env_fused_pct
        chosen_outputs = env_outputs
    else:
        vm = vs.get("models") or {}
        aas_m = vm.get("aasist4") or {}
        spec_m = vm.get("spectra") or {}
        sof_m = vm.get("sofia") or {}
        mix_models = ms.get("models") or {}
        mix_sof = mix_models.get("sofia") or {}
        aas_p = aas_m.get("p_fake_pct")
        spec_p = spec_m.get("p_fake_pct")
        sof_p = sof_m.get("p_fake_pct")
        sof_mix_p = mix_sof.get("p_fake_pct")

        def _window_cov(m: dict[str, Any]) -> float:
            n = int(m.get("n_windows") or 0)
            return float(m.get("windows_above_half") or 0) / n if n > 0 else 0.0

        aas_cov = _window_cov(aas_m)
        spec_cov = _window_cov(spec_m)
        sof_cov = _window_cov(sof_m)
        single_consensus = bool(
            voc_f >= SINGLE_VIEW_CONSENSUS["vocals_fused_min"] * 100.0
            and aas_p is not None and spec_p is not None
            and aas_p >= SINGLE_VIEW_CONSENSUS["aasist4_min"] * 100.0
            and spec_p >= SINGLE_VIEW_CONSENSUS["spectra_min"] * 100.0
            and mix_f >= SINGLE_VIEW_CONSENSUS["mix_fused_min"] * 100.0
            and aas_cov >= SINGLE_VIEW_CONSENSUS["aasist4_window_min"]
            and spec_cov >= SINGLE_VIEW_CONSENSUS["spectra_window_min"]
        )
        if not single_consensus:
            cfg_sc = SINGING_CONSENSUS
            singing_consensus = bool(
                voc_f >= cfg_sc["vocals_fused_min"] * 100.0
                and aas_p is not None and aas_p >= cfg_sc["aasist4_min"] * 100.0
                and spec_p is not None and spec_p >= cfg_sc["spectra_min"] * 100.0
                and sof_p is not None and sof_p >= cfg_sc["sofia_min"] * 100.0
                and sof_mix_p is not None and sof_mix_p >= cfg_sc["sofia_mix_min"] * 100.0
                and mix_f >= cfg_sc["mix_fused_min"] * 100.0
                and aas_cov >= cfg_sc["aasist4_window_min"]
                and sof_cov >= cfg_sc["sofia_window_min"]
                and (voc_f - mix_f) >= cfg_sc["min_view_gap_pct"]
            )
        if single_consensus:
            mode = "single-view-consensus"
            mode_label = "人声双骨干一致 · 单视角判定"
            consensus_pct = round(voc_f, 2)
            chosen_outputs = None  # 保留原始人声轨 model_outputs
        elif singing_consensus:
            mode = "singing-specialist-consensus"
            mode_label = "主模型 + 歌声专项一致 · 单视角加权的保守折中"
            chosen_outputs, consensus_pct = _conflict_consensus_outputs(
                voc_outputs, mix_outputs, weights,
                w_vocals=float(SINGING_CONSENSUS["score_blend_vocals"]),
                method="dual-view-singing-consensus",
            )
        else:
            mode = "conflict-consensus"
            mode_label = "双视角冲突 · 保守折中"
            chosen_outputs, consensus_pct = _conflict_consensus_outputs(voc_outputs, mix_outputs, weights)

    if mode == "envelope" and env_fused_pct is not None:
        note = (
            f"双视角交叉取证已启用：原始混音视角融合 {mix_f:.1f}%、分离人声视角融合 {voc_f:.1f}%，"
            f"两者均达到 {gate * 100:.0f}% 门槛。对每个模型取两个视角中较强的 AI 证据后重新融合，综合 {env_fused_pct:.1f}%。"
            "混音保留完整演唱语境，人声轨去除伴奏干扰，两者互相印证可降低单一视角域偏移造成的漏判。"
        )
    elif mode == "single-view-consensus":
        vm = vs.get("models") or {}
        aas_p = (vm.get("aasist4") or {}).get("p_fake_pct", 0.0)
        spec_p = (vm.get("spectra") or {}).get("p_fake_pct", 0.0)
        cfg_sv = SINGLE_VIEW_CONSENSUS
        def _cov_pct(m: dict[str, Any]) -> float:
            n = int(m.get("n_windows") or 0)
            return 100.0 * float(m.get("windows_above_half") or 0) / n if n > 0 else 0.0
        note = (
            f"双视角未同时达到 {gate * 100:.0f}% 门槛（混音 {mix_f:.1f}% · 人声 {voc_f:.1f}%），"
            f"但分离人声轨上两个独立骨干 AASIST4 {aas_p:.1f}% 与 Spectra {spec_p:.1f}% 达到 "
            f"{cfg_sv['aasist4_min'] * 100:.0f}%/{cfg_sv['spectra_min'] * 100:.0f}% 阈值，"
            f"且逐窗覆盖 {_cov_pct(vm.get('aasist4') or {}):.0f}%/{_cov_pct(vm.get('spectra') or {}):.0f}%"
            f"（要求 ≥{cfg_sv['aasist4_window_min'] * 100:.0f}%/{cfg_sv['spectra_window_min'] * 100:.0f}%）、"
            f"人声融合 ≥{cfg_sv['vocals_fused_min'] * 100:.0f}%、混音 {mix_f:.1f}% ≥{cfg_sv['mix_fused_min'] * 100:.0f}%；"
            f"混音视角偏弱更可能是真实伴奏稀释，本次保留分离人声轨结果 {voc_f:.1f}%，并标注为「单视角一致」证据，提示仍需人工复核。"
        )
    elif mode == "singing-specialist-consensus":
        vm = vs.get("models") or {}
        mm = ms.get("models") or {}
        aas_p = (vm.get("aasist4") or {}).get("p_fake_pct", 0.0)
        spec_p = (vm.get("spectra") or {}).get("p_fake_pct", 0.0)
        sof_p = (vm.get("sofia") or {}).get("p_fake_pct", 0.0)
        sof_mix_p = (mm.get("sofia") or {}).get("p_fake_pct", 0.0)
        cfg_sc = SINGING_CONSENSUS

        def _cov_pct(m: dict[str, Any]) -> float:
            n = int(m.get("n_windows") or 0)
            return 100.0 * float(m.get("windows_above_half") or 0) / n if n > 0 else 0.0

        w_v_blend = float(cfg_sc["score_blend_vocals"])
        note = (
            f"双视角未同时达到 {gate * 100:.0f}% 门槛（混音 {mix_f:.1f}% · 人声 {voc_f:.1f}%），"
            f"且 Spectra 在分离人声轨仅 {spec_p:.1f}%（未达单视角一致所需 {SINGLE_VIEW_CONSENSUS['spectra_min'] * 100:.0f}%）；"
            f"但人声轨主模型 AASIST4 {aas_p:.1f}%（逐窗 {_cov_pct(vm.get('aasist4') or {}):.0f}% 过半，要求 ≥{cfg_sc['aasist4_window_min'] * 100:.0f}%）"
            f"与歌声专项 SOFIA {sof_p:.1f}%（逐窗 {_cov_pct(vm.get('sofia') or {}):.0f}% 过半，要求 ≥{cfg_sc['sofia_window_min'] * 100:.0f}%）"
            f"一致指认 AI，且 SOFIA 在未分离的原始混音上也给出 {sof_mix_p:.1f}%（≥{cfg_sc['sofia_mix_min'] * 100:.0f}%），"
            f"Spectra {spec_p:.1f}%（≥{cfg_sc['spectra_min'] * 100:.0f}%）未反对、混音融合 {mix_f:.1f}%（≥{cfg_sc['mix_fused_min'] * 100:.0f}%）仍偏 AI；"
            f"因此不按 65/35 把强人声信号稀释掉，改为「人声 {w_v_blend * 100:.0f}% / 混音 {(1 - w_v_blend) * 100:.0f}%」逐窗 logit 保守 blend，"
            f"综合 {consensus_pct:.1f}%。这是「主模型 + 歌声专项」的单视角一致证据，仍保留原始混音偏弱这一反证，需人工复核。"
        )
    else:
        w_v = float(DUAL_VIEW_CONFLICT_WEIGHTS["vocals"]) / (sum(DUAL_VIEW_CONFLICT_WEIGHTS.values()) or 1.0)
        w_m = 1.0 - w_v
        note = (
            f"双视角未达到交叉取证门槛（混音 {mix_f:.1f}% · 人声 {voc_f:.1f}%）：为避免把 Demucs 分离伪影或单一模型的歌声域偏移当成 AI 证据，"
            f"本次不采用单视角定罪；按原始混音 {w_m * 100:.0f}% / 分离人声 {w_v * 100:.0f}% 的保守权重对逐窗 logit 加权折中"
            + (f"，综合 {consensus_pct:.1f}%。" if consensus_pct is not None else "。")
            + " 原始混音未经人声分离，避免了分离伪影；当两视角明显冲突时，结论应理解为「证据不足/以混音视角为主」。"
        )
    ds = {
        "applicable": True,
        "mode": mode,
        "mode_label": mode_label,
        "gate_passed": gate_passed,
        "gate_threshold_pct": round(gate * 100.0, 1),
        "weights": ({k: round(weights[k] / sum(weights[x] for x in active), 4) for k in active} if active else {}),
        "views": {
            "vocals": {"label": "分离人声轨", "fused_p_ai_pct": round(voc_f, 2), "models": vs["models"]},
            "mix": {"label": "原始混音", "fused_p_ai_pct": round(mix_f, 2), "models": ms["models"]},
        },
        "envelope_p_ai_pct": env_fused_pct,
        "consensus_p_ai_pct": consensus_pct,
        "single_view_consensus": single_consensus,
        "singing_specialist_consensus": singing_consensus,
        "singing_blend_weights": ({"vocals": float(SINGING_CONSENSUS["score_blend_vocals"]), "mix": round(1.0 - float(SINGING_CONSENSUS["score_blend_vocals"]), 4)} if mode == "singing-specialist-consensus" else None),
        "conflict_weights": ({"vocals": DUAL_VIEW_CONFLICT_WEIGHTS["vocals"], "mix": DUAL_VIEW_CONFLICT_WEIGHTS["mix"]} if mode == "conflict-consensus" else None),
        "note": note,
    }
    return ds, chosen_outputs


def process_file(
    input_path: str | Path,
    workdir: str | Path,
    filename: str,
    requested_mode: str,
    manager: ModelManager,
    emit: EmitFn = _noop_emit,
    job_id: str = "",
    file_size: int | None = None,
) -> dict[str, Any]:
    t_start = time.time()
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    input_path = Path(input_path)
    requested_mode = requested_mode if requested_mode in ("auto", "speech", "song") else "auto"
    emit({"type": "progress", "stage": "decode", "pct": 3, "label": "FFmpeg 解码音轨与解析元数据"})

    bundle = load_audio_bundle(input_path)
    audio16k: np.ndarray = bundle["audio16k"]
    fullband: np.ndarray = bundle["fullband"]
    fullband_sr: int = bundle["fullband_sr"]
    duration: float = float(bundle["duration"])
    info: dict[str, Any] = bundle["info"]
    info["trimmed"] = bundle["trimmed"]
    emit({"type": "decoded", "pct": 10, "label": "音轨解码完成",
          "duration": round(duration, 3), "sample_rate": info.get("sample_rate"),
          "channels": info.get("channels"), "peaks": bundle["peaks"],
          "is_video": info.get("is_video", False),
          "info_brief": {k: info.get(k) for k in ("format_name", "audio_codec", "audio_bitrate", "bit_rate", "is_video", "sample_rate", "channels")}})

    # ---------- 1) 内容路由 ----------
    emit({"type": "progress", "stage": "route", "pct": 12, "label": "内容理解：识别人声 / 歌声 / 纯音乐"})
    audioset = {"available": False}
    if requested_mode == "auto":
        try:
            audioset = manager.tag_audioset(audio16k)
            audioset["available"] = True
        except Exception as e:  # noqa: BLE001
            log.warning("audioset tagging failed: %s", e)
            audioset = {"available": False, "error": f"{type(e).__name__}: {e}"}
            emit({"type": "model_error", "model": "audioset", "name": "AST-AudioSet", "message": str(e)})
    elif requested_mode == "song":
        try:
            t = manager.tag_audioset(audio16k)
            t["available"] = True
            audioset = t
        except Exception:
            audioset = {"available": False}

    if requested_mode == "auto":
        content_type = audioset.get("content_type", "speech") if audioset.get("available") else "speech"
    else:
        content_type = requested_mode

    if content_type == "music":
        type_label = "纯音乐 / 非人声"
    elif content_type == "song":
        type_label = "歌曲 / 演唱"
    else:
        type_label = "语音 / 说话"

    content: dict[str, Any] = {
        "requested_mode": requested_mode,
        "content_type": content_type,
        "type_label": type_label,
        "audioset": audioset,
        "used_vocals": False,
        "stem_used": False,
        "sofia_available": False,
        "route_note": "",
    }
    if audioset.get("available"):
        content["route_note"] = (
            f"AudioSet 识别：Singing {audioset.get('singing', 0):.2f} · Music {audioset.get('music', 0):.2f} · Speech {audioset.get('speech', 0):.2f}"
            + ("（手动指定模式）" if requested_mode != "auto" else "")
        )
    else:
        content["route_note"] = "内容自动识别不可用，按所选模式处理" if requested_mode != "auto" else "内容自动识别不可用，默认按语音模式处理"
    emit({"type": "content", "pct": 15, "label": f"内容判定：{type_label}", "content_type": content_type,
          "content": content, "singing": audioset.get("singing"), "music": audioset.get("music"), "speech": audioset.get("speech")})

    audio_an = audio16k
    full_an = fullband
    fb_sr_an = fullband_sr
    model_errors: list[str] = []
    next_pct = 16

    # ---------- 2) 歌曲路径：人声分离 ----------
    if content_type == "song":
        emit({"type": "progress", "stage": "separate", "pct": 17, "label": "歌曲路径：Demucs 分离人声与伴奏"})
        sep = _call_separator(input_path, workdir, emit, 17, 38)
        if sep.get("available") and sep.get("vocals16k") is not None and len(sep["vocals16k"]) > 0:
            audio_an = np.asarray(sep["vocals16k"], dtype=np.float32)
            if sep.get("vocals_full") is not None:
                full_an = np.asarray(sep["vocals_full"], dtype=np.float32)
                fb_sr_an = int(sep.get("vocals_full_sr", 44100))
            content["used_vocals"] = True
            content["stem_used"] = True
            content["route_note"] += "；已用 Demucs 分离人声轨后分析"
            try:
                from .singing import summarize_accompaniment
                content["accompaniment"] = summarize_accompaniment(sep.get("accompaniment_ratio"))
            except Exception:
                content["accompaniment"] = {
                    "available": False, "level": "unknown", "label": "无法估计伴奏占比",
                    "likely_vocal_only": False, "accompaniment_ratio_pct": None,
                    "note": "判断时不要因为听起来是清唱或没有伴奏就当作真人证据。",
                }
            if sep.get("accompaniment_ratio") is not None:
                emit({"type": "progress", "stage": "separate", "pct": 38,
                      "label": f"伴奏能量估计 {float(sep['accompaniment_ratio']) * 100:.1f}%（仅提示，不计分）"})
        else:
            content["route_note"] += "；人声分离不可用，直接分析混音（可靠性下降）"
            if sep.get("error"):
                model_errors.append(f"人声分离: {sep['error']}")
            emit({"type": "progress", "stage": "separate", "pct": 38, "label": "人声分离不可用，改用混音直接分析"})
        next_pct = 40

    sop_available = False
    if content_type != "music":
        try:
            from .singing import sofia_ready
            sop_available = bool(sofia_ready())
        except Exception:
            sop_available = False

    return _process_after_routing(
        input_path, workdir, filename, job_id, file_size, t_start, bundle, info, audio16k, fullband,
        fullband_sr, duration, requested_mode, audioset, content, content_type, type_label,
        audio_an, full_an, fb_sr_an, model_errors, emit, manager, next_pct, sop_available,
    )


def _process_after_routing(
    input_path, workdir, filename, job_id, file_size, t_start, bundle, info, audio16k, fullband,
    fullband_sr, duration, requested_mode, audioset, content, content_type, type_label,
    audio_an, full_an, fb_sr_an, model_errors, emit, manager, next_pct, sop_available,
):
    """真正的模型推理、声学取证与结果组装（只执行一次）。"""
    model_outputs: dict[str, dict[str, Any]] = {}
    starts: list[int] = []
    sampled = False
    dual_view: dict[str, Any] | None = None
    if content_type != "music":
        starts, sampled = make_window_starts(len(audio_an))
        if sampled:
            model_errors.append("音频较长，已按全片均匀抽取最多 180 个窗口")
        enable_sofia = bool(content_type == "song" and sop_available)
        content["sofia_available"] = enable_sofia
        model_outputs, merr = _run_speech_models(
            manager, audio_an, starts, emit, next_pct, 87 if enable_sofia else 89,
            enable_sofia=enable_sofia, content_type=content_type,
        )
        model_errors += merr
        # 3a) 歌曲双视角交叉取证：原始混音视角与分离人声视角各自独立跑模型
        if content_type == "song" and content.get("used_vocals") and model_outputs:
            emit({"type": "progress", "stage": "models", "pct": 89,
                  "label": "双视角取证：对原始混音复算 AASIST4 / Spectra / SOFIA"})
            try:
                mix_outputs, merr_mix = _run_speech_models(
                    manager, audio16k, starts, emit, 88, 90,
                    enable_sofia=enable_sofia, content_type=content_type, quiet=True,
                )
                model_errors += merr_mix
                if mix_outputs:
                    dual_view, dv_outputs = _build_dual_view(
                        model_outputs, mix_outputs, FUSION_WEIGHTS["song"], DUAL_VIEW_GATE)
                    if dual_view is not None:
                        if dv_outputs:
                            model_outputs = dv_outputs
                        dv_mode = dual_view.get("mode")
                        if dv_mode == "envelope":
                            label = (f"双视角包络合并已启用：混音 {dual_view['views']['mix']['fused_p_ai_pct']}% / "
                                     f"人声 {dual_view['views']['vocals']['fused_p_ai_pct']}% → 综合 {dual_view['envelope_p_ai_pct']}%")
                        elif dv_mode == "single-view-consensus":
                            label = (f"双视角未过门槛，但人声轨 AASIST4/Spectra 双骨干一致（混音 {dual_view['views']['mix']['fused_p_ai_pct']}% / "
                                     f"人声 {dual_view['views']['vocals']['fused_p_ai_pct']}%）→ 保留人声轨单视角判定")
                        elif dv_mode == "singing-specialist-consensus":
                            label = (f"双视角未同过门槛，但人声轨主模型+歌声专项一致（混音 {dual_view['views']['mix']['fused_p_ai_pct']}% / "
                                     f"人声 {dual_view['views']['vocals']['fused_p_ai_pct']}%）→ 人声75%/混音25%保守折中 {dual_view.get('consensus_p_ai_pct')}%")
                        elif dv_mode == "conflict-consensus":
                            label = (f"双视角冲突（混音 {dual_view['views']['mix']['fused_p_ai_pct']}% / 人声 {dual_view['views']['vocals']['fused_p_ai_pct']}%）"
                                     f"→ 混音 65% / 人声 35% 保守折中 {dual_view.get('consensus_p_ai_pct')}%")
                        else:
                            label = "双视角复核完成"
                        emit({"type": "progress", "stage": "models", "pct": 90, "label": label})
            except Exception as e:  # noqa: BLE001
                log.exception("dual-view scoring failed")
                model_errors.append(f"双视角取证: {type(e).__name__}: {e}")
        if not model_outputs:
            model_errors.append("所有神经检测模型均未能完成推理，仅保留声学取证结果")

    # ---------- 3a-2) 整曲 AI 音乐生成检测（独立第三视角，仅歌曲） ----------
    music_gen: dict[str, Any] = {
        "available": False, "applicable": False, "level": "na",
        "reason": "非歌曲路径，不适用整曲 AI 音乐生成检测",
    }
    if content_type == "song":
        try:
            from .config import AST_MUSIC_DIR, MUSIC_GEN
            mg_ready = ((AST_MUSIC_DIR / "model.safetensors").exists()
                        and (AST_MUSIC_DIR / "config.json").exists())
            audio_len_s = float(len(audio16k)) / float(SR)
            min_dur = float(MUSIC_GEN.get("min_duration_s", 12.0))
            if audio_len_s < min_dur:
                music_gen = {
                    "available": bool(mg_ready), "applicable": False, "level": "na",
                    "reason": f"音频 {audio_len_s:.1f} s < {min_dur:.0f} s，整曲生成模型在短片段上易把真实音乐误判为 AI，故不参与校准",
                }
            elif not mg_ready:
                music_gen = {"available": False, "applicable": False, "level": "na",
                             "reason": f"缺少整曲 AI 音乐生成模型文件：{AST_MUSIC_DIR}"}
                model_errors.append("整曲 AI 音乐生成检测: 模型文件缺失，未参与")
            else:
                emit({"type": "progress", "stage": "music_gen", "pct": 90,
                      "label": "整曲 AI 音乐生成检测：AST-Music-60s 整曲频谱（独立第三视角）"})
                music_gen = manager.score_ast_music(audio16k)
                music_gen["model"] = "ast_music"
                emit({"type": "progress", "stage": "music_gen", "pct": 91,
                      "label": f"整曲 AI 音乐生成检测完成：P(AI 音乐) {music_gen.get('p_ai_pct', 50):.1f}% · {music_gen.get('n_chunks', 1)} 块"})
        except Exception as e:  # noqa: BLE001
            log.exception("ast music scoring failed")
            music_gen = {"available": False, "applicable": False, "level": "na",
                         "reason": f"整曲 AI 音乐生成检测失败：{type(e).__name__}: {e}"}
            model_errors.append(f"整曲 AI 音乐生成检测: {type(e).__name__}: {e}")

    # ---------- 3b) 视频画面 AI 检测（仅视频容器） ----------
    if info.get("is_video") or info.get("has_video"):
        emit({"type": "progress", "stage": "visual", "pct": 90,
              "label": "画面 AI 检测：均匀抽帧 · 多模型逐帧 · 人脸与时序取证"})
        try:
            from .vision import VISION_MANAGER, analyze_video_visual, visual_unavailable
            if not VISION_MANAGER.status().get("available"):
                VISION_MANAGER.warmup()
            visual = analyze_video_visual(input_path, workdir, job_id, info, manager=VISION_MANAGER)
        except Exception as e:  # noqa: BLE001
            log.exception("visual analysis failed")
            try:
                from .vision import visual_unavailable
                visual = visual_unavailable(f"画面分析异常：{type(e).__name__}: {e}", 0.0, info)
            except Exception:
                visual = {"available": False, "applicable": False, "verdict": "unavailable",
                          "label": "画面检测异常", "reason": f"{type(e).__name__}: {e}", "p_ai": None, "frames": []}
        if visual.get("available"):
            emit({"type": "progress", "stage": "visual", "pct": 91,
                  "label": f"画面检测完成：{visual.get('label')}（画面 AI 概率 {visual.get('p_ai')}%）"})
        else:
            model_errors.append(f"画面检测: {visual.get('reason', '不可用')}")
    else:
        visual = {
            "available": False, "applicable": False, "verdict": "not_applicable", "label": "不适用（纯音频）",
            "reason": "音频文件没有视频轨道，画面检测不适用。", "p_ai": None, "frames": [],
            "explanations": {"for_ai": [], "against_ai": [], "caveats": []}, "elapsed_seconds": 0.0,
        }

    # ---------- 4) 声学取证 + 说话人一致性 ----------
    emit({"type": "progress", "stage": "forensics", "pct": 92, "label": "声学取证：频谱 / 谐波 / 微韵律 / 接缝 / 说话人"})
    for_info = dict(info)
    for_info["trimmed"] = bool(info.get("trimmed"))
    # 取与 audio_an 等长的 forensics 输入
    if content_type == "song" and content.get("used_vocals"):
        fb_info = dict(for_info)
        # 分离轨是有损/算法重建结果，不把源编码器截断与分离伪影混为一谈：频谱项仍分析源全带
        forensics = analyze_acoustic_forensics(audio_an, full_an, fb_sr_an, fb_info, "song", stem_used=True)
        # 单独对原始混音做频谱天花板分析，用于曲目高频截断的参考（只读描述，不替换主项）
        try:
            orig_spec = analyze_spectral_ceiling(fullband[: min(len(fullband), fullband_sr * 30)], fullband_sr, for_info, "music")
            for d in forensics["dimensions"]:
                if d["id"] == "spectral_ceiling":
                    d["stem_note"] = "主项基于分离人声轨；原混音采样率与有效带宽见 metrics（仅作参考）"
                    vals = {m["label"]: m["value"] for m in orig_spec.get("metrics", [])}
                    if vals:
                        d["metrics"].append({
                            "label": "原混音采样率 / 有效带宽",
                            "value": f"{vals.get('分析采样率', '—')} / {vals.get('奈奎斯特频率', '—')}",
                            "hint": f"原始混音高频参考：{orig_spec.get('headline', '')}；不改变以人声分离轨为主项的判定",
                        })
        except Exception:
            pass
    else:
        forensics = analyze_acoustic_forensics(audio_an, full_an, fb_sr_an, for_info, content_type, stem_used=False)

    try:
        speaker = analyze_speaker_consistency(audio_an, manager) if content_type != "music" else {"applicable": False, "metrics": []}
    except Exception as e:  # noqa: BLE001
        log.warning("speaker consistency failed: %s", e)
        speaker = {"applicable": False, "metrics": [{"label": "状态", "value": "分析失败", "hint": str(e)[:80]}]}
        model_errors.append(f"说话人一致性: {type(e).__name__}: {e}")
    speaker_dim = build_speaker_dimension(speaker, content_type)

    dims = forensics["dimensions"]
    # 顺序：频谱 → 谐波 → 韵律 → 说话人 → 接缝 → 元数据
    order = ["spectral_ceiling", "harmonic_texture", "micro_prosody"]
    ordered = [d for k in order for d in dims if d["id"] == k] + [speaker_dim] + [d for d in dims if d["id"] not in order]
    # 给每个维度补充是否进入解释的标记
    for d in ordered:
        d["is_forensic"] = d["id"] not in ("spectral_ceiling",)

    # ---------- 4b) 修音（音高校正）检测 ----------
    emit({"type": "progress", "stage": "pitch", "pct": 94, "label": "修音检测：F0 轨迹 · 半音量化 · 平台与颤音分析"})
    pitch_source = "vocals" if content.get("used_vocals") else "mix"
    pitch_audio = audio_an
    pitch_fallback_note = None
    if content.get("used_vocals"):
        # 分离人声轨若近乎静音（纯伴奏/合成测试音/无明显主唱），回退到混音音轨做修音检测，避免直接判不可用
        try:
            mix_rms = float(np.sqrt(np.mean(np.square(audio16k.astype(np.float32))))) if len(audio16k) else 0.0
            voc_rms = float(np.sqrt(np.mean(np.square(audio_an.astype(np.float32))))) if len(audio_an) else 0.0
            if voc_rms < max(0.003, 0.05 * mix_rms):
                pitch_audio = audio16k
                pitch_source = "mix"
                pitch_fallback_note = (
                    f"Demucs 分离出的人声轨近乎静音（RMS {voc_rms:.4f} vs 混音 {mix_rms:.4f}），"
                    "修音检测已回退到混音音轨；伴奏可能干扰 F0 轨迹，请谨慎解读。"
                )
        except Exception:  # noqa: BLE001
            pass
    try:
        pitch = analyze_pitch_correction(pitch_audio, SR, content_type=content_type, source=pitch_source)
    except Exception as e:  # noqa: BLE001
        log.exception("pitch analysis failed")
        pitch = pitch_unavailable(f"修音分析异常：{type(e).__name__}: {e}", content_type=content_type, source=pitch_source)
        model_errors.append(f"修音检测: {type(e).__name__}: {e}")
    if pitch_fallback_note and pitch.get("available"):
        pitch["fallback_note"] = pitch_fallback_note
        pitch["summary"] = f"{pitch.get('summary', '')}（注意：{pitch_fallback_note}）"
        try:
            pitch["explanation"]["caveats"].insert(0, pitch_fallback_note)
        except Exception:  # noqa: BLE001
            pass
    if pitch.get("available"):
        emit({"type": "progress", "stage": "pitch", "pct": 94,
              "label": f"修音检测：{pitch.get('label')}（修音痕迹指数 {pitch.get('score')}/100）"})
    else:
        emit({"type": "progress", "stage": "pitch", "pct": 94, "label": f"修音检测：{pitch.get('label', '不可用')}"})

    physiology = pitch.pop("physiology", None) if isinstance(pitch, dict) else None

    # ---------- 4b-2) 发音/咬字动力学 + 录音环境/现场痕迹（音频旁证，不改概率） ----------
    emit({"type": "progress", "stage": "pitch", "pct": 95,
          "label": "发音/咬字动力学与录音环境痕迹：音节节奏 · 共振峰 · 清音对比 · 房间声/近讲"})
    try:
        from .articulation import analyze_articulation, articulation_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("articulation import failed")
        analyze_articulation = None
        articulation_unavailable = None
        model_errors.append(f"咬字动力学模块加载失败: {type(e).__name__}: {e}")
    articulation = None
    if analyze_articulation is not None:
        try:
            articulation = analyze_articulation(pitch_audio, SR, content_type=content_type, source=pitch_source)
        except Exception as e:  # noqa: BLE001
            log.exception("articulation analysis failed")
            articulation = articulation_unavailable(f"咬字动力学分析异常：{type(e).__name__}: {e}", content_type=content_type, source=pitch_source)
            model_errors.append(f"咬字动力学: {type(e).__name__}: {e}")
    try:
        from .environment import analyze_environment, environment_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("environment import failed")
        analyze_environment = None
        environment_unavailable = None
        model_errors.append(f"环境痕迹模块加载失败: {type(e).__name__}: {e}")
    environment = None
    if analyze_environment is not None:
        try:
            environment = analyze_environment(audio16k, pitch_audio, SR, source=pitch_source)
        except Exception as e:  # noqa: BLE001
            log.exception("environment analysis failed")
            environment = environment_unavailable(f"环境痕迹分析异常：{type(e).__name__}: {e}", source=pitch_source)
            model_errors.append(f"环境痕迹: {type(e).__name__}: {e}")
    try:
        from .prosody import analyze_prosody, prosody_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("prosody import failed")
        analyze_prosody = None
        prosody_unavailable = None
        model_errors.append(f"语气共鸣模块加载失败: {type(e).__name__}: {e}")
    prosody = None
    if analyze_prosody is not None:
        try:
            prosody = analyze_prosody(pitch_audio, SR, content_type=content_type, source=pitch_source)
        except Exception as e:  # noqa: BLE001
            log.exception("prosody analysis failed")
            prosody = prosody_unavailable(f"语气/共鸣动力学分析异常：{type(e).__name__}: {e}", content_type=content_type, source=pitch_source)
            model_errors.append(f"语气/共鸣: {type(e).__name__}: {e}")

    # ---------- 4b-3) 多声源旁证（同时双声重叠 + 无气口极速双音色交替，不改概率） ----------
    emit({"type": "progress", "stage": "pitch", "pct": 95,
          "label": "多声源旁证：同时双声重叠 · 无气口极速双音色交替"})
    try:
        from .multivoice import analyze_multivoice, multivoice_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("multivoice import failed")
        analyze_multivoice = None
        multivoice_unavailable = None
        model_errors.append(f"多声源模块加载失败: {type(e).__name__}: {e}")
    multivoice = None
    if analyze_multivoice is not None:
        face_visible_hint = None
        try:
            if isinstance(visual, dict) and visual.get("available"):
                face_ratio = float((visual.get("faces") or {}).get("ratio") or 0.0)
                face_visible_hint = bool(face_ratio >= 0.5)
        except Exception:  # noqa: BLE001
            face_visible_hint = None
        try:
            multivoice = analyze_multivoice(
                pitch_audio, SR, content_type=content_type, source=pitch_source,
                face_visible_hint=face_visible_hint,
            )
        except Exception as e:  # noqa: BLE001
            log.exception("multivoice analysis failed")
            multivoice = multivoice_unavailable(f"多声源分析异常：{type(e).__name__}: {e}")
            model_errors.append(f"多声源: {type(e).__name__}: {e}")
    if multivoice and multivoice.get("available"):
        emit({"type": "progress", "stage": "pitch", "pct": 95,
              "label": f"多声源旁证：{multivoice.get('label')}（指数 {multivoice.get('score')}/100）"})

    # ---------- 4b-4) 唱—说声学差异旁证（同段里的唱段 vs 说段：混响/底噪/音色/响度，不改概率） ----------
    emit({"type": "progress", "stage": "pitch", "pct": 95,
          "label": "唱—说声学差异：候选唱段/说段自动分段 · 混响尾音 · 音色 · 响度"})
    try:
        from .speech_song import analyze_speech_song, speech_song_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("speech_song import failed")
        analyze_speech_song = None
        speech_song_unavailable = None
        model_errors.append(f"唱说差异模块加载失败: {type(e).__name__}: {e}")
    speech_song = None
    if analyze_speech_song is not None:
        try:
            speech_song = analyze_speech_song(pitch_audio, SR, content_type=content_type, source=pitch_source)
        except Exception as e:  # noqa: BLE001
            log.exception("speech_song analysis failed")
            speech_song = speech_song_unavailable(f"唱—说声学差异分析异常：{type(e).__name__}: {e}", source=pitch_source)
            model_errors.append(f"唱说差异: {type(e).__name__}: {e}")
    if speech_song and speech_song.get("applicable"):
        emit({"type": "progress", "stage": "pitch", "pct": 95,
              "label": f"唱—说声学差异：{speech_song.get('label')}（指数 {speech_song.get('score')}/100）"})

    # ---------- 4b-5) 口音—语气拟态一致性（表层韵律 vs 底层构音/发声，不改概率） ----------
    emit({"type": "progress", "stage": "pitch", "pct": 95,
          "label": "口音—语气拟态一致性：表层腔调韵律 vs 咬字构音与发声音色联动"})
    try:
        from .accent_tone import analyze_accent_tone, accent_tone_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("accent_tone import failed")
        analyze_accent_tone = None
        accent_tone_unavailable = None
        model_errors.append(f"口音—语气拟态模块加载失败: {type(e).__name__}: {e}")
    accent_tone = None
    if analyze_accent_tone is not None:
        try:
            accent_tone = analyze_accent_tone(pitch_audio, SR, content_type=content_type, source=pitch_source)
        except Exception as e:  # noqa: BLE001
            log.exception("accent_tone analysis failed")
            accent_tone = accent_tone_unavailable(f"口音—语气拟态分析异常：{type(e).__name__}: {e}", content_type=content_type, source=pitch_source)
            model_errors.append(f"口音—语气拟态: {type(e).__name__}: {e}")
    if accent_tone and accent_tone.get("applicable"):
        emit({"type": "progress", "stage": "pitch", "pct": 95,
              "label": f"口音—语气拟态：{accent_tone.get('label')}（指数 {accent_tone.get('score')}/100）"})

    # ---------- 4b-6) 廉价 AI 声学机械感（过纯高频谐波 / 固定正弦颤音 / 死平包络，不改概率） ----------
    emit({"type": "progress", "stage": "pitch", "pct": 95,
          "label": "廉价 AI 声学机械感：高频谐波纹理 · 颤音/音高规整度 · 持续段力度微起伏"})
    try:
        from .mechanical_feel import analyze_mechanical_feel, mechanical_feel_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("mechanical_feel import failed")
        analyze_mechanical_feel = None
        mechanical_feel_unavailable = None
        model_errors.append(f"声学机械感模块加载失败: {type(e).__name__}: {e}")
    mechanical_feel = None
    if analyze_mechanical_feel is not None:
        try:
            mechanical_feel = analyze_mechanical_feel(pitch_audio, SR, content_type=content_type, source=pitch_source)
        except Exception as e:  # noqa: BLE001
            log.exception("mechanical_feel analysis failed")
            mechanical_feel = mechanical_feel_unavailable(f"声学机械感分析异常：{type(e).__name__}: {e}", content_type=content_type, source=pitch_source)
            model_errors.append(f"声学机械感: {type(e).__name__}: {e}")
    if mechanical_feel and mechanical_feel.get("applicable"):
        emit({"type": "progress", "stage": "pitch", "pct": 95,
              "label": f"声学机械感：{mechanical_feel.get('label')}（指数 {mechanical_feel.get('score')}/100）"})

    # ---------- 4c) 声画跨模态一致性（有可见人脸的视频） ----------
    try:
        from .av_sync import analyze_av_sync, av_unavailable
    except Exception as e:  # noqa: BLE001
        log.exception("av_sync import failed")
        analyze_av_sync = None
        av_unavailable = None
        model_errors.append(f"声画一致性模块加载失败: {type(e).__name__}: {e}")
    if analyze_av_sync is not None and (info.get("is_video") or info.get("has_video")):
        emit({"type": "progress", "stage": "av", "pct": 94,
              "label": "声画一致性：口型/表情时序 vs 人声（MediaPipe 478 点 · 共振峰 · 音节包络）"})
        try:
            av_sync = analyze_av_sync(
                input_path, workdir, job_id, info, audio16k=audio_an,
                vocals_path=workdir / "vocals_44k_mono.wav", content=content, visual=visual, emit=emit,
            )
        except Exception as e:  # noqa: BLE001
            log.exception("av sync analysis failed")
            model_errors.append(f"声画一致性: {type(e).__name__}: {e}")
            av_sync = av_unavailable(f"声画一致性分析异常：{type(e).__name__}: {e}", 0.0) if av_unavailable else None
        if av_sync:
            if av_sync.get("applicable"):
                emit({"type": "progress", "stage": "av", "pct": 95,
                      "label": f"声画一致性：{av_sync.get('label')}（声画指数 {av_sync.get('score')}/100）"})
            else:
                emit({"type": "progress", "stage": "av", "pct": 95, "label": f"声画一致性：{av_sync.get('label')}"})
    elif av_unavailable is not None:
        av_sync = av_unavailable("纯音频文件，没有视频画面可做声画一致性分析。")
        av_sync.update({"verdict": "not_applicable", "label": "不适用（纯音频）",
                        "headline": "纯音频文件，无声画一致性分析"})
    else:
        av_sync = None

    # 5) 频谱三联图
    emit({"type": "progress", "stage": "plot", "pct": 95, "label": "绘制法证频谱图"})
    spec_path = workdir / "spectrogram.png"
    cutoff = None
    for d in ordered:
        if d["id"] == "spectral_ceiling":
            cutoff = d.get("cutoff_khz")
    try:
        make_spectrogram_png(audio_an, full_an, fb_sr_an, spec_path, cutoff_khz=cutoff)
        spec_ok = spec_path.exists()
    except Exception as e:  # noqa: BLE001
        log.exception("spectrogram failed")
        spec_ok = False
        model_errors.append(f"频谱图: {type(e).__name__}: {e}")

    # 6) 清理结果结构
    info_clean = _clean_info(info)
    info_clean["duration"] = round(duration, 3)
    quality = forensics["quality"]
    base = {
        "job_id": job_id,
        "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "filename": filename,
        "file_size": int(file_size or input_path.stat().st_size),
        "engine": {"device": str(manager.device), "gpu": manager.gpu_name, "version": APP_VERSION},
        "audio": {
            "duration": round(duration, 3),
            "peaks": bundle["peaks"],
            "info": info_clean,
            "trimmed": bundle["trimmed"],
            "original_duration": bundle["original_duration"],
            "spectrogram_basis": "separated_vocals" if content.get("used_vocals") else "original_mix",
        },
        "spectrogram_ok": spec_ok,
        "model_errors": model_errors,
        "sampled_windows": sampled,
        "pitch": pitch,
        "physiology": physiology,
        "articulation": articulation,
        "environment": environment,
        "prosody": prosody,
        "multivoice": multivoice,
        "speech_song": speech_song,
        "accent_tone": accent_tone,
        "mechanical_feel": mechanical_feel,
        "visual": visual,
        "av_sync": av_sync,
        "music_gen": music_gen,
    }
    emit({"type": "progress", "stage": "fuse", "pct": 97, "label": "融合对数几率、生成证据链"})
    result = finalize_result(base, model_outputs, starts, content, quality, ordered, dual_view=dual_view, music_gen=music_gen)
    result["spectrogram_url"] = f"/api/jobs/{job_id}/spectrogram.png" if spec_ok else None
    result["audio_url"] = f"/api/jobs/{job_id}/audio"
    result["elapsed_seconds"] = round(time.time() - t_start, 2)
    # 证据切片追溯：每条证据绑定视频/音频切片与关键帧 URL（切片文件按需生成）
    try:
        from .evidence_clips import attach_evidence_clips
        attach_evidence_clips(result, job_id, workdir, input_path)
    except Exception as e:  # noqa: BLE001
        log.warning("attach evidence clips failed: %s", e)
    # v1.33 真假切换分段审阅（只做定位与独立复检入口，不改分、不改判决）
    try:
        from .segment_review import attach_segment_review
        attach_segment_review(result, job_id)
    except Exception as e:  # noqa: BLE001
        log.warning("attach segment review failed: %s", e)
    # 存盘
    try:
        caches = result.get("models", [])
        # window_pct 已保留，用于重新打开时绘制模型曲线
        (workdir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log.warning("save result failed: %s", e)
    emit({"type": "progress", "stage": "done", "pct": 100, "label": "完成"})
    return result


def finalize_quick_from_array(
    audio16k: np.ndarray,
    manager: ModelManager,
    job_id: str,
    filename: str = "麦克风录音",
    requested_mode: str = "speech",
    emit: EmitFn = _noop_emit,
    workdir: str | Path | None = None,
) -> dict[str, Any]:
    """实时麦克风结束时：对整段 16k 录音做完整离线复算并返回标准结果。"""
    workdir = Path(workdir) if workdir else Path(".")
    workdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    duration = len(audio16k) / SR
    if duration < 4.05:
        raise RuntimeError("录音不足 4.1 秒，无法形成完整分析窗口")
    fullband = audio16k  # 麦克风 16k 采样
    info = {
        "filename": filename, "format_name": "wav", "audio_codec": "pcm_s16le", "sample_rate": 16000,
        "channels": 1, "bit_rate": 256, "duration": duration, "size_bytes": int(audio16k.nbytes),
        "tags": {}, "is_video": False, "extension": "wav", "trimmed": False, "fullband_sr": 16000,
    }
    content_type = "speech" if requested_mode != "song" else "song"
    content = {
        "requested_mode": requested_mode, "content_type": content_type,
        "type_label": "实时麦克风（语音）" if content_type == "speech" else "实时麦克风（歌声）",
        "audioset": {"available": False}, "used_vocals": False, "stem_used": False,
        "sofia_available": False, "route_note": "实时麦克风采集 · 16 kHz 单声道，不启用自动内容路由", "live": True,
    }
    starts, sampled = make_window_starts(len(audio16k))
    model_outputs, merr = _run_speech_models(manager, audio16k, starts, _noop_emit, 10, 86, enable_sofia=False, content_type=content_type)
    forensics = analyze_acoustic_forensics(audio16k, fullband, 16000, info, content_type, stem_used=False)
    try:
        speaker = analyze_speaker_consistency(audio16k, manager)
    except Exception:
        speaker = {"applicable": False, "metrics": []}
    speaker_dim = build_speaker_dimension(speaker, content_type)
    dims = forensics["dimensions"]
    order = ["spectral_ceiling", "harmonic_texture", "micro_prosody"]
    ordered = [d for k in order for d in dims if d["id"] == k] + [speaker_dim] + [d for d in dims if d["id"] not in order]
    try:
        pitch = analyze_pitch_correction(audio16k, SR, content_type=content_type, source="mic")
    except Exception as e:  # noqa: BLE001
        log.exception("mic pitch analysis failed")
        pitch = pitch_unavailable(f"修音分析异常：{type(e).__name__}: {e}", content_type=content_type, source="mic")
    visual = {
        "available": False, "applicable": False, "verdict": "not_applicable", "label": "不适用（实时麦克风）",
        "reason": "实时麦克风采集的是音频流，没有视频画面。", "p_ai": None, "frames": [],
        "explanations": {"for_ai": [], "against_ai": [], "caveats": []}, "elapsed_seconds": 0.0,
    }
    spec_path = workdir / "spectrogram.png"
    cutoff = next((d.get("cutoff_khz") for d in ordered if d["id"] == "spectral_ceiling"), None)
    spec_ok = False
    try:
        make_spectrogram_png(audio16k, fullband, 16000, spec_path, cutoff_khz=cutoff)
        spec_ok = spec_path.exists()
    except Exception:
        pass
    info_clean = _clean_info(info)
    mic_phys = pitch.pop("physiology", None)
    try:
        from .articulation import analyze_articulation as _art_fn
        mic_art = _art_fn(audio16k, SR, content_type=content_type, source="mic")
    except Exception:  # noqa: BLE001
        mic_art = None
    try:
        from .environment import analyze_environment as _env_fn
        mic_env = _env_fn(audio16k, audio16k, SR, source="mic")
    except Exception:  # noqa: BLE001
        mic_env = None
    try:
        from .prosody import analyze_prosody as _pros_fn
        mic_pros = _pros_fn(audio16k, SR, content_type=content_type, source="mic")
    except Exception:  # noqa: BLE001
        mic_pros = None
    try:
        from .multivoice import analyze_multivoice as _mv_fn
        mic_mv = _mv_fn(audio16k, SR, content_type=content_type, source="mic", face_visible_hint=False)
    except Exception:  # noqa: BLE001
        mic_mv = None
    try:
        from .speech_song import analyze_speech_song as _ss_fn
        mic_ss = _ss_fn(audio16k, SR, content_type=content_type, source="mic")
    except Exception:  # noqa: BLE001
        mic_ss = None
    try:
        from .accent_tone import analyze_accent_tone as _at_fn
        mic_at = _at_fn(audio16k, SR, content_type=content_type, source="mic")
    except Exception:  # noqa: BLE001
        mic_at = None
    try:
        from .mechanical_feel import analyze_mechanical_feel as _mf_fn
        mic_mf = _mf_fn(audio16k, SR, content_type=content_type, source="mic")
    except Exception:  # noqa: BLE001
        mic_mf = None
    base = {
        "job_id": job_id, "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "filename": filename, "file_size": int(audio16k.nbytes), "engine": {"device": str(manager.device), "gpu": manager.gpu_name, "version": APP_VERSION},
        "audio": {"duration": round(duration, 3), "peaks": _peaks(audio16k), "info": info_clean, "trimmed": False, "original_duration": duration, "spectrogram_basis": "original_mix"},
        "spectrogram_ok": spec_ok, "model_errors": merr, "sampled_windows": sampled,
        "pitch": pitch, "physiology": mic_phys, "articulation": mic_art, "environment": mic_env,
        "prosody": mic_pros, "multivoice": mic_mv, "speech_song": mic_ss, "accent_tone": mic_at,
        "mechanical_feel": mic_mf,
        "visual": visual,
        "music_gen": {"available": False, "applicable": False, "level": "na",
                      "reason": "实时麦克风采集，不启用整曲 AI 音乐生成检测"},
        "av_sync": {
            "available": False, "applicable": False, "verdict": "not_applicable",
            "label": "不适用（实时麦克风）", "headline": "实时麦克风只有音频流，无声画一致性分析",
            "summary": "实时麦克风采集的是音频流，没有视频画面。", "reason": "实时麦克风采集的是音频流，没有视频画面。",
            "score": None, "av_p_ai": None, "confidence": {"score": 0.0, "label": "—"},
            "quality": {}, "components": [], "metrics": {}, "metrics_cards": [], "frames": [], "timeline": [],
            "breath": {"count": 0, "per_min": 0.0, "events": [], "note": ""}, "live_context": {},
            "explanations": {"for_ai": [], "for_real": [], "caveats": []},
            "suggested_logit_delta": 0.0, "plot_url": None,
        },
    }
    result = finalize_result(base, model_outputs, starts, content, forensics["quality"], ordered)
    result["spectrogram_url"] = f"/api/jobs/{job_id}/spectrogram.png" if spec_ok else None
    result["audio_url"] = f"/api/jobs/{job_id}/audio"
    result["elapsed_seconds"] = round(time.time() - t0, 2)
    (workdir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def _peaks(audio: np.ndarray, points: int = 720) -> list[float]:
    from .audio_io import make_peaks
    return make_peaks(audio, points)