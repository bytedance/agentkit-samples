"""One isolated, tool-free Claude Agent SDK request per AgentKit invocation."""

import asyncio
import logging
import os
from contextlib import aclosing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException

load_dotenv()  # Shell environment variables take precedence over .env.

logger = logging.getLogger(__name__)
app = FastAPI(title="Claude Agent SDK on AgentKit")

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_SYSTEM_PROMPT = "Answer the user's question concisely using text only."
MAX_PROMPT_CHARS = 4000
MODEL_CONCURRENCY_LIMIT = 2
model_slots = asyncio.Semaphore(MODEL_CONCURRENCY_LIMIT)


def options(workspace: str) -> ClaudeAgentOptions:
    """Build deterministic options without loading host or project state."""
    return ClaudeAgentOptions(
        model=os.getenv("ANTHROPIC_MODEL") or DEFAULT_MODEL,
        system_prompt=os.getenv("SYSTEM_PROMPT") or DEFAULT_SYSTEM_PROMPT,
        tools=[],
        allowed_tools=[],
        permission_mode="dontAsk",
        mcp_servers={},
        strict_mcp_config=True,
        setting_sources=[],
        max_turns=1,
        cwd=workspace,
        env={
            "CLAUDE_CONFIG_DIR": str(Path(workspace) / ".claude"),
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            # Empty values explicitly disable provider auto-detection.
            "CLAUDE_CODE_USE_BEDROCK": "",
            "CLAUDE_CODE_USE_VERTEX": "",
            "CLAUDE_CODE_USE_FOUNDRY": "",
            "CLAUDE_CODE_USE_ANTHROPIC_AWS": "",
        },
    )


def request_timeout_seconds() -> float:
    raw_value = os.getenv("REQUEST_TIMEOUT_SECONDS", "120")
    try:
        value = float(raw_value)
    except ValueError:
        raise HTTPException(500, "REQUEST_TIMEOUT_SECONDS must be a number") from None
    if not 0 < value <= 600:
        raise HTTPException(500, "REQUEST_TIMEOUT_SECONDS must be in (0, 600]")
    return value


def validate_model_configuration() -> None:
    # A custom base URL is allowed to be a trusted proxy that injects credentials.
    if not any(
        os.getenv(name)
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")
    ):
        raise HTTPException(
            500,
            "Set ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or a credential-injecting "
            "ANTHROPIC_BASE_URL",
        )


async def answer(payload: Any) -> dict[str, str]:
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if (
        not isinstance(prompt, str)
        or not prompt.strip()
        or len(prompt) > MAX_PROMPT_CHARS
    ):
        raise HTTPException(400, "Expected a nonempty prompt up to 4000 characters")
    validate_model_configuration()
    timeout_seconds = request_timeout_seconds()

    try:
        # The deadline includes time spent waiting for a model execution slot.
        async with asyncio.timeout(timeout_seconds), model_slots:
            with TemporaryDirectory(prefix="claude-request-") as workspace:
                async with aclosing(
                    query(prompt=prompt, options=options(workspace))
                ) as messages:
                    async for message in messages:
                        if not isinstance(message, ResultMessage):
                            continue
                        if (
                            message.is_error
                            or not isinstance(message.result, str)
                            or not message.result.strip()
                        ):
                            logger.error(
                                "Claude returned an unsuccessful result: %s",
                                message.subtype,
                            )
                            break
                        return {"response": message.result}
    except TimeoutError:
        raise HTTPException(504, "Claude request timed out") from None
    # SDK/subprocess errors may contain prompts or provider details.
    except Exception as error:
        logger.error("Claude Agent SDK request failed: %s", type(error).__name__)
        raise HTTPException(502, "Claude did not complete the request") from None

    raise HTTPException(502, "No completed text response")


@app.get("/ping")
async def ping() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/invoke")
async def invoke(payload: Any = Body(...)) -> dict[str, str]:
    return await answer(payload)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
