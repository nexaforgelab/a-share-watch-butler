from __future__ import annotations

from typing import Any

from src.agents.base import BaseAgent
from src.agents.llm_client import LLMClient
from src.models import RunContext


class MacroScout(BaseAgent):
    name = "MacroScout"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        snapshot = self.data.get_global_market_snapshot()
        result.data_quality.extend(snapshot.issues)
        items = snapshot.data.get("items", []) if snapshot.ok and snapshot.data else []
        risk_score = 50.0
        signals: list[str] = []
        for item in items:
            text = str(item)
            pct_value = _extract_pct(item)
            if pct_value is None:
                continue
            if any(key in text for key in ["纳指", "标普", "道指", "A50"]):
                risk_score += pct_value * 2.0
                signals.append(f"{item.get('name', '外盘')} {pct_value:.2f}%")
            if any(key in text for key in ["黄金", "美元"]):
                risk_score -= max(pct_value, 0) * 0.8
        risk_score = max(0.0, min(100.0, risk_score))
        if risk_score >= 60:
            risk_label = "🟢 看多"
        elif risk_score <= 40:
            risk_label = "🔴 风险"
        else:
            risk_label = "🟡 震荡"
        result.objective = {
            "source": snapshot.source,
            "items": items,
            "risk_score": round(risk_score, 2),
            "risk_label": risk_label,
            "signals": signals,
        }
        fallback = {
            "summary": f"外盘风险偏好：{risk_label}。",
            "focus": signals[:3] or ["外盘关键项存在待确认数据，需降低宏观结论权重。"],
        }
        result.ai_interpretation = LLMClient(self.config).interpret(
            "你是 A 股盘前宏观风险偏好分析师，只能基于客观数据给出简短解读。",
            result.objective,
            fallback,
        )
        return result.finish()


def _extract_pct(item: dict[str, Any]) -> float | None:
    for key in ["涨跌幅", "涨跌幅%", "最新涨跌幅", "pct_change", "change_percent"]:
        value = item.get(key)
        if value is None:
            continue
        try:
            return float(str(value).replace("%", ""))
        except Exception:
            continue
    return None
