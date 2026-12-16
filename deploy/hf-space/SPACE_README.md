---
title: LLM Gateway
emoji: 🛡️
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
short_description: One proxy for every LLM call, with budgets and failover
---

# LLM Gateway: live demo

One proxy that every LLM request goes through. It handles per-team API keys, token-bucket rate
limits, monthly budgets, automatic failover between providers, and full observability.

**Source:** https://github.com/avipluto/llm-gateway

This demo runs the whole stack in one container. **All three providers are mock servers** that speak
the real OpenAI and Anthropic APIs, so no real AI is called and every dollar shown is simulated.
A traffic generator sends requests all the time. Every 10 minutes it takes the mock OpenAI down for
about 4 minutes, so you can watch the gateway fail over to the next provider.

| Path | What |
|---|---|
| `/grafana` | live dashboard: traffic per team, failovers, latency, spend against budget |
| `/jaeger` | traces of single requests, including failed attempts |
| `/prometheus` | raw metrics |
| `/admin` | admin portal (needs the owner's admin key) |
| `/docs` | API reference |

## Try the API

The demo team keys are public, and they reach only the mock providers:

```bash
curl https://aviral1629-llm-gateway.hf.space/v1/chat/completions \
  -H "Authorization: Bearer gw-demo-support-key" \
  -H "Content-Type: application/json" \
  -d '{"model": "fast", "messages": [{"role": "user", "content": "Hello!"}]}'
```

Response headers show the routing decision: `x-gateway-provider`, `x-gateway-failovers`.
The `intern` key (`gw-demo-intern-key`) has a 20 requests a minute limit, so you can hit the rate limiter.
