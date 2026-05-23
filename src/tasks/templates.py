from __future__ import annotations


TASK_TEMPLATES = {
    "premarket": {
        "name": "盘前情报",
        "default_time": "08:30",
        "default_enabled": True,
        "chain": ["MacroScout", "CapitalFlow", "TechAnalyst", "PoolScorer", "Notifier"],
        "outputs": ["隔夜外盘速览", "行业冷热信号", "候选池 Top10", "今日重点 3 件事", "风险提示"],
    },
    "intraday": {
        "name": "持仓盯防",
        "default_time": "盘中每小时",
        "default_enabled": False,
        "chain": ["AnomalyHunter", "Notifier"],
        "outputs": ["异动触发归因", "平稳摘要降噪"],
    },
    "postmarket": {
        "name": "盘后战报",
        "default_time": "15:30",
        "default_enabled": False,
        "chain": ["ReviewAttributor", "CapitalFlow", "PoolScorer", "Notifier"],
        "outputs": ["行业今日全貌", "候选池命中率", "偏差归因", "明日观察"],
    },
    "weekend": {
        "name": "周末备战",
        "default_time": "周日 20:00",
        "default_enabled": False,
        "chain": ["StockPicker", "EventCalendar", "Notifier"],
        "outputs": ["下周观察池", "行业事件日历", "仓位节奏建议"],
    },
}
