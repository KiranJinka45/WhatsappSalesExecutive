"""
Backwards-compatible import shim.
All AI logic has been refactored into app/ai/ package.
"""
from .ai import (
    get_client,
    get_embedding,
    generate_content,
    get_image_embedding,
    transcribe_audio,
    classify_intent,
    detect_language,
    extract_entities,
    validate_retrieval,
    rank_recommendations,
    validate_reply,
    generate_reply,
    decision_engine,
    DECISION_ENGINE_VERSION,
    IntentExtraction,
    ProductSearchCriteria,
    GroundedProductResult,
    DraftGenerationResult,
    route_and_extract_intent,
    execute_deterministic_catalog_query,
    execute_draft_generation_pipeline,
)
