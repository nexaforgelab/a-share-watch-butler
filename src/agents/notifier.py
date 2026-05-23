from __future__ import annotations

import smtplib
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

import requests

from src.agents.base import BaseAgent
from src.config import get_nested
from src.models import AgentResult, LayeredCard, RunContext
from src.render.markdown import render_markdown
from src.utils import env, stable_json


class Notifier(BaseAgent):
    name = "Notifier"

    def run(self, context: RunContext, **kwargs: Any) -> AgentResult:
        result = self.result()
        card: LayeredCard = kwargs["card"]
        markdown = render_markdown(card)
        receipts = []
        report_dir = Path(self.config.get("_root", ".")) / get_nested(self.config, "storage.report_dir", "data/reports")
        report_dir.mkdir(parents=True, exist_ok=True)
        md_path = report_dir / f"{context.run_id}.md"
        json_path = report_dir / f"{context.run_id}.json"
        md_path.write_text(markdown, encoding="utf-8")
        json_path.write_text(stable_json(card.to_dict()), encoding="utf-8")
        receipts.append({"channel": "web", "status": "ok", "path": str(md_path), "dry_run": context.dry_run})

        if not context.dry_run:
            receipts.extend(self._push_feishu_webhook(markdown))
            receipts.extend(self._push_feishu_websocket(markdown))
            receipts.extend(self._push_wecom(markdown))
            receipts.extend(self._push_personal_wechat(markdown))
            receipts.extend(self._push_email(card.title, markdown))
        else:
            receipts.append({"channel": "all_remote", "status": "skipped_dry_run"})

        result.objective = {"receipts": receipts, "markdown_path": str(md_path), "json_path": str(json_path)}
        result.ai_interpretation = {
            "summary": "推送完成；远程渠道失败不会影响本地 Web/Markdown 归档。",
            "label": "以上为 AI 解读",
        }
        for receipt in receipts:
            if receipt.get("status") not in {"ok", "skipped_disabled", "skipped_dry_run"}:
                result.add_issue(
                    field=f"push.{receipt.get('channel')}",
                    status="pending",
                    source=str(receipt.get("channel")),
                    message=str(receipt.get("message", "推送待确认")),
                )
        return result.finish()

    def _push_feishu_webhook(self, markdown: str) -> list[dict[str, Any]]:
        channel = get_nested(self.config, "push.channels.feishu_webhook", {})
        if not channel.get("enabled"):
            return [{"channel": "feishu_webhook", "status": "skipped_disabled"}]
        webhook = env(channel.get("webhook_env"))
        if not webhook:
            return [{"channel": "feishu_webhook", "status": "pending", "message": "缺少 FEISHU_WEBHOOK_URL"}]
        return [_post_json("feishu_webhook", webhook, {"msg_type": "text", "content": {"text": markdown[:18000]}})]

    def _push_feishu_websocket(self, markdown: str) -> list[dict[str, Any]]:
        channel = get_nested(self.config, "push.channels.feishu_websocket", {})
        if not channel.get("enabled"):
            return [{"channel": "feishu_websocket", "status": "skipped_disabled"}]
        app_id = env(channel.get("app_id_env"))
        app_secret = env(channel.get("app_secret_env"))
        if not app_id or not app_secret:
            return [{"channel": "feishu_websocket", "status": "pending", "message": "缺少飞书长连接 app_id/app_secret"}]
        try:
            import lark_oapi as lark  # type: ignore

            # 飞书 WebSocket 机器人通常用于接收事件；主动发消息仍需 OpenAPI chat_id/open_id。
            # TODO: 接入企业内部的 chat_id 映射服务后调用 im.v1.message.create。
            _ = lark.ws.Client(app_id, app_secret)
            return [
                {
                    "channel": "feishu_websocket",
                    "status": "pending",
                    "message": "已验证 SDK 与凭证形态；主动推送需配置 chat_id/open_id 映射，当前未发送。",
                    "alternatives": ["feishu_webhook", "Feishu OpenAPI im.v1.message.create"],
                }
            ]
        except Exception as exc:  # noqa: BLE001
            return [{"channel": "feishu_websocket", "status": "pending", "message": f"飞书 WebSocket 初始化失败：{exc}"}]

    def _push_wecom(self, markdown: str) -> list[dict[str, Any]]:
        channel = get_nested(self.config, "push.channels.wecom", {})
        if not channel.get("enabled"):
            return [{"channel": "wecom", "status": "skipped_disabled"}]
        webhook = env(channel.get("webhook_env"))
        if not webhook:
            return [{"channel": "wecom", "status": "pending", "message": "缺少 WECOM_WEBHOOK_URL"}]
        return [_post_json("wecom", webhook, {"msgtype": "markdown", "markdown": {"content": markdown[:4000]}})]

    def _push_personal_wechat(self, markdown: str) -> list[dict[str, Any]]:
        channel = get_nested(self.config, "push.channels.personal_wechat", {})
        if not channel.get("enabled"):
            return [{"channel": "personal_wechat", "status": "skipped_disabled"}]
        webhook = env(channel.get("webhook_env"))
        if not webhook:
            return [{"channel": "personal_wechat", "status": "pending", "message": "缺少 PERSONAL_WECHAT_WEBHOOK_URL"}]
        return [_post_json("personal_wechat", webhook, {"title": "A股 AI 盯盘管家", "content": markdown[:8000]})]

    def _push_email(self, title: str, markdown: str) -> list[dict[str, Any]]:
        channel = get_nested(self.config, "push.channels.email", {})
        if not channel.get("enabled"):
            return [{"channel": "email", "status": "skipped_disabled"}]
        host = env(channel.get("smtp_host_env"))
        username = env(channel.get("username_env"))
        password = env(channel.get("password_env"))
        to_addr = env(channel.get("to_env"))
        port = int(env(channel.get("smtp_port_env")) or 465)
        if not all([host, username, password, to_addr]):
            return [{"channel": "email", "status": "pending", "message": "SMTP 环境变量不完整"}]
        try:
            msg = MIMEText(markdown, "plain", "utf-8")
            msg["Subject"] = title
            msg["From"] = username
            msg["To"] = to_addr
            with smtplib.SMTP_SSL(host, port, timeout=15) as smtp:
                smtp.login(username, password)
                smtp.sendmail(username, [to_addr], msg.as_string())
            return [{"channel": "email", "status": "ok"}]
        except Exception as exc:  # noqa: BLE001
            return [{"channel": "email", "status": "pending", "message": f"邮件发送失败：{exc}"}]


def _post_json(channel: str, url: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
        return {"channel": channel, "status": "ok", "response": response.text[:500]}
    except Exception as exc:  # noqa: BLE001
        return {"channel": channel, "status": "pending", "message": str(exc)}
