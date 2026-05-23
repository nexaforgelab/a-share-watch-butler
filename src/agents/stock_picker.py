from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from src.agents.base import BaseAgent
from src.agents.pool_scorer import PoolScorer
from src.config import stock_universe
from src.models import RunContext


class StockPicker(BaseAgent):
    name = "StockPicker"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        scorer = PoolScorer(self.config, self.data, self.store)
        scored = scorer.run(context, universe=stock_universe(self.config), events=kwargs.get("events") or [])
        result.data_quality.extend(scored.data_quality)
        top = (scored.objective.get("top10") or [])[:10]
        watch_pool = top[: max(5, min(10, len(top)))]
        result.objective = {
            "watch_pool": watch_pool,
            "weight_version": scored.objective.get("weight_version"),
            "weights": scored.objective.get("weights"),
            "week_start": _next_monday().isoformat(),
        }
        result.ai_interpretation = {
            "summary": "下周观察池按 5 因子模型筛选，事件催化和估值安全边际缺失时会降低置信度。",
            "position_rhythm": _position_rhythm(watch_pool),
            "label": "以上为 AI 解读",
        }
        return result.finish()


def _next_monday() -> date:
    today = date.today()
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7)


def _position_rhythm(pool: list[dict[str, Any]]) -> str:
    if not pool:
        return "暂无足够数据形成仓位节奏建议。"
    avg_score = sum(float(item.get("score", 0)) for item in pool) / len(pool)
    if avg_score >= 75:
        return "观察池质量偏高，但仍建议分批验证量能与指数环境。"
    if avg_score <= 55:
        return "观察池信号偏弱，建议轻仓观察、等待事件或资金确认。"
    return "观察池信号中性，适合按异动触发逐只验证。"
