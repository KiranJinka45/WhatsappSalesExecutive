from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import os
import tempfile
import urllib.parse
import uuid
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app import models
from app.ai.draft_pipeline import execute_draft_generation_pipeline
from app.approval_service import approve_draft_atomic
from app.config import settings
from app.database import tenant_var
from app.outbox_dispatcher import dispatch_outbound_message
from app.routers.webhooks import process_message_async
from app.services.payment_service import (
    UPI_RESERVATION_MINUTES,
    build_upi_uri,
    create_upi_checkout,
    generate_upi_qr_png,
    release_expired_upi_reservations,
)
from tests.conftest import TestingSessionLocal, app, clean_tables

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_teardown():
    db = TestingSessionLocal()
    clean_tables(db)
    db.close()
    yield


def _seed_tenant(
    operating_mode: str = "HUMAN_APPROVAL",
    kill_switch: bool = False,
    upi_vpa: str | None = "silkhouse@okicici",
    upi_payee_name: str | None = "Silk House India & Co",
    stock_count: int = 5,
    price: str = "3499.00",
    channel: str = "whatsapp",
):
    digits = "".join([c for c in str(uuid.uuid4().int) if c.isdigit()])[:8]
    db = TestingSessionLocal()
    db.is_admin = True
    tenant_var.set(None)
    db.execute(text("SET LOCAL app.current_tenant = ''"))

    org = models.Organization(
        id=uuid.uuid4(),
        name=f"Kanchi Boutique {digits}",
        whatsapp_number=f"+9198{digits}",
        whatsapp_phone_number_id=f"pnid_{digits}",
        instagram_business_account_id=f"igbiz_{digits}",
        instagram_page_id=f"igpage_{digits}",
        instagram_access_token="mock_ig_token",
        is_instagram_connected=True,
        upi_vpa=upi_vpa,
        upi_payee_name=upi_payee_name,
        policies={
            "operating_mode": operating_mode,
            "shadow_mode": operating_mode == "SHADOW",
            "emergency_kill_switch": kill_switch,
            "refund_requires_owner": True,
            "discount_limit": 0,
            "bulk_threshold": 10,
        },
    )
    db.add(org)

    user = models.User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"owner_{digits}@kanchi.in",
        password_hash="hashed_pw",
        role="owner",
        name=f"Owner {digits}",
    )
    db.add(user)

    product = models.Product(
        id=uuid.uuid4(),
        organization_id=org.id,
        sku=f"KAN-{digits[:4]}",
        name="Kanjeevaram Maroon Silk Saree",
        price=Decimal(price),
        color="Maroon",
        fabric="Silk",
        stock_count=stock_count,
    )
    db.add(product)

    conv = models.Conversation(
        id=uuid.uuid4(),
        organization_id=org.id,
        customer_phone=f"ig_{digits}" if channel == "instagram" else f"+9197{digits}",
        customer_name="Ananya Buyer",
        channel=channel,
        status="AI_ACTIVE",
    )
    db.add(conv)
    db.commit()
    db.refresh(org)
    db.refresh(user)
    db.refresh(product)
    db.refresh(conv)
    db.expunge_all()
    db.close()
    return org, user, product, conv


def test_human_approval_draft_pipeline_and_atomic_drift_enforcement():
    """
    Verify HUMAN_APPROVAL mode creates an ApprovalRequest with accurate stock_snapshot,
    broadcasts new_approval_request SSE, enforces 409 on price/stock drift, and 400 on kill switch.
    """
    org, user, product, conv = _seed_tenant(operating_mode="HUMAN_APPROVAL", stock_count=4, price="4200.00")

    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    try:
        with patch("app.ai.intent_router.generate_content", side_effect=RuntimeError("offline")), patch(
            "app.ai.draft_pipeline.manager.broadcast"
        ) as mock_broadcast, patch(
            "app.ai_service.generate_reply",
            return_value=f"We have {product.name} ({product.sku}) for Rs.4,200.",
        ):
            result = execute_draft_generation_pipeline(
                db=db,
                org=db.query(models.Organization).filter_by(id=org.id).first(),
                conversation=db.query(models.Conversation).filter_by(id=conv.id).first(),
                customer_message_text="Do you have maroon silk sarees?",
            )

        assert result.approval_request_id is not None
        assert result.stock_snapshot.get(product.sku) == 4
        assert result.price_snapshot.get(product.sku) == 4200.0

        broadcast_events = [call.args[1] for call in mock_broadcast.call_args_list]
        assert "new_approval_request" in broadcast_events

        approval = db.query(models.ApprovalRequest).filter_by(id=uuid.UUID(result.approval_request_id)).first()
        assert approval is not None
        assert approval.status == "WAITING_APPROVAL"
        assert approval.stock_snapshot[product.sku] == 4

        # 1) Simulate price drift -> 409 Conflict
        prod_row = db.query(models.Product).filter_by(id=product.id).first()
        prod_row.price = Decimal("4999.00")
        db.commit()

        with pytest.raises(HTTPException) as price_exc:
            approve_draft_atomic(db=db, tenant_id=org.id, approval_id=approval.id, user_id=user.id)
        assert price_exc.value.status_code == 409

        # Restore price, simulate stock dropping to 0 -> 409 Conflict
        prod_row.price = Decimal("4200.00")
        prod_row.stock_count = 0
        db.commit()

        with pytest.raises(HTTPException) as stock_exc:
            approve_draft_atomic(db=db, tenant_id=org.id, approval_id=approval.id, user_id=user.id)
        assert stock_exc.value.status_code == 409
        assert "out of stock" in stock_exc.value.detail.lower()

        # Restore stock, activate kill switch -> 400 Bad Request
        prod_row.stock_count = 4
        org_row = db.query(models.Organization).filter_by(id=org.id).first()
        org_row.policies = {**(org_row.policies or {}), "emergency_kill_switch": True}
        db.commit()

        with pytest.raises(HTTPException) as ks_exc:
            approve_draft_atomic(db=db, tenant_id=org.id, approval_id=approval.id, user_id=user.id)
        assert ks_exc.value.status_code == 400
    finally:
        db.close()
        tenant_var.set(None)


def test_autonomous_webhook_pipeline_creates_outbox_with_idempotency_key():
    """
    Verify inbound message in AUTONOMOUS mode passes through draft_pipeline.py -> approve_draft_atomic,
    creating OutboundMessage with deterministic provider_idempotency_key and dispatching via outbox_dispatcher.
    """
    org, _, product, conv = _seed_tenant(operating_mode="AUTONOMOUS", stock_count=3, price="2999.00")

    with patch("app.ai.intent_router.generate_content", side_effect=RuntimeError("offline")), patch(
        "app.ai_service.classify_intent", return_value="product_search"
    ), patch(
        "app.ai_service.detect_language", return_value={"language": "en", "script": "latin", "confidence": 1.0}
    ), patch("app.ai_service.extract_entities", return_value={"sku": product.sku}), patch(
        "app.ai_service.generate_reply", return_value=f"Yes! {product.name} ({product.sku}) is Rs.2,999."
    ):
        process_message_async(str(org.id), str(conv.id), f"Show me {product.sku}")

    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    try:
        outbox = (
            db.query(models.OutboundMessage)
            .filter(models.OutboundMessage.conversation_id == conv.id)
            .first()
        )
        assert outbox is not None
        assert outbox.status == "PENDING"
        assert outbox.provider_idempotency_key == f"outbox_{outbox.approval_request_id}_v2"

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"messages": [{"id": "wamid.autonomous.001"}]}
        with patch("httpx.Client.post", return_value=mock_resp):
            res = dispatch_outbound_message(db=db, outbox_id=outbox.id)

        assert res["status"] == "sent"
        db.refresh(outbox)
        assert outbox.status == "SENT"
        assert outbox.provider_message_id == "wamid.autonomous.001"
    finally:
        db.close()
        tenant_var.set(None)


def test_npci_upi_uri_encoding_and_qr_generation():
    """Verify NPCI UPI URI enforces cu=INR, 2-decimal amount, URL encoding, and ERROR_CORRECT_H QR PNG."""
    uri = build_upi_uri(
        vpa="store.silk@okicici",
        payee_name="Sri Lakshmi & Sons Silk",
        amount=Decimal("3499.5"),
        note="Order CLY-1234ABCD (Maroon Saree)",
        order_ref="CLY-1234ABCD",
    )
    assert uri.startswith("upi://pay?")
    assert "pa=store.silk@okicici" in uri
    assert f"pn={urllib.parse.quote('Sri Lakshmi & Sons Silk', safe='')}" in uri
    assert "am=3499.50" in uri
    assert "cu=INR" in uri
    assert f"tn={urllib.parse.quote('Order CLY-1234ABCD (Maroon Saree)', safe='')}" in uri
    assert "tr=CLY-1234ABCD" in uri

    with tempfile.TemporaryDirectory() as tmpdir:
        qr_url, qr_path = generate_upi_qr_png(
            upi_uri=uri,
            order_ref="CLY-1234ABCD",
            base_url="https://api.closely.test",
            output_dir=tmpdir,
        )
        assert qr_url == "https://api.closely.test/static/uploads/qr/CLY-1234ABCD.png"
        assert os.path.exists(qr_path)
        assert os.path.getsize(qr_path) > 200


def test_single_sku_15min_inventory_lock_and_expiry_release():
    """
    Verify single-unit SKU lock prevents two buyers from buying the same saree simultaneously,
    and releases the hold automatically once 15 minutes have elapsed without payment.
    """
    org, _, product, buyer1_conv = _seed_tenant(operating_mode="AUTONOMOUS", stock_count=1, price="5500.00")

    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    try:
        buyer2_conv = models.Conversation(
            id=uuid.uuid4(),
            organization_id=org.id,
            customer_phone="+919900001122",
            customer_name="Second Buyer",
            channel="whatsapp",
            status="AI_ACTIVE",
        )
        db.add(buyer2_conv)
        db.commit()
        db.refresh(buyer2_conv)

        org_obj = db.query(models.Organization).filter_by(id=org.id).first()
        conv1_obj = db.query(models.Conversation).filter_by(id=buyer1_conv.id).first()

        # Buyer 1 locks the last saree
        checkout1 = create_upi_checkout(
            db=db,
            org=org_obj,
            conversation=conv1_obj,
            items=[{"product_id": product.id, "quantity": 1}],
            base_url="https://api.closely.test",
        )
        assert checkout1["order_ref"].startswith("CLY-")
        assert "cu=INR" in checkout1["upi_uri"]
        assert checkout1["qr_image_url"].endswith(f"{checkout1['order_ref']}.png")

        prod_row = db.query(models.Product).filter_by(id=product.id).first()
        assert prod_row.stock_count == 0

        # Buyer 2 attempts to lock the same saree while Buyer 1's lock is active -> blocked
        with pytest.raises(ValueError, match="left in stock"):
            create_upi_checkout(
                db=db,
                org=org_obj,
                conversation=buyer2_conv,
                items=[{"product_id": product.id, "quantity": 1}],
                base_url="https://api.closely.test",
            )

        # Backdate Buyer 1's reservation past 15 minutes
        order1 = db.query(models.Order).filter_by(order_ref=checkout1["order_ref"]).first()
        order1.reservation_expires_at = datetime.now(timezone.utc) - timedelta(
            minutes=UPI_RESERVATION_MINUTES + 1
        )
        db.commit()

        # Expired lock is released automatically and Buyer 2 can now check out
        checkout2 = create_upi_checkout(
            db=db,
            org=org_obj,
            conversation=buyer2_conv,
            items=[{"product_id": product.id, "quantity": 1}],
            base_url="https://api.closely.test",
        )
        db.refresh(order1)
        assert order1.status == "expired"
        assert checkout2["order_ref"] != checkout1["order_ref"]
        db.refresh(prod_row)
        assert prod_row.stock_count == 0

        # Clean up generated QR PNGs
        for info in (checkout1, checkout2):
            if os.path.exists(info["qr_file_path"]):
                os.remove(info["qr_file_path"])
    finally:
        db.close()
        tenant_var.set(None)


def test_checkout_intent_and_authenticated_payment_webhook_marks_order_paid():
    """
    Verify purchase intent creates UPI checkout + OutboundMessage QR payload in AUTONOMOUS mode,
    and HMAC-authenticated POST /api/webhooks/payments marks the Order 'paid' and sends receipt.
    """
    org, _, product, conv = _seed_tenant(operating_mode="AUTONOMOUS", stock_count=2, price="3499.00")

    with patch("app.ai.intent_router.generate_content", side_effect=RuntimeError("offline")), patch(
        "app.ai_service.classify_intent", return_value="checkout"
    ), patch(
        "app.ai_service.detect_language", return_value={"language": "en", "script": "latin", "confidence": 1.0}
    ), patch("app.ai_service.extract_entities", return_value={"sku": product.sku}):
        process_message_async(str(org.id), str(conv.id), f"Book this {product.sku} and send payment link")

    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    try:
        order = db.query(models.Order).filter_by(conversation_id=conv.id).first()
        assert order is not None
        assert order.status == "payment_sent"
        assert order.payment_method == "upi"
        assert order.order_ref is not None
        assert "cu=INR" in (order.upi_uri or "")

        outbox = db.query(models.OutboundMessage).filter_by(conversation_id=conv.id).first()
        assert outbox is not None
        assert outbox.media_url == order.qr_image_url

        prod_row = db.query(models.Product).filter_by(id=product.id).first()
        assert prod_row.stock_count == 1
        order_ref = order.order_ref
    finally:
        db.close()
        tenant_var.set(None)

    # Trigger authenticated payment webhook (HMAC-SHA256)
    secret = "test_upi_hmac_secret_123"
    body_dict = {
        "event": "payment.captured",
        "customer_phone": conv.customer_phone,
        "amount": 3499.00,
        "currency": "INR",
        "order_ref": order_ref,
        "payment_id": "UTR9876543210",
    }
    raw_body = json.dumps(body_dict).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    with patch.object(settings, "PAYMENT_WEBHOOK_SECRET", secret), patch(
        "app.services.channel_dispatcher.dispatch_channel_message",
        return_value={"status": "sent", "mock": True},
    ) as mock_confirm_send:
        bad_res = client.post(
            "/api/webhooks/payments",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Webhook-Signature": "sha256=deadbeef"},
        )
        assert bad_res.status_code == 403

        ok_res = client.post(
            "/api/webhooks/payments",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "X-Webhook-Signature": f"sha256={sig}",
            },
        )
        assert ok_res.status_code == 200
        assert ok_res.json()["order_ref"] == order_ref
        mock_confirm_send.assert_called_once()

    db_verify = TestingSessionLocal()
    db_verify.organization_id = org.id
    tenant_var.set(org.id)
    try:
        paid_order = db_verify.query(models.Order).filter_by(order_ref=order_ref).first()
        assert paid_order is not None
        assert paid_order.status == "paid"
        assert paid_order.reservation_expires_at is None
        assert paid_order.payment_id == "UTR9876543210"

        # Verify subsequent expiry sweeper will NOT restore stock for a paid order
        released = release_expired_upi_reservations(db_verify, org_id=org.id)
        assert released == 0
        prod_verify = db_verify.query(models.Product).filter_by(id=product.id).first()
        assert prod_verify.stock_count == 1
    finally:
        db_verify.close()
        tenant_var.set(None)
        qr_local = os.path.join("static", "uploads", "qr", f"{order_ref}.png")
        if os.path.exists(qr_local):
            os.remove(qr_local)
