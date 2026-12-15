import asyncio
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from agentkit.apps import AgentkitAgentServerApp
from claude_agent_sdk import ResultMessage
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

import agent


def result_message(*, is_error=False, result="fixture answer"):
    return ResultMessage(
        subtype="success" if not is_error else "error_during_execution",
        duration_ms=1,
        duration_api_ms=1,
        is_error=is_error,
        num_turns=1,
        session_id="fixture",
        result=result,
    )


def cli_option(command, name):
    for index, argument in enumerate(command):
        if argument == name:
            return command[index + 1]
        if argument.startswith(name + "="):
            return argument.split("=", 1)[1]
    raise AssertionError(f"Missing CLI option: {name}")


class ClaudeOptionsTest(unittest.TestCase):
    def test_cli_options_disable_tools_and_host_state(self):
        with (
            TemporaryDirectory() as root,
            patch.dict(os.environ, {"ANTHROPIC_MODEL": "fixture-model"}, clear=True),
        ):
            agent_options = agent.options(root)
            # Inspect the pinned SDK's translation without starting a model process.
            transport = SubprocessCLITransport(
                prompt="synthetic", options=agent_options
            )
            transport._cli_path = transport._find_cli()
            command = transport._build_command()

            self.assertEqual(cli_option(command, "--tools"), "")
            self.assertIn("--strict-mcp-config", command)
            self.assertEqual(cli_option(command, "--setting-sources"), "")
            self.assertEqual(cli_option(command, "--max-turns"), "1")
            self.assertEqual(cli_option(command, "--permission-mode"), "dontAsk")
            self.assertEqual(cli_option(command, "--model"), "fixture-model")
            self.assertTrue(Path(command[0]).is_file())
            self.assertEqual(agent_options.cwd, root)
            self.assertEqual(agent_options.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
            self.assertTrue(agent_options.env["CLAUDE_CONFIG_DIR"].startswith(root))


class ClaudeExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def test_success_and_workspace_cleanup(self):
        workspaces = []

        async def fake_query(*, prompt, options):
            self.assertEqual(prompt, "synthetic")
            workspaces.append(Path(options.cwd))
            self.assertTrue(workspaces[-1].exists())
            yield result_message()

        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "fixture"}, clear=True),
            patch.object(agent, "query", fake_query),
        ):
            for _ in range(2):
                self.assertEqual(await agent.run_claude("synthetic"), "fixture answer")

        self.assertEqual(len(workspaces), 2)
        self.assertNotEqual(*workspaces)
        self.assertFalse(any(path.exists() for path in workspaces))

    async def test_prompt_length_boundary(self):
        calls = []

        async def fake_query(*, prompt, options):
            calls.append(prompt)
            yield result_message()

        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "fixture"}, clear=True),
            patch.object(agent, "query", fake_query),
        ):
            self.assertEqual(await agent.run_claude("x" * 4000), "fixture answer")
            with self.assertRaises(ValueError):
                await agent.run_claude("x" * 4001)

        self.assertEqual(calls, ["x" * 4000])

    async def test_invalid_prompts_do_not_call_sdk(self):
        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "fixture"}, clear=True),
            patch.object(agent, "query") as query_mock,
        ):
            for prompt in (None, 1, "", "  "):
                with self.subTest(prompt=prompt), self.assertRaises(ValueError):
                    await agent.run_claude(prompt)
            query_mock.assert_not_called()

    async def test_missing_model_configuration_fails_before_sdk(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(agent, "query") as query_mock,
        ):
            with self.assertRaisesRegex(RuntimeError, "ANTHROPIC_API_KEY"):
                await agent.run_claude("synthetic")

        query_mock.assert_not_called()

    async def test_sdk_failure_is_redacted(self):
        async def fail_query(**kwargs):
            raise RuntimeError("private fixture marker")
            yield

        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "fixture"}, clear=True),
            patch.object(agent, "query", fail_query),
        ):
            with self.assertRaises(RuntimeError) as raised:
                await agent.run_claude("synthetic")

        self.assertNotIn("private", str(raised.exception))

    async def test_unsuccessful_result_is_redacted(self):
        async def fail_query(**kwargs):
            yield result_message(is_error=True, result="private fixture marker")

        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "fixture"}, clear=True),
            patch.object(agent, "query", fail_query),
        ):
            with self.assertRaises(RuntimeError) as raised:
                await agent.run_claude("synthetic")

        self.assertNotIn("private", str(raised.exception))

    async def test_timeout(self):
        async def slow_query(**kwargs):
            await asyncio.sleep(60)
            yield

        with (
            patch.dict(
                os.environ,
                {"ANTHROPIC_API_KEY": "fixture", "REQUEST_TIMEOUT_SECONDS": "0.01"},
                clear=True,
            ),
            patch.object(agent, "query", slow_query),
        ):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                await agent.run_claude("synthetic")

    async def test_invalid_timeout(self):
        with (
            patch.dict(
                os.environ,
                {"ANTHROPIC_API_KEY": "fixture", "REQUEST_TIMEOUT_SECONDS": "invalid"},
                clear=True,
            ),
            patch.object(agent, "query") as query_mock,
        ):
            with self.assertRaisesRegex(RuntimeError, "REQUEST_TIMEOUT_SECONDS"):
                await agent.run_claude("synthetic")

        query_mock.assert_not_called()

    async def test_model_concurrency_is_bounded(self):
        active = 0
        max_active = 0

        async def fake_query(**kwargs):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                await asyncio.sleep(0.01)
                yield result_message()
            finally:
                active -= 1

        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "fixture"}, clear=True),
            patch.object(agent, "query", fake_query),
            patch.object(agent, "model_slots", asyncio.Semaphore(2)),
        ):
            results = await asyncio.gather(
                *(agent.run_claude("synthetic") for _ in range(5))
            )

        self.assertEqual(results, ["fixture answer"] * 5)
        self.assertEqual(max_active, 2)


class AgentServerContractTest(unittest.IsolatedAsyncioTestCase):
    def test_uses_agentkit_agent_server_app(self):
        self.assertIsInstance(agent.agent_server_app, AgentkitAgentServerApp)

    async def test_list_apps_uses_agentkit_protocol(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=agent.agent_server_app.app),
            base_url="http://agent.test",
        ) as client:
            response = await client.get("/list-apps")

        self.assertEqual(response.status_code, 200)
        self.assertIn("claude_agent", response.json())

    async def test_invoke_streams_adk_event(self):
        async def fake_query(*, prompt, options):
            self.assertEqual(prompt, "synthetic")
            yield result_message()

        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "fixture"}, clear=True),
            patch.object(agent, "query", fake_query),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=agent.agent_server_app.app),
                base_url="http://agent.test",
            ) as client:
                response = await client.post(
                    "/invoke",
                    json={"prompt": "synthetic"},
                    headers={"user_id": "fixture-user", "session_id": "invoke-session"},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            response.headers["content-type"].startswith("text/event-stream")
        )
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        texts = [
            part["text"]
            for event in events
            for part in (event.get("content") or {}).get("parts", [])
            if part.get("text")
        ]
        self.assertIn("fixture answer", texts)


if __name__ == "__main__":
    unittest.main()
