"""Workflow tests for routing, review, and persistence."""

from datetime import date

import psycopg
import pytest

import backend
import config


def test_blocked_request_stops_before_any_specialist(llm):
    llm.allowed = "false"

    result = backend.run_travel_agent("Write a poem about cats")

    assert result["guardrail_allowed"] is False
    assert result["requires_approval"] is False
    assert len(llm.prompts) == 1


def test_revision_returns_a_new_draft_for_review(llm):
    draft = backend.run_travel_agent("Trip to Goa")
    revised = backend.resume_travel_agent(draft["thread_id"], False, "Make it cheaper")

    assert draft["requires_approval"] and revised["requires_approval"]
    assert revised["itinerary"] != draft["itinerary"]
    assert "Make it cheaper" in llm.prompts[-1]
    assert draft["itinerary"] in llm.prompts[-1]

    final = backend.resume_travel_agent(draft["thread_id"], True)

    assert final["requires_approval"] is False
    assert final["approved"] is True


def test_questions_get_a_direct_answer_without_a_plan(llm):
    llm.request_type = "question"
    llm.agents = '["budget_agent", "itinerary_agent"]'

    result = backend.run_travel_agent("How much is a hotel in Goa?")

    assert result["requires_approval"] is False
    assert result["selected_agents"] == ["budget_agent"]
    assert result["itinerary"] == ""
    assert result["answer"] == f"answer {len(llm.prompts)}"
    assert "Answer only what was asked" in llm.prompts[-1]


def test_final_answer_skips_sections_for_agents_that_did_not_run(llm):
    draft = backend.run_travel_agent("Can I afford Goa?")
    backend.resume_travel_agent(draft["thread_id"], True)

    assert "Estimated Budget" in llm.prompts[-1]
    assert "Hotel Suggestions" not in llm.prompts[-1]


def test_long_plans_get_a_higher_answer_limit(llm):
    draft = backend.run_travel_agent("Trip to Goa")
    backend.resume_travel_agent(draft["thread_id"], True)

    # The itinerary and the final plan, but not the short specialist answers
    assert llm.limits[-2:] == [config.PLAN_MAX_TOKENS] * 2
    assert llm.limits[-3] is None


def test_prompts_include_the_date_and_forbid_invented_flights(llm):
    llm.agents = '["budget_agent"]'
    draft = backend.run_travel_agent("Trip to Goa")
    backend.resume_travel_agent(draft["thread_id"], True)

    # Budget, itinerary and final answer
    for prompt in llm.prompts[-3:]:
        assert f"{date.today():%d %B %Y}" in prompt
        assert "Never give flight numbers" in prompt


def test_specialists_look_up_the_trip_places(llm, monkeypatch):
    llm.agents = '["flight_agent", "weather_agent"]'
    searches, cities = [], []

    async def fake_aviation(tool_name, tool_args=None):
        searches.append(tool_args["search"])
        return "airport"

    async def fake_weather(city):
        cities.append(city)
        return "sunny"

    monkeypatch.setattr(backend, "aviation_mcp_call", fake_aviation)
    monkeypatch.setattr(backend, "weather_mcp_search", fake_weather)
    monkeypatch.setattr(backend, "forecast_mcp_search", fake_weather)

    backend.run_travel_agent("Trip to Goa")

    assert searches == ["Delhi", "Goa"]
    assert cities == ["Goa", "Goa"]


def test_survives_database_dropping_idle_connections(llm):
    backend.run_travel_agent("Trip to Goa")
    with psycopg.connect(config.get_database_url(), autocommit=True) as connection:
        connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE pid <> pg_backend_pid() AND datname = current_database()"
        )

    assert backend.run_travel_agent("Trip to Goa")["requires_approval"]


@pytest.mark.parametrize(
    "value",
    [
        "postgresql:postgresql://user:hunter2@host/db",
        '"postgresql://user:hunter2@host/db"',
    ],
)
def test_malformed_database_url_does_not_expose_password(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", value)

    with pytest.raises(ValueError) as error:
        config.get_database_url()

    assert "hunter2" not in str(error.value)
