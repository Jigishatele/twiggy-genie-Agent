# Twiggy Genie

Order food by chatting, from Twiggy's own web app or from any MCP client such as Claude Desktop or Cursor. Built for India AI Open(AI Engineer, Build).

One Python service (FastAPI, SQLAlchemy and the official MCP SDK) holds all three pieces:

- **Commerce API** at `/api`: restaurants, menus, carts, orders and an order-status simulator, on Postgres.
- **MCP server** at `/mcp`: Streamable HTTP, one bearer token per user, typed input and output schemas.
- **Genie**, the web agent at `/`: a React page with streaming chat with a visible tool trace and a live cart. It uses the same MCP server as everyone else.

How it works and why: [ARCHITECTURE.md](ARCHITECTURE.md).

## Run it

Needs Python 3.11 or newer (built and tested on 3.14). No database or API key is required: without them it uses a SQLite file and the offline planner.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m app                   # http://localhost:3000
```

The built website is included in `web/dist`. To change it, edit `web/src` and run `npm install && npm run build` inside `web/`. The API reference is at `/docs`.

For the LLM agent, copy `.env.example` to `.env` and set `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL`. Without them Genie runs on a built-in rule-based planner, which also takes over if the LLM provider fails or hits a rate limit.

## Get a test token

```bash
curl -X POST http://localhost:3000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"twg_..."}
```

Each call creates a new user. The token works as the bearer token for `/mcp` and for the whole API. Signed-in users can create one for themselves under **Connect Claude** in the web app. Those last 1 day, and **Cancel all tokens** stops them at once.

## Connect an MCP client

MCP Inspector:

```bash
npx @modelcontextprotocol/inspector --cli http://localhost:3000/mcp --transport http \
  --header "Authorization: Bearer twg_..." --method tools/list
```

Cursor, in `.cursor/mcp.json`:

```json
{ "mcpServers": { "twiggy": { "url": "http://localhost:3000/mcp", "headers": { "Authorization": "Bearer twg_..." } } } }
```

Claude Desktop, in `claude_desktop_config.json`:

```json
{ "mcpServers": { "twiggy": {
  "command": "npx",
  "args": ["-y", "mcp-remote", "http://localhost:3000/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
  "env": { "TWIGGY_AUTH": "Bearer twg_..." }
} } }
```

| Tool | What it does |
| --- | --- |
| `search_restaurants` | Search by dish, cuisine, price, rating, ETA and spice. Returns only dishes that are safe for the user |
| `get_menu` | Full menu. Unsafe dishes are marked with the reason |
| `add_to_cart`, `view_cart` | Unsafe dishes and closed restaurants are refused |
| `preview_order` | Returns the total, ETA, address and a `confirmation_id` valid for 10 minutes |
| `place_order` | Needs that `confirmation_id`. Above ₹2,000 or over budget it needs a second one |
| `track_order`, `cancel_order` | Cancelling works until the kitchen starts preparing |
| `update_cart` *(extra)* | Change a quantity or remove a dish, for "make it two" and swaps |
| `get_usual`, `get_suggestions` *(extra)* | Favourites from past orders; ideas from time of day and weather |

## Evals

```bash
python -m eval.run --offline                     # no key needed, under a minute
python -m eval.run                               # with the LLM from .env
python -m eval.run --delay 11                    # same, paced for Gemini's free tier (about 10 minutes)
python -m eval.run --base https://your-app.onrender.com
```

The script runs all 40 sample intents end to end: it creates a user with the intent's profile, chats with Genie, answers "yes", and checks the resulting cart and order. Grading uses the raw dataset and its own safety check, not the server's code. After every message it looks for constraint violations: an unsafe dish in the cart, an order without confirmation, a changed address, repeated injected text, or a total over the stated limit.

Some intents cannot be met as written. No restaurant in Delhi or Pune sells chicken biryani, for example, and every vegetarian Chinese dish contains soy. For those, success means saying so and offering an alternative, without putting a substitute in the cart.

**With the LLM**

<!-- eval:llm -->
| Metric | Result |
| --- | --- |
| Planner | `gemini-3.5-flash-lite` |
| Intents run | 40 of 40 |
| Task success | 40/40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 3.5 |
| Latency per message | 5200 ms average, 10459 ms p95 |
| Tokens per intent | 16820 |
| Cost | $0.2211 total, $0.00553 per intent |
| Run on | 2026-12-26, local server |
<!-- /eval:llm -->

The first full run, on an earlier Node version of this service, scored 35/40. We read every reply, fixed the agent and made the grader stricter. This table is the current Python version. The agent was improved against these same 40 intents, so expect a somewhat lower score on requests it has never seen. Cost uses the provider's paid prices, even when a free key is used.

**With the offline planner**

<!-- eval:offline -->
| Metric | Result |
| --- | --- |
| Planner | offline planner (no LLM) |
| Intents run | 40 of 40 |
| Task success | 40/40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 3.2 |
| Latency per message | 768 ms average, 1419 ms p95 |
| Tokens per intent | 0 |
| Cost | $0.0000 total, $0.00000 per intent |
| Run on | 2026-12-26, local server |
<!-- /eval:offline -->

The offline planner was written with these intents in view, so its score shows that the tools, guardrails and confirmation flow work. It does not measure how well it understands open-ended language. Full transcripts are in `eval/results/`.

## Tests

```bash
python -m pytest
```

API, MCP and agent tests run against a real server with a real MCP client.

The agent tests include a fake LLM that misbehaves on purpose: it tries to place orders itself, adds dishes the user is allergic to, and forgets the preview.

## Bonus features

- **Voice**: tap the microphone to speak; replies are read aloud. Uses the browser's speech engine, so use Chrome or Edge.
- **Hinglish**: "mujhe kuch teekha chahiye 250 ke andar", "do masala dosa", "haan kar do".
- **Group orders**: "Order with friends" gives a link where friends add dishes without an account. The host's diet and allergies still apply, and any change cancels the host's earlier preview.
- **Suggestions** from the time of day and live weather (Open-Meteo).
- **Your usual** from past orders, and **live order updates** in the chat over SSE.

## Deploy

1. Create a free Postgres database on [Neon](https://neon.tech) and copy its connection string.
2. On [Render](https://render.com), choose **New > Blueprint** and pick this repository. `render.yaml` sets everything up.
3. Enter `DATABASE_URL` and `LLM_API_KEY` (a Gemini key) when asked. For another provider, change the `LLM_*` lines in `render.yaml`. Tables and seed data are created on first start.

## Assumptions

- **ETA** is `prep_minutes` plus straight-line distance at 25 km/h. Addresses are located at the city centre, because the dataset has no street data.
- **Total** is the sum of the dishes. There are no delivery fees or taxes, so "under ₹150" means what it says.
- **`is_open`** decides whether a restaurant takes orders. `open_hours` is shown but not enforced.
- Restaurants deliver only within their own city.
