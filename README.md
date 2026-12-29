# Amazon Bedrock Managed Agents and Knowledge Base

Ask a question about a fictional hardware catalog. The agent can filter product specs in SQLite, find the matching installation guide, and search an Amazon Bedrock Managed Knowledge Base. Answers link to source evidence and show the MCP tool calls behind them.

The same four read-only MCP tools serve **Bedrock Managed Agents (BMA, preview)**, **Pydantic AI**, and **Codex SDK**. Compare all three on two models, or run a single Codex answer.

![Answer with source links and the expanded tool trace](docs/screenshots/answer-and-tools.png)

<details>
<summary>Six-way agent comparison</summary>

The same question runs across all three agents with GPT‑5.6 Luna and GPT‑5.6 Terra. Each result shows its own sources, tool calls, and timing.

![Three agent implementations compared side by side on two models](docs/screenshots/agent-comparison.png)

</details>

<details>
<summary>Knowledge Base documents and retrieved chunks</summary>

The explorer shows the S3 Markdown, metadata used for filtering, and parsed text. Direct retrieval shows the returned chunks and relevance scores. The screenshots use fictional data and mask deployment-specific bucket names.

![Knowledge Base document inventory and metadata](docs/screenshots/knowledge-base.png)

![Direct Knowledge Base retrieval with the selected chunk and relevance score](docs/screenshots/retrieval.png)

</details>

<details>
<summary>Shared agent prompt</summary>

Edit the prompt once to apply it to every agent in the next run.

![Editable shared agent instructions](docs/screenshots/shared-prompt.png)

</details>

## Run locally

Use Linux, Python 3.12, [uv](https://docs.astral.sh/uv/), and AWS credentials with permissions to provision S3, IAM, and Bedrock resources and to run model inference and agent sessions. Copy [.env.example](.env.example) to `.env` and set an AWS Region and models available to your account. See the [BMA permissions](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-security.html) and [Managed Knowledge Base setup](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-build-managed.html).

```bash
uv sync --locked --python 3.12
cp .env.example .env
uv run --locked python scripts/seed_samples.py
uv run --locked python scripts/setup_cloud.py
uv run --locked python scripts/setup_managed_agent.py
uv run --locked uvicorn bedrock_sample.app:app --host 127.0.0.1 --port 8877
```

Open `http://127.0.0.1:8877` and select the first example. Cloud setup creates an S3 bucket, a managed Knowledge Base and data source, and IAM roles. Provisioning and queries incur AWS charges.

Stop Uvicorn, preview cleanup with `uv run --locked python scripts/cleanup_cloud.py`, then append `--apply` to delete the resources created for this deployment.

The [agent adapters](src/bedrock_sample/comparison.py), [BMA session adapter](src/bedrock_sample/managed_agent.py), and [MCP tools](src/bedrock_sample/mcp_server.py) are in `src/bedrock_sample/`. [seed_samples.py](scripts/seed_samples.py) contains the fictional specs and guides.
