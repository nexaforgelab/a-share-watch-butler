from __future__ import annotations

import hashlib
import json
import math
import os
import time
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Iterable


def now_str() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today_str() -> str:
    return date.today().isoformat()


def stable_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


def stable_hash(data: Any) -> str:
    return hashlib.sha256(stable_json(data).encode("utf-8")).hexdigest()


def env(name: str | None) -> str | None:
    if not name:
        return None
    value = os.getenv(name)
    return value if value else None


def pct(value: float | int | None, digits: int = 2) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "待确认"
    return f"{float(value):.{digits}f}%"


def money(value: float | int | None) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "待确认"
    value = float(value)
    if abs(value) >= 1e8:
        return f"{value / 1e8:.2f}亿"
    if abs(value) >= 1e4:
        return f"{value / 1e4:.2f}万"
    return f"{value:.2f}"


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def normalize_weights(raw: dict[str, float], keys: Iterable[str]) -> dict[str, float]:
    picked = {key: max(0.0, float(raw.get(key, 0.0))) for key in keys}
    total = sum(picked.values())
    if total <= 0:
        even = 1.0 / len(picked)
        return {key: even for key in picked}
    return {key: value / total for key, value in picked.items()}


def is_weekend(day: date | None = None) -> bool:
    day = day or date.today()
    return day.weekday() >= 5


def previous_trade_date(day: date | None = None) -> date:
    current = (day or date.today()) - timedelta(days=1)
    while current.weekday() >= 5:
        current -= timedelta(days=1)
    return current


def retry(attempts: int = 2, delay_seconds: float = 0.5) -> Callable:
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            last_error: Exception | None = None
            for index in range(max(1, attempts)):
                try:
                    return func(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001 - 数据源失败需要统一降级
                    last_error = exc
                    if index < attempts - 1:
                        time.sleep(delay_seconds)
            if last_error:
                raise last_error
            return None

        return wrapper

    return decorator


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stable_json(data), encoding="utf-8")


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))
