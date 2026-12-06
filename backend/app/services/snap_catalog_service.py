from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from .. import ai_service, bsp_service, catalog_service, models
from ..ai import client as ai_client
from ..config import settings
from ..database import SessionLocal, tenant_var

logger = logging.getLogger(__name__)

MAX_MEDIA_BYTES = 10 * 1024 * 1024  # 10 MB safety limit

_MULTILINGUAL_COLORS = {
    "bridal red": "Bridal Red",
    "maroon": "Maroon",
    "red": "Red",
    "ఎరుపు": "Red",
    "लाल": "Red",
    "gold": "Gold",
    "golden": "Gold",
    "zari gold": "Gold",
    "బంగారు": "Gold",
    "green": "Green",
    "emerald": "Emerald Green",
    "ఆకుపచ్చ": "Green",
    "हरा": "Green",
    "blue": "Blue",
    "royal blue": "Royal Blue",
    "navy": "Navy Blue",
    "నీలం": "Blue",
    "नीला": "Blue",
    "pink": "Pink",
    "magenta": "Magenta",
    "rani pink": "Rani Pink",
    "గులాబీ": "Pink",
    "yellow": "Yellow",
    "mustard": "Mustard Yellow",
    "పసుపు": "Yellow",
    "పీలా": "Yellow",
    "black": "Black",
    "white": "White",
    "ivory": "Ivory",
    "purple": "Purple",
    "violet": "Violet",
    "orange": "Orange",
    "silver": "Silver",
}

_MULTILINGUAL_FABRICS = {
    "dharmavaram pure silk": "Dharmavaram Pure Silk",
    "dharmavaram silk": "Dharmavaram Silk",
    "kanjeevaram": "Kanjeevaram Silk",
    "kanchipuram": "Kanchipuram Silk",
    "banarasi": "Banarasi Silk",
    "pure silk": "Pure Silk",
    "silk": "Silk",
    "pattu": "Pattu Silk",
    "పట్టు": "Pattu Silk",
    "रेशम": "Silk",
    "cotton": "Cotton",
    "linen": "Linen",
    "georgette": "Georgette",
    "chiffon": "Chiffon",
    "organza": "Organza",
    "crepe": "Crepe",
    "tussar": "Tussar Silk",
}

_MULTILINGUAL_CATEGORIES = {
    "saree": "Sarees",
    "sarees": "Sarees",
    "sari": "Sarees",
    "చీర": "Sarees",
    "చీరలు": "Sarees",
    "साड़ी": "Sarees",
    "lehenga": "Lehengas",
    "kurti": "Kurtis",
    "kurta": "Kurtas",
    "dress": "Dresses",
    "dupatta": "Dupattas",
    "blouse": "Blouses",
}


def normalize_phone_e164(phone: Optional[str]) -> str:
    """Normalize phone number string into E.164 (+<country><number>)."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if not digits:
        return ""
    if len(digits) == 10:
        return f"+91{digits}"
    return f"+{digits}"


def is_authorized_admin_phone(
    sender_phone: Optional[str], admin_phones: Optional[List[str]]
) -> bool:
    """Return True iff normalized sender_phone matches an entry in org.admin_whatsapp_phones."""
    if not sender_phone or not admin_phones:
        return False
    sender_norm = normalize_phone_e164(sender_phone)
    if not sender_norm:
        return False
    normalized_admins = {
        normalize_phone_e164(p) for p in admin_phones if normalize_phone_e164(p)
    }
    return sender_norm in normalized_admins


def _detect_image_extension(image_bytes: bytes, mime_type: Optional[str] = None) -> str:
    mt = (mime_type or "").lower()
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n") or "png" in mt:
        return ".png"
    if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP" or "webp" in mt:
        return ".webp"
    return ".jpg"


def download_and_save_product_media(
    org: models.Organization,
    media_id: Optional[str] = None,
    image_url: Optional[str] = None,
    mime_type: Optional[str] = None,
    base_url: Optional[str] = None,
    output_dir: str = "static/uploads/products",
) -> Tuple[bytes, str, str]:
    """
    Download WhatsApp product image securely (via Meta Graph API or SSRF-validated HTTP URL)
    and persist to static/uploads/products/. Returns (image_bytes, public_url, local_path).
    """
    if media_id:
        clean_media_id = str(media_id).strip()
        if ".." in clean_media_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", clean_media_id):
            raise ValueError("Invalid Meta media_id format.")
        img_bytes = bsp_service.download_meta_media(clean_media_id, org)
    elif image_url:
        if not catalog_service.is_safe_image_url(image_url):
            raise ValueError("Unsafe or blocked external image URL (SSRF protection).")
        resp = httpx.get(image_url, timeout=15.0, follow_redirects=False)
        if resp.status_code in (301, 302, 303, 307, 308):
            redirect_url = resp.headers.get("location", "")
            if not catalog_service.is_safe_image_url(redirect_url):
                raise ValueError("Unsafe redirect target blocked by SSRF protection.")
            resp = httpx.get(redirect_url, timeout=15.0, follow_redirects=False)
        if resp.status_code != 200:
            raise ValueError(f"Failed to download image URL (HTTP {resp.status_code}).")
        img_bytes = resp.content
        if not mime_type:
            mime_type = resp.headers.get("content-type")
    else:
        raise ValueError("Either media_id or image_url must be provided for Snap-to-Catalog.")

    if not img_bytes:
        raise ValueError("Downloaded media payload is empty.")
    if len(img_bytes) > MAX_MEDIA_BYTES:
        raise ValueError("Image size exceeds 10MB limit.")

    ext = _detect_image_extension(img_bytes, mime_type=mime_type)
    os.makedirs(output_dir, exist_ok=True)
    filename = f"{org.id}_{uuid.uuid4().hex[:10]}{ext}"
    file_path = os.path.join(output_dir, filename)
    with open(file_path, "wb") as fh:
        fh.write(img_bytes)

    resolved_base = (
        base_url
        or os.getenv("BACKEND_PUBLIC_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or "https://closely-backend.onrender.com"
    ).rstrip("/")
    if "onrender.com" in resolved_base and resolved_base.startswith("http://"):
        resolved_base = resolved_base.replace("http://", "https://", 1)

    public_url = f"{resolved_base}/static/uploads/products/{filename}"
    return img_bytes, public_url, file_path


def _generate_sku(category: str, fabric: Optional[str]) -> str:
    prefix_source = (fabric or category or "SLK").upper()
    letters = re.sub(r"[^A-Z]", "", prefix_source)[:3] or "SLK"
    date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
    rand_part = uuid.uuid4().hex[:4].upper()
    return f"{letters}-{date_part}-{rand_part}"


def _extract_attributes_fallback(caption: str) -> Dict[str, Any]:
    """Deterministic multilingual (EN/TE/HI/TA/KN) caption attribute extractor fallback."""
    clean = re.sub(r"^\s*#add\b[:\s-]*", "", caption or "", flags=re.IGNORECASE).strip()
    lower = clean.lower()

    # SKU if explicitly provided
    sku = None
    sku_match = re.search(r"\bsku[:\s#-]*([A-Za-z0-9_-]{3,32})", clean, re.IGNORECASE)
    if sku_match:
        sku = sku_match.group(1).strip().upper()

    # Stock quantity (e.g., "2 pcs", "5 pieces", "qty 3")
    stock_count = 1
    qty_match = re.search(
        r"(?:(\d+)\s*(?:pcs|pieces|piece|pc|units|unit|nos|no|చీరలు|पीस)\b|\bqty[:\s-]*(\d+))",
        clean,
        re.IGNORECASE,
    )
    if qty_match:
        raw_qty = qty_match.group(1) or qty_match.group(2)
        try:
            stock_count = max(1, int(raw_qty))
        except (TypeError, ValueError):
            stock_count = 1

    # Price extraction (strip quantity matches first so "2 pcs" isn't treated as price)
    caption_without_qty = re.sub(
        r"(?:\d+\s*(?:pcs|pieces|piece|pc|units|unit|nos|no|చీరలు|पीस)\b|\bqty[:\s-]*\d+)",
        " ",
        clean,
        flags=re.IGNORECASE,
    )
    price = 0.0
    for m in re.finditer(r"(?:₹|rs\.?|inr)?\s*(\d[\d,]{1,7}(?:\.\d{1,2})?)", caption_without_qty, re.IGNORECASE):
        candidate_str = m.group(1).replace(",", "")
        try:
            val = float(candidate_str)
            if val >= 50:
                price = val
                break
        except ValueError:
            continue

    color = None
    for key, val in _MULTILINGUAL_COLORS.items():
        if key in lower or key in clean:
            color = val
            break

    fabric = None
    for key, val in _MULTILINGUAL_FABRICS.items():
        if key in lower or key in clean:
            fabric = val
            break

    category = "Sarees"
    for key, val in _MULTILINGUAL_CATEGORIES.items():
        if key in lower or key in clean:
            category = val
            break

    # Build concise product title from non-numeric caption phrase
    title_candidate = re.sub(r"[₹]", "", caption_without_qty)
    title_candidate = re.sub(r"\bsku[:\s#-]*[A-Za-z0-9_-]+", "", title_candidate, flags=re.IGNORECASE)
    title_candidate = re.sub(r"\b\d[\d,]*(?:\.\d+)?\b", "", title_candidate)
    title_candidate = re.sub(r"\s*,\s*,+", ",", title_candidate).strip(" ,.-")
    if len(title_candidate) >= 4:
        name = " ".join(title_candidate.split())[:120].title()
    else:
        parts = [p for p in [fabric, color, category[:-1] if category.endswith("s") else category] if p]
        name = " ".join(parts) or "Handloom Ethnic Saree"

    if not sku:
        sku = _generate_sku(category=category, fabric=fabric)

    return {
        "sku": sku,
        "name": name,
        "category": category,
        "fabric_or_material": fabric or "Silk",
        "color": color,
        "price": price,
        "stock_count": stock_count,
        "description": clean or name,
    }


def extract_product_attributes_from_media(
    image_bytes: bytes,
    caption: str,
    mime_type: str = "image/jpeg",
) -> Dict[str, Any]:
    """
    Extract structured SKU details from product image + merchant caption (EN/TE/HI/TA/KN)
    using Gemini multimodal inference, with deterministic fallback when offline.
    """
    clean_caption = re.sub(r"^\s*#add\b[:\s-]*", "", caption or "", flags=re.IGNORECASE).strip()
    if clean_caption in ("🖼️ [Image]", "[Image]"):
        clean_caption = ""

    gemini_client = ai_client.get_gemini_client()
    if gemini_client is not None and not getattr(settings, "TESTING", False):
        prompt = f"""You are a catalog ingestion assistant for an Indian apparel & saree boutique.
Extract structured product attributes from the attached photo and the merchant's caption (which may be in English, Telugu, Hindi, Tamil, or Kannada, including transliterated text).

Merchant Caption: "{clean_caption}"

Return ONLY a valid JSON object with these exact keys:
{{
  "name": "Clean concise English product title (e.g. Dharmavaram Pure Silk Bridal Red Saree)",
  "category": "Category name (e.g. Sarees, Kurtis, Lehengas, Dresses, Dupattas)",
  "fabric_or_material": "Primary fabric/material (e.g. Pure Silk, Kanjeevaram Silk, Cotton)",
  "color": "Primary color (e.g. Bridal Red, Maroon, Gold)",
  "price": numeric INR price as float (0 if absent),
  "stock_count": integer quantity (default 1 if absent),
  "description": "Rich 1-2 sentence product description including weave/border/work details",
  "sku": "Explicit SKU if present in caption, otherwise null"
}}"""
        try:
            from google.genai import types
            part = types.Part.from_bytes(
                data=image_bytes, mime_type=mime_type or "image/jpeg"
            )
            res = gemini_client.models.generate_content(
                model=settings.GEMINI_MODEL,
                contents=[part, prompt],
            )
            raw_text = (res.text or "").strip()
            if raw_text.startswith("```json"):
                raw_text = raw_text[7:]
            if raw_text.startswith("```"):
                raw_text = raw_text[3:]
            if raw_text.endswith("```"):
                raw_text = raw_text[:-3]
            parsed = json.loads(raw_text.strip())
            if isinstance(parsed, dict) and parsed.get("name"):
                fallback = _extract_attributes_fallback(clean_caption)
                category = str(parsed.get("category") or fallback["category"]).strip() or "Sarees"
                fabric = str(parsed.get("fabric_or_material") or fallback["fabric_or_material"]).strip()
                raw_sku = str(parsed.get("sku") or "").strip().upper()
                sku = raw_sku if raw_sku and raw_sku != "NONE" and raw_sku != "NULL" else (fallback["sku"] if "sku" in clean_caption.lower() else _generate_sku(category, fabric))
                try:
                    price_val = max(0.0, float(parsed.get("price") if parsed.get("price") is not None else fallback["price"]))
                except (TypeError, ValueError):
                    price_val = fallback["price"]
                try:
                    stock_val = max(1, int(parsed.get("stock_count") or fallback["stock_count"] or 1))
                except (TypeError, ValueError):
                    stock_val = fallback["stock_count"]

                return {
                    "sku": sku,
                    "name": str(parsed["name"]).strip()[:255],
                    "category": category[:100],
                    "fabric_or_material": fabric[:255],
                    "color": (str(parsed.get("color") or fallback["color"] or "").strip() or None),
                    "price": price_val,
                    "stock_count": stock_val,
                    "description": str(parsed.get("description") or fallback["description"]).strip(),
                }
        except Exception as gemini_err:
            logger.warning(f"Gemini multimodal Snap-to-Catalog failed ({gemini_err}); using fallback extractor.")

    return _extract_attributes_fallback(clean_caption)


def ingest_snap_to_catalog(
    db: Session,
    org: models.Organization,
    sender_phone: str,
    caption: str,
    media_id: Optional[str] = None,
    image_url: Optional[str] = None,
    mime_type: Optional[str] = None,
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """
    End-to-end WhatsApp Snap-to-Catalog pipeline for authorized merchant admins:
    1. Enforces admin phone authorization + RLS tenant scoping.
    2. Downloads/saves product photo safely to static/uploads/products/.
    3. Extracts structured SKU attributes (multimodal + multilingual).
    4. Generates both Vector(768) text and Vector(3072) image embeddings.
    5. Atomically upserts Product + Category in PostgreSQL.
    6. Sends formatted confirmation receipt to merchant WhatsApp.
    """
    if not is_authorized_admin_phone(sender_phone, getattr(org, "admin_whatsapp_phones", [])):
        raise PermissionError("Sender phone is not authorized for Snap-to-Catalog ingestion.")

    tenant_var.set(org.id)
    db.organization_id = org.id
    try:
        from sqlalchemy import text
        db.execute(text("SET LOCAL app.current_tenant = :org_id"), {"org_id": str(org.id)})
    except Exception:
        pass

    img_bytes, public_img_url, local_path = download_and_save_product_media(
        org=org,
        media_id=media_id,
        image_url=image_url,
        mime_type=mime_type,
        base_url=base_url,
    )

    attrs = extract_product_attributes_from_media(
        image_bytes=img_bytes,
        caption=caption,
        mime_type=mime_type or "image/jpeg",
    )

    category_name = str(attrs.get("category") or "Sarees").strip()[:100]
    category = (
        db.query(models.Category)
        .filter(
            models.Category.organization_id == org.id,
            func.lower(models.Category.name) == category_name.lower(),
        )
        .first()
    )
    if not category:
        category = models.Category(organization_id=org.id, name=category_name)
        db.add(category)
        db.flush()

    try:
        price_dec = Decimal(str(attrs.get("price", 0))).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        price_dec = Decimal("0.00")
    stock_count = max(1, int(attrs.get("stock_count") or 1))
    sku = str(attrs["sku"]).strip().upper()[:100]
    name = str(attrs["name"]).strip()[:255]
    fabric = (attrs.get("fabric_or_material") or "").strip()[:255] or None
    color = (attrs.get("color") or "").strip()[:100] or None
    description = str(attrs.get("description") or name).strip()

    # Dual vector indexing: Vector(768) text + Vector(3072) image
    embed_text = (
        f"Product: {name}. Category: {category_name}. Price: INR {price_dec}. "
        f"Color: {color or ''}. Fabric: {fabric or ''}. Description: {description}."
    )
    text_emb = ai_service.get_embedding(embed_text)
    if text_emb and len(text_emb) == 768 and any(v != 0.0 for v in text_emb):
        text_emb_val = text_emb
        text_emb_status = "completed"
    else:
        text_emb_val = text_emb if (text_emb and len(text_emb) == 768) else None
        text_emb_status = "failed"

    img_emb = ai_service.get_image_embedding(img_bytes)
    if img_emb and len(img_emb) == 3072 and any(v != 0.0 for v in img_emb):
        img_emb_val = img_emb
        img_emb_status = "completed"
    else:
        img_emb_val = img_emb if (img_emb and len(img_emb) == 3072) else None
        img_emb_status = "failed"

    upsert_values = {
        "id": uuid.uuid4(),
        "organization_id": org.id,
        "category_id": category.id,
        "sku": sku,
        "name": name,
        "gender": "Women",
        "price": price_dec,
        "color": color,
        "fabric": fabric,
        "description": description,
        "sizes": ["Free Size"],
        "stock_count": stock_count,
        "image_urls": [public_img_url],
        "video_urls": [],
        "embedding": text_emb_val,
        "embedding_status": text_emb_status,
        "image_embedding": img_emb_val,
        "image_embedding_status": img_emb_status,
    }
    stmt = insert(models.Product).values(upsert_values)
    upsert_stmt = stmt.on_conflict_do_update(
        index_elements=["organization_id", "sku"],
        set_={
            "category_id": stmt.excluded.category_id,
            "name": stmt.excluded.name,
            "price": stmt.excluded.price,
            "color": stmt.excluded.color,
            "fabric": stmt.excluded.fabric,
            "description": stmt.excluded.description,
            "stock_count": stmt.excluded.stock_count,
            "image_urls": stmt.excluded.image_urls,
            "embedding": stmt.excluded.embedding,
            "embedding_status": stmt.excluded.embedding_status,
            "image_embedding": stmt.excluded.image_embedding,
            "image_embedding_status": stmt.excluded.image_embedding_status,
            "updated_at": func.now(),
        },
    ).returning(models.Product.id)
    product_id = db.execute(upsert_stmt).scalar_one()
    db.commit()

    slug = re.sub(r"[^a-z0-9]+", "-", (org.name or "store").lower()).strip("-")
    frontend_base = os.getenv(
        "FRONTEND_PUBLIC_URL", "https://closely-frontend.onrender.com"
    ).rstrip("/")
    catalog_link = f"{frontend_base}/catalog/{slug}?sku={sku}"

    receipt_text = (
        f"Added to {org.name} Catalog!\n\n"
        f"SKU: {sku}\n"
        f"Product: {name}\n"
        f"Price: Rs.{float(price_dec):,.2f}\n"
        f"Stock: {stock_count} pc(s)\n"
        f"Category: {category_name}"
        f"{f' | Fabric: {fabric}' if fabric else ''}"
        f"{f' | Color: {color}' if color else ''}\n\n"
        f"View in Catalog: {catalog_link}"
    )

    dispatch_res = bsp_service.send_whatsapp_message(
        sender_phone,
        receipt_text,
        org,
        from_approval=True,
    )

    return {
        "status": "ingested",
        "product_id": str(product_id),
        "sku": sku,
        "name": name,
        "category": category_name,
        "fabric": fabric,
        "color": color,
        "price": float(price_dec),
        "stock_count": stock_count,
        "image_url": public_img_url,
        "local_path": local_path,
        "embedding_status": text_emb_status,
        "image_embedding_status": img_emb_status,
        "receipt_text": receipt_text,
        "dispatch_result": dispatch_res,
    }


def process_snap_to_catalog_async(
    org_id: str,
    sender_phone: str,
    caption: str,
    media_id: Optional[str] = None,
    image_url: Optional[str] = None,
    mime_type: Optional[str] = None,
    base_url: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Background task entry point for WhatsApp Snap-to-Catalog ingestion."""
    org_uuid = uuid.UUID(str(org_id)) if not isinstance(org_id, uuid.UUID) else org_id
    db = SessionLocal()
    token = tenant_var.set(None)
    db.organization_id = None
    db.is_admin = True
    try:
        from sqlalchemy import text
        db.execute(text("SET LOCAL app.current_tenant = ''"))
        org = (
            db.query(models.Organization)
            .filter(
                models.Organization.id == org_uuid,
                models.Organization.deleted_at.is_(None),
            )
            .first()
        )
        if not org:
            logger.error("Snap-to-Catalog: Organization %s not found.", org_id)
            return None

        db.is_admin = False
        tenant_var.set(org.id)
        db.organization_id = org.id
        db.execute(text("SET LOCAL app.current_tenant = :org_id"), {"org_id": str(org.id)})

        return ingest_snap_to_catalog(
            db=db,
            org=org,
            sender_phone=sender_phone,
            caption=caption,
            media_id=media_id,
            image_url=image_url,
            mime_type=mime_type,
            base_url=base_url,
        )
    except Exception as exc:
        logger.error("Snap-to-Catalog ingestion failed for org %s: %s", org_id, exc, exc_info=True)
        return None
    finally:
        db.close()
        tenant_var.reset(token)
