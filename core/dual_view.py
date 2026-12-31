"""双视角交叉取证（原始混音 × Demucs 分离人声）：完整版与极速版共用的纯计算逻辑。

本模块只做概率/对数几率融合与仲裁，不加载模型、不读写文件，便于极速版按需复用，
保证轻量复核与完整版采用同一套门槛与输出口径。
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .config import (
    DUAL_VIEW_CONFLICT_WEIGHTS,
    SINGING_CONSENSUS,
    SINGLE_VIEW_CONSENSUS,
)
from .models import sigmoid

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
