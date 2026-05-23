---
name: a-share-watch-butler
description: >
  A股 AI 盯盘管家，多链路 Agent 自动盯盘 Skill。用于 A 股盯盘、开始盯股、盘前情报、
  持仓盯防、盘后战报、周末备战、自选股异动、候选池 Top10、命中率、复盘归因、
  下周观察池、行业资金冷热、单股技术形态、帮我开启盘前/盘中/盘后/周末定时任务、
  回测打分模型、优化选股权重、推送飞书/企业微信/个人微信/Web/邮件等场景。
  当用户只是询问通用股票概念、要求下单交易、索取内幕消息、需要保证收益、或做非 A 股代码
  开发调试且不涉及盯盘/投研监控时，不应误触发。
---

# A股 AI 盯盘管家

运行时主控 Agent 扮演“资深投研主管”：把盘前、盘中、盘后、周末备战拆成可审计的多链路 Agent 工作流，统一调度宏观、资金、技术、异动、打分、复盘、选股、事件日历和推送子 Agent。输出只用于研究参考，不构成投资建议。

## 核心纪律

- 客观数据层和 AI 解读层必须物理隔离：所有中间产物使用 `objective` 与 `ai_interpretation` 两个字段承载，渲染时分区展示。
- LLM 不参与算数：涨跌幅、均线、MACD、命中率、回测收益、权重更新全部由 Python 公式计算。
- 数据失败不得杜撰：任何行情、资金、估值、事件、推送接口失败必须写入 `data_quality`，对应值标注“待确认”。
- 多源冲突不强行取一边：冲突项列出来源分歧，等待人工确认。
- 每条推送末尾固定附：`仅供参考，不构成投资建议`。

## 输入与入口

```bash
python -m src.scheduler --task premarket --once --dry-run
python -m src.scheduler --task intraday --once --dry-run
python -m src.scheduler --task postmarket --once
python -m src.scheduler --task weekend --once --dry-run
python -m src.scheduler --query stock --stock 600519 --once --dry-run
python -m src.backtest.backtest --factors default --period 2023-2024
```

macOS 若没有 `python` 别名，可使用 `python3 -m ...`。

## 子 Agent

| Agent | 职责 | 输入 | 输出 | 失败降级 |
| --- | --- | --- | --- | --- |
| Orchestrator | 判断链路、调度子 Agent、重试降级、汇总推送 | task/query/config | 分层卡片、运行报告 | 子 Agent 失败写入 `data_quality`，链路不中断 |
| MacroScout | 隔夜美股、A50、汇率、商品、宏观事件 | data_sources | 风险偏好信号 | 缺项标注待确认 |
| CapitalFlow | 北向、主力、行业资金、量比 | industries/universe | 行业冷热信号 | 资金源不可用时只保留行情信号 |
| TechAnalyst | MA20/MA60、MACD、量价形态 | stocks/history | 技术信号 | 历史不足标注待确认 |
| AnomalyHunter | 盘中监控池逐只扫描异动并归因 | watch_pool/thresholds | 异动列表或平稳摘要 | 无异动只推摘要 |
| PoolScorer | 多因子候选池 Top10 | universe/factors | 排名、点评、风险评级 | 缺因子扣置信度不补数 |
| ReviewAttributor | 盘后验证预测、归因、更新权重 | predictions/actuals | 命中率、因子贡献、权重版本 | 无预测则只生成观察报告 |
| StockPicker | 周末 5 因子选下周观察池 | universe/weights | 5-10 只观察池 | 缺数据降低置信度 |
| EventCalendar | 财报、解禁、政策、行业事件 | industries/calendar sources | 下周事件日历 | 事件源失败标待确认 |
| Notifier | 渲染并推送飞书/企微/个人微信/Web/邮件 | layered_card/channels | 推送回执 | 单渠道失败不影响其他渠道 |

## 工作流 DAG

```mermaid
flowchart TD
  T["定时任务/会话查询"] --> O["Orchestrator 主控"]
  O --> P1{"链路选择"}

  P1 -->|盘前 08:30| M["MacroScout"]
  P1 -->|盘前 08:30| C["CapitalFlow"]
  P1 -->|盘前 08:30| TA["TechAnalyst"]
  M --> PS["PoolScorer"]
  C --> PS
  TA --> PS
  PS --> N["Notifier"]

  P1 -->|盘中每小时| AH["AnomalyHunter"]
  AH --> N

  P1 -->|盘后 15:30| RA["ReviewAttributor"]
  RA --> C2["CapitalFlow"]
  RA --> PS2["PoolScorer"]
  C2 --> N
  PS2 --> N
  RA -. "命中率/因子有效性反馈" .-> PS
  RA -. "权重再校准/可回滚" .-> SP["StockPicker"]

  P1 -->|周末 周日20:00| SP
  SP --> EC["EventCalendar"]
  EC --> N

  P1 -->|单股查询| TAQ["TechAnalyst"]
  P1 -->|单股查询| AHQ["AnomalyHunter"]
  TAQ --> N
  AHQ --> N
```

## 定时任务注册

OpenClaw / Hermes 可从本 Skill 的 YAML frontmatter 自动发现能力，再按平台 schedule 机制注册命令。若平台使用 cron，可参考：

```cron
30 8 * * 1-5 cd /path/to/a-share-watch-butler && python -m src.scheduler --task premarket --once
0 10-14 * * 1-5 cd /path/to/a-share-watch-butler && python -m src.scheduler --task intraday --once
30 15 * * 1-5 cd /path/to/a-share-watch-butler && python -m src.scheduler --task postmarket --once
0 20 * * 0 cd /path/to/a-share-watch-butler && python -m src.scheduler --task weekend --once
```

若平台支持声明式 schedule，可将 `config.yaml.scheduler.tasks` 中的 `cron`、`enabled`、`timezone` 映射到平台任务注册接口。常驻模式可运行：

```bash
python -m src.scheduler --serve-scheduler
```

## 状态与归档

SQLite 默认位于 `data/watch_butler.db`，核心表：

- `candidate_predictions`：盘前候选池预测和各因子分。
- `anomaly_records`：盘中异动触发、归因与降噪状态。
- `hit_rate_records`：盘后命中率、收益分布、偏差归因。
- `factor_weight_versions`：因子权重版本、调整原因、回测摘要、可回滚。
- `weekly_archives`：周末观察池、事件日历和周报归档。
- `run_reports`：每次运行的 Agent 耗时、降级、推送回执、产物路径。

## 配置与凭证

所有任务时间、监控池、行业、阈值、因子权重、推送渠道、LLM provider、数据源都从 `config.yaml` 读取。数据源 token、LLM key、飞书/企微/邮件凭证只允许从环境变量读取，严禁硬编码。

## 边界

本 Skill 不执行交易，不给保证收益，不推断内幕信息，不把缺失数据补成“看起来合理”的数字。重要投资决策需核验交易所公告、公司公告、券商正式研报和合规数据源。
