from __future__ import annotations

import json
from typing import Any

import requests

from src.config import get_nested
from src.utils import env


class LLMClient:
    """OpenAI-compatible LLM 客户端。

    LLM 只做归因和文字解读；数值计算必须在纯代码里完成。
    """

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.enabled = bool(get_nested(config, "llm.enabled", False))
        self.base_url = str(get_nested(config, "llm.base_url", "https://api.openai.com/v1")).rstrip("/")
        self.model = str(get_nested(config, "llm.model", "gpt-4.1-mini"))
        self.api_key = env(get_nested(config, "llm.api_key_env", "OPENAI_API_KEY"))
        self.timeout = int(get_nested(config, "llm.timeout_seconds", 45))
        self.temperature = float(get_nested(config, "llm.temperature", 0.2))

    def available(self) -> bool:
        return self.enabled and bool(self.api_key)

    def interpret(self, system: str, user_payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
        if not self.available():
            out = dict(fallback)
            out["llm_status"] = "skipped_no_key_or_disabled"
            return out
        try:
            response = requests.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                json={
                    "model": self.model,
                    "temperature": self.temperature,
                    "messages": [
                        {"role": "system", "content": system},
                        {
                            "role": "user",
                            "content": (
                                "请只基于以下 JSON 中的客观数据做解读。禁止补造缺失数值；"
                                "遇到 pending/failed/conflict 必须说明待确认。\n"
                                + json.dumps(user_payload, ensure_ascii=False)
                            ),
                        },
                    ],
                    "response_format": {"type": "json_object"},
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            parsed["llm_status"] = "ok"
            return parsed
        except Exception as exc:  # noqa: BLE001
            out = dict(fallback)
            out["llm_status"] = f"failed_fallback:{exc}"
            return out
