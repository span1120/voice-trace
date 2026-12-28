# 可复现评测（benchmark）

`scripts/benchmark.py` 用当前版本的**完整检测流水线**逐条分析你指定的音视频样本，输出 JSON + Markdown 报告，方便社区用同一协议对比版本、阈值与误判。仓库**不内置**任何第三方音视频或标注数据；请只用自己录制、已获授权或明确允许再分发的样本。

## 1. 准备清单（推荐 JSON）

任意目录下放样本与一个 `labels.json`（路径相对清单所在目录）：

```json
{
  "name": "2026-12 直播样本回归",
  "samples": [
    {"path": "clips/ai_01.mp4", "label": "ai", "mode": "auto", "group": "直播-AI", "notes": "已知 AI 假唱"},
    {"path": "clips/real_01.mp4", "label": "real", "mode": "song", "group": "直播-真人", "notes": "原始录屏"}
  ]
}
```

- `label` 只能是 `ai`（AI 假唱/合成）或 `real`（真人）。
- `mode` 可选 `auto` / `speech` / `song`，默认 `auto`。
- `path` 不要重复；`label` 应当来自**独立于 VoiceTrace 的先验标注**（生成来源已知、现场目击、原始素材持有者确认等），不要拿本软件的输出反过来当标签。

也可以用 CSV：`--root samples/ --labels labels.csv`，表头 `path,label[,group]`，路径相对 `--root`。

## 2. 运行

```powershell
# Windows 默认虚拟环境
.venv\Scripts\python.exe scripts\benchmark.py --manifest D:\samples\labels.json --out D:\samples\results\run.json --md D:\samples\results\run.md

# 或 CSV
.venv\Scripts\python.exe scripts\benchmark.py --root D:\samples --labels D:\samples\labels.csv --out D:\samples\results\run.json
```

常用参数：

- `--jobs-dir DIR`：单样本中间文件目录（默认 `data/bench_jobs`），跑完默认删除；加 `--keep-workdirs` 可保留切片和单条报告，便于复核误判。
- `--out` / `--md`：JSON 与 Markdown 输出路径（默认写到 `benchmarks/results/`）。
- 运行会加载本机 GPU 模型，单条耗时与文件时长、是否视频有关；**请勿把 `data/` 或他人的原始音视频提交到 git**。

## 3. 看哪些指标

- **P(AI) ≥ 50% 混淆矩阵**：AI 召回率（TPR）、真人特异度（TNR）、准确率、平衡准确率。
- **P(AI) ≥ 65%**：较保守的“偏 AI”参考线，适合看你把误报压低后还剩多少召回。
- **ROC AUC / Brier**：看整体排序能力与概率校准；小样本波动很大，只作参考。
- **逐样本表与误判清单**：每条包含 P(AI)、结论标签、耗时与失败原因（文件缺失、解码失败、纯音乐无有效人声等）；失败和无法评分样本不计入分母并单独列出。
- 少于 20 条可评分样本时报告会显著标记“探索性小样本，没有统计效力”。

## 4. 边界

- 评测脚本只是复现工具，**不替代**独立、足量、授权样本上的正式验证，也不改变项目对外口径：AI 假唱准确率高达 **98%**、真人检测率一般不超过 **60%**（来自作者已测试的一百多个直播案例；样本构成不同结果会变）。
- 视频比音频能提供更多声画/口型旁证，文件越长时间窗越多；请使用未二次转码、未剪辑的原始文件，并在同一清单里记录采集条件。
- 如果某条结果与预期不符，请保留 `--keep-workdirs` 的 `result.json` 与原始文件时间点，按技术报告核对相应旁证切片后再讨论阈值，不要直接改标签“凑”指标。
- 社区分享评测结果时，请附清单元信息（样本来源类别、数量、时长范围、版本、是否用 GPU）与完整 JSON；缺少原始数据的排行榜只能作为自报结果，不能当成第三方认证。