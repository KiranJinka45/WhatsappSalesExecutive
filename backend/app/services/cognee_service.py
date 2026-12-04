import logging
from typing import Any, Dict, List, Optional
import httpx
from ..config import settings
from ..ai.tracing import trace_agent_step

logger = logging.getLogger(__name__)

class CogneeService:
    """
    Client for Cognee Knowledge Graph & Semantic Memory API.
    Enables long-term customer preference recall, graph-based catalog discovery,
    and conversational context enrichment.
    """
    def __init__(self):
        self.api_url = settings.COGNEE_API_URL.rstrip("/")
        self.api_key = settings.COGNEE_API_KEY
        self.tenant_id = settings.COGNEE_TENANT_ID
        self.user_id = settings.COGNEE_USER_ID

    def _get_headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json"
        }
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        if self.tenant_id:
            headers["X-Tenant-Id"] = self.tenant_id
        return headers

    @trace_agent_step(name="cognee_health_check", run_type="tool")
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_url)

    @trace_agent_step(name="cognee_add_memory", run_type="tool")
    async def add_customer_memory_async(self, customer_phone: str, text: str, metadata: Optional[Dict[str, Any]] = None) -> bool:
        """
        Ingests user interaction / preferences into Cognee dataset for the specific customer.
        """
        if not self.is_configured():
            logger.debug("Cognee not configured, skipping memory ingestion.")
            return False

        payload = {
            "data": text,
            "dataset_name": f"customer_{customer_phone}",
            "metadata": {
                "customer_phone": customer_phone,
                "user_id": self.user_id,
                **(metadata or {})
            }
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(
                    f"{self.api_url}/api/v1/add",
                    headers=self._get_headers(),
                    json=payload
                )
                if res.status_code in (200, 201, 202):
                    logger.info(f"Successfully added memory to Cognee for customer {customer_phone}")
                    return True
                else:
                    logger.warning(f"Cognee add memory returned status {res.status_code}: {res.text[:200]}")
                    return False
        except Exception as e:
            logger.warning(f"Cognee memory ingestion failed (graceful fallback): {e}")
            return False

    @trace_agent_step(name="cognee_search_memory", run_type="retriever")
    def search_memory(self, query: str, customer_phone: Optional[str] = None, limit: int = 3) -> List[Dict[str, Any]]:
        """
        Searches Cognee graph/vector memory for relevant past context, preferences, or catalog nuances.
        """
        if not self.is_configured():
            return []

        payload = {
            "query": query,
            "limit": limit
        }
        if customer_phone:
            payload["dataset_name"] = f"customer_{customer_phone}"

        try:
            with httpx.Client(timeout=6.0) as client:
                res = client.post(
                    f"{self.api_url}/api/v1/search",
                    headers=self._get_headers(),
                    json=payload
                )
                if res.status_code == 200:
                    data = res.json()
                    results = data.get("results") or data.get("data") or []
                    if isinstance(results, list):
                        return results
                    return [results] if results else []
                else:
                    logger.debug(f"Cognee search returned {res.status_code}: {res.text[:200]}")
                    return []
        except Exception as e:
            logger.debug(f"Cognee search query fallback: {e}")
            return []

cognee_service = CogneeService()
