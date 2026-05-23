from __future__ import annotations

from typing import Any

from src.agents.base import BaseAgent
from src.config import get_nested
from src.models import RunContext


class EventCalendar(BaseAgent):
    name = "EventCalendar"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        industries = list(get_nested(self.config, "market.focus_industries", []) or [])
        calendar = self.data.get_event_calendar(industries, days=10)
        result.data_quality.extend(calendar.issues)
        events = calendar.data.get("events", []) if calendar.data else []
        result.objective = {
            "events": events,
            "horizon": calendar.data.get("horizon") if calendar.data else "待确认",
            "industries": industries,
            "source": calendar.source,
        }
        result.ai_interpretation = {
            "summary": "事件日历用于提示验证窗口；缺失项已标注待确认。",
            "focus": _focus(events),
            "label": "以上为 AI 解读",
        }
        return result.finish()


def _focus(events: list[dict[str, Any]]) -> list[str]:
    if not events:
        return ["财报披露、解禁、政策窗口数据待确认。"]
    return [str(event.get("type", "事件")) + "：" + str(event.get("raw", event))[:80] for event in events[:5]]
