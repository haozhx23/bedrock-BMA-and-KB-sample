export function createKbExplorer({ request, element }) {
  const $ = (id) => document.getElementById(id);
  const types = { specification: "Specification", installation: "Installation", faq: "FAQ", user_guide: "Guide" };
  let documents = [];
  let selected = "";
  let selection = 0;

  function error(message) {
    $("kb-error").textContent = message;
    $("kb-error").hidden = !message;
  }

  function keyValues(container, fields) {
    const table = element("table", "kv-table");
    const head = element("thead");
    const row = element("tr");
    for (const title of ["Key", "Type", "Value"]) row.append(element("th", "", title));
    head.append(row);
    const body = element("tbody");
    for (const field of fields) {
      const tr = element("tr");
      const value = typeof field.value === "string" ? field.value : JSON.stringify(field.value);
      tr.append(element("td", "kv-key", field.key), element("td", "kv-type", field.type), element("td", "kv-value", value));
      body.append(tr);
    }
    table.append(head, body);
    container.replaceChildren(table);
  }

  function renderDocuments() {
    const filter = $("kb-document-filter").value.trim().toLowerCase();
    const visible = documents.filter((doc) => `${doc.title} ${doc.product_model} ${doc.doc_type}`.toLowerCase().includes(filter));
    $("kb-document-list").replaceChildren();
    for (const doc of visible) {
      const button = element("button", "kb-document-item");
      button.type = "button";
      button.dataset.document = doc.id;
      button.setAttribute("aria-pressed", String(doc.id === selected));
      button.disabled = !doc.inspectable;
      button.append(element("strong", "", doc.title));
      const scopeLabel = doc.site_scope === "GLOBAL" ? "Shared" : `${doc.site_scope} catalog`;
      button.append(element("span", "", `${types[doc.doc_type] || doc.doc_type} · ${scopeLabel} · ${doc.status}`));
      button.addEventListener("click", () => inspect(doc));
      $("kb-document-list").append(button);
    }
    if (!visible.length) $("kb-document-list").append(element("p", "muted", "No matching documents."));
  }

  async function inspect(doc) {
    selected = doc.id;
    const current = ++selection;
    renderDocuments();
    $("kb-document-title").textContent = doc.title;
    $("kb-document-state").textContent = "Loading document…";
    $("kb-metadata-table").replaceChildren();
    for (const id of ["kb-sidecar-json", "kb-raw-content", "kb-managed-content"]) $(id).textContent = "";
    try {
      const result = await request(`api/kb/documents/${encodeURIComponent(doc.id)}`);
      if (current !== selection) return;
      keyValues($("kb-metadata-table"), result.metadata_fields);
      $("kb-sidecar-json").textContent = JSON.stringify(result.metadata_sidecar, null, 2);
      $("kb-raw-content").textContent = result.raw_content;
      $("kb-managed-content").textContent = result.managed_content;
      $("kb-document-state").textContent = `${result.managed_mime_type} · ${result.managed_content_length} bytes`;
      error("");
    } catch (failure) {
      if (current !== selection) return;
      $("kb-document-state").textContent = "Unable to load document";
      error(failure.message);
    }
  }

  async function refresh() {
    $("kb-refresh").disabled = true;
    error("");
    try {
      const result = await request("api/kb");
      documents = result.documents;
      $("kb-stats").replaceChildren();
      for (const [label, value, description] of [
        ["Knowledge Base", result.status], ["Indexed documents", `${result.indexed_count} / ${result.document_count}`],
        ["Default search scope", result.default_scope_count, "US catalog + Shared"],
        ["Embedding", result.embedding], ["Parsing", result.parsing],
      ]) {
        const stat = element("div");
        stat.append(element("span", "", label), element("strong", "", value));
        if (description) stat.append(element("span", "kb-stat-description", description));
        $("kb-stats").append(stat);
      }
      $("kb-stats").title = `KB ${result.knowledge_base_id} · ${result.region} · ${result.checked_at}`;
      renderDocuments();
      const chosen = documents.find((doc) => doc.id === selected) || documents.find((doc) => doc.site_scope === "US" && doc.inspectable);
      if (chosen) await inspect(chosen);
    } catch (failure) {
      $("kb-stats").replaceChildren(element("span", "", "Unable to load Knowledge Base"));
      error(failure.message);
    } finally {
      $("kb-refresh").disabled = false;
    }
  }

  function selectChunk(chunk, index) {
    $("kb-chunk-title").textContent = `Chunk ${index+1} · ${chunk.metadata?._chunk_id || "No chunk ID"}`;
    $("kb-chunk-score").textContent = `score ${Number(chunk.score).toFixed(4)}`;
    keyValues($("kb-chunk-metadata"), Object.entries(chunk.metadata || {}).map(([key, value]) => ({
      key, value, type: Array.isArray(value) ? "array" : typeof value,
    })));
    $("kb-chunk-content").textContent = chunk.content?.text || "";
    $("kb-chunk-json").textContent = JSON.stringify(chunk, null, 2);
    document.querySelectorAll("[data-chunk]").forEach((button) => {
      button.setAttribute("aria-pressed", String(Number(button.dataset.chunk) === index));
    });
  }

  $("kb-refresh").addEventListener("click", refresh);
  $("kb-document-filter").addEventListener("input", renderDocuments);
  document.querySelectorAll("[data-kb-tab]").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-kb-tab]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      $("kb-documents-pane").hidden = button.dataset.kbTab !== "documents";
      $("kb-retrieve-pane").hidden = button.dataset.kbTab !== "retrieve";
    });
  });
  document.querySelectorAll("[data-kb-view]").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-kb-view]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      for (const view of ["metadata", "raw", "managed"]) $(`kb-${view}-view`).hidden = button.dataset.kbView !== view;
    });
  });
  $("kb-retrieve-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("kb-retrieve-submit").disabled = true;
    $("kb-chunk-list").replaceChildren(element("p", "muted", "Retrieving chunks…"));
    $("kb-chunk-title").textContent = "Waiting for results";
    $("kb-chunk-score").textContent = "";
    $("kb-chunk-metadata").replaceChildren();
    $("kb-chunk-content").textContent = "";
    $("kb-chunk-json").textContent = "";
    try {
      const result = await request("api/kb/retrieve", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: $("kb-retrieve-query").value.trim() }),
      });
      $("kb-chunk-list").replaceChildren();
      result.results.forEach((chunk, index) => {
        const button = element("button", "kb-document-item");
        button.type = "button";
        button.dataset.chunk = index;
        button.append(element("strong", "", `${index+1}. ${chunk.metadata?.product_model || chunk.metadata?.doc_type || "Document"}`));
        const scope = chunk.metadata?.site_scope;
        const scopeLabel = scope === "GLOBAL" ? "Shared" : scope ? `${scope} catalog` : "Unknown scope";
        button.append(element("span", "", `score ${Number(chunk.score).toFixed(4)} · ${scopeLabel}`));
        button.addEventListener("click", () => selectChunk(chunk, index));
        $("kb-chunk-list").append(button);
      });
      if (result.results.length) selectChunk(result.results[0], 0);
      else $("kb-chunk-list").append(element("p", "muted", "No matching chunks."));
      error("");
    } catch (failure) {
      $("kb-chunk-list").replaceChildren();
      error(failure.message);
    } finally {
      $("kb-retrieve-submit").disabled = false;
    }
  });

  return { init: refresh };
}
