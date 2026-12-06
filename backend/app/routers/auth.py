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
login_limiter = InMemoryRateLimiter(requests_limit=5, window_seconds=60, name="login")
forgot_limiter = InMemoryRateLimiter(requests_limit=3, window_seconds=60, name="forgot_password")
reset_limiter = InMemoryRateLimiter(requests_limit=5, window_seconds=60, name="reset_password")

@router.post("/signup", response_model=schemas.AuthResponse, status_code=status.HTTP_201_CREATED, responses={400: {"description": "Bad Request"}, 409: {"description": "Conflict"}})
def signup(user_in: schemas.UserCreate, response: Response, db: Session = Depends(get_db)):
    db.is_admin = True
    try:
        # Check if user already exists
        existing_user = db.query(models.User).filter(models.User.email == user_in.email).first()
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
            email=user_in.email,
            password_hash=security.get_password_hash(user_in.password),
            name=user_in.name,
            role="owner"
        )
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        access_token = security.create_access_token(data={"sub": str(new_user.id)})
        cookie_samesite = "none" if security.settings.APP_ENV == "production" or os.getenv("RENDER") else "lax"
        response.set_cookie(
            key="access_token",
            value=f"{access_token}",
            httponly=True,
            samesite=cookie_samesite,
            secure=True,
            max_age=security.settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        )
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
    cookie_samesite = "none" if security.settings.APP_ENV == "production" or os.getenv("RENDER") else "lax"
    response.set_cookie(
        key="access_token",
        value=f"{access_token}",
        httponly=True,
        samesite=cookie_samesite,
        secure=True,
        max_age=security.settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    return {"status": "success", "message": "Successfully authenticated", "access_token": access_token}

@router.post("/logout")
def logout(response: Response):
    cookie_samesite = "none" if security.settings.APP_ENV == "production" or os.getenv("RENDER") else "lax"
    response.delete_cookie("access_token", httponly=True, samesite=cookie_samesite, secure=True)
    return {"status": "success"}


@router.post("/forgot-password")
def forgot_password(
    payload: schemas.ForgotPasswordRequest,
    db: Session = Depends(get_db),
    limiter: None = Depends(forgot_limiter),
):
    """Generates a 10-minute 6-digit password reset code in Redis and logs it for admin/SMTP pickup."""
    normalized_email = payload.email.strip().lower()
    db.is_admin = True
    try:
        user = db.query(models.User).filter(func.lower(models.User.email) == normalized_email).first()
    finally:
        db.is_admin = False

    if user:
        code = f"{secrets.randbelow(900000) + 100000}"
        try:
            r = get_redis_client()
            r.set(f"pwd_reset:{normalized_email}", code, ex=600)
            r.delete(f"pwd_reset_attempts:{normalized_email}")
        except Exception as redis_err:
            logger.error(f"Redis unavailable during forgot-password OTP store: {redis_err}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Password reset service temporarily unavailable.",
            )

        resend_key = (security.settings.RESEND_API_KEY or "").strip()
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
                        "to": [user.email],
                        "subject": "Closely AI — Your Password Reset Code",
                        "html": (
                            f"<p>Hi {user.name or 'there'},</p>"
                            f"<p>Your 6-digit Closely AI password reset code is:</p>"
                            f"<h2 style='letter-spacing:4px;'>{code}</h2>"
                            f"<p>This code expires in 10 minutes.</p>"
                        ),
                    },
                    timeout=10.0,
                )
                if res.status_code >= 400:
                    logger.error(f"Resend API error {res.status_code} for password reset email.")
                    if security.settings.APP_ENV == "development":
                        logger.info(f"[DEV PASSWORD RESET] Fallback 6-digit code for {user.email}: {code}")
                else:
                    logger.info(f"Sent password reset OTP email via Resend for user {user.id}.")
            except Exception as email_err:
                logger.error(f"Resend request failed for password reset: {email_err}")
                if security.settings.APP_ENV == "development":
                    logger.info(f"[DEV PASSWORD RESET] Fallback 6-digit code for {user.email}: {code}")
        elif security.settings.APP_ENV == "development":
            logger.info(f"[DEV PASSWORD RESET] 6-digit verification code for {user.email}: {code}")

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
    redis_key = f"pwd_reset:{normalized_email}"
    attempts_key = f"pwd_reset_attempts:{normalized_email}"
    try:
        r = get_redis_client()
        stored_code = r.get(redis_key)
    except Exception as redis_err:
        logger.error(f"Redis unavailable during reset-password verification: {redis_err}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Password reset service temporarily unavailable.",
        )

    if not stored_code or not hmac.compare_digest(str(stored_code), payload.code.strip()):
        try:
            attempts = r.incr(attempts_key)
            r.expire(attempts_key, 600)
            if attempts >= 5:
                r.delete(redis_key, attempts_key)
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired password reset code.",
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

    try:
        r.delete(redis_key, attempts_key)
    except Exception:
        pass
    return {"status": "ok", "message": "Password updated successfully. You can now sign in."}

@router.get("/me", response_model=schemas.UserOut, responses={401: {"description": "Unauthorized"}})
def read_users_me(current_user: models.User = Depends(security.get_current_user)):
    try:
        return {
            "id": current_user.id,
            "email": current_user.email,
            "name": current_user.name or "User",
            "organization_id": current_user.organization_id,
            "role": current_user.role or "owner",
            "created_at": current_user.created_at
        }
    except Exception as e:
        logger.error(f"Error in read_users_me: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User session invalid")
