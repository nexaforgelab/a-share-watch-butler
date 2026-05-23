# A股 AI 盯盘管家 / A-Share AI Watch Butler

Apache-2.0 licensed, production-oriented multi-agent A-share market watch skill for OpenClaw / Hermes.

## English Introduction

A-Share AI Watch Butler turns the full A-share monitoring workflow into auditable scheduled agent chains. A senior Orchestrator routes pre-market intelligence, intraday position defense, post-market review, weekend preparation, and single-stock queries to specialized sub-agents: MacroScout, CapitalFlow, TechAnalyst, AnomalyHunter, PoolScorer, ReviewAttributor, StockPicker, EventCalendar, and Notifier.

Key ideas:

- Multi-agent orchestration with parallel and serial chains, not a monolithic script.
- A closed feedback loop: post-market hit-rate attribution can recalibrate factor weights for the next scoring cycle.
- Backtestable scoring model with win rate, average return, and drawdown output.
- Data honesty by design: objective data, AI interpretation, and data-quality issues are physically separated.
- Config-driven schedules, watch pools, thresholds, weights, providers, data sources, and push channels.
- Local Markdown/Web output by default, with Feishu, WeCom, personal WeChat webhook, and email adapters.

This project is a research and information organization tool. It does not execute trades and does not provide investment advice.

## 中文介绍

生产级多链路 Agent Skill，适配 OpenClaw / Hermes 的 `SKILL.md` 自动发现与定时任务注册。主控 Orchestrator 会调度 MacroScout、CapitalFlow、TechAnalyst、AnomalyHunter、PoolScorer、ReviewAttributor、StockPicker、EventCalendar、Notifier 等专职子 Agent，形成“盘前判断 → 盘中监控 → 盘后验证 → 权重优化 → 周末备战”的闭环。

核心特性：

- 多 Agent 编排：支持并行/串行链路与失败降级，而不是单脚本串跑。
- 自我优化闭环：盘后命中率与因子有效性可反馈到候选池/选股权重。
- 可回测打分模型：输出胜率、平均收益、回撤和样本说明。
- 数据诚实性纪律：客观数据层、AI 解读层、数据质量层分离；失败标注“待确认”，不补造数值。
- 全配置驱动：任务时间、监控池、行业、阈值、权重、provider、数据源、推送渠道都在 `config.yaml`。
- 默认本地 Markdown/Web 输出，可扩展飞书、企业微信、个人微信 Webhook、邮件推送。

## 快速开始

```bash
pip install -r requirements.txt
python -m src.scheduler --task premarket --once --dry-run
python -m src.scheduler --task postmarket --once
python -m src.backtest.backtest --factors default --period 2023-2024
```

macOS 若没有 `python`，使用：

```bash
python3 -m src.scheduler --task premarket --once --dry-run
```

默认远程推送渠道关闭，Web/Markdown 本地报告始终可用，输出在 `data/reports/`。

## 多链路 DAG

```mermaid
flowchart TD
  T["定时任务/会话查询"] --> O["Orchestrator"]
  O --> P{"链路选择"}
  P -->|盘前| M["MacroScout"]
  P -->|盘前| C["CapitalFlow"]
  P -->|盘前| TA["TechAnalyst"]
  M --> PS["PoolScorer"]
  C --> PS
  TA --> PS
  PS --> N["Notifier"]
  P -->|盘中| AH["AnomalyHunter"]
  AH --> N
  P -->|盘后| RA["ReviewAttributor"]
  RA --> C2["CapitalFlow"]
  RA --> PS2["PoolScorer"]
  C2 --> N
  PS2 --> N
  RA -. "命中率/因子有效性" .-> PS
  RA -. "权重版本更新/可回滚" .-> SP["StockPicker"]
  P -->|周末| SP
  SP --> EC["EventCalendar"]
  EC --> N
```

## 定时任务

`config.yaml.scheduler.tasks` 预置四套模板：

- 盘前情报：默认 08:30，开启。
- 持仓盯防：盘中每小时，默认关闭。
- 盘后战报：默认 15:30，默认关闭。
- 周末备战：周日 20:00，默认关闭。

常驻调度：

```bash
python -m src.scheduler --serve-scheduler
```

cron 示例见 `SKILL.md`。

## 配置与凭证

所有参数都在 `config.yaml`：

- `market.watch_pool`：盘中监控池，建议不超过 10 只。
- `market.candidate_universe`：候选池打分股票范围。
- `thresholds`：异动涨跌幅、量比、命中收益阈值。
- `factor_weights`：5 因子权重与自动再校准参数。
- `data_sources`：Eastmoney / AkShare / Tushare 开关。
- `push.channels`：飞书 Webhook、飞书 WebSocket、企业微信、个人微信 Webhook、邮件。
- `llm`：OpenAI-compatible provider/base_url/model/key 环境变量。

密钥只从环境变量读取，例如：

```bash
export OPENAI_API_KEY="..."
export FEISHU_WEBHOOK_URL="..."
export TUSHARE_TOKEN="..."
```

## 数据诚实性

代码强制把输出分成：

- `objective`：客观数据层，来自数据源或纯代码计算。
- `ai_interpretation`：AI 解读层，只解释客观数据。
- `data_quality`：失败、待确认、冲突和替代方案。

任何数据源失败都会标注“待确认”，不会补造数值。每条卡片末尾固定附“仅供参考，不构成投资建议”。

## SQLite Schema

默认数据库：`data/watch_butler.db`。

- `candidate_predictions`：盘前候选池预测、排名、分数、因子。
- `anomaly_records`：盘中异动触发与归因。
- `hit_rate_records`：盘后命中率、收益分布、因子有效性、偏差归因。
- `factor_weight_versions`：权重版本、父版本、调整原因、回测摘要、active 标志。
- `weekly_archives`：周末观察池、事件日历、报告路径。
- `run_reports`：每次运行的 Agent 耗时、降级、推送回执与产物。

## 回测

```bash
python -m src.backtest.backtest --factors default --period 2023-2024
```

轻量回测默认使用公开历史价格因子；若未配置 Tushare/Wind，历史资金、事件、估值分位会按中性值处理并写入 notes。生产建议接入 Tushare Pro/Wind 后做按日横截面 TopN、交易成本和滑点敏感性分析。

## 数据源说明

- 东方财富 push2/push2his：实时行情、估值字段、日 K。
- 腾讯财经 qt/fqkline：实时行情兜底与历史 K 线兜底。
- AkShare：全球市场、行业资金、财报/事件日历增强源。
- Tushare Pro：建议用于交易日历、北向资金、财报日历、估值历史分位。

不确定或易变接口均在代码中以 TODO 标注，并给出替代方案。公开网页接口可能变更，失败时链路降级但不崩溃。

## 验收自检

1. 四套定时任务均可 `--once` 跑通，生成 Markdown/JSON 卡片与 run report。
2. 运行报告能看到子 Agent 分工、耗时、数据源命中与降级。
3. 先跑盘前，再跑盘后，可看到命中率归因；样本达到配置阈值后生成新权重版本。
4. 人为关闭 AkShare 或断网时，输出出现“待确认”，无杜撰数值。
5. 盘中无异动时只输出“X 只运行平稳”摘要。
6. Web/Markdown 本地推送可用；飞书/企微/邮件按环境变量启用。
7. 代码无明文密钥。
8. 周末/非交易日/停牌或历史不足时安全降级，不崩溃。

## 免责声明

本项目输出仅供研究参考，不构成投资建议、收益承诺或交易指令。重要事项需人工核验交易所公告、上市公司公告、券商正式研报和合规数据源。

## License

Licensed under the [Apache License 2.0](LICENSE).
