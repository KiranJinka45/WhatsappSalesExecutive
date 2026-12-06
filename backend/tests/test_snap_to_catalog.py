from decimal import Decimal
import os
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app import models, security
from app.database import tenant_var
from app.services.snap_catalog_service import (
    download_and_save_product_media,
    ingest_snap_to_catalog,
)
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


def _create_merchant_tenant(admin_phones=None):
    digits = "".join([c for c in str(uuid.uuid4().int) if c.isdigit()])[:8]
    db = TestingSessionLocal()
    db.is_admin = True
    tenant_var.set(None)
    db.execute(text("SET LOCAL app.current_tenant = ''"))

    org = models.Organization(
        id=uuid.uuid4(),
        name=f"Dharmavaram Weavers {digits}",
        whatsapp_number=f"+9198{digits}",
        whatsapp_phone_number_id=f"pnid_{digits}",
        admin_whatsapp_phones=admin_phones if admin_phones is not None else ["+919988776655"],
        policies={"operating_mode": "HUMAN_APPROVAL", "shadow_mode": False},
    )
    db.add(org)

    user = models.User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"owner_{digits}@weavers.in",
        password_hash="mocked_hash_Secret123!",
        role="owner",
        name=f"Merchant {digits}",
    )
    db.add(user)
    db.commit()
    db.refresh(org)
    db.refresh(user)
    db.expunge_all()
    db.close()
    return org, user


def test_non_admin_customer_photo_routes_to_customer_visual_search():
    """
    Non-admin customer sending a WhatsApp image must route to normal buyer visual search,
    NOT merchant Snap-to-Catalog ingestion (zero privilege escalation).
    """
    org, _ = _create_merchant_tenant(admin_phones=["+919988776655"])

    meta_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba_12345",
                "changes": [
                    {
                        "value": {
                            "metadata": {
                                "display_phone_number": org.whatsapp_number,
                                "phone_number_id": org.whatsapp_phone_number_id,
                            },
                            "contacts": [{"profile": {"name": "Shopper Priya"}}],
                            "messages": [
                                {
                                    "from": "919111222333",  # NOT in admin_whatsapp_phones
                                    "id": f"wamid.cust.{uuid.uuid4()}",
                                    "type": "image",
                                    "image": {
                                        "id": "media_cust_001",
                                        "mime_type": "image/jpeg",
                                        "caption": "Do you have something similar to this saree?",
                                    },
                                }
                            ],
                        }
                    }
                ],
            }
        ],
    }

    with patch("app.routers.webhooks.process_message_async") as mock_buyer_worker, patch(
        "app.services.snap_catalog_service.process_snap_to_catalog_async"
    ) as mock_snap_worker:
        res = client.post("/api/webhooks/whatsapp", json=meta_payload)

    assert res.status_code == 200
    assert res.json()["status"] == "processing"
    mock_buyer_worker.assert_called_once()
    mock_snap_worker.assert_not_called()

    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    try:
        products_count = db.query(models.Product).filter_by(organization_id=org.id).count()
        assert products_count == 0
    finally:
        db.close()
        tenant_var.set(None)


def test_admin_photo_and_caption_ingests_product_with_dual_embeddings():
    """
    Registered admin phone forwarding a saree photo + English/Telugu caption triggers
    Snap-to-Catalog, upserts Product with price/stock/embeddings, and sends confirmation receipt.
    """
    org, _ = _create_merchant_tenant(admin_phones=["+919988776655"])
    created_files = []

    meta_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba_12345",
                "changes": [
                    {
                        "value": {
                            "metadata": {
                                "display_phone_number": org.whatsapp_number,
                                "phone_number_id": org.whatsapp_phone_number_id,
                            },
                            "contacts": [{"profile": {"name": "Store Owner"}}],
                            "messages": [
                                {
                                    "from": "919988776655",  # Matches +919988776655
                                    "id": f"wamid.admin.{uuid.uuid4()}",
                                    "type": "image",
                                    "image": {
                                        "id": "media_admin_silk_001",
                                        "mime_type": "image/png",
                                        "caption": "Dharmavaram pure silk bridal red, gold zari border, 12500, 2 pcs",
                                    },
                                }
                            ],
                        }
                    }
                ],
            }
        ],
    }

    with patch("app.bsp_service.download_meta_media", return_value=PNG_1X1), patch(
        "app.ai_service.get_embedding", return_value=[0.12] * 768
    ), patch("app.ai_service.get_image_embedding", return_value=[0.34] * 3072), patch(
        "app.bsp_service.send_whatsapp_message",
        return_value={"status": "sent", "message_id": "wamid.receipt.1"},
    ) as mock_wa_send, patch("app.routers.webhooks.process_message_async") as mock_buyer_worker:
        res = client.post("/api/webhooks/whatsapp", json=meta_payload)

    assert res.status_code == 200
    assert res.json()["status"] == "processing_admin_catalog_upload"
    mock_buyer_worker.assert_not_called()
    mock_wa_send.assert_called_once()
    sent_phone, sent_text, _ = mock_wa_send.call_args.args
    assert sent_phone == "+919988776655"
    assert "12,500.00" in sent_text
    assert "2 pc(s)" in sent_text

    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    try:
        # Must NOT create a customer shopping conversation for admin uploads
        assert db.query(models.Conversation).filter_by(organization_id=org.id).count() == 0

        prod = db.query(models.Product).filter_by(organization_id=org.id).first()
        assert prod is not None
        assert Decimal(str(prod.price)) == Decimal("12500.00")
        assert prod.stock_count == 2
        assert prod.color == "Bridal Red"
        assert "Silk" in (prod.fabric or "")
        assert prod.embedding_status == "completed"
        assert prod.image_embedding_status == "completed"
        assert prod.image_urls and "/static/uploads/products/" in prod.image_urls[0]

        filename = prod.image_urls[0].split("/static/uploads/products/")[-1]
        local_file = os.path.join("static", "uploads", "products", filename)
        assert os.path.exists(local_file)
        created_files.append(local_file)
    finally:
        db.close()
        tenant_var.set(None)
        for path in created_files:
            if os.path.exists(path):
                os.remove(path)


def test_admin_telugu_caption_ingestion_and_ssrf_guardrail():
    """
    Verify Telugu caption (#add పట్టు చీర ఎరుపు రంగు 8500 రూపాయలు 3 pcs) ingests cleanly
    with dual embeddings, and private/SSRF image URLs are rejected.
    """
    org, _ = _create_merchant_tenant(admin_phones=["+919988776655"])
    db = TestingSessionLocal()
    db.organization_id = org.id
    tenant_var.set(org.id)
    created_files = []
    try:
        org_obj = db.query(models.Organization).filter_by(id=org.id).first()

        # SSRF protection check
        with pytest.raises(ValueError, match="SSRF"):
            download_and_save_product_media(
                org=org_obj, image_url="http://169.254.169.254/latest/meta-data"
            )

        with patch("app.bsp_service.download_meta_media", return_value=PNG_1X1), patch(
            "app.ai_service.get_embedding", return_value=[0.21] * 768
        ), patch("app.ai_service.get_image_embedding", return_value=[0.42] * 3072), patch(
            "app.bsp_service.send_whatsapp_message",
            return_value={"status": "sent", "message_id": "wamid.te.1"},
        ):
            result = ingest_snap_to_catalog(
                db=db,
                org=org_obj,
                sender_phone="9988776655",  # Normalized 10-digit -> +919988776655
                caption="#add పట్టు చీర ఎరుపు రంగు 8500 రూపాయలు 3 pcs",
                media_id="media_te_001",
                mime_type="image/png",
            )

        created_files.append(result["local_path"])
        assert result["price"] == 8500.0
        assert result["stock_count"] == 3
        assert result["color"] == "Red"
        assert result["embedding_status"] == "completed"
        assert result["image_embedding_status"] == "completed"
    finally:
        db.close()
        tenant_var.set(None)
        for path in created_files:
            if os.path.exists(path):
                os.remove(path)


def test_brand_profile_patch_admin_whatsapp_phones():
    """Verify PATCH /api/brand/profile normalizes and persists admin_whatsapp_phones."""
    org, user = _create_merchant_tenant(admin_phones=[])
    token = security.create_access_token(
        data={"sub": str(user.id), "org_id": str(org.id), "role": user.role}
    )

    patch_res = client.patch(
        "/api/brand/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"admin_whatsapp_phones": ["9876543210", "+91 91234-56789", "9876543210"]},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["admin_whatsapp_phones"] == ["+919876543210", "+919123456789"]

    get_res = client.get(
        "/api/brand/profile", headers={"Authorization": f"Bearer {token}"}
    )
    assert get_res.status_code == 200
    assert get_res.json()["admin_whatsapp_phones"] == ["+919876543210", "+919123456789"]
