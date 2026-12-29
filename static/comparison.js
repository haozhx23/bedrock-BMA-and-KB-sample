export function createComparison({ endpoint, element, renderSources }) {
  const grid = document.getElementById("comparison-grid");
  const headline = document.getElementById("comparison-state");
  const lanes = new Map();
  let controller;
  let running = false;
  let timer;
  let completed = false;

  function configure(variants) {
    grid.replaceChildren();
    lanes.clear();
    for (const variant of variants) {
      const card = element("section", "comparison-card");
      card.id = `lane-${variant.id}`;
      card.dataset.state = "idle";
      const heading = element("div", "lane-heading");
      const identity = element("div");
      const agentNames = { pydantic: "Pydantic AI", codex: "Codex SDK", bma: "BMA · Preview" };
      identity.append(element("h3", "", agentNames[variant.sdk] || variant.sdk));
      identity.append(element("span", "lane-model", variant.model_name));
      const state = element("span", "lane-state", "Ready");
      heading.append(identity, state);
      const modelId = element("p", "lane-model-id", variant.model_id);
      if (variant.sdk === "bma") {
        modelId.append(element("span", "lane-service-note", "Bedrock Managed Agents · OpenAI"));
      }
      const placeholder = element("div", "lane-placeholder", "Answers, sources, and tool calls appear here.");
      const error = element("div", "lane-error");
      error.hidden = true;
      const answer = element("article", "answer-content lane-answer");
      answer.hidden = true;
      const metrics = element("div", "metrics lane-metrics");
      metrics.hidden = true;
      const sources = element("section", "sources lane-sources");
      sources.hidden = true;
      const sourceCaption = element("div", "section-caption");
      const sourceCount = element("span");
      sourceCaption.append(element("h3", "", "Sources"), sourceCount);
      const sourceList = element("div");
      sources.append(sourceCaption, sourceList);
      const trace = element("details", "trace lane-trace");
      const traceSummary = element("summary", "", "Tool calls · 0");
      const traceList = element("ol");
      trace.append(traceSummary, traceList);
      card.append(heading, modelId, placeholder, error, answer, metrics, sources, trace);
      grid.append(card);
      lanes.set(variant.id, {
        variant, card, state, placeholder, error, answer, metrics,
        sources, sourceCount, sourceList, trace, traceSummary, traceList,
        calls: new Map(), status: "idle", began: 0,
      });
    }
  }

  function renderTrace(lane) {
    lane.traceList.replaceChildren();
    lane.traceSummary.textContent = `Tool calls · ${lane.calls.size}`;
    for (const call of lane.calls.values()) {
      const li = element("li", `call-${call.status}`);
      const title = element("div", "trace-title");
      title.append(element("code", "", call.tool));
      title.append(element("span", "", call.status === "running" ? "Running" : call.status === "error" ? "Failed" : `${call.duration_ms} ms`));
      li.append(title);
      li.append(element("span", "args", JSON.stringify(call.arguments)));
      if (call.status === "success") {
        li.append(element("p", "trace-counts", `${call.evidence_count} evidence items · ${call.product_count} products · ${call.document_count} documents`));
      }
      if (call.result_preview || call.error) {
        const detail = element("details");
        detail.append(element("summary", "", call.error ? "Show error" : "Show tool result"));
        detail.append(element("pre", "", call.error || call.result_preview));
        li.append(detail);
      }
      lane.traceList.append(li);
    }
  }

  function event(value) {
    if (value.event === "comparison_started") {
      configure(value.variants);
      headline.textContent = `${value.variants.length} runs in progress`;
      document.getElementById("comparison-endpoint").textContent = value.endpoint;
      document.getElementById("comparison-effort").textContent = value.thinking_effort;
      return;
    }
    if (value.event === "comparison_completed") {
      completed = true;
      const success = [...lanes.values()].filter((lane) => lane.status === "completed").length;
      headline.textContent = `${success}/${lanes.size} runs completed`;
      return;
    }
    const lane = lanes.get(value.lane);
    if (!lane) return;
    if (value.event === "lane_started") {
      lane.status = "running";
      lane.began = Date.now();
      lane.card.dataset.state = "running";
      lane.state.textContent = "Starting agent";
      lane.placeholder.replaceChildren(element("span", "spinner"), element("p", "", "Initializing model and tools"));
    } else if (value.event === "trace") {
      lane.calls.set(value.call.id, value.call);
      renderTrace(lane);
      if (lane.status === "running") {
        lane.state.textContent = value.call.status === "running" ? "Calling tools" : "Working";
        lane.placeholder.replaceChildren(
          element("span", "spinner"), element("p", "", value.call.tool),
        );
      }
    } else if (value.event === "lane_completed") {
      const result = value.result;
      lane.status = "completed";
      lane.card.dataset.state = "completed";
      lane.state.textContent = `Complete · ${result.latency_seconds}s`;
      lane.placeholder.hidden = true;
      lane.answer.innerHTML = result.answer_html;
      lane.answer.hidden = false;
      lane.metrics.replaceChildren(
        element("span", "", `${result.latency_seconds}s`),
        element("span", "", `Input ${result.usage.input_tokens ?? "—"}`),
        element("span", "", `Output ${result.usage.output_tokens ?? "—"}`),
        element("span", "", `Cached ${result.usage.cache_read_tokens ?? "—"}`),
        element("span", "", `${result.trace.length} tool calls`),
        element("span", "", `effort ${result.thinking_effort === "service_default" ? "service default" : result.thinking_effort}`),
      );
      lane.metrics.hidden = false;
      renderSources(result.citations, {
        section: lane.sources, count: lane.sourceCount, list: lane.sourceList,
        prefix: value.lane+"-",
      });
      for (const call of result.trace) lane.calls.set(call.id, call);
      renderTrace(lane);
    } else if (value.event === "lane_failed") {
      lane.status = "failed";
      lane.card.dataset.state = "failed";
      lane.state.textContent = `Failed · ${value.latency_seconds}s`;
      lane.placeholder.hidden = true;
      lane.error.textContent = value.error;
      lane.error.hidden = false;
      for (const call of value.trace || []) lane.calls.set(call.id, call);
      renderTrace(lane);
    }
  }

  async function run(question, scope, thinkingEffort, instructions) {
    const definitions = [...lanes.values()].map((lane) => lane.variant);
    if (definitions.length) configure(definitions);
    headline.textContent = `Starting ${definitions.length} runs`;
    controller = new AbortController();
    running = true;
    completed = false;
    const started = Date.now();
    timer = setInterval(() => {
      if (!completed) headline.textContent = `${lanes.size} parallel runs · ${Math.floor((Date.now()-started)/1000)}s`;
    }, 1000);
    try {
      const response = await fetch(endpoint("api/compare"), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question, site_scope: scope, thinking_effort: thinkingEffort, instructions,
        }), signal: controller.signal,
      });
      if (!response.ok) {
        const body = await response.json();
        throw new Error(typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail));
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let separator;
        while ((separator = buffer.indexOf("\n\n")) >= 0) {
          const packet = buffer.slice(0, separator);
          buffer = buffer.slice(separator+2);
          const text = packet.split("\n").filter((line) => line.startsWith("data: ")).map((line) => line.slice(6)).join("\n");
          if (text) event(JSON.parse(text));
        }
      }
      if (!completed) throw new Error("The stream ended early. Completed results are shown.");
    } catch (error) {
      const stopped = error.name === "AbortError";
      for (const lane of lanes.values()) {
        if (lane.status === "running" || lane.status === "idle") {
          lane.status = "failed";
          lane.card.dataset.state = "failed";
          lane.placeholder.hidden = true;
          lane.state.textContent = stopped ? "Stopped" : "Disconnected";
          lane.error.textContent = stopped ? "This run was stopped." : error.message;
          lane.error.hidden = false;
        }
      }
      if (stopped) headline.textContent = "Stopped · completed results shown";
      else throw error;
    } finally {
      running = false;
      clearInterval(timer);
    }
  }

  return {
    configure: (variants) => { if (!running) configure(variants); },
    run,
    stop: () => controller?.abort(),
  };
}
