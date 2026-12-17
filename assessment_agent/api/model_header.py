"""Read the model a teacher chose from the request headers."""
from __future__ import annotations

from fastapi import Header, HTTPException

from assessment_agent.llm.models import MODEL_NAME, SUPPORTED_MODELS, VENDOR_NAMES


def selected_model_header(model: str | None = Header(None, alias="X-LLM-Model"),
                          vendor: str | None = Header(None, alias="X-LLM-Vendor")) -> str | None:
    """The chosen model: a supported id as it is, or `vendor:name` for a model name the teacher typed.

    A model that is not in SUPPORTED_MODELS needs `X-LLM-Vendor`, so the agent knows whose API it
    belongs to and which key it may be sent with.
    """
    model = (model or "").strip() or None
    vendor = (vendor or "").strip().lower() or None
    if model is None:
        return None
    if vendor is not None and vendor not in VENDOR_NAMES:
        raise HTTPException(400, f"Unsupported vendor {vendor!r}; choose one of {', '.join(VENDOR_NAMES)}")
    if model in SUPPORTED_MODELS:
        if vendor is not None and SUPPORTED_MODELS[model].vendor != vendor:
            raise HTTPException(400, f"{model} is a {VENDOR_NAMES[SUPPORTED_MODELS[model].vendor]} model, not {VENDOR_NAMES[vendor]}")
        return model
    if vendor is None:
        raise HTTPException(400, f"Unsupported model {model!r}. Send X-LLM-Vendor to use a model that is not listed.")
    if not MODEL_NAME.fullmatch(model):
        raise HTTPException(400, "A model name uses letters, numbers and . _ : / - only, up to 80 characters")
    return f"{vendor}:{model}"
