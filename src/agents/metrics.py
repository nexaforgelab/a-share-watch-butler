from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src.utils import clamp


def history_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"])
    for col in ["open", "close", "high", "low", "volume", "amount", "pct_change", "turnover"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.sort_values("date").reset_index(drop=True)


def moving_average(series: pd.Series, window: int) -> float | None:
    if len(series.dropna()) < window:
        return None
    return float(series.rolling(window).mean().iloc[-1])


def macd(close: pd.Series) -> dict[str, float | None]:
    close = pd.to_numeric(close, errors="coerce").dropna()
    if len(close) < 35:
        return {"dif": None, "dea": None, "macd": None, "cross": None}
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    bar = (dif - dea) * 2
    prev_diff = float((dif - dea).iloc[-2])
    curr_diff = float((dif - dea).iloc[-1])
    cross: float | None = None
    if prev_diff <= 0 < curr_diff:
        cross = 1.0
    elif prev_diff >= 0 > curr_diff:
        cross = -1.0
    return {"dif": float(dif.iloc[-1]), "dea": float(dea.iloc[-1]), "macd": float(bar.iloc[-1]), "cross": cross}


def relative_strength_score(df: pd.DataFrame) -> float:
    if df.empty or len(df) < 20 or "pct_change" not in df:
        return 50.0
    r5 = df["pct_change"].tail(5).sum()
    r20 = df["pct_change"].tail(20).sum()
    volatility = df["pct_change"].tail(20).std() or 1.0
    score = 50 + r5 * 2.0 + r20 * 0.8 - volatility * 1.5
    return clamp(float(score), 0.0, 100.0)


def technical_pattern_score(technical: dict[str, Any]) -> float:
    score = 50.0
    close = technical.get("close")
    ma20 = technical.get("ma20")
    ma60 = technical.get("ma60")
    if close is not None and ma20 is not None:
        score += 12 if close >= ma20 else -12
    if close is not None and ma60 is not None:
        score += 10 if close >= ma60 else -10
    if ma20 is not None and ma60 is not None:
        score += 8 if ma20 >= ma60 else -8
    if technical.get("macd_cross") == "golden":
        score += 12
    if technical.get("macd_cross") == "death":
        score -= 12
    if technical.get("volume_expansion"):
        score += 6
    return clamp(score, 0.0, 100.0)


def capital_trend_score(quote: dict[str, Any] | None) -> float:
    if not quote:
        return 50.0
    pct = quote.get("main_net_inflow_pct")
    amount = quote.get("main_net_inflow")
    volume_ratio = quote.get("volume_ratio")
    score = 50.0
    if pct is not None:
        score += float(pct) * 2.5
    if amount is not None:
        score += np.sign(float(amount)) * min(abs(float(amount)) / 1e8 * 4, 12)
    if volume_ratio is not None:
        score += min(max(float(volume_ratio) - 1, -1), 2) * 5
    return clamp(score, 0.0, 100.0)


def valuation_safety_score(quote: dict[str, Any] | None) -> float:
    if not quote:
        return 50.0
    pe = quote.get("pe_ttm")
    pb = quote.get("pb")
    score = 50.0
    if pe is None or pe <= 0:
        score -= 10
    elif pe < 15:
        score += 18
    elif pe < 30:
        score += 8
    elif pe < 60:
        score -= 4
    else:
        score -= 18
    if pb is None or pb <= 0:
        score -= 6
    elif pb < 1.5:
        score += 12
    elif pb < 4:
        score += 4
    else:
        score -= 10
    # TODO: 生产环境用 Tushare/Wind 计算 PE/PB 历史分位 <70%，公开实时行情只能做近似安全边际。
    return clamp(score, 0.0, 100.0)


def event_catalyst_score(events: list[dict[str, Any]] | None, stock: dict[str, Any]) -> float:
    if not events:
        return 50.0
    text = f"{stock.get('code', '')} {stock.get('name', '')} {stock.get('industry', '')}"
    hits = 0
    for event in events:
        if any(token and token in str(event) for token in text.split()):
            hits += 1
    return clamp(50.0 + hits * 12.0, 0.0, 100.0)


def return_after(df: pd.DataFrame, start_date: str, holding_days: int = 1) -> float | None:
    if df.empty:
        return None
    target = pd.to_datetime(start_date)
    after = df[df["date"] > target].head(holding_days)
    before = df[df["date"] <= target].tail(1)
    if before.empty or after.empty:
        return None
    start_close = float(before.iloc[-1]["close"])
    end_close = float(after.iloc[-1]["close"])
    if start_close <= 0:
        return None
    return (end_close / start_close - 1) * 100
