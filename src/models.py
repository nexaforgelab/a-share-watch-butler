from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal


DataStatus = Literal["ok", "pending", "failed", "conflict"]


DISCLAIMER = "仅供参考，不构成投资建议"
AI_INTERPRETATION_LABEL = "以上为 AI 解读"


@dataclass
class DataQualityIssue:
    field: str
    status: DataStatus
    source: str
    message: str
    alternatives: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "status": self.status,
            "source": self.source,
            "message": self.message,
            "alternatives": self.alternatives,
        }


@dataclass
class AgentResult:
    agent: str
    objective: dict[str, Any]
    ai_interpretation: dict[str, Any] = field(default_factory=dict)
    data_quality: list[DataQualityIssue] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    started_at: datetime = field(default_factory=datetime.now)
    ended_at: datetime | None = None

    def finish(self) -> "AgentResult":
        self.ended_at = datetime.now()
        self.metrics["duration_ms"] = int((self.ended_at - self.started_at).total_seconds() * 1000)
        return self

    def add_issue(
        self,
        field: str,
        status: DataStatus,
        source: str,
        message: str,
        alternatives: list[str] | None = None,
    ) -> None:
        self.data_quality.append(
            DataQualityIssue(
                field=field,
                status=status,
                source=source,
                message=message,
                alternatives=alternatives or [],
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "objective": self.objective,
            "ai_interpretation": self.ai_interpretation,
            "data_quality": [issue.to_dict() for issue in self.data_quality],
            "metrics": self.metrics,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "ended_at": self.ended_at.isoformat(timespec="seconds") if self.ended_at else None,
        }


@dataclass
class LayeredCard:
    title: str
    task: str
    objective: dict[str, Any]
    ai_interpretation: dict[str, Any]
    data_quality: list[DataQualityIssue] = field(default_factory=list)
    sections: list[dict[str, Any]] = field(default_factory=list)
    generated_at: datetime = field(default_factory=datetime.now)
    disclaimer: str = DISCLAIMER

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "task": self.task,
            "generated_at": self.generated_at.isoformat(timespec="seconds"),
            "objective": self.objective,
            "ai_interpretation": self.ai_interpretation,
            "data_quality": [issue.to_dict() for issue in self.data_quality],
            "sections": self.sections,
            "disclaimer": self.disclaimer,
        }


@dataclass
class RunContext:
    task: str
    config: dict[str, Any]
    dry_run: bool = False
    query: str | None = None
    stock: str | None = None
    as_of: datetime = field(default_factory=datetime.now)

    @property
    def run_id(self) -> str:
        return f"{self.task}_{self.as_of.strftime('%Y%m%d_%H%M%S')}"
