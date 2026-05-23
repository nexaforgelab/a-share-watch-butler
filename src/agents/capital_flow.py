from __future__ import annotations

from collections import defaultdict
from typing import Any

from src.agents.base import BaseAgent
from src.config import get_nested, stock_universe
from src.models import DataQualityIssue, RunContext


class CapitalFlow(BaseAgent):
    name = "CapitalFlow"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        industries = list(get_nested(self.config, "market.focus_industries", []) or [])
        sector = self.data.get_sector_fund_flow(industries)
        result.data_quality.extend(sector.issues)

        universe = stock_universe(self.config)
        quotes = self.data.get_realtime_quotes(universe)
        result.data_quality.extend(quotes.issues)
        quote_rows = quotes.data if quotes.ok else []

        industry_quotes: dict[str, list[dict[str, Any]]] = defaultdict(list)
        stock_industry = {item["code"]: item.get("industry", "未分类") for item in universe}
        for row in quote_rows:
            industry_quotes[stock_industry.get(row["code"], "未分类")].append(row)

        signals = []
        sector_rows = sector.data if sector.ok and sector.data else []
        sector_text = {str(row.get("industry", "")): row for row in sector_rows if isinstance(row, dict)}
        for industry in industries:
            rows = industry_quotes.get(industry, [])
            avg_pct = _avg([r.get("pct_change") for r in rows])
            net = _sum([r.get("main_net_inflow") for r in rows])
            flow_row = sector_text.get(industry, {})
            heat_score = 50.0
            if avg_pct is not None:
                heat_score += avg_pct * 6
            if net is not None:
                heat_score += max(min(net / 1e8 * 2, 20), -20)
            label = "🟢 看多" if heat_score >= 60 else "🔴 风险" if heat_score <= 40 else "🟡 震荡"
            signals.append(
                {
                    "industry": industry,
                    "heat_score": round(max(0, min(100, heat_score)), 2),
                    "label": label,
                    "avg_pct_change": avg_pct,
                    "main_net_inflow": net,
                    "sector_source_row": flow_row or "待确认",
                }
            )
            if not flow_row:
                result.data_quality.append(
                    DataQualityIssue(
                        field=f"sector_flow.{industry}",
                        status="pending",
                        source=sector.source,
                        message=f"{industry} 行业资金流向未匹配到，使用成分股行情近似观察。",
                        alternatives=["东方财富行业资金流", "Tushare moneyflow_ind_dc"],
                    )
                )
        result.objective = {"industry_signals": signals, "quote_source": quotes.source, "sector_source": sector.source}
        result.ai_interpretation = {
            "summary": _summary(signals),
            "watch": [item["industry"] for item in sorted(signals, key=lambda x: x["heat_score"], reverse=True)[:3]],
            "label": "以上为 AI 解读",
        }
        return result.finish()


def _avg(values: list[Any]) -> float | None:
    nums = [float(v) for v in values if v is not None]
    return round(sum(nums) / len(nums), 2) if nums else None


def _sum(values: list[Any]) -> float | None:
    nums = [float(v) for v in values if v is not None]
    return round(sum(nums), 2) if nums else None


def _summary(signals: list[dict[str, Any]]) -> str:
    if not signals:
        return "行业资金数据待确认。"
    hot = [s for s in signals if s["label"].startswith("🟢")]
    cold = [s for s in signals if s["label"].startswith("🔴")]
    if hot and not cold:
        return "关注行业整体偏暖，但仍需结合量能和指数位置验证。"
    if cold:
        return "部分行业资金信号偏弱，盘中需控制追高。"
    return "行业冷热分化不强，适合等待确认信号。"
