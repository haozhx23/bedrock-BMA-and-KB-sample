"""HTTP API and static interface for documentation queries and comparison."""

from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import data, kb_explorer
from .agent import BMA_OUTPUT_INSTRUCTIONS, INSTRUCTIONS, MAX_INSTRUCTIONS_LENGTH
from .comparison import TIMEOUT_SECONDS, answer_single, stream_comparison, variants
from .config import DATA, ROOT, Settings, ThinkingEffort

app = FastAPI(title="Agentic RAG Demo Comparison")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.mount("/raw", StaticFiles(directory=DATA / "raw"), name="raw")


def require_cloud() -> Settings:
    """Reject cloud operations until a deployment has completed synchronization."""
    settings = Settings.load()
    if not settings.cloud_ready or not settings.knowledge_base_id:
        raise HTTPException(
            status_code=503,
            detail="Run scripts/setup_cloud.py to provision the Knowledge Base.",
        )
    return settings


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    site_scope: Literal["US", "EN"] = "US"
    thinking_effort: ThinkingEffort = "low"
    instructions: str = Field(
        default=INSTRUCTIONS, min_length=1, max_length=MAX_INSTRUCTIONS_LENGTH
    )

    @field_validator("instructions")
    @classmethod
    def nonblank_instructions(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Agent instructions must contain text.")
        return value

    @field_validator("question")
    @classmethod
    def nonblank_question(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Question must have at least two characters.")
        return value


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/status")
def status():
    settings = Settings.load()
    captured = data.manifest()
    return {
        "ready": settings.cloud_ready and bool(settings.knowledge_base_id),
        "region": settings.region,
        "model": settings.single_model_id,
        "knowledge_base_id": settings.knowledge_base_id,
        "sdk": "Codex SDK",
        "retrieval": "Managed KB via MCP",
        "thinking_efforts": ["low", "medium", "high"],
        "default_thinking_effort": "low",
        "managed_agent_configured": bool(settings.managed_agent_role_arn),
        "product_count": len(captured["products"]),
        "record_count": len(captured["products"]) * len(captured["site_scopes"]),
        "document_count": len(captured["documents"]),
        "sample_only": True,
        "comparison_variants": [
            {"id": v.id, "sdk": v.sdk, "model_name": v.model_name, "model_id": v.model_id}
            for v in variants()
        ],
        "comparison_endpoint": f"Bedrock Mantle · Responses / Managed Agents · {settings.region}",
    }


@app.get("/api/products")
def products(site_scope: Literal["US", "EN"] = "US"):
    return data.query_products(data.ProductFilter(site_scope=site_scope))


@app.get("/api/prompts")
def prompts():
    return {
        "default_instructions": INSTRUCTIONS,
        "max_length": MAX_INSTRUCTIONS_LENGTH,
        "bma_output_instructions": BMA_OUTPUT_INSTRUCTIONS,
    }


@app.get("/api/documents")
def documents():
    return list(data.documents().values())


@app.get("/api/documents/{document_id}")
def document(document_id: str):
    try:
        return data.read_document(document_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/kb")
def kb_overview():
    require_cloud()
    try:
        return kb_explorer.overview()
    except Exception as error:
        raise HTTPException(
            status_code=502, detail=f"Knowledge base view failed: {type(error).__name__}"
        ) from error


@app.get("/api/kb/documents/{document_id}")
def kb_document(document_id: str):
    require_cloud()
    try:
        return kb_explorer.inspect_document(document_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=502, detail=f"Knowledge base document read failed: {type(error).__name__}"
        ) from error


class RetrievalQuery(BaseModel):
    query: str = Field(min_length=2, max_length=2000)

    @field_validator("query")
    @classmethod
    def nonblank_query(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Search query must have at least two characters.")
        return value


@app.post("/api/kb/retrieve")
def kb_retrieve(payload: RetrievalQuery):
    require_cloud()
    try:
        return kb_explorer.retrieve_chunks(payload.query)
    except Exception as error:
        raise HTTPException(
            status_code=502, detail=f"Managed retrieval failed: {type(error).__name__}"
        ) from error


@app.post("/api/chat")
async def chat(payload: Question):
    settings = Settings.load()
    if not settings.cloud_ready:
        raise HTTPException(
            status_code=503, detail="Run scripts/setup_cloud.py to provision the Knowledge Base."
        )
    try:
        return await asyncio.wait_for(
            answer_single(
                payload.question, payload.site_scope, payload.thinking_effort, payload.instructions
            ),
            timeout=TIMEOUT_SECONDS,
        )
    except TimeoutError as error:
        raise HTTPException(
            status_code=504, detail="The query timed out. Try a narrower question."
        ) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail=f"{type(error).__name__}: {error}") from error


@app.post("/api/compare")
async def compare(payload: Question):
    if not Settings.load().cloud_ready:
        raise HTTPException(status_code=503, detail="The Managed Knowledge Base is unavailable.")

    async def events():
        async for event in stream_comparison(
            payload.question, payload.site_scope, payload.thinking_effort, payload.instructions
        ):
            yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
