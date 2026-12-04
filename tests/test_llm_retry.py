import asyncio
from datetime import timedelta
from types import SimpleNamespace

import groq
import httpx
import pytest

from docagent.ai.tools import Budget
from docagent.core.config import settings
from docagent.core.errors import AppError
from docagent.integrations.llm import GroqLLM
from docagent.models.tables import now
from docagent.schemas.ai import IntentData


@pytest.mark.parametrize("retry_after, succeeds", [("0", True), ("300", False)])
def test_rate_limit_retries_stay_inside_call_and_deadline(monkeypatch, retry_after, succeeds):
    monkeypatch.setattr(settings(), "groq_api_key", "test-only")
    calls = []

    class Client:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=self)
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                response = httpx.Response(429, headers={"retry-after": retry_after},
                                          request=httpx.Request("POST", "https://example.test"))
                raise groq.RateLimitError("rate limit", response=response, body={})
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"operation":"summary"}'))])

    monkeypatch.setattr(groq, "AsyncGroq", Client)
    budget = Budget(settings(), now() + timedelta(seconds=15))
    operation = GroqLLM().call("probe", "Classify", {}, IntentData, budget)
    if succeeds:
        assert asyncio.run(operation).operation == "summary"
        assert len(calls) == budget.usage["llm"] == 2
    else:
        with pytest.raises(AppError) as error:
            asyncio.run(operation)
        assert error.value.code == "UPSTREAM_RATE_LIMITED"
        assert len(calls) == 1
