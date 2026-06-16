# 誓言自动跟单系统 (Autotrade)

基于 Discord 的 Binance USDT-M 全自动跟单交易机器人。

## 功能

- **Discord 实时监停** - 监听指定 KOL 频道的交易信号
- **多模态解析** - 支持文本和图表截图的双通道信号解析，图文冲突自动拒绝
- **AI 图片识别** - 用视觉语言模型从交易图表截图中提取入场/止损/止盈
- **交易风控** - KOL 级独立风控额度、熔断、置信度门槛
- **全链路审计** - 每一笔交易行动都能回溯到原始 Discord 消息
- **紧急停止** - 一键撤销所有挂单并市价平仓
- **Web 管理面板** - 配置 KOL、查看持仓和订单、回测历史战绩、实时统计

## 架构

```
Discord 频道
    |
    v
DiscordGateway (WebSocket + Polling)
    |
    v
SignalParser (文本 + 图片识别)
    |
    v
RiskEngine (风控 + 熔断)
    |
    v
ExecutionEngine -> Binance USDT-M
```

- 所有交易动作统一为 `TradeAction`，不允许绕过风控直接操作交易所
- 纯图片信号可独立触发交易
- 图文冲突信号一律拒绝

## 快速开始

### 环境要求

- Python 3.12+
- Docker（可选）

### 本地运行

```bash
cp .env.example .env
# 编辑 .env，填入必要的 API 密钥
pip install -e .
python -m autotrade.webui
```

打开 `http://localhost:8765` 访问管理面板。

### Docker 部署

```bash
cp .env.example .env
docker compose up -d
```

### 服务器部署

#### 1. 复制到服务器并安装

```bash
rsync -avz ./ your-vps:/opt/autotrade --exclude '.git' --exclude '.venv' --exclude 'logs' --exclude 'data'
ssh your-vps "cd /opt/autotrade && python3 -m venv .venv && .venv/bin/pip install -e ."
```

#### 2. 配置 systemd 服务

```bash
scp deploy/systemd/*.service your-vps:/etc/systemd/system/
ssh your-vps "systemctl daemon-reload && systemctl enable --now autotrade.service"
```

#### 3. 配置 Nginx

```bash
scp deploy/nginx/autotrade.conf your-vps:/etc/nginx/sites-available/
ssh your-vps "ln -s /etc/nginx/sites-available/autotrade.conf /etc/nginx/sites-enabled/ && nginx -t && nginx -s reload"
```

## 环境变量

将 `.env.example` 复制为 `.env` 并填入以下变量：

| 变量 | 说明 |
|------|------|
| `DISCORD_TOKEN` | Discord (self-bot) Token，用于监听频道消息 |
| `AI_API_KEY` | AI 文本解析 API Key |
| `AI_BASE_URL` | AI 文本解析 API 地址 |
| `AI_MODEL` | AI 文本解析模型名 |
| `AI_VISION_API_KEY` | 识图模型 API Key |
| `AI_VISION_BASE_URL` | 识图模型 API 地址 |
| `AI_VISION_MODEL` | 识图模型名 |
| `BINANCE_API_KEY` | Binance API Key |
| `BINANCE_API_SECRET` | Binance API Secret |
| `BINANCE_TESTNET` | 是否使用测试网（true/false） |
| `DATABASE_PATH` | SQLite 数据库路径 |
| `AI_LEARNING_ENABLED` | 是否开启 AI 自主学习（true/false） |
| `DISCORD_WEBHOOK_URL` | Discord Webhook 通知地址（可选） |

## 测试

```bash
python -m unittest discover -s tests
```

## 管理面板

访问 WebUI 可以：

- 配置多个 KOL（每个 KOL 独立的频道、风控额度、执行模式）
- 查看实时持仓和订单
- 回测 KOL 近 30 天历史战绩
- 查看胜率、收益率、RR 等统计
- 配置 AI 模型 API
- 启用/停用自主学习
- 触发紧急停止

默认端口：`8765`

## 项目结构

```
autotrade/
    adapters/          AI、Discord、Binance 接口适配
    cli.py             命令行工具
    config.py          配置管理
    discord_gateway.py Discord 网关 (WebSocket + Polling)
    execution_engine.py 执行引擎
    kol_history.py     KOL 历史回测
    signal_parser.py   信号解析
    risk_engine.py     风控引擎
    state_store.py     SQLite 持久化
    statistics.py      统计引擎
    webui.py           Web 管理面板
tests/                 测试套件
deploy/                部署配置 (systemd, nginx, docker)
docs/                  文档
```

## 开源协议

MIT License - 见 [LICENSE](LICENSE) 文件。

## 风险提示

本系统用于自动化交易执行，存在真实资金风险。使用前必须：

1. 在 Binance 测试网完成验证
2. 小额实盘渐进测试
3. 理解并配置风控参数
4. 演练紧急停止流程

本项目不提供投资建议，不承诺收益。使用者自行承担交易风险。
