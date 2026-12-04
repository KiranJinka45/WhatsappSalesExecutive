import os
import logging
import functools
from typing import Any, Callable, Dict, Optional
from ..config import settings

logger = logging.getLogger(__name__)

# Initialize environment variables for LangSmith / LangChain ecosystem
if settings.LANGCHAIN_API_KEY:
    os.environ["LANGCHAIN_TRACING_V2"] = "true" if settings.LANGCHAIN_TRACING_V2 else "false"
    os.environ["LANGCHAIN_API_KEY"] = settings.LANGCHAIN_API_KEY
    os.environ["LANGCHAIN_PROJECT"] = settings.LANGCHAIN_PROJECT
    os.environ["LANGCHAIN_ENDPOINT"] = settings.LANGCHAIN_ENDPOINT

_traceable_decorator = None
try:
    from langsmith import traceable as _langsmith_traceable
    _traceable_decorator = _langsmith_traceable
    logger.info("LangSmith tracing successfully initialized.")
except ImportError:
    logger.warning("langsmith library not available, fallback mock tracer will be used.")

def trace_agent_step(name: Optional[str] = None, run_type: str = "chain", extra_metadata: Optional[Dict[str, Any]] = None):
    """
    Decorator for tracing agent steps, LLM calls, memory lookups, and routing decisions.
    Gracefully falls back to normal execution if LangSmith is unconfigured or encounters an error.
    """
    def decorator(func: Callable):
        step_name = name or func.__name__
        
        if _traceable_decorator and settings.LANGCHAIN_API_KEY:
            try:
                wrapped_func = _traceable_decorator(
                    run_type=run_type,
                    name=step_name,
                    metadata=extra_metadata or {},
                    project_name=settings.LANGCHAIN_PROJECT
                )(func)
                return wrapped_func
            except Exception as e:
                logger.warning(f"Failed to attach LangSmith tracer to {step_name}: {e}")
        
        @functools.wraps(func)
        def fallback_wrapper(*args, **kwargs):
            return func(*args, **kwargs)
        return fallback_wrapper
    return decorator
