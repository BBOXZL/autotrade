# CONTRIBUTING

本项目欢迎 PR。请遵循以下流程：

1. **Fork 本仓库**
2. **创建功能分支** (`git checkout -b feature/xxx`)
3. **确保测试通过** (`python -m unittest discover -s tests`)
4. **提交 PR**

### 开发规范

- 所有交易动作必须经过 `TradeAction`，不允许绕过风控
- 新功能必须有测试覆盖
- PR 描述必须清晰说明改动和验收方式

### 安全

- 永远不要将 API Key、Token 提交到仓库
- 敏感信息使用环境变量/external secret manager
- 发现安全漏洞请发邮件而非提交 Issue
