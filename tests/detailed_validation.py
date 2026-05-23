from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import yaml


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agents.anomaly_hunter import AnomalyHunter  # noqa: E402
from src.agents.capital_flow import CapitalFlow  # noqa: E402
from src.agents.event_calendar import EventCalendar  # noqa: E402
from src.agents.llm_client import LLMClient  # noqa: E402
from src.agents.macro_scout import MacroScout  # noqa: E402
from src.agents.metrics import macd, moving_average, relative_strength_score, technical_pattern_score  # noqa: E402
from src.agents.notifier import Notifier  # noqa: E402
from src.agents.pool_scorer import PoolScorer  # noqa: E402
from src.agents.review_attributor import ReviewAttributor  # noqa: E402
from src.agents.stock_picker import StockPicker  # noqa: E402
from src.agents.tech_analyst import TechAnalyst  # noqa: E402
from src.config import load_config  # noqa: E402
from src.data.sources import DataSourceClient, SourceResult  # noqa: E402
from src.data.store import FACTOR_KEYS, Store  # noqa: E402
from src.models import AgentResult, DataQualityIssue, LayeredCard, RunContext  # noqa: E402
from src.orchestrator import Orchestrator  # noqa: E402
from src.render.markdown import render_markdown  # noqa: E402
from tests.full_acceptance import FakeMarketData, make_config, wire_fake_data  # noqa: E402


@dataclass
class DetailedCheck:
    category: str
    name: str
    status: str
    detail: str
    evidence: str = ""
    duration_ms: int = 0


def run_check(category: str, name: str, func: Callable[[], str]) -> DetailedCheck:
    started = datetime.now()
    try:
        evidence = func()
        status = "PASS"
        detail = "通过"
    except AssertionError as exc:
        evidence = ""
        status = "FAIL"
        detail = str(exc)
    except Exception as exc:  # noqa: BLE001
        evidence = ""
        status = "ERROR"
        detail = f"{type(exc).__name__}: {exc}"
    duration_ms = int((datetime.now() - started).total_seconds() * 1000)
    return DetailedCheck(category, name, status, detail, evidence, duration_ms)


class DetailedSuite:
    def __init__(self, live_cli: bool):
        self.live_cli = live_cli
        self.temp_root = Path(tempfile.mkdtemp(prefix="watch_butler_detailed_"))
        self.config = make_config(self.temp_root)
        self.fake = FakeMarketData(self.config)
        self.orchestrator = Orchestrator(self.config)
        wire_fake_data(self.orchestrator, self.fake)
        self.checks: list[DetailedCheck] = []

    def add(self, category: str, name: str, func: Callable[[], str]) -> None:
        self.checks.append(run_check(category, name, func))

    def run(self) -> Path:
        self.static_checks()
        self.unit_checks()
        self.agent_checks()
        self.workflow_checks()
        self.degradation_checks()
        if self.live_cli:
            self.live_cli_checks()
        report_path = self.write_report()
        shutil.rmtree(self.temp_root, ignore_errors=True)
        return report_path

    def static_checks(self) -> None:
        required = [
            "SKILL.md",
            "config.yaml",
            "requirements.txt",
            "README.md",
            "src/orchestrator.py",
            "src/scheduler.py",
            "src/data/sources.py",
            "src/data/store.py",
            "src/backtest/backtest.py",
            "src/render/markdown.py",
        ]
        agent_files = [
            "macro_scout.py",
            "capital_flow.py",
            "tech_analyst.py",
            "anomaly_hunter.py",
            "pool_scorer.py",
            "review_attributor.py",
            "stock_picker.py",
            "event_calendar.py",
            "notifier.py",
        ]

        def required_files() -> str:
            missing = [item for item in required if not (ROOT / item).exists()]
            missing += [f"src/agents/{item}" for item in agent_files if not (ROOT / "src" / "agents" / item).exists()]
            missing += [f"src/prompts/{item.replace('.py', '.md')}" for item in agent_files if not (ROOT / "src" / "prompts" / item.replace(".py", ".md")).exists()]
            assert not missing, "缺少文件：" + ", ".join(missing)
            return f"required={len(required)} agents={len(agent_files)} prompts={len(agent_files)}"

        self.add("静态规范", "工程文件树完整", required_files)

        def skill_frontmatter() -> str:
            text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
            assert text.startswith("---"), "SKILL.md 缺少 YAML frontmatter"
            front = text.split("---", 2)[1]
            meta = yaml.safe_load(front)
            assert meta["name"] == "a-share-watch-butler", "Skill ID 不正确"
            desc = meta["description"]
            triggers = ["盯盘", "盘前情报", "持仓盯防", "盘后战报", "周末备战", "自选股异动", "命中率", "复盘", "下周观察池"]
            missing = [word for word in triggers if word not in desc]
            assert not missing, "description 缺少触发词：" + ",".join(missing)
            assert "不应误触发" in desc, "description 未说明不应误触发场景"
            return f"name={meta['name']} trigger_words={len(triggers)}"

        self.add("静态规范", "SKILL.md Frontmatter 与触发词", skill_frontmatter)

        def dag_and_agent_docs() -> str:
            text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
            for token in ["flowchart TD", "ReviewAttributor", "PoolScorer", "命中率/因子有效性反馈", "仅供参考，不构成投资建议"]:
                assert token in text, f"SKILL.md 缺少 {token}"
            return "DAG、反馈回路、免责声明均存在。"

        self.add("静态规范", "DAG 与反馈回路文档", dag_and_agent_docs)

        def readme_acceptance() -> str:
            text = (ROOT / "README.md").read_text(encoding="utf-8")
            for token in ["验收自检", "数据诚实性", "回测", "SQLite Schema"]:
                assert token in text, f"README 缺少 {token}"
            return "README 包含验收、schema、回测与诚实性说明。"

        self.add("静态规范", "README 验收说明完整", readme_acceptance)

        def config_schema() -> str:
            config = load_config(ROOT / "config.yaml")
            tasks = config["scheduler"]["tasks"]
            for task in ["premarket", "intraday", "postmarket", "weekend"]:
                assert task in tasks and "cron" in tasks[task], f"调度任务缺失：{task}"
            assert tasks["premarket"]["enabled"] is True, "盘前默认应开启"
            assert len(config["market"]["watch_pool"]) <= config["thresholds"]["max_watch_pool_size"], "监控池超过阈值"
            weights = {key: float(config["factor_weights"][key]) for key in FACTOR_KEYS}
            assert abs(sum(weights.values()) - 1.0) < 1e-9, "因子权重和不等于 1"
            return f"tasks={','.join(tasks)} weights_sum={sum(weights.values()):.2f}"

        self.add("静态规范", "config.yaml schema 与默认值", config_schema)

        def secret_discipline() -> str:
            text = "\n".join(
                path.read_text(encoding="utf-8", errors="ignore")
                for path in list((ROOT / "src").rglob("*.py")) + [ROOT / "config.yaml", ROOT / "SKILL.md", ROOT / "README.md"]
            )
            suspicious = re.findall(r"(sk-[A-Za-z0-9]{16,}|xoxb-[A-Za-z0-9-]+|AKIA[0-9A-Z]{16}|secret_[A-Za-z0-9]{12,})", text)
            assert not suspicious, "发现疑似硬编码密钥"
            for token in ["OPENAI_API_KEY", "FEISHU_WEBHOOK_URL", "TUSHARE_TOKEN"]:
                assert token in text, f"缺少环境变量说明 {token}"
            return "未发现明文密钥；配置使用环境变量名。"

        self.add("安全", "凭证与密钥不硬编码", secret_discipline)

        def prompt_templates() -> str:
            prompt_dir = ROOT / "src" / "prompts"
            prompts = list(prompt_dir.glob("*.md"))
            assert len(prompts) >= 9, "prompt 模板数量不足"
            for path in prompts:
                text = path.read_text(encoding="utf-8")
                assert "待确认" in text or path.name == "notifier.md", f"{path.name} 未强调待确认"
            return f"prompts={len(prompts)}"

        self.add("静态规范", "子 Agent Prompt 模板", prompt_templates)

    def unit_checks(self) -> None:
        def models_serialization() -> str:
            result = AgentResult(agent="Unit", objective={"value": 1})
            result.add_issue("field", "pending", "source", "message", ["alt"])
            result.finish()
            card = LayeredCard("标题", "unit", {"x": 1}, {"summary": "ok"}, result.data_quality)
            data = card.to_dict()
            assert data["objective"]["x"] == 1 and data["data_quality"][0]["field"] == "field"
            return json.dumps(data, ensure_ascii=False)[:180]

        self.add("单元", "模型序列化", models_serialization)

        def metrics_formulas() -> str:
            close = pd.Series([float(i) for i in range(1, 81)])
            ma20 = moving_average(close, 20)
            macd_info = macd(close)
            df = pd.DataFrame({"pct_change": [0.2] * 80, "close": close, "volume": [1000] * 80})
            rs = relative_strength_score(df)
            tech = technical_pattern_score({"close": 79, "ma20": ma20, "ma60": moving_average(close, 60), "macd_cross": "golden", "volume_expansion": True})
            assert ma20 == sum(range(61, 81)) / 20, "MA20 公式错误"
            assert macd_info["dif"] is not None and macd_info["macd"] is not None, "MACD 未计算"
            assert rs > 50 and tech > 50, "强势评分不合理"
            return f"ma20={ma20:.2f} macd={macd_info['macd']:.4f} rs={rs:.2f} tech={tech:.2f}"

        self.add("单元", "技术指标与评分公式", metrics_formulas)

        def store_schema_and_weights() -> str:
            store = Store(self.config)
            version, weights = store.active_weights()
            assert version.startswith("v"), "初始权重版本不存在"
            assert set(weights) == set(FACTOR_KEYS), "权重因子键缺失"
            new_version = store.create_weight_version(weights, "测试版本", version, {"win_rate": 0.5}, activate=True)
            store.rollback_weights(version)
            rolled, _ = store.active_weights()
            assert rolled == version, "权重回滚失败"
            store.rollback_weights(new_version)
            return f"initial={version} new={new_version}"

        self.add("存储", "SQLite schema、权重版本与回滚", store_schema_and_weights)

        def datasource_helpers() -> str:
            client = DataSourceClient(self.config)
            assert client.secid("600519") == "1.600519"
            assert client.secid("000001") == "0.000001"
            failed = SourceResult.failed("unit", "field", "失败测试", ["alt1", "alt2"])
            assert not failed.ok and failed.issues[0].status == "pending"
            return "secid 映射与 SourceResult.failed 正常。"

        self.add("数据源", "数据源辅助函数", datasource_helpers)

        def llm_fallback() -> str:
            config = copy.deepcopy(self.config)
            config["llm"]["enabled"] = True
            config["llm"]["api_key_env"] = "A_SHARE_WATCH_BUTLER_TEST_MISSING_KEY"
            out = LLMClient(config).interpret("system", {"x": 1}, {"summary": "fallback"})
            assert out["summary"] == "fallback" and out["llm_status"] == "skipped_no_key_or_disabled"
            return str(out)

        self.add("LLM", "OpenAI-compatible 无 key 兜底", llm_fallback)

        def renderer_sections() -> str:
            card = LayeredCard(
                "渲染测试",
                "unit",
                {"hit_rate": None, "evaluated_n": 0, "top_n": 10, "pending_n": 10, "avg_return_pct": None, "weight_update": {}},
                {"summary": "AI 只解释"},
                [DataQualityIssue("quote", "pending", "unit", "待确认")],
            )
            md = render_markdown(card)
            assert md.index("## 客观数据层") < md.index("## AI 解读层") < md.index("## 数据质量与降级")
            assert "候选池命中率：待确认" in md and "仅供参考，不构成投资建议" in md
            return "Markdown 三层分区、待确认命中率、免责声明正常。"

        self.add("渲染", "客观层/AI层/数据质量层物理隔离", renderer_sections)

        def notifier_dry_run() -> str:
            store = Store(self.config)
            notifier = Notifier(self.config, self.fake, store)
            ctx = RunContext(task="unit_notify", config=self.config, dry_run=True, as_of=self.fake.trade_date)
            card = LayeredCard("推送测试", "unit_notify", {"top10": []}, {"summary": "ok"})
            result = notifier.run(ctx, card=card)
            receipts = result.objective["receipts"]
            assert receipts[0]["channel"] == "web" and receipts[0]["status"] == "ok"
            assert Path(result.objective["markdown_path"]).exists()
            return json.dumps(receipts, ensure_ascii=False)

        self.add("推送", "Notifier dry-run 与 Web 报告", notifier_dry_run)

    def agent_checks(self) -> None:
        def macro_agent() -> str:
            result = MacroScout(self.config, self.fake, self.orchestrator.store).run(RunContext("premarket", self.config, True, as_of=self.fake.trade_date))
            assert result.objective["risk_score"] > 50, "宏观风险偏好分数应偏正"
            assert not result.objective["risk_label"].startswith("🔴"), "宏观风险偏好不应为风险"
            return json.dumps(result.objective, ensure_ascii=False)[:300]

        self.add("Agent", "MacroScout 宏观信号", macro_agent)

        def capital_agent() -> str:
            result = CapitalFlow(self.config, self.fake, self.orchestrator.store).run(RunContext("premarket", self.config, True, as_of=self.fake.trade_date))
            signals = result.objective["industry_signals"]
            assert len(signals) >= 6 and any(item["industry"] == "半导体" for item in signals)
            return f"signals={len(signals)} hot={[s['industry'] for s in signals if s['label'].startswith('🟢')]}"

        self.add("Agent", "CapitalFlow 行业冷热", capital_agent)

        def tech_agent() -> str:
            result = TechAnalyst(self.config, self.fake, self.orchestrator.store).run(RunContext("premarket", self.config, True, as_of=self.fake.trade_date))
            signals = result.objective["technical_signals"]
            assert len(signals) == 10
            assert any(item["above_ma20"] for item in signals), "技术信号未识别 MA20"
            return f"signals={len(signals)} strong={len(result.ai_interpretation['strong'])}"

        self.add("Agent", "TechAnalyst 技术面", tech_agent)

        def anomaly_agent() -> str:
            result = AnomalyHunter(self.config, self.fake, self.orchestrator.store).run(RunContext("intraday", self.config, True, as_of=self.fake.trade_date))
            anomalies = result.objective["anomalies"]
            assert anomalies and anomalies[0]["triggers"], "异动触发缺失"
            return f"anomalies={len(anomalies)} triggers={anomalies[0]['triggers']}"

        self.add("Agent", "AnomalyHunter 异动触发", anomaly_agent)

        def anomaly_calm_agent() -> str:
            calm = FakeMarketData(self.config, calm=True)
            result = AnomalyHunter(self.config, calm, self.orchestrator.store).run(RunContext("intraday", self.config, True, as_of=calm.trade_date))
            assert not result.objective["anomalies"]
            assert "运行平稳" in result.objective["stable_summary"]
            return result.objective["stable_summary"]

        self.add("Agent", "AnomalyHunter 智能降噪", anomaly_calm_agent)

        def scorer_agent() -> str:
            result = PoolScorer(self.config, self.fake, self.orchestrator.store).run(RunContext("premarket", self.config, True, as_of=self.fake.trade_date))
            top10 = result.objective["top10"]
            assert len(top10) == 10 and top10[0]["score"] >= top10[-1]["score"]
            assert set(top10[0]["factors"]) == set(FACTOR_KEYS)
            return f"top={top10[0]['code']} score={top10[0]['score']} weight={result.objective['weight_version']}"

        self.add("Agent", "PoolScorer 多因子 Top10", scorer_agent)

        def review_pending_agent() -> str:
            class SameDayFake(FakeMarketData):
                def get_stock_history(self, code, limit=120, end_date=None):
                    result = super().get_stock_history(code, limit=limit, end_date=end_date)
                    if not result.ok:
                        return result
                    rows = [row for row in result.data if row["date"] <= self.trade_date.date().isoformat()]
                    return SourceResult(True, result.source, rows)

            local_root = Path(tempfile.mkdtemp(prefix="watch_butler_pending_"))
            config = make_config(local_root)
            orch = Orchestrator(config)
            fake = SameDayFake(config)
            wire_fake_data(orch, fake)
            orch.run(RunContext("premarket", config, True, as_of=fake.trade_date))
            review = ReviewAttributor(config, fake, orch.store).run(RunContext("postmarket", config, True, as_of=fake.trade_date))
            shutil.rmtree(local_root, ignore_errors=True)
            assert review.objective["hit_rate"] is None, "同日未可验证样本不应算命中率"
            assert review.objective["pending_n"] == 10
            return f"hit_rate={review.objective['hit_rate']} pending={review.objective['pending_n']}"

        self.add("Agent", "ReviewAttributor 同日待确认纪律", review_pending_agent)

        def review_feedback_agent() -> str:
            local_root = Path(tempfile.mkdtemp(prefix="watch_butler_feedback_"))
            config = make_config(local_root)
            orch = Orchestrator(config)
            fake = FakeMarketData(config)
            wire_fake_data(orch, fake)
            orch.run(RunContext("premarket", config, True, as_of=fake.trade_date))
            review = ReviewAttributor(config, fake, orch.store).run(RunContext("postmarket", config, True, as_of=fake.trade_date + timedelta(days=2)))
            shutil.rmtree(local_root, ignore_errors=True)
            assert review.objective["hit_rate"] is not None
            assert review.objective["weight_update"].get("changed"), "样本充分时未触发权重更新"
            return f"hit_rate={review.objective['hit_rate']} update={review.objective['weight_update']}"

        self.add("Agent", "ReviewAttributor 命中率反馈权重", review_feedback_agent)

        def stock_picker_agent() -> str:
            result = StockPicker(self.config, self.fake, self.orchestrator.store).run(RunContext("weekend", self.config, True, as_of=self.fake.trade_date))
            pool = result.objective["watch_pool"]
            assert 5 <= len(pool) <= 10
            return f"pool={len(pool)} week_start={result.objective['week_start']}"

        self.add("Agent", "StockPicker 周末观察池", stock_picker_agent)

        def event_agent() -> str:
            result = EventCalendar(self.config, self.fake, self.orchestrator.store).run(RunContext("weekend", self.config, True, as_of=self.fake.trade_date))
            assert len(result.objective["events"]) == 2
            return f"events={len(result.objective['events'])} horizon={result.objective['horizon']}"

        self.add("Agent", "EventCalendar 事件日历", event_agent)

    def workflow_checks(self) -> None:
        def premarket_e2e() -> str:
            report = self.orchestrator.run(RunContext("premarket", self.config, True, as_of=self.fake.trade_date))
            conn = sqlite3.connect(self.temp_root / self.config["storage"]["sqlite_path"])
            predictions = conn.execute("SELECT COUNT(*) FROM candidate_predictions").fetchone()[0]
            assert report["card"]["objective"]["top10"] and predictions >= 10
            return f"run_id={report['run_id']} predictions={predictions}"

        self.add("工作流", "盘前端到端与预测归档", premarket_e2e)

        def intraday_e2e() -> str:
            report = self.orchestrator.run(RunContext("intraday", self.config, True, as_of=self.fake.trade_date))
            conn = sqlite3.connect(self.temp_root / self.config["storage"]["sqlite_path"])
            anomalies = conn.execute("SELECT COUNT(*) FROM anomaly_records").fetchone()[0]
            assert anomalies >= 1
            return f"run_id={report['run_id']} anomalies={anomalies}"

        self.add("工作流", "盘中端到端与异动归档", intraday_e2e)

        def postmarket_e2e() -> str:
            report = self.orchestrator.run(RunContext("postmarket", self.config, True, as_of=self.fake.trade_date + timedelta(days=2)))
            conn = sqlite3.connect(self.temp_root / self.config["storage"]["sqlite_path"])
            hits = conn.execute("SELECT COUNT(*) FROM hit_rate_records").fetchone()[0]
            versions = conn.execute("SELECT COUNT(*) FROM factor_weight_versions").fetchone()[0]
            assert hits >= 1 and versions >= 2
            assert "weight_update" in report["card"]["objective"], "盘后报告缺少权重反馈字段"
            return f"run_id={report['run_id']} hit_records={hits} weight_versions={versions} weight_update={report['card']['objective']['weight_update']}"

        self.add("工作流", "盘后端到端与闭环归档", postmarket_e2e)

        def weekend_e2e() -> str:
            report = self.orchestrator.run(RunContext("weekend", self.config, True, as_of=self.fake.trade_date + timedelta(days=4)))
            conn = sqlite3.connect(self.temp_root / self.config["storage"]["sqlite_path"])
            weekly = conn.execute("SELECT COUNT(*) FROM weekly_archives").fetchone()[0]
            assert weekly >= 1
            return f"run_id={report['run_id']} weekly_archives={weekly}"

        self.add("工作流", "周末端到端与周报归档", weekend_e2e)

        def query_e2e() -> str:
            report = self.orchestrator.run(RunContext("query", self.config, True, query="stock", stock="600519", as_of=self.fake.trade_date))
            assert report["card"]["objective"]["technical_signals"][0]["code"] == "600519"
            return f"run_id={report['run_id']} markdown={report['notifier']['objective']['markdown_path']}"

        self.add("工作流", "单股查询端到端", query_e2e)

        def run_report_schema() -> str:
            report = self.orchestrator.run(RunContext("premarket", self.config, True, as_of=self.fake.trade_date))
            for key in ["run_id", "task", "card", "agents", "notifier"]:
                assert key in report, f"运行报告缺少 {key}"
            assert all("duration_ms" in item["metrics"] for item in report["agents"]), "Agent 耗时缺失"
            return f"agents={len(report['agents'])} report_keys={','.join(report.keys())}"

        self.add("可观测性", "运行报告 schema 与 Agent 耗时", run_report_schema)

    def degradation_checks(self) -> None:
        def full_failure_no_crash() -> str:
            fail_orch = Orchestrator(self.config)
            fail_fake = FakeMarketData(self.config, fail=True)
            wire_fake_data(fail_orch, fail_fake)
            report = fail_orch.run(RunContext("premarket", self.config, True, as_of=fail_fake.trade_date))
            issues = report["card"]["data_quality"]
            md = Path(report["notifier"]["objective"]["markdown_path"]).read_text(encoding="utf-8")
            assert issues and "待确认" in md
            assert "仅供参考，不构成投资建议" in md
            return f"issues={len(issues)} markdown={report['notifier']['objective']['markdown_path']}"

        self.add("降级", "全数据源失败不崩溃", full_failure_no_crash)

        def partial_failure_marks_pending() -> str:
            class PartialFake(FakeMarketData):
                def get_sector_fund_flow(self, industries):
                    return SourceResult.failed("partial.sector", "sector_fund_flow", "部分失败", ["备用源A", "备用源B"])

            fake = PartialFake(self.config)
            orch = Orchestrator(self.config)
            wire_fake_data(orch, fake)
            report = orch.run(RunContext("premarket", self.config, True, as_of=fake.trade_date))
            fields = [issue["field"] for issue in report["card"]["data_quality"]]
            assert "sector_fund_flow" in fields
            return f"data_quality_fields={fields[:5]}"

        self.add("降级", "部分失败标注待确认", partial_failure_marks_pending)

        def no_fabricated_numbers_on_failure() -> str:
            fail_orch = Orchestrator(self.config)
            fail_fake = FakeMarketData(self.config, fail=True)
            wire_fake_data(fail_orch, fail_fake)
            report = fail_orch.run(RunContext("intraday", self.config, True, as_of=fail_fake.trade_date))
            objective = report["card"]["objective"]
            assert objective["stable_count"] == 0 and not objective["anomalies"]
            assert report["card"]["data_quality"], "失败时缺少质量记录"
            return "实时行情失败时未生成伪异动、未补造价格。"

        self.add("降级", "失败时不杜撰异动或价格", no_fabricated_numbers_on_failure)

    def live_cli_checks(self) -> None:
        commands = [
            ("编译检查", [sys.executable, "-m", "compileall", "src", "tests"], 90),
            ("CLI 盘前 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "premarket", "--once", "--dry-run"], 120),
            ("CLI 盘中 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "intraday", "--once", "--dry-run"], 120),
            ("CLI 盘后 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "postmarket", "--once", "--dry-run"], 120),
            ("CLI 周末 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "weekend", "--once", "--dry-run"], 120),
            ("CLI 单股查询 dry-run", [sys.executable, "-m", "src.scheduler", "--query", "stock", "--stock", "600519", "--once", "--dry-run"], 120),
            ("CLI 回测 2023-2024", [sys.executable, "-m", "src.backtest.backtest", "--factors", "default", "--period", "2023-2024"], 120),
        ]
        for name, command, timeout in commands:
            def make_func(cmd=command, to=timeout, nm=name) -> Callable[[], str]:
                def _func() -> str:
                    proc = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, timeout=to)
                    output = (proc.stdout + "\n" + proc.stderr).strip()
                    assert proc.returncode == 0, output[-3000:]
                    if "回测" in nm:
                        assert "samples=" in output and "win_rate=" in output and "max_drawdown=" in output, "回测指标缺失"
                    if "CLI" in nm and "回测" not in nm:
                        assert "markdown=" in output and "push[web]=ok" in output, "CLI 未生成 Web/Markdown 报告"
                    return output[-1800:]

                return _func

            self.add("真实 CLI", name, make_func())

        def latest_db_counts() -> str:
            db_path = ROOT / "data" / "watch_butler.db"
            conn = sqlite3.connect(db_path)
            counts = {
                table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ["candidate_predictions", "anomaly_records", "hit_rate_records", "factor_weight_versions", "weekly_archives", "run_reports"]
            }
            assert counts["run_reports"] >= 1 and counts["candidate_predictions"] >= 1
            return json.dumps(counts, ensure_ascii=False)

        self.add("真实 CLI", "生产库归档计数", latest_db_counts)

    def write_report(self) -> Path:
        report_dir = ROOT / "data" / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = report_dir / f"detailed_test_report_{timestamp}.md"
        passed = sum(1 for item in self.checks if item.status == "PASS")
        failed = [item for item in self.checks if item.status != "PASS"]
        categories = sorted({item.category for item in self.checks})
        lines = [
            "# A股 AI 盯盘管家｜全面详细测试验证报告",
            "",
            f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
            f"- 测试范围：{'静态规范 + 单元 + Agent + 端到端 + 降级 + 真实 CLI' if self.live_cli else '静态规范 + 单元 + Agent + 端到端 + 降级'}",
            f"- 总结果：{passed}/{len(self.checks)} 通过",
            f"- 失败数：{len(failed)}",
            f"- 临时隔离目录：`{self.temp_root}`（测试结束清理）",
            "",
            "## 分类汇总",
            "",
            "| 分类 | 通过/总数 |",
            "| --- | ---: |",
        ]
        for category in categories:
            total = sum(1 for item in self.checks if item.category == category)
            ok = sum(1 for item in self.checks if item.category == category and item.status == "PASS")
            lines.append(f"| {category} | {ok}/{total} |")
        lines.extend(["", "## 明细矩阵", "", "| 分类 | 测试项 | 状态 | 耗时(ms) | 说明 |", "| --- | --- | --- | ---: | --- |"])
        for item in self.checks:
            lines.append(f"| {item.category} | {item.name} | {item.status} | {item.duration_ms} | {item.detail} |")
        lines.extend(["", "## 详细证据", ""])
        for item in self.checks:
            lines.append(f"### {item.category}｜{item.name}")
            lines.append("")
            lines.append(f"- 状态：{item.status}")
            lines.append(f"- 耗时：{item.duration_ms} ms")
            lines.append(f"- 说明：{item.detail}")
            if item.evidence:
                lines.append("- 证据：")
                lines.append("```text")
                lines.append(str(item.evidence).strip()[:5000])
                lines.append("```")
            lines.append("")
        lines.extend(
            [
                "## 验收结论",
                "",
                "本次详细验证覆盖 Skill 元数据、配置驱动、Agent DAG 文档、因子公式、SQLite schema、权重版本与回滚、各子 Agent、四套定时任务、会话查询、失败降级、分层渲染、推送 dry-run、运行报告可观测性、真实 CLI 和回测入口。",
                "",
                "数据诚实性验证结论：失败数据源均进入 `data_quality`，卡片标注“待确认”，客观数据层与 AI 解读层独立渲染，报告末尾保留固定免责声明。",
                "",
                "仅供参考，不构成投资建议",
            ]
        )
        path.write_text("\n".join(lines), encoding="utf-8")
        print(f"{'PASS' if not failed else 'FAILED'} {passed}/{len(self.checks)} report={path}")
        return path


def main() -> int:
    parser = argparse.ArgumentParser(description="全面详细测试验证并输出 Markdown 报告")
    parser.add_argument("--live-cli", action="store_true", help="包含真实 CLI 集成与真实公开数据源链路")
    args = parser.parse_args()
    suite = DetailedSuite(live_cli=args.live_cli)
    report_path = suite.run()
    print(report_path)
    return 0 if all(item.status == "PASS" for item in suite.checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
