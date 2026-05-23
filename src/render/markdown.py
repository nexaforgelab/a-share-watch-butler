from __future__ import annotations

import json
from typing import Any

from src.models import AI_INTERPRETATION_LABEL, LayeredCard
from src.utils import money, pct


def render_markdown(card: LayeredCard) -> str:
    lines = [
        f"# {card.title}",
        "",
        f"- 任务：`{card.task}`",
        f"- 生成时间：{card.generated_at.isoformat(timespec='seconds')}",
        "",
        "## 客观数据层",
        "",
    ]
    lines.extend(_render_objective(card.objective))
    lines.extend(["", "## AI 解读层", ""])
    lines.extend(_render_ai(card.ai_interpretation))
    if card.sections:
        for section in card.sections:
            lines.extend(["", f"## {section.get('title', '补充信息')}", ""])
            lines.extend(_render_any(section.get("content")))
    lines.extend(["", "## 数据质量与降级", ""])
    if card.data_quality:
        for issue in card.data_quality:
            alts = f"；替代方案：{' / '.join(issue.alternatives)}" if issue.alternatives else ""
            lines.append(f"- `{issue.field}`：{issue.status}，来源 {issue.source}，{issue.message}{alts}")
    else:
        lines.append("- 未记录数据源失败或冲突。")
    lines.extend(["", f"> {card.disclaimer}"])
    return "\n".join(lines).strip() + "\n"


def _render_objective(objective: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    if "top10" in objective:
        lines.extend(_candidate_table(objective["top10"]))
        lines.append("")
        lines.append(f"- 权重版本：`{objective.get('weight_version', '待确认')}`")
        lines.append(f"- 因子权重：`{json.dumps(objective.get('weights', {}), ensure_ascii=False)}`")
    if "industry_signals" in objective:
        lines.append("| 行业 | 热度 | 信号 | 平均涨跌 | 主力净流入 |")
        lines.append("| --- | ---: | --- | ---: | ---: |")
        for item in objective["industry_signals"]:
            lines.append(
                f"| {item.get('industry')} | {item.get('heat_score')} | {item.get('label')} | "
                f"{pct(item.get('avg_pct_change'))} | {money(item.get('main_net_inflow'))} |"
            )
    if "technical_signals" in objective:
        lines.append("| 代码 | 名称 | 收盘/现价 | MA20 | MA60 | 信号 |")
        lines.append("| --- | --- | ---: | ---: | ---: | --- |")
        for item in objective["technical_signals"][:20]:
            lines.append(
                f"| {item.get('code')} | {item.get('name', '')} | {item.get('close', '待确认')} | "
                f"{_num(item.get('ma20'))} | {_num(item.get('ma60'))} | {item.get('summary', item.get('status', '待确认'))} |"
            )
    if "anomalies" in objective:
        anomalies = objective.get("anomalies") or []
        if anomalies:
            lines.append("| 代码 | 名称 | 涨跌幅 | 触发条件 |")
            lines.append("| --- | --- | ---: | --- |")
            for item in anomalies:
                triggers = "；".join(t.get("type", "") + ":" + str(t.get("value", t.get("direction", ""))) for t in item.get("triggers", []))
                lines.append(f"| {item.get('code')} | {item.get('name')} | {pct(item.get('pct_change'))} | {triggers} |")
        else:
            lines.append(f"- {objective.get('stable_summary', '监控池运行平稳')}")
    if "items" in objective:
        if objective.get("items"):
            for item in objective.get("items", []):
                lines.append(f"- {item.get('name', '外盘项')}：`{json.dumps(item, ensure_ascii=False, default=str)[:240]}`")
        lines.append(f"- 风险偏好：{objective.get('risk_label', '待确认')}，分数 {objective.get('risk_score', '待确认')}")
    if "hit_rate" in objective:
        if objective.get("hit_rate") is None:
            lines.append(
                f"- 候选池命中率：待确认（可验证 {objective.get('evaluated_n', 0)}/{objective.get('top_n')}，"
                f"待确认 {objective.get('pending_n', 0)}）"
            )
        else:
            lines.append(
                f"- 候选池命中率：{objective.get('hits')}/{objective.get('evaluated_n', objective.get('top_n'))} = {objective.get('hit_rate')}"
            )
        lines.append(f"- 平均收益：{pct(objective.get('avg_return_pct'))}")
        lines.append(f"- 权重调整：`{json.dumps(objective.get('weight_update', {}), ensure_ascii=False, default=str)}`")
    if "watch_pool" in objective:
        lines.extend(_candidate_table(objective["watch_pool"]))
        lines.append(f"- 下周起始：{objective.get('week_start', '待确认')}")
    if "events" in objective:
        events = objective.get("events") or []
        if events:
            for event in events[:10]:
                lines.append(f"- {event.get('type', '事件')}：`{json.dumps(event.get('raw', event), ensure_ascii=False, default=str)[:240]}`")
        else:
            lines.append("- 事件日历暂无可确认事件。")
    if not lines:
        lines.extend(_render_any(objective))
    return lines


def _candidate_table(items: list[dict[str, Any]]) -> list[str]:
    lines = ["| 排名 | 代码 | 名称 | 分数 | 涨跌 | 资金 | 技术信号 | 风险 |", "| ---: | --- | --- | ---: | ---: | ---: | --- | --- |"]
    for item in items:
        lines.append(
            f"| {item.get('rank', '')} | {item.get('code')} | {item.get('name')} | {item.get('score')} | "
            f"{pct(item.get('pct_change'))} | {money(item.get('main_net_inflow'))} | "
            f"{item.get('technical_signal', '待确认')} | {item.get('risk_rating', '待确认')} |"
        )
    return lines


def _render_ai(ai: dict[str, Any]) -> list[str]:
    lines = []
    if ai:
        for key, value in ai.items():
            if key == "label":
                continue
            lines.append(f"- **{key}**：{_inline(value)}")
    else:
        lines.append("- 暂无 AI 解读。")
    lines.append(f"- {AI_INTERPRETATION_LABEL}")
    return lines


def _render_any(value: Any) -> list[str]:
    if value is None:
        return ["- 待确认"]
    if isinstance(value, list):
        return [f"- {_inline(item)}" for item in value] or ["- 无"]
    if isinstance(value, dict):
        return [f"- **{key}**：{_inline(item)}" for key, item in value.items()]
    return [f"- {value}"]


def _inline(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return f"`{json.dumps(value, ensure_ascii=False, default=str)}`"
    return str(value)


def _num(value: Any) -> str:
    if value is None:
        return "待确认"
    try:
        return f"{float(value):.2f}"
    except Exception:
        return str(value)
