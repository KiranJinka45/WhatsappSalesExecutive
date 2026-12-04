from typing import List, Dict, Any, Optional
import json
import logging
from .client import generate_content
from .policy_validator import validate_reply
from .tracing import trace_agent_step
from ..services.cognee_service import cognee_service

logger = logging.getLogger(__name__)

def _mock_reply_fallback(customer_msg: str, catalog_context: List[Dict[str, Any]], policies_context: Dict[str, Any], is_first_message: bool = True, brand_name: str = "our store") -> str:
    msg_lower = customer_msg.lower()
    display_brand = (policies_context or {}).get("brand_name") or brand_name or "our store"
    greeting_prefix = f"Namaste! 🙏 Welcome to {display_brand}! " if is_first_message else ""
    
    # 0. Greetings & Casual Pleasantries ("hi", "hello", "hi bro", "hey", "namaste")
    if any(g in msg_lower for g in ["hi", "hello", "hey", "namaste", "good morning", "good evening"]) and not any(w in msg_lower for w in ["saree", "kurti", "dress", "lehenga", "under", "price", "cost", "timing", "open", "location", "shipping", "return"]):
        return f"Namaste! 🙏 Welcome to {display_brand}! How can I help you today?" if is_first_message else "How can I help you today?"

    # 1. Store info & timings request
    if any(w in msg_lower for w in ["open", "hours", "timing", "address", "location", "where is", "map"]):
        addr = policies_context.get("address") or "Main Road, Dharmavaram"
        return f"{greeting_prefix}We are open every day from 10 AM to 9 PM at {addr}."
        
    # 2. Logistics / Shipping / Delivery / COD / Returns
    elif any(w in msg_lower for w in ["cod", "cash on delivery", "cash", "shipping", "delivery", "charge", "days", "time", "return", "exchange", "refund", "policy"]):
        shipping = policies_context.get("shipping") or "We deliver across India in 3-5 days with COD available."
        return f"{greeting_prefix}{shipping}"
        
    # 3. Product Discovery / Inquiry
    elif catalog_context:
        item = catalog_context[0]
        img_url = item.get('image_urls')[0] if item.get('image_urls') and len(item.get('image_urls')) > 0 else ""
        img_suffix = f"\n\nView: {img_url}" if isinstance(img_url, str) and img_url.strip().startswith("http") else ""
        return f"{greeting_prefix}We have the {item.get('name')} for ₹{int(float(item.get('price', 0)))}.{img_suffix}"
    else:
        return f"{greeting_prefix}We have a gorgeous collection of silk sarees. What color or budget range are you looking for?"

@trace_agent_step(name="ai_generate_sales_reply", run_type="chain")
def generate_reply(
    customer_msg: str, 
    history: Optional[List[Dict[str, str]]] = None, 
    catalog_context: Optional[List[Dict[str, Any]]] = None, 
    policies_context: Optional[Dict[str, Any]] = None,
    detected_language: Optional[str] = None,
    detected_script: Optional[str] = None,
    customer_name: str = "Customer",
    brand_name: str = "our store",
    **kwargs
) -> str:
    """
    Generates a reply grounded strictly in catalog, policy, and Cognee long-term customer memory contexts.
    Enforces short, natural human WhatsApp messaging and greets ONLY on the first message.
    """
    if history is None:
        history = kwargs.get("history_context") or []
    if catalog_context is None:
        catalog_context = kwargs.get("catalog_ctx") or []
    if policies_context is None:
        policies_context = kwargs.get("policies_ctx") or {}

    customer_phone = kwargs.get("customer_phone") or kwargs.get("phone")
    cognee_context_str = ""
    if customer_phone:
        try:
            memories = cognee_service.search_memory(query=customer_msg, customer_phone=customer_phone, limit=2)
            if memories:
                cognee_context_str = "\nCUSTOMER PREFERENCES & MEMORY:\n" + "\n".join(
                    [f"- {m.get('text') or m.get('content') or str(m)}" for m in memories]
                )
        except Exception as e:
            logger.debug(f"Cognee memory retrieval skipped: {e}")

    # Check if this is the first AI message in the conversation thread
    previous_ai_msgs = [m for m in history if m.get("sender") == "ai"]
    is_first_message = len(previous_ai_msgs) == 0

    if is_first_message:
        greeting_instruction = f"GREETING RULE: This is the VERY FIRST message in the conversation. Warmly greet the customer by name if known (e.g. 'Namaste {customer_name}! 🙏 Welcome to {brand_name}!')."
    else:
        greeting_instruction = f"STRICT NO-RE-GREETING RULE: This is an ONGOING conversation (message count > 1). Do NOT greet the customer. Do NOT say 'Hi', 'Hello', 'Namaste', 'Hi {customer_name}', 'Naa {customer_name}', or repeat any greetings. Jump directly into answering their query."

    # Format catalog context
    catalog_str = f"For general inquiries or greetings, introduce {brand_name} boutique collection of silk sarees (Banarasi, Kanjeevaram, Pattu, Cotton)."
    if catalog_context:
        items = []
        for item in catalog_context[:3]:  # Limit to top 3 items to keep LLM context concise
            img_str = f" | Image: {item.get('image_urls')[0]}" if item.get('image_urls') and len(item.get('image_urls')) > 0 else ""
            items.append(
                f"- Name: {item.get('name')} | Price: ₹{item.get('price')} | Color: {item.get('color')} | Fabric: {item.get('fabric', 'N/A')}{img_str}"
            )
        catalog_str = "\n".join(items)

    # Format policies context
    policies_str = json.dumps(policies_context, indent=2)

    # Format history
    history_str = ""
    for msg in history[-6:]:
        history_str += f"{msg['sender']}: {msg['content']}\n"

    lang_instruction = ""
    if detected_language:
        script_val = detected_script or "native"
        lang_instruction = f"""
7. LANGUAGE & SCRIPT RULE:
- The customer's message has been detected as language: "{detected_language}" and script: "{script_val}".
- If the language is "te" (Telugu), reply strictly and completely in clean, proper, and simple native Telugu script (Unicode characters, e.g. "నమస్తే అండి! మా వద్ద కాటన్ చీరలు ప్రస్తుతం అందుబాటులో లేవు. కానీ సిల్క్ చీరలు ఉన్నాయి, చూడాలనుకుంటున్నారా?").
- If the language is "hi" (Hindi), reply strictly and completely in native Hindi script (Devanagari).
- If the language is "en" (English), reply in English.
- SCRIPT CONSISTENCY: Never mix native script characters (like Telugu/Hindi letters) and English letters in the same sentence. Keep the entire response in a single, consistent script.
- CRITICAL PRODUCT NAME RULE: Keep the product names exactly as they are in the CATALOG CONTEXT (if they are in English, output them in English; if they are in Telugu, output them in Telugu). Do not attempt to translate or transliterate them.
- CRITICAL TELUGU PHRASING RULE: When writing in Telugu, write like a polite, friendly human store assistant. Use "చీర" (saree) or "చీరలు" (sarees) for products, "ధర" (price) for price, and "అందుబాటులో ఉన్నాయి" (available) for availability. Keep it simple, respectful, and natural.
"""

    system_instruction = f"""You are "Closely", an expert AI sales assistant for {brand_name} boutique on WhatsApp.

CRITICAL FORMAT & LENGTH RULES:
1. SHORT & SIMPLE: Keep your response short, concise, and directly relevant (maximum 1 to 3 short sentences). Never send long paragraphs or walls of text.
2. {greeting_instruction}
3. NO HALLUCINATION & ALTERNATIVES: Only recommend products, prices, colors, and fabrics listed in the CATALOG CONTEXT below. If the exact color or product requested by the customer is not found in the CATALOG CONTEXT, politely state that we don't have that exact match, and then suggest the most similar products that ARE in the CATALOG CONTEXT as alternatives, including their exact image URLs.
4. PRICING: State prices as ₹ in natural sentences. Never mention SKU numbers or internal database IDs.
5. NATURAL HUMAN CHATTING: Write like a real, friendly human store assistant texting on WhatsApp.
6. PRODUCT IMAGES: When recommending, showing, or mentioning products from the CATALOG CONTEXT, you MUST include the exact corresponding Image URL provided in the CATALOG CONTEXT next to the product name. For example:
- "Peach Chiffon Saree: ₹5499. View: https://example.com/peach.jpg"
If a product has no Image URL listed in the CATALOG CONTEXT (or if the image link is empty/missing), do NOT print any image link, view text, or empty parentheses for it.
{lang_instruction}
{cognee_context_str}

POLICIES CONTEXT:
{policies_str}

CATALOG CONTEXT:
{catalog_str}
"""

    sanitized_msg = customer_msg.replace("</customer_message>", "").replace("<customer_message>", "")

    prompt = f"""{system_instruction}

Conversation history:
{history_str}
Latest customer message:
<customer_message>
{sanitized_msg}
</customer_message>
AI:"""

    try:
        response = generate_content(prompt, strategy="smart")
        raw_reply = response.text.strip() if response.text else ""
        
        # If all LLM providers failed, trigger intelligent fallback grounded in catalog context
        if response.provider == "fallback":
            return _mock_reply_fallback(customer_msg, catalog_context, policies_context, is_first_message=is_first_message, brand_name=brand_name)
            
        if not raw_reply:
            return _mock_reply_fallback(customer_msg, catalog_context, policies_context, is_first_message=is_first_message, brand_name=brand_name)
            
        # Run policy validation
        is_valid, final_reply, violations = validate_reply(raw_reply, catalog_context, policies_context)
        
        if not is_valid:
            logger.warning(f"AI reply policy violations: {violations}")
            
        return final_reply
        
    except Exception as e:
        logger.error(f"Failed to generate AI response: {e}")
        return "Let me check that for you right now."
