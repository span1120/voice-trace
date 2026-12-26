# VoiceTrace (声鉴) — AI Singing / Voice Forensics Workbench

> **English overview.** Full feature details, evidence explanations, UI guide and deployment notes are currently written in Chinese in [`README.md`](README.md) and [`TECHNICAL_REPORT.md`](TECHNICAL_REPORT.md). This page gives international users and contributors the essentials.

> **Project home & downloads:** GitHub <https://github.com/span1120/voice-trace> · Release v1.15.0: <https://github.com/span1120/voice-trace/releases/tag/v1.15.0> (source zip + SHA-256 attached) · China mirror: <https://gitee.com/span98/voice-trace> · Clone: `git clone --branch v1.15.0 https://github.com/span1120/voice-trace.git`

VoiceTrace is a **local-first, explainable forensics tool for AI-generated singing / speech, pitch correction (Auto-Tune), AI-generated video frames, and audio–visual consistency**. Drop in **any file with an audio track** (audio or video container), or speak into the microphone: the engine runs state-of-the-art open speech-deepfake detectors (AASIST4, Spectra-AASIST3), a singing-specialist model (SOFIA), and an AI-music-generation model (AST-Music-60s), then combines them with acoustic, physiological, articulation, prosody, visual and lip-sync evidence. It outputs a calibrated AI-likelihood score, confidence, and **itemized reasons, formulas and limitations** instead of a single opaque number.

> VoiceTrace is a statistical forensics assistant, **not** a judicial appraisal and not proof by itself.

<img src="static/assets/voicetrace-icon-192.png" width="112" align="right" alt="VoiceTrace app icon">

## Author's note — let the truth sound like the truth

**About the author.** I have worked in music for many years and have spent a lot of time singing and listening closely to breath, diction, resonance, vocal-register transitions and emotional dynamics. I can hear many AI fake-singing performances almost instantly. But I also meet many non-musicians who love music yet cannot tell live singing from pitch correction, pre-recorded lip-sync or fully AI-generated vocals — and many platforms still lack effective oversight of these practices.

**Why VoiceTrace exists.** People who learn music invest years of honest work. They should not have their trust taken away by a zero-cost "perfect voice", and when fake singing becomes indistinguishable, the loss is not only one singer's — it is trust in the whole music ecosystem. **Passing off AI-generated singing as a live human performance to win trust or traffic is deception.** When such "bad money" can masquerade as "good money" at near-zero cost, it crowds out people who truly love music and invest years in training, songwriting and performing — a textbook case of bad money driving out good money. We oppose the deceptive practice itself, not AI technology, and not any individual without verification. I built VoiceTrace and released it under MIT to **let the truth sound like the truth**: a science-based, explainable entry point for ordinary listeners who do not read music theory, and a way for real musicians to protect their work.

**Real-world validation and a simple rule of thumb.** During development, the author batch-tested **100+ live-stream cases** covering AI fake singing and real live singing: **all judgements were correct**. Only **two real-singing cases scored around 60%**; every other real case stayed **below 60%**. On confirmed AI cases, combined judgement reached about **98%**. These are observations from the author's internal test set, **not a guarantee** for every song, generator, microphone or room — reverberation, pitch correction, accompaniment and clip length can move scores. If a performance looks "too perfect" and scores clearly above 60%, slow down, save the original clip, test another segment, and only report AI impersonation through official platform channels after verification.

**Always upload the original, undamaged file.** Use the original audio or screen recording exported from the device — **no re-encoding, clipping, editing or effects added**; avoid compressed/transcoded copies from chat apps or platforms. Longer audio/video gives more windows, more audio–visual sync segments and a fuller evidence chain.

**Join us.** VoiceTrace is MIT-licensed. Musicians, listeners, teachers, students, developers and researchers are all welcome: open Issues, contribute properly licensed test samples, improve detection dimensions, enrich the listening/watching guide, polish the UI, translate docs, or point out our mistakes. See [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`ROADMAP.md`](ROADMAP.md).

### Disclaimer

- Output is **statistical forensic evidence**, not a judicial appraisal, administrative ruling or the sole basis for platform punishment; no single score replaces full evidence and human review.
- The "about 98%" figure and the "100+ live-stream cases all correct, two real cases around 60%, all other real cases below 60%" result come from the author's internal test set and are **not an accuracy guarantee** for all songs, generators or recording environments; both false positives on real singing and false negatives on novel AI fakes are possible.
- **Do not publicly accuse, harass or attack any individual based on a score alone.** Save the original file, test multiple segments, combine the listening/watching guide and human review, and use official platform reporting channels only after verifying AI impersonation or fraud.
- Only upload content you have the right to process; do not upload private material, unauthorized copyrighted content or use the tool for illegal purposes.
- Code is MIT-licensed; model weights follow their upstream licenses (some are non-commercial/research only). See [`MODELS.md`](MODELS.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Highlights (v1.15.0)

- **v1.15 Same-Song Identification (independent auxiliary evidence; not an AI probability)**: upload two takes of the same song recorded at different times (audio or video with an audio track). Each take is vocal-separated with Demucs; F0 (100 fps autocorrelation, 65–1000 Hz) is mapped to a 10 fps 12-bin pitch-class chroma melody skeleton, aligned across 12 circular key transpositions with Sakoe-Chiba-band DTW (content-similarity threshold 62%, allowing different keys, slight tempo changes and edits), then B is mapped frame-by-frame onto A's timeline to compare five dimensions: pitch 32% (`d_eff = 0.7·|median deviation| + 0.3·P90`, `100·exp(−(d_eff/34)^1.45)` after removing global transposition), timing/onset/pauses 28% (onset residual index 55% + onset-envelope correlation 20% + voiced/pause agreement 25%), timbre/resonance 20% (13-dim CMVN-MFCC median Euclidean distance `d`, `100·exp(−(d/1.55)^1.35)`), dynamics 12% (65% loudness-difference index + 35% RMS-envelope correlation, each take normalised by its 75th percentile), waveform detail 8% (`100·clip((r−0.35)/(0.97−0.35),0,1)` from ±2 s max normalised correlation). Outputs a 0–100 **reproduction consistency** score (never an AI probability), confidence, five itemised component cards with formulas/metrics, and 5 s windows (2.5 s hop) that seek both players to the corresponding A/B times with one click. Verdicts: identical SHA-256 → `duplicate_file`; content <62% / duration ratio outside 0.45–2.2 / voiced overlap <1 s → `different_song` / `length_mismatch` / `insufficient_overlap`; waveform correlation ≥0.975 → `near_duplicate`; overall ≥85 with pitch ≥88, timing ≥82, timbre ≥80, dynamics ≥82 → `suspicious_reproduction` (“abnormally high consistency · suspected same template/same source”, strong auxiliary evidence); 65–84 → similar but not extreme; <65 → clear variation. **Context conditions (optional, 6 axes, never alter raw scores, only interpretation)**: recording device (`same_device`), environment (`same_environment`), accompaniment/mix/pitch-correction/compression (`same_processing`), body/voice state (`body_state_changed`, e.g. fatigue/cold/sore throat), emotion/interpretation (`emotion_changed`) and time gap (`long_gap`); unknown items stay unknown. Low consistency across changed conditions **cannot be read as proof of a human** (fatigue/emotion/device legitimately change a singer), while high consistency across changed conditions is more suspicious and highlighted. A Demucs-vocal-too-weak check (`vocal RMS < max(0.0015, 0.02×mix RMS)`) falls back to the mix and explicitly downgrades the result to “weak auxiliary evidence” because shared accompaniment can inflate similarity. Up to the first 4 minutes per take. **Boundaries**: the same arrangement/accompaniment/heavy pitch correction or same mic chain can make a real singer's two takes look very similar; AI can also generate different takes when models/parameters/emotion prompts/seeds change, so low consistency does not prove a human and high consistency is never a standalone verdict — combine with single-file detection and human listening. 12 new unit tests (57 total). UI: new “同曲鉴定” navigation page, dual upload slots, 6 condition selectors, progress page, dual A/B players (browser-compatible video plays directly; HEVC etc. falls back to MP3 audio) with synced play/pause/restart, component cards, window grid, export JSON / copy conclusion.
- **v1.14 beauty/soft-focus filter interference assessment (visual auxiliary evidence; never changes the AI probability)**: live-stream beauty filters smooth pores and fine facial texture, which can make an image-generation detector score the cropped face at 90%+ even when the full frame looks real. VoiceTrace now measures per-frame skin texture inside the Haar face box using a YCrCb skin mask: `grad_ratio = median skin Sobel gradient / p95 strong face edges`, `flat_frac = fraction of skin pixels below max(1.2, 0.03×p95)`, `score = 100 × (0.60×clip((0.22−grad_ratio)/0.12) + 0.40×clip((flat_frac−0.08)/0.17))`, aggregated by the median over valid face frames (≥3 required). Score ≥60 = “beauty/soft-focus filter suspected”, 35–59 = “possible mild smoothing”, <35 = “no obvious smoothing”. When the full frame is below 50% AI but the raw face re-check is ≥50%, a beauty-suspected result suppresses the `face_ai_clue` verdict and marks `face_ai_review_confounded=True` instead of presenting the face score as local AI evidence. This is a skin-smoothing heuristic — not a beauty-camera detector and not a face-swap/identity verdict; high scores do not prove a real face and cannot rule out an AI face with a beauty filter. Regressions on saved portable samples: `50377901ecd2` (full frame 1.37%, raw face 98.5%, beauty 96.8), `615239300495` 85.0, `a97bf37c32f2` 88.9, `d438a71acbf2` 89.8, `08438a3b49b8` 95.0 and `0b740` 60.6 all switch from “face suspected AI” to beauty-confounded; `f5f5` 78.2 / `fa2c` 66.8 / `737b` 92.1 keep their original verdicts and only show the interference note; `191a` (1 valid face frame) is reported unavailable. 6 new unit tests at v1.14 (45 total then; 57 total in v1.15).
- **Any audio/video input** decoded by FFmpeg: WAV, MP3, FLAC, M4A, AAC, OGG, OPUS, WMA, MP4, MKV, MOV, WEBM, AVI, etc.
- **Speech & singing routes** with automatic routing; singing uses Demucs vocal separation and dual-view (mix vs. vocals) cross-forensics.
- **AI audio / singing detection**: AASIST4 + Spectra-AASIST3 (+ SOFIA for singing) + AST-Music-60s whole-track view, with calibrated probabilities and per-window coverage.
- **v1.9 cross-source consensus floor**: corrects diluted strong AI evidence in songs (strong → 86%, convergent → 74%, floor only, never double-counts logit).
- **Pitch-correction (Auto-Tune) detection**: CREPE F0 contour, semitone quantization, plateaus, stepped jumps, vibrato loss.
- **Video frame AI detection**: Smaug + CommunityForensics + raw face-region re-check + v1.14 beauty/soft-focus filter interference gate (e.g. strong beauty smoothing no longer labels the face region as “suspected AI”; full-frame P(AI) is unchanged).
- **Audio–visual consistency**: MediaPipe 478-point lip/mouth/eyebrow dynamics vs. syllable energy, vowel F1 opening and pitch; flags lip-sync/expression decoupling as auxiliary evidence.
- **v1.10 expression–vocal affect congruence (auxiliary)**: MediaPipe 52 facial blendshapes + mouth-corner geometry estimate sustained smiling/tense expression; compared with an acoustic affect proxy from vocal register (median MIDI) and timbre brightness (median spectral centroid), plus mouth-opening-controlled dynamic coupling between smile and voice. Example: a smiling face with a consistently low/dark voice is surfaced as explainable auxiliary evidence (never changes the AI probability; not emotion reading).
- **v1.11 large-dynamic-span timbre uniformity (auxiliary)**: combines pitch span (≥12 semitones), loudness span (≥15 dB) and brightness/spectral-centroid span (≥1.5 octaves); when at least two axes show large dynamics yet low-vs-high-register MFCC timbre distance remains ≤0.86, it flags “large dynamic span with nearly unchanged timbre” (e.g. changing vocal placement/resonance without timbre change) as explainable AI-clone evidence (never changes the AI probability).
- **v1.12 oral-opening vs. vocal-demand consistency (auxiliary, visible-face video only)**: a loud/bright/high vocal needs an open inner mouth; if the audio stays strong while the visible mouth barely opens (inner-lip polygon area `iaper`, inner-lip gap/IOD < 0.035, `jawOpen` < 0.18, inner-lip area below the speaker's 35th percentile for ≥0.5 s), it flags “oral cavity not opened for the vocal demand” (e.g. tongue arched up blocking the cavity, or lip-sync from another source) and checks whether opening increases with vocal demand (Δz, Spearman ρ). **MediaPipe's 478 landmarks contain no tongue keypoints**, so this estimates visible opening only — not a direct view of the tongue, not an articulation diagnosis; it never changes AV sub-scores, AV confidence or the overall AI probability.
- **v1.12 per-evidence clip traceability**: every top-level and module-level evidence item carries a `clip` range and URLs. On demand, FFmpeg cuts a cached 5–15 s clip under `data/jobs/<id>/clips/`: video tasks get an MP4 clip with original picture + sound, a separate MP3 audio clip and a keyframe JPG; audio-only tasks get an MP3 clip. The result page plays clips inline and offers downloads; HTTP Range seeking is supported, and older jobs are enriched automatically when opened.
- **v1.13 visible-cavity check when the mouth is already open (auxiliary)**: the v1.12 oral module could flag a closed mouth but scored “already-open mouth with a blocked cavity” as a match. v1.13 inspects pixels inside the inner-lip 18-point polygon, normalising luminance by the same-frame cheek/nose skin median: dark oral cavity `<0.45` relative luminance, bright tissue fill (tongue/teeth/lip edge) `≥0.55`. On high-demand frames with a clearly open mouth (`gap/IOD ≥ 0.085` and `iaper ≥ 0.012`), `cavity < 15%` with `tissue ≥ 55%` is recorded as “open mouth but insufficient visible cavity”; the blocking must last ≥ 0.5 s before the third component (45%) is enabled. When the cavity component reaches ≥56 it activates `0.35·opening-response + 0.20·demand-coupling + 0.45·cavity` and takes `max(new weighted score, v1.12 legacy score)`; otherwise it falls back to the legacy 60/40 route. On a new 20.7 s live clip the oral score changes from 40.4 (“match”) to 62.6 (“suspicious”: 84.6% of high-demand frames were open yet cavity-blocked, ≈3.67 s, dark cavity median 8.17%, tissue 85%), while four historical samples keep their previous scores (40.4 / 38.0 / 54.8 / 57.2) and overall P(AI) is unchanged. **Still no tongue keypoints in MediaPipe 478 landmarks**: this is a front visible-cavity pixel approximation, not a direct view of the tongue or an articulation diagnosis; it never changes the overall AI probability.
- **v1.13 evidence-clip grouping / deduplication**: clip ranges whose start and end each differ by ≤0.35 s are grouped into `G1/G2…`; every group keeps a single player/download entry, while each evidence item shows its group, time range and shared count with a “play group clip” jump. Members without their own time ranges are explicitly marked as falling back to the timeline’s high-suspicion window. `evidence_clips` is upgraded to `version=2` (`groups`, `group_count`, `shared_group_count`, `unique_count`, `merged_duplicates`, `note`; per-clip `group/group_size/group_label`; group `members`, `fallback_count`); older jobs are regrouped automatically on load. On the new sample, 29 evidence items collapse into 3 groups, merging 26 duplicate players.
- **Explainable acoustic & auxiliary dimensions**: spectral ceiling, harmonic texture, micro-prosody, speaker consistency, splice/phase, provenance; physiology (cross-register timbre + large-dynamic timbre uniformity), articulation, environment, expression micro-dynamics, prosody/resonance, prosody–expression match, expression–vocal affect congruence, oral-opening vs. vocal demand.
- **Roadmap vision — reference audio library & comparative listening (V2–V3)**: see [`ROADMAP.md`](ROADMAP.md) for the planned authorized large-scale corpus, fingerprint/embedding retrieval, DTW alignment, side-by-side A/B listening of original vs. uploaded vs. AI cover, and data/licensing boundaries.
- **Web UI, live microphone, printed HTML report, JSON export**, plus a plain-language listening/watching guide page.
- **Future online edition (community co-build; not offered yet)**: deployment scaffolding (`deploy/`, Docker Compose + Caddy, public-mode code) is kept in the repo for future contributors, but the author currently has no resources to host an official online service. Friends with cloud/operations capacity are welcome to help build it.

## Quick start

### A. Windows + NVIDIA GPU (easiest, no command line)

1. Download/clone this repository to a folder with ≥25–30 GB free disk.
2. Double-click **`一键安装并启动.bat`** (One-click install & start). It installs Python 3.12 if needed, creates `.venv`, installs dependencies, downloads FFmpeg and ≈6 GB of models, creates a desktop shortcut, starts the local service, and opens <http://127.0.0.1:8765>.
3. Later, double-click the desktop shortcut or `启动声鉴.bat`. Double-click `停止声鉴.bat` to stop the engine.

**Requirements:** Windows 10/11 x64; NVIDIA GPU (audio-only ≥8 GB VRAM; full video ≥12 GB, 16 GB recommended); 16 GB RAM; CUDA 12.x driver. See [`配置清单.md`](配置清单.md) for the full hardware checklist (RTX 2060 8 GB is audio-only; full video is not guaranteed).

### B. Manual install (Windows / Linux dev)

```bash
python3.12 -m venv .venv
. ./.venv/bin/activate          # Windows: .\.venv\Scripts\activate
pip install -r requirements.txt
# FFmpeg: put ffmpeg on PATH, or tools/ffmpeg/bin/ffmpeg.exe on Windows
# MediaPipe 1.5.0 is isolated from the main env:
pip install --target tools/mp_libs mediapipe==1.5.0
python scripts/setup_models.py
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

Open <http://127.0.0.1:8765>. Models and `.venv` are not committed; they are downloaded locally.

### C. Online web version — not offered yet (open for community co-build)

**There is currently no official online web version.** The author does not have the cloud GPU, domain/ICP filing and long-term operations resources needed to run a public service, so the online edition is not listed as an available option. The deployment scaffolding (`Dockerfile`, `docker-compose.yml`, `.env.example`, `deploy/`) is retained in the repository for future community contributors. If you have cloud resources or backend/ops experience and would like to help build the public-interest online edition, please open an Issue to get involved; it will only be announced after it is ready. Any public deployment remains bound by the models' non-commercial licenses.

## Privacy and local-first design

All uploads, extracted audio, reports and logs stay in `data/jobs/` on your machine. The local mode binds `127.0.0.1` and does not upload media to any cloud. The repo includes a public-mode code path for future community operators (retention cleanup and hidden global history), but no official online instance is currently operated.

## Licensing — read before commercial use

| Component | License |
| --- | --- |
| This repository's code, scripts, frontend, docs | **MIT** — fork, modify, redistribute, upgrade freely |
| AASIST4, Spectra-AASIST3 weights | **CC BY-NC 4.0 (non-commercial only)** |
| SOFIA weights/code | Research terms (check upstream) |
| AST-Music-60s weights | Model card declares no license — confirm with author before redistribution/commercial use |
| Smaug / CommunityForensics / MediaPipe / WavLM / Demucs / FFmpeg | Respective upstream licenses |

Model weights are **not** in Git or source archives; `scripts/setup_models.py` downloads them from upstream. Full inventory, sizes, replacement notes and commercial-use checklist: [`MODELS.md`](MODELS.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Contributing and governance

Anyone can **fork, modify, redistribute and publish improved versions under MIT** — no CLA required. To get changes into the upstream repository, open an Issue/PR; see:

- [`CONTRIBUTING.md`](CONTRIBUTING.md) — how to report bugs, add a model/dimension, test and submit PRs
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) — code map, dev setup, testing and release process
- [`GOVERNANCE.md`](GOVERNANCE.md) — roles, decisions, maintainer path
- [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) · [`SECURITY.md`](SECURITY.md) · [`SUPPORT.md`](SUPPORT.md)
- [`ROADMAP.md`](ROADMAP.md) · [`CHANGELOG.md`](CHANGELOG.md) · [`开源与发布指南.md`](开源与发布指南.md)

## Docs map

| Document | What's inside |
| --- | --- |
| [`README.md`](README.md) | Full Chinese manual: features, UI, evidence, regressions, FAQ, deployment |
| [`TECHNICAL_REPORT.md`](TECHNICAL_REPORT.md) | Whitepaper: models, formulas, thresholds, calibration, limitations, references |
| [`快速上手.txt`](快速上手.txt) | One-page quick start for non-technical users |
| [`配置清单.md`](配置清单.md) | Minimum/recommended hardware & preflight checklist |
| [`MODELS.md`](MODELS.md) | Model inventory, licenses, download verification, commercial replacement |
| [`deploy/README.md`](deploy/README.md) | Future online co-build deployment notes (not an official service) |
| [`开源与发布指南.md`](开源与发布指南.md) | Publishing without an account, release checklist, community setup |

## Citation

See [`CITATION.cff`](CITATION.cff). Please also cite the upstream models you use (AASIST4/Spectra `arXiv:2612.23279`, SOFIA `arXiv:2606.16612`, AST-Music model card, and others listed in the technical report).