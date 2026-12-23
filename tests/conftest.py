"""Shared fixtures. The LLM and MCP servers are faked; Postgres is real."""

import os
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.update(
    GROQ_API_KEY="test-groq-key",
    TAVILY_API_KEY="test-tavily-key",
    AVIATION_STACK_API_KEY="test-aviation-key",
    OPENWEATHER_API_KEY="test-weather-key",
    DATABASE_URL=os.getenv(
        "TEST_DATABASE_URL",
        "postgresql://postgres:postgres@localhost:5432/postgres?sslmode=disable",
    ),
)


class FakeLLM:
    """Answers the routing prompts with JSON and records every prompt."""

    def __init__(self):
        self.prompts = []
        self.limits = []
        self.allowed = "true"
        self.agents = '["budget_agent"]'
        self.request_type = "plan"

    def __call__(self, messages, max_tokens=None):
        self.limits.append(max_tokens)
        prompt = messages if isinstance(messages, str) else messages[-1].content
        self.prompts.append(prompt)
        if '"allowed"' in prompt:
            return AIMessage(f'{{"allowed": {self.allowed}, "reason": "Off topic"}}')
        if '"selected_agents"' in prompt:
            return AIMessage(
                f'{{"request_type": "{self.request_type}", '
                f'"selected_agents": {self.agents}, '
                '"trip_constraints": {"origin": "Delhi", "destination": "Goa"}, '
                '"reasoning": "test"}'
            )
        return AIMessage(f"answer {len(self.prompts)}")


@pytest.fixture
def llm(monkeypatch):
    import backend

    fake = FakeLLM()
    monkeypatch.setattr(backend, "invoke_llm", fake)
    return fake
