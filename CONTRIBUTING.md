# 贡献指南

欢迎提交 issue、修复和新的取证思路。

## 提交前

1. **不要提交模型权重、用户音视频或检测记录**：`models/`、`data/`、`.cache/`、`.venv/`、`tools/ffmpeg/`、`tools/mp_libs/` 已被 `.gitignore` 忽略，请不要绕过。
2. **许可兼容**：新增依赖或模型前，先确认其许可与本项目“代码 MIT + 模型权重按上游许可单独下载”的模式兼容；不要引入要求整个项目改用 AGPL/GPL 且与当前分发方式冲突的代码。
3. **保留可解释性**：任何评分/融合逻辑的改动，都应同步更新结果页的解释文本、`TECHNICAL_REPORT.md` 的公式与局限说明，并在至少一真一假样本上给出回归结果。
4. **不要夸大准确率**：文档中的实测数字必须注明样本量、来源与局限；单一案例只能叫工程校准，不能写成通用准确率。

## 开发环境

- Windows 10/11、Python 3.12、NVIDIA GPU（建议 ≥8 GB 显存，16 GB 更稳）。
- 安装与启动步骤见 `README.md` 的「从零安装」；当前机器已有完整环境时可跳过。
- 提交前请至少运行：

```powershell
.\.venv\Scripts\python.exe -m py_compile core\config.py core\pipeline.py core\scoring.py app.py
node --check static\app.js
```

## 报告问题

请提供：输入类型（音频/视频/直播录屏）、时长与编码参数、可复现的最小片段（注意去除隐私信息）、预期与实际结果、`/api/health` 输出。安全问题请勿在公开 issue 中粘贴密钥或个人信息。