# 誓言自动跟单系统 README 设计规格

## 1. 文档目的

本规格用于指导重写新项目 `README.md`。目标 README 不是当前 ROBAT 代码的已实现能力说明，而是一个面向后续 vibecoding 的新项目蓝图和 AI/Codex 工作说明书。

README 需要让后续开发者或 AI 明确：

- 项目要做什么，不做什么。
- 第一版只聚焦 Binance USDT-M，不保留 cTrader/XAUUSD 执行链路。
- 自动跟单的业务规则、模块边界和数据流。
- 哪些行为必须自动执行，哪些行为必须拒绝。
- WebUI 第一版必须具备完整控制台能力，但不追求视觉美观。
- 所有交易动作、解析过程、拒绝原因和交易所返回都必须可审计。

## 2. 项目定位

项目名称：`誓言自动跟单系统`

项目类型：面向 Discord KOL 聚合频道的自动跟单系统。

核心目标：

从 Discord 中不同 KOL 对应频道实时获取文本、图片或混合消息，提取有效交易信息，标准化为交易信号或后续管理动作，并在 Binance USDT-M 合约账户中自动执行开仓、平仓、调仓、止盈止损等操作。

README 需要明确本项目参考当前 ROBAT 项目和 `xuanzheng799-sketch/-` 仓库，但这是一个新项目设计：

- 继承 Discord 接入、AI 解析、视觉识别、风控、WebUI、审计等方向。
- 第一版只接 Binance USDT-M。
- 不把旧仓库中的 cTrader/XAUUSD 黄金链路作为第一版范围。
- 新项目允许纯图片信号独立触发交易，这是对旧 README 中“图片只做辅助”的变更。
- 新项目允许后续管理消息自动执行，这是对旧 README 中“不执行 TP hit / close / move SL / add / scale in 等维护消息”的变更。

## 3. 顶部 README 结构

目标 README 顶部应包含以下章节：

```text
# 誓言自动跟单系统

## 文档用途
## 项目目标
## 参考来源
## 核心原则
```

`文档用途` 必须说明：

- 这是新项目蓝图。
- 用于后续 AI/Codex vibecoding。
- README 中部分能力是目标设计，不代表当前代码已实现。

`核心原则` 必须包含：

- 功能正确性优先，不追求早期 WebUI 美观。
- 自动执行必须经过解析、证据融合、风控、动作生成、交易所执行、回报落库。
- 所有数据保存，除非用户手动清理。
- 所有交易动作必须可审计、可回放、可解释。
- 文本与图片冲突时拒绝执行。
- WebUI 不得绕过风控直接下单。

## 4. 第一版范围决策

README 必须明确以下已确认决策：

| 主题 | 决策 |
| --- | --- |
| 执行市场 | 只做 Binance USDT-M 合约 |
| cTrader/XAUUSD | 第一版不保留 |
| 自动化等级 | 每个频道/KOL 支持全自动或只解析/人工确认 |
| 图片信号 | 纯图片可以作为独立信号，只要识别出必要字段 |
| 图文冲突 | 拒绝执行，记录冲突原因 |
| KOL 模型 | 一个 Discord 频道对应一个 KOL |
| KOL 启停 | 每个 KOL 可独立启停 |
| 风险额度 | 每个频道/KOL 单独配置每笔最大亏损金额 |
| 后续管理消息 | 自动执行开仓后管理动作，但必须匹配到对应仓位 |
| 管理消息匹配 | 匹配同一 KOL/频道下最近一笔仍活跃的同币种仓位；找不到或多笔冲突则拒绝 |
| 现价信号 | 使用市价单 |
| TP 规则 | 优先使用 KOL TP；缺失 TP 时使用系统 RR 模板补齐 |
| SL 规则 | 缺失 SL 时按固定百分比生成默认 SL |
| 默认 SL | 第一版采用入场价反向固定百分比 |
| 数据保存 | 保存原始消息、图片 URL、AI 解析、标准信号、交易动作、交易所返回、风控结果、总结报表；不保存图片原文件 |
| WebUI | 第一版完整控制台，不追求美观 |
| 回测 | 基于历史信号和 K 线数据，模拟手续费、滑点、触发顺序、TP/SL、加减仓、移动止损 |
| 权限 | 管理员 + 只读访客 |
| Binance 账户 | 第一版只支持一个 Binance USDT-M 账户 |
| README 风格 | 偏 AI/Codex 工作说明书，强调规则、禁止事项、实现顺序、验收标准 |

## 5. 核心业务流程

README 中应固定主流程：

```text
Discord KOL 聚合频道
  -> 频道/KOL 路由识别
  -> 原始消息与图片 URL 落库
  -> 文本解析 + 图片识别
  -> 证据融合与冲突检查
  -> 标准化信号生成
  -> 风控检查
  -> 仓位大小计算
  -> Binance USDT-M 执行
  -> 后续管理消息实时匹配
  -> 开仓/平仓/调仓/止盈止损动作
  -> 交易所回报落库
  -> WebUI 审计、配置、统计、回测
```

README 必须说明后续实现不得绕过该链路。

## 6. 标准化数据模型

README 应定义两个核心对象：`StandardSignal` 和 `TradeAction`。

### StandardSignal

```text
StandardSignal
- signal_id
- source_channel_id
- kol_id
- raw_message_id
- symbol
- side: LONG | SHORT
- entry_type: MARKET | LIMIT | RANGE
- entry_prices
- stop_loss
- take_profits
- leverage
- confidence
- evidence: TEXT | IMAGE | TEXT_IMAGE
- status: PENDING | APPROVED | REJECTED | EXECUTED | CLOSED
- reject_reason
```

### TradeAction

```text
TradeAction
- action_id
- signal_id
- kol_id
- symbol
- action_type:
  OPEN
  CLOSE_FULL
  CLOSE_PARTIAL
  MOVE_SL
  MOVE_TP
  ADD_POSITION
  REDUCE_POSITION
  CANCEL_ENTRY
- requested_by: SIGNAL | MANAGEMENT_MESSAGE | WEBUI
- risk_amount
- calculated_quantity
- exchange_order_ids
- status
- error_reason
```

README 中必须规定：

- 解析器只能输出 `StandardSignal` 或拒绝原因。
- 所有交易意图都必须转成 `TradeAction`。
- `signal_parser` 不允许直接调用交易所 API。
- WebUI 手动操作也必须生成 `TradeAction`。
- 所有 `TradeAction` 必须经过风控检查和审计落库。

## 7. 模块架构

README 应按以下模块描述新项目：

```text
discord_ingest/
  连接 Discord 或接收聚合频道消息
  保存原始文本、图片 URL、频道、KOL、时间

kol_routes/
  管理频道和 KOL 的绑定关系
  控制每个 KOL 的启停、风险额度、执行模式

signal_parser/
  文本解析、图片识别、证据融合
  输出 StandardSignal 或拒绝原因

position_matcher/
  负责把后续管理消息匹配到已有活跃仓位

risk_engine/
  计算仓位大小
  检查每笔最大亏损、每日亏损、重复仓位、最大持仓数等

execution_engine/
  只负责 Binance USDT-M 下单、撤单、平仓、改单
  不负责解析，不负责业务判断

state_store/
  SQLite 或后续可替换数据库
  保存所有原始消息、解析、动作、订单、回报、统计

webui/
  完整控制台
  支持频道/KOL配置、风险参数、手动启停、审计、持仓、订单、日志、统计、回测、权限
```

模块边界必须写清楚：

- `signal_parser` 不直接下单。
- `execution_engine` 不自行决定是否交易。
- `risk_engine` 是所有交易动作前的必经步骤。
- `state_store` 是唯一事实来源。
- WebUI 所有修改必须写入配置或数据库并留痕。

## 8. WebUI 范围

README 必须声明 WebUI 第一版是完整控制台，但 UI 风格可以简陋。

必须包含：

- 频道/KOL 管理
- KOL 启停
- 每个 KOL 风险额度
- 执行模式：全自动 / 只解析人工确认
- 信号审计
- 原始消息查看
- 图片 URL 查看
- 文本解析、图片解析、融合结果查看
- 拒绝原因和置信度查看
- 当前持仓
- 订单和成交记录
- 每个 `TradeAction` 状态
- 手动暂停 KOL
- 手动关闭仓位
- 手动取消挂单
- 人工确认队列
- KOL 胜率、盈亏、平均 RR、信号数量、失败原因排行
- 历史信号 + K 线回测
- 管理员和只读访客权限

强规则：

- 管理员可以配置和触发允许的手动操作。
- 只读访客只能查看。
- 手动操作必须生成 `TradeAction`。
- 手动操作不得绕过风控和审计。

## 9. 开发优先级

README 应给出明确开发顺序：

```text
阶段 1：数据模型与存储
阶段 2：Discord 接入与 KOL 路由
阶段 3：文本与图片解析
阶段 4：风控与仓位计算
阶段 5：Binance 执行
阶段 6：后续管理消息
阶段 7：WebUI 完整控制台
阶段 8：回测与总结报表
```

每个阶段必须写出最小验收点。

## 10. 验收标准

README 的验收标准章节必须包含：

- 任意交易动作都能从 WebUI 追溯到原始 Discord 消息。
- 任意拒绝都必须有明确原因。
- 任意订单都必须保存交易所返回。
- 任意 KOL 都可以独立暂停。
- 缺少 SL 有默认百分比生成规则。
- 缺少 TP 有 RR 模板补齐规则。
- 图文冲突必须拒绝。
- 仓位匹配失败必须拒绝。
- 所有功能先保证正确性，再考虑美观。

## 11. 明确禁止事项

README 应包含禁止事项，直接约束后续 vibecoding：

- 禁止解析器直接调用交易所。
- 禁止 WebUI 绕过 `TradeAction` 直接交易。
- 禁止没有审计记录的交易动作。
- 禁止图文冲突时猜测执行。
- 禁止仓位匹配不唯一时执行管理动作。
- 禁止缺少风控结果时下单。
- 禁止把 cTrader/XAUUSD 写成第一版范围。
- 禁止把纯图片信号降级为“只能辅助文本”；本项目第一版允许纯图片独立触发。

## 12. README 交付标准

重写后的 `README.md` 应满足：

- 中文为主。
- 结构清晰，适合后续 AI/Codex 直接按文档开发。
- 明确这是新项目蓝图，不是当前实现说明。
- 不写任何真实 API Key、服务器密码、账户密钥。
- 不过度宣传，不承诺收益。
- 包含风险提示和免责声明。
- 包含开发顺序、验收标准和禁止事项。

