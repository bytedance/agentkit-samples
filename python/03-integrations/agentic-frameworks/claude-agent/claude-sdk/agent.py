"""Serve isolated Claude Agent SDK calls through AgentkitAgentServerApp."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from agentkit.apps import AgentkitAgentServerApp
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
from dotenv import load_dotenv
from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.genai import types
from typing_extensions import override

load_dotenv()  # Shell environment variables take precedence over .env.

logger = logging.getLogger(__name__)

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
        raise RuntimeError("REQUEST_TIMEOUT_SECONDS must be a number") from None
    if not 0 < value <= 600:
        raise RuntimeError("REQUEST_TIMEOUT_SECONDS must be in (0, 600]")
    return value


def validate_model_configuration() -> None:
    # A custom base URL is allowed to be a trusted proxy that injects credentials.
    if not any(
        os.getenv(name)
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")
    ):
        raise RuntimeError(
            "Set ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or a credential-injecting "
            "ANTHROPIC_BASE_URL"
        )


async def run_claude(prompt: Any) -> str:
    """Run one bounded Claude request and return only its completed text."""
    if (
        not isinstance(prompt, str)
        or not prompt.strip()
        or len(prompt) > MAX_PROMPT_CHARS
    ):
        raise ValueError("Expected a nonempty prompt up to 4000 characters")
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
                        return message.result
    except TimeoutError:
        raise RuntimeError("Claude request timed out") from None
    # SDK/subprocess errors may contain prompts or provider details.
    except Exception as error:
        logger.error("Claude Agent SDK request failed: %s", type(error).__name__)
        raise RuntimeError("Claude did not complete the request") from None

    raise RuntimeError("No completed text response")


def prompt_from_context(ctx: InvocationContext) -> str:
    """Read the current ADK user message without sharing Claude session state."""
    content = ctx.user_content
    if content is None:
        return ""
    return "\n".join(part.text for part in content.parts or [] if part.text is not None)


class ClaudeAgent(BaseAgent):
    """ADK boundary that delegates each invocation to the Claude Agent SDK."""

    @override
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncIterator[Event]:
        result = await run_claude(prompt_from_context(ctx))
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=types.Content(role="model", parts=[types.Part(text=result)]),
            turn_complete=True,
        )


root_agent = ClaudeAgent(
    name="claude_agent",
    description="Tool-free Claude Agent SDK hosted by AgentkitAgentServerApp",
)
agent_server_app = AgentkitAgentServerApp(agent=root_agent)

if __name__ == "__main__":
    agent_server_app.run(host="0.0.0.0", port=8000)
