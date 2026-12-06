import json
import re
from pydantic import BaseModel, EmailStr, Field, ConfigDict, field_validator
from typing import List, Optional, Dict, Any
from datetime import datetime
from decimal import Decimal
from uuid import UUID

# Token
class Token(BaseModel):
    access_token: str
    token_type: str

class TokenData(BaseModel):
    user_id: Optional[str] = None

class LoginResponse(BaseModel):
    status: str = "success"
    message: str = "Successfully authenticated"
    access_token: Optional[str] = None
    token_type: str = "bearer"
    user: Optional["UserOut"] = None

class AuthResponse(BaseModel):
    status: str = "success"
    message: str = "Successfully authenticated"
    access_token: str
    token_type: str = "bearer"
    user: Optional["UserOut"] = None


# Organization
class OrganizationBase(BaseModel):
    name: str
    logo_url: Optional[str] = None
    address: Optional[str] = None
    whatsapp_number: Optional[str] = None
    whatsapp_business_account_id: Optional[str] = None
    whatsapp_phone_number_id: Optional[str] = None
    is_whatsapp_connected: Optional[int] = 0
    upi_vpa: Optional[str] = None
    upi_payee_name: Optional[str] = None
    admin_whatsapp_phones: List[str] = Field(default_factory=list)
    policies: Optional[Dict[str, Any]] = Field(default_factory=dict)

class OrganizationCreate(OrganizationBase):
    pass

class OrganizationUpdate(BaseModel):
    name: Optional[str] = None
    logo_url: Optional[str] = None
    address: Optional[str] = None
    whatsapp_number: Optional[str] = None
    whatsapp_business_account_id: Optional[str] = None
    whatsapp_phone_number_id: Optional[str] = None
    whatsapp_access_token: Optional[str] = None
    is_whatsapp_connected: Optional[int] = None
    upi_vpa: Optional[str] = None
    upi_payee_name: Optional[str] = None
    admin_whatsapp_phones: Optional[List[str]] = None
    policies: Optional[Dict[str, Any]] = None

class OrganizationOut(OrganizationBase):
    id: UUID
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


# User
class UserBase(BaseModel):
    email: EmailStr
    name: Optional[str] = "User"

def _validate_strong_password(value: str) -> str:
    if len(value) < 8 or not value.strip():
        raise ValueError("Password must be at least 8 characters.")
    if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError("Password must contain at least one letter and one number.")
    return value


class UserCreate(UserBase):
    password: str = Field(..., min_length=8)
    organization_name: Optional[str] = None  # Needed if creating organization during signup

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        return _validate_strong_password(v)

class ForgotPasswordRequest(BaseModel):
    email: EmailStr

class ResetPasswordRequest(BaseModel):
    email: EmailStr
    code: str = Field(..., min_length=6, max_length=6)
    new_password: str = Field(..., min_length=8)

    @field_validator("new_password")
    @classmethod
    def new_password_strength(cls, v: str) -> str:
        return _validate_strong_password(v)

class VerifyEmailRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=6)

class DeleteAccountRequest(BaseModel):
    confirmation: str = Field(..., min_length=1, max_length=20)
    password: Optional[str] = None

class ClientErrorIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)
    stack: Optional[str] = Field(default=None, max_length=4000)
    component_stack: Optional[str] = Field(default=None, max_length=2000)
    url: Optional[str] = Field(default=None, max_length=500)
    user_agent: Optional[str] = Field(default=None, max_length=500)

class AnalyticsEventIn(BaseModel):
    event_name: str = Field(..., min_length=1, max_length=64)
    path: Optional[str] = Field(default=None, max_length=300)
    properties: Optional[Dict[str, Any]] = None

    @field_validator("properties")
    @classmethod
    def bound_properties(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if v is None:
            return None
        if len(v) > 20:
            raise ValueError("Analytics properties cannot exceed 20 keys.")
        if len(json.dumps(v, default=str)) > 2048:
            raise ValueError("Analytics properties payload too large.")
        return v

class UserOut(UserBase):
    id: UUID
    organization_id: UUID
    role: Optional[str] = "owner"
    email_verified: bool = False
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


# Category
class CategoryBase(BaseModel):
    name: str

class CategoryCreate(CategoryBase):
    pass

class CategoryOut(CategoryBase):
    id: UUID
    organization_id: UUID

    model_config = ConfigDict(from_attributes=True)


# Product
class ProductBase(BaseModel):
    sku: str
    name: str
    gender: Optional[str] = None
    price: Decimal
    color: Optional[str] = None
    fabric: Optional[str] = None
    description: Optional[str] = None
    sizes: List[str] = Field(default_factory=list)
    stock_count: int = 0
    image_urls: List[str] = Field(default_factory=list)
    video_urls: List[str] = Field(default_factory=list)

class ProductCreate(ProductBase):
    category_name: Optional[str] = None

class ProductUpdate(BaseModel):
    category_name: Optional[str] = None
    sku: Optional[str] = None
    name: Optional[str] = None
    gender: Optional[str] = None
    price: Optional[Decimal] = None
    color: Optional[str] = None
    fabric: Optional[str] = None
    description: Optional[str] = None
    sizes: Optional[List[str]] = None
    stock_count: Optional[int] = None
    image_urls: Optional[List[str]] = None
    video_urls: Optional[List[str]] = None

class ProductOut(ProductBase):
    id: UUID
    organization_id: UUID
    category_id: Optional[UUID] = None
    embedding_status: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Message
class MessageBase(BaseModel):
    sender: str  # 'customer', 'ai', 'human'
    message_type: str  # 'text', 'image', 'video', 'interactive'
    content: str
    media_url: Optional[str] = None

class MessageOut(MessageBase):
    id: UUID
    conversation_id: UUID
    status: str
    error_message: Optional[str] = None
    detected_language: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

class MessageCreate(BaseModel):
    content: str


# Conversation
class ConversationBase(BaseModel):
    customer_phone: str
    customer_name: Optional[str] = None
    status: str  # 'AI_ACTIVE', 'WAITING_APPROVAL', 'HUMAN_TAKEOVER', 'CLOSED'
    assigned_user_id: Optional[UUID] = None
    metadata: Dict[str, Any] = Field(default_factory=dict, validation_alias="metadata_", serialization_alias="metadata")
    lead_score: Optional[int] = 0
    escalation_reason: Optional[str] = None

class ConversationOut(ConversationBase):
    id: UUID
    organization_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

class ConversationDetail(ConversationOut):
    messages: List[MessageOut] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


# Customer Memory
class CustomerMemoryBase(BaseModel):
    customer_phone: str
    preferred_sizes: List[str] = Field(default_factory=list)
    preferred_colors: List[str] = Field(default_factory=list)
    preferred_fabrics: List[str] = Field(default_factory=list)
    budget_min: Optional[Decimal] = None
    budget_max: Optional[Decimal] = None
    style_notes: Optional[str] = None
    total_purchases: int = 0
    total_spent: Decimal = Decimal('0.00')

class CustomerMemoryOut(CustomerMemoryBase):
    id: UUID
    organization_id: UUID
    last_interaction: datetime
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Order Item
class OrderItemBase(BaseModel):
    product_name: str
    product_sku: str
    quantity: int = 1
    unit_price: Decimal
    selected_size: Optional[str] = None

class OrderItemCreate(OrderItemBase):
    product_id: Optional[UUID] = None

class OrderItemOut(OrderItemBase):
    id: UUID
    order_id: UUID
    product_id: Optional[UUID] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Order
class OrderBase(BaseModel):
    customer_phone: str
    order_ref: Optional[str] = None
    status: str = "pending"
    payment_method: Optional[str] = None
    payment_id: Optional[str] = None
    upi_uri: Optional[str] = None
    qr_image_url: Optional[str] = None
    reservation_expires_at: Optional[datetime] = None
    total_amount: Decimal
    shipping_address: Optional[str] = None
    notes: Optional[str] = None

class OrderCreate(OrderBase):
    conversation_id: Optional[UUID] = None
    items: List[OrderItemCreate] = Field(default_factory=list)

class OrderOut(OrderBase):
    id: UUID
    organization_id: UUID
    conversation_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    items: List[OrderItemOut] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


# Recommendation Feedback
class RecommendationFeedbackCreate(BaseModel):
    message_id: UUID
    product_sku: str
    rating: int  # 1 or -1
    reason: Optional[str] = None

class RecommendationFeedbackOut(BaseModel):
    id: UUID
    message_id: UUID
    product_sku: str
    rating: int
    reason: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Approval Request
class ApprovalRequestOut(BaseModel):
    id: UUID
    conversation_id: UUID
    organization_id: UUID
    status: str
    reason: str
    proposed_response: str
    ai_recommendation: Optional[str] = None
    risk_score: Optional[int] = 0
    approved_by_user_id: Optional[UUID] = None
    edited_by_user_id: Optional[UUID] = None
    edited_response: Optional[str] = None
    message_hash: Optional[str] = None
    version: Optional[int] = 1
    price_snapshot: Optional[Dict[str, Any]] = None
    stock_snapshot: Optional[Dict[str, Any]] = None
    expires_at: Optional[datetime] = None
    sent_at: Optional[datetime] = None
    error_message: Optional[str] = None
    llm_model: Optional[str] = None
    prompt_version: Optional[str] = None
    retrieval_ids: Optional[List[str]] = None
    grounding_score: Optional[float] = 0.0
    decision_engine_version: Optional[str] = None
    rule_triggered: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict, validation_alias="metadata_", serialization_alias="metadata")
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class ApprovalRequestRespond(BaseModel):
    action: str  # 'approve', 'edit_and_send', 'edit', 'reject', 'takeover', 'snooze'
    edited_response: Optional[str] = None
    reason: Optional[str] = None


class ApprovalActionRequest(BaseModel):
    action: str  # 'approve', 'edit_and_send', 'reject', 'takeover', 'snooze'
    edited_response: Optional[str] = None
    reason: Optional[str] = None


class ApprovalDirectApproveRequest(BaseModel):
    edited_response: Optional[str] = None
    reason: Optional[str] = None



class ApprovalAuditLogOut(BaseModel):
    id: UUID
    organization_id: UUID
    approval_request_id: Optional[UUID] = None
    conversation_id: Optional[UUID] = None
    user_id: Optional[UUID] = None
    action: str
    previous_status: Optional[str] = None
    new_status: str
    message_content: Optional[str] = None
    message_hash: Optional[str] = None
    revalidation_passed: Optional[bool] = True
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict, validation_alias="metadata_", serialization_alias="metadata")
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class KillSwitchRequest(BaseModel):
    active: bool
    reason: Optional[str] = None


class KillSwitchOut(BaseModel):
    emergency_kill_switch: bool
    operating_mode: str
    updated_at: datetime
    updated_by_user_id: Optional[UUID] = None


# Notification
class NotificationBase(BaseModel):
    type: str
    status: str = "unread"

class NotificationOut(NotificationBase):
    id: UUID
    organization_id: UUID
    approval_request_id: Optional[UUID] = None
    created_at: datetime
    read_at: Optional[datetime] = None
    
    model_config = ConfigDict(from_attributes=True)
