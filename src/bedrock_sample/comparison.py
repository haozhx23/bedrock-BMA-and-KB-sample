"""Three agent implementations × two models, sharing read-only MCP and business instructions."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import anyio
from fastmcp.client.transports import StdioTransport
from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox
from pydantic_ai import Agent, ModelRetry, RunContext, UsageLimits
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.models.bedrock_mantle import BedrockMantleResponsesModel
from pydantic_ai.providers.bedrock_mantle import BedrockMantleProvider

from . import data
from .agent import INSTRUCTIONS, Answer, Dependencies, format_result, verify_citations
from .config import DATA, Settings, ThinkingEffort
from .managed_agent import run_managed

TIMEOUT_SECONDS = 180
MAX_TOOL_CALLS = 18
DATA_TOOLS = {"query_products", "search_knowledge", "lookup_product_documents", "read_document"}
Emit = Callable[[dict], Awaitable[None]]


@dataclass(frozen=True)
class Variant:
    id: str
    sdk: str
    model_name: str
    model_id: str


def variants() -> list[Variant]:
    models = []
    for key, default_name, default_id in [
        ("luna", "GPT-5.6 Luna", "openai.gpt-5.6-luna"),
        ("terra", "GPT-5.6 Terra", "openai.gpt-5.6-terra"),
    ]:
        model_id = os.getenv(f"DEMO_{key.upper()}_MODEL_ID") or default_id
        model_name = os.getenv(f"DEMO_{key.upper()}_MODEL_NAME") or (
            default_name if model_id == default_id else model_id
        )
        models.append((key, model_name, model_id))
    return [
        Variant(f"{sdk}-{key}", sdk, name, model)
        for sdk in ["pydantic", "codex", "bma"]
        for key, name, model in models
    ]


def decode_tool_result(value) -> dict:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", by_alias=True)
    if isinstance(value, dict):
        if any(key in value for key in ["evidence", "products", "documents"]):
            return value
        for key in ["structuredContent", "structured_content", "data"]:
            if isinstance(value.get(key), dict):
                return decode_tool_result(value[key])
        if "content" in value:
            return decode_tool_result(value["content"])
    if isinstance(value, list):
        for item in value:
            if hasattr(item, "model_dump"):
                item = item.model_dump(mode="json", by_alias=True)
            if isinstance(item, dict) and item.get("type") == "text":
                return decode_tool_result(item["text"])
    if isinstance(value, str):
        return decode_tool_result(json.loads(value))
    raise ValueError("Tool returned no structured product/document evidence")


class TraceRecorder:
    def __init__(self, emit: Emit):
        self.emit = emit
        self.started = time.monotonic()
        self.calls: dict[str, dict] = {}
        self.evidence: dict[str, dict] = {}

    async def start(self, call_id: str, tool: str, arguments: dict):
        if call_id in self.calls:
            return
        if len(self.calls) >= MAX_TOOL_CALLS:
            raise RuntimeError("Run stopped after hitting the tool-call limit.")
        self.calls[call_id] = {
            "id": call_id,
            "tool": tool,
            "arguments": arguments,
            "status": "running",
            "started_ms": round((time.monotonic() - self.started) * 1000),
        }
        await self.emit({"event": "trace", "call": self.calls[call_id].copy()})

    async def finish(self, call_id: str, value: dict | None = None, error: str | None = None):
        call = self.calls[call_id]
        call["duration_ms"] = round((time.monotonic() - self.started) * 1000) - call["started_ms"]
        call["status"] = "error" if error else "success"
        if error:
            call["error"] = error[:2000]
        else:
            value = value or {}
            data.merge_evidence(self.evidence, value.get("evidence", []))
            call.update(
                {
                    "evidence_count": len(value.get("evidence", [])),
                    "evidence_ids": [item["id"] for item in value.get("evidence", [])],
                    "product_count": len(value.get("products", [])),
                    "document_count": len(value.get("documents", [])),
                    "result_preview": json.dumps(value, ensure_ascii=False)[:2500],
                }
            )
        await self.emit({"event": "trace", "call": call.copy()})

    def result(self, answer: Answer, usage: dict, model: str, lane_id: str) -> dict:
        if not any(call["tool"] in DATA_TOOLS for call in self.calls.values()):
            raise ValueError("The run returned no tool calls. No grounded answer was produced.")
        return format_result(
            answer,
            self.evidence,
            list(self.calls.values()),
            usage,
            time.monotonic() - self.started,
            model,
            citation_prefix="" if lane_id == "single" else lane_id + "-",
        )


async def run_pydantic(
    variant: Variant,
    question: str,
    scope: str,
    trace: TraceRecorder,
    thinking_effort: ThinkingEffort = "low",
    instructions: str = INSTRUCTIONS,
) -> dict:
    async def process(ctx, call_tool, name, arguments):
        call_id = ctx.tool_call_id or f"pydantic-{len(trace.calls) + 1}"
        await trace.start(call_id, name, arguments)
        try:
            raw = await call_tool(name, arguments)
            value = decode_tool_result(raw)
            ctx.deps.capture(value)
            await trace.finish(call_id, value)
            return raw
        except Exception as error:
            await trace.finish(call_id, error=f"{type(error).__name__}: {error}")
            raise

    toolset = MCPToolset(
        StdioTransport(
            command=sys.executable, args=["-m", "bedrock_sample.mcp_server"], keep_alive=False
        ),
        process_tool_call=process,
    )
    model = BedrockMantleResponsesModel(
        variant.model_id,
        provider=BedrockMantleProvider(region_name=Settings.load().region),
    )
    agent = Agent(
        model,
        deps_type=Dependencies,
        output_type=Answer,
        instructions=instructions,
        toolsets=[toolset],
        model_settings={"openai_reasoning_effort": thinking_effort, "openai_text_verbosity": "low"},
    )

    @agent.output_validator
    def validate(ctx: RunContext[Dependencies], answer: Answer):
        try:
            verify_citations(answer, trace.evidence)
        except ValueError as error:
            raise ModelRetry(str(error)) from error
        return answer

    async with agent:
        result = await agent.run(
            f"Session scope: {scope}\nQuestion: {question}",
            deps=Dependencies(scope),
            usage_limits=UsageLimits(request_limit=12, tool_calls_limit=MAX_TOOL_CALLS),
        )
    usage = result.usage
    result_data = trace.result(
        result.output,
        {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "requests": usage.requests,
        },
        variant.model_id,
        variant.id,
    )
    return {**result_data, "thinking_effort": thinking_effort, "sdk": "Pydantic AI"}


def codex_configuration(home: Path, work: Path, region: str) -> CodexConfig:
    return CodexConfig(
        cwd=str(work),
        env={**os.environ, "CODEX_HOME": str(home)},
        config_overrides=(
            'model_provider="amazon-bedrock"',
            f"model_providers.amazon-bedrock.aws.region={json.dumps(region)}",
            "features.shell_tool=false",
            "agents.enabled=false",
            'web_search="disabled"',
            "features.plugins=false",
            "features.remote_plugin=false",
            f"mcp_servers.catalog.command={json.dumps(sys.executable)}",
            'mcp_servers.catalog.args=["-m","bedrock_sample.mcp_server"]',
            "mcp_servers.catalog.startup_timeout_sec=30",
            "mcp_servers.catalog.required=true",
            "mcp_servers.catalog.tool_timeout_sec=60",
            'model_verbosity="low"',
        ),
    )


async def run_codex(
    variant: Variant,
    question: str,
    scope: str,
    trace: TraceRecorder,
    thinking_effort: ThinkingEffort = "low",
    instructions: str = INSTRUCTIONS,
) -> dict:
    runs = DATA / "codex-runs"
    runs.mkdir(exist_ok=True)
    # Separate homes avoid SQLite startup races and preserve the user's own Codex config.
    with tempfile.TemporaryDirectory(
        prefix=variant.id + "-", dir=runs, ignore_cleanup_errors=True
    ) as directory:
        home, work = Path(directory) / "home", Path(directory) / "work"
        home.mkdir()
        work.mkdir()
        config = codex_configuration(home, work, Settings.load().region)
        final_response, usage, completed = None, None, False
        async with AsyncCodex(config) as client:
            thread = await client.thread_start(
                model=variant.model_id,
                model_provider="amazon-bedrock",
                sandbox=Sandbox.read_only,
                approval_mode=ApprovalMode.deny_all,
                base_instructions=instructions,
                ephemeral=True,
            )
            handle = await thread.turn(
                f"Session scope: {scope}\nQuestion: {question}",
                effort=thinking_effort,
                output_schema=Answer.model_json_schema(),
            )
            # Observe the official SDK stream; planning and tool execution remain in Codex.
            async for notification in handle.stream():
                payload = notification.payload
                if notification.method in {"item/started", "item/completed"}:
                    item = payload.item.model_dump(mode="json", by_alias=True)
                    if item.get("type") == "mcpToolCall":
                        call_id = item["id"]
                        await trace.start(call_id, item["tool"], item.get("arguments", {}))
                        if notification.method == "item/completed":
                            raw_result = item.get("result") or {}
                            if (
                                item.get("error")
                                or item.get("status") == "failed"
                                or raw_result.get("isError")
                            ):
                                await trace.finish(
                                    call_id,
                                    error=json.dumps(
                                        item.get("error") or raw_result, ensure_ascii=False
                                    ),
                                )
                            else:
                                if item["tool"] in DATA_TOOLS:
                                    value = decode_tool_result(raw_result)
                                else:
                                    value = {"sdk_result": raw_result}
                                await trace.finish(call_id, value)
                    elif (
                        item.get("type") == "agentMessage"
                        and notification.method == "item/completed"
                    ):
                        if item.get("phase") != "commentary":
                            final_response = item.get("text")
                elif notification.method == "thread/tokenUsage/updated":
                    total = payload.token_usage.total
                    usage = {
                        "input_tokens": total.input_tokens,
                        "output_tokens": total.output_tokens,
                        "cache_read_tokens": total.cached_input_tokens,
                        "reasoning_tokens": total.reasoning_output_tokens,
                        "requests": None,
                    }
                elif notification.method == "turn/completed":
                    if str(payload.turn.status.value) != "completed":
                        raise RuntimeError(f"Codex turn failed: {payload.turn.error}")
                    completed = True
        if not completed or not final_response or usage is None:
            raise RuntimeError("Codex SDK did not return a completed answer and token usage")
        answer = Answer.model_validate_json(final_response)
        result = trace.result(answer, usage, variant.model_id, variant.id)
        return {**result, "thinking_effort": thinking_effort, "sdk": "Codex SDK"}


async def answer_single(
    question: str,
    scope: str,
    thinking_effort: ThinkingEffort = "low",
    instructions: str = INSTRUCTIONS,
) -> dict:
    async def emit(_event: dict):
        pass

    variant = Variant("single", "codex", "GPT-6.1 Sol", Settings.load().single_model_id)
    result = await run_codex(
        variant, question, scope, TraceRecorder(emit), thinking_effort, instructions
    )
    return {**result, "instructions": instructions}


async def stream_comparison(
    question: str,
    scope: str,
    thinking_effort: ThinkingEffort = "low",
    instructions: str = INSTRUCTIONS,
):
    queue: asyncio.Queue[dict] = asyncio.Queue()
    matrix = variants()

    async def lane(variant: Variant):
        async def emit(event: dict):
            await queue.put({**event, "lane": variant.id})

        trace = TraceRecorder(emit)
        await emit({"event": "lane_started", "variant": asdict(variant)})
        try:
            runner = {"pydantic": run_pydantic, "codex": run_codex, "bma": run_managed}[variant.sdk]
            result = await asyncio.wait_for(
                runner(variant, question, scope, trace, thinking_effort, instructions),
                TIMEOUT_SECONDS,
            )
            await emit({"event": "lane_completed", "result": result})
        except Exception as error:
            await emit(
                {
                    "event": "lane_failed",
                    "error": f"{type(error).__name__}: {error}"[:2500],
                    "trace": list(trace.calls.values()),
                    "latency_seconds": round(time.monotonic() - trace.started, 2),
                }
            )

    tasks = [asyncio.create_task(lane(variant)) for variant in matrix]
    try:
        yield {
            "event": "comparison_started",
            "variants": [asdict(v) for v in matrix],
            "endpoint": f"Bedrock Mantle · Responses / Managed Agents · {Settings.load().region}",
            "thinking_effort": thinking_effort,
            "instructions": instructions,
            "timeout_seconds": TIMEOUT_SECONDS,
        }
        finished = 0
        while finished < len(tasks):
            try:
                event = await asyncio.wait_for(queue.get(), timeout=10)
            except TimeoutError:
                yield {"event": "heartbeat"}
                continue
            yield event
            if event["event"] in {"lane_completed", "lane_failed"}:
                finished += 1
        yield {"event": "comparison_completed"}
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        # ASGI disconnects cancel the surrounding AnyIO scope. Let each lane finish cleanup.
        with anyio.CancelScope(shield=True):
            await asyncio.gather(*tasks, return_exceptions=True)
