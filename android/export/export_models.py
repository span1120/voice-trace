"""Export VoiceTrace on-device models to ONNX with parity checks.

Run from project root:
  .venv\\Scripts\\python.exe android\\export\\export_models.py --model aasist4
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(ROOT / "models" / "AASIST4"))

OUT_DIR = Path(r"D:\AndroidBuild\onnx")
OUT_DIR.mkdir(parents=True, exist_ok=True)


class AASIST4Onnx(nn.Module):
    """Raw waveform [B, 64600] -> logits [B, 2]. Mirrors score_aasist4 + SeamlessM4T fbank."""

    def __init__(self, model):
        super().__init__()
        self.model = model
        fe = model.ssl_encoder.feature_extractor
        self.register_buffer("mel", torch.from_numpy(np.asarray(fe.mel_filters, dtype=np.float64)))
        self.register_buffer("window", torch.from_numpy(np.asarray(fe.window, dtype=np.float64)))
        n = np.arange(512, dtype=np.float64)[:, None]
        k = np.arange(257, dtype=np.float64)[None, :]
        ang = 2.0 * np.pi * n * k / 512.0
        self.register_buffer("dft_cos", torch.from_numpy(np.cos(ang)))
        self.register_buffer("dft_sin", torch.from_numpy(np.sin(ang)))

    def forward(self, waveform: torch.Tensor) -> torch.Tensor:
        # 1) score_aasist4 official pre-emphasis
        x = torch.cat([waveform[:, :1], waveform[:, 1:] - 0.97 * waveform[:, :-1]], dim=1)
        x = x[:, :64200].to(torch.float64) * 32768.0
        # 2) frame -> DC removal -> per-frame pre-emphasis -> Hann -> rfft 512
        frames = x.unfold(1, 400, 160)  # [B, 399, 400]
        frames = frames - frames.mean(dim=-1, keepdim=True)
        first = frames[..., :1] * (1.0 - 0.97)
        rest = frames[..., 1:] - 0.97 * frames[..., :-1]
        frames = torch.cat([first, rest], dim=-1)
        frames = frames * self.window
        frames = F.pad(frames, (0, 512 - 400))
        re = torch.matmul(frames, self.dft_cos)
        im = torch.matmul(frames, self.dft_sin)
        spec = re * re + im * im  # [B, 399, 257], zero-padded 512-point rFFT
        mel = torch.matmul(spec, self.mel)  # [B, 399, 80]
        mel = torch.log(torch.clamp(mel, min=1.192092955078125e-07))
        # 3) per-mel-bin normalization (ddof=1)
        mean = mel.mean(dim=1, keepdim=True)
        var = ((mel - mean) ** 2).sum(dim=1, keepdim=True) / max(1, mel.shape[1] - 1)
        mel = (mel - mean) / torch.sqrt(var + 1e-7)
        # 4) pad to multiple of 2 with value 1.0, mask 0 on padded frame
        b, t, d = mel.shape
        pad_t = (2 - t % 2) % 2
        if pad_t:
            mel = torch.cat([mel, torch.ones((b, pad_t, d), dtype=mel.dtype, device=mel.device)], dim=1)
            mask = torch.cat([torch.ones((b, t), dtype=torch.long, device=mel.device),
                              torch.zeros((b, pad_t), dtype=torch.long, device=mel.device)], dim=1)
        else:
            mask = torch.ones((b, t), dtype=torch.long, device=mel.device)
        # 5) SeamlessM4T stride=2 frame stacking: (B, T/2, 160), mask keeps odd indices
        feats = mel.to(torch.float32).reshape(b, mel.shape[1] // 2, 160)
        mask = mask[:, 1::2]
        out = self.model.ssl_encoder.model(
            input_features=feats, attention_mask=mask, output_hidden_states=True, return_dict=True)
        stack = torch.stack(out.hidden_states, dim=0)
        weights = torch.softmax(self.model.ssl_encoder.layer_logits[: stack.shape[0]], dim=0)
        h = (weights.view(-1, 1, 1, 1) * stack).sum(dim=0)
        h = self.model.bridge(h)
        return self.model.aasist(h)


def export_with_parity(model, wrapper, name: str, sample_inputs: dict, parity_fn,
                       input_names: list[str], output_names: list[str],
                       dynamic_axes: dict | None = None, opset: int = 17):
    wrapper.eval()
    out_path = OUT_DIR / f"{name}.onnx"
    print(f"[{name}] exporting -> {out_path}", flush=True)
    t0 = time.time()
    with torch.inference_mode():
        torch.onnx.export(
            wrapper, tuple(sample_inputs.values()), str(out_path),
            input_names=input_names, output_names=output_names,
            opset_version=opset, do_constant_folding=True, dynamo=False,
            external_data=True, dynamic_axes=dynamic_axes,
        )
    print(f"[{name}] exported in {time.time()-t0:.1f}s", flush=True)
    import onnx
    m = onnx.load(str(out_path), load_external_data=True)
    # consolidate all weights into one external data file next to the .onnx
    data_name = f"{name}.onnx.data"
    onnx.save_model(m, str(out_path), save_as_external_data=True,
                    all_tensors_to_one_file=True, location=data_name,
                    size_threshold=0, convert_attribute=False)
    # remove per-tensor external files created by the legacy exporter
    for p in OUT_DIR.iterdir():
        if p.is_file() and (p.name.startswith("onnx__") or p.name.startswith("model.") or p.name in ("mel", "dft_cos", "dft_sin")):
            try:
                p.unlink()
            except OSError:
                pass
    print(f"[{name}] consolidated size={out_path.stat().st_size/1e6:.1f}MB + {(OUT_DIR / data_name).stat().st_size/1e6:.1f}MB", flush=True)
    onnx.checker.check_model(str(out_path), full_check=True)
    print(f"[{name}] onnx checker OK, opset={opset}", flush=True)
    import onnxruntime as ort
    sess = ort.InferenceSession(str(out_path), providers=["CPUExecutionProvider"])
    feed = {k: v.numpy() for k, v in sample_inputs.items()}
    ort_out = sess.run(None, feed)[0]
    with torch.inference_mode():
        pt_out = wrapper(*sample_inputs.values()).numpy()
    diff = np.abs(ort_out - pt_out)
    print(f"[{name}] parity onnx-vs-torch max_abs={diff.max():.6f} mean_abs={diff.mean():.6f}", flush=True)
    if parity_fn:
        parity_fn(ort_out, pt_out)
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="aasist4")
    args = ap.parse_args()
    torch.set_num_threads(8)

    if args.model == "aasist4":
        from core.models import ModelManager
        mm = ModelManager()
        m = mm._get("aasist4", mm._load_aasist4).cpu().eval()
        w = AASIST4Onnx(m).eval()
        torch.manual_seed(0)
        rng = np.random.default_rng(7)
        wave = torch.from_numpy(rng.standard_normal((1, 64600)).astype(np.float32) * 0.1)
        with torch.inference_mode():
            ref = m(torch.cat([wave[:, :1], wave[:, 1:] - 0.97 * wave[:, :-1]], dim=1))[:, 1]
        print("reference original score:", ref.item(), flush=True)

        def parity(ort_out, pt_out):
            print("onnx logits:", ort_out, "torch logits:", pt_out, flush=True)

        export_with_parity(w, w, "aasist4", {"waveform": wave}, parity, ["waveform"], ["logits"])

    elif args.model == "spectra":
        from core.models import ModelManager
        mm = ModelManager()
        m = mm._get("spectra", mm._load_spectra).cpu().eval()
        torch.manual_seed(0)
        rng = np.random.default_rng(7)
        wave = torch.from_numpy(rng.standard_normal((1, 64600)).astype(np.float32) * 0.1)
        with torch.inference_mode():
            ref = m(wave)
        print("reference spectra logits:", ref.numpy(), flush=True)

        class SpectraOnnx(nn.Module):
            def __init__(self, model):
                super().__init__()
                self.model = model

            def forward(self, waveform):
                return self.model(waveform)

        w = SpectraOnnx(m).eval()
        export_with_parity(w, w, "spectra", {"waveform": wave},
                           lambda o, p: print("spectra onnx:", o, "torch:", p, flush=True),
                           ["waveform"], ["logits"])

    elif args.model == "sofia":
        from core.sofia_runtime import load_raw_net_sofia
        sof = load_raw_net_sofia(ROOT / "models" / "SOFIA", torch.device("cpu"))
        rn = sof.rawnet.eval()
        # materialize fixed SincConv filters once (SincConv.forward rebuilds them with numpy every call)
        with torch.no_grad():
            rn.Sinc_conv(torch.zeros(1, 1, 64600))

        class FixedSincConv(nn.Module):
            def __init__(self, sinc):
                super().__init__()
                k = sinc.kernel_size
                self.padding = sinc.padding
                self.stride = sinc.stride
                self.dilation = sinc.dilation
                self.register_buffer("filters", sinc.band_pass.detach().clone().unsqueeze(1).float())

            def forward(self, x):
                return F.conv1d(x, self.filters, stride=self.stride, padding=self.padding,
                                dilation=self.dilation)

        b = rn.Sinc_conv.band_pass.detach().clone()
        rn.Sinc_conv = FixedSincConv(rn.Sinc_conv)
        rn.Sinc_conv.filters.copy_(b.unsqueeze(1).float())
        rn.to(torch.device("cpu"))

        class SofiaOnnx(nn.Module):
            def __init__(self, sofia):
                super().__init__()
                self.rawnet = sofia.rawnet
                self.projector = sofia.projector
                self.fusion = sofia.fusion
                self.head = sofia.head

            def forward(self, waveform):
                peak = waveform.abs().amax(dim=1, keepdim=True).clamp(min=1e-9)
                w = waveform / peak
                _, emb = self.rawnet(w, return_embedding=True)
                z = F.normalize(emb.float(), dim=1, eps=1e-6)
                z = self.projector(z)
                z = self.fusion(z)
                z = F.normalize(z, dim=1, eps=1e-6)
                logits = self.head(z)
                return torch.softmax(logits.float(), dim=1)[:, 1:2]

        torch.manual_seed(0)
        rng = np.random.default_rng(7)
        wave = torch.from_numpy(rng.standard_normal((1, 64600)).astype(np.float32) * 0.1)
        w = SofiaOnnx(sof).eval()
        with torch.inference_mode():
            p_ref = sof.predict(wave.numpy())[0]
            p_onnx_mod = w(wave).item()
        print("reference sofia p:", p_ref, "wrapper", p_onnx_mod, flush=True)
        export_with_parity(w, w, "sofia", {"waveform": wave},
                           lambda o, p: print("sofia onnx:", o, "torch:", p, flush=True),
                           ["waveform"], ["p_ai"])


if __name__ == "__main__":
    main()
