# 贡献指南（Contributing）

欢迎提交 Issue、修复、新检测思路、评测数据（需授权/脱敏）、文档与科普内容。**不需要你是算法专家**：装环境踩坑、界面文案、翻译、硬件适配、未来在线版共建经验同样有价值。特别欢迎有云服务资源或后端/运维经验的朋友加入，一起完善面向大众的在线版（当前暂不提供官方在线服务）。

> 参与本项目即表示你同意遵守 [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)。安全漏洞请按 [`SECURITY.md`](SECURITY.md) 私密报告，不要公开开 Issue。

## 1. 许可与权限（先看）

- **代码/文档采用 MIT**：提交 PR 即表示你同意你的贡献以 MIT 许可合并；**不需要 CLA**，也不要求版权转让。建议 `git commit -s` 添加 DCO 签名（`Signed-off-by: 你的名字 <邮箱>`）。
- **任何人都可以优化升级**：公共仓库允许任何人 fork、修改、再分发；你可以在自己的 fork 中做商用模型替换、低显存优化、移动端/在线版等，并独立发布（MIT 允许）。欢迎把通用改进通过 PR 回馈上游。
- **模型权重不入库**：`models/`、`.cache/`、`data/`、`.venv/`、`tools/ffmpeg/`、`tools/mp_libs/` 已在 `.gitignore`。不要提交权重、用户音视频、检测记录、访问口令或 `.env`。
- **许可兼容**：新增依赖/模型前先确认许可与“代码 MIT + 模型权重按上游许可单独下载”的模式兼容；不要引入要求整个项目改为 AGPL/GPL 的代码，也不要把非商用/未声明许可的权重打进 Release。详见 [`MODELS.md`](MODELS.md) 与 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

## 2. 可以怎么贡献

| 类型 | 入口 / 说明 |
| --- | --- |
| 报告 Bug / 安装失败 | Issue →「Bug 报告」模板；附 `/api/health`、版本、系统/显卡、复现步骤、脱敏日志 |
| 报告模型判错 / 样本反馈 | Issue →「模型质量 / 样本反馈」模板；说明是真唱/AI/修音/未知、生成器、编码、是否原创/授权，附可公开的脱敏片段或分项 JSON |
| 新功能 / 新检测维度 | 先开 Issue 讨论；说明科学依据、参考文献、预期输入、会不会改概率、如何验证 |
| 改进算法/评分 | 必须有真/假对照回归；同步更新 `TECHNICAL_REPORT.md` 的公式、阈值与局限，以及结果页/技术页解释 |
| 文档 / 翻译 / 科普 | 修正错别字、补英文摘要、把「听看辨别」写得更易懂；不要夸大准确率 |
| 未来在线版共建 / 低显存优化 | 在线版暂不提供官方服务；欢迎有云 GPU、后端与运维经验的朋友一起完善 `deploy/` 与公开模式代码、分享 OOM 记录与显存优化方案；不要公开服务器 IP/口令 |
| 社区支持 | 回答 Discussions/Issues、整理常见问题、维护 `ROADMAP.md` |

## 3. 开发环境与代码地图

- 安装：见 [`README.md`](README.md)「从零安装」与 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md)。
- 代码地图与流水线：见 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) 第 2 节。
- 快捷自检：

```powershell
.\.venv\Scripts\python.exe -m compileall -q app.py core scripts tests
node --check static\app.js
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts\setup_models.py --check
```

## 4. 提交 PR 的期望

1. **小而聚焦**：一个 PR 解决一个问题；大改拆分，先开 Issue/RFC 对齐方向。
2. **可解释**：评分/融合/阈值改动必须说明：改了什么、为什么更科学、对哪些样本有影响、是否可能增加真唱误报。不要写“提升准确率”而不给证据。
3. **回归证据**：至少给出一真一假样本的前后分数；涉及歌曲路径的，请同时核对 `score.consensus_calibration`、`score.av_adjustment`、`explanations.formula` 与 `limitations`。仅凭单一案例只能称工程校准，不能写成通用准确率。
4. **测试与检查**：纯逻辑加 `tests/` 单元测试；UI 改动附脱敏截图；改前端记得更新 `static/index.html` 的 `?v=` 缓存版本（发版时由维护者统一改也可）。
5. **文档同步**：行为或界面变化同步更新 `README.md` / `TECHNICAL_REPORT.md` / `CHANGELOG.md` / 技术页说明；涉及许可/模型更新 `MODELS.md`。
6. **保留边界**：不把弱旁证包装成“铁证”；不声称已做歌词识别/原唱逐字比对或情绪读心；检测结果是统计性取证，不构成司法鉴定。
7. **提交信息**：建议 Conventional Commits 风格，例如：
   - `fix(scoring): ...`
   - `feat(ui): ...`
   - `docs: ...`
   - `test: ...`
   - `chore: ...`

## 5. 新增模型 / 检测维度的检查清单

- [ ] 上游许可明确，且与代码 MIT 分发兼容（或仅可选、不默认下载/不随仓库分发）
- [ ] `MODELS.md` / `THIRD_PARTY_NOTICES.md` 已记录来源、许可、体积与商用限制
- [ ] 新模块独立、失败可降级为 `available: false`，不阻断主流水线
- [ ] 不加载权重也能跑的纯逻辑测试已覆盖
- [ ] 真/假样本回归、显存/耗时记录与失效条件已写入 `TECHNICAL_REPORT.md`
- [ ] 结果页、打印报告、技术页与 JSON 字段一致
- [ ] 没有提交权重、用户媒体、缓存或大文件

## 6. 报告问题与沟通

- Bug / 功能 / 模型反馈：GitHub Issues（使用模板）
- 问答与开放讨论：GitHub Discussions（仓库开启后）
- 安全漏洞：**不要公开**，用 Security Advisories 或联系维护者（见 `SECURITY.md`）
- 商业授权：先看 `MODELS.md`；当前非商用模型需替换或取得上游授权

维护者会尽量在 3–7 个工作日内给出首次回应；社区项目不承诺商业 SLA。想快速推进，欢迎直接提交带测试的最小 PR，或在 `ROADMAP.md` 认领任务。感谢你的贡献！