from __future__ import annotations

from typing import Any

from src.agents.base import BaseAgent
from src.agents.metrics import history_frame, macd, moving_average
from src.config import get_nested, watch_pool
from src.models import RunContext


class AnomalyHunter(BaseAgent):
    name = "AnomalyHunter"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        stocks = kwargs.get("stocks") or watch_pool(self.config)
        price_threshold = float(get_nested(self.config, "thresholds.anomaly_price_pct", 3.0))
        volume_threshold = float(get_nested(self.config, "thresholds.anomaly_volume_ratio", 2.0))
        quotes = self.data.get_realtime_quotes(stocks)
        result.data_quality.extend(quotes.issues)
        quote_rows = quotes.data if quotes.ok else []
        anomalies: list[dict[str, Any]] = []
        calm: list[str] = []
        for quote in quote_rows:
            triggers: list[dict[str, Any]] = []
            pct = quote.get("pct_change")
            if pct is not None and abs(float(pct)) >= price_threshold:
                triggers.append({"type": "price_pct", "value": pct, "threshold": price_threshold})
            vr = quote.get("volume_ratio")
            if vr is not None and float(vr) >= volume_threshold:
                triggers.append({"type": "volume_ratio", "value": vr, "threshold": volume_threshold})

            history = self.data.get_stock_history(quote["code"], limit=80)
            result.data_quality.extend(history.issues)
            tech_flags: list[str] = []
            if history.ok:
                df = history_frame(history.data)
                if len(df) >= 60:
                    latest = df.iloc[-1]
                    prev = df.iloc[-2]
                    ma20 = moving_average(df["close"], 20)
                    ma60 = moving_average(df["close"], 60)
                    if _break(prev["close"], latest["close"], ma20, "MA20"):
                        direction = _break(prev["close"], latest["close"], ma20, "MA20")
                        triggers.append({"type": "ma_break", "target": "MA20", "direction": direction, "value": latest["close"]})
                        tech_flags.append(f"{direction} MA20")
                    if _break(prev["close"], latest["close"], ma60, "MA60"):
                        direction = _break(prev["close"], latest["close"], ma60, "MA60")
                        triggers.append({"type": "ma_break", "target": "MA60", "direction": direction, "value": latest["close"]})
                        tech_flags.append(f"{direction} MA60")
                    macd_info = macd(df["close"])
                    if macd_info.get("cross") == 1.0:
                        triggers.append({"type": "macd_cross", "direction": "golden"})
                        tech_flags.append("MACD金叉")
                    elif macd_info.get("cross") == -1.0:
                        triggers.append({"type": "macd_cross", "direction": "death"})
                        tech_flags.append("MACD死叉")

            if triggers:
                attribution = _attribute(quote, triggers, tech_flags)
                anomalies.append(
                    {
                        "code": quote["code"],
                        "name": quote.get("name"),
                        "pct_change": quote.get("pct_change"),
                        "price": quote.get("price"),
                        "triggers": triggers,
                        "attribution": attribution,
                    }
                )
            else:
                calm.append(f"{quote.get('name') or quote['code']}运行平稳")

        result.objective = {
            "anomalies": anomalies,
            "stable_count": len(calm),
            "stable_summary": f"{len(calm)} 只运行平稳" if not anomalies else calm[:5],
            "thresholds": {"price_pct": price_threshold, "volume_ratio": volume_threshold},
        }
        result.ai_interpretation = {
            "summary": _summary(anomalies, calm),
            "noise_control": "无异动仅推平稳摘要；命中异动才推逐只归因。",
            "label": "以上为 AI 解读",
        }
        self.store.save_anomalies(context.run_id, context.as_of.date().isoformat(), anomalies)
        return result.finish()


def _break(prev_close: Any, close: Any, ma: float | None, _: str) -> str | None:
    if prev_close is None or close is None or ma is None:
        return None
    if float(prev_close) < ma <= float(close):
        return "突破"
    if float(prev_close) > ma >= float(close):
        return "跌破"
    return None


def _attribute(quote: dict[str, Any], triggers: list[dict[str, Any]], tech_flags: list[str]) -> dict[str, Any]:
    reasons = []
    if any(t["type"] == "volume_ratio" for t in triggers):
        reasons.append("量比触发，疑似资金驱动或消息催化，需核验盘口与公告。")
    if quote.get("main_net_inflow") is not None:
        direction = "净流入" if float(quote["main_net_inflow"]) > 0 else "净流出"
        reasons.append(f"主力资金{direction}，金额来自东方财富实时字段。")
    if tech_flags:
        reasons.append("技术触发：" + "、".join(tech_flags))
    if not reasons:
        reasons.append("价格异动触发，具体消息面待确认。")
    return {"primary_reasons": reasons, "confidence": "medium" if len(reasons) >= 2 else "low", "needs_confirmation": True}


def _summary(anomalies: list[dict[str, Any]], calm: list[str]) -> str:
    if not anomalies:
        return f"监控池无显著异动，{len(calm)} 只运行平稳。"
    return f"监控池命中 {len(anomalies)} 只异动，优先核验量能、资金和公告。"
