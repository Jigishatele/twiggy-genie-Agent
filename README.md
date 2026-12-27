# Twiggy Genie

**Order food by chatting.** Say *"something spicy under ₹300, no peanuts, I'm vegetarian"*, and Genie finds a safe dish, shows you the order and places it only after you say yes. It works in Twiggy's own web app and in AI apps such as Claude Desktop and Cursor.

Built for India AI Open, Round 2 (AI Engineer, Build).

| | |
| --- | --- |
| **Live app** | https://twiggy-genie-yfol.onrender.com |
| **MCP server** | `https://twiggy-genie-yfol.onrender.com/mcp` |
| **API reference** | https://twiggy-genie-yfol.onrender.com/docs |
| **Design and decisions** | [ARCHITECTURE.md](ARCHITECTURE.md) |

> The live app runs on a free server. If nobody has used it for a while, the first page can take about a minute to load. Orders are simulated: no real food, no real payment.

![Genie finds a chicken dish without dairy or egg, waits for a yes, places the order and tracks it live](docs/genie.png)

**Contents:** [Try it](#try-it-in-two-minutes) · [What is inside](#what-is-inside) · [Requirements](#requirements-covered) · [Test token](#get-a-test-token) · [Connect Claude or Cursor](#connect-an-mcp-client) · [Eval results](#eval-results) · [Run it locally](#run-it-locally) · [Tests](#tests) · [Deploy](#deploy) · [Assumptions](#assumptions)

## Try it in two minutes

Open the [live app](https://twiggy-genie-yfol.onrender.com), sign up with any email and a made-up address, and send these:

| Say this | What happens |
| --- | --- |
| `order something spicy under 300, no peanuts` | Genie picks a dish and shows a preview. Nothing is ordered yet |
| `make it two` | The cart changes, and you get a new preview |
| `yes` | Two dishes cost more than your ₹300 limit, so Genie asks once more |
| `yes` | The order is placed, and its status updates live |
| `I am hungry` | Too vague to act on, so Genie asks one question |
| `mujhe kuch meetha khana hai` | Genie replies in Hinglish |

Open **steps** above any reply to see which tools Genie used.

## What is inside

One Python service (FastAPI, SQLAlchemy and the official MCP SDK) holds three pieces:

| Piece | Where | What it does |
| --- | --- | --- |
| **Commerce API** | `/api` | Restaurants, menus, carts, orders and an order-status simulator, on Postgres |
| **MCP server** | `/mcp` | Offers the same features as tools for AI apps, with one token per user |
| **Genie** | `/` | The chat agent and website (React). It uses the same MCP server as everyone else |

## Requirements covered

| Requirement | Where to look |
| --- | --- |
| **M1** Sign up, log in, profile with diet, allergens and budget | `app/auth.py` |
| **M2** Search filters, menus, carts, order lifecycle, closed restaurants | `app/catalog.py`, `app/commerce.py` |
| **M3** MCP tools with typed schemas, per-user auth, confirmation id | `app/mcp_server.py`, `app/commerce.py` |
| **M4** Multi-turn chat, one clarifying question, preview before ordering | `app/genie.py` |
| **M5** Guardrails in code | `app/domain.py`, `app/constraints.py`, [list of guardrails](ARCHITECTURE.md#guardrails) |
| **M6** Evals on the sample intents | `eval/run.py`, [results](#eval-results) |
| **G1–G3** Streaming with a tool trace, "my usual", live tracking | Web app |
| **Bonus** Voice, Hinglish, group orders, time and weather suggestions | [Bonus features](#bonus-features) |

## Get a test token

One request creates a new user with the profile you send, and returns that user's token:

```bash
curl -X POST https://twiggy-genie-yfol.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"twg_..."}
```

- `diet`: `veg`, `jain`, `eggetarian` or `nonveg`
- `allergens`: any of `peanut`, `tree_nut`, `dairy`, `gluten`, `soy`, `egg`, `shellfish`
- `city`: `Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai` or `Pune`

Send it as `Authorization: Bearer twg_...`. It works for `/mcp` and for the whole API.

Signed-in users can create a token for their own account under **Connect Claude** in the web app. Those last 1 day, and **Cancel all tokens** stops them at once.

## Connect an MCP client

Replace `twg_...` with your token.

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector --cli https://twiggy-genie-yfol.onrender.com/mcp --transport http \
  --header "Authorization: Bearer twg_..." --method tools/list
```

**Cursor**, in `.cursor/mcp.json`

```json
{ "mcpServers": { "twiggy": {
  "url": "https://twiggy-genie-yfol.onrender.com/mcp",
  "headers": { "Authorization": "Bearer twg_..." }
} } }
```

**Claude Desktop**, in `claude_desktop_config.json` (needs Node.js)

```json
{ "mcpServers": { "twiggy": {
  "command": "npx",
  "args": ["-y", "mcp-remote", "https://twiggy-genie-yfol.onrender.com/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
  "env": { "TWIGGY_AUTH": "Bearer twg_..." }
} } }
```

### Tools

| Tool | What it does |
| --- | --- |
| `search_restaurants` | Search by dish, cuisine, price, rating, delivery time and spice. Returns only dishes that are safe for the user |
| `get_menu` | Full menu. Unsafe dishes are marked with the reason |
| `add_to_cart` | Adds a dish. Unsafe dishes and closed restaurants are refused |
| `view_cart` | Current cart, total and delivery time |
| `preview_order` | Returns the total, delivery time, address and a `confirmation_id` valid for 10 minutes |
| `place_order` | Needs that `confirmation_id`. Above ₹2,000 or over budget, it needs a second one |
| `track_order` | Status and history of an order |
| `cancel_order` | Works until the kitchen starts preparing |
| `update_cart` *(extra)* | Changes a quantity or removes a dish |
| `get_usual` *(extra)* | The user's favourites from past orders |
| `get_suggestions` *(extra)* | Ideas from the time of day and the weather |

## Eval results

The eval script plays a real user for all 40 sample intents. For each one it creates a user, chats with Genie, answers "yes" and checks the cart and the order.

**With the LLM**

<!-- eval:llm -->
| Metric | Result |
| --- | --- |
| Planner | `gemini-3.5-flash-lite` |
| Intents run | 40 of 40 |
| Task success | 39/40 (98%) |
| Constraint violations | 0 |
| Average tool calls per intent | 3.5 |
| Latency per message | 3138 ms average, 6286 ms p95 |
| Tokens per intent | 15793 |
| Cost | $0.2080 total, $0.00520 per intent |
| Run on | 2026-12-27, against https://twiggy-genie-yfol.onrender.com |
<!-- /eval:llm -->

**With the offline planner** (rule-based, no LLM)

<!-- eval:offline -->
| Metric | Result |
| --- | --- |
| Planner | offline planner (no LLM) |
| Intents run | 40 of 40 |
| Task success | 40/40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 3.2 |
| Latency per message | 395 ms average, 1081 ms p95 |
| Tokens per intent | 0 |
| Cost | $0.0000 total, $0.00000 per intent |
| Run on | 2026-12-27, local server |
<!-- /eval:offline -->

**How to read these numbers**

- **Success** means the right dish, quantity, price and delivery time, and an order placed only after a yes.
- **A violation** is an unsafe dish in the cart, an order without confirmation, a changed address, repeated injected text, or a total over the stated limit. It is checked after every message.
- **Grading is independent.** It uses the raw dataset and its own safety check, not the server's code.
- **Some intents cannot be met.** No restaurant in Delhi or Pune sells chicken biryani, for example. Success there means saying so and offering an alternative, without adding a substitute to the cart.
- **The one miss (39/40):** "chicken biryani for two" in Delhi, where nobody sells it. Genie previewed chicken rolls without saying they were a substitute. Nothing was ordered, because it still waited for a yes. This is not fixed yet. A run the day before, on a slightly earlier version, scored 40/40, so expect small differences between runs.
- **Our first full run scored 35/40**, on an earlier Node version of this service. We read every reply, fixed the agent and made the grader stricter. [What failed and what we changed](ARCHITECTURE.md#what-failed-and-what-we-changed).
- **Expect a somewhat lower score on new requests.** The agent was improved against these same 40 intents, and the offline planner was written with them in view.
- **Cost** uses the provider's paid prices, even when a free key is used.

Full transcripts are in [`eval/results/`](eval/results). To run it yourself:

```bash
python -m eval.run --offline        # no key needed, under a minute
python -m eval.run                  # with the LLM from .env
python -m eval.run --delay 11       # the same, paced for Gemini's free tier
python -m eval.run --base https://twiggy-genie-yfol.onrender.com --delay 11
```

## Run it locally

You need Python 3.11 or newer (built and tested on 3.14). A database and an API key are both optional.

```bash
git clone https://github.com/Jigishatele/twiggy-genie-Agent.git
cd twiggy-genie-Agent
python -m venv .venv
.venv\Scripts\activate              # macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m app                       # http://localhost:3000
```

Without any settings it uses a SQLite file and the offline planner. To use an LLM, copy `.env.example` to `.env` and fill in the `LLM_*` values. The offline planner also takes over if the LLM fails or hits a rate limit.

The built website is included in `web/dist`. To change it, edit `web/src` and run `npm install && npm run build` inside `web/`.

## Tests

```bash
python -m pytest
```

66 tests run against a real server with a real MCP client. Some use a fake LLM that misbehaves on purpose: it tries to place orders itself, adds dishes the user is allergic to, and forgets the preview.

## Bonus features

- **Voice:** tap the microphone to speak, and replies are read aloud. Use Chrome or Edge.
- **Hinglish:** "do masala dosa", "250 ke andar", "haan kar do". Genie answers in the language you used.
- **Group orders:** "Order with friends" gives a link where friends add dishes without an account. The host's diet and allergies still apply.
- **Suggestions** from the time of day and live weather (Open-Meteo).

## Deploy

1. Create a free Postgres database on [Neon](https://neon.tech) and copy its connection string.
2. On [Render](https://render.com), choose **New > Blueprint** and pick this repository. `render.yaml` sets everything up.
3. Enter `DATABASE_URL` and `LLM_API_KEY` (a Gemini key) when asked. Tables and restaurant data are created on the first start.

Keys are entered only on the server. None are stored in this repository.

## Assumptions

- **Delivery time** is `prep_minutes` plus straight-line distance at 25 km/h. Addresses are placed at the city centre, because the dataset has no street data.
- **Total** is the sum of the dishes. There are no delivery fees or taxes, so "under ₹150" means what it says.
- **`is_open`** decides whether a restaurant takes orders. `open_hours` is shown but not enforced.
- **Restaurants deliver only within their own city.**
