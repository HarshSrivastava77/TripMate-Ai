<h1 align="center">✈️ TripMate AI</h1>

<p align="center">
  <strong>A team of AI agents that plans your trip, and lets you approve it before it's final.</strong>
</p>

<p align="center">
  <a href="https://github.com/HarshSrivastava77/TripMate-Ai/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/HarshSrivastava77/TripMate-Ai/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11--3.13-3776AB?logo=python&logoColor=white">
  <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-multi--agent-1C3C3C">
  <img alt="MCP" src="https://img.shields.io/badge/Tools-MCP-6E56CF">
  <img alt="FastAPI" src="https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="License" src="https://img.shields.io/badge/License-Apache--2.0-green">
</p>

<p align="center">
  <a href="https://tripmate-ai-17hy.onrender.com"><strong>🚀 Try the live demo</strong></a>
  <br>
  <sub>Free hosting: the first load can take about a minute, and a plan can take a few minutes.</sub>
</p>

![TripMate AI home page with a Goa trip request](assets/screenshot.png)

Describe a trip in one sentence. A supervisor agent decides which specialists are
needed, they gather the details, and you review the draft: approve it, or send it
back with feedback until you're happy. Ask a simple question instead, and you get a
short answer.

**Try asking:**

- `Plan a 3-day Goa trip from Delhi for 2 people under ₹40,000 with budget hotels.`
- `Which airlines fly from Delhi to Singapore, and how long does it take?` (a question, so it gets a short answer instead of a plan)
- `Write me a poem about cats.` (blocked by the guardrail)

## Features

- **Supervisor routing**: runs only the specialists a request needs (flight, hotel, weather, budget)
- **Input guardrail**: stops off-topic or harmful requests before any specialist runs
- **Human in the loop**: approve the draft, or request changes as many times as you like
- **Direct answers**: simple questions get a short reply, without a plan or approval step
- **Checked totals**: code adds up each budget table and corrects the model when it is wrong
- **PDF download**: save the plan with clean page breaks
- **Tools over MCP**: hotel search (Tavily), weather (a custom OpenWeather server) and airport data (AviationStack)
- **Keeps going when something fails**: optional fallback API keys, retries and automatic database reconnects
- **Saved conversations**: LangGraph stores each planning thread in PostgreSQL

## How it works

```mermaid
flowchart TD
    A([Your request]) --> S["Supervisor<br/>guardrail check + routing"]
    S -- Off-topic --> X([Polite refusal])
    S -- Travel request --> SP
    subgraph SP["Specialists: only the selected ones, one after another"]
        direction LR
        F[✈️ Flight] --> H[🏨 Hotel] --> W[🌦️ Weather] --> B[💰 Budget]
    end
    SP -- Question --> Q[Answer agent] --> Y([Short answer])
    SP -- Trip plan --> I[🗓️ Itinerary agent]
    I --> R{Your review}
    R -- Request changes --> I
    R -- Approve --> Z[Final response agent]
    Z --> O([Final plan])
```

The graph pauses at your review and saves its state in PostgreSQL. Your decision
resumes the same thread: approval writes the final plan, and feedback goes back to
the itinerary agent, which revises the draft and asks you again.

### Design decisions

- **Code does the arithmetic.** In testing, the model added up one budget about ₹40,000
  too low. `totals.py` now recalculates the totals. When a table is unclear, for example
  because it contains price ranges, it is left unchanged instead of guessed.
- **A person approves every plan.** The model can get local details wrong, such as travel
  times, so a draft only becomes final after a review.
- **Questions skip the plan.** Asking which airlines fly a route should not produce a
  five-day itinerary, so the supervisor separates questions from trip requests.

## Tech stack

| Layer | Technology |
|---|---|
| Agent workflow | LangGraph |
| Language model | `openai/gpt-oss-120b` on Groq |
| Tools | Model Context Protocol (MCP): Tavily, AviationStack, custom OpenWeather server |
| Backend | FastAPI, Uvicorn |
| Persistence | PostgreSQL (LangGraph checkpointer) |
| Frontend | Jinja2, vanilla JavaScript, CSS |
| Delivery | Docker, GitHub Actions, Render |

## Run it locally

### 1. What you need

- **Python 3.11, 3.12 or 3.13.** Some pinned packages have no builds for newer versions.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, which provides `uvx` to start the AviationStack server.
- **A PostgreSQL database.** A free [Neon](https://neon.tech) database works.
- **Free API keys** for [Groq](https://console.groq.com), [Tavily](https://tavily.com), [AviationStack](https://aviationstack.com) and [OpenWeather](https://openweathermap.org/api).

### 2. Install

**Windows (PowerShell)**

```powershell
git clone https://github.com/HarshSrivastava77/TripMate-Ai.git
cd TripMate-Ai
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

**macOS / Linux**

```bash
git clone https://github.com/HarshSrivastava77/TripMate-Ai.git
cd TripMate-Ai
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### 3. Add your keys to `.env`

| Variable | Used for |
|---|---|
| `GROQ_API_KEY` | Every language model call |
| `DATABASE_URL` | Saved conversations; the full `postgresql://...` string, without quotes |
| `TAVILY_API_KEY` | Hotel search |
| `AVIATION_STACK_API_KEY` | Airport data |
| `OPENWEATHER_API_KEY` | Current weather and forecast |

**Optional:** each API key also has a `_FALLBACK` version, such as
`GROQ_API_KEY_FALLBACK`. If a call with the main key fails, the app tries once more
with the fallback. `PORT` changes the port (default `8000`).

`.env` is ignored by Git. Never commit it.

### 4. Start

```bash
python app.py
```

Open <http://127.0.0.1:8000>.

### Or use Docker

```bash
docker build -t tripmate-ai .
docker run -p 8000:8000 --env-file .env tripmate-ai
```

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/travel` | Create a draft plan, or answer a question |
| `POST` | `/api/travel/approve` | Approve the draft or request changes |
| `GET` | `/health` | Confirm the app is running (does not test the API keys) |

**Send a request.** `thread_id` is optional:

```json
{ "message": "Plan a 3-day Goa trip from Delhi for 2 people" }
```

**The response** to a trip request includes the draft and the `thread_id` you need for
the next call (shortened here):

```json
{
  "success": true,
  "thread_id": "user_...",
  "request_type": "plan",
  "requires_approval": true,
  "answer": "...",
  "selected_agents": ["flight_agent", "hotel_agent", "budget_agent", "itinerary_agent"]
}
```

For a question, `request_type` is `question`, `requires_approval` is `false`, and
`answer` is the finished reply.

**Review it.** `feedback` is required when `approved` is `false`, and the response is
then a new draft to review:

```json
{ "thread_id": "user_...", "approved": false, "feedback": "Make it cheaper" }
```

## Tests

The language model and MCP servers are faked, so you don't need any API keys, only a
local PostgreSQL:

```bash
pip install -r requirements-dev.txt
docker run -d --name tripmate-test-db -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:16
ruff check .
pytest
```

Set `TEST_DATABASE_URL` to use another database, but never a shared one: a test closes
its open connections. GitHub Actions runs the same checks on every push.

## Deploy to Render

1. Create a **Web Service** from this repository and choose **Docker**.
2. Add the variables from step 3 above.
3. Deploy, then open `/health` on your new link.

There is no login, so anyone with the link can use up your API quota.

## Limitations

- **Flights are guidance, not live results.** The app has no live schedules or fares, and
  AviationStack's free plan excludes the airport lookup, so flight advice then comes from
  the model's general knowledge.
- **Details can be wrong.** Prices are estimates, and the model sometimes gets travel
  times, airlines or place facts wrong. Confirm everything before you book.
- **Free tiers have limits.** Groq limits tokens per minute, so a plan can take a few
  minutes or ask you to try again.

## Project structure

| Path | Purpose |
|---|---|
| `app.py` | FastAPI routes and web page |
| `backend.py` | LangGraph workflow: supervisor, specialists, answers, review and final plan |
| `config.py` | Settings, language model client and fallback keys |
| `mcp_client.py` | Connections to the MCP servers |
| `totals.py` | Checks and corrects budget totals |
| `custom_weather_mcp_server.py` | MCP server for the OpenWeather API |
| `templates/`, `static/` | Web interface |
| `tests/` | Workflow, API and budget total tests |
| `demo.excalidraw` | Design sketches (open at [excalidraw.com](https://excalidraw.com)) |

## Contributing

Issues and pull requests are welcome.

## License

[Apache License 2.0](LICENSE)

## Author

**Harsh Srivastava** · [@HarshSrivastava77](https://github.com/HarshSrivastava77)
