# LLM Gateway

**Live demo:** https://llm-gateway-bcgv.onrender.com (lite version on Render's free plan, with mock providers.
If it has been idle it sleeps, so the first visit takes about a minute to wake.) Try the API with a public demo key:

```bash
curl https://llm-gateway-bcgv.onrender.com/v1/chat/completions \
  -H "Authorization: Bearer gw-demo-support-key" -H "Content-Type: application/json" \
  -d '{"model": "fast", "messages": [{"role": "user", "content": "Hello!"}]}'
```

One proxy that every LLM request in a company goes through. Apps talk to the gateway
instead of calling OpenAI, Anthropic or Ollama directly, and the gateway:

- **knows who is calling:** each team gets its own API key (stored only as a hash)
- **enforces per-team limits:** token-bucket rate limits (requests/min and tokens/min) and a monthly USD budget
- **keeps apps up:** ordered fallback routes, retries with backoff, and a circuit breaker per provider
- **shows everything:** OpenTelemetry traces (Jaeger), Prometheus metrics and a Grafana dashboard, plus a SQLite usage ledger

It speaks the OpenAI Chat Completions API (including streaming), so any OpenAI SDK works by changing `base_url`.

```
 app (OpenAI SDK) ──► key ─► model allowed? ─► rate limit ─► budget ─► router ──► openai
                                                                         │  failover ──► anthropic
                                                                         │  failover ──► ollama
                                                                         ▼
                                                      ledger · Prometheus · OpenTelemetry
```

## Watch: how it works in 50 seconds

[![LLM Gateway explainer: one request travels through a cardboard mailroom](docs/explainer-poster.jpg)](https://github.com/avipluto/llm-gateway/raw/main/docs/llm-gateway-explainer.mp4)

One request, *"Where is my order?"*, goes through the gateway: its key is checked, the intern's flood is rate-limited,
the budget is checked, OpenAI fails over to Anthropic, and the cost is written to the ledger.
Click the picture to play or download ([docs/llm-gateway-explainer.mp4](https://github.com/avipluto/llm-gateway/raw/main/docs/llm-gateway-explainer.mp4)).

<sub>Sound effects from Openverse/Freesound: "Metal Clank 1" by JustInvoke (CC BY 4.0); the others are CC0. Music from the HeyGen catalog.</sub>

## Run it for free

Everything works without paid API keys: `openai` and `anthropic` point at **mock providers**
that speak the real APIs and can be switched off on demand. `ollama` is real and runs locally.

### With Docker (full stack)

```powershell
ollama pull qwen2.5:3b          # the last-resort local fallback
docker compose up --build -d
python scripts/demo_traffic.py  # 2 minutes of fake company traffic, with an OpenAI outage in the middle
start http://localhost:8000      # everything is linked from here
```

Everything is at one address: **http://localhost:8000**. It opens the admin portal, and its top bar
links to every other tool:

| Path | What |
|---|---|
| `/admin` | admin portal: teams, keys, budgets, cost estimator |
| `/v1/...` | the OpenAI-compatible API that apps call |
| `/grafana` | live dashboard: traffic, failovers, spend |
| `/jaeger` | traces: a timeline of each request (service `llm-gateway`) |
| `/prometheus` | raw metrics and queries |
| `/docs` | interactive API reference |

A small Caddy proxy ([observability/Caddyfile](observability/Caddyfile)) is the front door that sends each
path to the right container. The mock providers keep their own ports (9001 and 9002) so the demo can switch
them on and off.

### Without Docker

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python -m mock_provider.server --name mock-openai --port 9001      # terminal 1
.\.venv\Scripts\python -m mock_provider.server --name mock-anthropic --port 9002   # terminal 2
.\.venv\Scripts\python -m gateway                                                  # terminal 3
```

Without Redis the rate limiter runs in memory (fine for one process). Without Docker there is no
Grafana, Jaeger or Prometheus, so those links in the portal won't work.

## Deploy to Render (free, lite)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/avipluto/llm-gateway)

[render.yaml](render.yaml) deploys a **lite** version ([deploy/render/](deploy/render/)) that fits Render's free web
service (512 MB RAM, 0.1 CPU). It includes the gateway, the admin portal and the API, with three mock providers in one
process. Grafana, Prometheus and Jaeger are left out because they need more memory, and the portal hides their links.

1. On Render: **New → Blueprint**, then pick this repository (or use the button above).
2. When asked for `GW_ADMIN_KEY`, enter a secret you choose. It is the admin portal's sign-in key.
   Without it the portal stays locked, and the demo admin key in this repo never works on a public deploy.

Tested locally under the same limits (`docker run --memory=512m --cpus=0.1 ...`): about 95 MB of memory, ready
in about 45 seconds. Free services sleep after 15 minutes without visitors, so the first request after a pause
waits for that start-up. Data lives in `/tmp` and resets when the service restarts.

## Deploy to Hugging Face Spaces

[deploy/hf-space/](deploy/hf-space/) packs the whole stack into one container: Caddy, the gateway,
three mock providers, Prometheus, Grafana, Jaeger and an always-on demo traffic generator. Docker Spaces
need a Hugging Face PRO plan; the same image runs on any host that runs one Docker container.

```powershell
pip install huggingface_hub
hf auth login                              # once, with a token that can write
python deploy/hf-space/publish.py          # creates or updates <you>/llm-gateway from the last commit
```

Then, in the Space's **Settings → Variables and secrets**, add a secret named `GW_ADMIN_KEY` with an admin key
you choose. Without it the public deployment keeps the admin portal locked (`GW_ADMIN_KEY_REQUIRED=1`),
so the demo admin key in this repo never works there. Grafana is read-only for visitors, and its login is
switched off. Data lives in `/tmp`, so a restart of the Space starts with an empty ledger.

To test the image locally: `docker build -f deploy/hf-space/Dockerfile -t llm-gateway-space .` and
`docker run -p 127.0.0.1:7860:7860 -e GW_ADMIN_KEY=<secret> llm-gateway-space`, then open http://localhost:7860.

## Admin portal

Open **http://localhost:8000** and sign in with the admin key (`gw-demo-admin-key` in the demo config).

- **Teams:** every team with its allowed models, spend against budget, limits and key hint. You can edit a team, issue a new key (the old one stops working at once), or disable and enable it.
- **Register a team** in four steps:
  1. What they are building: a name, plus a use-case preset (chatbot, summarizer, RAG search, classifier, content generation, coding assistant) that fills in typical token sizes.
  2. Which model: each option shows its price and fallback chain.
  3. How much they will use it: requests per day and tokens in and out give a **live cost estimate** for every model in the route, with the expected cost, the worst case and the assumptions behind them.
  4. Budget and limits are pre-filled from the estimate and can be edited. **Create** shows the API key once, with a ready-to-paste code snippet.

Teams from `gateway.yaml` are seeds. They are copied into the database on first start, and after that the
portal is the source of truth, so changes survive restarts. Changes to budgets, limits and models apply
to the next request without a restart.

## Use it

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="gw-demo-support-key")
reply = client.chat.completions.create(model="fast", messages=[{"role": "user", "content": "Hi!"}])
print(reply.choices[0].message.content)
```

Response headers say what happened: `x-gateway-provider`, `x-gateway-model`, `x-gateway-failovers`.

| Endpoint | Who | What |
|---|---|---|
| `POST /v1/chat/completions` | team key | chat, streaming or not |
| `GET /v1/models` | team key | the model aliases this team may use |
| `GET /admin` | anyone (all its API calls need the admin key) | the admin portal |
| `GET /admin/api/overview` | admin key | teams with spend, routes with prices, provider state and presets |
| `POST /admin/api/teams` | admin key | register a team; the response holds its key, shown only once |
| `PATCH /admin/api/teams/{name}` | admin key | change description, models, budget, rpm, tpm or active |
| `POST /admin/api/teams/{name}/rotate-key` | admin key | issue a new key and revoke the old one |
| `POST /admin/api/estimate` | admin key | monthly cost estimate and suggested limits for a usage pattern |
| `GET /admin/usage` | admin key | this month's spend per team, and a breakdown by provider and model |
| `GET /admin/providers` | admin key | circuit-breaker state per provider |
| `GET /metrics` | anyone (keep it internal) | Prometheus metrics |
| `GET /healthz` | anyone | liveness |

Errors use OpenAI's error format: `401 invalid_api_key`, `403 model_not_allowed`, `404 model_not_found`,
`429 rate_limit_exceeded` (with `Retry-After`), `429 request_too_large`, `429 budget_exceeded`,
`403 team_disabled`, `503 all_providers_failed`.

### Break things on purpose

```powershell
# OpenAI goes down: traffic moves to Anthropic, the breaker opens, users see no errors
curl -X POST localhost:9001/_mock/state -H "Content-Type: application/json" -d '{\"mode\":\"down\"}'
# modes: ok | down (503) | error (500, with error_rate 0..1) | slow (hangs past the timeout)
curl -X POST localhost:9001/_mock/state -H "Content-Type: application/json" -d '{\"mode\":\"ok\"}'
```

## Configure

Everything is in [config/gateway.yaml](config/gateway.yaml):

- **providers:** where each provider lives, and its key
- **routes:** model aliases (`fast`, `smart`, `local`) and their ordered fallback lists
- **prices:** USD per 1M tokens. The numbers are examples: check current pricing.
- **teams:** seed teams (key hash, allowed aliases, monthly budget, rpm and tpm). Add more in the admin portal.
- **retry** and **circuit:** tune how failover behaves

New team key: `python scripts/new_key.py <team>` prints the key and the hash to paste into the config.
**The demo keys in the config are public: replace them for any real use.**

To use the real APIs instead of the mocks, set environment variables (they are prefixed `GW_` so they
never pick up SDK variables like `ANTHROPIC_BASE_URL` that may already be set on your machine):

```powershell
$env:GW_OPENAI_BASE_URL = "https://api.openai.com/v1";  $env:GW_OPENAI_API_KEY = "sk-..."
$env:GW_ANTHROPIC_BASE_URL = "https://api.anthropic.com"; $env:GW_ANTHROPIC_API_KEY = "sk-ant-..."
```

Check the model names in `routes` against each provider's current model list.

## How it works

| Piece | File | Notes |
|---|---|---|
| API and pipeline | [gateway/app.py](gateway/app.py) | key → model check → rate limit → budget → router → ledger + metrics |
| Token buckets | [gateway/ratelimit.py](gateway/ratelimit.py) | Two buckets per team. Tokens are reserved from an estimate (prompt plus `max_tokens`), then the unused part is refunded once the real count is known. Redis buckets use one Lua script, so many gateway replicas share limits atomically. If Redis is down the limiter **fails open** (counted in `gateway_limiter_backend_errors_total`). |
| Budgets and ledger | [gateway/budget.py](gateway/budget.py) | Every request is stored with its real tokens and cost. The monthly budget is checked before sending. It is a soft limit: requests already in flight can overshoot it slightly. |
| Routing | [gateway/router.py](gateway/router.py) | Retries with exponential backoff, then fails over. Bad requests (400/404/422) are not failed over. Breaker: closed → open after N failures → half-open trial after the cooldown. Streams can fail over only until the first chunk is sent. |
| Providers | [gateway/providers/](gateway/providers/) | OpenAI-compatible (also used for Ollama) and Anthropic, which translates system prompts, role merging, stop sequences and stream events |
| Teams | [gateway/teams.py](gateway/teams.py) | SQLite team registry. Only key hashes and a display hint are stored. |
| Admin portal | [gateway/admin.py](gateway/admin.py), [gateway/admin_ui/index.html](gateway/admin_ui/index.html) | Admin API and a single static page (no build step, no CDN). The page sends a strict CSP and builds its DOM with `textContent`, so team descriptions can't inject HTML. |
| Cost estimator | [gateway/estimate.py](gateway/estimate.py) | Use-case presets, monthly cost per model in the route, suggested budget (+25 %, rounded) and rpm/tpm (8-hour day, 3x peaks) |
| Telemetry | [gateway/telemetry.py](gateway/telemetry.py) | Prometheus metrics. Traces go over OTLP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set: one `gateway.chat` span per request, with a `provider.attempt` child per try. |
| Dashboard | [scripts/build_dashboard.py](scripts/build_dashboard.py) | Generates the Grafana JSON |

## Tests

```powershell
.\.venv\Scripts\python -m pytest -q
```

The tests cover token buckets, the circuit breaker, failover, open-circuit skipping, all providers down,
no failover on bad requests, rate limits, budgets, streaming, admin auth, metrics and the Anthropic
translation.

## Known limits / next steps

- The budget spend cache is per process. For several replicas, keep spend in Redis.
- Token estimates before sending use about 4 characters per token. Billing uses the provider's real counts.
- No tool or function calling, and no image input passthrough yet.
- The admin key is a single shared secret, with no per-admin accounts or audit log yet.
