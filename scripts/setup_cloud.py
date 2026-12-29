"""Create a deployment, upload source documents, and synchronize the managed knowledge base."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time

import boto3
from botocore.exceptions import ClientError

from bedrock_sample.config import DATA, Settings
from bedrock_sample.deployment import assert_owned, load_state, new_state, resource_tags, save_state


def upload_if_changed(s3, bucket: str, key: str, body: bytes, content_type: str) -> bool:
    """Use the actual S3 entity tag to avoid rewriting unchanged sample objects."""
    checksum = hashlib.md5(body, usedforsecurity=False).hexdigest()
    try:
        existing = s3.head_object(Bucket=bucket, Key=key)
        if existing["ETag"].strip('"') == checksum:
            return False
    except ClientError as error:
        if error.response["Error"]["Code"] not in {"404", "NoSuchKey", "NotFound"}:
            raise
    s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType=content_type)
    return True


def wait_until(getter, key: str, expected: set[str], timeout: int = 600):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = getter()
        status = result[key]
        print(f"Status: {status}", flush=True)
        if status in expected:
            return result
        if status in {"FAILED", "CREATE_FAILED", "DELETE_UNSUCCESSFUL"}:
            raise RuntimeError(json.dumps(result, default=str))
        time.sleep(5)
    raise TimeoutError(f"Resource did not reach {expected} in {timeout}s")


def setup(region: str):
    manifest = json.loads((DATA / "manifest.json").read_text())
    # Validate the complete upload set before creating or modifying cloud resources.
    for doc in manifest["documents"]:
        for directory, name in [("documents", doc["file"]), ("raw", doc["original_file"])]:
            if not (DATA / directory / name).is_file():
                raise FileNotFoundError(
                    f"Missing {directory}/{name}; run scripts/seed_samples.py first."
                )
    account = boto3.client("sts", region_name=region).get_caller_identity()["Account"]
    path = DATA / "cloud.json"
    state = (
        load_state(account, region)
        if path.exists()
        else new_state(account, region, os.getenv("DEMO_RESOURCE_PREFIX") or "bedrock-rag-sample")
    )
    save_state(state)
    s3 = boto3.client("s3", region_name=region)
    iam = boto3.client("iam")
    bedrock = boto3.client("bedrock-agent", region_name=region)
    tags = resource_tags(state)
    bucket = state["bucket"]
    try:
        s3.head_bucket(Bucket=bucket)
        assert_owned(s3.get_bucket_tagging(Bucket=bucket)["TagSet"], state, "S3 bucket")
    except ClientError as error:
        if error.response["Error"]["Code"] not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        params = {"Bucket": bucket}
        if region != "us-east-1":
            params["CreateBucketConfiguration"] = {"LocationConstraint": region}
        s3.create_bucket(**params)
        s3.put_bucket_tagging(
            Bucket=bucket,
            Tagging={"TagSet": [{"Key": key, "Value": value} for key, value in tags.items()]},
        )
    try:
        existing_role = iam.get_role(RoleName=state["role_name"])["Role"]
        assert_owned(
            iam.list_role_tags(RoleName=state["role_name"])["Tags"], state, "KB service role"
        )
    except iam.exceptions.NoSuchEntityException:
        existing_role = None
    if state.get("knowledge_base_id"):
        kb = bedrock.get_knowledge_base(knowledgeBaseId=state["knowledge_base_id"])["knowledgeBase"]
        assert_owned(
            bedrock.list_tags_for_resource(resourceArn=kb["knowledgeBaseArn"])["tags"],
            state,
            "Knowledge base",
        )
    # If synchronization fails later, runtime requests must not use a partially updated index.
    was_ready = state.get("ready", False)
    state["ready"] = False
    save_state(state)
    s3.put_public_access_block(
        Bucket=bucket,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )

    expected_keys = set()
    changed_objects = 0
    removed_objects = 0
    for doc in manifest["documents"]:
        key = f"documents/{doc['file']}"
        expected_keys.update({key, key + ".metadata.json"})
        changed_objects += upload_if_changed(
            s3,
            bucket,
            key,
            (DATA / "documents" / doc["file"]).read_bytes(),
            "text/markdown",
        )
        attributes = {
            key: {"value": {"type": "STRING", "stringValue": str(doc[key])}}
            for key in ["source_url", "doc_type", "site_scope", "product_model", "version"]
            if doc.get(key)
        }
        attributes["document_id"] = {"value": {"type": "STRING", "stringValue": doc["id"]}}
        if doc["page_number"] is not None:
            attributes["page_number"] = {
                "value": {"type": "NUMBER", "numberValue": doc["page_number"]}
            }
        changed_objects += upload_if_changed(
            s3,
            bucket,
            key + ".metadata.json",
            json.dumps({"metadataAttributes": attributes}).encode(),
            "application/json",
        )
    # Original sample files stay outside the ingestion prefix.
    for filename in sorted({doc["original_file"] for doc in manifest["documents"]}):
        upload_if_changed(
            s3,
            bucket,
            f"raw/{filename}",
            (DATA / "raw" / filename).read_bytes(),
            "text/markdown",
        )
    # Remove only obsolete objects in this demo's ingestion prefix.
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="documents/"):
        obsolete = [
            {"Key": item["Key"]}
            for item in page.get("Contents", [])
            if item["Key"] not in expected_keys
        ]
        if obsolete:
            result = s3.delete_objects(Bucket=bucket, Delete={"Objects": obsolete})
            if result.get("Errors"):
                raise RuntimeError(f"S3 object deletion failed: {result['Errors']}")
            removed_objects += len(obsolete)

    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "bedrock.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {
                        "aws:SourceArn": f"arn:aws:bedrock:{region}:{account}:knowledge-base/*"
                    },
                },
            }
        ],
    }
    if existing_role:
        role = existing_role
    else:
        role = iam.create_role(
            RoleName=state["role_name"],
            AssumeRolePolicyDocument=json.dumps(trust),
            Tags=[{"Key": k, "Value": v} for k, v in tags.items()],
        )["Role"]
    state["role_arn"] = role["Arn"]
    iam.put_role_policy(
        RoleName=state["role_name"],
        PolicyName="demo-source-read",
        PolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": f"arn:aws:s3:::{bucket}",
                    },
                    {
                        "Effect": "Allow",
                        "Action": ["s3:GetObject"],
                        "Resource": f"arn:aws:s3:::{bucket}/*",
                    },
                ],
            }
        ),
    )
    save_state(state)
    if not state.get("knowledge_base_id"):
        for attempt in range(6):
            try:
                result = bedrock.create_knowledge_base(
                    name=state["knowledge_base_name"],
                    roleArn=state["role_arn"],
                    tags=tags,
                    knowledgeBaseConfiguration={
                        "type": "MANAGED",
                        "managedKnowledgeBaseConfiguration": {"embeddingModelType": "MANAGED"},
                    },
                )
                break
            except bedrock.exceptions.ValidationException as error:
                if "assume" not in str(error).lower() or attempt == 5:
                    raise
                print("Waiting for new IAM role propagation.", flush=True)
                time.sleep(5)
        state["knowledge_base_id"] = result["knowledgeBase"]["knowledgeBaseId"]
        save_state(state)
    kb = state["knowledge_base_id"]
    wait_until(
        lambda: bedrock.get_knowledge_base(knowledgeBaseId=kb)["knowledgeBase"],
        "status",
        {"ACTIVE"},
    )
    if not state.get("data_source_id"):
        result = bedrock.create_data_source(
            knowledgeBaseId=kb,
            name="sample-documents",
            dataDeletionPolicy="DELETE",
            dataSourceConfiguration={
                "type": "MANAGED_KNOWLEDGE_BASE_CONNECTOR",
                "managedKnowledgeBaseConnectorConfiguration": {
                    "connectorParameters": {
                        "type": "S3",
                        "version": "1",
                        "connectionConfiguration": {
                            "bucketName": bucket,
                            "bucketOwnerAccountId": account,
                        },
                        "filterConfiguration": {"inclusionPrefixes": ["documents/"]},
                    },
                },
            },
            vectorIngestionConfiguration={
                "parsingConfiguration": {"parsingStrategy": "SMART_PARSING"},
            },
        )
        state["data_source_id"] = result["dataSource"]["dataSourceId"]
        save_state(state)
    ds = state["data_source_id"]
    wait_until(
        lambda: bedrock.get_data_source(knowledgeBaseId=kb, dataSourceId=ds)["dataSource"],
        "status",
        {"AVAILABLE"},
    )
    state["last_upload"] = {
        "changed_index_objects": changed_objects,
        "removed_index_objects": removed_objects,
    }
    if not changed_objects and not removed_objects and was_ready:
        state["ready"] = True
        save_state(state)
        print("All indexed objects are unchanged; no ingestion job started.", flush=True)
        return
    result = bedrock.start_ingestion_job(knowledgeBaseId=kb, dataSourceId=ds)
    state["ready"] = False
    state["ingestion_job_id"] = result["ingestionJob"]["ingestionJobId"]
    save_state(state)
    ingestion = wait_until(
        lambda: bedrock.get_ingestion_job(
            knowledgeBaseId=kb, dataSourceId=ds, ingestionJobId=state["ingestion_job_id"]
        )["ingestionJob"],
        "status",
        {"COMPLETE"},
        timeout=900,
    )
    stats = ingestion.get("statistics", {})
    if stats.get("numberOfDocumentsFailed", 0):
        raise RuntimeError(f"Ingestion completed with failed documents: {stats}")
    state["ingestion_statistics"] = stats
    state["ready"] = True
    save_state(state)
    print(json.dumps(state, indent=2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--region", default=Settings.load().region)
    args = parser.parse_args()
    setup(args.region)
