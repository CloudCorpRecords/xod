// Per-message served-by line (TELEMETRY-SPEC.md slice 1): under each answer,
// a quiet line naming the model, the device that served it, and the total
// time. Clicking it expands the full per-request record in plain labels.
// The record arrives as the final "telemetry" event of the chat stream and
// was built by the backend from the call that actually served the answer.
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const LABELS = [
    ["model", "Model"],
    ["model_quant", "Quant"],
    ["server_device", "Served by"],
    ["provider", "Provider"],
    ["engine_version", "Engine"],
    ["route", "Route"],
    ["endpoint", "Endpoint"],
    ["prompt_tokens", "Prompt tokens"],
    ["cached_tokens", "Cached tokens"],
    ["fresh_tokens", "Fresh tokens"],
    ["output_tokens", "Output tokens"],
    ["ttft_ms", "Time to first token (ms)"],
    ["prefill_ms", "Prefill (ms)"],
    ["decode_tps", "Decode speed (tokens/s)"],
    ["queue_ms", "Queue (ms)"],
    ["total_ms", "Total (ms)"],
    ["finish_reason", "Finished"],
    ["error", "Error"],
    ["client", "Asked from"],
    ["client_device", "Asked on"],
    ["ts", "When"],
    ["request_id", "Request id"],
  ];

  function fmtTotal(ms) {
    if (ms == null) return "";
    return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`;
  }

  window.renderTelemetryLine = (record, assistantBubble) => {
    if (!record || !assistantBubble || !assistantBubble.wrapper) return;
    const slot = assistantBubble.wrapper.querySelector(".served-by-slot");
    if (!slot) return;
    const who = record.provider === "underkeel" || record.route === "cloud"
      ? (record.server_device || record.provider || "")
      : (record.server_device || "");
    const line = `${record.model || "unknown model"} on ${who}, ${fmtTotal(record.total_ms)}`;
    const rows = LABELS
      .filter(([k]) => record[k] !== undefined && record[k] !== null && record[k] !== "")
      .map(([k, label]) => `<div class="flex justify-between gap-4 py-0.5"><span class="text-zinc-500">${label}</span><span class="text-zinc-300 text-right break-all">${esc(record[k])}</span></div>`)
      .join("");
    slot.innerHTML = `
      <button type="button" class="served-by-toggle text-[11px] text-zinc-500 hover:text-zinc-300 transition-colors" title="What served this answer">
        ${esc(line)}
      </button>
      <div class="served-by-detail hidden mt-1.5 max-w-md rounded-xl border border-white/[0.06] bg-black/20 px-3 py-2 text-[11.5px]">${rows}</div>`;
    const toggle = slot.querySelector(".served-by-toggle");
    const detail = slot.querySelector(".served-by-detail");
    toggle.addEventListener("click", () => detail.classList.toggle("hidden"));
  };
})();
