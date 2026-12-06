from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import uuid

import qrcode
from sqlalchemy.orm import Session

from .. import models

logger = logging.getLogger(__name__)

UPI_RESERVATION_MINUTES = 15


def release_expired_upi_reservations(
    db: Session, org_id: Optional[uuid.UUID] = None
) -> int:
    """
    Release stock holds on unpaid UPI checkout orders whose 15-minute reservation expired.
    Uses row-level locks to prevent double-restoration under concurrency.
    """
    now = datetime.now(timezone.utc)
    query = db.query(models.Order).filter(
        models.Order.payment_method == "upi",
        models.Order.status.in_(["pending", "payment_sent"]),
        models.Order.reservation_expires_at.isnot(None),
        models.Order.reservation_expires_at <= now,
    )
    if org_id is not None:
        query = query.filter(models.Order.organization_id == org_id)

    expired_orders = query.with_for_update(skip_locked=True).all()
    released_count = 0

    for order in expired_orders:
        items = (
            db.query(models.OrderItem)
            .filter(models.OrderItem.order_id == order.id)
            .all()
        )
        for item in items:
            if item.product_id is None:
                continue
            product = (
                db.query(models.Product)
                .filter(models.Product.id == item.product_id)
                .with_for_update()
                .first()
            )
            if product is not None:
                product.stock_count = int(product.stock_count or 0) + int(
                    item.quantity or 1
                )
        order.status = "expired"
        released_count += 1

    if released_count > 0:
        db.flush()
        logger.info("Released %d expired UPI inventory reservation(s).", released_count)

    return released_count


def build_upi_uri(
    vpa: str,
    payee_name: str,
    amount: Decimal | float | int,
    note: str,
    order_ref: str,
) -> str:
    """Build an NPCI-compliant upi://pay deeplink with INR currency and URL encoding."""
    clean_vpa = (vpa or "").strip()
    if not clean_vpa or "@" not in clean_vpa:
        raise ValueError("A valid merchant UPI VPA (e.g. store@okicici) is required.")

    quantized_amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    if quantized_amount <= Decimal("0.00"):
        raise ValueError("Checkout amount must be greater than zero.")

    pa = urllib.parse.quote(clean_vpa, safe="@._-")
    pn = urllib.parse.quote((payee_name or "Merchant").strip(), safe="")
    tn = urllib.parse.quote((note or f"Order {order_ref}").strip(), safe="")
    tr = urllib.parse.quote(order_ref.strip(), safe="")

    return f"upi://pay?pa={pa}&pn={pn}&am={quantized_amount}&cu=INR&tn={tn}&tr={tr}"


def generate_upi_qr_png(
    upi_uri: str,
    order_ref: str,
    base_url: Optional[str] = None,
    output_dir: str = "static/uploads/qr",
) -> Tuple[str, str]:
    """
    Generate a high-error-correction (ERROR_CORRECT_H) UPI QR PNG and return
    (public_url, local_file_path).
    """
    safe_ref = re.sub(r"[^A-Za-z0-9_-]", "", order_ref) or uuid.uuid4().hex[:10]
    os.makedirs(output_dir, exist_ok=True)
    filename = f"{safe_ref}.png"
    file_path = os.path.join(output_dir, filename)

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=10,
        border=4,
    )
    qr.add_data(upi_uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    img.save(file_path)

    resolved_base = (
        base_url
        or os.getenv("BACKEND_PUBLIC_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or "https://closely-backend.onrender.com"
    ).rstrip("/")
    if "onrender.com" in resolved_base and resolved_base.startswith("http://"):
        resolved_base = resolved_base.replace("http://", "https://", 1)

    qr_url = f"{resolved_base}/static/uploads/qr/{filename}"
    return qr_url, file_path


def create_upi_checkout(
    db: Session,
    org: models.Organization,
    conversation: models.Conversation,
    items: List[Dict[str, Any]],
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Create a pending UPI Order with a 15-minute inventory reservation lock,
    NPCI UPI deeplink, and ERROR_CORRECT_H QR PNG.
    """
    if not org.upi_vpa or "@" not in str(org.upi_vpa):
        raise ValueError("Merchant UPI VPA is not configured.")
    if not items:
        raise ValueError("At least one item is required to create a UPI checkout.")

    # Release any stale >15-minute unpaid locks for this org before reserving stock
    release_expired_upi_reservations(db, org_id=org.id)

    # Normalize & aggregate quantities by product_id in deterministic order to avoid deadlocks
    requested_map: Dict[uuid.UUID, Dict[str, Any]] = {}
    for entry in items:
        raw_pid = entry.get("product_id") or entry.get("id")
        if not raw_pid:
            raise ValueError("Checkout item is missing product_id.")
        pid = raw_pid if isinstance(raw_pid, uuid.UUID) else uuid.UUID(str(raw_pid))
        qty = int(entry.get("quantity") or 1)
        if qty <= 0:
            raise ValueError("Checkout item quantity must be positive.")
        if pid in requested_map:
            requested_map[pid]["quantity"] += qty
        else:
            requested_map[pid] = {
                "quantity": qty,
                "selected_size": entry.get("selected_size"),
            }

    total_amount = Decimal("0.00")
    order_items_payload: List[Dict[str, Any]] = []

    for pid in sorted(requested_map.keys(), key=lambda x: str(x)):
        req = requested_map[pid]
        qty = req["quantity"]
        product = (
            db.query(models.Product)
            .filter(
                models.Product.id == pid,
                models.Product.organization_id == org.id,
            )
            .with_for_update()
            .first()
        )
        if product is None or getattr(product, "deleted_at", None) is not None:
            raise ValueError("Requested product is no longer available.")

        available = int(product.stock_count or 0)
        if available < qty:
            raise ValueError(
                f"'{product.name}' ({product.sku}) has only {available} unit(s) left in stock."
            )

        # Lock inventory for 15 minutes
        product.stock_count = available - qty

        unit_price = Decimal(str(product.price)).quantize(Decimal("0.01"))
        total_amount += unit_price * qty
        order_items_payload.append(
            {
                "product": product,
                "quantity": qty,
                "unit_price": unit_price,
                "selected_size": req.get("selected_size"),
            }
        )

    order_ref = f"CLY-{uuid.uuid4().hex[:8].upper()}"
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=UPI_RESERVATION_MINUTES)
    payee_name = (org.upi_payee_name or org.name or "Closely Merchant").strip()
    note = f"Order {order_ref}"

    upi_uri = build_upi_uri(
        vpa=org.upi_vpa,
        payee_name=payee_name,
        amount=total_amount,
        note=note,
        order_ref=order_ref,
    )
    qr_image_url, qr_file_path = generate_upi_qr_png(
        upi_uri=upi_uri,
        order_ref=order_ref,
        base_url=base_url,
    )

    order = models.Order(
        organization_id=org.id,
        conversation_id=conversation.id,
        customer_phone=conversation.customer_phone,
        order_ref=order_ref,
        status="payment_sent",
        payment_method="upi",
        payment_id=order_ref,
        upi_uri=upi_uri,
        qr_image_url=qr_image_url,
        reservation_expires_at=expires_at,
        total_amount=total_amount,
        notes=f"15-min UPI checkout reservation ({order_ref})",
    )
    db.add(order)
    db.flush()

    for line in order_items_payload:
        prod = line["product"]
        db.add(
            models.OrderItem(
                order_id=order.id,
                product_id=prod.id,
                product_name=prod.name,
                product_sku=prod.sku,
                quantity=line["quantity"],
                unit_price=line["unit_price"],
                selected_size=line["selected_size"],
            )
        )

    db.commit()
    db.refresh(order)

    return {
        "order": order,
        "order_id": str(order.id),
        "order_ref": order_ref,
        "upi_uri": upi_uri,
        "qr_image_url": qr_image_url,
        "qr_file_path": qr_file_path,
        "total_amount": float(total_amount),
        "reservation_expires_at": expires_at,
        "items": [
            {
                "product_id": str(line["product"].id),
                "name": line["product"].name,
                "sku": line["product"].sku,
                "quantity": line["quantity"],
                "unit_price": float(line["unit_price"]),
            }
            for line in order_items_payload
        ],
    }


def confirm_upi_payment(
    db: Session,
    org_id: uuid.UUID,
    customer_phone: Optional[str] = None,
    amount: Optional[Decimal | float] = None,
    order_ref: Optional[str] = None,
    payment_id: Optional[str] = None,
) -> Optional[models.Order]:
    """
    Transition a matching pending/payment_sent Order to 'paid' and clear its temporary
    reservation expiry so stock remains permanently deducted.
    """
    order: Optional[models.Order] = None

    if order_ref:
        order = (
            db.query(models.Order)
            .filter(
                models.Order.organization_id == org_id,
                models.Order.order_ref == order_ref,
                models.Order.status.in_(["pending", "payment_sent"]),
            )
            .with_for_update()
            .first()
        )

    if order is None and customer_phone:
        clean_digits = re.sub(r"\D", "", str(customer_phone))
        phone_variants = {str(customer_phone).strip()}
        if clean_digits:
            phone_variants.add(clean_digits)
            phone_variants.add(f"+{clean_digits}")
            if len(clean_digits) == 10:
                phone_variants.add(f"+91{clean_digits}")
        candidates = (
            db.query(models.Order)
            .filter(
                models.Order.organization_id == org_id,
                models.Order.customer_phone.in_(list(phone_variants)),
                models.Order.status.in_(["pending", "payment_sent"]),
            )
            .order_by(models.Order.created_at.desc())
            .with_for_update()
            .all()
        )
        if candidates:
            if amount is not None:
                target_amt = Decimal(str(amount)).quantize(Decimal("0.01"))
                for cand in candidates:
                    if Decimal(str(cand.total_amount)).quantize(Decimal("0.01")) == target_amt:
                        order = cand
                        break
            if order is None:
                order = candidates[0]

    if order is None:
        return None

    if amount is not None:
        paid_amt = Decimal(str(amount)).quantize(Decimal("0.01"))
        expected_amt = Decimal(str(order.total_amount)).quantize(Decimal("0.01"))
        if paid_amt < expected_amt:
            raise ValueError(
                f"Paid amount Rs.{paid_amt} is less than order total Rs.{expected_amt} for order {order.order_ref or order.id}."
            )

    # If the order was created without an upfront reservation hold (e.g. non-UPI pending),
    # ensure stock deduction is finalized here. UPI orders already reserved stock at checkout.
    if order.payment_method != "upi" or order.reservation_expires_at is None:
        items = (
            db.query(models.OrderItem)
            .filter(models.OrderItem.order_id == order.id)
            .all()
        )
        for item in items:
            if item.product_id is None:
                continue
            product = (
                db.query(models.Product)
                .filter(models.Product.id == item.product_id)
                .with_for_update()
                .first()
            )
            if product is not None:
                product.stock_count = max(
                    0, int(product.stock_count or 0) - int(item.quantity or 1)
                )

    order.status = "paid"
    order.reservation_expires_at = None
    if payment_id:
        order.payment_id = payment_id
    elif not order.payment_id:
        order.payment_id = order.order_ref or f"PAY-{uuid.uuid4().hex[:8].upper()}"

    db.commit()
    db.refresh(order)
    return order
