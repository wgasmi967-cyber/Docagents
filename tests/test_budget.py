from datetime import timedelta
import pytest
from docagent.ai.tools import Budget
from docagent.core.config import Settings
from docagent.core.errors import AppError
from docagent.models.tables import now


def test_budget_reserves_retries_and_rejects_excess():
    budget = Budget(Settings(max_research_searches=1), now() + timedelta(seconds=20))
    budget.take("search")
    with pytest.raises(AppError) as exc:
        budget.take("search")
    assert exc.value.code == "BUDGET_EXHAUSTED"
    assert budget.usage["search"] == 1


def test_expired_deadline_blocks_calls():
    budget = Budget(Settings(), now() - timedelta(seconds=1))
    with pytest.raises(AppError) as exc:
        budget.take("llm")
    assert exc.value.code == "RUN_DEADLINE_EXCEEDED"
