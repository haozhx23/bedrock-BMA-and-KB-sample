"""Retrieve managed knowledge-base passages with explicit metadata filters."""

from __future__ import annotations

from typing import Literal

import boto3

from .config import Settings
from .data import documents, merge_evidence, normalize_model


def search_knowledge(
    query: str,
    site_scope: Literal["US", "EN"] = "US",
    product_model: str | None = None,
    doc_type: Literal["specification", "installation", "faq", "user_guide"] | None = None,
) -> dict:
    settings = Settings.load()
    if not settings.knowledge_base_id or not settings.cloud_ready:
        raise RuntimeError("Managed KB is not ready. Run scripts/setup_cloud.py first.")
    if not query.strip():
        raise ValueError("Search query must not be blank")
    if site_scope not in {"US", "EN"}:
        raise ValueError("site_scope must be US or EN")
    if doc_type and doc_type not in {"specification", "installation", "faq", "user_guide"}:
        raise ValueError("Unsupported doc_type")
    conditions = [
        {
            "orAll": [
                {"equals": {"key": "site_scope", "value": site_scope}},
                {"equals": {"key": "site_scope", "value": "GLOBAL"}},
            ]
        }
    ]
    if product_model:
        labels = {
            normalize_model(doc["product_model"]): doc["product_model"]
            for doc in documents().values()
        }
        canonical = labels.get(normalize_model(product_model), normalize_model(product_model))
        conditions.append({"equals": {"key": "product_model", "value": canonical}})
    if doc_type:
        conditions.append({"equals": {"key": "doc_type", "value": doc_type}})
    search = {
        "numberOfResults": 5,
        "filter": conditions[0] if len(conditions) == 1 else {"andAll": conditions},
    }
    client = boto3.client("bedrock-agent-runtime", region_name=settings.region)
    result = client.retrieve(
        knowledgeBaseId=settings.knowledge_base_id,
        retrievalQuery={"text": query},
        retrievalConfiguration={"managedSearchConfiguration": search},
    )
    known = documents()
    evidence = {}
    for item in result.get("retrievalResults", []):
        metadata = item.get("metadata", {})
        doc_id = metadata.get("document_id")
        if not doc_id:
            uri = item.get("location", {}).get("s3Location", {}).get("uri", "") or metadata.get(
                "_source_uri", ""
            )
            doc_id = uri.rsplit("/", 1)[-1].removesuffix(".md")
        if doc_id not in known:
            raise RuntimeError(
                f"Managed KB returned a source without a known citation mapping: {doc_id}"
            )
        merge_evidence(
            evidence,
            [
                {
                    **known[doc_id],
                    "content": item.get("content", {}).get("text", ""),
                    "score": item.get("score"),
                }
            ],
        )
    return {
        "evidence": list(evidence.values()),
        "backend": "bedrock-managed-kb",
        "knowledge_base_id": settings.knowledge_base_id,
        "query": query,
        "site_scope": site_scope,
    }
