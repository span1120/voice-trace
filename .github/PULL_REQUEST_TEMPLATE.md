## 这个 PR 做了什么

<!-- 简要说明改动与要解决的问题；关联 Issue：Fixes #xxx -->

## 改动类型

- [ ] Bug 修复
- [ ] 新功能 / 新检测维度
- [ ] 评分、校准或阈值调整
- [ ] 前端 / 报告 / 技术页
- [ ] 文档 / 部署 / 脚本
- [ ] 测试 / CI

## 验证

<!-- 写出实际跑过的命令与结果；评分改动请给出一真一假样本前后对比 -->

- [ ] `python -m compileall -q app.py core scripts tests`
- [ ] `node --check static/app.js`
- [ ] `python -m unittest discover -s tests -v`
- [ ] 如改了模型/流水线：跑过真实样本与 AI 样本回归，并记录在 `TECHNICAL_REPORT.md`

```text
粘贴关键测试输出 / 前后分数（脱敏）
```

## 评分 / 科学依据（如适用）

<!-- 新维度或调整融合权重时填写：测什么、为什么科学、失效条件、是否增加真唱误报、是否同步了技术页与局限说明 -->

## 文档与兼容性

- [ ] 已同步 `README.md` / `TECHNICAL_REPORT.md` / `CHANGELOG.md`（如需要）
- [ ] 未包含模型权重、用户音视频、`data/`、`.cache/`、`.venv/` 或密钥
- [ ] 新增模型/依赖已核对许可并更新 `MODELS.md` / `THIRD_PARTY_NOTICES.md`（如需要）
- [ ] 没有夸大准确率；仍保留「统计性取证，不构成司法鉴定」与局限说明

## 截图（UI 改动，请脱敏）

## 其他说明

<!-- 破坏性变更、迁移方式、需要维护者决策的问题等 -->
<!-- 建议 git commit -s 添加 DCO 签名；贡献以 MIT 许可合并，无需 CLA。 -->