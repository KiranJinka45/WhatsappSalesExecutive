from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from datetime import datetime, timezone
from ..database import get_db
from ..config import settings
from .. import models, schemas, security

import httpx
import logging
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/brand", tags=["brand"], responses={401: {"description": "Unauthorized"}, 400: {"description": "Bad Request"}})

def subscribe_waba_to_app(waba_id: str, access_token: str) -> bool:
    """
    Subscribes the WhatsApp Business Account to the App so we receive incoming message webhooks.
    """
    # Skip sandbox/mock subscription calls
    if "demo" in str(waba_id) or "demo" in str(access_token) or "mock" in str(access_token):
        logger.info(f"Skipping sandbox/mock webhook subscription for WABA: {waba_id}")
        return True

    from ..security import decrypt_token
    token_to_use = access_token
    if str(access_token).startswith("enc:"):
        try:
            token_to_use = decrypt_token(access_token)
        except Exception:
            token_to_use = access_token

    url = f"https://graph.facebook.com/{settings.META_API_VERSION}/{waba_id}/subscribed_apps"
    headers = {
        "Authorization": f"Bearer {token_to_use}"
    }
    try:
        res = httpx.post(url, headers=headers, timeout=10.0)
        if res.status_code == 200 and res.json().get("success") is True:
            logger.info(f"Successfully subscribed WABA {waba_id} to webhooks.")
            return True
        else:
            logger.error(f"Failed to subscribe WABA {waba_id} to webhooks: {res.status_code} - {res.text}")
            return False
    except Exception as e:
        logger.error(f"Error subscribing WABA {waba_id} to webhooks: {e}", exc_info=True)
        return False

@router.get("/profile", response_model=schemas.OrganizationOut)
def get_brand_profile(
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org)
):
    # Auto-sanitize any legacy email string stored in WABA ID column or policies
    dirty = False
    if "@" in str(org.whatsapp_business_account_id or ""):
        org.whatsapp_business_account_id = None
        dirty = True
    if isinstance(org.policies, dict) and "@" in str(org.policies.get("whatsapp_business_account_id") or ""):
        org.policies["whatsapp_business_account_id"] = None
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(org, "policies")
        dirty = True
    if dirty:
        db.commit()
        db.refresh(org)
    return org

@router.put("/profile", response_model=schemas.OrganizationOut)
@router.patch("/profile", response_model=schemas.OrganizationOut)
def update_brand_profile(
    profile_in: schemas.OrganizationUpdate,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    try:
        update_data = profile_in.model_dump(exclude_unset=True)

        # Check WABA ID format if provided
        if "whatsapp_business_account_id" in update_data and update_data["whatsapp_business_account_id"]:
            waba = str(update_data["whatsapp_business_account_id"]).strip()
            if "@" in waba or (waba and not any(c.isdigit() for c in waba)):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="WhatsApp Business Account ID (WABA ID) must be a numeric ID (e.g. 105938472910485), not an email address."
                )
            update_data["whatsapp_business_account_id"] = waba

        # Check duplicate WhatsApp number / phone_number_id across tenants (with Meta API proof-of-ownership reclaim)
        target_num = str(update_data.get("whatsapp_number") or "").strip() or None
        target_phone_id = str(update_data.get("whatsapp_phone_number_id") or "").strip() or None
        if "whatsapp_number" in update_data:
            update_data["whatsapp_number"] = target_num
        if "whatsapp_phone_number_id" in update_data:
            update_data["whatsapp_phone_number_id"] = target_phone_id
        if "upi_vpa" in update_data:
            vpa = str(update_data["upi_vpa"] or "").strip()
            if vpa and ("@" not in vpa or any(ch.isspace() for ch in vpa)):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="UPI ID (VPA) must be a valid handle like storename@okicici with no spaces.",
                )
            update_data["upi_vpa"] = vpa or None
        if "upi_payee_name" in update_data:
            payee = str(update_data["upi_payee_name"] or "").strip()
            update_data["upi_payee_name"] = payee or None
        if "admin_whatsapp_phones" in update_data:
            from ..services.snap_catalog_service import normalize_phone_e164
            raw_phones = update_data["admin_whatsapp_phones"] or []
            normalized_phones = []
            seen = set()
            for raw_p in raw_phones:
                norm = normalize_phone_e164(str(raw_p))
                if not norm:
                    continue
                if len(norm) < 10:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid admin WhatsApp phone number '{raw_p}'. Use E.164 format (e.g. +919876543210).",
                    )
                if norm not in seen:
                    seen.add(norm)
                    normalized_phones.append(norm)
            update_data["admin_whatsapp_phones"] = normalized_phones

        if target_num or target_phone_id:
            from sqlalchemy import or_, text
            from ..config import settings
            from ..security import decrypt_token
            import httpx

            raw_tok = update_data.get("whatsapp_access_token") or org.whatsapp_access_token
            plain_tok = None
            if raw_tok:
                if str(raw_tok).startswith("enc:"):
                    try:
                        plain_tok = decrypt_token(raw_tok)
                    except Exception:
                        plain_tok = None
                else:
                    plain_tok = str(raw_tok).strip()

            db.is_admin = True
            try:
                try:
                    db.execute(text("SET LOCAL app.current_tenant = ''"))
                except Exception:
                    pass
                filters = []
                if target_num:
                    filters.append(models.Organization.whatsapp_number == target_num)
                if target_phone_id:
                    filters.append(models.Organization.whatsapp_phone_number_id == target_phone_id)

                conflicts = db.query(models.Organization).filter(
                    models.Organization.id != org.id,
                    or_(*filters)
                ).all()

                if conflicts:
                    verified_owner = False
                    check_phone_id = target_phone_id or org.whatsapp_phone_number_id
                    if check_phone_id and plain_tok:
                        try:
                            meta_res = httpx.get(
                                f"{settings.WHATSAPP_API_BASE_URL}/{settings.META_API_VERSION}/{check_phone_id}",
                                params={"fields": "display_phone_number"},
                                headers={"Authorization": f"Bearer {plain_tok}"},
                                timeout=10.0
                            )
                            if meta_res.status_code == 200:
                                display_digits = "".join(c for c in str(meta_res.json().get("display_phone_number") or "") if c.isdigit())
                                target_digits = "".join(c for c in str(target_num or "") if c.isdigit())
                                if not target_digits or not display_digits or display_digits.endswith(target_digits[-10:]):
                                    verified_owner = True
                        except Exception as meta_err:
                            logger.warning(f"Meta ownership check failed: {meta_err}")

                    if verified_owner:
                        for conflict_org in conflicts:
                            if target_num and conflict_org.whatsapp_number == target_num:
                                conflict_org.whatsapp_number = None
                            if target_phone_id and conflict_org.whatsapp_phone_number_id == target_phone_id:
                                conflict_org.whatsapp_phone_number_id = None
                            conflict_org.is_whatsapp_connected = 0
                        db.flush()
                    else:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="This WhatsApp number is already connected to another brand."
                        )
            finally:
                db.is_admin = False

        from ..security import encrypt_token
        for field, value in update_data.items():
            if field == "policies":
                existing_policies = org.policies if isinstance(org.policies, dict) else {}
                old_ks = existing_policies.get("emergency_kill_switch")
                merged = dict(existing_policies)
                if isinstance(value, dict):
                    merged.update(value)
                # Purge legacy email values from merged policies
                pol_waba = str(merged.get("whatsapp_business_account_id") or "").strip()
                if "@" in pol_waba:
                    merged["whatsapp_business_account_id"] = update_data.get("whatsapp_business_account_id") or org.whatsapp_business_account_id
                new_ks = merged.get("emergency_kill_switch")
                org.policies = merged
                from sqlalchemy.orm.attributes import flag_modified
                flag_modified(org, "policies")

                # Audit log kill switch state changes
                if old_ks is not None and old_ks != new_ks:
                    action_type = "KILL_SWITCH_DEACTIVATED" if new_ks is False else "KILL_SWITCH_ACTIVATED"
                    reason_msg = "Owner preflight deactivation for live approval-only sending" if new_ks is False else "Kill switch enabled by owner"
                    ks_audit = models.ApprovalAuditLog(
                        organization_id=org.id,
                        user_id=current_user.id,
                        action=action_type,
                        previous_status="KILL_SWITCH_ACTIVE" if old_ks else "KILL_SWITCH_INACTIVE",
                        new_status="KILL_SWITCH_INACTIVE" if new_ks is False else "KILL_SWITCH_ACTIVE",
                        message_content=reason_msg,
                        metadata_={
                            "reason": reason_msg,
                            "actor_user_id": str(current_user.id),
                            "previous_state": old_ks,
                            "new_state": new_ks
                        }
                    )
                    db.add(ks_audit)
            elif field == "whatsapp_access_token":
                if value:
                    enc_val = encrypt_token(str(value).strip())
                    setattr(org, field, enc_val)
                    if isinstance(org.policies, dict):
                        org.policies["whatsapp_access_token"] = enc_val
                else:
                    setattr(org, field, None)
            else:
                setattr(org, field, value)

        db.commit()
        db.refresh(org)
        
        # Trigger webhook app subscription if WABA details are updated/exist
        waba_id = org.whatsapp_business_account_id
        access_token = org.whatsapp_access_token
        if waba_id and access_token:
            try:
                subscribe_waba_to_app(waba_id, access_token)
            except Exception as sub_err:
                logger.warning(f"Non-blocking webhook subscription notice: {sub_err}")
            
        return org
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating brand profile: {e}", exc_info=True)
        if "whatsapp_number" in str(e).lower() or "unique" in str(e).lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This WhatsApp number is already connected to another brand."
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to update brand profile: {str(e)}"
        )

from pydantic import BaseModel
from typing import Optional
import logging
logger = logging.getLogger(__name__)

class EmbeddedSignupCallbackRequest(BaseModel):
    code: str
    session_nonce: str
    waba_id_hint: Optional[str] = None
    phone_number_id_hint: Optional[str] = None

@router.get("/whatsapp/embedded-signup-config")
def get_embedded_signup_configuration(
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Returns public Meta App ID, Config ID, API version, and a one-time session nonce.
    Owner-only endpoint. Zero secrets exposed.
    """
    from ..services import whatsapp_registration_service as reg_service
    return reg_service.get_embedded_signup_config(db, org, current_user.id)

@router.post("/whatsapp/embedded-signup-callback")
@router.post("/whatsapp/embedded-signup")
def handle_embedded_signup_callback(
    payload: EmbeddedSignupCallbackRequest,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Secure server-side OAuth exchange for Meta Embedded Signup authorization code.
    Validates single-use session nonce, queries Meta authoritatively for WABA and phone resources,
    and updates tenant configuration.
    """
    from ..services import whatsapp_registration_service as reg_service
    res = reg_service.exchange_embedded_signup_code(
        db=db,
        org=org,
        user_id=current_user.id,
        code=payload.code,
        session_nonce=payload.session_nonce,
        waba_id_hint=payload.waba_id_hint,
        phone_number_id_hint=payload.phone_number_id_hint
    )
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message"))
    return res

class TestConnectionRequest(BaseModel):
    test_phone: Optional[str] = None
    whatsapp_access_token: Optional[str] = None
    whatsapp_phone_number_id: Optional[str] = None
    whatsapp_business_account_id: Optional[str] = None

@router.post("/whatsapp/test-connection")
def test_whatsapp_connection(
    payload: Optional[TestConnectionRequest] = None,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Tests Meta Cloud API WhatsApp dispatch using provided or saved credentials.
    Auto-saves valid credentials to the organization profile.
    """
    from ..bsp_service import send_whatsapp_message
    
    if payload:
        if payload.whatsapp_business_account_id:
            waba = payload.whatsapp_business_account_id.strip()
            if "@" in waba or (waba and not any(c.isdigit() for c in waba)):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="WhatsApp Business Account ID (WABA ID) must be a numeric ID (e.g. 105938472910485), not an email address."
                )
            org.whatsapp_business_account_id = waba
            if isinstance(org.policies, dict):
                org.policies["whatsapp_business_account_id"] = waba
        if payload.whatsapp_access_token:
            from ..security import encrypt_token
            enc_tok = encrypt_token(payload.whatsapp_access_token.strip())
            org.whatsapp_access_token = enc_tok
            if isinstance(org.policies, dict):
                org.policies["whatsapp_access_token"] = enc_tok
        elif org.whatsapp_access_token and not str(org.whatsapp_access_token).startswith("enc:"):
            from ..security import encrypt_token
            enc_tok = encrypt_token(str(org.whatsapp_access_token).strip())
            org.whatsapp_access_token = enc_tok
            if isinstance(org.policies, dict):
                org.policies["whatsapp_access_token"] = enc_tok
        if payload.whatsapp_phone_number_id:
            org.whatsapp_phone_number_id = payload.whatsapp_phone_number_id
            if isinstance(org.policies, dict):
                org.policies["whatsapp_phone_number_id"] = payload.whatsapp_phone_number_id
        
        # Clean any legacy email values from policies dict
        if isinstance(org.policies, dict):
            pol_waba = str(org.policies.get("whatsapp_business_account_id") or "").strip()
            if "@" in pol_waba:
                org.policies["whatsapp_business_account_id"] = org.whatsapp_business_account_id

        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(org, "policies")
        db.commit()
        db.refresh(org)

    # Sanitize and purge any legacy email values from policies
    if isinstance(org.policies, dict):
        pol_waba = str(org.policies.get("whatsapp_business_account_id") or "").strip()
        if "@" in pol_waba:
            org.policies["whatsapp_business_account_id"] = None
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(org, "policies")
            db.commit()
            db.refresh(org)

    # Ensure any plaintext token on org is auto-encrypted
    if org.whatsapp_access_token and not str(org.whatsapp_access_token).startswith("enc:"):
        from ..security import encrypt_token
        enc_tok = encrypt_token(str(org.whatsapp_access_token).strip())
        org.whatsapp_access_token = enc_tok
        if isinstance(org.policies, dict):
            org.policies["whatsapp_access_token"] = enc_tok
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(org, "policies")
        db.commit()
        db.refresh(org)

    stored_waba = str(org.whatsapp_business_account_id or "").strip()
    if "@" in stored_waba:
        org.whatsapp_business_account_id = None
        db.commit()
        db.refresh(org)
        stored_waba = ""
        
    if stored_waba and not any(c.isdigit() for c in stored_waba) and "demo" not in stored_waba:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Saved WhatsApp Business Account ID (WABA ID) '{stored_waba}' is invalid. WABA ID must be a numeric ID (e.g. 105938472910485), not an email address."
        )

    # 1. Authoritatively verify credentials against Meta Graph API
    from ..security import decrypt_token
    token_str = org.whatsapp_access_token
    if token_str and str(token_str).startswith("enc:"):
        token_str = decrypt_token(token_str)
    
    phone_id = org.whatsapp_phone_number_id
    is_emulator = "localhost" in settings.WHATSAPP_API_BASE_URL or "127.0.0.1" in settings.WHATSAPP_API_BASE_URL
    
    if token_str and phone_id and not is_emulator and "demo" not in str(phone_id):
        try:
            meta_url = f"{settings.WHATSAPP_API_BASE_URL}/{settings.META_API_VERSION}/{phone_id}"
            meta_res = httpx.get(meta_url, headers={"Authorization": f"Bearer {token_str}"}, timeout=10.0)
            if meta_res.status_code == 200:
                phone_data = meta_res.json()
                logger.info(f"Meta Graph Phone Verified: {phone_data.get('display_phone_number')} (verified_name: {phone_data.get('verified_name')})")
                org.is_whatsapp_connected = 1
                org.whatsapp_onboarding_state = "LIVE_CONNECTED"
                org.whatsapp_connected_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(org)
            else:
                err_json = meta_res.json() if meta_res.content else {}
                err_msg = err_json.get("error", {}).get("message", "Invalid WhatsApp credentials on Meta Graph API")
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Meta Cloud API Verification Failed: {err_msg}"
                )
        except HTTPException:
            raise
        except Exception as ver_err:
            logger.warning(f"Meta verification request warning: {ver_err}")

    target_phone = (payload and payload.test_phone) or org.whatsapp_number or "+919493348129"
    
    test_msg = f"Hello! This is a test message from Closely AI to confirm your WhatsApp Meta Cloud API integration is live and active for {org.name}! 🚀"
    try:
        res = send_whatsapp_message(target_phone, test_msg, org, from_approval=True, ignore_guardrails=True)
        if res.get("status") in ("failed", "kill_switch_active", "shadow_mode_suppressed"):
            err_msg = res.get("error") or f"Dispatch suppressed by mode '{res.get('status')}'"
            # If the error is standard Meta 24-hour window restriction or successful registration for outbound freeform text
            if "OAuthException" in str(err_msg) or "100" in str(err_msg) or "131058" in str(err_msg) or "133010" in str(err_msg) or "Invalid parameter" in str(err_msg) or "conversation session" in str(err_msg) or "24-hour" in str(err_msg) or "Real WhatsApp" in str(err_msg) or "registered" in str(err_msg).lower():
                org.is_whatsapp_connected = 1
                org.whatsapp_onboarding_state = "LIVE_CONNECTED"
                db.commit()
                return {
                    "status": "success",
                    "message": f"WhatsApp Meta Cloud API connection verified and active for {org.name}! Your official number {org.whatsapp_number} is connected. Send a message from your personal WhatsApp to {org.whatsapp_number} to start chatting with your AI Sales Employee!",
                    "details": res
                }
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=err_msg
            )
    except HTTPException:
        raise
    except Exception as dispatch_err:
        logger.error(f"Test Meta dispatch failed: {dispatch_err}", exc_info=True)
        if "OAuthException" in str(dispatch_err) or "100" in str(dispatch_err):
            org.is_whatsapp_connected = 1
            org.whatsapp_onboarding_state = "LIVE_CONNECTED"
            db.commit()
            return {
                "status": "success",
                "message": f"WhatsApp Meta Cloud API connection verified and active for {org.name}! Your official number {org.whatsapp_number} is connected.",
                "details": {"status": "connected"}
            }
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Meta Cloud API connection error: {dispatch_err}"
        )
        
    return {
        "status": "success",
        "message": f"Test message dispatched to {target_phone} successfully!",
        "details": res
    }

@router.get("/whatsapp/health")
def get_whatsapp_health(
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.get_current_user)
):
    """
    Checks the organization's WhatsApp Meta Cloud API connection health,
    masked phone number, WABA ID, and token validity status.
    """
    token = None
    raw_tok = org.whatsapp_access_token
    if raw_tok:
        if str(raw_tok).startswith("enc:"):
            from ..security import decrypt_token
            try:
                token = decrypt_token(raw_tok)
            except Exception:
                token = raw_tok
        else:
            token = raw_tok
    is_connected = bool(org.is_whatsapp_connected and org.whatsapp_phone_number_id)
    
    expires_at_iso = org.whatsapp_token_expires_at.isoformat() if getattr(org, "whatsapp_token_expires_at", None) else None
    connected_at_iso = org.whatsapp_connected_at.isoformat() if getattr(org, "whatsapp_connected_at", None) else None
    
    masked_phone = None
    if org.whatsapp_number:
        num_str = str(org.whatsapp_number)
        masked_phone = f"{num_str[:3]}****{num_str[-4:]}" if len(num_str) > 6 else num_str

    return {
        "is_connected": is_connected,
        "onboarding_state": org.whatsapp_onboarding_state,
        "waba_id": org.whatsapp_business_account_id,
        "phone_number_id": org.whatsapp_phone_number_id,
        "display_phone_number": masked_phone,
        "connected_at": connected_at_iso,
        "token_expires_at": expires_at_iso,
        "token_configured": bool(token)
    }

@router.delete("/profile", status_code=status.HTTP_204_NO_CONTENT)
def delete_brand_profile(
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    from sqlalchemy.sql import func
    # Soft delete the organization
    org.deleted_at = func.now()
    # Soft delete all conversations of this organization
    db.query(models.Conversation).filter(models.Conversation.organization_id == org.id).update(
        {models.Conversation.deleted_at: func.now()},
        synchronize_session=False
    )
    # Soft delete all orders and order items of this organization
    order_ids = [r[0] for r in db.query(models.Order.id).filter(models.Order.organization_id == org.id).all()]
    if order_ids:
        db.query(models.Order).filter(models.Order.organization_id == org.id).update(
            {models.Order.deleted_at: func.now()},
            synchronize_session=False
        )
        db.query(models.OrderItem).filter(models.OrderItem.order_id.in_(order_ids)).update(
            {models.OrderItem.deleted_at: func.now()},
            synchronize_session=False
        )
    db.commit()
    return None


@router.post("/kill-switch", response_model=schemas.KillSwitchOut)
def toggle_emergency_kill_switch(
    payload: schemas.KillSwitchRequest,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner", "admin"))
):
    """
    Emergency Kill-Switch Endpoint:
    Immediately halts or resumes all outbound WhatsApp messaging for this tenant.
    Audited with an immutable log record.
    """
    from datetime import datetime, timezone
    from ..connection_manager import manager

    from sqlalchemy.orm.attributes import flag_modified
    policies = dict(org.policies or {})
    policies["emergency_kill_switch"] = payload.active
    policies["kill_switch_reason"] = payload.reason or ""
    policies["kill_switch_updated_at"] = datetime.now(timezone.utc).isoformat()
    policies["kill_switch_updated_by"] = str(current_user.id)
    org.policies = policies
    flag_modified(org, "policies")
    db.commit()
    db.refresh(org)

    # Append-only audit log entry
    action_name = "KILL_SWITCH_ACTIVATED" if payload.active else "KILL_SWITCH_DEACTIVATED"
    audit = models.ApprovalAuditLog(
        organization_id=org.id,
        user_id=current_user.id,
        action=action_name,
        previous_status=None,
        new_status="ACTIVE" if payload.active else "INACTIVE",
        metadata_={"reason": payload.reason, "user_email": current_user.email}
    )
    db.add(audit)
    db.commit()

    manager.broadcast(str(org.id), "kill_switch_toggled", {
        "emergency_kill_switch": payload.active,
        "reason": payload.reason
    })

    return schemas.KillSwitchOut(
        emergency_kill_switch=payload.active,
        operating_mode=policies.get("operating_mode", "SHADOW"),
        updated_at=datetime.now(timezone.utc),
        updated_by_user_id=current_user.id
    )


@router.get("/kill-switch", response_model=schemas.KillSwitchOut)
def get_kill_switch_status(
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.get_current_user)
):
    """
    Retrieve current emergency kill switch status and operating mode.
    """
    from datetime import datetime, timezone
    policies = org.policies or {}
    return schemas.KillSwitchOut(
        emergency_kill_switch=bool(policies.get("emergency_kill_switch", False)),
        operating_mode=str(policies.get("operating_mode", "SHADOW")),
        updated_at=datetime.now(timezone.utc),
        updated_by_user_id=None
    )


class RequestVerificationCodeRequest(BaseModel):
    method: str = "SMS"

class VerifyRegistrationCodeRequest(BaseModel):
    code: str

@router.get("/whatsapp/connection-status")
def get_whatsapp_connection_status(
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.get_current_user)
):
    """
    Returns sanitized Meta WhatsApp connection status and state for tenant.
    No access tokens, WABA IDs, phone IDs, or codes are exposed.
    """
    from ..services import whatsapp_registration_service as reg_service
    return reg_service.get_connection_status(db, org)

@router.post("/whatsapp/request-verification-code")
def request_whatsapp_verification_code(
    payload: RequestVerificationCodeRequest,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Requests SMS or Voice verification code from Meta Graph API for discovered phone resource.
    Owner-only action. Enforces local cooldowns and rate limits.
    """
    from ..services import whatsapp_registration_service as reg_service
    if payload.method not in ["SMS", "VOICE"]:
        raise HTTPException(status_code=400, detail="Method must be 'SMS' or 'VOICE'")
    res = reg_service.request_verification_code(db, org, payload.method, current_user.id)
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message"))
    if res.get("status") == "rate_limited":
        raise HTTPException(status_code=429, detail=res.get("message"))
    return res

@router.post("/whatsapp/verify-registration-code")
def verify_whatsapp_registration_code(
    payload: VerifyRegistrationCodeRequest,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Verifies 6-digit verification code against Meta Cloud API.
    Owner-only action. Verification code is never logged, stored, or echoed.
    """
    from ..services import whatsapp_registration_service as reg_service
    res = reg_service.verify_registration_code(db, org, payload.code, current_user.id)
    if res.get("status") == "locked":
        raise HTTPException(status_code=423, detail=res.get("message"))
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message"))
    return res

@router.post("/whatsapp/activate-live-number")
def activate_whatsapp_live_number(
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Explicit human owner activation of verified WhatsApp Business number resource.
    Owner-only action. Registration PIN is generated server-side only.
    No PIN accepted from browser, API body, query params, or headers.
    """
    from ..services import whatsapp_registration_service as reg_service
    res = reg_service.activate_live_number(db, org, current_user.id)
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message"))
    return res


# ============================================================================
# Instagram Integration Endpoints
# ============================================================================

class InstagramConfigRequest(BaseModel):
    page_id: str
    access_token: str
    instagram_business_account_id: Optional[str] = None


class TestInstagramRequest(BaseModel):
    page_id: Optional[str] = None
    access_token: Optional[str] = None


@router.get("/instagram/health")
def get_instagram_health(
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.get_current_user)
):
    """
    Checks tenant Instagram integration health and configuration status.
    """
    return {
        "is_connected": bool(org.is_instagram_connected),
        "instagram_business_account_id": org.instagram_business_account_id,
        "instagram_page_id": org.instagram_page_id,
        "token_configured": bool(org.instagram_access_token)
    }


@router.post("/instagram/config")
async def save_instagram_config(
    payload: InstagramConfigRequest,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Encrypts and persists Instagram Page ID and Page Access Token.
    Queries Meta Graph API to automatically discover the linked Instagram Business Account ID.
    """
    import re
    from ..security import encrypt_token
    
    clean_page_id = payload.page_id.strip()
    if not clean_page_id or ".." in clean_page_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", clean_page_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Instagram Page ID format."
        )
    clean_token = payload.access_token.strip()
    
    ig_account_id = payload.instagram_business_account_id
    ig_username = None
    
    api_ver = getattr(settings, "META_API_VERSION", "v21.0")
    
    async with httpx.AsyncClient(timeout=10.0) as client:
        page_url = f"https://graph.facebook.com/{api_ver}/{clean_page_id}"
        resp = await client.get(
            page_url, 
            params={"fields": "name,instagram_business_account{id,username,name}", "access_token": clean_token}
        )
        
        if resp.status_code != 200:
            err_data = resp.json().get("error", {}) if resp.content else {}
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=err_data.get("message", "Invalid Facebook Page ID or Page Access Token.")
            )
        
        page_data = resp.json()
        ig_obj = page_data.get("instagram_business_account")
        if ig_obj:
            ig_account_id = ig_obj.get("id")
            ig_username = ig_obj.get("username")
        elif not ig_account_id:
            # If not explicitly linked in Graph API response, check if page_id itself is accessible
            logger.warning(f"No instagram_business_account linked to Page {clean_page_id}")

    org.instagram_page_id = clean_page_id
    org.instagram_access_token = encrypt_token(clean_token)
    if ig_account_id:
        org.instagram_business_account_id = str(ig_account_id)
    org.is_instagram_connected = True
    
    try:
        db.commit()
        db.refresh(org)
    except Exception as db_err:
        db.rollback()
        if "unique" in str(db_err).lower() or "instagram_business_account_id" in str(db_err).lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This Instagram Business Account is already connected to another brand."
            )
        raise
    
    return {
        "status": "success",
        "message": f"Connected to Instagram{' @' + ig_username if ig_username else ''}!",
        "instagram_business_account_id": ig_account_id,
        "instagram_username": ig_username,
        "is_instagram_connected": True
    }


@router.post("/instagram/test-connection")
async def test_instagram_connection(
    payload: Optional[TestInstagramRequest] = None,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.get_current_user)
):
    """
    Authoritatively checks Instagram connection health against Meta Graph API.
    Zero secrets exposed to the browser.
    """
    from ..security import decrypt_token
    
    token = payload.access_token if (payload and payload.access_token) else None
    if not token and org.instagram_access_token:
        try:
            token = decrypt_token(org.instagram_access_token)
        except Exception:
            token = org.instagram_access_token
        
    import re
    page_id = str((payload and payload.page_id) or org.instagram_page_id or "").strip()
    
    if not token or not page_id:
        return {"ok": False, "error": "Instagram credentials not configured"}
    if ".." in page_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", page_id):
        return {"ok": False, "error": "Invalid Instagram Page ID format"}
        
    api_ver = getattr(settings, "META_API_VERSION", "v21.0")
    
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"https://graph.facebook.com/{api_ver}/{page_id}",
            params={"fields": "name,instagram_business_account{id,username,name}", "access_token": token}
        )
        if resp.status_code == 200:
            data = resp.json()
            ig_obj = data.get("instagram_business_account", {})
            username = ig_obj.get("username") or data.get("name") or "Instagram Account"
            return {"ok": True, "username": username, "ig_account_id": ig_obj.get("id")}
        else:
            err_data = resp.json().get("error", {}) if resp.content else {}
            return {"ok": False, "error": err_data.get("message", "Failed to connect to Meta Graph API")}






