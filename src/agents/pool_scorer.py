from __future__ import annotations

from typing import Any

from src.agents.base import BaseAgent
from src.agents.metrics import (
    capital_trend_score,
    event_catalyst_score,
    history_frame,
    relative_strength_score,
    technical_pattern_score,
    valuation_safety_score,
)
from src.config import stock_universe
from src.data.store import FACTOR_KEYS
from src.models import DataQualityIssue, RunContext
from src.utils import normalize_weights


class PoolScorer(BaseAgent):
    name = "PoolScorer"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        universe = kwargs.get("universe") or stock_universe(self.config)
        events = kwargs.get("events") or []
        weight_version, weights = self.store.active_weights()
        weights = normalize_weights(weights, FACTOR_KEYS)
        quotes_result = self.data.get_realtime_quotes(universe)
        result.data_quality.extend(quotes_result.issues)
        quotes = {row["code"]: row for row in quotes_result.data} if quotes_result.ok else {}
        candidates = []
        for stock in universe:
            code = stock["code"]
            history = self.data.get_stock_history(code, limit=80)
            result.data_quality.extend(history.issues)
            if history.ok:
                df = history_frame(history.data)
                rs = relative_strength_score(df)
                latest = df.iloc[-1].to_dict() if not df.empty else {}
                technical = kwargs.get("technical_by_code", {}).get(code) or _technical_from_history(df)
            else:
                df = None
                latest = {}
                rs = 50.0
                technical = {"status": "待确认"}
                result.data_quality.append(
                    DataQualityIssue(
                        field=f"score.{code}.history",
                        status="pending",
                        source=history.source,
                        message=f"{code} 历史行情缺失，相关因子按中性值处理。",
                        alternatives=["AkShare stock_zh_a_hist", "Tushare daily"],
                    )
                )
            quote = quotes.get(code)
            factor_scores = {
                "relative_strength": rs,
                "capital_trend": capital_trend_score(quote),
                "event_catalyst": event_catalyst_score(events, stock),
                "technical_pattern": technical_pattern_score(technical),
                "valuation_safety": valuation_safety_score(quote),
            }
            score = sum(float(factor_scores[key]) * float(weights.get(key, 0)) for key in FACTOR_KEYS)
            risk = _risk_rating(score, quote, technical)
            candidates.append(
                {
                    "code": code,
                    "name": stock.get("name", ""),
                    "industry": stock.get("industry", ""),
                    "score": round(score, 2),
                    "rank": 0,
                    "factors": {key: round(value, 2) for key, value in factor_scores.items()},
                    "weights": weights,
                    "weight_version": weight_version,
                    "pct_change": quote.get("pct_change") if quote else latest.get("pct_change"),
                    "main_net_inflow": quote.get("main_net_inflow") if quote else None,
                    "technical_signal": technical.get("summary") or technical.get("status", "待确认"),
                    "risk_rating": risk,
                    "objective": {"quote": quote or "待确认", "technical": technical, "history_source": history.source},
                    "ai_interpretation": {
                        "comment": _comment(score, factor_scores, risk),
                        "label": "以上为 AI 解读",
                    },
                }
            )
        candidates.sort(key=lambda item: item["score"], reverse=True)
        for index, item in enumerate(candidates, start=1):
            item["rank"] = index
        top_n = candidates[:10]
        result.objective = {
            "weight_version": weight_version,
            "weights": weights,
            "top10": top_n,
            "universe_size": len(universe),
        }
        result.ai_interpretation = {
            "summary": f"候选池按 {weight_version} 权重完成排序，缺失因子均按中性处理并降低置信度。",
            "top_focus": [f"{item['code']} {item['name']} {item['score']}" for item in top_n[:3]],
            "label": "以上为 AI 解读",
        }
        if kwargs.get("save_predictions", context.task == "premarket"):
            self.store.save_predictions(context.run_id, context.as_of.date().isoformat(), top_n)
        return result.finish()


def _technical_from_history(df) -> dict[str, Any]:
    if df is None or df.empty:
        return {"status": "待确认"}
    close = float(df.iloc[-1]["close"])
    ma20 = float(df["close"].tail(20).mean()) if len(df) >= 20 else None
    ma60 = float(df["close"].tail(60).mean()) if len(df) >= 60 else None
    return {
        "close": close,
        "ma20": ma20,
        "ma60": ma60,
        "above_ma20": ma20 is not None and close >= ma20,
        "above_ma60": ma60 is not None and close >= ma60,
        "volume_expansion": bool(len(df) >= 6 and df["volume"].iloc[-1] > df["volume"].iloc[-6:-1].mean() * 1.5),
        "summary": "技术因子已由历史行情计算",
    }


def _risk_rating(score: float, quote: dict[str, Any] | None, technical: dict[str, Any]) -> str:
    if score >= 75:
        return "低"
    if score <= 45:
        return "高"
    if quote and quote.get("pct_change") is not None and abs(float(quote["pct_change"])) >= 5:
        return "中高"
    if technical.get("status") == "待确认":
        return "中高"
    return "中"


def _comment(score: float, factors: dict[str, float], risk: str) -> str:
    strongest = max(factors, key=factors.get)
    weakest = min(factors, key=factors.get)
    return f"综合分 {score:.1f}，优势因子 {strongest}，短板因子 {weakest}，风险评级 {risk}。"
