from __future__ import annotations

from typing import Any

from src.data.sources import DataSourceClient
from src.data.store import Store
from src.models import AgentResult, RunContext


class BaseAgent:
    name = "BaseAgent"

    def __init__(self, config: dict[str, Any], data: DataSourceClient, store: Store):
        self.config = config
        self.data = data
        self.store = store

    def result(self) -> AgentResult:
        return AgentResult(agent=self.name, objective={})

    def run(self, context: RunContext, **kwargs: Any) -> AgentResult:
        raise NotImplementedError
