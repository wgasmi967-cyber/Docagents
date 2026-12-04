from datetime import datetime
from docagent.core.config import Settings
from docagent.core.errors import AppError
from docagent.models.tables import as_utc, now


class Budget:
    """One shared budget, including schema repairs and provider retries."""
    def __init__(self, config: Settings, deadline: datetime, usage: dict | None = None, reserve=None):
        self.config, self.deadline = config, as_utc(deadline)
        self.usage = dict(usage or {})
        self.reserve = reserve
        self.limits = {"search": config.max_research_searches, "source": config.max_external_sources,
                       "llm": config.max_llm_calls_per_run, "tokens": config.max_llm_tokens_per_run}

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, (self.deadline - now()).total_seconds())

    def take(self, kind: str, amount: int = 1) -> None:
        if self.remaining_seconds <= 0:
            raise AppError("RUN_DEADLINE_EXCEEDED", "Run deadline exhausted")
        if kind not in self.limits or amount < 0:
            raise ValueError("Invalid budget reservation")
        if self.usage.get(kind, 0) + amount > self.limits[kind]:
            raise AppError("BUDGET_EXHAUSTED", f"Run {kind} budget exhausted")
        if self.reserve:
            self.reserve(kind, amount)
        self.usage[kind] = self.usage.get(kind, 0) + amount


def selected_blocks(blocks: list[dict], ids: list[str]) -> list[dict]:
    selected = [b for b in blocks if b["id"] in ids]
    if not ids or len(selected) != len(set(ids)):
        raise AppError("INVALID_SELECTION", "Selection must contain existing block IDs")
    return selected
