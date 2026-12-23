from typing import Any, TypedDict, Annotated
import operator
import uuid
import asyncio
import json
from datetime import date
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command, interrupt
from langchain_core.messages import (
    AnyMessage,
    HumanMessage,
    AIMessage,
    SystemMessage,
)

from config import PLAN_MAX_TOKENS, get_database_url, invoke_llm, redact
from mcp_client import (
    tavily_mcp_search,
    aviation_mcp_call,
    extract_destination,
    forecast_mcp_search,
    weather_mcp_search,
)
from totals import fix_totals

# =========================
# State - original fields kept, new control fields added
# =========================
class TravelState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], operator.add]
    user_query: str

    # Supervisor + guardrail state
    guardrail_allowed: bool
    guardrail_reason: str
    request_type: str
    selected_agents: list[str]
    trip_constraints: dict[str, Any]
    supervisor_reasoning: str

    # Original specialist results
    flight_results: str
    hotel_results: str
    weather_results: str
    itinerary: str

    # New budget + HITL state
    budget_results: str
    approval_request: str
    approved: bool
    human_feedback: str
    final_response: str

    llm_calls: int


# =========================
# Shared helpers
# =========================
KNOWN_AGENTS = {
    "flight_agent",
    "hotel_agent",
    "weather_agent",
    "budget_agent",
    "itinerary_agent",
}

AGENT_ORDER = [
    "flight_agent",
    "hotel_agent",
    "weather_agent",
    "budget_agent",
    "itinerary_agent",
]


def _llm_text(system_prompt: str, user_prompt: str) -> str:
    response = invoke_llm(
        [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]
    )
    return str(response.content)


def _json_from_llm(text: str) -> dict[str, Any]:
    """Extract the first complete JSON object returned by the model."""
    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end == -1 or end < start:
        raise ValueError("The model did not return a JSON object.")

    return json.loads(text[start : end + 1])


# The itinerary is the main deliverable, so later prompts get (nearly) all of it.
# Cutting it to the default length would drop the last days of longer trips.
ITINERARY_CONTEXT_CHARS = 9000


def _planning_rules() -> str:
    """Accuracy rules shared by every prompt that writes travel details."""
    return f"""
Accuracy rules:
- Today is {date.today():%d %B %Y}. Only suggest travel dates after today.
  Write dates without the day of the week.
- You have no live flight schedules. Never give flight numbers, departure or
  arrival times, or an exact fare. Name airlines as "commonly serve this route"
  and give approximate durations and fare ranges.
- Do not name airlines that have closed, such as Go First, Vistara, Jet Airways
  or AirAsia India (now Air India Express).
- Label prices, passes and hotel rates as estimates to confirm before booking.
- Every total must equal the sum of the rows above it. When rows are ranges, add
  the low ends and the high ends separately. A low end is never above its high end.
- Use realistic local prices, including airport taxis. If the budget is too low for
  the trip, say so clearly instead of lowering prices to fit.
- Each night has one hotel, in the city where that day ends. A trip of N
  days that flies home on the last day has N-1 hotel nights.
- Multiply per-person prices by the number of travelers, and say what each cost
  covers.
- Visa and entry rules change. Do not state them as facts; tell the traveler to
  check the official embassy or immigration website before booking.
- A day must be possible in order: no activity before the traveler arrives.
"""


def _truncate(text, max_chars: int = 600) -> str:
    """
    Shorten a previous agent's output before re-feeding it into the next
    prompt. Groq's free tier caps tokens-per-minute (TPM) per request, and
    this pipeline re-embeds every earlier result into each later prompt
    (budget -> itinerary -> final), so the context would otherwise keep
    growing until a request tips over the limit. The full, untruncated
    text is still returned to the frontend for the user to read - only the
    copy fed back into the next LLM call is shortened.

    Accepts anything, not just str: MCP tool results can come back as
    lists of content blocks rather than plain text, so this always
    normalizes to a string first instead of assuming the input is one.
    """
    text = "" if text is None else str(text)
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "... [truncated for length]"


def _empty_constraints() -> dict[str, Any]:
    return {
        "destination": "",
        "origin": "",
        "duration": "",
        "budget": "",
        "travel_style": "",
        "special_preferences": [],
    }


# =========================
# Supervisor Agent + Input Guardrail
# =========================
def supervisor_agent(state: TravelState):
    query = state["user_query"]
    llm_calls = state.get("llm_calls", 0)

    guardrail_prompt = f"""
Determine whether the following request belongs to travel planning or travel
information. Valid requests can include destinations, flights, hotels, weather,
budgets, visas, transportation, sightseeing, food, packing, or itineraries.

Block clearly unrelated requests and requests asking for harmful or illegal
instructions. Do not block a valid travel request merely because some details
are missing.

Return strict JSON only:
{{
  "allowed": true,
  "reason": ""
}}

User request:
{query}
"""

    # Fail open on parser/model errors so a temporary JSON-format issue does not
    # break the original travel-planning behavior.
    try:
        guardrail_raw = _llm_text(
            "You are the input guardrail for a travel-planning application. "
            "Return strict JSON only.",
            guardrail_prompt,
        )
        guardrail_result = _json_from_llm(guardrail_raw)
        allowed = bool(guardrail_result.get("allowed", True))
        guardrail_reason = str(guardrail_result.get("reason", "")).strip()
        llm_calls += 1
    except Exception as exc:
        print(f"Guardrail fallback used: {redact(exc)}")
        allowed = True
        guardrail_reason = "Guardrail validation fallback allowed the request."

    if not allowed:
        reason = guardrail_reason or (
            "TripMate AI can only help with travel-planning requests. "
            "Please ask about a destination, flight, hotel, weather, budget, "
            "or itinerary."
        )
        return {
            "guardrail_allowed": False,
            "guardrail_reason": reason,
            "selected_agents": [],
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": reason,
            "final_response": reason,
            "messages": [AIMessage(content=f"Guardrail blocked request: {reason}")],
            "llm_calls": llm_calls,
        }

    supervisor_prompt = f"""
You are the supervisor of a multi-agent travel-planning system.
Choose only the specialist agents needed for the request.

Available agents:
- flight_agent: flights, airports, airlines, routes, airfare, or booking advice
- hotel_agent: hotels, accommodation, neighborhoods, or places to stay
- weather_agent: weather, climate, season, forecast, or packing advice
- budget_agent: cost, affordability, price limits, or budget feasibility
- itinerary_agent: creates the integrated travel plan

Set request_type to "plan" when the user wants a trip, itinerary or schedule planned.
Set it to "question" when the user only wants information, such as which airlines fly
a route, what the weather is like, or where to stay. For a question, do not include
itinerary_agent, and include budget_agent only if the user asks about cost.

Return strict JSON only using this schema:
{{
  "request_type": "plan",
  "selected_agents": ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"],
  "trip_constraints": {{
    "destination": "",
    "origin": "",
    "duration": "",
    "budget": "",
    "travel_style": "",
    "special_preferences": []
  }},
  "reasoning": ""
}}

User request:
{query}
"""

    try:
        supervisor_raw = _llm_text(
            "You route work to travel specialist agents. Return strict JSON only.",
            supervisor_prompt,
        )
        parsed = _json_from_llm(supervisor_raw)
        requested_agents = parsed.get("selected_agents", [])
        selected_agents = [
            name for name in AGENT_ORDER
            if name in requested_agents and name in KNOWN_AGENTS
        ]

        # Questions get a direct answer. Plans always go through the itinerary
        # agent, which combines the specialist results.
        request_type = "question" if parsed.get("request_type") == "question" else "plan"
        if request_type == "question":
            selected_agents = [
                name for name in selected_agents if name != "itinerary_agent"
            ]
        elif "itinerary_agent" not in selected_agents:
            selected_agents.append("itinerary_agent")

        constraints = _empty_constraints()
        parsed_constraints = parsed.get("trip_constraints", {})
        if isinstance(parsed_constraints, dict):
            constraints.update(parsed_constraints)

        reasoning = str(parsed.get("reasoning", "")).strip()
        llm_calls += 1
    except Exception as exc:
        print(f"Supervisor fallback used: {redact(exc)}")
        # Original workflow behavior is preserved as the fallback.
        request_type = "plan"
        selected_agents = AGENT_ORDER.copy()
        constraints = _empty_constraints()
        reasoning = (
            "Supervisor parsing failed, so the original full travel workflow "
            "was selected as a safe fallback."
        )

    return {
        "guardrail_allowed": True,
        "guardrail_reason": guardrail_reason,
        "request_type": request_type,
        "selected_agents": selected_agents,
        "trip_constraints": constraints,
        "supervisor_reasoning": reasoning,
        "messages": [AIMessage(content="Supervisor created the agent plan.")],
        "llm_calls": llm_calls,
    }


# =========================
# Guardrail blocked response
# =========================
def guardrail_blocked_agent(state: TravelState):
    reason = state.get("final_response") or state.get("guardrail_reason") or (
        "This request was blocked by the travel input guardrail."
    )
    return {
        "final_response": reason,
        "messages": [AIMessage(content=reason)],
    }


# =========================
# Flight Agent - original behavior kept
# =========================
FLIGHT_AGENT_PROMPT = """
You are a travel flight expert.

User Query:
{query}

Airport Information:
{airport_data}

Generate:
1. Likely departure airport
2. Likely arrival airport
3. Airlines that commonly serve this route
4. Typical flight duration
5. Estimated airfare range
6. Peak season pricing warning
7. Booking advice

Return concise travel guidance.
{rules}"""

AIRPORT_DATA_UNAVAILABLE = (
    "Live airport data is unavailable. Use general knowledge instead."
)


def _airport_data(constraints: dict[str, Any]) -> str:
    """Look up airports for the trip's origin and destination."""
    places = [
        str(constraints.get(key) or "").strip() for key in ("origin", "destination")
    ]
    results = []

    for place in filter(None, places):
        airports = asyncio.run(
            aviation_mcp_call("list_airports", {"search": place, "limit": 5})
        )
        # AviationStack's free plan answers with a normal (non-error) response
        # saying the endpoint is restricted, so it has to be detected here.
        if "function_access_restricted" in airports:
            return AIRPORT_DATA_UNAVAILABLE
        results.append(f"{place}:\n{airports[:1500]}")

    return "\n\n".join(results) or AIRPORT_DATA_UNAVAILABLE


def flight_agent(state: TravelState):
    query = state["user_query"]

    try:
        airport_data = _airport_data(state.get("trip_constraints", {}))
    except Exception as exc:
        print(
            f"FLIGHT AGENT MCP ERROR: {type(exc).__name__}: {redact(exc)}",
            flush=True,
        )
        airport_data = AIRPORT_DATA_UNAVAILABLE

    try:
        prompt = FLIGHT_AGENT_PROMPT.format(
            query=query, airport_data=airport_data, rules=_planning_rules()
        )

        response = invoke_llm(
            [
                SystemMessage(content="You are an expert travel flight planner."),
                HumanMessage(content=prompt),
            ]
        )
        flight_data = response.content
    except Exception as exc:
        print(
            f"FLIGHT AGENT ERROR: {type(exc).__name__}: {redact(exc)}",
            flush=True,
        )
        flight_data = (
            "Live flight information is temporarily unavailable. "
            "Check an airline or booking site for current options."
        )

    return {
        "flight_results": flight_data,
        "messages": [AIMessage(content="Flight recommendations generated")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# =========================
# Hotel Agent - original behavior kept
# =========================
def hotel_agent(state: TravelState):
    query = (
        f"Best hotels for "
        f"{state['user_query']}"
    )

    try:
        hotel_results = asyncio.run(
            tavily_mcp_search(query)
        )

    except Exception as exc:
        print(
            f"HOTEL AGENT MCP ERROR: "
            f"{type(exc).__name__}: {redact(exc)}",
            flush=True,
        )

        hotel_results = (
            "Live hotel search is temporarily unavailable. "
            "Provide general accommodation and neighborhood "
            "guidance based on the destination and clearly "
            "label it as non-live advice."
        )

    return {
        "hotel_results": hotel_results,
        "messages": [
            AIMessage(
                content="Hotel information processed."
            )
        ],
    }


# =========================
# Weather Agent - original behavior kept
# =========================
def weather_agent(state: TravelState):
    # The supervisor has usually extracted the destination already; only spend
    # another LLM call when it did not.
    city = str(state.get("trip_constraints", {}).get("destination") or "").strip()
    llm_calls = state.get("llm_calls", 0)

    try:
        if not city:
            city = extract_destination(state["user_query"])
            llm_calls += 1

        weather_data = asyncio.run(
            weather_mcp_search(city)
        )

        forecast_data = asyncio.run(
            forecast_mcp_search(city)
        )

        weather_results = f"""
Current Weather:
{weather_data}

Forecast:
{forecast_data}
"""

    except Exception as exc:
        print(
            f"WEATHER AGENT MCP ERROR: "
            f"{type(exc).__name__}: {redact(exc)}",
            flush=True,
        )

        weather_results = (
            f"Live weather information for {city or 'the destination'} "
            "is temporarily unavailable. Give general "
            "seasonal guidance and advise the traveler "
            "to verify the forecast before departure."
        )

    return {
        "weather_results": weather_results,
        "messages": [
            AIMessage(
                content="Weather information processed."
            )
        ],
        "llm_calls": llm_calls,
    }


# =========================
# Budget Agent - new specialist
# =========================
def budget_agent(state: TravelState):
    prompt = f"""
Analyze whether this trip is realistic for the user's budget.

User Query:
{state['user_query']}

Trip Constraints:
{state.get('trip_constraints', {})}

Flight Results:
{_truncate(state.get('flight_results', ''))}

Hotel Results:
{_truncate(state.get('hotel_results', ''))}

Weather Results:
{_truncate(state.get('weather_results', ''))}

Return:
1. Estimated cost categories
2. Budget risk areas
3. Money-saving suggestions
4. Overall feasibility

{_planning_rules()}"""

    response = invoke_llm(
        [
            SystemMessage(content="You are a practical travel budget analyst."),
            HumanMessage(content=prompt),
        ]
    )

    return {
        "budget_results": response.content,
        "messages": [AIMessage(content="Budget assessment generated.")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# =========================
# Itinerary Agent - original behavior extended with selected results
# =========================
def itinerary_agent(state: TravelState):
    # After a "request revision" the graph comes back here with the previous
    # draft and the user's feedback, so revise that draft instead of starting over.
    feedback = state.get("human_feedback", "")
    if feedback and state.get("itinerary"):
        task = f"""
Revise the draft itinerary below using the user's feedback.
Apply every requested change and keep the parts the user did not mention.

User Feedback:
{feedback}

Current Draft:
{_truncate(state["itinerary"], max_chars=ITINERARY_CONTEXT_CHARS)}
"""
    else:
        task = "Create a complete travel itinerary."

    prompt = f"""
{task}

User Query:
{state['user_query']}

Trip Constraints:
{state.get('trip_constraints', {})}

Flight Results:
{_truncate(state.get('flight_results', ''))}

Hotel Results:
{_truncate(state.get('hotel_results', ''))}

Weather Results:
{_truncate(state.get('weather_results', ''))}

Budget Results:
{_truncate(state.get('budget_results', ''))}

Make the itinerary practical, budget-aware, and easy to follow.
Create a clear draft that is ready for human review. Cover every day of the trip
and stay under 700 words.
{_planning_rules()}"""

    response = invoke_llm(
        [
            SystemMessage(content="You are an expert travel planner."),
            HumanMessage(content=prompt),
        ],
        max_tokens=PLAN_MAX_TOKENS,
    )

    approval_request = (
        "Please review the generated draft itinerary. Approve it to create the "
        "final polished plan, or provide feedback for revision."
    )

    return {
        "itinerary": fix_totals(response.content),
        "approval_request": approval_request,
        "messages": [AIMessage(content="Draft itinerary created for human review.")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# =========================
# Human-in-the-Loop approval
# =========================
def human_approval_agent(state: TravelState):
    # Do not wrap interrupt() in try/except. LangGraph uses it to pause execution.
    review = interrupt(
        {
            "question": "Do you approve this itinerary?",
            "draft_itinerary": state.get("itinerary", ""),
            "approval_request": state.get("approval_request", ""),
            "selected_agents": state.get("selected_agents", []),
            "supervisor_reasoning": state.get("supervisor_reasoning", ""),
            "expected_response": {
                "approved": True,
                "feedback": "Optional revision feedback",
            },
        }
    )

    approved = bool(review.get("approved", False))
    human_feedback = str(review.get("feedback", "")).strip()

    return {
        "approved": approved,
        "human_feedback": human_feedback,
        "messages": [AIMessage(content="Human approval step completed.")],
    }


# =========================
# Final Response Agent - runs only after the draft is approved
# =========================
def _final_sections(selected_agents: list[str]) -> str:
    """Number the answer sections, skipping specialists that did not run."""
    sections = [
        ("Trip Summary", None),
        ("Flight Information", "flight_agent"),
        ("Hotel Suggestions", "hotel_agent"),
        ("Weather Information", "weather_agent"),
        ("Day-by-Day Itinerary", None),
        ("Estimated Budget", "budget_agent"),
        ("Final Recommendations", None),
    ]
    titles = [
        title for title, agent in sections if agent is None or agent in selected_agents
    ]
    return "\n".join(f"{index}. {title}" for index, title in enumerate(titles, 1))


def final_agent(state: TravelState):
    final_prompt = f"""
Generate the final travel response for the user.

Human Review:
The user approved the draft. Preserve its decisions while polishing it.

User Request:
{state['user_query']}

Supervisor Constraints:
{state.get('trip_constraints', {})}

Flights:
{_truncate(state.get('flight_results', ''))}

Hotels:
{_truncate(state.get('hotel_results', ''))}

Weather:
{_truncate(state.get('weather_results', ''))}

Budget Analysis:
{_truncate(state.get('budget_results', ''))}

Draft Itinerary:
{_truncate(state.get('itinerary', ''), max_chars=ITINERARY_CONTEXT_CHARS)}

Format the final answer beautifully using these sections:
{_final_sections(state.get('selected_agents', []))}

Important:
- Be clear and practical.
- If flights are included, mention that ticket prices are estimates, not live fares.
- Do not invent details for a section that has no data.
- Keep the response useful for real travel planning, and under 700 words.
- Keep the amounts from the draft, and correct anything else that breaks the
  accuracy rules.
{_planning_rules()}"""

    response = invoke_llm(
        [
            SystemMessage(
                content="You are a professional AI travel booking assistant."
            ),
            HumanMessage(content=final_prompt),
        ],
        max_tokens=PLAN_MAX_TOKENS,
    )

    answer = fix_totals(response.content)
    return {
        "final_response": answer,
        "messages": [AIMessage(content=answer)],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# =========================
# Answer Agent - replies to questions that do not need a full plan
# =========================
def answer_agent(state: TravelState):
    prompt = f"""
Answer the user's travel question directly.

Question:
{state['user_query']}

Flights:
{_truncate(state.get('flight_results', ''), max_chars=3000)}

Hotels:
{_truncate(state.get('hotel_results', ''), max_chars=3000)}

Weather:
{_truncate(state.get('weather_results', ''), max_chars=3000)}

Budget:
{_truncate(state.get('budget_results', ''), max_chars=3000)}

Answer only what was asked, in under 200 words, starting with the answer itself.
Do not add an itinerary, a budget or other topics the user did not ask about.
{_planning_rules()}"""

    response = invoke_llm(
        [
            SystemMessage(content="You are a concise travel assistant."),
            HumanMessage(content=prompt),
        ]
    )
    answer = fix_totals(response.content)

    return {
        "final_response": answer,
        "messages": [AIMessage(content=answer)],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# =========================
# Dynamic Supervisor Routing
# =========================
ROUTE_MAP = {
    "guardrail_blocked": "guardrail_blocked",
    "flight_agent": "flight_agent",
    "hotel_agent": "hotel_agent",
    "weather_agent": "weather_agent",
    "budget_agent": "budget_agent",
    "itinerary_agent": "itinerary_agent",
    "answer_agent": "answer_agent",
}


def _last_step(state: TravelState) -> str:
    """The step that follows the specialists."""
    is_question = state.get("request_type") == "question"
    return "answer_agent" if is_question else "itinerary_agent"


def _selected_agents(state: TravelState) -> list[str]:
    selected = state.get("selected_agents", [])
    return [agent for agent in AGENT_ORDER if agent in selected]


def route_from_supervisor(state: TravelState) -> str:
    if not state.get("guardrail_allowed", True):
        return "guardrail_blocked"

    selected = _selected_agents(state)
    return selected[0] if selected else _last_step(state)


def route_after_review(state: TravelState) -> str:
    """Finish when approved, otherwise redraft with the user's feedback."""
    return "final_agent" if state.get("approved", False) else "itinerary_agent"


def route_after_agent(current_agent: str):
    def route(state: TravelState) -> str:
        selected = _selected_agents(state)
        current_index = AGENT_ORDER.index(current_agent)

        for next_agent in AGENT_ORDER[current_index + 1 :]:
            if next_agent in selected:
                return next_agent

        return _last_step(state)

    return route


# =========================
# Build Graph
# =========================
graph = StateGraph(TravelState)

graph.add_node("supervisor", supervisor_agent)
graph.add_node("guardrail_blocked", guardrail_blocked_agent)
graph.add_node("flight_agent", flight_agent)
graph.add_node("hotel_agent", hotel_agent)
graph.add_node("weather_agent", weather_agent)
graph.add_node("budget_agent", budget_agent)
graph.add_node("itinerary_agent", itinerary_agent)
graph.add_node("answer_agent", answer_agent)
graph.add_node("human_approval", human_approval_agent)
graph.add_node("final_agent", final_agent)

graph.add_edge(START, "supervisor")
graph.add_conditional_edges("supervisor", route_from_supervisor, ROUTE_MAP)

graph.add_conditional_edges(
    "flight_agent", route_after_agent("flight_agent"), ROUTE_MAP
)
graph.add_conditional_edges(
    "hotel_agent", route_after_agent("hotel_agent"), ROUTE_MAP
)
graph.add_conditional_edges(
    "weather_agent", route_after_agent("weather_agent"), ROUTE_MAP
)
graph.add_conditional_edges(
    "budget_agent", route_after_agent("budget_agent"), ROUTE_MAP
)

graph.add_edge("itinerary_agent", "human_approval")
graph.add_conditional_edges(
    "human_approval",
    route_after_review,
    {"final_agent": "final_agent", "itinerary_agent": "itinerary_agent"},
)
graph.add_edge("final_agent", END)
graph.add_edge("answer_agent", END)
graph.add_edge("guardrail_blocked", END)

# =========================
# PostgreSQL Checkpointer - original persistence kept
# =========================
# Hosted databases such as Neon close idle connections. A single long-lived
# connection would then fail every request until the app is restarted, so use a
# pool that checks each connection before handing it out and reconnects.
_pool = ConnectionPool(
    get_database_url(),
    min_size=1,
    max_size=5,
    check=ConnectionPool.check_connection,
    kwargs={
        "autocommit": True,
        "row_factory": dict_row,
        # Required when connecting through a transaction pooler (PgBouncer).
        "prepare_threshold": None,
    },
    open=True,
)
_pool.wait(timeout=30)

checkpointer = PostgresSaver(_pool)
checkpointer.setup()

travel_graph = graph.compile(checkpointer=checkpointer)


# =========================
# FastAPI-facing helpers
# =========================
def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
    interrupts = result.get("__interrupt__", [])
    if not interrupts:
        return None

    first_interrupt = interrupts[0]
    payload = getattr(first_interrupt, "value", first_interrupt)
    return payload if isinstance(payload, dict) else {"value": payload}


def _serialize_result(
    result: dict[str, Any],
    thread_id: str,
) -> dict[str, Any]:
    messages = result.get("messages", [])
    last_message = messages[-1].content if messages else ""
    answer = result.get("final_response") or last_message
    interrupt_payload = _interrupt_payload(result)

    if interrupt_payload:
        answer = interrupt_payload.get("draft_itinerary") or result.get(
            "itinerary", ""
        )

    return {
        "thread_id": thread_id,
        "answer": answer,
        "requires_approval": interrupt_payload is not None,
        "approval_request": (
            interrupt_payload.get("approval_request", "")
            if interrupt_payload
            else result.get("approval_request", "")
        ),
        "flight_results": result.get("flight_results", ""),
        "hotel_results": result.get("hotel_results", ""),
        "weather_results": result.get("weather_results", ""),
        "budget_results": result.get("budget_results", ""),
        "itinerary": (
            interrupt_payload.get("draft_itinerary", "")
            if interrupt_payload
            else result.get("itinerary", "")
        ),
        "request_type": result.get("request_type", "plan"),
        "selected_agents": result.get("selected_agents", []),
        "trip_constraints": result.get("trip_constraints", {}),
        "supervisor_reasoning": result.get("supervisor_reasoning", ""),
        "guardrail_allowed": result.get("guardrail_allowed", True),
        "guardrail_reason": result.get("guardrail_reason", ""),
        "approved": result.get("approved"),
        "human_feedback": result.get("human_feedback", ""),
        "llm_calls": result.get("llm_calls", 0),
    }


def run_travel_agent(user_input: str, thread_id: str | None = None):
    """Start a new travel-planning run and pause at human approval."""
    if not thread_id:
        thread_id = f"user_{uuid.uuid4().hex}"

    config = {"configurable": {"thread_id": thread_id}}

    result = travel_graph.invoke(
        {
            "messages": [HumanMessage(content=user_input)],
            "user_query": user_input,
            "guardrail_allowed": True,
            "guardrail_reason": "",
            "request_type": "plan",
            "selected_agents": [],
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": "",
            "flight_results": "",
            "hotel_results": "",
            "weather_results": "",
            "budget_results": "",
            "itinerary": "",
            "approval_request": "",
            "approved": False,
            "human_feedback": "",
            "final_response": "",
            "llm_calls": 0,
        },
        config=config,
    )

    return _serialize_result(result, thread_id)


def resume_travel_agent(
    thread_id: str,
    approved: bool,
    feedback: str = "",
):
    """Resume the paused LangGraph thread after human review."""
    if not thread_id:
        raise ValueError("thread_id is required to resume a travel plan.")

    config = {"configurable": {"thread_id": thread_id}}
    result = travel_graph.invoke(
        Command(
            resume={
                "approved": approved,
                "feedback": feedback.strip(),
            }
        ),
        config=config,
    )

    return _serialize_result(result, thread_id)
