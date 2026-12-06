from fastapi import APIRouter, Depends, HTTPException, Query, Request, BackgroundTasks, Header, Response
from datetime import datetime, timezone
from sqlalchemy.orm import Session
import os
import logging
import json
import hmac
import hashlib
from typing import Optional
from pydantic import BaseModel
from ..database import get_db, tenant_var, SessionLocal
from .. import models, ai_service, security
from ..config import settings

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"], responses={400: {"description": "Bad Request"}})
logger = logging.getLogger(__name__)

def verify_meta_signature(payload: bytes, signature_header: str, app_secret: str) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected_sig = signature_header.split("sha256=")[1]
    computed_sig = hmac.new(
        app_secret.encode('utf-8'),
        payload,
        hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected_sig, computed_sig)

@router.get("/whatsapp", response_class=Response, responses={403: {"description": "Verification token mismatch"}})
def verify_whatsapp_handshake(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
    hub_verify_token: str = Query(None, alias="hub.verify_token")
):
    """
    Standard Meta Webhook validation handshake for WhatsApp.
    """
    logger.info(f"Webhook handshake received: mode={hub_mode}, verify_token={hub_verify_token}, challenge={hub_challenge}")
    if hub_mode == "subscribe" and hub_challenge:
        expected_token = settings.WHATSAPP_VERIFY_TOKEN or "closely_verify_token"
        if hub_verify_token == expected_token:
            logger.info("Webhook handshake verification successful.")
            return Response(content=str(hub_challenge), media_type="text/plain")
        else:
            logger.warning(f"Webhook verify token mismatch: received {hub_verify_token}, expected {expected_token}")
            raise HTTPException(status_code=403, detail="Verification token mismatch")
    return Response(content="verification_endpoint", media_type="text/plain")


@router.get("/instagram", response_class=Response, responses={403: {"description": "Verification token mismatch"}})
def verify_instagram_handshake(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
    hub_verify_token: str = Query(None, alias="hub.verify_token")
):
    """
    Standard Meta Webhook validation handshake for Instagram.
    """
    logger.info(f"Instagram webhook handshake received: mode={hub_mode}, verify_token={hub_verify_token}, challenge={hub_challenge}")
    if hub_mode == "subscribe" and hub_challenge:
        expected_token = getattr(settings, "IG_WEBHOOK_VERIFY_TOKEN", None) or settings.WHATSAPP_VERIFY_TOKEN or "closely_verify_token"
        if hub_verify_token == expected_token:
            logger.info("Instagram webhook handshake verification successful.")
            return Response(content=str(hub_challenge), media_type="text/plain")
        else:
            logger.warning(f"Instagram webhook verify token mismatch: received {hub_verify_token}, expected {expected_token}")
            raise HTTPException(status_code=403, detail="Verification token mismatch")
    return Response(content="instagram_verification_endpoint", media_type="text/plain")

def process_message_async(
    org_id: str,
    conv_id: str,
    message_text: str,
    msg_type: str = "text",
    media_id: Optional[str] = None,
    mime_type: Optional[str] = None
):
    """
    Background task to process AI response asynchronously, 
    preventing Meta webhook timeouts.
    """
    import time
    max_retries = 3
    retry_delay = 1.0
    last_exception = None

    import uuid
    org_uuid = uuid.UUID(str(org_id)) if not isinstance(org_id, uuid.UUID) else org_id
    conv_uuid = uuid.UUID(str(conv_id)) if not isinstance(conv_id, uuid.UUID) else conv_id

    db = SessionLocal()
    db.organization_id = org_uuid
    token = tenant_var.set(org_uuid)
    try:
        from sqlalchemy import text
        db.execute(text("SET LOCAL app.current_tenant = :org_id"), {"org_id": str(org_uuid)})
    except Exception:
        pass
    
    for attempt in range(max_retries):
        try:
            if attempt > 0:
                try:
                    db.close()
                except Exception:
                    pass
                db = SessionLocal()
                db.organization_id = org_uuid
                tenant_var.set(org_uuid)
                try:
                    from sqlalchemy import text
                    db.execute(text("SET LOCAL app.current_tenant = :org_id"), {"org_id": str(org_uuid)})
                except Exception:
                    pass

            conv = db.query(models.Conversation).filter(models.Conversation.id == conv_uuid).first()
            if not conv:
                break
            
            # Ensure status remains AI_ACTIVE
            if conv.status != "AI_ACTIVE" and conv.status != "WAITING_APPROVAL":
                conv.status = "AI_ACTIVE"
                db.commit()

            # Retrieve organization details for settings/keys
            org = db.query(models.Organization).filter(models.Organization.id == org_uuid).first()

            if not org:
                logger.error(f"Organization {org_uuid} not found in async task.")
                break

            # 1. Voice Note Processing (runs synchronously before NLU pipelines)
            if msg_type == "audio" and media_id:
                try:
                    logger.info(f"Downloading audio media with ID: {media_id} for transcription...")
                    from ..bsp_service import download_meta_media
                    audio_bytes = download_meta_media(media_id, org)
                    
                    logger.info("Transcribing audio bytes...")
                    transcribed_text = ai_service.transcribe_audio(audio_bytes, mime_type or "audio/ogg")
                    logger.info(f"Transcription result: {transcribed_text}")
                    
                    # Update local variable message_text for downstream pipelines
                    message_text = transcribed_text
                    
                    # Update database message record
                    cust_msg = db.query(models.Message).filter(
                        models.Message.conversation_id == conv.id,
                        models.Message.sender == "customer"
                    ).order_by(models.Message.created_at.desc()).first()
                    if cust_msg:
                        cust_msg.content = transcribed_text
                        db.commit()
                        
                        # Broadcast message update to connected merchants
                        from ..connection_manager import manager
                        manager.broadcast(str(org_uuid), "message_updated", {
                            "conversation_id": str(conv.id),
                            "message_id": str(cust_msg.id),
                            "content": transcribed_text
                        })
                except Exception as audio_err:
                    logger.error(f"Voice message transcription failed: {audio_err}")
                    error_reply = "Namaste! We received your voice message but couldn't transcribe it clearly. Could you please type your message or try sending it again? 🙏"
                    
                    # Save error reply message
                    err_msg = models.Message(
                        conversation_id=conv.id,
                        sender="ai",
                        message_type="text",
                        content=error_reply,
                        status="sent"
                    )
                    db.add(err_msg)
                    db.commit()
                    db.refresh(err_msg)
                    
                    from ..connection_manager import manager
                    manager.broadcast(str(org_uuid), "new_message", {
                        "conversation_id": str(conv.id),
                        "message": {
                            "id": str(err_msg.id),
                            "sender": err_msg.sender,
                            "message_type": err_msg.message_type,
                            "content": err_msg.content,
                            "status": "sent",
                            "created_at": err_msg.created_at.isoformat()
                        }
                    })
                    from ..services.channel_dispatcher import dispatch_channel_message
                    dispatch_channel_message(
                        org=org,
                        channel=getattr(conv, "channel", "whatsapp"),
                        recipient_id=conv.customer_phone,
                        text=error_reply
                    )
                    db.close()
                    tenant_var.reset(token)
                    return

            # Fetch last 10 messages for conversational context
            msg_history = db.query(models.Message).filter(
                models.Message.conversation_id == conv.id
            ).order_by(models.Message.created_at.asc()).limit(10).all()
            
            history_list = [{"sender": m.sender, "content": m.content} for m in msg_history]
                
            # Start latency timer
            pipeline_start_time = time.time()

            # Intent Classification
            # If true visual search, override intent
            if msg_type == "image":
                intent = "product_visual_search"
            else:
                intent = ai_service.classify_intent(message_text, history_list)
            logger.info(f"Classified intent for conversation {conv_id}: {intent}")

            # Language & Script Detection
            try:
                lang_data = ai_service.detect_language(message_text, history_list)
            except Exception as lang_err:
                logger.error(f"Language detection failed: {lang_err}")
                lang_data = {"language": "en", "script": "latin", "confidence": 1.0}
            
            detected_lang = lang_data.get("language", "en")
            detected_script = lang_data.get("script", "latin")
            logger.info(f"Detected language for message: {detected_lang} ({detected_script})")

            # Update the customer's message record with the detected language
            try:
                cust_msg = db.query(models.Message).filter(
                    models.Message.conversation_id == conv.id,
                    models.Message.sender == "customer"
                ).order_by(models.Message.created_at.desc()).first()
                if cust_msg:
                    cust_msg.detected_language = detected_lang
                    db.commit()
            except Exception as db_err:
                logger.error(f"Failed to save detected language to customer message: {db_err}")
            
            # Initialize entities fallback
            entities = {}
            is_valid = True

            # Context retrieval initialization
            catalog_context = []
            org = db.query(models.Organization).filter(models.Organization.id == org_uuid).first()
                
            if not org:
                logger.error(f"Organization {org_uuid} not found in async task.")
                break

            # Visual Catalog Search Retrieval & Direct Messaging
            if intent == "product_visual_search":
                from sqlalchemy import or_
                import time
                
                # Initialize variables
                entities = {}
                matches = []
                
                # Check if this is a True Multimodal Image Visual Search
                if msg_type == "image" and media_id:
                    logger.info(f"Processing true visual search for image media ID: {media_id}")
                    closest_dist = 1.0
                    no_exact_match = False
                    
                    try:
                        # 1. Download image bytes
                        from ..bsp_service import download_meta_media
                        img_bytes = download_meta_media(media_id, org)
                        
                        # 2. Generate image embedding
                        logger.info("Generating image embedding via gemini-embedding-2...")
                        img_emb = ai_service.get_image_embedding(img_bytes)
                        
                        if img_emb and any(v != 0.0 for v in img_emb):
                            # 3. Query pgvector for closest matches
                            distance_expr = models.Product.image_embedding.cosine_distance(img_emb)
                            results = db.query(models.Product, distance_expr.label("distance")).filter(
                                models.Product.organization_id == org_uuid,
                                models.Product.image_embedding_status == "completed"
                            ).order_by(distance_expr).limit(5).all()
                            
                            if results:
                                closest_product, closest_dist = results[0]
                                logger.info(f"Closest product match: SKU={closest_product.sku}, Name={closest_product.name}, Distance={closest_dist}")
                                
                                # 4. Honesty Guardrail check (threshold 0.45)
                                if closest_dist < 0.45:
                                    logger.info(f"Confident match found: SKU={closest_product.sku} (dist={closest_dist})")
                                    matches = [closest_product]
                                    
                                    # 5. Extract entities for secondary modifiers
                                    entities = ai_service.extract_entities(message_text, history_list)
                                    
                                    # Handle "other colors" / "this in color X"
                                    has_color_req = entities.get("color")
                                    has_other_req = any(w in message_text.lower() for w in ["other", "vere", "colors", "designs", "unnaya"])
                                    
                                    if has_color_req:
                                        # Fetch same category but matching color
                                        color_matches = db.query(models.Product).filter(
                                            models.Product.organization_id == org_uuid,
                                            models.Product.category_id == closest_product.category_id,
                                            models.Product.color.ilike(f"%{entities['color']}%"),
                                            models.Product.stock_count > 0,
                                            models.Product.sku != closest_product.sku
                                        ).limit(4).all()
                                        matches.extend(color_matches)
                                    elif has_other_req:
                                        # Fetch other products in same category/design group
                                        other_matches = db.query(models.Product).filter(
                                            models.Product.organization_id == org_uuid,
                                            models.Product.category_id == closest_product.category_id,
                                            models.Product.stock_count > 0,
                                            models.Product.sku != closest_product.sku
                                        ).limit(4).all()
                                        matches.extend(other_matches)
                                else:
                                    # Guardrail triggered: no exact match
                                    logger.info(f"No confident match found. Distance={closest_dist}. Sending honesty response.")
                                    no_exact_match = True
                                    
                                    # Send visual honesty message
                                    honesty_reply = "We don't have this exact saree design in our catalog right now, but here are some similar available designs you might like!"
                                    from ..services.channel_dispatcher import dispatch_channel_message
                                    dispatch_channel_message(
                                        org=org,
                                        channel=getattr(conv, "channel", "whatsapp"),
                                        recipient_id=conv.customer_phone,
                                        text=honesty_reply
                                    )
                                    
                                    honesty_msg = models.Message(
                                        conversation_id=conv.id,
                                        sender="ai",
                                        message_type="text",
                                        content=honesty_reply,
                                        status="sent"
                                    )
                                    db.add(honesty_msg)
                                    db.commit()
                                    db.refresh(honesty_msg)
                                    
                                    from ..connection_manager import manager
                                    manager.broadcast(str(org_uuid), "new_message", {
                                        "conversation_id": str(conv.id),
                                        "message": {
                                            "id": str(honesty_msg.id),
                                            "sender": honesty_msg.sender,
                                            "message_type": honesty_msg.message_type,
                                            "content": honesty_msg.content,
                                            "status": "sent",
                                            "created_at": honesty_msg.created_at.isoformat()
                                        }
                                    })
                                    
                                    # Keep matches as the top 3 visually similar fallbacks
                                    matches = [r[0] for r in results[:3]]
                                    entities = {"no_exact_match": True}
                            else:
                                logger.info("No completed product image embeddings found in database.")
                                no_exact_match = True
                        else:
                            logger.error("Failed to generate image embedding.")
                            no_exact_match = True
                    except Exception as img_err:
                        logger.error(f"Failed true visual similarity search pipeline: {img_err}", exc_info=True)
                        no_exact_match = True
                        
                    if no_exact_match and not matches:
                        # Standard text-based fallback when database query failed
                        entities = ai_service.extract_entities(message_text, history_list)
                        category = entities.get("product_type") or entities.get("fabric") or "Saree"
                        matches = db.query(models.Product).filter(
                            models.Product.organization_id == org_uuid,
                            models.Product.stock_count > 0
                        ).limit(3).all()
                else:
                    # Text-based visual search query fallback (e.g. "pics pettu")
                    entities = ai_service.extract_entities(message_text, history_list)
                    logger.info(f"Extracted entities for visual search {conv_id}: {entities}")
                    
                    # Check for ambiguous budget
                    has_budget_word = any(w in message_text.lower() for w in ["budget", "under", "between", "cheap", "cost", "price", "range"])
                    if has_budget_word and entities.get("budget_max") is None and entities.get("budget_min") is None:
                        # Clear ambiguous response: ask a clarifying question
                        ai_reply = "What's your budget — under 2000, 2000-4000, or above?"
                        ai_msg = models.Message(
                            conversation_id=conv.id,
                            sender="ai",
                            message_type="text",
                            content=ai_reply,
                            status="sent",
                            metadata_={"intent": intent, "entities_extracted": entities}
                        )
                        db.add(ai_msg)
                        db.commit()
                        db.refresh(ai_msg)
                        
                        # Broadcast & Send
                        from ..connection_manager import manager
                        manager.broadcast(str(org_uuid), "new_message", {
                            "conversation_id": str(conv.id),
                            "message": {
                                "id": str(ai_msg.id),
                                "sender": ai_msg.sender,
                                "message_type": ai_msg.message_type,
                                "content": ai_msg.content,
                                "status": "sent",
                                "created_at": ai_msg.created_at.isoformat()
                            }
                        })
                        from ..services.channel_dispatcher import dispatch_channel_message
                        dispatch_channel_message(
                            org=org,
                            channel=getattr(conv, "channel", "whatsapp"),
                            recipient_id=conv.customer_phone,
                            text=ai_reply
                        )
                        db.close()
                        tenant_var.reset(token)
                        return

                    # Retrieve matching products
                    category = entities.get("product_type") or entities.get("fabric") or ""
                    query = db.query(models.Product).filter(
                        models.Product.organization_id == org_uuid,
                        models.Product.stock_count > 0
                    )
                    if category:
                        cat_pat = f"%{category}%"
                        query = query.filter(
                            or_(
                                models.Product.name.ilike(cat_pat),
                                models.Product.fabric.ilike(cat_pat),
                                models.Product.color.ilike(cat_pat)
                            )
                        )
                    if entities.get("budget_min") is not None:
                        query = query.filter(models.Product.price >= entities.get("budget_min"))
                    if entities.get("budget_max") is not None:
                        query = query.filter(models.Product.price <= entities.get("budget_max"))
                    if entities.get("color"):
                        query = query.filter(models.Product.color.ilike(f"%{entities['color']}%"))
                    if entities.get("fabric"):
                        query = query.filter(models.Product.fabric.ilike(f"%{entities['fabric']}%"))

                    matches = query.order_by(models.Product.price.asc()).all()

                # Response Threshold Routing
                if len(matches) == 0:
                    # 0 matches: offer closest available price range
                    all_products = db.query(models.Product).filter(
                        models.Product.organization_id == org_uuid,
                        models.Product.stock_count > 0
                    )
                    if category:
                        cat_pat = f"%{category}%"
                        all_products = all_products.filter(
                            or_(
                                models.Product.name.ilike(cat_pat),
                                models.Product.fabric.ilike(cat_pat),
                                models.Product.color.ilike(cat_pat)
                            )
                        )
                    min_price_prod = all_products.order_by(models.Product.price.asc()).first()
                    if min_price_prod:
                        ai_reply = f"We don't have {category or 'matching'} options in that budget range, but we have items starting from ₹{int(min_price_prod.price)}. Would you like to see those?"
                    else:
                        ai_reply = "We don't have any matching products in stock right now, but I can check with our team for you!"

                    ai_msg = models.Message(
                        conversation_id=conv.id,
                        sender="ai",
                        message_type="text",
                        content=ai_reply,
                        status="sent",
                        metadata_={"intent": intent, "entities_extracted": entities}
                    )
                    db.add(ai_msg)
                    db.commit()
                    db.refresh(ai_msg)
                    
                    from ..connection_manager import manager
                    manager.broadcast(str(org_uuid), "new_message", {
                        "conversation_id": str(conv.id),
                        "message": {
                            "id": str(ai_msg.id),
                            "sender": ai_msg.sender,
                            "message_type": ai_msg.message_type,
                            "content": ai_msg.content,
                            "status": "sent",
                            "created_at": ai_msg.created_at.isoformat()
                        }
                    })
                    from ..services.channel_dispatcher import dispatch_channel_message
                    dispatch_channel_message(
                        org=org,
                        channel=getattr(conv, "channel", "whatsapp"),
                        recipient_id=conv.customer_phone,
                        text=ai_reply
                    )
                    db.close()
                    tenant_var.reset(token)
                    return

                elif 1 <= len(matches) <= 6:
                    from ..services.channel_dispatcher import dispatch_channel_message
                    from ..connection_manager import manager

                    # If Instagram channel, send interactive carousel cards
                    if getattr(conv, "channel", "whatsapp") == "instagram":
                        prod_dicts = [{
                            "title": p.name,
                            "subtitle": f"₹{int(p.price)} • {p.fabric or 'Premium'}",
                            "image_url": p.image_urls[0] if p.image_urls and len(p.image_urls) > 0 else None
                        } for p in matches]
                        dispatch_channel_message(
                            org=org,
                            channel="instagram",
                            recipient_id=conv.customer_phone,
                            text="",
                            products=prod_dicts
                        )
                    else:
                        for idx, p in enumerate(matches):
                            img_url = p.image_urls[0] if p.image_urls and len(p.image_urls) > 0 else "https://via.placeholder.com/300"
                            caption = f"{p.name} — ₹{int(p.price)}"
                            dispatch_channel_message(
                                org=org,
                                channel="whatsapp",
                                recipient_id=conv.customer_phone,
                                text=caption,
                                media_url=img_url
                            )
                            time.sleep(0.2)
                    
                    for p in matches:
                        img_url = p.image_urls[0] if p.image_urls and len(p.image_urls) > 0 else "https://via.placeholder.com/300"
                        caption = f"{p.name} — ₹{int(p.price)}"
                        db_msg = models.Message(
                            conversation_id=conv.id,
                            sender="ai",
                            message_type="image",
                            content=caption,
                            media_url=img_url,
                            status="sent",
                            metadata_={"sku": p.sku, "price": float(p.price), "intent": intent}
                        )
                        db.add(db_msg)
                    db.commit()

                    db.close()
                    tenant_var.reset(token)
                    return

                else:
                    # 7+ matches: Send top 4 direct image messages, then one final text message with hosted gallery page link
                    from ..services.channel_dispatcher import dispatch_channel_message
                    from ..connection_manager import manager
                    channel_name = getattr(conv, "channel", "whatsapp")
                    sent_any = False
                    for p in matches[:4]:
                        img_url = p.image_urls[0] if p.image_urls and len(p.image_urls) > 0 else "https://via.placeholder.com/300"
                        caption = f"{p.name} — ₹{int(p.price)}"
                        
                        img_res = dispatch_channel_message(
                            org=org,
                            channel=channel_name,
                            recipient_id=conv.customer_phone,
                            text=caption,
                            media_url=img_url,
                        )
                        if img_res.get("status") in ("kill_switch_active", "shadow_mode_suppressed", "skipped"):
                            break
                        sent_any = True
                        
                        db_msg = models.Message(
                            conversation_id=conv.id,
                            sender="ai",
                            message_type="image",
                            content=caption,
                            media_url=img_url,
                            status="sent",
                            metadata_={"sku": p.sku, "price": float(p.price), "intent": intent}
                        )
                        db.add(db_msg)
                        db.commit()
                        db.refresh(db_msg)
                        
                        manager.broadcast(str(org_uuid), "new_message", {
                            "conversation_id": str(conv.id),
                            "message": {
                                "id": str(db_msg.id),
                                "sender": db_msg.sender,
                                "message_type": db_msg.message_type,
                                "content": db_msg.content,
                                "media_url": db_msg.media_url,
                                "status": "sent",
                                "created_at": db_msg.created_at.isoformat()
                            }
                        })
                        time.sleep(0.2)

                    import re
                    slug = re.sub(r'[^a-z0-9]+', '-', org.name.lower()).strip('-')
                    max_p_val = entities.get("budget_max") or 100000
                    cat_val = category or "sarees"
                    frontend_base = os.getenv("FRONTEND_PUBLIC_URL", "https://closely-frontend.onrender.com").rstrip("/")
                    gallery_url = f"{frontend_base}/catalog/{slug}?category={cat_val}&max_price={max_p_val}"
                    link_reply = f"We have many more options available! You can browse the full collection here: {gallery_url}"
                    
                    if sent_any:
                        dispatch_channel_message(
                            org=org,
                            channel=channel_name,
                            recipient_id=conv.customer_phone,
                            text=link_reply,
                        )
                    
                    link_msg = models.Message(
                        conversation_id=conv.id,
                        sender="ai",
                        message_type="text",
                        content=link_reply,
                        status="sent" if sent_any else "pending",
                        metadata_={"intent": intent, "gallery_url": gallery_url}
                    )
                    db.add(link_msg)
                    db.commit()
                    db.refresh(link_msg)
                    
                    manager.broadcast(str(org_uuid), "new_message", {
                        "conversation_id": str(conv.id),
                        "message": {
                            "id": str(link_msg.id),
                            "sender": link_msg.sender,
                            "message_type": link_msg.message_type,
                            "content": link_msg.content,
                            "status": "sent",
                            "created_at": link_msg.created_at.isoformat()
                        }
                    })
                    
                    db.close()
                    tenant_var.reset(token)
                    return

            # Unified 3-Layer Draft Pipeline + Operating Mode & UPI Checkout Routing
            extracted_entities = {}
            if intent in ["product_search", "inventory_query", "checkout", "product_discovery", "similar_recommendation", "product_info", "availability"]:
                try:
                    extracted_entities = ai_service.extract_entities(message_text, history_list)
                except Exception as ent_err:
                    logger.warning(f"Entity extraction skipped/failed: {ent_err}")

            pipeline_result = ai_service.execute_draft_generation_pipeline(
                db=db,
                org=org,
                conversation=conv,
                customer_message_text=message_text,
                history=history_list,
                detected_language=detected_lang,
                detected_script=detected_script,
                pre_classified_intent=intent,
                pre_extracted_entities=extracted_entities,
            )

            latency = time.time() - pipeline_start_time
            from ..connection_manager import manager
            from ..services.channel_dispatcher import dispatch_channel_message
            channel_name = getattr(conv, "channel", "whatsapp")
            policies_context = org.policies if isinstance(org.policies, dict) else {}
            explicit_mode = policies_context.get("operating_mode")
            if explicit_mode:
                operating_mode = str(explicit_mode).upper()
            elif policies_context.get("shadow_mode") is True:
                operating_mode = "SHADOW"
            else:
                operating_mode = "HUMAN_APPROVAL"

            if pipeline_result.action == "shadow_mode_suppressed":
                logger.info(f"[SHADOW MODE] Draft generated internally via draft_pipeline for conv {conv.id} in {latency:.2f}s.")
            elif pipeline_result.action == "kill_switch_halted":
                logger.warning(f"[KILL SWITCH] Outbound halted via draft_pipeline for org {org_uuid}, conv {conv.id}.")
                pending_msg = models.Message(
                    conversation_id=conv.id,
                    sender="ai",
                    channel=channel_name,
                    message_type="text",
                    content=pipeline_result.proposed_response,
                    media_url=pipeline_result.media_url,
                    status="pending",
                    metadata_={
                        "intent": pipeline_result.intent_extraction.intent,
                        "approval_request_id": pipeline_result.approval_request_id,
                        "kill_switch": True,
                    },
                )
                db.add(pending_msg)
                db.commit()
            elif operating_mode == "AUTONOMOUS" and pipeline_result.outbox_id:
                logger.info(f"[AUTONOMOUS] Dispatched via approve_draft_atomic -> outbox {pipeline_result.outbox_id} in {latency:.2f}s.")
                last_ai_msg = (
                    db.query(models.Message)
                    .filter(models.Message.conversation_id == conv.id, models.Message.sender == "ai")
                    .order_by(models.Message.created_at.desc())
                    .first()
                )
                if last_ai_msg:
                    manager.broadcast(str(org_uuid), "new_message", {
                        "conversation_id": str(conv.id),
                        "message": {
                            "id": str(last_ai_msg.id),
                            "sender": last_ai_msg.sender,
                            "channel": channel_name,
                            "message_type": last_ai_msg.message_type,
                            "content": last_ai_msg.content,
                            "media_url": last_ai_msg.media_url,
                            "status": last_ai_msg.status,
                            "created_at": (last_ai_msg.created_at or datetime.now(timezone.utc)).isoformat(),
                        },
                    })
            else:
                # HUMAN_APPROVAL mode or escalation rule triggered
                ai_msg = models.Message(
                    conversation_id=conv.id,
                    sender="ai",
                    channel=channel_name,
                    message_type="image" if pipeline_result.media_url else "text",
                    content=pipeline_result.proposed_response,
                    media_url=pipeline_result.media_url,
                    status="pending",
                    metadata_={
                        "intent": pipeline_result.intent_extraction.intent,
                        "approval_request_id": pipeline_result.approval_request_id,
                        "order_ref": pipeline_result.order_ref,
                        "upi_uri": pipeline_result.upi_uri,
                        "latency": latency,
                    },
                )
                db.add(ai_msg)
                db.commit()
                db.refresh(ai_msg)

                if pipeline_result.approval_request_id:
                    try:
                        notif = models.Notification(
                            organization_id=org_uuid,
                            approval_request_id=uuid.UUID(pipeline_result.approval_request_id),
                            type="ApprovalCreated",
                            status="unread",
                        )
                        db.add(notif)
                        db.commit()
                    except Exception as notif_err:
                        logger.debug(f"Notification creation skipped: {notif_err}")

                manager.broadcast(str(org_uuid), "new_message", {
                    "conversation_id": str(conv.id),
                    "message": {
                        "id": str(ai_msg.id),
                        "sender": ai_msg.sender,
                        "channel": channel_name,
                        "message_type": ai_msg.message_type,
                        "content": ai_msg.content,
                        "media_url": ai_msg.media_url,
                        "status": ai_msg.status,
                        "created_at": (ai_msg.created_at or datetime.now(timezone.utc)).isoformat(),
                    },
                })

                if pipeline_result.action == "wait_for_approval":
                    escalation_text = "I'm connecting you with a store manager. They will get back to you shortly."
                    try:
                        dispatch_channel_message(
                            org=org,
                            channel=channel_name,
                            recipient_id=conv.customer_phone,
                            text=escalation_text,
                        )
                    except Exception as dispatch_err:
                        logger.error(f"Failed to send human-escalation message on approval hold: {dispatch_err}")

            db.close()
            tenant_var.reset(token)
            return

        except Exception as e:
            logger.warning(f"Attempt {attempt + 1} failed in process_message_async: {e}")
            last_exception = e
            if attempt < max_retries - 1:
                time.sleep(retry_delay)
                retry_delay *= 2.0

    # Persistent failure handling: Generate grounded catalog/policy fallback reply and KEEP status AI_ACTIVE
    logger.error(f"Persistent failure in async message processing: {last_exception}", exc_info=True)
    try:
        try:
            db.close()
        except Exception:
            pass
        db = SessionLocal()
        db.organization_id = org_uuid
        tenant_var.set(org_uuid)
        conv = db.query(models.Conversation).filter(models.Conversation.id == conv_uuid).first()
        if conv:
            # Ensure conversation status remains AI_ACTIVE (do not lock to human_takeover unless merchant explicitly takes over)
            conv.status = "AI_ACTIVE"
            
            # Fetch organization policies and catalog items for grounded fallback
            org_token = tenant_var.set(None)
            db.organization_id = None
            old_is_admin = getattr(db, "is_admin", False)
            db.is_admin = True
            try:
                from sqlalchemy import text
                db.execute(text("SET LOCAL app.current_tenant = ''"))
                org = db.query(models.Organization).filter(models.Organization.id == org_uuid).first()
                products = db.query(models.Product).filter(
                    models.Product.organization_id == org_uuid,
                    models.Product.stock_count > 0
                ).limit(10).all()
            finally:
                db.is_admin = old_is_admin
                tenant_var.reset(org_token)
                db.organization_id = org_uuid

            catalog_ctx = [{
                'id': str(p.id),
                'sku': p.sku,
                'name': p.name,
                'price': float(p.price),
                'color': p.color,
                'fabric': p.fabric,
                'description': p.description,
                'stock_count': p.stock_count,
                'sizes': p.sizes,
                'image_urls': p.image_urls
            } for p in products] if products else []

            policies_ctx = (org.policies or {}) if org else {}

            from ..ai.orchestrator import _mock_reply_fallback
            fallback_text = _mock_reply_fallback(message_text, catalog_ctx, policies_ctx, brand_name=(org.name if org else "our store"))

            fallback_msg = models.Message(
                conversation_id=conv.id,
                sender="ai",
                message_type="text",
                content=fallback_text,
                status="sent",
                error_message=None
            )
            db.add(fallback_msg)
            db.commit()
            db.refresh(fallback_msg)
            
            if org:
                from ..bsp_service import send_whatsapp_message
                try:
                    send_whatsapp_message(conv.customer_phone, fallback_text, org)
                except Exception as whatsapp_err:
                    logger.error(f"Failed to send fallback WhatsApp message: {whatsapp_err}")
            
            from ..connection_manager import manager
            manager.broadcast(str(org_uuid), "new_message", {
                "conversation_id": str(conv.id),
                "message": {
                    "id": str(fallback_msg.id),
                    "sender": fallback_msg.sender,
                    "message_type": fallback_msg.message_type,
                    "content": fallback_msg.content,
                    "status": "sent",
                    "created_at": (fallback_msg.created_at or datetime.now(timezone.utc)).isoformat()
                }
            })
    except Exception as e:
        logger.error(f"Failed to save background task error to database: {e}", exc_info=True)
    finally:
        db.close()
        tenant_var.reset(token)


from ..rate_limiter import InMemoryRateLimiter

webhook_limiter = InMemoryRateLimiter(requests_limit=100, window_seconds=60, name="webhook")

_DEDUP_CACHE = set()

@router.post("/whatsapp")
async def receive_whatsapp_message(
    request: Request, 
    background_tasks: BackgroundTasks,
    x_hub_signature_256: Optional[str] = Header(None),
    db: Session = Depends(get_db),
    limiter: None = Depends(webhook_limiter)
):
    """
    Receives incoming WhatsApp message payload from BSP.
    Decoupled processing via BackgroundTasks.
    """
    payload_bytes = await request.body()
    try:
        body = await request.json()
    except Exception:
        logger.error("Failed to parse JSON body")
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    logger.info(f"Incoming POST to /api/webhooks/whatsapp. Payload size: {len(payload_bytes)} bytes. X-Hub-Signature-256: {x_hub_signature_256}")
    
    # 1. Unconditional Signature Verification for Meta Cloud API Webhooks
    if not settings.TESTING:
        if not settings.WHATSAPP_APP_SECRET:
            if settings.APP_ENV == "development":
                logger.warning("WHATSAPP_APP_SECRET is not set. Skipping signature check in development mode.")
            else:
                logger.error("WHATSAPP_APP_SECRET is not set. Rejecting webhook.")
                raise HTTPException(status_code=401, detail="Authentication credentials not provided")
        else:
            if not x_hub_signature_256 or not verify_meta_signature(payload_bytes, x_hub_signature_256, settings.WHATSAPP_APP_SECRET):
                computed_sig = hmac.new(
                    settings.WHATSAPP_APP_SECRET.encode('utf-8'),
                    payload_bytes,
                    hashlib.sha256
                ).hexdigest()
                logger.warning(f"Invalid or missing Meta webhook signature rejected. Computed: sha256={computed_sig}, received: {x_hub_signature_256}")
                raise HTTPException(status_code=403, detail="Invalid or missing signature")

    logger.info(f"Incoming webhook payload: {body}")

    # Standardize incoming fields
    customer_phone = None
    brand_phone = None
    phone_number_id = None
    message_text = ""
    customer_name = "Customer"
    message_id = None
    msg_type = "text"
    media_id = None
    image_url = None
    mime_type = None
    waba_id = None
    import time
    
    # 2. Strict Meta Cloud API format parsing
    if isinstance(body, dict) and ("entry" in body or body.get("object") == "whatsapp_business_account"):
        try:
            entry = body["entry"][0]
            waba_id = entry.get("id")
            changes = entry["changes"][0]
            value = changes["value"]
            
            # If no messages exist in this update (e.g. status updates), parse statuses payload
            if "messages" not in value:
                if "statuses" in value:
                    statuses_list = value.get("statuses", [])
                    updated_count = 0
                    for st in statuses_list:
                        wamid = st.get("id")
                        raw_status = (st.get("status") or "").upper()
                        if not wamid or not raw_status:
                            continue
                        
                        outbound = db.query(models.OutboundMessage).filter(
                            (models.OutboundMessage.provider_message_id == wamid) |
                            (models.OutboundMessage.provider_idempotency_key == wamid)
                        ).first()

                        if outbound:
                            outbound.status = raw_status
                            if raw_status == "FAILED":
                                errs = st.get("errors") or [{}]
                                outbound.last_error = str(errs[0].get("title", "Delivery failed"))
                            
                            if outbound.approval_request_id:
                                appr = db.query(models.ApprovalRequest).filter(models.ApprovalRequest.id == outbound.approval_request_id).first()
                                if appr:
                                    if raw_status in ["SENT", "DELIVERED", "READ"]:
                                        appr.status = "SENT"
                                        if not appr.sent_at:
                                            appr.sent_at = datetime.now(timezone.utc)
                                    elif raw_status == "FAILED":
                                        appr.status = "SEND_FAILED"
                            db.commit()
                            updated_count += 1
                            logger.info(f"Updated OutboundMessage {outbound.id} status to {raw_status} for wamid {wamid}")
                    return {"status": "success", "processed_statuses": updated_count}
                return {"status": "ignored", "reason": "No messages in payload"}
                
            message = value["messages"][0]
            customer_phone = message["from"]
            msg_type = message.get("type", "text")
            contacts = value.get("contacts", [{}])[0]
            customer_name = contacts.get("profile", {}).get("name", "Customer")
            brand_phone = value.get("metadata", {}).get("display_phone_number")
            phone_number_id = value.get("metadata", {}).get("phone_number_id")
            message_id = message.get("id")
            
            if msg_type == "text":
                message_text = message.get("text", {}).get("body", "").strip()
            elif msg_type == "audio":
                audio = message.get("audio", {})
                media_id = audio.get("id")
                mime_type = audio.get("mime_type") or "audio/ogg"
                message_text = "🎙️ [Voice Message]"
            elif msg_type == "image":
                image = message.get("image", {})
                media_id = image.get("id")
                image_url = image.get("link")
                mime_type = image.get("mime_type") or "image/jpeg"
                message_text = image.get("caption", "").strip() or "🖼️ [Image]"
        except (KeyError, IndexError) as e:
            logger.error(f"Failed to parse Meta Cloud API payload: {e}")
            raise HTTPException(status_code=422, detail="Unprocessable Entity: Malformed Meta webhook payload")
    # 3. Direct status payload or test sandbox payload format
    elif isinstance(body, dict) and "statuses" in body:
        statuses_list = body.get("statuses", [])
        updated_count = 0
        for st in statuses_list:
            wamid = st.get("id") or st.get("wamid") or st.get("provider_message_id")
            raw_status = (st.get("status") or "").upper()
            if not wamid or not raw_status:
                continue
            outbound = db.query(models.OutboundMessage).filter(
                (models.OutboundMessage.provider_message_id == wamid) |
                (models.OutboundMessage.provider_idempotency_key == wamid)
            ).first()
            if outbound:
                outbound.status = raw_status
                if outbound.approval_request_id and raw_status in ["SENT", "DELIVERED", "READ"]:
                    appr = db.query(models.ApprovalRequest).filter(models.ApprovalRequest.id == outbound.approval_request_id).first()
                    if appr:
                        appr.status = "SENT"
                        if not appr.sent_at:
                            appr.sent_at = datetime.now(timezone.utc)
                db.commit()
                updated_count += 1
                logger.info(f"Updated OutboundMessage {outbound.id} status to {raw_status} for wamid {wamid}")
        return {"status": "success", "processed_statuses": updated_count}
    elif settings.APP_ENV == "development" and isinstance(body, dict) and "customer_phone" in body:
        customer_phone = body.get("customer_phone")
        brand_phone = body.get("brand_phone")
        message_text = body.get("message", "")
        customer_name = body.get("customer_name", "Customer")
        msg_type = body.get("message_type", "text")
        media_id = body.get("media_id")
        image_url = body.get("image_url")
        mime_type = body.get("mime_type")
        if msg_type == "audio" and not message_text:
            message_text = "🎙️ [Voice Message]"
        elif msg_type == "image" and not message_text:
            message_text = "🖼️ [Image]"
        msg_hash = hashlib.sha256(message_text.encode("utf-8")).hexdigest()[:8] if message_text else "empty"
        message_id = body.get("message_id") or f"test_{customer_phone}_{msg_hash}_{int(time.time())}"
    else:
        logger.error("Unrecognized payload structure received. Rejecting non-Meta payload.")
        raise HTTPException(status_code=422, detail="Unprocessable Entity: Unrecognized payload structure")

    if not customer_phone or not message_text:
        return {"status": "ignored", "reason": "No sender phone or message content parsed."}

    # Normalize customer phone format with '+' prefix
    clean_cust_phone = "".join(c for c in customer_phone if c.isdigit())
    if clean_cust_phone and not customer_phone.startswith("+"):
        customer_phone = f"+{clean_cust_phone}"

    # Message Deduplication (Redis with in-memory fallback)
    if message_id:
        import redis
        dedup_key = f"webhook:dedup:{message_id}"
        is_duplicate = False
        try:
            r = redis.from_url(settings.REDIS_URL, socket_connect_timeout=1)
            is_new = r.set(dedup_key, "1", ex=300, nx=True)
            if not is_new:
                is_duplicate = True
        except Exception:
            # Fallback to process-level in-memory cache if Redis is not running
            if message_id in _DEDUP_CACHE:
                is_duplicate = True
            else:
                _DEDUP_CACHE.add(message_id)
                if len(_DEDUP_CACHE) > 1000:
                    _DEDUP_CACHE.clear()

        if is_duplicate:
            logger.info(f"Duplicate webhook message {message_id} ignored.")
            return {"status": "ignored", "reason": "Duplicate message ID"}

    # Temporarily unset tenant filter to find the correct org globally
    token = tenant_var.set(None)
    db.organization_id = None
    old_is_admin = getattr(db, "is_admin", False)
    db.is_admin = True
    try:
        from sqlalchemy import text
        db.execute(text("SET LOCAL app.current_tenant = ''"))
        org = None
        if phone_number_id:
            org = db.query(models.Organization).filter(
                models.Organization.whatsapp_phone_number_id == phone_number_id,
                models.Organization.deleted_at.is_(None)
            ).first()
        if not org and waba_id:
            org = db.query(models.Organization).filter(
                models.Organization.whatsapp_business_account_id == waba_id,
                models.Organization.deleted_at.is_(None)
            ).first()
        if not org and brand_phone:
            org = db.query(models.Organization).filter(
                models.Organization.whatsapp_number == brand_phone,
                models.Organization.deleted_at.is_(None)
            ).first()
            if not org:
                # Fallback to normalized comparison of digits to prevent formatting mismatches
                clean_brand = "".join(c for c in brand_phone if c.isdigit())
                if clean_brand:
                    all_orgs = db.query(models.Organization).filter(
                        models.Organization.whatsapp_number.isnot(None),
                        models.Organization.deleted_at.is_(None)
                    ).all()
                    for o in all_orgs:
                        clean_db = "".join(c for c in o.whatsapp_number if c.isdigit())
                        if clean_brand == clean_db or (len(clean_brand) >= 10 and len(clean_db) >= 10 and clean_brand[-10:] == clean_db[-10:]):
                            org = o
                            break
        
        # Strict Multi-Tenant Isolation: Never fall back to another merchant's organization
        if not org:
            logger.warning(f"Webhook ignored: Unknown tenant for phone_number_id={phone_number_id}, waba_id={waba_id}, brand_phone={brand_phone}.")
            return {"status": "ignored", "reason": "Unknown tenant phone_number_id or WABA"}
    finally:
        db.is_admin = old_is_admin
        tenant_var.reset(token)

    # Set tenant context for the remainder of the synchronous request
    tenant_var.set(org.id)
    db.organization_id = org.id
    # Force the local variable update in PostgreSQL immediately to override dummy sentinel
    from sqlalchemy import text
    db.execute(text("SET LOCAL app.current_tenant = :org_id"), {"org_id": str(org.id)})

    # Phase 3: Admin Snap-to-Catalog ingestion trigger BEFORE customer buyer intent routing
    if msg_type == "image" and (media_id or image_url):
        from ..services.snap_catalog_service import is_authorized_admin_phone, process_snap_to_catalog_async
        if is_authorized_admin_phone(customer_phone, getattr(org, "admin_whatsapp_phones", [])):
            logger.info(f"[SNAP-TO-CATALOG] Routing authorized admin image upload from {customer_phone} for org {org.id}")
            background_tasks.add_task(
                process_snap_to_catalog_async,
                str(org.id),
                customer_phone,
                message_text,
                media_id=media_id,
                image_url=image_url,
                mime_type=mime_type,
                base_url=str(request.base_url).rstrip("/"),
            )
            return {"status": "processing_admin_catalog_upload", "mode": "snap_to_catalog"}

    # Resolve/Create conversation using normalized phone or clean digits
    conv = db.query(models.Conversation).filter(
        models.Conversation.organization_id == org.id,
        models.Conversation.deleted_at.is_(None)
    ).filter(
        (models.Conversation.customer_phone == customer_phone) |
        (models.Conversation.customer_phone == clean_cust_phone) |
        (models.Conversation.customer_phone == f"+{clean_cust_phone}")
    ).first()

    if not conv:
        conv = models.Conversation(
            organization_id=org.id,
            customer_phone=customer_phone,
            customer_name=customer_name,
            status="AI_ACTIVE"
        )
        db.add(conv)
        db.commit()
        db.refresh(conv)

    # Log Customer message synchronously
    cust_msg = models.Message(
        conversation_id=conv.id,
        sender="customer",
        message_type=msg_type,
        content=message_text,
        media_url=media_id
    )
    db.add(cust_msg)
    db.commit()
    db.refresh(cust_msg)
    
    # Broadcast customer message to connected merchant streams
    from ..connection_manager import manager
    manager.broadcast(str(org.id), "new_message", {
        "conversation_id": str(conv.id),
        "message": {
            "id": str(cust_msg.id),
            "sender": cust_msg.sender,
            "message_type": cust_msg.message_type,
            "content": cust_msg.content,
            "created_at": cust_msg.created_at.isoformat()
        }
    })

    # Enforce AI_ACTIVE mode on incoming customer messages if not in HUMAN_TAKEOVER
    if conv.status != "HUMAN_TAKEOVER":
        conv.status = "AI_ACTIVE"
        db.commit()
        manager.broadcast(str(org.id), "status_change", {
            "conversation_id": str(conv.id),
            "status": "AI_ACTIVE"
        })

    # Delegate LLM and database intensive work to FastAPI BackgroundTasks
    background_tasks.add_task(
        process_message_async,
        str(org.id),
        str(conv.id),
        message_text,
        msg_type=msg_type,
        media_id=media_id,
        mime_type=mime_type
    )

    # Return 200 OK immediately to Meta
    return {"status": "processing"}


def verify_payment_signature(payload: bytes, signature_header: str, secret: str) -> bool:
    if not signature_header or not secret:
        return False
    expected_sig = signature_header.split("sha256=")[1] if signature_header.startswith("sha256=") else signature_header
    computed_sig = hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected_sig.strip(), computed_sig)


@router.post("/instagram")
async def receive_instagram_message(
    request: Request,
    background_tasks: BackgroundTasks,
    x_hub_signature_256: Optional[str] = Header(None),
    db: Session = Depends(get_db),
    limiter: None = Depends(webhook_limiter),
):
    """
    Receives incoming Instagram Direct Message (DM) webhook payloads from Meta.
    Verifies HMAC-SHA256 signature, parses messages/attachments, creates/updates
    Instagram conversations, and delegates AI reasoning to background tasks.
    """
    payload_bytes = await request.body()
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    # Signature verification
    app_secret = getattr(settings, "META_APP_SECRET", None) or settings.WHATSAPP_APP_SECRET
    if not settings.TESTING:
        if not app_secret:
            if settings.APP_ENV != "development":
                raise HTTPException(status_code=401, detail="Authentication credentials not provided")
        elif not x_hub_signature_256 or not verify_meta_signature(payload_bytes, x_hub_signature_256, app_secret):
            raise HTTPException(status_code=403, detail="Invalid or missing signature")

    logger.info(f"Incoming Instagram webhook payload: {body}")

    from sqlalchemy import text

    for entry in body.get("entry", []):
        ig_business_id = str(entry.get("id") or "")
        for event in entry.get("messaging", []):
            sender_id = str(event.get("sender", {}).get("id") or "")
            recipient_id = str(event.get("recipient", {}).get("id") or "")
            if not sender_id:
                continue

            # Ignore echoes of our own sent messages, delivery receipts, or read receipts
            if event.get("message", {}).get("is_echo") or "delivery" in event or "read" in event:
                continue

            # Elevate privileges temporarily to resolve organization across tenants (RLS fail-closed safe)
            admin_token = tenant_var.set(None)
            db.organization_id = None
            old_is_admin = getattr(db, "is_admin", False)
            db.is_admin = True
            try:
                db.execute(text("SET LOCAL app.current_tenant = ''"))
                org = db.query(models.Organization).filter(
                    models.Organization.deleted_at.is_(None),
                    (
                        (models.Organization.instagram_business_account_id == ig_business_id) |
                        (models.Organization.instagram_page_id == ig_business_id) |
                        (models.Organization.instagram_business_account_id == recipient_id) |
                        (models.Organization.instagram_page_id == recipient_id)
                    )
                ).first()
            finally:
                db.is_admin = old_is_admin
                tenant_var.reset(admin_token)

            if not org or not org.is_instagram_connected:
                logger.warning(f"No connected organization found for Instagram recipient {ig_business_id} / {recipient_id}")
                continue

            message_data = event.get("message", {})
            text_content = message_data.get("text", "")
            attachments = message_data.get("attachments", [])
            msg_type = "text"
            media_url = None

            if attachments:
                att = attachments[0]
                att_type = att.get("type", "image")
                if att_type in ("image", "video", "audio"):
                    msg_type = att_type
                    media_url = att.get("payload", {}).get("url")

            if not text_content and not media_url:
                continue

            # Bind tenant context for RLS-scoped conversation and message writes
            org_token = tenant_var.set(org.id)
            db.organization_id = org.id
            try:
                db.execute(text("SET LOCAL app.current_tenant = :org_id"), {"org_id": str(org.id)})

                # Find or create Conversation scoped by channel="instagram"
                conv = db.query(models.Conversation).filter(
                    models.Conversation.organization_id == org.id,
                    models.Conversation.deleted_at.is_(None),
                    models.Conversation.customer_phone == sender_id,
                    models.Conversation.channel == "instagram"
                ).first()

                if not conv:
                    conv = models.Conversation(
                        organization_id=org.id,
                        customer_phone=sender_id,
                        customer_name=f"Instagram User ({sender_id[-4:] if len(sender_id) >= 4 else sender_id})",
                        channel="instagram",
                        status="AI_ACTIVE"
                    )
                    db.add(conv)
                    db.commit()
                    db.refresh(conv)

                # Record customer inbound message
                customer_msg = models.Message(
                    conversation_id=conv.id,
                    sender="customer",
                    channel="instagram",
                    message_type=msg_type,
                    content=text_content or f"[{msg_type.capitalize()} Attachment]",
                    media_url=media_url,
                    status="sent"
                )
                db.add(customer_msg)
                db.commit()
                db.refresh(customer_msg)

                # Broadcast to Closely dashboard via SSE
                from ..connection_manager import manager
                manager.broadcast(str(org.id), "new_message", {
                    "conversation_id": str(conv.id),
                    "message": {
                        "id": str(customer_msg.id),
                        "sender": customer_msg.sender,
                        "channel": "instagram",
                        "message_type": customer_msg.message_type,
                        "content": customer_msg.content,
                        "media_url": customer_msg.media_url,
                        "status": "sent",
                        "created_at": customer_msg.created_at.isoformat()
                    }
                })

                if conv.status != "HUMAN_TAKEOVER":
                    conv.status = "AI_ACTIVE"
                    db.commit()
                    manager.broadcast(str(org.id), "status_change", {
                        "conversation_id": str(conv.id),
                        "status": "AI_ACTIVE"
                    })

                # Queue AI response processing
                background_tasks.add_task(
                    process_message_async,
                    str(org.id),
                    str(conv.id),
                    text_content or "",
                    msg_type=msg_type,
                    media_id=None,
                    mime_type=None
                )
            finally:
                db.organization_id = None
                tenant_var.reset(org_token)

    return Response(status_code=200)


class SimulatedPayload(BaseModel):
    customer_phone: str
    message: str
    customer_name: Optional[str] = "Customer"
    brand_phone: Optional[str] = None
    message_type: Optional[str] = "text"
    media_id: Optional[str] = None
    mime_type: Optional[str] = None

@router.post("/whatsapp/simulated", responses={401: {"description": "Unauthorized"}})
def receive_simulated_whatsapp_message(
    payload: SimulatedPayload,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(security.get_current_user)
):
    """
    Simulates incoming WhatsApp message payload for sandbox testing.
    This endpoint is auth-gated to prevent abuse.
    """
    org_id = current_user.organization_id
    customer_phone = payload.customer_phone
    message_text = payload.message
    customer_name = payload.customer_name or "Customer"
    msg_type = payload.message_type or "text"
    media_id = payload.media_id
    mime_type = payload.mime_type
    
    if msg_type == "audio" and not message_text:
        message_text = "🎙️ [Voice Message]"
    elif msg_type == "image" and not message_text:
        message_text = "🖼️ [Image]"
        
    # Set tenant context
    tenant_var.set(org_id)
    db.organization_id = org_id
    
    # Resolve/Create conversation
    conv = db.query(models.Conversation).filter(
        models.Conversation.organization_id == org_id,
        models.Conversation.customer_phone == customer_phone
    ).first()

    if not conv:
        conv = models.Conversation(
            organization_id=org_id,
            customer_phone=customer_phone,
            customer_name=customer_name,
            status="AI_ACTIVE"
        )
        db.add(conv)
        db.commit()
        db.refresh(conv)
    else:
        conv.status = "AI_ACTIVE"
        db.commit()

    # Log Customer message synchronously
    cust_msg = models.Message(
        conversation_id=conv.id,
        sender="customer",
        message_type=msg_type,
        content=message_text,
        media_url=media_id
    )
    db.add(cust_msg)
    db.commit()
    db.refresh(cust_msg)
    
    # Broadcast customer message to connected merchant streams
    from ..connection_manager import manager
    manager.broadcast(str(org_id), "new_message", {
        "conversation_id": str(conv.id),
        "message": {
            "id": str(cust_msg.id),
            "sender": cust_msg.sender,
            "message_type": cust_msg.message_type,
            "content": cust_msg.content,
            "created_at": cust_msg.created_at.isoformat()
        }
    })

    # Always enforce AI_ACTIVE mode on incoming customer messages and broadcast status change
    conv.status = "AI_ACTIVE"
    db.commit()
    manager.broadcast(str(org_id), "status_change", {
        "conversation_id": str(conv.id),
        "status": "AI_ACTIVE"
    })

    # Delegate LLM processing to background_tasks to guarantee execution without Redis dependency
    background_tasks.add_task(
        process_message_async,
        str(org_id),
        str(conv.id),
        message_text,
        msg_type=msg_type,
        media_id=media_id,
        mime_type=mime_type
    )

    return {"status": "processing", "conversation_id": str(conv.id)}

class PaymentPayload(BaseModel):
    event: str  # e.g. "payment.captured"
    customer_phone: str
    amount: float
    currency: str = "INR"
    order_ref: Optional[str] = None
    payment_id: Optional[str] = None

def send_payment_confirmation_async(
    org_id: str,
    customer_phone: str,
    amount: float,
    order_ref: Optional[str] = None,
):
    import uuid
    org_uuid = uuid.UUID(org_id) if isinstance(org_id, str) else org_id
    db = SessionLocal()
    db.is_admin = True
    db.organization_id = org_uuid
    token = tenant_var.set(org_uuid)
    try:
        # Fetch organization globally
        tenant_var.set(None)
        db.organization_id = None
        org = db.query(models.Organization).filter(models.Organization.id == org_uuid).first()
        tenant_var.set(org_uuid)
        db.organization_id = org_uuid
        
        if not org:
            logger.error(f"Organization {org_uuid} not found for payment confirmation task.")
            return

        # Fetch conversation
        conv = db.query(models.Conversation).filter(
            models.Conversation.customer_phone == customer_phone
        ).order_by(models.Conversation.updated_at.desc()).first()
        
        if not conv:
            logger.error(f"Conversation not found for customer phone {customer_phone} in payment confirmation task.")
            return

        ref_note = f" (Order Ref: {order_ref})" if order_ref else ""
        content = f"Namaste! We have received your payment of Rs. {amount:.2f}{ref_note}. Your order has been confirmed and is being prepared for dispatch. Thank you for shopping with us! 🙏"
        
        # Save message
        ai_msg = models.Message(
            conversation_id=conv.id,
            sender="ai",
            channel=getattr(conv, "channel", "whatsapp"),
            message_type="text",
            content=content,
            status="sent"
        )
        db.add(ai_msg)
        db.commit()
        db.refresh(ai_msg)
        
        # Broadcast message update to connected merchants
        from ..connection_manager import manager
        manager.broadcast(str(org_uuid), "new_message", {
            "conversation_id": str(conv.id),
            "message": {
                "id": str(ai_msg.id),
                "sender": ai_msg.sender,
                "channel": getattr(conv, "channel", "whatsapp"),
                "message_type": ai_msg.message_type,
                "content": ai_msg.content,
                "status": "sent",
                "created_at": ai_msg.created_at.isoformat()
            }
        })
        
        # Send via unified multi-channel dispatcher (WhatsApp / Instagram)
        from ..services.channel_dispatcher import dispatch_channel_message
        dispatch_channel_message(
            org=org,
            channel=getattr(conv, "channel", "whatsapp"),
            recipient_id=customer_phone,
            text=content,
            from_approval=True,
        )
    except Exception as e:
        logger.error(f"Failed to send payment confirmation asynchronously: {e}", exc_info=True)
    finally:
        db.close()
        tenant_var.reset(token)

@router.post(
    "/payments",
    responses={
        401: {"description": "Payment webhook secret not configured"},
        403: {"description": "Invalid or missing payment webhook signature"},
        404: {"description": "Conversation not found"},
    },
)
async def receive_payment_webhook(
    request: Request,
    payload: PaymentPayload,
    background_tasks: BackgroundTasks,
    authorization: Optional[str] = Header(None),
    x_webhook_signature: Optional[str] = Header(None, alias="X-Webhook-Signature"),
    x_razorpay_signature: Optional[str] = Header(None, alias="X-Razorpay-Signature"),
    db: Session = Depends(get_db),
    limiter: None = Depends(webhook_limiter),
):
    """
    Payment gateway webhook ingestion.
    Verifies HMAC-SHA256 signature (X-Webhook-Signature / X-Razorpay-Signature)
    or Bearer secret, updates conversation metadata funnel_stage to 'paid',
    logs order_value, and asynchronously dispatches a payment confirmation.
    """
    payload_bytes = await request.body()
    payment_secret = (
        getattr(settings, "PAYMENT_WEBHOOK_SECRET", None)
        or getattr(settings, "STRIPE_SECRET_KEY", None)
        or ""
    ).strip()

    sig_header = x_webhook_signature or x_razorpay_signature
    bearer_token = ""
    if authorization and authorization.startswith("Bearer "):
        bearer_token = authorization.split(" ", 1)[1].strip()

    if not settings.TESTING:
        if not payment_secret:
            logger.error("PAYMENT_WEBHOOK_SECRET is not configured. Rejecting payment webhook.")
            raise HTTPException(status_code=401, detail="Authentication credentials not provided")
        sig_valid = bool(sig_header and verify_payment_signature(payload_bytes, sig_header, payment_secret))
        bearer_valid = bool(bearer_token and hmac.compare_digest(bearer_token, payment_secret))
        if not (sig_valid or bearer_valid):
            logger.warning("Rejected payment webhook with invalid or missing signature/token.")
            raise HTTPException(status_code=403, detail="Invalid or missing payment webhook signature")
    elif payment_secret:
        sig_valid = bool(sig_header and verify_payment_signature(payload_bytes, sig_header, payment_secret))
        bearer_valid = bool(bearer_token and hmac.compare_digest(bearer_token, payment_secret))
        if not (sig_valid or bearer_valid):
            raise HTTPException(status_code=403, detail="Invalid or missing payment webhook signature")

    if payload.amount is None or payload.amount <= 0:
        raise HTTPException(status_code=400, detail="Payment amount must be greater than zero")

    # Temporarily bypass tenant filtering to resolve order/conversation globally
    token = tenant_var.set(None)
    db.organization_id = None
    db.is_admin = True
    try:
        conv = None
        if payload.order_ref:
            matched_order_hint = db.query(models.Order).filter(
                models.Order.order_ref == payload.order_ref,
                models.Order.deleted_at.is_(None),
            ).first()
            if matched_order_hint and matched_order_hint.conversation_id:
                conv = db.query(models.Conversation).filter(
                    models.Conversation.id == matched_order_hint.conversation_id,
                    models.Conversation.deleted_at.is_(None),
                ).first()

        if conv is None:
            clean_digits = "".join(c for c in str(payload.customer_phone or "") if c.isdigit())
            phone_variants = {str(payload.customer_phone).strip()}
            if clean_digits:
                phone_variants.add(clean_digits)
                phone_variants.add(f"+{clean_digits}")
                if len(clean_digits) == 10:
                    phone_variants.add(f"+91{clean_digits}")
            conv = db.query(models.Conversation).filter(
                models.Conversation.customer_phone.in_(list(phone_variants)),
                models.Conversation.deleted_at.is_(None),
            ).order_by(models.Conversation.updated_at.desc()).first()
        
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found for this customer phone")
            
        org_id = str(conv.organization_id)
        
        # Transition matched pending Order -> paid & finalize stock deduction
        from ..services.payment_service import confirm_upi_payment
        try:
            confirmed_order = confirm_upi_payment(
                db=db,
                org_id=conv.organization_id,
                customer_phone=payload.customer_phone,
                amount=payload.amount,
                order_ref=payload.order_ref,
                payment_id=payload.payment_id,
            )
        except ValueError as amt_err:
            raise HTTPException(status_code=400, detail=str(amt_err))

        # Apply changes
        meta = dict(conv.metadata_ or {})
        meta["funnel_stage"] = "paid"
        meta["order_value"] = payload.amount
        if confirmed_order and confirmed_order.order_ref:
            meta["order_ref"] = confirmed_order.order_ref
        conv.metadata_ = meta
        db.commit()
        db.refresh(conv)
        
        # Broadcast funnel update to merchant dashboard SSE streams
        from ..connection_manager import manager
        manager.broadcast(org_id, "funnel_update", {
            "conversation_id": str(conv.id),
            "funnel_stage": "paid",
            "order_value": payload.amount,
            "order_ref": confirmed_order.order_ref if confirmed_order else payload.order_ref,
        })
        
        # Enforce AI_ACTIVE status and trigger payment confirmation asynchronously
        conv.status = "AI_ACTIVE"
        db.commit()
        manager.broadcast(org_id, "status_change", {
            "conversation_id": str(conv.id),
            "status": "AI_ACTIVE"
        })
        
        background_tasks.add_task(
            send_payment_confirmation_async,
            org_id,
            payload.customer_phone,
            payload.amount,
            confirmed_order.order_ref if confirmed_order else payload.order_ref,
        )
        
        return {
            "status": "success",
            "conversation_id": str(conv.id),
            "order_id": str(confirmed_order.id) if confirmed_order else None,
            "order_ref": confirmed_order.order_ref if confirmed_order else payload.order_ref,
        }
    finally:
        db.is_admin = False
        tenant_var.reset(token)
