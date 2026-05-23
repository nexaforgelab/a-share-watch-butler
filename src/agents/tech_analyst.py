from __future__ import annotations

from typing import Any

from src.agents.base import BaseAgent
from src.agents.metrics import history_frame, macd, moving_average
from src.config import get_nested, stock_universe
from src.models import DataQualityIssue, RunContext


class TechAnalyst(BaseAgent):
    name = "TechAnalyst"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        stocks = kwargs.get("stocks") or stock_universe(self.config)
        min_days = int(get_nested(self.config, "thresholds.min_history_days", 70))
        signals = []
        for stock in stocks:
            code = stock["code"] if isinstance(stock, dict) else str(stock)
            name = stock.get("name", "") if isinstance(stock, dict) else ""
            history = self.data.get_stock_history(code, limit=max(80, min_days))
            result.data_quality.extend(history.issues)
            if not history.ok:
                signals.append({"code": code, "name": name, "status": "待确认", "reason": "历史行情获取失败"})
                continue
            df = history_frame(history.data)
            if len(df) < min_days:
                result.data_quality.append(
                    DataQualityIssue(
                        field=f"technical.{code}",
                        status="pending",
                        source=history.source,
                        message=f"{code} 历史样本不足 {min_days} 日，技术信号待确认。",
                        alternatives=["延长历史窗口", "Tushare daily"],
                    )
                )
            close = df["close"]
            ma20 = moving_average(close, 20)
            ma60 = moving_average(close, 60)
            macd_info = macd(close)
            latest = df.iloc[-1].to_dict()
            prev = df.iloc[-2].to_dict() if len(df) >= 2 else {}
            macd_cross = None
            if macd_info.get("cross") == 1.0:
                macd_cross = "golden"
            elif macd_info.get("cross") == -1.0:
                macd_cross = "death"
            signal = {
                "code": code,
                "name": name,
                "date": str(latest.get("date"))[:10],
                "close": latest.get("close"),
                "pct_change": latest.get("pct_change"),
                "ma20": ma20,
                "ma60": ma60,
                "above_ma20": latest.get("close") is not None and ma20 is not None and latest.get("close") >= ma20,
                "above_ma60": latest.get("close") is not None and ma60 is not None and latest.get("close") >= ma60,
                "break_ma20": _crossed(prev.get("close"), latest.get("close"), ma20),
                "break_ma60": _crossed(prev.get("close"), latest.get("close"), ma60),
                "macd_dif": macd_info.get("dif"),
                "macd_dea": macd_info.get("dea"),
                "macd_bar": macd_info.get("macd"),
                "macd_cross": macd_cross,
                "volume_expansion": _volume_expansion(df),
                "source": history.source,
            }
            signal["summary"] = _signal_summary(signal)
            signals.append(signal)
        result.objective = {"technical_signals": signals}
        result.ai_interpretation = {
            "summary": "技术面仅用于观察趋势确认，不作为单独买卖依据。",
            "strong": [s for s in signals if s.get("above_ma20") and s.get("macd_cross") == "golden"][:5],
            "risk": [s for s in signals if s.get("break_ma20") == "down" or s.get("macd_cross") == "death"][:5],
            "label": "以上为 AI 解读",
        }
        return result.finish()


def _crossed(prev_close: Any, close: Any, ma: float | None) -> str | None:
    if prev_close is None or close is None or ma is None:
        return None
    if float(prev_close) < ma <= float(close):
        return "up"
    if float(prev_close) > ma >= float(close):
        return "down"
    return None


def _volume_expansion(df) -> bool:
    if len(df) < 6:
        return False
    latest = df["volume"].iloc[-1]
    base = df["volume"].iloc[-6:-1].mean()
    return bool(base and latest > base * 1.5)


def _signal_summary(signal: dict[str, Any]) -> str:
    if signal.get("status") == "待确认":
        return "技术信号待确认"
    parts = []
    parts.append("站上MA20" if signal.get("above_ma20") else "未站上MA20")
    parts.append("站上MA60" if signal.get("above_ma60") else "未站上MA60")
    if signal.get("macd_cross") == "golden":
        parts.append("MACD金叉")
    elif signal.get("macd_cross") == "death":
        parts.append("MACD死叉")
    if signal.get("volume_expansion"):
        parts.append("量能放大")
    return "，".join(parts)
