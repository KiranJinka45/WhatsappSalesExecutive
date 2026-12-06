import html as html_escape
import hmac
import logging
import os
import secrets
import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func
from sqlalchemy.orm import Session
from ..database import get_db
from .. import models, schemas, security
from ..queue import get_redis_client
from ..rate_limiter import InMemoryRateLimiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"], responses={400: {"description": "Bad Request"}})
signup_limiter = InMemoryRateLimiter(requests_limit=10, window_seconds=60, name="signup")
login_limiter = InMemoryRateLimiter(requests_limit=5, window_seconds=60, name="login")
forgot_limiter = InMemoryRateLimiter(requests_limit=3, window_seconds=60, name="forgot_password")
reset_limiter = InMemoryRateLimiter(requests_limit=5, window_seconds=60, name="reset_password")
verify_limiter = InMemoryRateLimiter(requests_limit=10, window_seconds=60, name="verify_email")
resend_verify_limiter = InMemoryRateLimiter(requests_limit=3, window_seconds=60, name="resend_verify")

_OTP_TTL_SECONDS = 600
_OTP_MAX_ATTEMPTS = 5


def _cookie_security_flags() -> tuple[str, bool]:
    is_prod = security.settings.APP_ENV == "production" or bool(os.getenv("RENDER"))
    return ("none" if is_prod else "lax", bool(is_prod or security.settings.TESTING))


def _set_auth_cookie(response: Response, access_token: str) -> None:
    samesite, secure = _cookie_security_flags()
    response.set_cookie(
        key="access_token",
        value=access_token,
        httponly=True,
        samesite=samesite,
        secure=secure,
        max_age=security.settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


def _clear_auth_cookie(response: Response) -> None:
    samesite, secure = _cookie_security_flags()
    response.delete_cookie("access_token", httponly=True, samesite=samesite, secure=secure)


def _issue_and_send_otp(
    *,
    redis_prefix: str,
    email: str,
    name: str,
    subject: str,
    body_intro: str,
    dev_label: str,
    require_redis: bool = True,
) -> bool:
    """Stores a 10-minute 6-digit OTP in Redis and sends it via Resend (or dev log)."""
    normalized_email = email.strip().lower()
    code = f"{secrets.randbelow(900000) + 100000}"
    try:
        r = get_redis_client()
        r.set(f"{redis_prefix}:{normalized_email}", code, ex=_OTP_TTL_SECONDS)
        r.delete(f"{redis_prefix}_attempts:{normalized_email}")
    except Exception as redis_err:
        logger.error(f"Redis unavailable during {dev_label} OTP store: {redis_err}")
        if require_redis:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Verification service temporarily unavailable.",
            )
        return False

    resend_key = (security.settings.RESEND_API_KEY or "").strip()
    safe_name = html_escape.escape(name or "there")
    if resend_key:
        try:
            res = httpx.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {resend_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": security.settings.RESEND_FROM_EMAIL,
                    "to": [email],
                    "subject": subject,
                    "html": (
                        f"<p>Hi {safe_name},</p>"
                        f"<p>{body_intro}</p>"
                        f"<h2 style='letter-spacing:4px;'>{code}</h2>"
                        f"<p>This code expires in 10 minutes.</p>"
                    ),
                },
                timeout=10.0,
            )
            if res.status_code >= 400:
                logger.error(f"Resend API error {res.status_code} for {dev_label} email.")
                if security.settings.APP_ENV == "development" and os.getenv("TESTING") != "true":
                    logger.info(f"[DEV {dev_label}] Fallback 6-digit code for {email}: {code}")
            else:
                logger.info(f"Sent {dev_label} OTP email via Resend.")
        except Exception as email_err:
            logger.error(f"Resend request failed for {dev_label}: {email_err}")
            if security.settings.APP_ENV == "development" and os.getenv("TESTING") != "true":
                logger.info(f"[DEV {dev_label}] Fallback 6-digit code for {email}: {code}")
    elif security.settings.APP_ENV == "development" and os.getenv("TESTING") != "true":
        logger.info(f"[DEV {dev_label}] 6-digit verification code for {email}: {code}")
    return True


def _verify_and_consume_otp(*, redis_prefix: str, email: str, submitted_code: str, error_detail: str) -> None:
    """Validates a 6-digit OTP in Redis with constant-time compare and 5-attempt lockout."""
    normalized_email = email.strip().lower()
    redis_key = f"{redis_prefix}:{normalized_email}"
    attempts_key = f"{redis_prefix}_attempts:{normalized_email}"
    try:
        r = get_redis_client()
        stored_code = r.get(redis_key)
    except Exception as redis_err:
        logger.error(f"Redis unavailable during OTP verification ({redis_prefix}): {redis_err}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Verification service temporarily unavailable.",
        )

    if not stored_code or not hmac.compare_digest(str(stored_code), submitted_code.strip()):
        try:
            attempts = r.incr(attempts_key)
            r.expire(attempts_key, _OTP_TTL_SECONDS)
            if attempts >= _OTP_MAX_ATTEMPTS:
                r.delete(redis_key, attempts_key)
        except Exception as cleanup_err:
            logger.debug(f"OTP attempt tracking cleanup skipped: {cleanup_err}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error_detail)

    try:
        r.delete(redis_key, attempts_key)
    except Exception as cleanup_err:
        logger.debug(f"OTP key delete skipped: {cleanup_err}")


@router.post("/signup", response_model=schemas.AuthResponse, status_code=status.HTTP_201_CREATED, responses={400: {"description": "Bad Request"}, 409: {"description": "Conflict"}})
def signup(
    user_in: schemas.UserCreate,
    response: Response,
    db: Session = Depends(get_db),
    limiter: None = Depends(signup_limiter),
):
    db.is_admin = True
    try:
        # Check if user already exists
        normalized_email = user_in.email.strip().lower()
        existing_user = db.query(models.User).filter(func.lower(models.User.email) == normalized_email).first()
        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A user with this email already exists"
            )
            
        # Check organization
        org_name = user_in.organization_name or f"{user_in.name}'s Boutique"
        org = models.Organization(name=org_name)
        db.add(org)
        db.commit()
        db.refresh(org)
        
        # Create user
        new_user = models.User(
            organization_id=org.id,
            email=normalized_email,
            password_hash=security.get_password_hash(user_in.password),
            name=user_in.name,
            role="owner",
            email_verified=False,
        )
        db.add(new_user)
        db.commit()
        db.refresh(new_user)

        _issue_and_send_otp(
            redis_prefix="email_verify",
            email=new_user.email,
            name=new_user.name,
            subject="Closely AI — Verify Your Email Address",
            body_intro="Welcome to Closely AI! Enter this 6-digit code to verify your email address:",
            dev_label="EMAIL VERIFY",
            require_redis=False,
        )

        access_token = security.create_access_token(data={"sub": str(new_user.id)})
        _set_auth_cookie(response, access_token)
        return {
            "status": "success",
            "message": "User registered successfully",
            "access_token": access_token,
            "token_type": "bearer",
            "user": new_user
        }
    finally:
        db.is_admin = False

@router.post("/login", response_model=schemas.LoginResponse, responses={401: {"description": "Unauthorized"}})
def login(
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
    limiter: None = Depends(login_limiter)
):
    db.is_admin = True
    try:
        user = db.query(models.User).filter(func.lower(models.User.email) == form_data.username.strip().lower()).first()
    finally:
        db.is_admin = False

    if not user or not security.verify_password(form_data.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    access_token = security.create_access_token(data={"sub": str(user.id)})
    _set_auth_cookie(response, access_token)
    return {"status": "success", "message": "Successfully authenticated", "access_token": access_token}

@router.post("/logout")
def logout(response: Response):
    _clear_auth_cookie(response)
    return {"status": "success"}


@router.post("/forgot-password")
def forgot_password(
    payload: schemas.ForgotPasswordRequest,
    db: Session = Depends(get_db),
    limiter: None = Depends(forgot_limiter),
):
    """Generates a 10-minute 6-digit password reset code in Redis and emails it via Resend."""
    normalized_email = payload.email.strip().lower()
    db.is_admin = True
    try:
        user = db.query(models.User).filter(func.lower(models.User.email) == normalized_email).first()
    finally:
        db.is_admin = False

    if user:
        _issue_and_send_otp(
            redis_prefix="pwd_reset",
            email=user.email,
            name=user.name,
            subject="Closely AI — Your Password Reset Code",
            body_intro="Your 6-digit Closely AI password reset code is:",
            dev_label="PASSWORD RESET",
            require_redis=True,
        )

    return {
        "status": "ok",
        "message": "If an account exists for that email, a 6-digit reset code has been sent.",
    }


@router.post("/reset-password")
def reset_password(
    payload: schemas.ResetPasswordRequest,
    db: Session = Depends(get_db),
    limiter: None = Depends(reset_limiter),
):
    """Verifies the 6-digit Redis reset code (max 5 attempts) and updates the user's password."""
    normalized_email = payload.email.strip().lower()
    _verify_and_consume_otp(
        redis_prefix="pwd_reset",
        email=normalized_email,
        submitted_code=payload.code,
        error_detail="Invalid or expired password reset code.",
    )

    db.is_admin = True
    try:
        user = db.query(models.User).filter(func.lower(models.User.email) == normalized_email).first()
        if not user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found.")
        user.password_hash = security.get_password_hash(payload.new_password)
        db.commit()
    finally:
        db.is_admin = False

    return {"status": "ok", "message": "Password updated successfully. You can now sign in."}


@router.post("/verify-email")
def verify_email(
    payload: schemas.VerifyEmailRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(security.get_current_user),
    limiter: None = Depends(verify_limiter),
):
    """Verifies the signed-in user's 6-digit email verification code (max 5 attempts)."""
    if current_user.email_verified:
        return {"status": "ok", "message": "Email already verified.", "email_verified": True}

    _verify_and_consume_otp(
        redis_prefix="email_verify",
        email=current_user.email,
        submitted_code=payload.code,
        error_detail="Invalid or expired verification code.",
    )

    db.is_admin = True
    try:
        user = db.query(models.User).filter(models.User.id == current_user.id).first()
        if not user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found.")
        user.email_verified = True
        user.email_verified_at = func.now()
        db.commit()
    finally:
        db.is_admin = False

    return {"status": "ok", "message": "Email verified successfully.", "email_verified": True}


@router.post("/resend-verification")
def resend_verification(
    current_user: models.User = Depends(security.get_current_user),
    limiter: None = Depends(resend_verify_limiter),
):
    """Sends a fresh 6-digit email verification code to the signed-in user."""
    if current_user.email_verified:
        return {"status": "ok", "message": "Email already verified.", "email_verified": True}

    _issue_and_send_otp(
        redis_prefix="email_verify",
        email=current_user.email,
        name=current_user.name,
        subject="Closely AI — Verify Your Email Address",
        body_intro="Enter this 6-digit code to verify your Closely AI account email:",
        dev_label="EMAIL VERIFY",
        require_redis=True,
    )
    return {"status": "ok", "message": "Verification code sent to your email."}


@router.delete("/account")
def delete_account(
    payload: schemas.DeleteAccountRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(security.get_current_user),
):
    """Permanently deletes the authenticated user account and soft-deletes sole-owner workspace data."""
    if payload.confirmation.strip() != "DELETE":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please type DELETE to confirm permanent account deletion.",
        )

    if not getattr(current_user, "_auth_via_clerk", False):
        if not payload.password or not security.verify_password(payload.password, current_user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect current password.",
            )

    db.is_admin = True
    try:
        org_id = current_user.organization_id
        other_users = (
            db.query(func.count(models.User.id))
            .filter(models.User.organization_id == org_id, models.User.id != current_user.id)
            .scalar()
        ) or 0

        if other_users > 0 and current_user.role == "owner":
            other_owners = (
                db.query(func.count(models.User.id))
                .filter(
                    models.User.organization_id == org_id,
                    models.User.id != current_user.id,
                    models.User.role == "owner",
                )
                .scalar()
            ) or 0
            if other_owners == 0:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Assign another owner or remove remaining team members before deleting the sole owner account.",
                )

        if other_users == 0:
            org = db.query(models.Organization).filter(models.Organization.id == org_id).first()
            if org:
                org.deleted_at = func.now()
                org.whatsapp_access_token = None
                org.instagram_access_token = None
                org.is_whatsapp_connected = 0
                org.is_instagram_connected = False
            db.query(models.Conversation).filter(models.Conversation.organization_id == org_id).update(
                {models.Conversation.deleted_at: func.now()},
                synchronize_session=False,
            )
            order_ids = [r[0] for r in db.query(models.Order.id).filter(models.Order.organization_id == org_id).all()]
            if order_ids:
                db.query(models.Order).filter(models.Order.organization_id == org_id).update(
                    {models.Order.deleted_at: func.now()},
                    synchronize_session=False,
                )
                db.query(models.OrderItem).filter(models.OrderItem.order_id.in_(order_ids)).update(
                    {models.OrderItem.deleted_at: func.now()},
                    synchronize_session=False,
                )

        user_row = db.query(models.User).filter(models.User.id == current_user.id).first()
        if user_row:
            db.delete(user_row)
        db.commit()
    finally:
        db.is_admin = False

    _clear_auth_cookie(response)
    return {"status": "deleted", "message": "Account permanently deleted."}


@router.get("/me", response_model=schemas.UserOut, responses={401: {"description": "Unauthorized"}})
def read_users_me(current_user: models.User = Depends(security.get_current_user)):
    try:
        email_verified = bool(current_user.email_verified or getattr(current_user, "_auth_via_clerk", False))
        return {
            "id": current_user.id,
            "email": current_user.email,
            "name": current_user.name or "User",
            "organization_id": current_user.organization_id,
            "role": current_user.role or "owner",
            "email_verified": email_verified,
            "created_at": current_user.created_at
        }
    except Exception as e:
        logger.error(f"Error in read_users_me: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User session invalid")
