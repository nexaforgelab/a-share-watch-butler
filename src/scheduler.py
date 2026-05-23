from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from typing import Any

from src.config import get_nested, load_config
from src.orchestrator import Orchestrator
from src.models import RunContext
from src.tasks import TASK_TEMPLATES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A股 AI 盯盘管家调度入口")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--task", choices=["premarket", "intraday", "postmarket", "weekend", "query"], default="premarket")
    parser.add_argument("--once", action="store_true", help="只运行一次")
    parser.add_argument("--dry-run", action="store_true", help="只生成卡片和本地报告，不推送远程渠道")
    parser.add_argument("--serve-scheduler", action="store_true", help="启动常驻调度器")
    parser.add_argument("--query", choices=["stock"], help="会话查询类型")
    parser.add_argument("--stock", help="单股查询代码，如 600519")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    task = "query" if args.query else args.task
    orchestrator = Orchestrator(config)
    if args.once or task == "query":
        context = RunContext(task=task, config=config, dry_run=args.dry_run, query=args.query, stock=args.stock)
        report = orchestrator.run(context)
        _print_summary(report)
        return 0
    if args.serve_scheduler:
        return serve_scheduler(config)
    parser.print_help()
    return 2


def serve_scheduler(config: dict[str, Any]) -> int:
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
    except Exception as exc:  # noqa: BLE001
        print(f"APScheduler 未安装，无法启动常驻调度：{exc}", file=sys.stderr)
        print("可改用系统 cron，示例见 SKILL.md。", file=sys.stderr)
        return 1

    timezone = config.get("timezone", "Asia/Shanghai")
    scheduler = BackgroundScheduler(timezone=timezone)
    orchestrator = Orchestrator(config)
    for task, meta in (get_nested(config, "scheduler.tasks", {}) or {}).items():
        if not meta.get("enabled"):
            continue
        cron = meta.get("cron")
        if not cron:
            continue
        scheduler.add_job(
            _run_scheduled,
            trigger=CronTrigger.from_crontab(cron, timezone=timezone),
            args=[orchestrator, config, task],
            id=f"a_share_watch_butler_{task}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        print(f"已注册 {task} {TASK_TEMPLATES.get(task, {}).get('name', '')}: {cron}")
    scheduler.start()
    print(f"A股 AI 盯盘管家调度器已启动，timezone={timezone}。Ctrl+C 退出。")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        scheduler.shutdown()
        return 0


def _run_scheduled(orchestrator: Orchestrator, config: dict[str, Any], task: str) -> None:
    context = RunContext(task=task, config=config, dry_run=False, as_of=datetime.now())
    report = orchestrator.run(context)
    _print_summary(report)


def _print_summary(report: dict[str, Any]) -> None:
    notifier = report.get("notifier", {}).get("objective", {})
    md_path = notifier.get("markdown_path")
    print(f"run_id={report.get('run_id')} task={report.get('task')} dry_run={report.get('dry_run')}")
    if md_path:
        print(f"markdown={md_path}")
    for receipt in notifier.get("receipts", []):
        print(f"push[{receipt.get('channel')}]={receipt.get('status')} {receipt.get('path', receipt.get('message', ''))}")


if __name__ == "__main__":
    raise SystemExit(main())
