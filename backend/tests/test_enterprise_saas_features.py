import uuid
from unittest.mock import patch
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func

from app import models, security
from app.routers.auth import forgot_limiter, login_limiter, resend_verify_limiter, signup_limiter, verify_limiter
from tests.conftest import TestingSessionLocal, app, clean_tables

client = TestClient(app)


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def set(self, key, value, ex=None):
        self.store[key] = str(value)
        return True

    def get(self, key):
        return self.store.get(key)

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
        return 1

    def incr(self, key):
        val = int(self.store.get(key, 0)) + 1
        self.store[key] = str(val)
        return val

    def expire(self, key, ttl):
        return True


@pytest.fixture(autouse=True)
def setup_teardown():
    signup_limiter.requests.clear()
    login_limiter.requests.clear()
    forgot_limiter.requests.clear()
    verify_limiter.requests.clear()
    resend_verify_limiter.requests.clear()
    db = TestingSessionLocal()
    clean_tables(db)
    db.close()
    yield


def test_email_verification_otp_and_5_attempt_lockout():
    fake_redis = _FakeRedis()
    email = "verify.merchant@example.com"

    with patch("app.routers.auth.get_redis_client", return_value=fake_redis):
        signup_res = client.post(
            "/api/auth/signup",
            json={
                "email": email,
                "name": "Verify Merchant",
                "password": "Password123!",
                "organization_name": "Verify Silks",
            },
        )
        assert signup_res.status_code == 201, signup_res.text
        signup_body = signup_res.json()
        assert signup_body["user"]["email_verified"] is False
        token = signup_body["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        me_res = client.get("/api/auth/me", headers=headers)
        assert me_res.status_code == 200
        assert me_res.json()["email_verified"] is False

        otp_code = fake_redis.get(f"email_verify:{email}")
        assert otp_code and len(otp_code) == 6

        # 5 wrong attempts invalidate the active OTP
        for _ in range(5):
            bad_res = client.post("/api/auth/verify-email", headers=headers, json={"code": "000000"})
            assert bad_res.status_code == 400
        assert fake_redis.get(f"email_verify:{email}") is None

        # Even original code is now rejected after brute-force lockout
        locked_res = client.post("/api/auth/verify-email", headers=headers, json={"code": otp_code})
        assert locked_res.status_code == 400

        # Resend a fresh code and verify cleanly
        resend_res = client.post("/api/auth/resend-verification", headers=headers)
        assert resend_res.status_code == 200
        fresh_code = fake_redis.get(f"email_verify:{email}")
        assert fresh_code and len(fresh_code) == 6

        ok_res = client.post("/api/auth/verify-email", headers=headers, json={"code": fresh_code})
        assert ok_res.status_code == 200
        assert ok_res.json()["email_verified"] is True

        me_after = client.get("/api/auth/me", headers=headers)
        assert me_after.status_code == 200
        assert me_after.json()["email_verified"] is True


def test_self_serve_delete_account_lifecycle():
    fake_redis = _FakeRedis()
    email = "delete.owner@example.com"

    with patch("app.routers.auth.get_redis_client", return_value=fake_redis):
        signup_res = client.post(
            "/api/auth/signup",
            json={
                "email": email,
                "name": "Delete Owner",
                "password": "Password123!",
                "organization_name": "Temp Boutique",
            },
        )
        assert signup_res.status_code == 201
        token = signup_res.json()["access_token"]
        user_id = signup_res.json()["user"]["id"]
        org_id = signup_res.json()["user"]["organization_id"]
        headers = {"Authorization": f"Bearer {token}"}

    # Reject wrong confirmation word
    bad_confirm = client.request(
        "DELETE",
        "/api/auth/account",
        headers=headers,
        json={"confirmation": "remove", "password": "Password123!"},
    )
    assert bad_confirm.status_code == 400

    # Reject wrong password
    bad_pass = client.request(
        "DELETE",
        "/api/auth/account",
        headers=headers,
        json={"confirmation": "DELETE", "password": "WrongPassword1!"},
    )
    assert bad_pass.status_code == 401

    # Valid account deletion soft-deletes org and removes user row
    ok_del = client.request(
        "DELETE",
        "/api/auth/account",
        headers=headers,
        json={"confirmation": "DELETE", "password": "Password123!"},
    )
    assert ok_del.status_code == 200, ok_del.text
    assert ok_del.json()["status"] == "deleted"

    # Existing JWT immediately stops working
    me_after = client.get("/api/auth/me", headers=headers)
    assert me_after.status_code == 401

    db = TestingSessionLocal()
    db.is_admin = True
    try:
        user_row = db.query(models.User).filter(func.lower(models.User.email) == email).first()
        org_row = db.query(models.Organization).filter(models.Organization.id == org_id).first()
        assert user_row is None
        assert org_row is not None
        assert org_row.deleted_at is not None
        assert org_row.whatsapp_access_token is None
        assert org_row.instagram_access_token is None
        assert str(org_row.id) == org_id
        assert user_id
    finally:
        db.is_admin = False
        db.close()


def test_client_error_and_analytics_event_endpoints():
    err_res = client.post(
        "/api/health/client-error",
        json={
            "message": "TypeError: Cannot read properties of undefined",
            "stack": "at Settings.jsx:10",
            "url": "/settings",
        },
    )
    assert err_res.status_code == 202

    bad_err = client.post("/api/health/client-error", json={"message": ""})
    assert bad_err.status_code == 422

    ev_res = client.post(
        "/api/analytics/events",
        json={"event_name": "signup_completed", "path": "/signup", "properties": {"plan": "free"}},
    )
    assert ev_res.status_code == 202

    bad_ev = client.post(
        "/api/analytics/events",
        json={"event_name": "invalid event name with spaces!!", "path": "/"},
    )
    assert bad_ev.status_code == 400

    oversized_ev = client.post(
        "/api/analytics/events",
        json={
            "event_name": "signup_completed",
            "path": "/",
            "properties": {f"k{i}": i for i in range(25)},
        },
    )
    assert oversized_ev.status_code == 422


def test_password_strength_and_team_account_deletion_guardrails():
    # Weak passwords rejected at schema boundary
    weak_res = client.post(
        "/api/auth/signup",
        json={
            "email": "weak.user@example.com",
            "name": "Weak User",
            "password": "onlyletters",
            "organization_name": "Weak Store",
        },
    )
    assert weak_res.status_code == 422

    fake_redis = _FakeRedis()
    with patch("app.routers.auth.get_redis_client", return_value=fake_redis):
        owner_res = client.post(
            "/api/auth/signup",
            json={
                "email": "team.owner@example.com",
                "name": "Team Owner",
                "password": "Password123!",
                "organization_name": "Team Store",
            },
        )
        assert owner_res.status_code == 201
        owner_token = owner_res.json()["access_token"]
        org_id = owner_res.json()["user"]["organization_id"]
        owner_headers = {"Authorization": f"Bearer {owner_token}"}

        # Dedicated resend-verification rate limit triggers 429 on 4th rapid request
        for _ in range(3):
            ok_resend = client.post("/api/auth/resend-verification", headers=owner_headers)
            assert ok_resend.status_code == 200
        limited_resend = client.post("/api/auth/resend-verification", headers=owner_headers)
        assert limited_resend.status_code == 429

    # Add a staff user inside the same organization
    db = TestingSessionLocal()
    db.is_admin = True
    try:
        staff_user = models.User(
            id=uuid.uuid4(),
            organization_id=org_id,
            email="team.staff@example.com",
            password_hash=security.get_password_hash("StaffPass123!"),
            role="staff",
            name="Staff User",
            email_verified=True,
        )
        db.add(staff_user)
        db.commit()
    finally:
        db.is_admin = False
        db.close()

    # Sole owner cannot delete account while other team members remain (409 Conflict)
    blocked_owner_del = client.request(
        "DELETE",
        "/api/auth/account",
        headers=owner_headers,
        json={"confirmation": "DELETE", "password": "Password123!"},
    )
    assert blocked_owner_del.status_code == 409

    # Staff member can delete their own account without soft-deleting the organization
    staff_login = client.post("/api/auth/login", data={"username": "team.staff@example.com", "password": "StaffPass123!"})
    assert staff_login.status_code == 200
    staff_headers = {"Authorization": f"Bearer {staff_login.json()['access_token']}"}
    staff_del = client.request(
        "DELETE",
        "/api/auth/account",
        headers=staff_headers,
        json={"confirmation": "DELETE", "password": "StaffPass123!"},
    )
    assert staff_del.status_code == 200

    # Organization remains active for the owner
    owner_me = client.get("/api/auth/me", headers=owner_headers)
    assert owner_me.status_code == 200
