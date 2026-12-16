from conftest import ADMIN_KEY, SUPPORT_KEY, auth, chat

NEW_TEAM = {"name": "docs-bot", "description": "Answers questions about our docs",
            "allowed_models": ["fast"], "monthly_budget_usd": 100_000, "requests_per_minute": 30,
            "tokens_per_minute": 20000}


async def test_portal_page_is_served(make_client):
    async with make_client() as c:
        r = await c.get("/admin")
    assert r.status_code == 200 and "Register a team" in r.text
    assert "frame-ancestors 'self' https://huggingface.co" in r.headers["content-security-policy"]


async def test_admin_api_needs_admin_key(make_client):
    async with make_client() as c:
        assert (await c.get("/admin/api/overview")).status_code == 401
        assert (await c.get("/admin/api/overview", headers=auth(SUPPORT_KEY))).status_code == 401
        assert (await c.post("/admin/api/teams", json=NEW_TEAM, headers=auth(SUPPORT_KEY))).status_code == 401


async def test_overview_lists_seed_teams_routes_and_presets(make_client):
    async with make_client() as c:
        r = await c.get("/admin/api/overview", headers=auth(ADMIN_KEY))
    data = r.json()
    assert {t["name"] for t in data["teams"]} == {"support", "intern"}
    assert [t["provider"] for t in data["routes"]["fast"]] == ["p1", "p2", "p3"]
    assert "chatbot" in data["presets"]


async def test_created_team_key_works_and_is_shown_once(make_client):
    async with make_client() as c:
        r = await c.post("/admin/api/teams", json=NEW_TEAM, headers=auth(ADMIN_KEY))
        assert r.status_code == 201
        key = r.json()["api_key"]
        assert key.startswith("gw-docs-bot-") and key not in str(r.json()["team"])
        chat_r = await c.post("/v1/chat/completions", json=chat(), headers=auth(key))
        overview = (await c.get("/admin/api/overview", headers=auth(ADMIN_KEY))).json()
    assert chat_r.status_code == 200
    assert key not in str(overview)  # only the hint is ever shown again


async def test_create_validation(make_client):
    async with make_client() as c:
        bad_name = await c.post("/admin/api/teams", json={**NEW_TEAM, "name": "Bad Name!"}, headers=auth(ADMIN_KEY))
        bad_model = await c.post("/admin/api/teams", json={**NEW_TEAM, "allowed_models": ["gpt-9"]},
                                 headers=auth(ADMIN_KEY))
        dup = await c.post("/admin/api/teams", json={**NEW_TEAM, "name": "support"}, headers=auth(ADMIN_KEY))
        negative = await c.post("/admin/api/teams", json={**NEW_TEAM, "monthly_budget_usd": -1},
                                headers=auth(ADMIN_KEY))
    assert bad_name.status_code == 400 and bad_model.status_code == 400
    assert dup.status_code == 409 and negative.status_code == 400


async def test_update_changes_limits_live(make_client):
    async with make_client() as c:
        await c.patch("/admin/api/teams/support", json={"requests_per_minute": 1}, headers=auth(ADMIN_KEY))
        codes = [(await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))).status_code
                 for _ in range(2)]
    assert codes == [200, 429]


async def test_disable_and_enable(make_client):
    async with make_client() as c:
        await c.patch("/admin/api/teams/support", json={"active": False}, headers=auth(ADMIN_KEY))
        off = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
        await c.patch("/admin/api/teams/support", json={"active": True}, headers=auth(ADMIN_KEY))
        on = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
    assert off.status_code == 403 and off.json()["error"]["code"] == "team_disabled"
    assert on.status_code == 200


async def test_rotate_key_revokes_old_key(make_client):
    async with make_client() as c:
        r = await c.post("/admin/api/teams/support/rotate-key", headers=auth(ADMIN_KEY))
        new_key = r.json()["api_key"]
        old = await c.post("/v1/chat/completions", json=chat(), headers=auth(SUPPORT_KEY))
        new = await c.post("/v1/chat/completions", json=chat(), headers=auth(new_key))
    assert old.status_code == 401 and new.status_code == 200


async def test_unknown_team_is_404(make_client):
    async with make_client() as c:
        r = await c.patch("/admin/api/teams/nobody", json={"active": False}, headers=auth(ADMIN_KEY))
    assert r.status_code == 404


async def test_teams_survive_restart(tmp_path, providers):
    import httpx
    from conftest import make_settings
    from gateway.app import create_app

    settings = make_settings(tmp_path)
    app1 = create_app(settings, providers=providers)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://gw") as c:
        key = (await c.post("/admin/api/teams", json=NEW_TEAM, headers=auth(ADMIN_KEY))).json()["api_key"]
        await c.patch("/admin/api/teams/support", json={"monthly_budget_usd": 123}, headers=auth(ADMIN_KEY))
    app1.state.gateway.teams.close()
    app2 = create_app(settings, providers=providers)  # same database file, YAML seeds must not overwrite edits
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://gw") as c:
        assert (await c.post("/v1/chat/completions", json=chat(), headers=auth(key))).status_code == 200
        teams = {t["name"]: t for t in (await c.get("/admin/api/overview", headers=auth(ADMIN_KEY))).json()["teams"]}
    assert teams["support"]["monthly_budget_usd"] == 123


async def test_estimate(make_client):
    # m1 costs $1/token in test prices: 100 req/day x 30 days x (10+5 tokens) x $1 = $45,000
    body = {"route": "fast", "requests_per_day": 100, "prompt_tokens": 10, "output_tokens": 5}
    async with make_client() as c:
        r = await c.post("/admin/api/estimate", json=body, headers=auth(ADMIN_KEY))
        missing = await c.post("/admin/api/estimate", json={**body, "route": "nope"}, headers=auth(ADMIN_KEY))
    est = r.json()
    assert est["monthly_requests"] == 3000 and est["monthly_tokens"] == 45000
    assert est["expected_monthly_usd"] == 45000.0
    assert [m["cost_per_month_usd"] for m in est["models"]] == [45000.0, 0.0, 0.0]
    assert est["suggested"]["monthly_budget_usd"] == 60000.0  # 45k x 1.25 = 56.25k, rounded up to 60k
    assert est["suggested"]["requests_per_minute"] == 10      # tiny traffic -> the minimum
    assert missing.status_code == 404


def test_admin_key_from_secret_env(tmp_path, monkeypatch):
    from conftest import make_settings
    from gateway.auth import hash_key
    from gateway.config import apply_admin_key_env

    s = make_settings(tmp_path)
    monkeypatch.setenv("GW_ADMIN_KEY", "my-secret")
    apply_admin_key_env(s)
    assert s.admin_key_sha256 == hash_key("my-secret")


def test_public_deploy_without_secret_disables_admin(tmp_path, monkeypatch):
    from conftest import make_settings
    from gateway.config import apply_admin_key_env

    s = make_settings(tmp_path)
    monkeypatch.delenv("GW_ADMIN_KEY", raising=False)
    monkeypatch.setenv("GW_ADMIN_KEY_REQUIRED", "1")
    apply_admin_key_env(s)
    assert s.admin_key_sha256 is None  # the public demo admin key no longer works


async def test_root_redirects_to_portal(make_client):
    async with make_client() as c:
        r = await c.get("/")
    assert r.status_code == 302 and r.headers["location"] == "/admin"


async def test_lite_mode_hides_observability_links(make_client, monkeypatch):
    async with make_client() as c:
        full = (await c.get("/admin")).text
        monkeypatch.setenv("GW_OBSERVABILITY", "0")
        lite = (await c.get("/admin")).text
    assert "/grafana/" in full and "/grafana/" not in lite and "/jaeger/" not in lite
    assert 'href="/docs"' in lite and "Register a team" in lite
