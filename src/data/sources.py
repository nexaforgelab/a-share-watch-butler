from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
import requests

from src.config import get_nested
from src.models import DataQualityIssue
from src.utils import env


@dataclass
class SourceResult:
    ok: bool
    source: str
    data: Any = None
    issues: list[DataQualityIssue] = field(default_factory=list)

    @classmethod
    def failed(
        cls,
        source: str,
        field: str,
        message: str,
        alternatives: list[str] | None = None,
    ) -> "SourceResult":
        return cls(
            ok=False,
            source=source,
            data=None,
            issues=[
                DataQualityIssue(
                    field=field,
                    status="pending",
                    source=source,
                    message=message,
                    alternatives=alternatives or [],
                )
            ],
        )


class DataSourceClient:
    """数据源聚合器。

    真实源优先级：
    1. 东方财富 push2/push2his 公开行情接口：实时行情、K 线。
    2. AkShare：全球指数、行业资金、日历等增强数据。
    3. Tushare Pro：生产建议用于交易日历、北向资金、财报日历、估值分位。

    注意：公开网页接口字段可能变化；任何失败都返回 SourceResult.issues，不补造数据。
    """

    EASTMONEY_QUOTE_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
    EASTMONEY_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    EASTMONEY_STOCK_URL = "https://push2.eastmoney.com/api/qt/stock/get"
    TENCENT_QUOTE_URL = "https://qt.gtimg.cn/q="

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36"
            ),
            "Connection": "close",
        }
        self._quote_cache: dict[str, SourceResult] = {}
        self._history_cache: dict[str, SourceResult] = {}
        self.ak = None
        if get_nested(config, "data_sources.akshare.enabled", True):
            try:
                import akshare as ak  # type: ignore

                self.ak = ak
            except Exception:
                self.ak = None
        self.tushare = None
        token = env(get_nested(config, "data_sources.tushare.token_env"))
        if get_nested(config, "data_sources.tushare.enabled", False) and token:
            try:
                import tushare as ts  # type: ignore

                ts.set_token(token)
                self.tushare = ts.pro_api()
            except Exception:
                self.tushare = None

    def _eastmoney_timeout(self) -> float:
        return float(get_nested(self.config, "data_sources.eastmoney.timeout_seconds", 8))

    @staticmethod
    def secid(code: str) -> str:
        code = code.strip()
        if code.startswith(("6", "5", "9")):
            return f"1.{code}"
        return f"0.{code}"

    def _get_json(self, url: str, params: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        attempts = int(get_nested(self.config, "data_sources.eastmoney.retry_attempts", 1))
        last_error: Exception | None = None
        for index in range(max(1, attempts)):
            try:
                response = requests.get(url, params=params, headers=self.headers, timeout=timeout or self._eastmoney_timeout())
                response.raise_for_status()
                text = response.text.strip()
                if text.startswith("jQuery"):
                    text = text[text.find("(") + 1 : text.rfind(")")]
                return json.loads(text)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if index < attempts - 1:
                    time.sleep(0.4)
        if last_error:
            raise last_error
        raise RuntimeError("unknown http error")

    def is_trading_day(self, day: date | None = None) -> SourceResult:
        day = day or date.today()
        if self.tushare:
            try:
                df = self.tushare.trade_cal(exchange="SSE", start_date=day.strftime("%Y%m%d"), end_date=day.strftime("%Y%m%d"))
                if not df.empty:
                    return SourceResult(True, "tushare.trade_cal", {"date": day.isoformat(), "is_open": bool(int(df.iloc[0]["is_open"]))})
            except Exception as exc:  # noqa: BLE001
                return SourceResult.failed(
                    "tushare.trade_cal",
                    "trading_day",
                    f"Tushare 交易日历失败：{exc}",
                    ["AkShare tool_trade_date_hist_sina", "交易所交易日历公告"],
                )
        if day.weekday() >= 5:
            return SourceResult(True, "local_weekday_rule", {"date": day.isoformat(), "is_open": False, "note": "周末本地规则"})
        return SourceResult(
            True,
            "local_weekday_rule",
            {"date": day.isoformat(), "is_open": True, "note": "未接入节假日源，法定假日需确认"},
            [
                DataQualityIssue(
                    field="trading_day",
                    status="pending",
                    source="local_weekday_rule",
                    message="仅用工作日判断交易日，节假日/临时休市需确认。",
                    alternatives=["Tushare Pro trade_cal", "交易所官方交易日历"],
                )
            ],
        )

    def get_realtime_quotes(self, stocks: list[dict[str, str]] | list[str]) -> SourceResult:
        if not stocks:
            return SourceResult(True, "eastmoney.push2", [])
        normalized: list[dict[str, str]] = []
        for item in stocks:
            if isinstance(item, str):
                normalized.append({"code": item, "name": ""})
            else:
                normalized.append({"code": item.get("code", ""), "name": item.get("name", "")})
        cache_key = ",".join(sorted(item["code"] for item in normalized if item.get("code")))
        if cache_key in self._quote_cache:
            return self._quote_cache[cache_key]
        secids = ",".join(self.secid(item["code"]) for item in normalized if item.get("code"))
        params = {
            "fltt": "2",
            "invt": "2",
            "secids": secids,
            "fields": "f12,f14,f2,f3,f4,f5,f6,f8,f10,f62,f184,f15,f16,f17,f18,f20,f21,f23,f115,f152",
        }
        try:
            payload = self._get_json(self.EASTMONEY_QUOTE_URL, params)
            diff = payload.get("data", {}).get("diff", []) or []
            rows = []
            for row in diff:
                rows.append(
                    {
                        "code": str(row.get("f12", "")),
                        "name": row.get("f14") or next((x["name"] for x in normalized if x["code"] == str(row.get("f12", ""))), ""),
                        "price": _to_float(row.get("f2")),
                        "pct_change": _to_float(row.get("f3")),
                        "change": _to_float(row.get("f4")),
                        "volume": _to_float(row.get("f5")),
                        "amount": _to_float(row.get("f6")),
                        "turnover": _to_float(row.get("f8")),
                        "volume_ratio": _to_float(row.get("f10")),
                        "main_net_inflow": _to_float(row.get("f62")),
                        "main_net_inflow_pct": _to_float(row.get("f184")),
                        "high": _to_float(row.get("f15")),
                        "low": _to_float(row.get("f16")),
                        "open": _to_float(row.get("f17")),
                        "prev_close": _to_float(row.get("f18")),
                        "total_market_cap": _to_float(row.get("f20")),
                        "float_market_cap": _to_float(row.get("f21")),
                        "pb": _to_float(row.get("f23")),
                        "pe_ttm": _to_float(row.get("f115")),
                        "as_of": datetime.now().isoformat(timespec="seconds"),
                    }
                )
            if not rows:
                fallback = self._tencent_realtime_quotes(normalized, primary_message="东方财富实时行情返回空结果。")
                if fallback.ok:
                    self._quote_cache[cache_key] = fallback
                    return fallback
                return SourceResult.failed(
                    "eastmoney.push2",
                    "realtime_quotes",
                    f"东方财富实时行情返回空结果；腾讯财经兜底不可用：{'; '.join(i.message for i in fallback.issues)}",
                    ["腾讯财经行情接口", "AkShare stock_zh_a_spot_em"],
                )
            result = SourceResult(True, "eastmoney.push2", rows)
            self._quote_cache[cache_key] = result
            return result
        except Exception as exc:  # noqa: BLE001
            fallback = self._tencent_realtime_quotes(normalized, primary_message=f"东方财富实时行情失败：{exc}")
            if fallback.ok:
                self._quote_cache[cache_key] = fallback
                return fallback
            result = SourceResult.failed(
                "eastmoney.push2",
                "realtime_quotes",
                f"东方财富实时行情失败：{exc}；腾讯财经兜底不可用：{'; '.join(i.message for i in fallback.issues)}",
                ["腾讯财经行情接口", "AkShare stock_zh_a_spot_em"],
            )
            self._quote_cache[cache_key] = result
            return result

    def _tencent_realtime_quotes(self, normalized: list[dict[str, str]], primary_message: str) -> SourceResult:
        if not get_nested(self.config, "data_sources.tencent_finance.enabled", True):
            return SourceResult.failed(
                "tencent.qt",
                "realtime_quotes",
                "腾讯财经实时行情未启用。",
                ["AkShare stock_zh_a_spot_em", "Tushare realtime_quote"],
            )
        try:
            symbols = ",".join(_tencent_symbol(item["code"]) for item in normalized if item.get("code"))
            response = requests.get(
                self.TENCENT_QUOTE_URL + symbols,
                headers=self.headers,
                timeout=float(get_nested(self.config, "data_sources.tencent_finance.timeout_seconds", 8)),
            )
            response.raise_for_status()
            rows = []
            for line in response.text.strip().splitlines():
                if '="' not in line:
                    continue
                raw = line.split('="', 1)[1].rstrip('";')
                parts = raw.split("~")
                if len(parts) < 47 or not parts[2]:
                    continue
                combined = parts[35].split("/") if len(parts) > 35 else []
                amount = _to_float(combined[2]) if len(combined) >= 3 else None
                rows.append(
                    {
                        "code": parts[2],
                        "name": parts[1],
                        "price": _to_float(parts[3]),
                        "pct_change": _to_float(parts[32]),
                        "change": _to_float(parts[31]),
                        "volume": _to_float(parts[36] if len(parts) > 36 else parts[6]),
                        "amount": amount,
                        "turnover": _to_float(parts[38]),
                        "volume_ratio": None,
                        "main_net_inflow": None,
                        "main_net_inflow_pct": None,
                        "high": _to_float(parts[33]),
                        "low": _to_float(parts[34]),
                        "open": _to_float(parts[5]),
                        "prev_close": _to_float(parts[4]),
                        "total_market_cap": _to_float(parts[45]) * 1e8 if _to_float(parts[45]) is not None else None,
                        "float_market_cap": _to_float(parts[44]) * 1e8 if _to_float(parts[44]) is not None else None,
                        "pb": _to_float(parts[46]),
                        "pe_ttm": _to_float(parts[39]),
                        "as_of": _parse_tencent_time(parts[30]),
                    }
                )
            if not rows:
                return SourceResult.failed(
                    "tencent.qt",
                    "realtime_quotes",
                    "腾讯财经实时行情返回空结果。",
                    ["AkShare stock_zh_a_spot_em", "Tushare realtime_quote"],
                )
            issues = [
                DataQualityIssue(
                    field="realtime_quotes.primary",
                    status="pending",
                    source="eastmoney.push2",
                    message=f"{primary_message} 已使用腾讯财经实时行情兜底。",
                    alternatives=["恢复东方财富 push2", "AkShare stock_zh_a_spot_em"],
                ),
                DataQualityIssue(
                    field="main_net_inflow",
                    status="pending",
                    source="tencent.qt",
                    message="腾讯实时行情不提供主力净流入字段，资金项待确认。",
                    alternatives=["东方财富 push2 f62/f184", "Tushare moneyflow"],
                ),
            ]
            return SourceResult(True, "tencent.qt", rows, issues)
        except Exception as exc:  # noqa: BLE001
            return SourceResult.failed(
                "tencent.qt",
                "realtime_quotes",
                f"腾讯财经实时行情失败：{exc}",
                ["AkShare stock_zh_a_spot_em", "Tushare realtime_quote"],
            )

    def get_stock_history(self, code: str, limit: int = 120, end_date: str | None = None) -> SourceResult:
        cache_key = f"{code}:{limit}:{end_date or 'latest'}"
        if cache_key in self._history_cache:
            return self._history_cache[cache_key]
        if get_nested(self.config, "data_sources.tencent_finance.prefer_for_history", True):
            tencent_first = self._tencent_stock_history(code, limit=limit, end_date=end_date)
            if tencent_first.ok:
                self._history_cache[cache_key] = tencent_first
                return tencent_first
        params = {
            "secid": self.secid(code),
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": "101",
            "fqt": "1",
            "end": end_date or "20500101",
            "lmt": str(limit),
        }
        try:
            payload = self._get_json(self.EASTMONEY_KLINE_URL, params)
            klines = payload.get("data", {}).get("klines", []) or []
            rows = []
            for line in klines:
                parts = line.split(",")
                if len(parts) < 11:
                    continue
                rows.append(
                    {
                        "date": parts[0],
                        "open": _to_float(parts[1]),
                        "close": _to_float(parts[2]),
                        "high": _to_float(parts[3]),
                        "low": _to_float(parts[4]),
                        "volume": _to_float(parts[5]),
                        "amount": _to_float(parts[6]),
                        "amplitude": _to_float(parts[7]),
                        "pct_change": _to_float(parts[8]),
                        "change": _to_float(parts[9]),
                        "turnover": _to_float(parts[10]),
                    }
                )
            if not rows:
                return SourceResult.failed(
                    "eastmoney.push2his",
                    f"history.{code}",
                    "东方财富 K 线返回空结果。",
                    ["AkShare stock_zh_a_hist", "Tushare daily"],
                )
            result = SourceResult(True, "eastmoney.push2his", rows)
            self._history_cache[cache_key] = result
            return result
        except Exception as exc:  # noqa: BLE001
            tencent = self._tencent_stock_history(code, limit=limit, end_date=end_date)
            if tencent.ok:
                tencent.issues.append(
                    DataQualityIssue(
                        field=f"history.{code}.primary",
                        status="pending",
                        source="eastmoney.push2his",
                        message=f"东方财富 K 线失败，已用腾讯财经 fqkline 兜底：{exc}",
                        alternatives=["Tushare daily", "AkShare stock_zh_a_hist"],
                    )
                )
                self._history_cache[cache_key] = tencent
                return tencent
            yahoo = self._yahoo_stock_history(code, limit=limit, end_date=end_date)
            if yahoo.ok:
                yahoo.issues.append(
                    DataQualityIssue(
                        field=f"history.{code}.primary",
                        status="pending",
                        source="eastmoney.push2his",
                        message=f"东方财富 K 线失败，已用 Yahoo Finance 兜底：{exc}",
                        alternatives=["Tushare daily", "AkShare stock_zh_a_hist"],
                    )
                )
                self._history_cache[cache_key] = yahoo
                return yahoo
            fallback_message = "AkShare 历史兜底未启用。"
            if get_nested(self.config, "data_sources.akshare.history_fallback_enabled", False):
                fallback = self._akshare_stock_history(code, limit=limit, end_date=end_date)
                if fallback.ok:
                    fallback.issues.append(
                        DataQualityIssue(
                            field=f"history.{code}.primary",
                            status="pending",
                            source="eastmoney.push2his",
                            message=f"东方财富 K 线失败，已用 AkShare 兜底：{exc}",
                            alternatives=["Tushare daily", "东方财富 push2his 调小 lmt"],
                        )
                    )
                    self._history_cache[cache_key] = fallback
                    return fallback
                fallback_message = "AkShare 兜底也不可用：" + "; ".join(i.message for i in fallback.issues)
            result = SourceResult.failed(
                "eastmoney.push2his",
                f"history.{code}",
                f"东方财富 K 线失败：{exc}；腾讯财经兜底不可用：{'; '.join(i.message for i in tencent.issues)}；Yahoo Finance 兜底不可用：{'; '.join(i.message for i in yahoo.issues)}；{fallback_message}",
                ["腾讯财经 fqkline", "Yahoo Finance chart", "AkShare stock_zh_a_hist", "Tushare daily"],
            )
            self._history_cache[cache_key] = result
            return result

    def _tencent_stock_history(self, code: str, limit: int, end_date: str | None) -> SourceResult:
        if not get_nested(self.config, "data_sources.tencent_finance.enabled", True):
            return SourceResult.failed(
                "tencent.fqkline",
                f"history.{code}",
                "腾讯财经历史 K 线未启用。",
                ["Tushare daily", "AkShare stock_zh_a_hist"],
            )
        try:
            prefix = "sh" if code.startswith(("6", "5", "9")) else "sz"
            symbol = f"{prefix}{code}"
            if end_date:
                end = datetime.strptime(end_date, "%Y%m%d").date()
                start = end - timedelta(days=max(limit * 3, 260))
                param = f"{symbol},day,{start.isoformat()},{end.isoformat()},{limit},qfq"
            else:
                param = f"{symbol},day,,,{limit},qfq"
            response = requests.get(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                params={"param": param},
                headers=self.headers,
                timeout=float(get_nested(self.config, "data_sources.tencent_finance.timeout_seconds", 8)),
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") != 0:
                return SourceResult.failed(
                    "tencent.fqkline",
                    f"history.{code}",
                    f"腾讯财经返回错误：{payload.get('msg')}",
                    ["Tushare daily", "AkShare stock_zh_a_hist"],
                )
            block = (payload.get("data") or {}).get(symbol) or {}
            rows_raw = block.get("qfqday") or block.get("day") or []
            rows = []
            prev_close: float | None = None
            for item in rows_raw[-limit:]:
                if len(item) < 6:
                    continue
                close = _to_float(item[2])
                if close is None:
                    continue
                pct_change = (close / prev_close - 1) * 100 if prev_close else None
                rows.append(
                    {
                        "date": str(item[0]),
                        "open": _to_float(item[1]),
                        "close": close,
                        "high": _to_float(item[3]),
                        "low": _to_float(item[4]),
                        "volume": _to_float(item[5]),
                        "amount": None,
                        "amplitude": None,
                        "pct_change": pct_change,
                        "change": close - prev_close if prev_close is not None else None,
                        "turnover": None,
                    }
                )
                prev_close = close
            if not rows:
                return SourceResult.failed(
                    "tencent.fqkline",
                    f"history.{code}",
                    "腾讯财经历史 K 线返回空结果。",
                    ["Tushare daily", "AkShare stock_zh_a_hist"],
                )
            return SourceResult(True, "tencent.fqkline", rows)
        except Exception as exc:  # noqa: BLE001
            return SourceResult.failed(
                "tencent.fqkline",
                f"history.{code}",
                f"腾讯财经历史 K 线失败：{exc}",
                ["Tushare daily", "AkShare stock_zh_a_hist"],
            )

    def _yahoo_stock_history(self, code: str, limit: int, end_date: str | None) -> SourceResult:
        if not get_nested(self.config, "data_sources.yahoo_finance.enabled", True):
            return SourceResult.failed(
                "yahoo_finance.chart",
                f"history.{code}",
                "Yahoo Finance 兜底未启用。",
                ["Tushare daily", "AkShare stock_zh_a_hist"],
            )
        try:
            if end_date:
                end = datetime.strptime(end_date, "%Y%m%d")
            else:
                end = datetime.now()
            start = end - timedelta(days=max(limit * 3, 260))
            symbol = f"{code}.SS" if code.startswith(("6", "5", "9")) else f"{code}.SZ"
            params = {
                "period1": int(start.timestamp()),
                "period2": int((end + timedelta(days=1)).timestamp()),
                "interval": "1d",
                "events": "history",
            }
            response = None
            last_exc: Exception | None = None
            for host in ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]:
                try:
                    response = requests.get(
                        f"https://{host}/v8/finance/chart/{symbol}",
                        params=params,
                        headers={"User-Agent": self.headers["User-Agent"]},
                        timeout=float(get_nested(self.config, "data_sources.yahoo_finance.timeout_seconds", 8)),
                    )
                    response.raise_for_status()
                    break
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    response = None
                    time.sleep(0.3)
            if response is None:
                raise last_exc or RuntimeError("Yahoo Finance request failed")
            payload = response.json()
            error = payload.get("chart", {}).get("error")
            if error:
                return SourceResult.failed(
                    "yahoo_finance.chart",
                    f"history.{code}",
                    f"Yahoo Finance 返回错误：{error}",
                    ["Tushare daily", "AkShare stock_zh_a_hist"],
                )
            result = (payload.get("chart", {}).get("result") or [None])[0]
            if not result:
                return SourceResult.failed(
                    "yahoo_finance.chart",
                    f"history.{code}",
                    "Yahoo Finance 返回空结果。",
                    ["Tushare daily", "AkShare stock_zh_a_hist"],
                )
            timestamps = result.get("timestamp") or []
            quote = (result.get("indicators", {}).get("quote") or [{}])[0]
            rows = []
            prev_close: float | None = None
            for idx, ts in enumerate(timestamps):
                close = _list_float(quote.get("close"), idx)
                if close is None:
                    continue
                pct_change = None
                if prev_close and prev_close > 0:
                    pct_change = (close / prev_close - 1) * 100
                rows.append(
                    {
                        "date": datetime.fromtimestamp(ts).date().isoformat(),
                        "open": _list_float(quote.get("open"), idx),
                        "close": close,
                        "high": _list_float(quote.get("high"), idx),
                        "low": _list_float(quote.get("low"), idx),
                        "volume": _list_float(quote.get("volume"), idx),
                        "amount": None,
                        "amplitude": None,
                        "pct_change": pct_change,
                        "change": close - prev_close if prev_close is not None else None,
                        "turnover": None,
                    }
                )
                prev_close = close
            rows = rows[-limit:]
            if not rows:
                return SourceResult.failed(
                    "yahoo_finance.chart",
                    f"history.{code}",
                    "Yahoo Finance 无可用 K 线行。",
                    ["Tushare daily", "AkShare stock_zh_a_hist"],
                )
            return SourceResult(True, "yahoo_finance.chart", rows)
        except Exception as exc:  # noqa: BLE001
            return SourceResult.failed(
                "yahoo_finance.chart",
                f"history.{code}",
                f"Yahoo Finance 历史行情失败：{exc}",
                ["Tushare daily", "AkShare stock_zh_a_hist"],
            )

    def _akshare_stock_history(self, code: str, limit: int, end_date: str | None) -> SourceResult:
        if not self.ak:
            return SourceResult.failed(
                "akshare.stock_zh_a_hist",
                f"history.{code}",
                "AkShare 未安装或未启用，无法兜底历史行情。",
                ["Tushare daily", "东方财富 push2his 调小 lmt"],
            )
        try:
            if end_date:
                end = datetime.strptime(end_date, "%Y%m%d").date()
            else:
                end = date.today()
            start = end - timedelta(days=max(limit * 3, 260))
            df = self.ak.stock_zh_a_hist(
                symbol=code,
                period="daily",
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
                adjust="qfq",
            )
            rows = []
            for _, row in df.tail(limit).iterrows():
                rows.append(
                    {
                        "date": str(row.get("日期", ""))[:10],
                        "open": _to_float(row.get("开盘")),
                        "close": _to_float(row.get("收盘")),
                        "high": _to_float(row.get("最高")),
                        "low": _to_float(row.get("最低")),
                        "volume": _to_float(row.get("成交量")),
                        "amount": _to_float(row.get("成交额")),
                        "amplitude": _to_float(row.get("振幅")),
                        "pct_change": _to_float(row.get("涨跌幅")),
                        "change": _to_float(row.get("涨跌额")),
                        "turnover": _to_float(row.get("换手率")),
                    }
                )
            if not rows:
                return SourceResult.failed(
                    "akshare.stock_zh_a_hist",
                    f"history.{code}",
                    "AkShare 历史行情返回空结果。",
                    ["Tushare daily", "东方财富 push2his 调小 lmt"],
                )
            return SourceResult(True, "akshare.stock_zh_a_hist", rows)
        except Exception as exc:  # noqa: BLE001
            return SourceResult.failed(
                "akshare.stock_zh_a_hist",
                f"history.{code}",
                f"AkShare 历史行情失败：{exc}",
                ["Tushare daily", "东方财富 push2his 调小 lmt"],
            )

    def get_global_market_snapshot(self) -> SourceResult:
        if not self.ak or not get_nested(self.config, "data_sources.akshare.slow_enhancements_enabled", False):
            return SourceResult.failed(
                "akshare",
                "global_market",
                "AkShare 慢速宏观增强源未启用或不可用，隔夜美股/A50/汇率/商品待确认。",
                ["Tushare Pro 国际指数", "Wind/同花顺 iFinD/交易所官方行情"],
            )
        data: dict[str, Any] = {"items": [], "as_of": datetime.now().isoformat(timespec="seconds")}
        issues: list[DataQualityIssue] = []
        try:
            # AkShare 公开接口，字段会随上游网页变化；失败时仅标注，不补数。
            global_df = self.ak.stock_us_spot_em()
            for keyword, label in [("道琼斯", "道指"), ("纳斯达克", "纳指"), ("标普", "标普500")]:
                matched = _find_row(global_df, keyword)
                if matched:
                    data["items"].append({"name": label, **matched})
        except Exception as exc:  # noqa: BLE001
            issues.append(
                DataQualityIssue(
                    field="overnight_us",
                    status="pending",
                    source="akshare.stock_us_spot_em",
                    message=f"美股隔夜行情失败：{exc}",
                    alternatives=["Investing 指数接口", "Tushare Pro 国际指数"],
                )
            )
        try:
            fx_df = self.ak.currency_boc_sina()
            matched = _find_row(fx_df, "美元")
            if matched:
                data["items"].append({"name": "美元兑人民币", **matched})
        except Exception as exc:  # noqa: BLE001
            issues.append(
                DataQualityIssue(
                    field="fx",
                    status="pending",
                    source="akshare.currency_boc_sina",
                    message=f"汇率数据失败：{exc}",
                    alternatives=["中国外汇交易中心", "Tushare fx_daily"],
                )
            )
        try:
            futures_df = self.ak.futures_global_em()
            for keyword, label in [("富时中国A50", "A50期货"), ("COMEX黄金", "黄金"), ("布伦特", "布伦特原油")]:
                matched = _find_row(futures_df, keyword)
                if matched:
                    data["items"].append({"name": label, **matched})
        except Exception as exc:  # noqa: BLE001
            issues.append(
                DataQualityIssue(
                    field="futures",
                    status="pending",
                    source="akshare.futures_global_em",
                    message=f"全球期货数据失败：{exc}",
                    alternatives=["新加坡交易所 A50", "交易所/报价商官方接口"],
                )
            )
        return SourceResult(bool(data["items"]), "akshare.global", data, issues)

    def get_sector_fund_flow(self, industries: list[str]) -> SourceResult:
        if not self.ak or not get_nested(self.config, "data_sources.akshare.slow_enhancements_enabled", False):
            return SourceResult.failed(
                "akshare",
                "sector_fund_flow",
                "AkShare 慢速行业资金增强源未启用或不可用，行业资金流向待确认。",
                ["东方财富板块资金流 API", "Tushare moneyflow_ind_dc"],
            )
        try:
            frames: list[pd.DataFrame] = []
            # AkShare 文档方向：stock_sector_fund_flow_rank(indicator='今日')
            for indicator in ["今日"]:
                df = self.ak.stock_sector_fund_flow_rank(indicator=indicator, sector_type="行业资金流")
                frames.append(df)
            df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            rows = []
            for industry in industries:
                matched = _find_row(df, industry)
                if matched:
                    rows.append({"industry": industry, **matched})
                else:
                    rows.append({"industry": industry, "status": "待确认", "note": "行业资金未匹配到"})
            return SourceResult(True, "akshare.stock_sector_fund_flow_rank", rows)
        except Exception as exc:  # noqa: BLE001
            return SourceResult.failed(
                "akshare.stock_sector_fund_flow_rank",
                "sector_fund_flow",
                f"行业资金接口失败：{exc}",
                ["东方财富板块资金流 API", "Tushare moneyflow_ind_dc"],
            )

    def get_event_calendar(self, industries: list[str], days: int = 10) -> SourceResult:
        issues: list[DataQualityIssue] = []
        events: list[dict[str, Any]] = []
        if self.ak and get_nested(self.config, "data_sources.akshare.slow_enhancements_enabled", False):
            try:
                # TODO: 不同 AkShare 版本财报日历函数名可能变化。
                # 替代方案：Tushare disclosure_date；巨潮资讯公告检索。
                if hasattr(self.ak, "stock_report_disclosure"):
                    df = self.ak.stock_report_disclosure(market="沪深京", period="2025年报")
                    for _, row in df.head(30).iterrows():
                        events.append({"type": "财报披露", "raw": _compact_row(row.to_dict())})
                else:
                    issues.append(
                        DataQualityIssue(
                            field="earnings_calendar",
                            status="pending",
                            source="akshare",
                            message="当前 AkShare 未发现 stock_report_disclosure，财报日历待确认。",
                            alternatives=["Tushare disclosure_date", "巨潮资讯公告检索"],
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                issues.append(
                    DataQualityIssue(
                        field="earnings_calendar",
                        status="pending",
                        source="akshare.stock_report_disclosure",
                        message=f"财报日历失败：{exc}",
                        alternatives=["Tushare disclosure_date", "巨潮资讯公告检索"],
                    )
                )
        else:
            issues.append(
                DataQualityIssue(
                    field="event_calendar",
                    status="pending",
                    source="akshare",
                    message="AkShare 慢速事件日历增强源未启用或不可用，事件日历待确认。",
                    alternatives=["Tushare disclosure_date", "巨潮资讯公告检索"],
                )
            )
        horizon = (date.today() + timedelta(days=days)).isoformat()
        return SourceResult(bool(events), "calendar_sources", {"events": events, "horizon": horizon, "industries": industries}, issues)


def _to_float(value: Any) -> float | None:
    if value in (None, "-", "--", ""):
        return None
    try:
        return float(value)
    except Exception:
        return None


def _tencent_symbol(code: str) -> str:
    return f"sh{code}" if code.startswith(("6", "5", "9")) else f"sz{code}"


def _parse_tencent_time(value: str) -> str:
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S").isoformat(timespec="seconds")
    except Exception:
        return datetime.now().isoformat(timespec="seconds")


def _list_float(values: Any, idx: int) -> float | None:
    try:
        if values is None or idx >= len(values):
            return None
        return _to_float(values[idx])
    except Exception:
        return None


def _compact_row(row: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key, value in row.items():
        if pd.isna(value):
            continue
        if isinstance(value, (pd.Timestamp, datetime)):
            compact[str(key)] = value.isoformat()
        else:
            compact[str(key)] = value.item() if hasattr(value, "item") else value
    return compact


def _find_row(df: pd.DataFrame, keyword: str) -> dict[str, Any] | None:
    if df is None or df.empty:
        return None
    text_cols = [col for col in df.columns if df[col].dtype == object]
    for _, row in df.iterrows():
        row_text = " ".join(str(row.get(col, "")) for col in text_cols)
        if keyword in row_text:
            return _compact_row(row.to_dict())
    return None
