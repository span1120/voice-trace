# 获取帮助（Support）

先看这几份文档，90% 的问题已经有答案：

| 我想…… | 看这里 |
| --- | --- |
| 第一次用，不想看长文 | [`快速上手.txt`](快速上手.txt) |
| 确认我的显卡/内存/磁盘能不能跑 | [`配置清单.md`](配置清单.md) |
| 了解功能、界面、证据与实测 | [`README.md`](README.md) |
| 未来在线版共建（当前不提供官方在线版） | [`deploy/README.md`](deploy/README.md) 与 [`.env.example`](.env.example)（仅作社区共建技术储备） |
| 了解算法、公式、阈值与局限 | [`TECHNICAL_REPORT.md`](TECHNICAL_REPORT.md) |
| 模型许可、能否商用、怎么替换模型 | [`MODELS.md`](MODELS.md) 与 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) |
| 参与开发、提交 PR、发版流程 | [`CONTRIBUTING.md`](CONTRIBUTING.md) 与 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) |
| 开源发布、没有账号怎么上线 | [`开源与发布指南.md`](开源与发布指南.md) |

## 提问渠道

- **Bug / 安装失败 / 结果异常**：使用 GitHub Issues 的 Bug 模板；同一问题请先搜索已有 Issue，避免重复。
- **功能建议 / 新检测维度**：使用 Feature Request 模板，说明使用场景、预期行为、是否能提供真/假对照样本与参考文献。
- **模型质量 / 某个样本判错**：使用「模型质量 / 样本反馈」模板，尽量提供**可公开且已获授权**的脱敏片段、引擎版本、`/api/health`、结果 JSON（至少 `score` / `explanations` / 关键模型分项）。
- **安全问题**：**不要公开开 Issue**，请按 [`SECURITY.md`](SECURITY.md) 私密报告。
- **商业授权 / 合作**：请先阅读 [`MODELS.md`](MODELS.md) 的商用边界；当前非商用模型需要替换或取得上游授权。仓库公开后可通过维护者公开联系方式联系。

## 提交问题前请准备

1. 引擎版本（`/api/health` 的 `version`）与系统/显卡/驱动版本；
2. 输入类型（音频/视频/直播录屏）、时长、编码参数（`ffprobe` 输出更佳）；
3. 复现步骤、预期结果与实际结果；
4. `data/server.err.log` 或 `data/server.log` 中相关错误片段（**先脱敏**）；
5. 如涉及某个样本：可公开的脱敏片段、结果 JSON，以及你是否确认它是 AI/真唱/修音/未知。

## 请不要上传

- 未获授权的他人视频/音频、人脸、未成年人素材、直播间私人信息；
- 访问口令、Token、`.env`、服务器公网 IP 与账号密码；
- 模型权重或完整 `models/` 目录（用 `scripts/setup_models.py --check` 给出缺哪些文件即可）。

## 响应预期

这是社区维护的开源项目，维护者会在尽力而为的前提下处理 Issue 与 PR，不承诺商业级 SLA。想加速解决，欢迎直接提交带测试的最小 PR；也欢迎在 `ROADMAP.md` 中认领标注为 `good first issue` / `help wanted` 的任务。