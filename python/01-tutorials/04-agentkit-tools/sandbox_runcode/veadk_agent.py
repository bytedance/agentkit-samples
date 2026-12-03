"""VeADK Agent with one tool for direct sandbox Python execution."""

from veadk import Agent

from veadk_run_code import run_code

root_agent = Agent(
    name="sandbox_http_demo",
    instruction=(
        "Use run_code with language='python3' to execute Python in the sandbox. "
        "Report execution errors rather than claiming success."
    ),
    tools=[run_code],
)


if __name__ == "__main__":
    from agentkit.apps import AgentkitAgentServerApp
    from veadk.memory.short_term_memory import ShortTermMemory

    AgentkitAgentServerApp(
        agent=root_agent,
        short_term_memory=ShortTermMemory(backend="local"),
    ).run(host="0.0.0.0", port=8000)
