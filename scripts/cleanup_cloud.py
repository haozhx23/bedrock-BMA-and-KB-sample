"""Preview or delete the resources recorded for one deployment."""

from __future__ import annotations

import argparse
import json
import time

import boto3
from botocore.exceptions import ClientError

from bedrock_sample.config import DATA
from bedrock_sample.deployment import assert_owned, load_state, save_state


def wait_deleted(getter, missing, resource: str) -> None:
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            getter()
        except missing:
            return
        time.sleep(5)
    raise TimeoutError(f"{resource} deletion did not complete in 600 seconds.")


def main(apply: bool = False) -> None:
    raw_state = json.loads((DATA / "cloud.json").read_text(encoding="utf-8"))
    region = raw_state["region"]
    account = boto3.client("sts", region_name=region).get_caller_identity()["Account"]
    state = load_state(account, region)
    bedrock = boto3.client("bedrock-agent", region_name=region)
    s3 = boto3.client("s3", region_name=region)
    iam = boto3.client("iam")
    bucket = state["bucket"]

    # Validate every existing resource before deleting any of them.
    bucket_exists = True
    try:
        assert_owned(s3.get_bucket_tagging(Bucket=bucket)["TagSet"], state, "S3 bucket")
    except ClientError as error:
        if error.response["Error"]["Code"] != "NoSuchBucket":
            raise
        bucket_exists = False
    kb_exists = False
    if state.get("knowledge_base_id"):
        try:
            kb = bedrock.get_knowledge_base(knowledgeBaseId=state["knowledge_base_id"])[
                "knowledgeBase"
            ]
            assert_owned(
                bedrock.list_tags_for_resource(resourceArn=kb["knowledgeBaseArn"])["tags"],
                state,
                "Knowledge base",
            )
            kb_exists = True
        except bedrock.exceptions.ResourceNotFoundException:
            pass
    agent_path = DATA / "managed-agent.json"
    role_names = [state["role_name"]]
    if agent_path.exists():
        agent = json.loads(agent_path.read_text(encoding="utf-8"))
        if agent.get("deployment_id") != state["deployment_id"]:
            raise RuntimeError("managed-agent.json belongs to a different deployment.")
        role_names.append(agent["role_name"])
    existing_roles = []
    for name in role_names:
        try:
            assert_owned(iam.list_role_tags(RoleName=name)["Tags"], state, f"IAM role {name}")
            existing_roles.append(name)
        except iam.exceptions.NoSuchEntityException:
            pass

    print(
        json.dumps(
            {
                "deployment_id": state["deployment_id"],
                "bucket": bucket if bucket_exists else None,
                "knowledge_base_id": state.get("knowledge_base_id") if kb_exists else None,
                "roles": existing_roles,
                "apply": apply,
            },
            indent=2,
        )
    )
    if not apply:
        print("Preview only. Run with --apply to delete the listed resources.")
        return

    state["ready"] = False
    save_state(state)
    if kb_exists:
        kb_id = state["knowledge_base_id"]
        if state.get("data_source_id"):
            ds_id = state["data_source_id"]
            try:
                bedrock.delete_data_source(knowledgeBaseId=kb_id, dataSourceId=ds_id)
            except bedrock.exceptions.ResourceNotFoundException:
                pass
            wait_deleted(
                lambda: bedrock.get_data_source(knowledgeBaseId=kb_id, dataSourceId=ds_id),
                bedrock.exceptions.ResourceNotFoundException,
                "Data source",
            )
        bedrock.delete_knowledge_base(knowledgeBaseId=kb_id)
        wait_deleted(
            lambda: bedrock.get_knowledge_base(knowledgeBaseId=kb_id),
            bedrock.exceptions.ResourceNotFoundException,
            "Knowledge base",
        )
    if bucket_exists:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            objects = [{"Key": item["Key"]} for item in page.get("Contents", [])]
            if objects:
                deleted = s3.delete_objects(Bucket=bucket, Delete={"Objects": objects})
                if deleted.get("Errors"):
                    raise RuntimeError(f"S3 object deletion failed: {deleted['Errors']}")
        s3.delete_bucket(Bucket=bucket)
    for name in existing_roles:
        # Delete only the inline policies created by the deployment scripts.
        policy = "demo-source-read" if name == state["role_name"] else "demo-model-inference"
        try:
            iam.delete_role_policy(RoleName=name, PolicyName=policy)
        except iam.exceptions.NoSuchEntityException:
            pass
        iam.delete_role(RoleName=name)
    if agent_path.exists():
        agent_path.unlink()
    state["deleted"] = True
    save_state(state)
    print("Deleted the listed resources. Local documentation is retained.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="Delete the resources after ownership checks"
    )
    main(apply=parser.parse_args().apply)
