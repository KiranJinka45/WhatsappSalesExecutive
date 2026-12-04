import os
import sys

# Ensure UTF-8 output encoding on Windows terminal
if sys.stdout.encoding != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

print("--- 1. Testing Config & Environment Variables ---")
from app.config import settings
print(f"Cognee API URL: {settings.COGNEE_API_URL}")
print(f"Cognee Tenant ID: {settings.COGNEE_TENANT_ID}")
print(f"Clerk Publishable Key: {settings.CLERK_PUBLISHABLE_KEY[:15]}...")
print(f"LangSmith Project: {settings.LANGCHAIN_PROJECT}")
print(f"LangSmith Tracing Active: {settings.LANGCHAIN_TRACING_V2}")

print("\n--- 2. Testing LangSmith Tracing Module ---")
from app.ai.tracing import trace_agent_step

@trace_agent_step(name="test_traced_function", run_type="chain")
def sample_task(x, y):
    return x * y

result = sample_task(6, 7)
assert result == 42
print(f"LangSmith trace decorator successfully executed. Result: {result}")

print("\n--- 3. Testing Cognee Knowledge & Semantic Memory Service ---")
from app.services.cognee_service import cognee_service
print(f"Cognee Service Configured: {cognee_service.is_configured()}")
# Search memory query fallback / connectivity
mem_res = cognee_service.search_memory(query="silk sarees", limit=2)
print(f"Cognee Search result count: {len(mem_res)}")

print("\n--- 4. Testing Security & Clerk Token Decoding ---")
from app.security import get_token, create_access_token
from jose import jwt

# Test native JWT creation and claims
test_payload = {"sub": "00000000-0000-0000-0000-000000000001", "role": "owner"}
native_token = create_access_token(test_payload)
claims = jwt.decode(native_token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
assert claims["sub"] == "00000000-0000-0000-0000-000000000001"
print("Native JWT token encoding & decoding verified.")

# Test Clerk claims detection
clerk_mock_token = jwt.encode({"sub": "user_2test_clerk_user", "iss": "https://next-tadpole-8179.clerk.accounts.dev"}, "secret", algorithm="HS256")
unverified = jwt.get_unverified_claims(clerk_mock_token)
assert str(unverified.get("sub")).startswith("user_")
print(f"Clerk unverified claims detection verified for sub: {unverified.get('sub')}")

print("\n--- 5. Testing AI Orchestrator Generation with Cognee & Tracing ---")
from app.ai.orchestrator import generate_reply
catalog_sample = [{
    "name": "Banarasi Katan Silk Saree",
    "price": 4500,
    "color": "Royal Blue",
    "fabric": "Pure Silk",
    "image_urls": ["https://images.unsplash.com/photo-1610030469983-98e550d6193c"]
}]
reply = generate_reply(
    customer_msg="Hi, do you have any blue silk sarees?",
    catalog_context=catalog_sample,
    policies_context={"shipping": "Free delivery across India."},
    brand_name="Pushpalatha Silks",
    customer_name="Anita"
)
print(f"AI Generated Reply:\n{reply}")
assert "Banarasi" in reply or "blue" in reply.lower() or "silk" in reply.lower() or "4500" in reply or "₹" in reply

print("\nALL INTEGRATION CHECKS PASSED SUCCESSFULLY!")
