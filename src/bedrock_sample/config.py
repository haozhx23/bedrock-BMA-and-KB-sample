"""Resolve paths and runtime settings from the project directory."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
load_dotenv(ROOT / ".env", override=False)
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
ThinkingEffort = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class Settings:
    region: str
    knowledge_base_id: str
    cloud_ready: bool
    single_model_id: str = "openai.gpt-5.6-terra"
    managed_agent_role_arn: str = ""

    @classmethod
    def load(cls) -> "Settings":
        path = DATA / "cloud.json"
        cloud = json.loads(path.read_text()) if path.exists() else {}
        agent_path = DATA / "managed-agent.json"
        managed = json.loads(agent_path.read_text()) if agent_path.exists() else {}
        return cls(
            region=os.getenv("AWS_REGION") or cloud.get("region") or "us-east-1",
            knowledge_base_id=cloud.get("knowledge_base_id", ""),
            cloud_ready=bool(cloud.get("ready") and not cloud.get("deleted")),
            single_model_id=os.getenv("DEMO_SINGLE_MODEL_ID") or "openai.gpt-5.6-terra",
            managed_agent_role_arn=os.getenv("DEMO_BMA_ROLE_ARN") or managed.get("role_arn", ""),
        )
