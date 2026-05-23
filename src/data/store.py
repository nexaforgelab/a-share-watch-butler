from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

from src.config import get_nested
from src.utils import normalize_weights, stable_json


FACTOR_KEYS = [
    "relative_strength",
    "capital_trend",
    "event_catalyst",
    "technical_pattern",
    "valuation_safety",
]


class Store:
    def __init__(self, config: dict[str, Any]):
        root = Path(config.get("_root", Path.cwd()))
        self.path = root / get_nested(config, "storage.sqlite_path", "data/watch_butler.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.config = config
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS candidate_predictions (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  run_id TEXT NOT NULL,
                  trade_date TEXT NOT NULL,
                  code TEXT NOT NULL,
                  name TEXT,
                  rank INTEGER,
                  score REAL,
                  factors_json TEXT NOT NULL,
                  objective_json TEXT NOT NULL,
                  ai_interpretation_json TEXT NOT NULL,
                  created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_candidate_predictions_date
                  ON candidate_predictions(trade_date, run_id);

                CREATE TABLE IF NOT EXISTS anomaly_records (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  run_id TEXT NOT NULL,
                  trade_date TEXT NOT NULL,
                  code TEXT NOT NULL,
                  name TEXT,
                  triggers_json TEXT NOT NULL,
                  attribution_json TEXT NOT NULL,
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hit_rate_records (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  run_id TEXT NOT NULL,
                  trade_date TEXT NOT NULL,
                  source_run_id TEXT,
                  top_n INTEGER,
                  hits INTEGER,
                  hit_rate REAL,
                  avg_return REAL,
                  return_distribution_json TEXT NOT NULL,
                  factor_effectiveness_json TEXT NOT NULL,
                  bias_attribution_json TEXT NOT NULL,
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS factor_weight_versions (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  version TEXT NOT NULL UNIQUE,
                  weights_json TEXT NOT NULL,
                  reason TEXT NOT NULL,
                  backtest_summary_json TEXT NOT NULL,
                  parent_version TEXT,
                  active INTEGER NOT NULL DEFAULT 0,
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS weekly_archives (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  run_id TEXT NOT NULL,
                  week_start TEXT NOT NULL,
                  watch_pool_json TEXT NOT NULL,
                  event_calendar_json TEXT NOT NULL,
                  report_path TEXT,
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_reports (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  run_id TEXT NOT NULL UNIQUE,
                  task TEXT NOT NULL,
                  status TEXT NOT NULL,
                  report_json TEXT NOT NULL,
                  report_path TEXT,
                  created_at TEXT NOT NULL
                );
                """
            )
        self.ensure_initial_weights()

    def ensure_initial_weights(self) -> None:
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM factor_weight_versions").fetchone()["n"]
            if count:
                return
            raw = get_nested(self.config, "factor_weights", {})
            weights = normalize_weights(raw, FACTOR_KEYS)
            conn.execute(
                """
                INSERT INTO factor_weight_versions
                (version, weights_json, reason, backtest_summary_json, parent_version, active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "v1_initial",
                    stable_json(weights),
                    "配置文件初始权重",
                    "{}",
                    None,
                    1,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def active_weights(self) -> tuple[str, dict[str, float]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT version, weights_json FROM factor_weight_versions WHERE active = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                raw = get_nested(self.config, "factor_weights", {})
                return "runtime_default", normalize_weights(raw, FACTOR_KEYS)
            return row["version"], json.loads(row["weights_json"])

    def create_weight_version(
        self,
        weights: dict[str, float],
        reason: str,
        parent_version: str | None,
        backtest_summary: dict[str, Any] | None = None,
        activate: bool = True,
    ) -> str:
        version = f"v{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        with self.connect() as conn:
            if activate:
                conn.execute("UPDATE factor_weight_versions SET active = 0")
            conn.execute(
                """
                INSERT INTO factor_weight_versions
                (version, weights_json, reason, backtest_summary_json, parent_version, active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version,
                    stable_json(weights),
                    reason,
                    stable_json(backtest_summary or {}),
                    parent_version,
                    1 if activate else 0,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
        return version

    def rollback_weights(self, version: str) -> None:
        with self.connect() as conn:
            row = conn.execute("SELECT version FROM factor_weight_versions WHERE version = ?", (version,)).fetchone()
            if not row:
                raise ValueError(f"weight version not found: {version}")
            conn.execute("UPDATE factor_weight_versions SET active = 0")
            conn.execute("UPDATE factor_weight_versions SET active = 1 WHERE version = ?", (version,))

    def save_predictions(self, run_id: str, trade_date: str, candidates: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            for item in candidates:
                conn.execute(
                    """
                    INSERT INTO candidate_predictions
                    (run_id, trade_date, code, name, rank, score, factors_json, objective_json,
                     ai_interpretation_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        trade_date,
                        item.get("code"),
                        item.get("name"),
                        item.get("rank"),
                        item.get("score"),
                        stable_json(item.get("factors", {})),
                        stable_json(item.get("objective", {})),
                        stable_json(item.get("ai_interpretation", {})),
                        datetime.now().isoformat(timespec="seconds"),
                    ),
                )

    def latest_predictions(self, before_or_on: str | None = None, limit: int = 10) -> tuple[str | None, str | None, list[dict[str, Any]]]:
        with self.connect() as conn:
            if before_or_on:
                run_row = conn.execute(
                    """
                    SELECT run_id, trade_date FROM candidate_predictions
                    WHERE trade_date <= ?
                    GROUP BY run_id, trade_date
                    ORDER BY trade_date DESC, run_id DESC
                    LIMIT 1
                    """,
                    (before_or_on,),
                ).fetchone()
            else:
                run_row = conn.execute(
                    """
                    SELECT run_id, trade_date FROM candidate_predictions
                    GROUP BY run_id, trade_date
                    ORDER BY trade_date DESC, run_id DESC
                    LIMIT 1
                    """
                ).fetchone()
            if not run_row:
                return None, None, []
            rows = conn.execute(
                """
                SELECT * FROM candidate_predictions
                WHERE run_id = ?
                ORDER BY rank ASC
                LIMIT ?
                """,
                (run_row["run_id"], limit),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            items.append(
                {
                    "code": row["code"],
                    "name": row["name"],
                    "rank": row["rank"],
                    "score": row["score"],
                    "factors": json.loads(row["factors_json"]),
                    "objective": json.loads(row["objective_json"]),
                    "ai_interpretation": json.loads(row["ai_interpretation_json"]),
                }
            )
        return run_row["run_id"], run_row["trade_date"], items

    def save_anomalies(self, run_id: str, trade_date: str, anomalies: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            for item in anomalies:
                conn.execute(
                    """
                    INSERT INTO anomaly_records
                    (run_id, trade_date, code, name, triggers_json, attribution_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        trade_date,
                        item.get("code"),
                        item.get("name"),
                        stable_json(item.get("triggers", [])),
                        stable_json(item.get("attribution", {})),
                        datetime.now().isoformat(timespec="seconds"),
                    ),
                )

    def save_hit_rate(self, run_id: str, record: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO hit_rate_records
                (run_id, trade_date, source_run_id, top_n, hits, hit_rate, avg_return,
                 return_distribution_json, factor_effectiveness_json, bias_attribution_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    record.get("trade_date"),
                    record.get("source_run_id"),
                    record.get("top_n"),
                    record.get("hits"),
                    record.get("hit_rate"),
                    record.get("avg_return"),
                    stable_json(record.get("return_distribution", [])),
                    stable_json(record.get("factor_effectiveness", {})),
                    stable_json(record.get("bias_attribution", {})),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def recent_factor_effectiveness(self, lookback_days: int) -> list[dict[str, Any]]:
        cutoff = date.today().toordinal() - lookback_days
        rows_out: list[dict[str, Any]] = []
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hit_rate_records ORDER BY trade_date DESC, id DESC LIMIT 200"
            ).fetchall()
        for row in rows:
            try:
                if date.fromisoformat(row["trade_date"]).toordinal() < cutoff:
                    continue
            except Exception:
                pass
            rows_out.append(
                {
                    "trade_date": row["trade_date"],
                    "hit_rate": row["hit_rate"],
                    "factor_effectiveness": json.loads(row["factor_effectiveness_json"]),
                }
            )
        return rows_out

    def save_weekly_archive(
        self,
        run_id: str,
        week_start: str,
        watch_pool: list[dict[str, Any]],
        event_calendar: dict[str, Any],
        report_path: str | None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO weekly_archives
                (run_id, week_start, watch_pool_json, event_calendar_json, report_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    week_start,
                    stable_json(watch_pool),
                    stable_json(event_calendar),
                    report_path,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def save_run_report(self, run_id: str, task: str, status: str, report: dict[str, Any], report_path: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO run_reports
                (run_id, task, status, report_json, report_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task,
                    status,
                    stable_json(report),
                    report_path,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
