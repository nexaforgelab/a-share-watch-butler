from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from src.agents.anomaly_hunter import AnomalyHunter
from src.agents.capital_flow import CapitalFlow
from src.agents.event_calendar import EventCalendar
from src.agents.macro_scout import MacroScout
from src.agents.notifier import Notifier
from src.agents.pool_scorer import PoolScorer
from src.agents.review_attributor import ReviewAttributor
from src.agents.stock_picker import StockPicker
from src.agents.tech_analyst import TechAnalyst
from src.config import ensure_dirs, get_nested, stock_universe
from src.data.sources import DataSourceClient
from src.data.store import Store
from src.models import AgentResult, DataQualityIssue, LayeredCard, RunContext
from src.tasks import TASK_TEMPLATES
from src.utils import stable_json


class Orchestrator:
    """主控 Agent：选择链路、调度子 Agent、处理失败降级、生成卡片并推送。"""

    def __init__(self, config: dict[str, Any]):
        ensure_dirs(config)
        self.config = config
        self.data = DataSourceClient(config)
        self.store = Store(config)
        self.agents = {
            "MacroScout": MacroScout(config, self.data, self.store),
            "CapitalFlow": CapitalFlow(config, self.data, self.store),
            "TechAnalyst": TechAnalyst(config, self.data, self.store),
            "AnomalyHunter": AnomalyHunter(config, self.data, self.store),
            "PoolScorer": PoolScorer(config, self.data, self.store),
            "ReviewAttributor": ReviewAttributor(config, self.data, self.store),
            "StockPicker": StockPicker(config, self.data, self.store),
            "EventCalendar": EventCalendar(config, self.data, self.store),
            "Notifier": Notifier(config, self.data, self.store),
        }

    def run(self, context: RunContext) -> dict[str, Any]:
        if context.task == "premarket":
            return self._run_premarket(context)
        if context.task == "intraday":
            return self._run_intraday(context)
        if context.task == "postmarket":
            return self._run_postmarket(context)
        if context.task == "weekend":
            return self._run_weekend(context)
        if context.task == "query":
            return self._run_query(context)
        raise ValueError(f"unknown task: {context.task}")

    def _run_premarket(self, context: RunContext) -> dict[str, Any]:
        trading_day = self.data.is_trading_day(context.as_of.date())
        parallel_names = ["MacroScout", "CapitalFlow", "TechAnalyst"]
        results = self._run_parallel(context, parallel_names)
        results.extend(_issues_as_result("TradingDay", trading_day.issues, trading_day.data or {}))
        tech_by_code = _tech_by_code(_find(results, "TechAnalyst"))
        pool = self._safe_run("PoolScorer", context, technical_by_code=tech_by_code, save_predictions=True)
        results.append(pool)
        card = LayeredCard(
            title="A股 AI 盯盘管家｜盘前情报",
            task=context.task,
            objective={
                "trading_day": trading_day.data,
                "macro": _objective(results, "MacroScout"),
                "capital": _objective(results, "CapitalFlow"),
                "technical_digest": _technical_digest(_objective(results, "TechAnalyst")),
                "top10": pool.objective.get("top10", []),
                "weight_version": pool.objective.get("weight_version"),
                "weights": pool.objective.get("weights"),
            },
            ai_interpretation={
                "今日重点 3 件事": _today_focus(results, pool),
                "风险提示": _risk_tips(results),
                "summary": "盘前链路已完成：宏观、资金、技术并行取数，候选池由纯代码多因子模型排序。",
                "label": "以上为 AI 解读",
            },
            data_quality=_collect_issues(results) + trading_day.issues,
        )
        return self._notify_and_report(context, card, results)

    def _run_intraday(self, context: RunContext) -> dict[str, Any]:
        results = [self._safe_run("AnomalyHunter", context)]
        anomaly = results[0]
        card = LayeredCard(
            title="A股 AI 盯盘管家｜持仓盯防",
            task=context.task,
            objective=anomaly.objective,
            ai_interpretation=anomaly.ai_interpretation,
            data_quality=_collect_issues(results),
        )
        return self._notify_and_report(context, card, results)

    def _run_postmarket(self, context: RunContext) -> dict[str, Any]:
        review = self._safe_run("ReviewAttributor", context)
        capital = self._safe_run("CapitalFlow", context)
        pool = self._safe_run("PoolScorer", context, save_predictions=False)
        results = [review, capital, pool]
        top5 = (pool.objective.get("top10") or [])[:5]
        card = LayeredCard(
            title="A股 AI 盯盘管家｜盘后战报",
            task=context.task,
            objective={
                "source_run_id": review.objective.get("source_run_id"),
                "prediction_date": review.objective.get("prediction_date"),
                "hit_threshold_pct": review.objective.get("hit_threshold_pct"),
                "top_n": review.objective.get("top_n"),
                "evaluated_n": review.objective.get("evaluated_n"),
                "pending_n": review.objective.get("pending_n"),
                "hits": review.objective.get("hits"),
                "hit_rate": review.objective.get("hit_rate"),
                "avg_return_pct": review.objective.get("avg_return_pct"),
                "return_distribution": review.objective.get("return_distribution", []),
                "factor_effectiveness": review.objective.get("factor_effectiveness", {}),
                "weight_update": review.objective.get("weight_update", {}),
                "review": review.objective,
                "industry_signals": capital.objective.get("industry_signals", []),
                "new_anomaly_top5": top5,
                "tomorrow_watch": _tomorrow_watch(review, capital, pool),
            },
            ai_interpretation={
                "summary": "盘后已完成判断-验证-修正闭环；若样本充足，权重调整会写入新版本。",
                "候选池偏差归因": review.ai_interpretation.get("bias_attribution", []),
                "明日观察 3 要点": _tomorrow_watch(review, capital, pool),
                "label": "以上为 AI 解读",
            },
            sections=[
                {"title": "新晋异动股 Top5", "content": top5},
                {"title": "复盘明细", "content": review.objective.get("return_distribution", [])},
            ],
            data_quality=_collect_issues(results),
        )
        return self._notify_and_report(context, card, results)

    def _run_weekend(self, context: RunContext) -> dict[str, Any]:
        event = self._safe_run("EventCalendar", context)
        picker = self._safe_run("StockPicker", context, events=event.objective.get("events", []))
        results = [picker, event]
        card = LayeredCard(
            title="A股 AI 盯盘管家｜周末备战",
            task=context.task,
            objective={
                "watch_pool": picker.objective.get("watch_pool", []),
                "week_start": picker.objective.get("week_start"),
                "events": event.objective.get("events", []),
                "event_horizon": event.objective.get("horizon"),
                "weight_version": picker.objective.get("weight_version"),
                "weights": picker.objective.get("weights"),
            },
            ai_interpretation={
                "summary": picker.ai_interpretation.get("summary"),
                "仓位节奏建议": picker.ai_interpretation.get("position_rhythm"),
                "事件关注": event.ai_interpretation.get("focus", []),
                "label": "以上为 AI 解读",
            },
            data_quality=_collect_issues(results),
        )
        report = self._notify_and_report(context, card, results)
        self.store.save_weekly_archive(
            context.run_id,
            picker.objective.get("week_start") or context.as_of.date().isoformat(),
            picker.objective.get("watch_pool", []),
            event.objective,
            report.get("notifier", {}).get("objective", {}).get("markdown_path"),
        )
        return report

    def _run_query(self, context: RunContext) -> dict[str, Any]:
        if not context.stock:
            raise ValueError("--query stock requires --stock")
        stock = _resolve_stock(self.config, context.stock)
        tech = self._safe_run("TechAnalyst", context, stocks=[stock])
        anomaly = self._safe_run("AnomalyHunter", context, stocks=[stock])
        results = [tech, anomaly]
        card = LayeredCard(
            title=f"A股 AI 盯盘管家｜单股查询 {stock['code']}",
            task=context.task,
            objective={
                "technical_signals": tech.objective.get("technical_signals", []),
                "anomalies": anomaly.objective.get("anomalies", []),
                "stable_summary": anomaly.objective.get("stable_summary"),
            },
            ai_interpretation={
                "summary": "单股查询复用技术面与异动归因 Agent，即时输出客观数据和 AI 解读。",
                "technical": tech.ai_interpretation,
                "anomaly": anomaly.ai_interpretation,
                "label": "以上为 AI 解读",
            },
            data_quality=_collect_issues(results),
        )
        return self._notify_and_report(context, card, results)

    def _run_parallel(self, context: RunContext, names: list[str]) -> list[AgentResult]:
        with ThreadPoolExecutor(max_workers=len(names)) as executor:
            futures = [executor.submit(self._safe_run, name, context) for name in names]
            return [future.result() for future in futures]

    def _safe_run(self, name: str, context: RunContext, **kwargs: Any) -> AgentResult:
        try:
            return self.agents[name].run(context, **kwargs)
        except Exception as exc:  # noqa: BLE001
            result = AgentResult(agent=name, objective={"status": "failed"})
            result.add_issue(
                field=name,
                status="failed",
                source="agent_runtime",
                message=f"{name} 执行失败，链路降级继续：{exc}",
            )
            return result.finish()

    def _notify_and_report(self, context: RunContext, card: LayeredCard, results: list[AgentResult]) -> dict[str, Any]:
        notifier = self._safe_run("Notifier", context, card=card)
        all_results = results + [notifier]
        report = {
            "run_id": context.run_id,
            "task": context.task,
            "template": TASK_TEMPLATES.get(context.task, {}),
            "dry_run": context.dry_run,
            "card": card.to_dict(),
            "agents": [item.to_dict() for item in all_results],
            "notifier": notifier.to_dict(),
        }
        status = "ok" if not any(issue.status == "failed" for issue in _collect_issues(all_results)) else "degraded"
        report_path = _write_run_report(self.config, context.run_id, report)
        self.store.save_run_report(context.run_id, context.task, status, report, report_path=report_path)
        return report


def _write_run_report(config: dict[str, Any], run_id: str, report: dict[str, Any]) -> str:
    root = Path(config.get("_root", "."))
    report_dir = root / get_nested(config, "storage.report_dir", "data/reports")
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"{run_id}_run_report.json"
    path.write_text(stable_json(report), encoding="utf-8")
    return str(path)


def _collect_issues(results: list[AgentResult]) -> list[DataQualityIssue]:
    issues: list[DataQualityIssue] = []
    for result in results:
        issues.extend(result.data_quality)
    return issues


def _find(results: list[AgentResult], agent: str) -> AgentResult | None:
    return next((item for item in results if item.agent == agent), None)


def _objective(results: list[AgentResult], agent: str) -> dict[str, Any]:
    found = _find(results, agent)
    return found.objective if found else {}


def _tech_by_code(result: AgentResult | None) -> dict[str, dict[str, Any]]:
    if not result:
        return {}
    return {item.get("code"): item for item in result.objective.get("technical_signals", []) if item.get("code")}


def _technical_digest(objective: dict[str, Any]) -> dict[str, Any]:
    signals = objective.get("technical_signals", [])
    return {
        "count": len(signals),
        "strong": [item for item in signals if item.get("above_ma20") and item.get("above_ma60")][:5],
        "risk": [item for item in signals if item.get("macd_cross") == "death" or item.get("break_ma20") == "down"][:5],
    }


def _today_focus(results: list[AgentResult], pool: AgentResult) -> list[str]:
    top = pool.objective.get("top10", [])[:3]
    focus = [f"候选池重点：{item['code']} {item['name']}，综合分 {item['score']}" for item in top]
    capital = _objective(results, "CapitalFlow").get("industry_signals", [])
    hot = [item for item in capital if str(item.get("label", "")).startswith("🟢")]
    if hot:
        focus.append("资金偏热行业：" + "、".join(item["industry"] for item in hot[:3]))
    macro = _objective(results, "MacroScout")
    if macro.get("risk_label"):
        focus.append(f"宏观风险偏好：{macro['risk_label']}")
    return focus[:3]


def _risk_tips(results: list[AgentResult]) -> list[str]:
    tips = []
    for issue in _collect_issues(results)[:5]:
        tips.append(f"{issue.field} 待确认：{issue.message}")
    tech = _objective(results, "TechAnalyst").get("technical_signals", [])
    risks = [item for item in tech if item.get("macd_cross") == "death"]
    if risks:
        tips.append("技术风险：" + "、".join(f"{item['code']}{item.get('name', '')}" for item in risks[:3]))
    return tips or ["暂无重大数据质量风险，但盘中仍需跟踪量能和指数方向。"]


def _tomorrow_watch(review: AgentResult, capital: AgentResult, pool: AgentResult) -> list[str]:
    watch = []
    if review.objective.get("weight_update", {}).get("changed"):
        watch.append("新权重版本已生成，明日观察新旧排序差异。")
    hot = [item for item in capital.objective.get("industry_signals", []) if str(item.get("label", "")).startswith("🟢")]
    if hot:
        watch.append("关注资金延续行业：" + "、".join(item["industry"] for item in hot[:2]))
    top = pool.objective.get("top10", [])[:2]
    if top:
        watch.append("明日观察候选：" + "、".join(f"{item['code']}{item['name']}" for item in top))
    return (watch + ["指数方向和量能确认后再提高结论置信度。"])[:3]


def _issues_as_result(agent: str, issues: list[DataQualityIssue], objective: dict[str, Any]) -> list[AgentResult]:
    result = AgentResult(agent=agent, objective=objective)
    result.data_quality.extend(issues)
    return [result.finish()]


def _resolve_stock(config: dict[str, Any], code: str) -> dict[str, str]:
    for item in stock_universe(config) + list(get_nested(config, "market.watch_pool", []) or []):
        if item.get("code") == code:
            return {"code": code, "name": item.get("name", ""), "industry": item.get("industry", "")}
    return {"code": code, "name": "", "industry": ""}
