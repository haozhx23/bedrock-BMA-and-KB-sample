"""Read-only views of the real managed KB, its uploaded documents, and retrieval chunks."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

import boto3
import httpx

from .config import DATA, Settings
from .data import documents


def resources():
    settings = Settings.load()
    state = json.loads((DATA / "cloud.json").read_text())
    if settings.knowledge_base_id != state["knowledge_base_id"]:
        raise ValueError("KB explorer requires the deployment resource mapping in cloud.json")
    if not settings.cloud_ready:
        raise RuntimeError("Managed KB is not ready")
    return settings, state


def overview() -> dict:
    settings, state = resources()
    client = boto3.client("bedrock-agent", region_name=settings.region)
    kb = client.get_knowledge_base(knowledgeBaseId=settings.knowledge_base_id)["knowledgeBase"]
    ds = client.get_data_source(
        knowledgeBaseId=settings.knowledge_base_id,
        dataSourceId=state["data_source_id"],
    )["dataSource"]
    inventory = []
    token = None
    while True:
        params = {
            "knowledgeBaseId": settings.knowledge_base_id,
            "dataSourceId": state["data_source_id"],
            "maxResults": 100,
        }
        if token:
            params["nextToken"] = token
        response = client.list_knowledge_base_documents(**params)
        inventory.extend(response.get("documentDetails", []))
        token = response.get("nextToken")
        if not token:
            break
    known = {doc["file"]: doc for doc in documents().values()}
    entries = []
    for item in inventory:
        uri = item.get("identifier", {}).get("s3", {}).get("uri", "")
        doc = known.get(uri.rsplit("/", 1)[-1])
        entries.append(
            {
                "id": doc["id"] if doc else uri,
                "title": doc["title"] if doc else uri.rsplit("/", 1)[-1],
                "doc_type": doc["doc_type"] if doc else "unknown",
                "site_scope": doc["site_scope"] if doc else "unknown",
                "product_model": doc["product_model"] if doc else "",
                "page_number": doc.get("page_number") if doc else None,
                "status": item["status"],
                "updated_at": item.get("updatedAt"),
                "document_uri": uri,
                "inspectable": doc is not None,
            }
        )
    entries.sort(key=lambda doc: (doc["site_scope"] != "US", doc["doc_type"], doc["title"]))
    job = None
    if state.get("ingestion_job_id"):
        job = client.get_ingestion_job(
            knowledgeBaseId=settings.knowledge_base_id,
            dataSourceId=state["data_source_id"],
            ingestionJobId=state["ingestion_job_id"],
        )["ingestionJob"]
    config = kb["knowledgeBaseConfiguration"]
    return {
        "knowledge_base_id": settings.knowledge_base_id,
        "region": settings.region,
        "status": kb["status"],
        "type": config["type"],
        "embedding": config["managedKnowledgeBaseConfiguration"]["embeddingModelType"],
        "parsing": ds.get("vectorIngestionConfiguration", {})
        .get("parsingConfiguration", {})
        .get("parsingStrategy"),
        "chunking": ds.get("vectorIngestionConfiguration", {}).get("chunkingConfiguration")
        or "SERVICE_DEFAULT",
        "data_source_id": state["data_source_id"],
        "data_source_status": ds["status"],
        "document_count": len(entries),
        "indexed_count": sum(doc["status"] == "INDEXED" for doc in entries),
        "default_scope_count": sum(doc["site_scope"] in {"US", "GLOBAL"} for doc in entries),
        "type_counts": dict(Counter(doc["doc_type"] for doc in entries)),
        "documents": entries,
        "last_ingestion": {
            "status": job["status"],
            "statistics": job.get("statistics", {}),
            "started_at": job.get("startedAt"),
            "updated_at": job.get("updatedAt"),
        }
        if job
        else None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "visibility": (
            "Document inventory and state are live AWS API results. Friendly document labels "
            "come from the ingestion manifest. Document units are not chunk counts. "
            "Embedding vector values and the internal storage layout are not exposed by this view."
        ),
    }


def inspect_document(document_id: str) -> dict:
    doc = documents().get(document_id)
    if doc is None:
        raise ValueError("Unknown demo document")
    settings, state = resources()
    key = "documents/" + doc["file"]
    s3 = boto3.client("s3", region_name=settings.region)
    raw = s3.get_object(Bucket=state["bucket"], Key=key)["Body"].read().decode("utf-8")
    sidecar = json.loads(
        s3.get_object(Bucket=state["bucket"], Key=key + ".metadata.json")["Body"].read()
    )
    values = []
    value_keys = {
        "STRING": "stringValue",
        "NUMBER": "numberValue",
        "BOOLEAN": "booleanValue",
        "STRING_LIST": "stringListValue",
    }
    for name, attr in sidecar["metadataAttributes"].items():
        value = attr["value"]
        values.append(
            {"key": name, "type": value["type"], "value": value[value_keys[value["type"]]]}
        )
    content = boto3.client(
        "bedrock-agent-runtime", region_name=settings.region
    ).get_document_content(
        knowledgeBaseId=settings.knowledge_base_id,
        dataSourceId=state["data_source_id"],
        documentId=f"s3://{state['bucket']}/{key}",
    )
    # The short-lived signed URL stays on the server, not in browser payloads or logs.
    with httpx.Client(timeout=30) as client:
        response = client.get(content["presignedUrl"])
        if response.status_code != 200:
            raise RuntimeError(f"Managed document download failed with HTTP {response.status_code}")
        managed_text = response.text
    return {
        "id": document_id,
        "title": doc["title"],
        "source_url": doc["source_url"],
        "original_page": doc["page_number"],
        "raw_content": raw,
        "metadata_fields": values,
        "metadata_sidecar": sidecar,
        "managed_content": managed_text,
        "managed_content_length": content["documentContentLength"],
        "managed_mime_type": content["mimeType"],
        "provenance": {
            "raw_content": "S3 GetObject / uploaded Markdown",
            "metadata_fields": "S3 GetObject / actual .metadata.json",
            "managed_content": "Bedrock GetDocumentContent",
        },
    }


def retrieve_chunks(query: str) -> dict:
    settings, _state = resources()
    response = boto3.client("bedrock-agent-runtime", region_name=settings.region).retrieve(
        knowledgeBaseId=settings.knowledge_base_id,
        retrievalQuery={"text": query},
        retrievalConfiguration={
            "managedSearchConfiguration": {
                "numberOfResults": 5,
                "filter": {
                    "orAll": [
                        {"equals": {"key": "site_scope", "value": "US"}},
                        {"equals": {"key": "site_scope", "value": "GLOBAL"}},
                    ]
                },
            }
        },
    )
    return {
        "query": query,
        "site_scope": "US + GLOBAL",
        "results": response.get("retrievalResults", []),
        "provenance": "Bedrock Retrieve / live unmerged chunks",
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
