"""Fake company traffic for the gateway demo.

Three "apps" send requests at the same time:
  support  steady chat traffic on "fast"
  search   steady traffic on "smart"
  intern   a runaway loop that blasts "fast" and hits its rate limit

Timeline (default 120 s):  at 30 s the mock OpenAI goes down, at 75 s it comes back.
Watch Grafana (http://localhost:3000) while it runs.

    python scripts/demo_traffic.py [--seconds 120] [--no-outage]
    python scripts/demo_traffic.py --forever --scale 0.25   (what the public Space runs)
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import random
import time

import httpx

cfg = {"gateway": "http://127.0.0.1:8000", "mock_openai": "http://127.0.0.1:9001"}
KEYS = {"support": "gw-demo-support-key", "search": "gw-demo-search-key", "intern": "gw-demo-intern-key"}
QUESTIONS = ["Where is my order?", "How do I reset my password?", "Summarize this ticket for me.",
             "Find documents about refunds.", "What is our leave policy?", "Translate 'thank you' to Hindi."]

stats: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)


async def app_loop(client: httpx.AsyncClient, team: str, model: str, per_second: float, stop_at: float) -> None:
    while time.monotonic() < stop_at:
        body = {"model": model, "max_tokens": 60,
                "messages": [{"role": "user", "content": random.choice(QUESTIONS)}]}
        try:
            r = await client.post(f"{cfg['gateway']}/v1/chat/completions", json=body,
                                  headers={"Authorization": f"Bearer {KEYS[team]}"})
            if r.status_code == 200:
                stats[team][f"ok via {r.headers.get('x-gateway-provider')}"] += 1
            else:
                stats[team][f"{r.status_code} {r.json().get('error', {}).get('code', '')}"] += 1
        except httpx.HTTPError as exc:
            stats[team][f"client error {type(exc).__name__}"] += 1
        await asyncio.sleep(random.expovariate(per_second))


async def set_openai(client: httpx.AsyncClient, mode: str) -> None:
    try:
        await client.post(f"{cfg['mock_openai']}/_mock/state", json={"mode": mode})
        print(f"\n>>> mock OpenAI is now {mode.upper()}\n")
    except httpx.HTTPError as exc:
        print(f"could not reach mock OpenAI: {exc!r}")


async def outage(client: httpx.AsyncClient, start: float, down_at: float, up_at: float) -> None:
    await asyncio.sleep(max(0, start + down_at - time.monotonic()))
    await set_openai(client, "down")
    await asyncio.sleep(max(0, start + up_at - time.monotonic()))
    await set_openai(client, "ok")


async def reporter(start: float, stop_at: float, every: float = 10) -> None:
    while time.monotonic() < stop_at:
        await asyncio.sleep(every)
        print(f"--- t={time.monotonic() - start:5.0f}s")
        for team in KEYS:
            print(f"  {team:8} " + ", ".join(f"{k}: {v}" for k, v in sorted(stats[team].items())))


async def run_cycle(client: httpx.AsyncClient, seconds: int, scale: float, outage_on: bool,
                    report_every: float) -> None:
    start = time.monotonic()
    stop_at = start + seconds
    await set_openai(client, "ok")
    tasks = [app_loop(client, "support", "fast", 3 * scale, stop_at),
             app_loop(client, "search", "smart", 2 * scale, stop_at),
             app_loop(client, "intern", "fast", 2 * max(scale, 0.5), stop_at),  # always above its 20/min limit
             reporter(start, stop_at, report_every)]
    if outage_on:
        tasks.append(outage(client, start, seconds * 0.25, seconds * 0.625))
    await asyncio.gather(*tasks)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=120, help="length of one run (one cycle with --forever)")
    parser.add_argument("--no-outage", action="store_true")
    parser.add_argument("--forever", action="store_true", help="repeat 10-minute cycles, each with an outage")
    parser.add_argument("--scale", type=float, default=1.0, help="multiply every app's request rate")
    parser.add_argument("--gateway", default=cfg["gateway"])
    parser.add_argument("--mock-openai", default=cfg["mock_openai"])
    args = parser.parse_args()
    cfg.update(gateway=args.gateway.rstrip("/"), mock_openai=args.mock_openai.rstrip("/"))

    async with httpx.AsyncClient(timeout=60) as client:
        if args.forever:
            await asyncio.sleep(15)  # let the gateway and mocks start
            while True:
                await run_cycle(client, 600, args.scale, not args.no_outage, report_every=120)
        await run_cycle(client, args.seconds, args.scale, not args.no_outage, report_every=10)
    print("\nDone. Final counts:")
    for team in KEYS:
        print(f"  {team:8} " + ", ".join(f"{k}: {v}" for k, v in sorted(stats[team].items())))


if __name__ == "__main__":
    asyncio.run(main())
