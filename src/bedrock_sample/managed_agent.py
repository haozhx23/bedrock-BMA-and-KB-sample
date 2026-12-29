"""Adapt managed-agent sessions, service events and execution-environment cleanup."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlencode

import anyio
import boto3
import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from codex_cli_bin import bundled_codex_path

from .agent import BMA_OUTPUT_INSTRUCTIONS, INSTRUCTIONS, Answer
from .config import DATA, ROOT, Settings

logger = logging.getLogger(__name__)
SESSION_PATH = "/openai/v1/agents/sessions"


class ManagedStreamDisconnected(RuntimeError):
    pass


class ManagedAgentClient:
    def __init__(self, region: str):
        self.region = region
        self.endpoint = f"https://bedrock-mantle.{region}.api.aws"
        self.aws = boto3.Session(region_name=region)
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10))

    def signed_request(self, method: str, path: str, body=None, *, stream=False):
        credentials = self.aws.get_credentials()
        if credentials is None:
            raise RuntimeError("BMA could not find AWS credentials.")
        raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if raw is not None else {}
        if stream:
            headers["Accept"] = "text/event-stream"
        request = AWSRequest(method=method, url=self.endpoint + path, data=raw, headers=headers)
        SigV4Auth(credentials.get_frozen_credentials(), "bedrock-mantle", self.region).add_auth(
            request
        )
        return self.http.build_request(
            method, request.url, content=raw, headers=dict(request.headers)
        )

    async def request(self, method: str, path: str, body=None):
        request = await asyncio.to_thread(self.signed_request, method, path, body)
        response = await self.http.send(request)
        if not response.is_success:
            raise RuntimeError(f"BMA HTTP {response.status_code}: {response.text[:1500]}")
        return response.json() if response.content else {}

    async def events(self, path: str, ready: asyncio.Event):
        request = await asyncio.to_thread(self.signed_request, "GET", path, stream=True)
        response = await self.http.send(request, stream=True)
        try:
            if not response.is_success:
                await response.aread()
                raise RuntimeError(
                    f"BMA stream HTTP {response.status_code}: {response.text[:1500]}"
                )
            ready.set()
            lines = []
            async for line in response.aiter_lines():
                if not line:
                    if lines:
                        yield json.loads("\n".join(lines))
                        lines = []
                elif line.startswith("data:"):
                    lines.append(line[5:].lstrip())
        finally:
            await response.aclose()

    async def items(self, session_path: str):
        result, after = [], None
        while True:
            params = {"limit": 100, "order": "asc"}
            if after:
                params["after"] = after
            page = await self.request("GET", session_path + "/items?" + urlencode(params))
            result.extend(page["data"])
            if not page["has_more"]:
                return result
            after = page["last_id"]


async def capture_item(item: dict, trace):
    """Consume only actual MCP output; ignore reasoning and other service items."""
    from .comparison import DATA_TOOLS, decode_tool_result

    if item.get("type") != "mcp_call":
        return
    name, call_id = item["name"], item["id"]
    if name not in DATA_TOOLS or item["server_label"] != "catalog":
        raise ValueError(f"BMA returned an unauthorized tool: {name}")
    arguments = item["arguments"]
    if isinstance(arguments, str):
        arguments = json.loads(arguments)
    if not isinstance(arguments, dict):
        raise ValueError("BMA tool arguments must be a JSON object.")
    existing = trace.calls.get(call_id)
    if existing and existing["status"] != "running":
        return
    await trace.start(call_id, name, arguments)
    status = item["status"]
    if status == "completed":
        raw = item.get("output")
        if isinstance(raw, dict) and raw.get("isError"):
            await trace.finish(call_id, error=json.dumps(raw, ensure_ascii=False)[:2000])
        else:
            await trace.finish(call_id, decode_tool_result(raw))
    elif status in {"failed", "cancelled", "incomplete"}:
        await trace.finish(
            call_id,
            error=json.dumps(
                item.get("error") or item.get("output") or {"status": status}, ensure_ascii=False
            )[:2000],
        )


def final_answer(items: list[dict]) -> Answer:
    messages = [
        item
        for item in items
        if item.get("type") == "message"
        and item.get("role") == "assistant"
        and item.get("status") == "completed"
        and item.get("phase") != "commentary"
    ]
    if not messages:
        raise ValueError("BMA returned no completed final answer.")
    text = "".join(
        part["text"] for part in messages[-1]["content"] if part.get("type") == "output_text"
    )
    # Preview has no documented output-schema field. Invalid model JSON fails explicitly.
    return Answer.model_validate_json(text)


async def stop_exec_server(process):
    if process is None:
        return
    # The MCP subprocess shares this group. Stop both, including after a cancelled turn.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), 5)
    except TimeoutError:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()


async def run_managed(
    variant,
    question: str,
    scope: str,
    trace,
    thinking_effort="low",
    instructions: str = INSTRUCTIONS,
) -> dict:
    from .comparison import DATA_TOOLS

    settings = Settings.load()
    if not settings.managed_agent_role_arn:
        raise RuntimeError("Run scripts/setup_managed_agent.py to configure the BMA session role.")
    runs = DATA / "managed-agent-runs"
    runs.mkdir(exist_ok=True)
    client = ManagedAgentClient(settings.region)
    session_path, process, observer = None, None, None
    terminal = False
    cleanup_errors = []
    result = None
    with tempfile.TemporaryDirectory(
        prefix=variant.id + "-", dir=runs, ignore_cleanup_errors=True
    ) as directory:
        base = Path(directory)
        work, home = base / "work", base / "home"
        work.mkdir()
        home.mkdir()
        log_path = base / "exec.log"
        with log_path.open("wb") as log:
            try:
                creation = asyncio.create_task(
                    client.request(
                        "POST",
                        SESSION_PATH,
                        {
                            "role_arn": settings.managed_agent_role_arn,
                            "agent": {
                                "model": variant.model_id,
                                "instructions": instructions + BMA_OUTPUT_INSTRUCTIONS,
                                "tools": [
                                    {
                                        "type": "mcp",
                                        "server_label": "catalog",
                                        "transport": {
                                            "type": "stdio",
                                            "command": sys.executable,
                                            "args": ["-m", "bedrock_sample.mcp_server"],
                                            "cwd": str(ROOT),
                                            "env": {"AWS_REGION": settings.region},
                                            "env_vars": [
                                                key
                                                for key in [
                                                    "AWS_PROFILE",
                                                    "AWS_REGION",
                                                    "AWS_DEFAULT_REGION",
                                                ]
                                                if key in os.environ
                                            ],
                                        },
                                        "allowed_tools": sorted(DATA_TOOLS),
                                    }
                                ],
                            },
                            "environment": {
                                "type": "self_hosted",
                                "workspace_directory": str(work),
                                "capability_directories": [],
                            },
                            "stream": False,
                        },
                    )
                )
                try:
                    session = await asyncio.shield(creation)
                except asyncio.CancelledError:
                    # Complete an in-flight create so cancellation can delete the owned session.
                    session = await creation
                    session_path = SESSION_PATH + "/" + session["id"]
                    raise
                session_path = SESSION_PATH + "/" + session["id"]
                if session["agent"]["model"] != variant.model_id:
                    raise ValueError("BMA returned a different model than requested.")
                process = await asyncio.create_subprocess_exec(
                    str(bundled_codex_path()),
                    "exec-server",
                    "--remote",
                    client.endpoint + "/openai/v1",
                    "--environment-id",
                    session["environment"]["id"],
                    "--remote-transport",
                    "direct",
                    "--aws-sigv4",
                    "--aws-service",
                    "bedrock-mantle",
                    "--aws-region",
                    settings.region,
                    cwd=work,
                    env={
                        **os.environ,
                        "CODEX_HOME": str(home),
                        "RUST_LOG": "codex_exec_server=info",
                    },
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                )
                for _ in range(120):
                    if process.returncode is not None:
                        raise RuntimeError(f"BMA exec-server quit early, exit={process.returncode}。")
                    if "direct exec-server connected" in log_path.read_text():
                        break
                    await asyncio.sleep(0.25)
                else:
                    raise TimeoutError("BMA exec-server did not connect within 30 seconds.")

                ready = asyncio.Event()

                async def observe():
                    nonlocal terminal
                    async for event in client.events(session_path + "/events", ready):
                        kind = event.get("type")
                        if kind in {
                            "agent.session.turn.item.added",
                            "agent.session.turn.item.done",
                        }:
                            await capture_item(event["item"], trace)
                        elif kind == "agent.session.turn.completed":
                            terminal = True
                            return
                        elif kind in {
                            "agent.session.turn.failed",
                            "agent.session.turn.cancelled",
                            "agent.session.failed",
                        }:
                            raise RuntimeError(
                                f"BMA execution failed: {json.dumps(event.get('error') or event.get('turn') or {}, ensure_ascii=False)[:1500]}"
                            )
                    raise ManagedStreamDisconnected("BMA event stream disconnected early.")

                observer = asyncio.create_task(observe())
                ready_waiter = asyncio.create_task(ready.wait())
                try:
                    done, _ = await asyncio.wait(
                        [observer, ready_waiter],
                        timeout=10,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if observer in done:
                        await observer
                    if not ready.is_set():
                        raise TimeoutError("BMA event stream did not become ready.")
                finally:
                    ready_waiter.cancel()
                    await asyncio.gather(ready_waiter, return_exceptions=True)
                await client.request(
                    "POST",
                    session_path + "/events",
                    {
                        "events": [
                            {
                                "type": "agent.session.input.message",
                                "input": [
                                    {
                                        "role": "user",
                                        "content": [
                                            {
                                                "type": "input_text",
                                                "text": f"Session scope: {scope}\nQuestion: {question}",
                                            }
                                        ],
                                    }
                                ],
                            }
                        ]
                    },
                )
                try:
                    await observer
                except (httpx.TransportError, ManagedStreamDisconnected):
                    # Reconcile a disconnected event stream against durable service records.
                    status = await client.request("GET", session_path)
                    if status["status"] != "idle":
                        raise
                    items = await client.items(session_path)
                    final_answer(
                        items
                    )  # Idle without a completed answer does not count as success.
                    terminal = True
                items = await client.items(session_path)
                for item in items:
                    await capture_item(item, trace)
                result = trace.result(
                    final_answer(items),
                    {
                        "input_tokens": None,
                        "output_tokens": None,
                        "cache_read_tokens": None,
                        "requests": None,
                    },
                    variant.model_id,
                    variant.id,
                )
                result.update(
                    {
                        "sdk": "Bedrock Managed Agents (Preview)",
                        "thinking_effort": "service_default",
                        "requested_thinking_effort": thinking_effort,
                        "usage_note": "Token usage is unavailable for this adapter.",
                        "thinking_effort_note": "BMA uses the service-default thinking effort.",
                    }
                )
            finally:
                with anyio.CancelScope(shield=True):
                    if observer is not None:
                        observer.cancel()
                        await asyncio.gather(observer, return_exceptions=True)
                    if session_path:
                        if not terminal:
                            try:
                                await client.request(
                                    "POST",
                                    session_path + "/events",
                                    {"events": [{"type": "agent.session.input.cancel"}]},
                                )
                            except Exception as error:
                                cleanup_errors.append(f"BMA cancel failed: {error}")
                        try:
                            await client.request("DELETE", session_path)
                        except Exception as error:
                            cleanup_errors.append(f"BMA session cleanup failed: {error}")
                    await stop_exec_server(process)
                    await client.http.aclose()
                    for error in cleanup_errors:
                        logger.error("%s; session=%s", error, session_path)
    if cleanup_errors:
        raise RuntimeError("; ".join(cleanup_errors))
    return result
