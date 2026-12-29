import { createComparison } from "./comparison.js";
import { createKbExplorer } from "./kb-explorer.js";

const $ = (id) => document.getElementById(id);
const endpoint = (path) => new URL(path, document.baseURI);
let timer;
let busy = false;
let mode = "compare";
let singleModelId = "";
const comparison = createComparison({ endpoint, element, renderSources });
const kbExplorer = createKbExplorer({ request, element });
const SITE_SCOPE = "US";
const PROMPT_STORAGE_KEY = "bedrock-rag-sample.instructions.v1";
let defaultInstructions = "";
let promptsReady = false;
let promptStorageAvailable = true;
let promptInputError = false;

async function request(path, options = {}) {
  const response = await fetch(endpoint(path), options);
  const value = await response.json();
  if (!response.ok) {
    const detail = typeof value.detail === "string" ? value.detail : JSON.stringify(value.detail);
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return value;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function loadStatus() {
  const status = await request("api/status");
  singleModelId = status.model;
  $("single-model-name").textContent = `Codex SDK · ${singleModelId}`;
  $("connection-status").textContent = status.ready ? "Managed Knowledge Base connected" : "Knowledge Base setup required";
  $("status-dot").classList.toggle("ready", status.ready);
  $("product-count").textContent = status.product_count;
  $("document-count").textContent = status.document_count;
  const entries = [
    ["Single-answer model", status.model],
    ["Comparison models", [...new Set(status.comparison_variants.map((v) => v.model_id))].join(" / ")],
    ["Agent implementations", "Pydantic AI / Codex SDK / Bedrock Managed Agents (Preview)"],
    ["Inference endpoint", status.comparison_endpoint],
    ["BMA session role", status.managed_agent_configured ? "Configured" : "Unconfigured"],
    ["Retrieval", status.retrieval], ["AWS Region", status.region],
    ["Knowledge Base", status.knowledge_base_id || "Unconfigured"],
    ["Sample inventory", `${status.record_count} specifications / ${status.document_count} documents`],
  ];
  $("environment-info").replaceChildren();
  for (const [key, value] of entries) {
    $("environment-info").append(element("dt", "", key), element("dd", "", value));
  }
  comparison.configure(status.comparison_variants);
  $("comparison-endpoint").textContent = status.comparison_endpoint;
}

async function loadCatalog() {
  const result = await request("api/products");
  $("catalog").replaceChildren();
  for (const product of result.products) {
    const row = element("div", "product-row");
    const heading = element("div", "product-header");
    heading.append(element("span", "product-name", product.model));
    heading.append(element("span", "wifi-tag", product.wifi7 ? "WI-FI 7" : "WI-FI 6"));
    row.append(heading);
    row.append(element("p", "", `${product.concurrent_clients_raw || "Unknown"} rated clients · ${product.max_power_raw || "power unknown"}`));
    if (product.listing_status === "Coming Soon") {
      row.append(element("p", "soon", "Coming Soon"));
    }
    const link = element("a", "", "View sample specification ↗");
    link.href = product.source_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    row.append(link);
    $("catalog").append(row);
  }
}

function updatePromptStatus() {
  const edited = $("agent-instructions").value !== defaultInstructions;
  $("prompt-status").textContent = edited ? "Edited · applies to next run" : "Default prompt";
  if (!promptStorageAvailable) $("prompt-status").textContent += " · Browser storage unavailable";
}

function savePrompt() {
  try {
    if ($("agent-instructions").value === defaultInstructions) {
      localStorage.removeItem(PROMPT_STORAGE_KEY);
    } else {
      localStorage.setItem(PROMPT_STORAGE_KEY, $("agent-instructions").value);
    }
    promptStorageAvailable = true;
  } catch {
    promptStorageAvailable = false;
  }
  const value = $("agent-instructions").value;
  if (promptInputError && value.trim() && value.length <= $("agent-instructions").maxLength) {
    $("error").hidden = true;
    promptInputError = false;
  }
  updatePromptStatus();
}

async function loadPrompts() {
  const config = await request("api/prompts");
  defaultInstructions = config.default_instructions;
  let stored = null;
  try {
    stored = localStorage.getItem(PROMPT_STORAGE_KEY);
  } catch {
    promptStorageAvailable = false;
  }
  $("agent-instructions").value = stored === null ? defaultInstructions : stored;
  $("agent-instructions").maxLength = config.max_length;
  $("bma-output-instructions").textContent = config.bma_output_instructions;
  promptsReady = true;
  $("agent-instructions").disabled = busy;
  $("prompt-reset").disabled = busy;
  $("submit").disabled = busy;
  updatePromptStatus();
}

$("agent-instructions").addEventListener("input", savePrompt);
$("prompt-reset").addEventListener("click", () => {
  $("agent-instructions").value = defaultInstructions;
  savePrompt();
});

function renderSources(citations, options = {}) {
  const list = options.list || $("source-list");
  const section = options.section || $("sources");
  const count = options.count || $("source-count");
  const prefix = options.prefix || "";
  list.replaceChildren();
  section.hidden = citations.length === 0;
  count.textContent = `${citations.length} citations`;
  const types = { specification: "Specification", installation: "Installation guide", faq: "FAQ", user_guide: "User Guide" };
  for (const source of citations) {
    const card = element("div", "source-card");
    card.id = `${prefix}source-${source.number}`;
    const top = element("div", "source-top");
    top.append(element("span", "source-number", String(source.number).padStart(2, "0")));
    const body = element("div");
    const link = element("a", "source-title", `${source.title} ↗`);
    link.href = source.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    body.append(link);
    const scope = source.site_scope === "GLOBAL" ? "Shared" : `${source.site_scope} catalog`;
    body.append(element("div", "source-meta", `${types[source.doc_type] || source.doc_type} · ${scope}${source.page_number ? ` · page ${source.page_number}` : ""}`));
    top.append(body);
    card.append(top);
    const preview = element("details");
    preview.append(element("summary", "", "Show evidence excerpt"));
    preview.append(element("pre", "", source.excerpt));
    card.append(preview);
    list.append(card);
  }
}

function renderTrace(trace) {
  $("trace-list").replaceChildren();
  $("trace").hidden = trace.length === 0;
  $("trace-summary").textContent = `Tool calls · ${trace.length}`;
  for (const call of trace) {
    const li = element("li");
    li.append(element("code", "", call.tool));
    li.append(element("span", "args", JSON.stringify(call.arguments)));
    const counts = [
      call.product_count ? `${call.product_count} products` : "",
      call.document_count ? `${call.document_count} documents` : "",
      call.evidence_count ? `${call.evidence_count} evidence items` : "",
    ].filter(Boolean).join(" · ");
    if (counts) li.append(element("span", "", counts));
    $("trace-list").append(li);
  }
}

function setBusy(value) {
  busy = value;
  $("submit").disabled = value || !promptsReady;
  $("thinking-effort").disabled = value;
  $("agent-instructions").disabled = value || !promptsReady;
  $("prompt-reset").disabled = value || !promptsReady;
  document.querySelectorAll("[data-mode]").forEach((button) => { button.disabled = value; });
  $("stop-comparison").hidden = !value || mode !== "compare";
  document.querySelectorAll(".sample").forEach((button) => { button.disabled = value; });
  $("loading").hidden = !value;
  if (value) {
    $("empty-state").hidden = true;
    $("answer").hidden = true;
    $("metrics").hidden = true;
    $("sources").hidden = true;
    $("trace").hidden = true;
    $("error").hidden = true;
    $("elapsed").textContent = "0";
    const started = Date.now();
    timer = setInterval(() => { $("elapsed").textContent = Math.floor((Date.now()-started)/1000); }, 1000);
    $("answer-state").textContent = "Running";
  } else {
    clearInterval(timer);
  }
}

$("question-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("question").value.trim();
  if (busy || !promptsReady || question.length < 2) return;
  const instructions = $("agent-instructions").value;
  if (!instructions.trim() || instructions.length > $("agent-instructions").maxLength) {
    promptInputError = true;
    $("prompt-editor").open = true;
    $("error").textContent = `Enter instructions up to ${$("agent-instructions").maxLength} characters.`;
    $("error").hidden = false;
    $("agent-instructions").focus();
    return;
  }
  setBusy(true);
  try {
    if (mode === "compare") {
      await comparison.run(question, SITE_SCOPE, $("thinking-effort").value, instructions);
      return;
    }
    const result = await request("api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question, site_scope: SITE_SCOPE, thinking_effort: $("thinking-effort").value, instructions,
      }),
    });
    // HTML is rendered server-side from Markdown with raw HTML disabled.
    $("answer").innerHTML = result.answer_html;
    $("answer").hidden = false;
    $("metrics").replaceChildren(
      element("span", "", `${result.latency_seconds}s`),
      element("span", "", result.sdk),
      element("span", "", `effort ${result.thinking_effort}`),
      element("span", "", `${result.trace.length} tool calls`),
      element("span", "", `Input ${result.usage.input_tokens} / Output ${result.usage.output_tokens} tokens`),
    );
    $("metrics").hidden = false;
    renderSources(result.citations);
    renderTrace(result.trace);
    $("answer-state").textContent = "Complete · sources attached";
  } catch (error) {
    $("error").textContent = `Query failed: ${error.message}`;
    $("error").hidden = false;
    $("empty-state").hidden = false;
    $("answer-state").textContent = "Failed";
  } finally {
    setBusy(false);
  }
});

document.querySelectorAll(".sample").forEach((button) => {
  button.addEventListener("click", () => {
    $("question").value = button.dataset.question;
    $("question").focus();
  });
});
$("stop-comparison").addEventListener("click", comparison.stop);
document.querySelectorAll("[data-mode]").forEach((button) => {
  button.addEventListener("click", () => {
    if (busy) return;
    mode = button.dataset.mode;
    document.querySelectorAll("[data-mode]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.mode === mode));
    });
    $("comparison-panel").hidden = mode !== "compare";
    $("single-panel").hidden = mode === "compare";
    $("submit").textContent = mode === "compare" ? "Compare →" : "Ask →";
    $("form-note").textContent = mode === "compare" ? "3 agents × 2 models" : `Single-answer mode · Codex SDK / ${singleModelId}`;
  });
});

Promise.allSettled([loadStatus(), loadCatalog(), loadPrompts()]).then((results) => {
  const failure = results.find((result) => result.status === "rejected");
  if (failure) {
    $("connection-status").textContent = "Connection failed";
    $("error").textContent = failure.reason.message;
    $("error").hidden = false;
  }
});
kbExplorer.init();
