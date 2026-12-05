import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def get_test_settings(tmp_path) -> Settings:
    return Settings(
        node_env="test",
        database_path=str(tmp_path / "test.sqlite"),
        admin_password="test-password-12345",
        session_secret="super-secret-key-that-is-at-least-32-chars-long",
    )


def test_analytics_requires_auth(tmp_path):
    app = create_app(get_test_settings(tmp_path))
    client = TestClient(app)
    response = client.get("/v1/analytics/trinkow")
    assert response.status_code == 401


def test_analytics_returns_overview_for_authenticated_admin(tmp_path):
    app = create_app(get_test_settings(tmp_path))
    client = TestClient(app)

    # Login first
    login_resp = client.post(
        "/v1/auth/login",
        json={"email": "admin@triworkster.com", "password": "test-password-12345"},
    )
    assert login_resp.status_code == 200

    # Request analytics
    response = client.get("/v1/analytics/trinkow?time_range=7d")
    assert response.status_code == 200
    data = response.json()
    assert "screens" in data
    assert "paywall" in data
    assert "recentEvents" in data
    assert "config" in data
    assert len(data["screens"]) > 0
    assert len(data["paywall"]["steps"]) == 4


def test_trinkow_users_requires_auth(tmp_path):
    app = create_app(get_test_settings(tmp_path))
    client = TestClient(app)
    response = client.get("/v1/analytics/trinkow/users")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_trinkow_users_list_and_password_auth(tmp_path):
    settings = get_test_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    # Login
    login_resp = client.post(
        "/v1/auth/login",
        json={"email": "admin@triworkster.com", "password": "test-password-12345"},
    )
    assert login_resp.status_code == 200

    # Mock trinkow_admin_service methods
    fake_list = {
        "items": [
            {
                "id": "user-123",
                "email": "tester@example.com",
                "provider": "eposta",
                "created_at": "2026-11-21T10:00:00Z",
                "is_today": True,
                "suspended": False,
                "premium": {
                    "active": True,
                    "lifetime": False,
                    "expires_at": "2026-12-01T00:00:00Z",
                    "product": "trinkow_premium",
                    "store": "play_store",
                    "environment": "PRODUCTION",
                },
            }
        ],
        "total_users": 1,
        "today_users": 1,
        "premium_users": 1,
        "suspended_users": 0,
        "page": 1,
        "limit": 20,
        "total_pages": 1,
    }

    async def mock_list_users(*args, **kwargs):
        return fake_list

    async def mock_update_status(user_id, askida):
        return {"id": user_id, "suspended": askida}

    async def mock_delete_user(user_id, admin_password):
        from app.modules.analytics.trinkow_admin_service import TrinkowAdminAuthError
        import secrets

        if not secrets.compare_digest(admin_password, settings.admin_password):
            raise TrinkowAdminAuthError("Geçersiz yönetici şifresi.")
        return {"message": "Kullanıcı silindi."}

    app.state.trinkow_admin_service.list_users = mock_list_users
    app.state.trinkow_admin_service.update_user_status = mock_update_status
    app.state.trinkow_admin_service.delete_user = mock_delete_user

    # List users
    resp = client.get("/v1/analytics/trinkow/users")
    assert resp.status_code == 200
    res_data = resp.json()
    assert res_data["total_users"] == 1
    assert res_data["items"][0]["email"] == "tester@example.com"
    assert res_data["items"][0]["is_today"] is True
    assert res_data["items"][0]["premium"]["active"] is True

    # Update status (suspend)
    patch_resp = client.patch(
        "/v1/analytics/trinkow/users/user-123/status",
        json={"askida": True},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["suspended"] is True

    # Delete with wrong password -> 401
    del_fail = client.request(
        "DELETE",
        "/v1/analytics/trinkow/users/user-123",
        json={"adminPassword": "wrong-password-999"},
    )
    assert del_fail.status_code == 401
    assert "Geçersiz yönetici şifresi" in del_fail.json()["message"]

    # Delete with correct password -> 200
    del_ok = client.request(
        "DELETE",
        "/v1/analytics/trinkow/users/user-123",
        json={"adminPassword": "test-password-12345"},
    )
    assert del_ok.status_code == 200
    assert "Kullanıcı silindi" in del_ok.json()["message"]


def test_kocumbenim_analytics_requires_auth(tmp_path):
    app = create_app(get_test_settings(tmp_path))
    client = TestClient(app)
    assert client.get("/v1/analytics/kocum-benim").status_code == 401
    assert client.get("/v1/analytics/kocum-benim/users").status_code == 401


def test_kocumbenim_analytics_overview_and_persistent_config(tmp_path):
    settings = get_test_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    login_resp = client.post(
        "/v1/auth/login",
        json={"email": "admin@triworkster.com", "password": "test-password-12345"},
    )
    assert login_resp.status_code == 200

    # Overview returns rich structured payload even before keys are configured
    overview_resp = client.get("/v1/analytics/kocum-benim?time_range=7d")
    assert overview_resp.status_code == 200
    data = overview_resp.json()
    assert data["timeRange"] == "7d"
    assert "engagement" in data
    assert "premium" in data
    assert "activationFunnel" in data
    assert "dailyTrend" in data
    assert len(data["activationFunnel"]) == 5
    assert len(data["premium"]["steps"]) == 3

    # Save persistent PostHog + RevenueCat config
    cfg_resp = client.post(
        "/v1/analytics/kocum-benim/config",
        json={
            "posthogPersonalApiKey": "phx" + "_test_kocumbenim_key",
            "posthogProjectId": "999111",
            "posthogHost": "https://eu.i.posthog.com",
            "revenuecatSecretKey": "sk" + "_test_rc_key",
        },
    )
    assert cfg_resp.status_code == 200
    cfg = cfg_resp.json()
    assert cfg["posthogConfigured"] is True
    assert cfg["posthogProjectId"] == "999111"
    assert cfg["revenuecatConfigured"] is True

    # Verify persistence across a fresh app instance pointing to the same SQLite DB
    app2 = create_app(settings)
    client2 = TestClient(app2)
    client2.post(
        "/v1/auth/login",
        json={"email": "admin@triworkster.com", "password": "test-password-12345"},
    )
    cfg2 = client2.get("/v1/analytics/kocum-benim/config").json()
    assert cfg2["posthogConfigured"] is True
    assert cfg2["posthogProjectId"] == "999111"
    assert cfg2["revenuecatConfigured"] is True

    # Users endpoint works cleanly when MongoDB is not configured
    users_resp = client.get("/v1/analytics/kocum-benim/users")
    assert users_resp.status_code == 200
    users_data = users_resp.json()
    assert users_data["mongodbConnected"] is False
    assert users_data["items"] == []


def test_kocumbenim_connection_diagnostics(tmp_path):
    settings = get_test_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    login_resp = client.post(
        "/v1/auth/login",
        json={"email": "admin@triworkster.com", "password": "test-password-12345"},
    )
    assert login_resp.status_code == 200

    # Wrong key prefixes return clear diagnostic errors
    res = client.post(
        "/v1/analytics/kocum-benim/config?verify=true",
        json={
            "posthogPersonalApiKey": "phc" + "_wrong_format_unit_test",
            "posthogProjectId": "12345",
            "revenuecatSecretKey": "appl" + "_wrong_format_unit_test",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["posthogConnected"] is False
    assert data["posthogError"] is not None
    assert "phx_" in data["posthogError"]
    assert data["revenuecatConnected"] is False
    assert data["revenuecatError"] is not None
    assert "sk_" in data["revenuecatError"]
    assert data["mongodbConnected"] is False
    assert data["mongodbHint"] is not None

    # Dedicated /test endpoint returns the same diagnostic payload
    test_res = client.post("/v1/analytics/kocum-benim/test")
    assert test_res.status_code == 200
    assert test_res.json()["revenuecatError"] == data["revenuecatError"]


def test_analytics_json_exports_for_both_apps(tmp_path):
    settings = get_test_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    login_resp = client.post(
        "/v1/auth/login",
        json={"email": "admin@triworkster.com", "password": "test-password-12345"},
    )
    assert login_resp.status_code == 200

    # Koçum Benim 7d export with filters
    kb_res = client.get(
        "/v1/analytics/kocum-benim/export?time_range=7d&include_summary=true&include_premium=true&include_event_stream=true&event_filter=paywall&event_limit=100"
    )
    assert kb_res.status_code == 200
    kb_data = kb_res.json()
    assert kb_data["meta"]["app"] == "Kocum Benim"
    assert kb_data["meta"]["filter"]["timeRange"] == "7d"
    assert kb_data["meta"]["filter"]["eventFilter"] == "paywall"
    assert "summary" in kb_data
    assert "premiumAndPaywall" in kb_data
    assert "paywallErrorBreakdown" in kb_data
    assert "eventStream" in kb_data

    # Trinkow custom date range export
    tr_res = client.get(
        "/v1/analytics/trinkow/export?time_range=custom&start_date=2026-11-28&end_date=2026-12-05&include_users_summary=false&event_filter=all&event_limit=200"
    )
    assert tr_res.status_code == 200
    tr_data = tr_res.json()
    assert tr_data["meta"]["app"] == "Trinkow"
    assert tr_data["meta"]["filter"]["timeRange"] == "custom"
    assert tr_data["meta"]["filter"]["startDate"] == "2026-11-28"
    assert tr_data["meta"]["filter"]["endDate"] == "2026-12-05"
    assert "summary" in tr_data
    assert "paywall" in tr_data
    assert "usersSummary" not in tr_data
    assert "eventStream" in tr_data



