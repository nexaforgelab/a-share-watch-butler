from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = ROOT / "config.yaml"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    with config_path.open("r", encoding="utf-8") as fh:
        config = yaml.safe_load(fh) or {}
    config["_config_path"] = str(config_path)
    config["_root"] = str(ROOT)
    return config


def get_nested(config: dict[str, Any], path: str, default: Any = None) -> Any:
    current: Any = config
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def ensure_dirs(config: dict[str, Any]) -> None:
    root = Path(config.get("_root", ROOT))
    for dotted in ("storage.archive_dir", "storage.report_dir"):
        raw = get_nested(config, dotted)
        if raw:
            (root / raw).mkdir(parents=True, exist_ok=True)
    sqlite_path = get_nested(config, "storage.sqlite_path")
    if sqlite_path:
        (root / sqlite_path).parent.mkdir(parents=True, exist_ok=True)


def stock_universe(config: dict[str, Any]) -> list[dict[str, str]]:
    return list(get_nested(config, "market.candidate_universe", []) or [])


def watch_pool(config: dict[str, Any]) -> list[dict[str, str]]:
    pool = list(get_nested(config, "market.watch_pool", []) or [])
    max_size = int(get_nested(config, "thresholds.max_watch_pool_size", 10))
    return pool[:max_size]
