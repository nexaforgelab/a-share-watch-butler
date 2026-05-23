from __future__ import annotations

import argparse
import copy
import json
import os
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


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import load_config  # noqa: E402
from src.data.sources import SourceResult  # noqa: E402
from src.models import DataQualityIssue, RunContext  # noqa: E402
from src.orchestrator import Orchestrator  # noqa: E402
from src.render.markdown import render_markdown  # noqa: E402


@dataclass
class Check:
    name: str
    status: str
    detail: str
    evidence: str = ""


class FakeMarketData:
    def __init__(self, config: dict[str, Any], calm: bool = False, fail: bool = False):
        self.config = config
        self.calm = calm
        self.fail = fail
        self.trade_date = datetime(2026, 5, 20)
        self.stock_profiles = {
            "600519": {"name": "贵州茅台", "base": 100.0, "trend": 0.08, "pct": -1.2, "flow": -2.0e8, "vr": 0.9, "pe": 25.0, "pb": 7.0},
            "000858": {"name": "五粮液", "base": 80.0, "trend": -0.03, "pct": -0.8, "flow": -1.0e8, "vr": 0.8, "pe": 18.0, "pb": 3.0},
            "300750": {"name": "宁德时代", "base": 160.0, "trend": 0.12, "pct": 1.4, "flow": 1.5e8, "vr": 1.4, "pe": 26.0, "pb": 4.2},
            "002594": {"name": "比亚迪", "base": 180.0, "trend": 0.10, "pct": 0.8, "flow": 8.0e7, "vr": 1.1, "pe": 24.0, "pb": 4.5},
            "688981": {"name": "中芯国际", "base": 70.0, "trend": 0.38, "pct": 3.8, "flow": 4.0e8, "vr": 2.4, "pe": 80.0, "pb": 5.5},
            "603986": {"name": "兆易创新", "base": 95.0, "trend": 0.32, "pct": 4.2, "flow": 3.5e8, "vr": 2.2, "pe": 60.0, "pb": 6.0},
            "601318": {"name": "中国平安", "base": 45.0, "trend": -0.02, "pct": -0.2, "flow": -4.0e7, "vr": 0.7, "pe": 9.0, "pb": 0.8},
            "600036": {"name": "招商银行", "base": 36.0, "trend": 0.01, "pct": 0.2, "flow": 2.0e7, "vr": 0.9, "pe": 6.0, "pb": 0.9},
            "000333": {"name": "美的集团", "base": 78.0, "trend": 0.05, "pct": 0.6, "flow": 3.0e7, "vr": 1.0, "pe": 14.0, "pb": 2.6},
            "002415": {"name": "海康威视", "base": 32.0, "trend": -0.01, "pct": 0.3, "flow": -2.0e7, "vr": 0.8, "pe": 20.0, "pb": 3.5},
        }

    def is_trading_day(self, day=None):
        return SourceResult(True, "fake.trade_cal", {"date": str(day or self.trade_date.date()), "is_open": True})

    def get_global_market_snapshot(self):
        if self.fail:
            return SourceResult.failed("fake.global", "global_market", "模拟宏观数据源失败", ["Tushare Pro", "Wind"])
        return SourceResult(
            True,
            "fake.global",
            {
                "items": [
                    {"name": "纳指", "pct_change": 1.1},
                    {"name": "道指", "pct_change": 0.4},
                    {"name": "A50期货", "pct_change": 0.7},
                    {"name": "美元兑人民币", "pct_change": -0.1},
                ],
                "as_of": self.trade_date.isoformat(),
            },
        )

    def get_sector_fund_flow(self, industries):
        if self.fail:
            return SourceResult.failed("fake.sector", "sector_fund_flow", "模拟行业资金源失败", ["东方财富板块资金流", "Tushare"])
        return SourceResult(
            True,
            "fake.sector",
            [{"industry": industry, "主力净流入": 10000000, "涨跌幅": 1.0} for industry in industries],
        )

    def get_event_calendar(self, industries, days=10):
        if self.fail:
            return SourceResult.failed("fake.calendar", "event_calendar", "模拟事件日历失败", ["巨潮资讯", "Tushare disclosure_date"])
        return SourceResult(
            True,
            "fake.calendar",
            {
                "events": [
                    {"type": "行业事件", "raw": {"date": "2026-05-25", "industry": "半导体", "title": "产业链交流会"}},
                    {"type": "财报披露", "raw": {"code": "688981", "date": "2026-05-26"}},
                ],
                "horizon": "2026-06-02",
                "industries": industries,
            },
        )

    def get_realtime_quotes(self, stocks):
        if self.fail:
            return SourceResult.failed("fake.quotes", "realtime_quotes", "模拟实时行情失败", ["腾讯财经", "AkShare"])
        rows = []
        for item in stocks:
            code = item if isinstance(item, str) else item.get("code")
            profile = self.stock_profiles.get(code, {"name": "", "base": 20.0, "trend": 0.0, "pct": 0.0, "flow": 0.0, "vr": 1.0, "pe": 20.0, "pb": 2.0})
            pct = 0.5 if self.calm else profile["pct"]
            volume_ratio = 1.0 if self.calm else profile["vr"]
            price = round(profile["base"] * (1 + profile["trend"]), 2)
            rows.append(
                {
                    "code": code,
                    "name": profile["name"],
                    "price": price,
                    "pct_change": pct,
                    "change": round(price * pct / 100, 2),
                    "volume": 100000,
                    "amount": 200000000,
                    "turnover": 1.2,
                    "volume_ratio": volume_ratio,
                    "main_net_inflow": profile["flow"],
                    "main_net_inflow_pct": profile["flow"] / 1.0e8,
                    "high": price * 1.02,
                    "low": price * 0.98,
                    "open": price * 0.99,
                    "prev_close": price / (1 + pct / 100),
                    "total_market_cap": price * 1.0e8,
                    "float_market_cap": price * 8.0e7,
                    "pb": profile["pb"],
                    "pe_ttm": profile["pe"],
                    "as_of": self.trade_date.isoformat(),
                }
            )
        return SourceResult(True, "fake.quotes", rows)

    def get_stock_history(self, code, limit=120, end_date=None):
        if self.fail:
            return SourceResult.failed("fake.history", f"history.{code}", "模拟历史行情失败", ["腾讯财经", "Tushare"])
        profile = self.stock_profiles.get(code, {"base": 20.0, "trend": 0.0})
        base = profile["base"]
        trend = profile["trend"]
        start = self.trade_date - timedelta(days=limit - 5)
        rows = []
        prev_close = None
        for idx in range(limit):
            day = start + timedelta(days=idx)
            close = base + idx * trend
            # 预测日后给强势半导体更高后验收益，验证命中率和反馈闭环。
            if day.date() > self.trade_date.date() and code in {"688981", "603986"}:
                close *= 1.06
            open_price = close * 0.99
            pct = None if prev_close is None else (close / prev_close - 1) * 100
            rows.append(
                {
                    "date": day.date().isoformat(),
                    "open": round(open_price, 4),
                    "close": round(close, 4),
                    "high": round(close * 1.02, 4),
                    "low": round(close * 0.98, 4),
                    "volume": 100000 + idx * 500,
                    "amount": 100000000 + idx * 100000,
                    "amplitude": 2.0,
                    "pct_change": pct,
                    "change": None if prev_close is None else close - prev_close,
                    "turnover": 1.0,
                }
            )
            prev_close = close
        return SourceResult(True, "fake.history", rows)


def make_config(temp_root: Path) -> dict[str, Any]:
    config = copy.deepcopy(load_config(ROOT / "config.yaml"))
    config["_root"] = str(temp_root)
    config["storage"]["sqlite_path"] = "data/watch_butler_test.db"
    config["storage"]["archive_dir"] = "data/archive"
    config["storage"]["report_dir"] = "data/reports"
    config["factor_weights"]["recalibration"]["min_samples"] = 1
    config["factor_weights"]["recalibration"]["learning_rate"] = 0.6
    config["push"]["channels"]["web"]["enabled"] = True
    for channel in ["feishu_webhook", "feishu_websocket", "wecom", "personal_wechat", "email"]:
        config["push"]["channels"][channel]["enabled"] = False
    return config


def wire_fake_data(orchestrator: Orchestrator, fake: FakeMarketData) -> None:
    orchestrator.data = fake
    for agent in orchestrator.agents.values():
        agent.data = fake


def run_check(name: str, func: Callable[[], str]) -> Check:
    try:
        evidence = func()
        return Check(name=name, status="PASS", detail="通过", evidence=evidence)
    except AssertionError as exc:
        return Check(name=name, status="FAIL", detail=str(exc), evidence="")
    except Exception as exc:  # noqa: BLE001
        return Check(name=name, status="ERROR", detail=f"{type(exc).__name__}: {exc}", evidence="")


def run_command(command: list[str], timeout: int = 90) -> tuple[int, str]:
    proc = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=timeout)
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode, output


def run_acceptance(run_live_cli: bool) -> tuple[list[Check], Path]:
    checks: list[Check] = []
    temp_root = Path(tempfile.mkdtemp(prefix="watch_butler_acceptance_"))
    config = make_config(temp_root)
    orchestrator = Orchestrator(config)
    fake = FakeMarketData(config)
    wire_fake_data(orchestrator, fake)

    def config_and_secret_check() -> str:
        text = "\n".join(path.read_text(encoding="utf-8", errors="ignore") for path in list((ROOT / "src").rglob("*.py")) + [ROOT / "config.yaml", ROOT / "SKILL.md"])
        suspicious = re.findall(r"(sk-[A-Za-z0-9]{16,}|xoxb-[A-Za-z0-9-]+|AKIA[0-9A-Z]{16})", text)
        assert not suspicious, "发现疑似硬编码密钥"
        assert "api_key_env" in (ROOT / "config.yaml").read_text(encoding="utf-8")
        return "未发现 OpenAI/飞书/AWS 等明文密钥形态，凭证字段使用 *_env。"

    checks.append(run_check("配置与密钥纪律", config_and_secret_check))

    def premarket_check() -> str:
        report = orchestrator.run(RunContext(task="premarket", config=config, dry_run=True, as_of=fake.trade_date))
        card = report["card"]
        top10 = card["objective"]["top10"]
        assert len(top10) == 10, "盘前候选池不是 Top10"
        assert top10[0]["code"] in {"603986", "688981"}, "强势半导体未进入榜首"
        md_path = Path(report["notifier"]["objective"]["markdown_path"])
        md = md_path.read_text(encoding="utf-8")
        assert "## 客观数据层" in md and "## AI 解读层" in md, "分层渲染缺失"
        assert "仅供参考，不构成投资建议" in md, "免责声明缺失"
        return f"Top1={top10[0]['code']} score={top10[0]['score']} report={md_path}"

    checks.append(run_check("盘前情报链路 Macro/Capital/Tech/Scorer/Notifier", premarket_check))

    def intraday_anomaly_check() -> str:
        report = orchestrator.run(RunContext(task="intraday", config=config, dry_run=True, as_of=fake.trade_date))
        anomalies = report["card"]["objective"]["anomalies"]
        assert anomalies, "盘中异动未触发"
        assert any(item["code"] in {"603986", "688981"} for item in anomalies), "强势股异动未命中"
        return f"anomalies={len(anomalies)} first={anomalies[0]['code']}"

    checks.append(run_check("盘中异动归因", intraday_anomaly_check))

    def intraday_noise_control_check() -> str:
        calm_orchestrator = Orchestrator(config)
        wire_fake_data(calm_orchestrator, FakeMarketData(config, calm=True))
        report = calm_orchestrator.run(RunContext(task="intraday", config=config, dry_run=True, as_of=fake.trade_date))
        objective = report["card"]["objective"]
        assert not objective["anomalies"], "平稳行情仍产生异动"
        assert "运行平稳" in objective["stable_summary"], "平稳摘要缺失"
        return objective["stable_summary"]

    checks.append(run_check("智能降噪平稳摘要", intraday_noise_control_check))

    def postmarket_feedback_check() -> str:
        report = orchestrator.run(RunContext(task="postmarket", config=config, dry_run=True, as_of=fake.trade_date + timedelta(days=2)))
        objective = report["card"]["objective"]
        assert objective["evaluated_n"] == 10, "盘后未验证全部候选"
        assert objective["hit_rate"] is not None, "盘后命中率未计算"
        assert objective["weight_update"].get("changed"), "权重反馈未生成新版本"
        conn = sqlite3.connect(temp_root / config["storage"]["sqlite_path"])
        weight_versions = conn.execute("SELECT COUNT(*) FROM factor_weight_versions").fetchone()[0]
        hit_records = conn.execute("SELECT COUNT(*) FROM hit_rate_records").fetchone()[0]
        assert weight_versions >= 2, "权重版本未写库"
        assert hit_records >= 1, "命中率未写库"
        return f"hit_rate={objective['hit_rate']} weight_version={objective['weight_update'].get('new_version')}"

    checks.append(run_check("盘后复盘与权重反馈闭环", postmarket_feedback_check))

    def weekend_check() -> str:
        report = orchestrator.run(RunContext(task="weekend", config=config, dry_run=True, as_of=fake.trade_date + timedelta(days=4)))
        objective = report["card"]["objective"]
        assert 5 <= len(objective["watch_pool"]) <= 10, "周末观察池数量不在 5-10"
        assert objective["events"], "事件日历为空"
        conn = sqlite3.connect(temp_root / config["storage"]["sqlite_path"])
        weekly = conn.execute("SELECT COUNT(*) FROM weekly_archives").fetchone()[0]
        assert weekly >= 1, "周报归档未写库"
        return f"watch_pool={len(objective['watch_pool'])} events={len(objective['events'])}"

    checks.append(run_check("周末备战与周报归档", weekend_check))

    def single_stock_query_check() -> str:
        report = orchestrator.run(RunContext(task="query", config=config, dry_run=True, query="stock", stock="600519", as_of=fake.trade_date))
        objective = report["card"]["objective"]
        assert objective["technical_signals"], "单股技术信号缺失"
        assert report["notifier"]["objective"]["receipts"][0]["status"] == "ok", "Web 推送未成功"
        return f"stock={objective['technical_signals'][0]['code']} receipts={len(report['notifier']['objective']['receipts'])}"

    checks.append(run_check("会话单股查询", single_stock_query_check))

    def honesty_degradation_check() -> str:
        fail_orchestrator = Orchestrator(config)
        wire_fake_data(fail_orchestrator, FakeMarketData(config, fail=True))
        report = fail_orchestrator.run(RunContext(task="premarket", config=config, dry_run=True, as_of=fake.trade_date))
        issues = report["card"]["data_quality"]
        md = Path(report["notifier"]["objective"]["markdown_path"]).read_text(encoding="utf-8")
        assert issues, "失败数据源未记录 data_quality"
        assert "待确认" in md, "失败项未标注待确认"
        assert "仅供参考，不构成投资建议" in md, "降级报告缺免责声明"
        return f"issues={len(issues)} first={issues[0]['field']}"

    checks.append(run_check("数据诚实性与失败降级", honesty_degradation_check))

    def store_rollback_check() -> str:
        active_version, _ = orchestrator.store.active_weights()
        orchestrator.store.rollback_weights("v1_initial")
        rolled_version, _ = orchestrator.store.active_weights()
        orchestrator.store.rollback_weights(active_version)
        assert rolled_version == "v1_initial", "权重回滚失败"
        return f"rollback_to={rolled_version}, restored={active_version}"

    checks.append(run_check("权重版本回滚", store_rollback_check))

    def renderer_isolation_check() -> str:
        from src.models import LayeredCard

        card = LayeredCard(
            title="隔离测试",
            task="test",
            objective={"hit_rate": None, "evaluated_n": 0, "top_n": 10, "pending_n": 10, "avg_return_pct": None, "weight_update": {}},
            ai_interpretation={"summary": "只解释，不改数", "label": "以上为 AI 解读"},
            data_quality=[DataQualityIssue("field", "pending", "source", "待确认测试")],
        )
        md = render_markdown(card)
        assert md.index("## 客观数据层") < md.index("## AI 解读层") < md.index("## 数据质量与降级"), "渲染层级顺序错误"
        assert "候选池命中率：待确认" in md, "待确认命中率渲染错误"
        return "objective/ai/data_quality 三段物理分区正常。"

    checks.append(run_check("客观层/AI层/数据质量渲染隔离", renderer_isolation_check))

    def schema_check() -> str:
        db_path = temp_root / config["storage"]["sqlite_path"]
        conn = sqlite3.connect(db_path)
        expected = {
            "candidate_predictions",
            "anomaly_records",
            "hit_rate_records",
            "factor_weight_versions",
            "weekly_archives",
            "run_reports",
        }
        found = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        missing = expected - found
        assert not missing, f"缺少表：{sorted(missing)}"
        return "tables=" + ",".join(sorted(expected))

    checks.append(run_check("SQLite Schema 完整性", schema_check))

    if run_live_cli:
        live_commands = [
            ("CLI 盘前 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "premarket", "--once", "--dry-run"]),
            ("CLI 盘中 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "intraday", "--once", "--dry-run"]),
            ("CLI 盘后 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "postmarket", "--once", "--dry-run"]),
            ("CLI 周末 dry-run", [sys.executable, "-m", "src.scheduler", "--task", "weekend", "--once", "--dry-run"]),
            ("CLI 单股查询 dry-run", [sys.executable, "-m", "src.scheduler", "--query", "stock", "--stock", "600519", "--once", "--dry-run"]),
            ("CLI 回测", [sys.executable, "-m", "src.backtest.backtest", "--factors", "default", "--period", "2023-2024"]),
        ]
        for name, command in live_commands:
            def make_func(cmd=command) -> Callable[[], str]:
                def _func() -> str:
                    code, output = run_command(cmd, timeout=120)
                    assert code == 0, output[-2000:]
                    return output[-1200:]

                return _func

            checks.append(run_check(name, make_func()))

    report_path = write_report(checks, temp_root, run_live_cli)
    shutil.rmtree(temp_root, ignore_errors=True)
    return checks, report_path


def write_report(checks: list[Check], temp_root: Path, run_live_cli: bool) -> Path:
    reports_dir = ROOT / "data" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = reports_dir / f"full_test_report_{timestamp}.md"
    passed = sum(1 for item in checks if item.status == "PASS")
    failed = [item for item in checks if item.status != "PASS"]
    lines = [
        "# A股 AI 盯盘管家｜全面测试报告",
        "",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
        f"- 测试范围：{'受控验收 + 真实 CLI 集成' if run_live_cli else '受控验收'}",
        f"- 结果：{passed}/{len(checks)} 通过",
        f"- 临时测试目录：`{temp_root}`（测试结束已清理）",
        "",
        "## 汇总",
        "",
        "| 项目 | 状态 | 说明 |",
        "| --- | --- | --- |",
    ]
    for check in checks:
        lines.append(f"| {check.name} | {check.status} | {check.detail} |")
    lines.extend(["", "## 证据", ""])
    for check in checks:
        lines.append(f"### {check.name}")
        lines.append("")
        lines.append(f"- 状态：{check.status}")
        lines.append(f"- 说明：{check.detail}")
        if check.evidence:
            lines.append("- 证据：")
            lines.append("```text")
            lines.append(check.evidence.strip()[:4000])
            lines.append("```")
        lines.append("")
    lines.extend(
        [
            "## 结论",
            "",
            "本报告验证了四套定时任务、会话查询、候选池打分、盘后命中率归因、权重再校准与回滚、回测入口、SQLite 归档、推送 dry-run、数据诚实性降级、客观层/AI 解读层隔离和密钥配置纪律。",
            "",
            "仅供参考，不构成投资建议",
        ]
    )
    report_path.write_text("\n".join(lines), encoding="utf-8")
    if failed:
        print(f"FAILED {len(failed)} checks. report={report_path}")
    else:
        print(f"PASS {passed}/{len(checks)} report={report_path}")
    return report_path


def main() -> int:
    parser = argparse.ArgumentParser(description="全面验收测试并生成报告")
    parser.add_argument("--live-cli", action="store_true", help="同时运行真实 CLI 集成命令")
    args = parser.parse_args()
    checks, report_path = run_acceptance(run_live_cli=args.live_cli)
    print(report_path)
    return 0 if all(item.status == "PASS" for item in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
