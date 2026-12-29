"""Resource names and ownership checks shared by setup and cleanup commands."""

from __future__ import annotations

import json
import re
import uuid

from .config import DATA

PROJECT = "bedrock-rag-sample"


def new_state(account: str, region: str, prefix: str) -> dict:
    """Generate a resource mapping for one deployment, without calling AWS."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,18}[a-z0-9]", prefix):
        raise ValueError("Resource prefix must be 3–20 lowercase letters, digits or hyphens.")
    deployment_id = uuid.uuid4().hex[:8]
    name = f"{prefix}-{deployment_id}"
    bucket = f"{prefix}-{account}-{region}-{deployment_id}"
    if len(bucket) > 63:
        raise ValueError(
            "Generated S3 bucket name exceeds 63 characters; shorten the resource prefix."
        )
    return {
        "project": PROJECT,
        "deployment_id": deployment_id,
        "account": account,
        "region": region,
        "resource_prefix": prefix,
        "bucket": bucket,
        "role_name": f"{name}-kb",
        "knowledge_base_name": name,
        "ready": False,
    }


def save_state(state: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "cloud.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
    temporary.replace(path)


def load_state(account: str, region: str) -> dict:
    """Reject resource mappings from another deployment format, account or region."""
    state = json.loads((DATA / "cloud.json").read_text(encoding="utf-8"))
    if state.get("project") != PROJECT or not state.get("deployment_id"):
        raise ValueError("cloud.json does not contain a sample deployment resource mapping.")
    if state.get("account") != account or state.get("region") != region:
        raise ValueError("cloud.json belongs to a different AWS account or region.")
    if state.get("deleted"):
        raise ValueError(
            "This deployment was deleted. Archive cloud.json before creating a new deployment."
        )
    return state


def resource_tags(state: dict) -> dict[str, str]:
    return {"project": PROJECT, "deployment_id": state["deployment_id"]}


def assert_owned(tags: list[dict] | dict, state: dict, resource: str) -> None:
    """Check both project and deployment tags before reusing or deleting a resource."""
    values = {tag["Key"]: tag["Value"] for tag in tags} if isinstance(tags, list) else tags
    if any(values.get(key) != value for key, value in resource_tags(state).items()):
        raise RuntimeError(f"{resource} does not belong to this deployment.")
