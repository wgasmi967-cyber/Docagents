import asyncio
import json
import logging
from pydantic import BaseModel, ValidationError
from docagent.core.config import settings
from docagent.core.errors import AppError
from docagent.ai.prompts import DATA_BOUNDARY


class GroqLLM:
    """Validated JSON calls; no combined tool calling or streaming assumptions."""
    async def call(self, role: str, instructions: str, data: dict, contract: type[BaseModel], budget):
        from groq import AsyncGroq, RateLimitError
        cfg = settings()
        if not cfg.groq_api_key:
            raise AppError("PROVIDER_NOT_CONFIGURED", "Groq capability unavailable", 503)
        encoded = json.dumps(data, ensure_ascii=False, default=str)
        messages = [{"role": "system", "content": DATA_BOUNDARY + "\n" + instructions +
                     "\nReturn JSON matching this schema: " + json.dumps(contract.model_json_schema())},
                    {"role": "user", "content": encoded}]
        async with AsyncGroq(api_key=cfg.groq_api_key, max_retries=0) as client:
            for attempt in range(cfg.max_schema_repair_retries + 1):
                # UTF-8 byte count is a conservative tokenizer-independent input token bound.
                reserved = sum(len(m["content"].encode("utf-8")) for m in messages) + cfg.max_llm_output_tokens
                for retry in range(3):
                    budget.take("llm")
                    budget.take("tokens", reserved)
                    try:
                        async with asyncio.timeout(min(40, budget.remaining_seconds)):
                            result = await client.chat.completions.create(
                                model=cfg.groq_model, messages=messages, temperature=0,
                                max_completion_tokens=cfg.max_llm_output_tokens,
                                response_format={"type": "json_object"}, stream=False)
                        raw = result.choices[0].message.content or ""
                        break
                    except RateLimitError as exc:
                        try:
                            delay = max(1.0, float(exc.response.headers.get("retry-after", "10")))
                        except ValueError:
                            delay = 10.0
                        if retry == 2 or delay + 5 >= budget.remaining_seconds:
                            raise AppError("UPSTREAM_RATE_LIMITED", "Groq rate limit exceeds remaining run time; retry later", 429) from exc
                        logging.getLogger("docagent.llm").warning(json.dumps({"event": "provider_rate_limit", "role": role, "retry_seconds": delay}))
                        await asyncio.sleep(delay)
                    except Exception as exc:
                        body = getattr(exc, "body", None)
                        error = body.get("error", body) if isinstance(body, dict) else {}
                        logging.getLogger("docagent.llm").warning(json.dumps({
                            "event": "provider_failure", "role": role,
                            "status": getattr(exc, "status_code", None),
                            "code": error.get("code") if isinstance(error, dict) else None}))
                        raise AppError("UPSTREAM_FAILURE", "Groq request failed", 502) from exc
                try:
                    return contract.model_validate_json(raw)
                except ValidationError as exc:
                    if attempt == cfg.max_schema_repair_retries:
                        raise AppError("INVALID_AI_OUTPUT", "Model response failed schema validation", 502) from exc
                    messages.append({"role": "assistant", "content": raw[:24000]})
                    messages.append({"role": "user", "content": "Return corrected JSON matching the schema. Validation paths: " +
                                     str([{"loc": e["loc"], "type": e["type"]} for e in exc.errors()])})
