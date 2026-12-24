"""Times the AI service on a full support question. Never prints the key.

    docker compose exec api python -m scripts.check_ai                     # the configured model
    docker compose exec api python -m scripts.check_ai model-a model-b     # compare models
"""

import asyncio
import json
import sys
import time

from app import support
from app.config import settings

TRIES = 3
FAKE_FACTS = {
    "order_id": "11111111-1111-1111-1111-111111111111",
    "status": "ACCEPTED",
    "restaurant": "Test Kitchen",
    "eta_minutes": 24,
    "is_late": False,
    "delay_explanation": "Every step is within its normal time.",
}


async def one_question():
    """The same two rounds as a real question: the model calls a tool, then writes the answer."""
    messages = [
        {"role": "system", "content": support.SYSTEM_PROMPT},
        {"role": "user", "content": "(Order id: " + FAKE_FACTS["order_id"] + ")\nwhere is my order?"},
    ]
    first = await support.call_llm(messages, "required")
    if not first.get("tool_calls"):
        return "PROBLEM: no tool call"
    messages.append(first)
    for call in first["tool_calls"]:
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(FAKE_FACTS)})
    second = await support.call_llm(messages, "auto")
    return "OK: " + str(second.get("content")).strip()


async def main():
    if settings.llm_api_key == "":
        print("LLM_API_KEY is empty. Add it to .env and run: docker compose up -d")
        return
    models = sys.argv[1:]
    if len(models) == 0:
        models = [settings.llm_model]
    for model in models:
        settings.llm_model = model
        print(model, flush=True)
        for i in range(TRIES):
            started = time.time()
            try:
                async with asyncio.timeout(settings.llm_timeout_seconds):
                    result = await one_question()
            except TimeoutError:
                result = "PROBLEM: too slow"
            except Exception as error:
                result = "PROBLEM: " + type(error).__name__ + " " + str(error)[:300]
            print("  %5.1f s  %s" % (time.time() - started, result), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
