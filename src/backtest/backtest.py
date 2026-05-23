from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from src.agents.metrics import history_frame, relative_strength_score, return_after, technical_pattern_score
from src.config import get_nested, load_config, stock_universe
from src.data.sources import DataSourceClient
from src.data.store import FACTOR_KEYS, Store
from src.utils import normalize_weights, stable_json


@dataclass
class BacktestResult:
    period: str
    top_n: int
    samples: int
    win_rate: float | None
    avg_return: float | None
    max_drawdown: float | None
    returns: list[float]
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "period": self.period,
            "top_n": self.top_n,
            "samples": self.samples,
            "win_rate": self.win_rate,
            "avg_return": self.avg_return,
            "max_drawdown": self.max_drawdown,
            "returns": self.returns,
            "notes": self.notes,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A股 AI 盯盘管家打分模型回测")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--factors", default="default", help="default 或 SQLite 中的权重版本号")
    parser.add_argument("--period", default=None, help="形如 2023-2024")
    parser.add_argument("--top-n", type=int, default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    period = args.period or get_nested(config, "backtest.default_period", "2023-2024")
    top_n = args.top_n or int(get_nested(config, "backtest.top_n", 10))
    result = run_backtest(config, period=period, factors=args.factors, top_n=top_n)
    out_dir = Path(config.get("_root", ".")) / get_nested(config, "storage.report_dir", "data/reports")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"backtest_{period}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(stable_json(result.to_dict()), encoding="utf-8")
    print(f"period={result.period} samples={result.samples} win_rate={result.win_rate} avg_return={result.avg_return} max_drawdown={result.max_drawdown}")
    print(f"report={path}")
    for note in result.notes:
        print(f"note={note}")
    return 0


def run_backtest(config: dict[str, Any], period: str, factors: str = "default", top_n: int = 10) -> BacktestResult:
    store = Store(config)
    data = DataSourceClient(config)
    _, active_weights = store.active_weights()
    if factors != "default":
        # 当前 CLI 支持读取 active/default；指定版本的回滚/读取可通过 Store 扩展。
        notes = [f"指定 factors={factors}，当前实现使用 active 权重；TODO: 增加历史版本只读加载。"]
    else:
        notes = []
    weights = normalize_weights(active_weights, FACTOR_KEYS)
    start_year, end_year = _parse_period(period)
    holding_days = int(get_nested(config, "backtest.holding_days", 1))
    hit_threshold = float(get_nested(config, "thresholds.hit_return_pct", 2.0))
    all_returns: list[float] = []
    equity_curve: list[float] = []
    universe = stock_universe(config)
    for stock in universe:
        history = data.get_stock_history(stock["code"], limit=max(260 * (end_year - start_year + 1), 260), end_date=f"{end_year}1231")
        if not history.ok:
            notes.append(f"{stock['code']} 历史行情失败，跳过：{'; '.join(i.message for i in history.issues)}")
            continue
        df = history_frame(history.data)
        df = df[(df["date"].dt.year >= start_year) & (df["date"].dt.year <= end_year)].reset_index(drop=True)
        if len(df) < 80:
            notes.append(f"{stock['code']} 样本不足，跳过。")
            continue
        # 滚动月度评估，避免每天重算产生过密相关样本。
        for idx in range(70, len(df) - holding_days, 20):
            window = df.iloc[: idx + 1]
            technical = _technical(window)
            factor_scores = {
                "relative_strength": relative_strength_score(window),
                "capital_trend": 50.0,  # 历史资金流公开源缺失时中性处理，不补造。
                "event_catalyst": 50.0,  # 历史事件催化需公告/新闻归档，中性处理。
                "technical_pattern": technical_pattern_score(technical),
                "valuation_safety": 50.0,  # 历史估值分位需 Tushare/Wind，未配置时中性处理。
            }
            score = sum(factor_scores[key] * weights.get(key, 0.0) for key in FACTOR_KEYS)
            # 回测 top_n 需要横截面排序。这里在轻量模式下记录高分样本，生产可扩展为按日期全市场截面排序。
            if score < 55:
                continue
            start_date = window.iloc[-1]["date"].strftime("%Y-%m-%d")
            ret = return_after(df, start_date, holding_days=holding_days)
            if ret is not None:
                all_returns.append(ret)
                equity_curve.append((equity_curve[-1] if equity_curve else 0.0) + ret)
    if not all_returns:
        notes.append("无可用回测样本；请确认网络、数据源、period 或接入 Tushare/AkShare 历史数据。")
        return BacktestResult(period, top_n, 0, None, None, None, [], notes)
    wins = [value for value in all_returns if value >= hit_threshold]
    avg_return = sum(all_returns) / len(all_returns)
    return BacktestResult(
        period=period,
        top_n=top_n,
        samples=len(all_returns),
        win_rate=round(len(wins) / len(all_returns), 4),
        avg_return=round(avg_return, 4),
        max_drawdown=round(_max_drawdown(equity_curve), 4),
        returns=[round(value, 4) for value in all_returns],
        notes=notes
        + [
            "轻量回测仅使用可取得的历史价格因子；资金、事件、估值历史缺源时按中性处理。",
            "生产建议接入 Tushare Pro/Wind 后做按日横截面 TopN 回测和交易成本敏感性分析。",
        ],
    )


def _parse_period(period: str) -> tuple[int, int]:
    if "-" not in period:
        year = int(period)
        return year, year
    start, end = period.split("-", 1)
    return int(start), int(end)


def _technical(df) -> dict[str, Any]:
    close = float(df.iloc[-1]["close"])
    ma20 = float(df["close"].tail(20).mean()) if len(df) >= 20 else None
    ma60 = float(df["close"].tail(60).mean()) if len(df) >= 60 else None
    return {
        "close": close,
        "ma20": ma20,
        "ma60": ma60,
        "above_ma20": ma20 is not None and close >= ma20,
        "above_ma60": ma60 is not None and close >= ma60,
        "volume_expansion": bool(len(df) >= 6 and df["volume"].iloc[-1] > df["volume"].iloc[-6:-1].mean() * 1.5),
    }


def _max_drawdown(curve: list[float]) -> float:
    peak = -math.inf
    max_dd = 0.0
    for value in curve:
        peak = max(peak, value)
        max_dd = min(max_dd, value - peak)
    return max_dd


if __name__ == "__main__":
    raise SystemExit(main())
