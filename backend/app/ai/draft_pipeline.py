from typing import List, Dict, Optional
import logging
from sqlalchemy.orm import Session

from .schemas import IntentExtraction, DraftGenerationResult, GroundedProductResult, ProductSearchCriteria
from .intent_router import route_and_extract_intent
from .sql_executor import execute_deterministic_catalog_query
from .decision_engine import DecisionEngine
from .. import models
from ..config import settings
from ..connection_manager import manager

logger = logging.getLogger(__name__)

decision_engine_instance = DecisionEngine()


def _resolve_checkout_product(
    db: Session,
    org: models.Organization,
    conversation: models.Conversation,
    retrieved_products: List[GroundedProductResult],
    intent_extraction: IntentExtraction,
) -> Optional[models.Product]:
    """
    Resolve the target Product for a UPI checkout request from either the explicit
    Layer 2 SQL matches or recent conversation message metadata.
    """
    if retrieved_products:
        pid = retrieved_products[0].id
        prod = db.query(models.Product).filter(
            models.Product.id == pid,
            models.Product.organization_id == org.id,
        ).first()
        if prod:
            return prod

    # Fallback: inspect recent messages in this conversation for a previously discussed SKU
    recent_msgs = (
        db.query(models.Message)
        .filter(models.Message.conversation_id == conversation.id)
        .order_by(models.Message.created_at.desc())
        .limit(10)
        .all()
    )
    for msg in recent_msgs:
        meta = msg.metadata_ if isinstance(msg.metadata_, dict) else {}
        sku = meta.get("sku")
        if not sku and isinstance(meta.get("retrieval_ids"), list) and meta["retrieval_ids"]:
            sku = meta["retrieval_ids"][0]
        if sku:
            prod = db.query(models.Product).filter(
                models.Product.organization_id == org.id,
                models.Product.sku == str(sku),
            ).first()
            if prod:
                return prod

    # Fallback: check latest ApprovalRequest retrieval_ids on this conversation
    last_approval = (
        db.query(models.ApprovalRequest)
        .filter(
            models.ApprovalRequest.conversation_id == conversation.id,
            models.ApprovalRequest.organization_id == org.id,
        )
        .order_by(models.ApprovalRequest.created_at.desc())
        .first()
    )
    if last_approval and isinstance(last_approval.retrieval_ids, list) and last_approval.retrieval_ids:
        prod = db.query(models.Product).filter(
            models.Product.organization_id == org.id,
            models.Product.sku == str(last_approval.retrieval_ids[0]),
        ).first()
        if prod:
            return prod

    return None


def execute_draft_generation_pipeline(
    db: Session,
    org: models.Organization,
    conversation: models.Conversation,
    customer_message_text: str,
    history: Optional[List[Dict[str, str]]] = None,
    detected_language: str = "en",
    detected_script: str = "latin",
    base_url: Optional[str] = None,
    pre_classified_intent: Optional[str] = None,
    pre_extracted_entities: Optional[Dict] = None,
) -> DraftGenerationResult:
    """
    Core 3-Layer Draft Generation Worker Pipeline:
    1. Layer 1: LLM Intent Router & Pydantic Extraction
    2. Layer 2: Deterministic SQL Catalog Querying (Tenant-Scoped via RLS)
    3. Layer 3: Grounded Draft Generation + Optional Dynamic UPI Checkout
    4. Mode-aware State Machine:
       - Kill Switch active -> halts outbound, saves draft for audit
       - SHADOW -> records internal draft only, 0 outbound sends
       - HUMAN_APPROVAL -> ApprovalRequest in WAITING_APPROVAL + SSE broadcast
       - AUTONOMOUS -> automatic approve_draft_atomic -> outbox_messages -> outbox_dispatcher
    """
    history_list = history or []
    policies_context = org.policies if isinstance(org.policies, dict) else {}
    kill_switch_active = policies_context.get("emergency_kill_switch") is True
    explicit_mode = policies_context.get("operating_mode")
    if explicit_mode:
        operating_mode = str(explicit_mode).upper()
    elif policies_context.get("shadow_mode") is True:
        operating_mode = "SHADOW"
    else:
        operating_mode = "HUMAN_APPROVAL"

    is_shadow_mode = (operating_mode == "SHADOW") or (
        policies_context.get("shadow_mode") is True and operating_mode != "AUTONOMOUS"
    )

    # ── Layer 1: LLM Intent Router ──────────────────────────────────────
    intent_extraction: IntentExtraction = route_and_extract_intent(
        customer_message_text,
        history=history_list
    )
    if pre_classified_intent:
        if pre_classified_intent in (
            "checkout",
            "inventory_query",
            "human_negotiation",
            "discount_inquiry",
            "complaint",
            "refund",
            "bulk_order",
            "shipping_exception",
        ):
            # Preserve escalation/checkout override when caller/mock supplied it
            if pre_classified_intent == "checkout" or intent_extraction.intent != "checkout":
                intent_extraction = intent_extraction.model_copy(
                    update={"intent": pre_classified_intent if pre_classified_intent in (
                        "checkout", "complaint", "refund", "bulk_order", "shipping_exception"
                    ) else intent_extraction.intent}
                )
    if pre_extracted_entities and isinstance(pre_extracted_entities, dict):
        crit = intent_extraction.product_search or ProductSearchCriteria()
        if pre_extracted_entities.get("sku") and not crit.sku:
            crit.sku = str(pre_extracted_entities["sku"])
            crit.keywords.append(crit.sku)
        if pre_extracted_entities.get("color") and not crit.color:
            crit.color = str(pre_extracted_entities["color"])
        if pre_extracted_entities.get("fabric") and not crit.fabric:
            crit.fabric = str(pre_extracted_entities["fabric"])
        if pre_extracted_entities.get("product_type") and not crit.product_type:
            crit.product_type = str(pre_extracted_entities["product_type"])
        if pre_extracted_entities.get("budget_max") and crit.budget_max is None:
            try:
                crit.budget_max = float(pre_extracted_entities["budget_max"])
            except (TypeError, ValueError):
                pass
        intent_extraction.product_search = crit
    logger.info(f"Layer 1 Extraction: intent={intent_extraction.intent}, criteria={intent_extraction.product_search}")

    # ── Layer 2: Deterministic SQL Execution ────────────────────────────
    retrieved_products: List[GroundedProductResult] = []
    price_snapshot: Dict[str, float] = {}
    stock_snapshot: Dict[str, int] = {}

    effective_query_intent = pre_classified_intent or intent_extraction.intent
    if intent_extraction.intent in ["product_search", "stock_inquiry", "product_visual_search", "bargaining", "checkout"] or effective_query_intent in ["product_search", "inventory_query", "checkout"]:
        criteria = intent_extraction.product_search or ProductSearchCriteria()
        retrieved_products, price_snapshot, stock_snapshot = execute_deterministic_catalog_query(
            db=db,
            org_id=org.id,
            criteria=criteria,
            limit=5
        )
        logger.info(f"Layer 2 SQL Query retrieved {len(retrieved_products)} products for org {org.id}")

    # Format catalog context for generation
    catalog_context_dicts = [
        {
            "sku": p.sku,
            "name": p.name,
            "price": p.price,
            "color": p.color,
            "fabric": p.fabric,
            "stock_count": p.stock_count,
            "sizes": p.sizes,
            "image_urls": p.image_urls,
            "description": p.description
        }
        for p in retrieved_products
    ]

    # ── Layer 3: Grounded Draft Generation + Optional Dynamic UPI Checkout ─
    checkout_info: Optional[Dict] = None
    media_url: Optional[str] = None
    order_ref: Optional[str] = None
    upi_uri: Optional[str] = None
    proposed_response: Optional[str] = None

    if (
        intent_extraction.intent == "checkout"
        and getattr(org, "upi_vpa", None)
        and not kill_switch_active
        and not is_shadow_mode
    ):
        target_product = _resolve_checkout_product(
            db=db,
            org=org,
            conversation=conversation,
            retrieved_products=retrieved_products,
            intent_extraction=intent_extraction,
        )
        if target_product is not None:
            qty = int(intent_extraction.quantity_requested or 1)
            try:
                from ..services.payment_service import create_upi_checkout
                checkout_info = create_upi_checkout(
                    db=db,
                    org=org,
                    conversation=conversation,
                    items=[{"product_id": target_product.id, "quantity": qty}],
                    base_url=base_url,
                )
                order_ref = checkout_info["order_ref"]
                upi_uri = checkout_info["upi_uri"]
                media_url = checkout_info["qr_image_url"]
                price_snapshot[target_product.sku] = float(target_product.price)
                stock_snapshot[target_product.sku] = int(target_product.stock_count or 0)
                if not any(p.sku == target_product.sku for p in retrieved_products):
                    retrieved_products.insert(
                        0,
                        GroundedProductResult(
                            id=str(target_product.id),
                            sku=target_product.sku,
                            name=target_product.name,
                            price=float(target_product.price),
                            stock_count=int(target_product.stock_count or 0),
                            color=target_product.color,
                            fabric=target_product.fabric,
                            sizes=target_product.sizes or [],
                            image_urls=target_product.image_urls or [],
                            description=target_product.description,
                        ),
                    )
                proposed_response = (
                    f"Great choice! I've reserved {qty}x {target_product.name} (SKU: {target_product.sku}) for you for 15 minutes.\n\n"
                    f"Order Ref: {order_ref}\n"
                    f"Total: Rs.{checkout_info['total_amount']:.2f}\n\n"
                    f"Scan the attached UPI QR code or tap this link to pay securely (0% fee):\n"
                    f"{upi_uri}"
                )
            except ValueError as checkout_err:
                logger.warning(f"UPI checkout creation blocked: {checkout_err}")
                proposed_response = (
                    f"Sorry, we couldn't complete that reservation right now: {checkout_err}"
                )

    if proposed_response is None:
        from .. import ai_service
        proposed_response = ai_service.generate_reply(
            customer_msg=customer_message_text,
            history=history_list,
            catalog_context=catalog_context_dicts,
            policies_context=policies_context,
            detected_language=detected_language,
            detected_script=detected_script,
            customer_name=conversation.customer_name or "Customer",
            brand_name=org.name
        )

    # Deterministic Decision Engine Evaluation (honor explicit escalation intent if passed)
    decision_intent = (
        pre_classified_intent
        if pre_classified_intent in (
            "inventory_query",
            "human_negotiation",
            "discount_inquiry",
            "complaint",
            "refund",
            "bulk_order",
            "shipping_exception",
        )
        and intent_extraction.intent != "checkout"
        else intent_extraction.intent
    )
    decision = decision_engine_instance.evaluate(
        intent=decision_intent,
        policies=policies_context,
        grounding_valid=True,
        proposed_reply=proposed_response,
        entities=intent_extraction.product_search.model_dump() if intent_extraction.product_search else {},
        catalog_context=catalog_context_dicts
    )

    if kill_switch_active:
        effective_action = "kill_switch_halted"
        approval_reason = "Emergency kill switch active — outbound dispatch paused"
    elif is_shadow_mode:
        effective_action = "shadow_mode_suppressed"
        approval_reason = f"Shadow mode draft: {decision.reason}"
    else:
        effective_action = decision.action
        approval_reason = decision.reason or f"Customer Inquiry: {intent_extraction.intent}"

    # ── State Machine Advancement ────────────────────────────────────────
    approval = db.query(models.ApprovalRequest).filter(
        models.ApprovalRequest.conversation_id == conversation.id,
        models.ApprovalRequest.organization_id == org.id,
        models.ApprovalRequest.status.in_(["WAITING_APPROVAL", "DRAFT_READY"])
    ).first()

    retrieval_sku_list = [p.sku for p in retrieved_products]
    approval_metadata = {
        "intent": intent_extraction.intent,
        "confidence": intent_extraction.confidence,
        "extraction_explanation": intent_extraction.explanation,
        "criteria": intent_extraction.product_search.model_dump() if intent_extraction.product_search else None,
        "channel": getattr(conversation, "channel", "whatsapp"),
        "media_url": media_url,
        "checkout_order_ref": order_ref,
        "upi_uri": upi_uri,
    }

    target_approval_status = "DRAFT_READY" if is_shadow_mode else "WAITING_APPROVAL"

    if not approval:
        approval = models.ApprovalRequest(
            conversation_id=conversation.id,
            organization_id=org.id,
            status=target_approval_status,
            reason=approval_reason,
            proposed_response=proposed_response,
            ai_recommendation=decision.ai_recommendation or "approve",
            risk_score=decision.risk_score,
            price_snapshot=price_snapshot,
            stock_snapshot=stock_snapshot,
            retrieval_ids=retrieval_sku_list,
            grounding_score=1.0,
            decision_engine_version="v2.0",
            rule_triggered=decision.rule_triggered,
            metadata_=approval_metadata,
        )
        db.add(approval)
    else:
        approval.proposed_response = proposed_response
        approval.reason = approval_reason
        approval.ai_recommendation = decision.ai_recommendation or "approve"
        approval.risk_score = decision.risk_score
        approval.price_snapshot = price_snapshot
        approval.stock_snapshot = stock_snapshot
        approval.retrieval_ids = retrieval_sku_list
        approval.rule_triggered = decision.rule_triggered
        approval.status = target_approval_status
        approval.metadata_ = approval_metadata

    outbox_id_str: Optional[str] = None
    dispatched = False

    if is_shadow_mode:
        # Internal shadow draft only — zero outbound sends.
        # Still advance conversation to WAITING_APPROVAL when decision engine escalates.
        if decision.action == "wait_for_approval":
            conversation.status = "WAITING_APPROVAL"
            conversation.escalation_reason = decision.reason
            approval.status = "WAITING_APPROVAL"
        shadow_msg = models.Message(
            conversation_id=conversation.id,
            sender="ai",
            channel=getattr(conversation, "channel", "whatsapp"),
            message_type="text",
            content=proposed_response,
            media_url=media_url,
            status="pending" if decision.action == "wait_for_approval" else "sent",
            metadata_={
                "intent": intent_extraction.intent,
                "shadow_suppressed": True,
                "price_snapshot": price_snapshot,
                "stock_snapshot": stock_snapshot,
                "approval_id": str(approval.id) if approval.id else None,
            },
        )
        db.add(shadow_msg)
        db.commit()
        db.refresh(approval)
    elif operating_mode == "AUTONOMOUS" and not kill_switch_active and decision.action == "send":
        db.commit()
        db.refresh(approval)
        from ..approval_service import approve_draft_atomic
        approval, outbound = approve_draft_atomic(
            db=db,
            tenant_id=org.id,
            approval_id=approval.id,
            user_id=None,
            reason="Autonomous pipeline approval",
        )
        outbox_id_str = str(outbound.id)
        if not getattr(settings, "TESTING", False):
            from ..outbox_dispatcher import dispatch_outbound_message
            dispatch_res = dispatch_outbound_message(db=db, outbox_id=outbound.id)
            dispatched = dispatch_res.get("status") == "sent"
        conversation.status = "AI_ACTIVE"
        conversation.escalation_reason = None
        ai_msg = models.Message(
            conversation_id=conversation.id,
            sender="ai",
            channel=getattr(conversation, "channel", "whatsapp"),
            message_type="image" if media_url else "text",
            content=proposed_response,
            media_url=media_url,
            status="sent" if dispatched else "pending",
            metadata_={
                "intent": intent_extraction.intent,
                "outbox_id": outbox_id_str,
                "order_ref": order_ref,
                "upi_uri": upi_uri,
            },
        )
        db.add(ai_msg)
        db.commit()
    else:
        # HUMAN_APPROVAL mode, high-risk escalation, or Kill Switch active
        conversation.status = "WAITING_APPROVAL"
        conversation.escalation_reason = approval_reason
        db.commit()
        db.refresh(approval)

        sse_payload = {
            "approval_id": str(approval.id),
            "conversation_id": str(conversation.id),
            "status": approval.status,
            "reason": approval.reason,
            "risk_score": approval.risk_score,
            "proposed_response": approval.proposed_response,
            "retrieval_ids": approval.retrieval_ids,
            "stock_snapshot": approval.stock_snapshot,
            "media_url": media_url,
            "order_ref": order_ref,
        }
        try:
            manager.broadcast(str(org.id), "new_approval_request", sse_payload)
            manager.broadcast(str(org.id), "new_approval", sse_payload)
        except Exception as broadcast_err:
            logger.warning(f"Failed to broadcast approval SSE event: {broadcast_err}")

    return DraftGenerationResult(
        intent_extraction=intent_extraction,
        retrieved_products=retrieved_products,
        price_snapshot=price_snapshot,
        stock_snapshot=stock_snapshot,
        proposed_response=proposed_response,
        grounding_score=1.0,
        action=effective_action,
        escalation_reason=approval_reason if effective_action != "send" else decision.reason,
        risk_score=decision.risk_score,
        ai_recommendation=decision.ai_recommendation,
        rule_triggered=decision.rule_triggered,
        detected_language=detected_language,
        detected_script=detected_script,
        approval_request_id=str(approval.id),
        outbox_id=outbox_id_str,
        dispatched=dispatched,
        media_url=media_url,
        order_ref=order_ref,
        upi_uri=upi_uri,
    )
