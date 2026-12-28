# 声鉴 VoiceTrace · 体验与界面全量优化方案（v1.30 规划）

> 制定日期：2026-12-28 ｜ 基线：v1.29.0（`f0d3214`） ｜ 本轮落地：v1.30.0

## 1. 本轮目标

v1.29 已补齐报告目录、疑点时间轴、互动辨假 2.0 与可复现评测，但用户实际使用时仍有三类体验痛点：

1. **结论页信息密度太高**：打开报告先看到大分数，真正“先听哪几条”“读到哪里了”不够直接；长报告滚动时缺少进度反馈，移动端部分图标按钮缺少可读名称。
2. **清唱 / 无伴奏存在被误当成真人证据的口径风险**：部分 AI 已支持直接输出干声、去除伴奏或重渲染人声，“清唱 = 真唱”是危险误判，必须从模型说明、结果页、打印报告、科普/互动/技术页全链路统一纠正。
3. **交互细节与可访问性不足**：键盘用户没有跳转主内容入口；长页面缺少回到顶部；互动记录项目多但没有快速筛选；小屏下部分纯图标按钮无可访问名称。

本轮**不改任何模型权重、不改综合 AI 概率融合公式、不改 AV 五分量、不改同曲五维与判定阈值**；新增清唱提示只作说明与线索，不参与任何评分或判决。

## 2. 清唱 / 无伴奏边界（全链路）

### 2.1 伴奏能量代理（`core/singing.py`）

- 在 Demucs 成功分离人声后，新增 `estimate_accompaniment_ratio(mix, vocals)`：
  - 取混音与人声（44.1 kHz 单声道、等长对齐）的均方能量 `mix_power = mean(x²)`、`voc_power = mean(v²)`；
  - `ratio = clip(1 − voc_power / mix_power, 0, 1)`：0 表示人声几乎占满混音（疑似清唱），1 表示能量几乎都在伴奏；
  - 静音、过短（<16 采样）、非有限值或 `mix_power < 1e-10` 返回 `None`，不推断。
- 这是 **Demucs 分离能量代理**，不是音乐检测或音源识别；Demucs 分离误差、混响、和声、重编码都会影响结果，因此只作提示。

### 2.2 分档与文案（`summarize_accompaniment`）

| 条件 | level | UI/报告提示 |
| --- | --- | --- |
| `ratio ≤ 0.10` | `vocal_only_suspected` | 疑似无伴奏 / 清唱（`likely_vocal_only = true`） |
| `0.10 < ratio ≤ 0.22` | `light_accompaniment` | 伴奏能量偏弱（可能清唱 / 轻伴奏，`likely_vocal_only = true`） |
| `ratio > 0.22` | `accompaniment_present` | 检测到伴奏能量（`likely_vocal_only = false`，文案仍提醒清唱不是真人证据） |
| `None` | `unknown` | 无法估计伴奏占比（`available = false`） |

所有分档统一附边界说明：**清唱 / 无伴奏只说明缺少伴奏掩蔽，不等于真唱：部分 AI 可以直接生成干声、去除伴奏或重新渲染人声，仍需结合模型指纹、声画、口型与原始文件复核。**

### 2.3 流水线与结果字段（`core/pipeline.py`）

- 歌曲路径成功分离人声并分析后，写入 `result.content.accompaniment = summarize_accompaniment(sep["accompaniment_ratio"])`；
- 进度事件新增一条“伴奏能量估计 X%（仅提示，不计分）”；
- 不写入模型分数、不改变 `score`、`verdict`、`confidence`、`av_score` 或 `same_song`。

### 2.4 评分说明、结果页与打印报告

- `core/scoring.py`：歌曲内容只要使用分离人声就补充「无伴奏不是真唱反证」局限；若 `likely_vocal_only` 为真，额外插入「清唱/无伴奏提示」说明，明确不参与评分或判决；低分区文案改为“未触发模型指纹的片段，也可能是清唱但同样可能来自能输出干声或去除伴奏的 AI”。
- `core/pitch.py`：修音局限与复核建议改为不要把 AI 生成或去伴奏后的清唱当作真人证据。
- 结果页：verdict hero 之后展示琥珀色 `acapella-alert` 横幅（仅当 `content.accompaniment.available && likely_vocal_only`），给出伴奏能量估计、不等于真唱与不参与评分的说明；旧任务无该字段时不显示、不报错。
- 打印报告：新增同主题提示卡，report footer 增加清唱边界句。
- 前端全站口径：首页/听看辨别/互动辨假/技术原理页统一切换为“清唱 / 无伴奏 ≠ 真唱”；`GUIDE_MYTHS` 与互动页常见误读各新增一条“清唱、没有伴奏，像/就是真人”；互动辨假 T05 改为“请他不带伴奏清唱一句（不能直接当真人证据）”，重写 brief/watch/human/ai/caution，明确 AI 可输出干声、去伴奏或重渲染，清唱完美或瑕疵都不能单独定性；互动页新增琥珀提示条。

### 2.5 顺带修复：Demucs 精度残留导致分离回退

端到端验证时发现：其他模型加载器可能改动全局默认 dtype，导致 Demucs 报 `Input type (float) and bias type (struct c10::BFloat16) should be the same`，进而被误判为“人声分离不可用”，歌曲直接走混音路径且伴奏能量提示丢失。修复：`_get_demucs()` 加载时临时固定 `torch.float32` 并在 `finally` 还原调用方默认 dtype，同时对已加载的 `sep.model` 显式 `.to(torch.float32)`。修复后同一缓存视频的人声分离恢复正常，综合分与基线一致。

## 3. 结果页阅读体验

- **优先复核区块（`quickReviewHtml`）**：v1.29 结果页只有目录和时间轴；本轮在 verdict hero 后新增“先看这几条：最值得回放的证据”卡片，取 `reasonsAi` 前 3 条 + `reasonsReal` 首条，每条展示编号、立场 chip、切片时间、标题、详情、`悬浮窗回放` 与 `在证据链中查看 ↓`。点击回放时自动定位并触发对应 `.ev-clip-btn` 的悬浮窗播放；点击查看时滚动到对应 `.reason` 并闪烁高亮，方便普通用户先听疑点、再看完整证据。
- **报告目录进度条**：`#reportNav` 底部新增 `#reportProgress`，根据 `scrollY / (scrollHeight − innerHeight)` 更新阅读进度；当前目录项维护 `aria-current="page"`，横向滚动容器自动把活动项居中。
- **操作按钮补全语义**：结果页导出 JSON、打印/存 PDF、复制结论、检测新文件等按钮补 `title` / `aria-label`，≤560 px 隐藏文字后仍可被读屏识别与长按查看说明。
- **快速复核卡片与清唱提示的响应式样式**：窄屏单列、按钮换行；`prefers-reduced-motion` 下关闭动画；打印时隐藏应用外壳与悬浮按钮。

## 4. 全局界面与交互细节

- **跳到主内容**：`index.html` 顶部新增 `.skip-link`，键盘/读屏用户按 Tab 即可跳过顶栏进入 `#app`；`:focus-visible` 统一高质量焦点环。
- **回到顶部**：新增 `#backToTop` 悬浮按钮，滚动超过 560 px 出现；点击平滑回顶并把焦点还给当前导航项；顶栏滚动后加 `is-scrolled` 阴影态。
- **顶栏当前页**：主导航项同步 `aria-current="page"`。
- **互动辨假记录筛选**：记录器新增筛选条（全部 / 只看未测 / 只看异常 / 只看待复核）与空态提示；切换筛选保持逐项答案与自动保存不变，清空记录或导入后重置为“全部”；隐藏空分组，只显示命中的项目。
- **移动端适配与无障碍**：统一小屏下顶栏横向滚动、卡片内边距、按钮触控尺寸与表格滚动；`prefers-reduced-motion` 与 `@media print` 隐藏动效/悬浮按钮/跳过链接。
- **资源版本**：静态资源查询串升级到 `?v=1.30.0`，首页 eyebrow 更新为 `v1.30`，算力套件下载提示默认版本更新。

## 5. 验证计划

1. `node --check static/app.js`；`py_compile` 覆盖 `app.py`、`core/singing.py`、`core/pipeline.py`、`core/scoring.py`、`core/pitch.py`、`core/config.py`。
2. 新增 `tests/test_accompaniment.py` 6 项：能量比（同轨为 0、伴奏占优符合同比例、静音返回 None）、文案阈值（≤0.10 疑似清唱、0.15 弱伴奏、0.65 有伴奏）、None 边界；全套 `python -m unittest discover -s tests` 173 项通过。
3. 真实 GPU 端到端：上传缓存视频 `data/jobs/24087f542c30/source.mp4`（18.6 s 歌曲），确认人声分离成功、综合 `P(AI)=55.68%` 与 v1.29 基线一致、`content.accompaniment` 落库、清唱提示进入 `explanations.limitations`；旧任务无该字段仍正常打开。
4. 浏览器验收：首页/互动页清唱提示与筛选、结果页优先复核（4 项、悬浮窗外弹、高亮跳转）、目录进度条与 `aria-current`、回到顶部与顶栏状态；清唱横幅真实显示。
5. 同步全部文档版本号到 1.30.0，重建便携版、源码包与算力套件包，按需双平台发布。

## 6. 明确不在本轮的范围

- 低显存分阶段加载与显存释放、模型下载固定 revision/SHA-256/镜像健康检查：需要长时 GPU 实测与下载器改造，保留路线图；
- 同曲鉴定独立打印/PDF 报告：独立模板工作量，保留路线图；
- 在线网页版、数据库对比法、插件后端与公开排行榜：需要云资源/授权数据/多人维护，继续作为长期展望；
- 任何评分公式、阈值、模型权重与综合概率校准：本轮严格不改。