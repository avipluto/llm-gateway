import json

from prometheus_client.parser import text_string_to_metric_families

from conftest import ADMIN_KEY, INTERN_KEY, SUPPORT_KEY, auth, chat


async def test_happy_path_uses_first_provider(make_client, providers):
    async with make_client() as c:
        r = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "hello from p1"
    assert r.json()["usage"] == {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}
    assert r.headers["x-gateway-provider"] == "p1" and r.headers["x-gateway-failovers"] == "0"


async def test_missing_or_bad_key_is_401(make_client):
    async with make_client() as c:
        assert (await c.post("/v1/chat/completions", json=chat())).status_code == 401
        r = await c.post("/v1/chat/completions", json=chat(), headers=auth("wrong"))
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"


async def test_unknown_and_forbidden_models(make_client):
    async with make_client() as c:
        r404 = await c.post("/v1/chat/completions", json=chat(model="nope"), headers=auth(SUPPORT_KEY))
        r403 = await c.post("/v1/chat/completions", json=chat(), headers=auth(INTERN_KEY))
    assert r404.status_code == 404 and r403.status_code == 403


async def test_fails_over_to_next_provider(make_client, providers):
    providers["p1"].mode = "fail"
    async with make_client() as c:
        r = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
    assert r.status_code == 200 and r.headers["x-gateway-provider"] == "p2"
    assert r.headers["x-gateway-failovers"] == "1"
    assert providers["p1"].calls == 2  # retried once (attempts_per_target=2) before failing over


async def test_open_circuit_skips_provider(make_client, providers):
    providers["p1"].mode = "fail"
    async with make_client() as c:
        await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))  # opens p1's circuit
        calls_before = providers["p1"].calls
        r = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
    assert r.headers["x-gateway-provider"] == "p2"
    assert providers["p1"].calls == calls_before  # not called at all while open


async def test_all_providers_down_is_503(make_client, providers):
    for p in providers.values():
        p.mode = "fail"
    async with make_client() as c:
        r = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
    assert r.status_code == 503 and r.json()["error"]["code"] == "all_providers_failed"


async def test_bad_request_is_not_failed_over(make_client, providers):
    providers["p1"].mode = "bad_request"
    async with make_client() as c:
        r = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
    assert r.status_code == 400 and providers["p2"].calls == 0


async def test_rate_limit_returns_429_with_retry_after(make_client):
    async with make_client(requests_per_minute=2) as c:
        codes = [(await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))) for _ in range(3)]
    assert [r.status_code for r in codes] == [200, 200, 429]
    assert codes[2].json()["error"]["code"] == "rate_limit_exceeded"
    assert int(codes[2].headers["retry-after"]) >= 1


async def test_token_limit_rejects_oversized_request(make_client):
    async with make_client(tokens_per_minute=100) as c:
        r = await c.post("/v1/chat/completions", json=chat(max_tokens=500), headers=auth(SUPPORT_KEY))
    assert r.status_code == 429 and r.json()["error"]["code"] == "request_too_large"


async def test_budget_is_enforced(make_client):
    # m1 costs $1/token in the test prices. One request uses 10+20 tokens = $30; the pre-check
    # estimate for the next one is about $9, and $30 + $9 > $35, so the second is refused.
    async with make_client(monthly_budget_usd=35.0) as c:
        first = await c.post("/v1/chat/completions", json=chat(max_tokens=1), headers=auth(SUPPORT_KEY))
        second = await c.post("/v1/chat/completions", json=chat(max_tokens=1), headers=auth(SUPPORT_KEY))
        usage = await c.get("/admin/usage", headers=auth(ADMIN_KEY))
    assert first.status_code == 200
    assert second.status_code == 429 and second.json()["error"]["code"] == "budget_exceeded"
    support = next(t for t in usage.json()["teams"] if t["team"] == "support")
    assert support["spent_usd"] == 30.0


async def test_streaming_returns_openai_chunks_and_usage(make_client, providers):
    providers["p1"].mode = "fail"  # also proves failover works for streams
    async with make_client() as c:
        r = await c.post("/v1/chat/completions", json=chat(stream=True), headers=auth(SUPPORT_KEY))
    lines = [l[6:] for l in r.text.splitlines() if l.startswith("data: ")]
    assert lines[-1] == "[DONE]"
    chunks = [json.loads(l) for l in lines[:-1]]
    text = "".join(ch["choices"][0]["delta"].get("content", "") for ch in chunks if ch["choices"])
    assert text == "hello from p2"
    assert chunks[-1]["usage"]["total_tokens"] == 13


async def test_admin_endpoints_need_admin_key(make_client):
    async with make_client() as c:
        assert (await c.get("/admin/usage", headers=auth(SUPPORT_KEY))).status_code == 401
        assert (await c.get("/admin/providers", headers=auth(ADMIN_KEY))).status_code == 200


async def test_metrics_exposed(make_client):
    async with make_client() as c:
        await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
        body = (await c.get("/metrics")).text
    samples = {(s.name, tuple(sorted(s.labels.items()))): s.value
               for fam in text_string_to_metric_families(body) for s in fam.samples}
    assert samples[("gateway_requests_total", (("route", "fast"), ("status", "ok"), ("team", "support")))] == 1.0
    assert samples[("gateway_team_budget_usd", (("team", "support"),))] == 10_000.0
