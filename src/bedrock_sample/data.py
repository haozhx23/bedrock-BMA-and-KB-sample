"""Read-only product queries, document lookup and source metadata."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from typing import Literal

from pydantic import BaseModel, Field

from .config import DATA


class ProductFilter(BaseModel):
    site_scope: Literal["US", "EN"]
    model: str | None = Field(default=None, max_length=60)
    min_clients: int | None = Field(default=None, ge=0, le=100000)
    max_power_w: float | None = Field(default=None, gt=0, le=10000)
    wifi7: bool | None = None
    mesh: bool | None = None
    category: Literal["campus", "ceiling-mount"] | None = None


def manifest() -> dict:
    return json.loads((DATA / "manifest.json").read_text())


def documents() -> dict[str, dict]:
    return {doc["id"]: doc for doc in manifest()["documents"]}


def merge_evidence(store: dict[str, dict], items: list[dict]):
    """Retain all retrieved passages from the same source instead of keeping only the last."""
    for item in items:
        previous = store.get(item["id"])
        incoming = item.get("content", "")
        if previous and previous.get("content"):
            existing = previous["content"]
            if incoming in existing:
                continue
            if existing not in incoming:
                incoming = existing + "\n\n" + incoming
        store[item["id"]] = {**item, "content": incoming}


def normalize_model(model: str) -> str:
    return re.sub(r"[\s_-]", "", model).upper()


@contextmanager
def connection():
    db = DATA / "products.sqlite3"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def query_products(filters: ProductFilter) -> dict:
    clauses, params = ["site_scope = ?"], [filters.site_scope]
    if filters.model is not None:
        clauses.append("model = ?")
        params.append(normalize_model(filters.model))
    for field, operator, value in [
        ("concurrent_clients", ">=", filters.min_clients),
        ("max_power_w", "<=", filters.max_power_w),
        ("wifi7", "=", filters.wifi7),
        ("mesh", "=", filters.mesh),
        ("category", "=", filters.category),
    ]:
        if value is not None:
            clauses.append(f"{field} {operator} ?")
            params.append(value)
    sql = "SELECT * FROM products WHERE " + " AND ".join(clauses) + " ORDER BY model"
    with connection() as conn:
        rows = [dict(row) for row in conn.execute(sql, params)]
    for row in rows:
        row["wifi7"] = bool(row["wifi7"])
        row["mesh"] = bool(row["mesh"])
    known = documents()
    evidence = [
        {
            **known[row["source_id"]],
            "content": json.dumps(row, ensure_ascii=False),
        }
        for row in rows
    ]
    return {
        "products": rows,
        "evidence": evidence,
        "coverage": "The fictional catalog contains US and EN specifications.",
        "interpretation": "Rated client counts and power values are fictional sample specifications.",
    }


def lookup_product_documents(model: str, doc_type: str = "installation") -> dict:
    model = normalize_model(model)
    matches = [
        doc
        for doc in documents().values()
        if normalize_model(doc["product_model"]) == model and doc["doc_type"] == doc_type
    ]
    return {
        "documents": matches,
        "scope_note": "Associations cover the installation guides included in the sample.",
    }


def read_document(document_id: str) -> dict:
    doc = documents().get(document_id)
    if doc is None:
        raise ValueError(f"Unknown captured document: {document_id}")
    content = (DATA / "documents" / doc["file"]).read_text()
    return {"evidence": [{**doc, "content": content}]}


def citation_url(doc: dict) -> str:
    url = doc["source_url"]
    if doc.get("page_number"):
        url = url.split("#", 1)[0] + f"#page={doc['page_number']}"
    return url
