from decimal import Decimal
import hashlib
import hmac
import json
import os
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app import models, security
from app.bsp_service import download_meta_media
from app.database import tenant_var
from app.services.payment_service import create_upi_checkout
from tests.conftest import TestingSessionLocal, app, clean_tables

client = TestClient(app)

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture(autouse=True)
def setup_teardown():
    db = TestingSessionLocal()
    clean_tables(db)
    db.close()
    yield


def _create_org_and_owner(name_prefix: str = "SecStore"):
    digits = "".join([c for c in str(uuid.uuid4().int) if c.isdigit()])[:8]
    db = TestingSessionLocal()
    db.is_admin = True
    tenant_var.set(None)
    db.execute(text("SET LOCAL app.current_tenant = ''"))

    org = models.Organization(
        id=uuid.uuid4(),
        name=f"{name_prefix} {digits}",
        whatsapp_number=f"+9198{digits}",
        whatsapp_phone_number_id=f"pnid_{digits}",
        upi_vpa="secstore@okicici",
        upi_payee_name="Sec Store",
        policies={"operating_mode": "HUMAN_APPROVAL", "shadow_mode": False},
    )
    db.add(org)

    user = models.User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"owner_{digits}@secstore.in",
        password_hash=security.get_password_hash("StrongPass123!"),
        role="owner",
        name=f"Owner {digits}",
    )
    db.add(user)
    db.commit()
    db.refresh(org)
    db.refresh(user)
    db.expunge_all()
    db.close()
    token = security.create_access_token(
        data={"sub": str(user.id), "org_id": str(org.id), "role": user.role}
    )
    return org, user, token


def test_payment_webhook_rejects_underpayment_for_order_ref():
    """Payment webhook must reject underpayments (amount < order.total_amount) with 400."""
    org, _, _ = _create_org_and_owner("Underpay")
    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    qr_path = None
    try:
        prod = models.Product(
            id=uuid.uuid4(),
            organization_id=org.id,
            sku="SEC-SAR-01",
            name="Pure Bridal Silk Saree",
            price=Decimal("12500.00"),
            stock_count=2,
        )
        conv = models.Conversation(
            id=uuid.uuid4(),
            organization_id=org.id,
            customer_phone="+919911223344",
            customer_name="Buyer",
            channel="whatsapp",
            status="AI_ACTIVE",
        )
        db.add_all([prod, conv])
        db.commit()

        checkout = create_upi_checkout(
            db=db,
            org=db.query(models.Organization).filter_by(id=org.id).first(),
            conversation=conv,
            items=[{"product_id": prod.id, "quantity": 1}],
        )
        order_ref = checkout["order_ref"]
        qr_path = checkout["qr_file_path"]
    finally:
        db.close()
        tenant_var.set(None)

    secret = "sec_hmac_secret_789"
    body_dict = {
        "event": "payment.captured",
        "customer_phone": "+919911223344",
        "amount": 1.00,  # Attempted underpayment attack
        "currency": "INR",
        "order_ref": order_ref,
    }
    raw_body = json.dumps(body_dict).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    with patch.object(security.settings, "PAYMENT_WEBHOOK_SECRET", secret):
        res = client.post(
            "/api/webhooks/payments",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Webhook-Signature": f"sha256={sig}"},
        )
    assert res.status_code == 400
    assert "less than order total" in res.json()["detail"]

    db_verify = TestingSessionLocal()
    db_verify.organization_id = org.id
    tenant_var.set(org.id)
    try:
        order = db_verify.query(models.Order).filter_by(order_ref=order_ref).first()
        assert order.status == "payment_sent"
    finally:
        db_verify.close()
        tenant_var.set(None)
        if qr_path and os.path.exists(qr_path):
            os.remove(qr_path)


def test_upload_catalog_image_blocks_svg_xss_and_spoofed_bytes():
    """Image upload must block SVG scripts and non-raster bytes while accepting valid PNG."""
    org, _, token = _create_org_and_owner("UploadSec")

    svg_res = client.post(
        "/api/catalog/upload-image",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("xss.svg", b"<svg onload=alert(1)></svg>", "image/svg+xml")},
    )
    assert svg_res.status_code == 400

    spoof_res = client.post(
        "/api/catalog/upload-image",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("evil.html", b"<script>alert(1)</script>", "image/png")},
    )
    assert spoof_res.status_code == 400

    ok_res = client.post(
        "/api/catalog/upload-image",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("real.png", PNG_1X1, "image/png")},
    )
    assert ok_res.status_code == 201
    filename = ok_res.json()["filename"]
    assert filename.endswith(".png")
    uploaded_path = os.path.join("static", "uploads", filename)
    if os.path.exists(uploaded_path):
        os.remove(uploaded_path)


def test_public_catalog_rls_and_sku_filter():
    """Public catalog resolves under PostgreSQL RLS and supports ?sku= filtering."""
    org, _, _ = _create_org_and_owner("Kanchi Public")
    slug = org.name.lower().replace(" ", "-")
    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    try:
        p1 = models.Product(
            id=uuid.uuid4(),
            organization_id=org.id,
            sku="PUB-001",
            name="Crimson Kanjeevaram",
            price=Decimal("4500.00"),
            stock_count=3,
        )
        p2 = models.Product(
            id=uuid.uuid4(),
            organization_id=org.id,
            sku="PUB-002",
            name="Emerald Silk",
            price=Decimal("6500.00"),
            stock_count=2,
        )
        db.add_all([p1, p2])
        db.commit()
    finally:
        db.close()
        tenant_var.set(None)

    res = client.get(f"/api/catalog/public/products?tenant_slug={slug}&sku=PUB-001")
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 1
    assert items[0]["sku"] == "PUB-001"


def test_media_id_path_traversal_and_cross_tenant_feedback_blocked():
    """Block Meta media_id path traversal and cross-tenant message feedback BOLA."""
    org_a, _, token_a = _create_org_and_owner("TenantA")
    org_b, _, _ = _create_org_and_owner("TenantB")

    with pytest.raises(ValueError, match="Invalid Meta media_id"):
        download_meta_media("../../me/messages", org_a)

    db = TestingSessionLocal()
    db.organization_id = org_b.id
    tenant_var.set(org_b.id)
    try:
        conv_b = models.Conversation(
            id=uuid.uuid4(),
            organization_id=org_b.id,
            customer_phone="+919000000002",
            status="AI_ACTIVE",
        )
        db.add(conv_b)
        db.flush()
        msg_b = models.Message(
            id=uuid.uuid4(),
            conversation_id=conv_b.id,
            sender="ai",
            message_type="text",
            content="Tenant B internal draft",
        )
        db.add(msg_b)
        db.commit()
        msg_b_id = str(msg_b.id)
    finally:
        db.close()
        tenant_var.set(None)

    fb_res = client.post(
        "/api/conversations/feedback",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"message_id": msg_b_id, "product_sku": "SKU-1", "rating": 1},
    )
    assert fb_res.status_code == 404


def test_password_reset_otp_invalidated_after_five_wrong_attempts():
    """Verify brute-force protection deletes the Redis OTP after 5 failed guesses."""
    _, user, _ = _create_org_and_owner("OtpSec")

    forgot_res = client.post("/api/auth/forgot-password", json={"email": user.email})
    assert forgot_res.status_code == 200

    for _ in range(5):
        bad_res = client.post(
            "/api/auth/reset-password",
            json={"email": user.email, "code": "000000", "new_password": "NewPassword123!"},
        )
        assert bad_res.status_code == 400

    # After 5 failed attempts, OTP key must be wiped
    from app.queue import get_redis_client
    r = get_redis_client()
    assert r.get(f"pwd_reset:{user.email.lower()}") is None
