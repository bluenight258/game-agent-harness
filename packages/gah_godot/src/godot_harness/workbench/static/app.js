/* Godot Agent Harness 桌面 AI 工作台主交互逻辑（纯离线零外链 · 严格安全 DOM 构造） */
"use strict";

(function () {
  const state = {
    activeView: "chat",
    sessionId: "default",
    backendMode: "sim",
    requestedMode: "sim",
    catalog: null,
    mcpSnippets: null,
    mcpClient: "agy",
    mcpTab: "http",
    eventCursor: 0,
    events: [],
    pollEnabled: true,
    pollTimer: null,
    activeApproval: null,
    manualApprovalId: null,
    toolRiskFilter: "all",
    allExpanded: false,
    pendingAttachments: [],
  };

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function fx() {
    return window.GodotWorkbenchFX || null;
  }

  let toastTimer = null;
  function showToast(message, kind) {
    const box = $("global-toast");
    const txt = $("global-toast-text");
    if (!box || !txt) return;
    txt.textContent = String(message);
    box.className = "global-toast " + (kind || "info");
    box.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      box.classList.add("hidden");
    }, 4500);
  }

  async function apiJson(url, options) {
    const opts = Object.assign({ method: "GET" }, options || {});
    const headers = Object.assign({}, opts.headers || {});
    if (opts.body !== undefined && typeof opts.body !== "string") {
      opts.body = JSON.stringify(opts.body);
      headers["Content-Type"] = "application/json";
    }
    opts.headers = headers;
    const resp = await fetch(url, opts);
    let data = null;
    try {
      data = await resp.json();
    } catch (_e) {
      data = { ok: false, error: "服务端返回了非 JSON 响应 (HTTP " + resp.status + ")" };
    }
    return { status: resp.status, ok: resp.ok, data: data };
  }

  function switchView(viewId) {
    state.activeView = viewId;
    document.querySelectorAll(".nav-tab").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-view") === viewId);
    });
    document.querySelectorAll(".view-pane").forEach(function (pane) {
      pane.classList.toggle("active", pane.id === "view-" + viewId);
    });
    if (fx()) fx().syncNavRail();
    if (viewId === "studio" && window.GodotStudioController) {
      window.GodotStudioController.onActivated();
    }
    if (viewId === "monitor") {
      refreshSystemLogs();
    }
  }

  function updateGuardrailCard(evPayload) {
    if (!evPayload) return;
    const toolEl = $("guardrail-last-tool");
    const srcEl = $("guardrail-source-badge");
    if (toolEl) {
      const okFlag = evPayload.success !== false;
      toolEl.textContent = (okFlag ? "✓ " : "✕ ") + (evPayload.tool_name || evPayload.meta_tool || "unknown");
    }
    if (srcEl) srcEl.textContent = evPayload.rpc_method ? "external_mcp" : "workbench";

    const layers = Array.isArray(evPayload.layers) ? evPayload.layers : [];
    layers.forEach(function (ly) {
      const card = $("layer-card-" + ly.id);
      const st = $("layer-status-" + ly.id);
      const dt = $("layer-detail-" + ly.id);
      if (card) card.className = "layer-step " + (ly.status || "idle");
      if (st) st.textContent = String(ly.status || "IDLE").toUpperCase();
      if (dt && ly.detail) dt.textContent = ly.detail;
    });
    if (fx()) fx().pushTelemetrySpike(evPayload.success === false ? "blocked" : "pass");
  }

  function applyPortDot(id, info) {
    const chip = $(id);
    if (!chip) return;
    const dot = chip.querySelector(".port-dot");
    if (!dot) return;
    if (info && info.reachable) {
      dot.className = "port-dot online";
      chip.title = "127.0.0.1:" + info.port + " 在线 (" + info.latency_ms + " ms)";
    } else {
      dot.className = "port-dot offline";
      chip.title = "127.0.0.1:" + (info ? info.port : "?") + " 未连接";
    }
  }

  async function refreshState() {
    const res = await apiJson("/api/workbench/state");
    if (!res.ok || !res.data) return;
    const d = res.data;
    state.backendMode = d.backend_mode || "sim";
    state.requestedMode = d.requested_mode || state.backendMode;

    if (fx()) fx().setBackendMode(state.backendMode);
    document.querySelectorAll("#backend-switch .seg-btn").forEach(function (btn) {
      const m = btn.getAttribute("data-mode");
      btn.classList.toggle("active", m === state.requestedMode || (state.requestedMode !== "auto" && m === state.backendMode));
    });
    if (fx()) fx().syncSegmentedSlider($("backend-switch"));

    const ports = (d.ports && d.ports.ports) || {};
    applyPortDot("port-8775", ports.system_tools);
    applyPortDot("port-8776", { port: d.workbench_port, reachable: true, latency_ms: 0.2 });
    applyPortDot("port-19090", ports.godot_http);
    applyPortDot("port-19091", ports.godot_ws);

    const b = d.budget || {};
    const used = Number(b.steps_used || 0);
    const maxS = Math.max(1, Number(b.max_steps || 30));
    const pct = Math.min(100, Math.round((used / maxS) * 100));
    if ($("badge-budget")) $("badge-budget").textContent = "步数 " + used + "/" + maxS + (b.circuit_open ? " [熔断]" : "");
    if ($("sidebar-budget-text")) $("sidebar-budget-text").textContent = used + " / " + maxS + " (" + pct + "%)";
    if ($("sidebar-budget-fill")) $("sidebar-budget-fill").style.width = pct + "%";

    const ts = d.token_stats || {};
    if ($("badge-token-savings") && ts.savings_percent !== undefined) {
      $("badge-token-savings").textContent = "Token 节省 " + ts.savings_percent + "%";
    }
    if ($("chat-token-summary") && ts.meta_schema_tokens !== undefined) {
      $("chat-token-summary").textContent =
        "4 元工具 " + ts.meta_schema_tokens + " tokens vs " + ts.flat_tool_count + " 扁平工具 " + ts.flat_schema_tokens + " tokens (节省 " + ts.savings_percent + "%)";
    }
    updateTokenBanner(ts);

    const set = d.settings || {};
    if ($("chat-provider-badge")) {
      $("chat-provider-badge").textContent =
        (set.provider === "mock_demo" ? "Mock 免 Key 演练" : set.provider) + " · " + (set.model || "");
    }
    syncSettingsModal(set);

    const pendingList = Array.isArray(d.pending_approvals) ? d.pending_approvals : [];
    const badge = $("nav-approval-badge");
    if (badge) {
      badge.textContent = String(pendingList.length);
      badge.classList.toggle("hidden", pendingList.length === 0);
    }
    if (pendingList.length > 0 && !state.activeApproval) {
      renderApprovalCard(pendingList[0]);
    }
    if (window.GodotStudioController) {
      window.GodotStudioController.setBackendMode(state.backendMode);
    }
  }

  function updateTokenBanner(ts) {
    if (!ts || ts.flat_tool_count === undefined) return;
    if ($("economy-ring-text")) $("economy-ring-text").textContent = ts.savings_percent + "%";
    if ($("tools-raw-bytes-pill")) $("tools-raw-bytes-pill").textContent = ts.toolset_count + " 工具集 / " + ts.flat_tool_count + " 工具";
    if ($("tools-economy-numbers")) {
      $("tools-economy-numbers").textContent =
        "平铺 " + ts.flat_tool_count + " 工具：" + ts.flat_schema_tokens + " tokens vs Tool Search 4 元工具：" + ts.meta_schema_tokens + " tokens（节省 " + ts.savings_percent + "%）";
    }
    if ($("tools-economy-meta-bar") && ts.flat_schema_tokens > 0) {
      const ratio = Math.max(4, Math.round((ts.meta_schema_tokens / ts.flat_schema_tokens) * 100));
      $("tools-economy-meta-bar").style.width = ratio + "%";
    }
  }

  async function switchBackend(mode) {
    const res = await apiJson("/api/workbench/backend", { method: "POST", body: { mode: mode } });
    if (!res.ok || !res.data.ok) {
      const errMsg = (res.data && res.data.error && (res.data.error.message || res.data.error)) || "后端切换失败";
      showToast("切换后端失败：" + errMsg, "error");
      await refreshState();
      return;
    }
    showToast("已切换至 " + res.data.backend_mode.toUpperCase() + " 后端", "success");
    await refreshState();
  }

  // -------------------- Chat & Approvals --------------------
  function appendChatMessage(role, text, trace) {
    const box = $("chat-messages");
    if (!box) return;
    const item = el("div", "chat-msg " + role);
    item.appendChild(el("div", "chat-msg-meta", role === "user" ? "用户" : "Godot Harness 助手"));
    item.appendChild(el("div", "chat-msg-text", text));
    if (Array.isArray(trace) && trace.length > 0) {
      const details = el("details", "chat-trace-details");
      const summary = el("summary", "", "查看工具调用轨迹 (" + trace.length + " 步)");
      details.appendChild(summary);
      const pre = el("pre", "code-block compact", JSON.stringify(trace, null, 2));
      details.appendChild(pre);
      item.appendChild(details);
    }
    box.appendChild(item);
    box.scrollTop = box.scrollHeight;
  }

  function renderApprovalCard(pending) {
    state.activeApproval = pending || null;
    const card = $("chat-approval-card");
    if (!card) return;
    if (!pending) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    if ($("approval-tool-name")) $("approval-tool-name").textContent = pending.tool_name || "";
    if ($("approval-id-badge")) $("approval-id-badge").textContent = pending.approval_id || "";
    if ($("approval-reason")) $("approval-reason").textContent = pending.reason || "";
    if ($("approval-meta-badge")) $("approval-meta-badge").textContent = "来源: " + (pending.source || "workbench");
    const ul = $("approval-paths-list");
    if (ul) {
      ul.replaceChildren();
      const paths = (pending.arguments && (pending.arguments.resource_paths || pending.arguments.node_paths)) || [];
      paths.slice(0, 12).forEach(function (p) {
        ul.appendChild(el("li", "", String(p)));
      });
    }
    if ($("approval-args-preview")) {
      $("approval-args-preview").textContent = JSON.stringify(pending.arguments || {}, null, 2);
    }
  }

  function renderAttachmentChips() {
    const strip = $("chat-attachment-strip");
    if (!strip) return;
    strip.replaceChildren();
    if (state.pendingAttachments.length === 0) {
      strip.classList.add("hidden");
      return;
    }
    strip.classList.remove("hidden");
    state.pendingAttachments.forEach(function (att, idx) {
      const chip = el("span", "att-chip", "📎 " + (att.label || att.filename || "草图"));
      const rm = el("button", "toast-close", "×");
      rm.type = "button";
      rm.addEventListener("click", function () {
        state.pendingAttachments.splice(idx, 1);
        renderAttachmentChips();
      });
      chip.appendChild(rm);
      strip.appendChild(chip);
    });
  }

  async function sendChatMessage(rawText) {
    const text = (rawText || "").trim();
    if (!text) return;
    appendChatMessage("user", text);
    const input = $("chat-input");
    if (input) input.value = "";
    if ($("chat-char-count")) $("chat-char-count").textContent = "0 字符";

    const bar = $("chat-thinking-bar");
    if (bar) bar.classList.remove("hidden");
    const t0 = performance.now();
    const timerEl = $("chat-thinking-timer");
    const iv = setInterval(function () {
      if (timerEl) timerEl.textContent = ((performance.now() - t0) / 1000).toFixed(1) + "s";
    }, 100);

    try {
      const atts = state.pendingAttachments.slice();
      state.pendingAttachments = [];
      renderAttachmentChips();
      const res = await apiJson("/api/workbench/chat", {
        method: "POST",
        body: { message: text, session_id: state.sessionId, attachments: atts },
      });
      const d = res.data || {};
      appendChatMessage("assistant", d.reply || d.error || "无响应", d.tool_trace || []);
      if (d.pending_approval) {
        renderApprovalCard(d.pending_approval);
      }
      if (Array.isArray(d.tool_trace) && d.tool_trace.length > 0) {
        const last = d.tool_trace[d.tool_trace.length - 1];
        if (last && last.result) {
          updateGuardrailCard({
            meta_tool: last.meta_tool,
            tool_name: last.result.tool_name || last.meta_tool,
            success: last.result.success,
            layers: [],
          });
        }
      }
      await refreshEvents();
      await refreshState();
    } finally {
      clearInterval(iv);
      if (bar) bar.classList.add("hidden");
    }
  }

  async function resolveApproval(approvalId, approve) {
    const res = await apiJson("/api/workbench/approve", {
      method: "POST",
      body: { approval_id: approvalId, approve: approve, session_id: state.sessionId },
    });
    renderApprovalCard(null);
    const d = res.data || {};
    if (d.reply) appendChatMessage("assistant", d.reply, d.tool_trace || []);
    showToast(approve ? "已批准并一次性放行执行" : "已拒绝高危操作", approve ? "success" : "info");
    await refreshEvents();
    await refreshState();
  }

  // -------------------- Tools Catalog & Manual Runner --------------------
  function inferToolRisk(tool) {
    const hint = String(tool.risk_hint_zh || "");
    if (hint.indexOf("ASK") >= 0 || hint.indexOf("高危") >= 0) return "ask";
    if (hint.indexOf("READ") >= 0 || hint.indexOf("只读") >= 0) return "read";
    return "write";
  }

  function renderToolCatalog() {
    const container = $("toolset-list");
    if (!container || !state.catalog) return;
    const kw = ($("tool-search-input") ? $("tool-search-input").value : "").trim().toLowerCase();
    const rf = state.toolRiskFilter;
    container.replaceChildren();

    (state.catalog.toolsets || []).forEach(function (ts) {
      const matched = (ts.tools || []).filter(function (t) {
        if (rf !== "all" && inferToolRisk(t) !== rf) return false;
        if (!kw) return true;
        const hay = (t.name + " " + (t.title_zh || "") + " " + (t.description_zh || "") + " " + ts.name + " " + (ts.title_zh || "")).toLowerCase();
        return hay.indexOf(kw) >= 0;
      });
      if (matched.length === 0) return;

      const grp = el("div", "toolset-group");
      const hdr = el("div", "toolset-header");
      hdr.appendChild(el("span", "", (ts.title_zh || ts.name) + " (" + ts.name + ")"));
      hdr.appendChild(el("span", "muted-note", matched.length + " 个工具"));
      const body = el("div", "toolset-tools" + (state.allExpanded || kw ? "" : " hidden"));
      hdr.addEventListener("click", function () {
        body.classList.toggle("hidden");
      });

      matched.forEach(function (t) {
        const btn = el("button", "tool-item-btn");
        btn.type = "button";
        btn.appendChild(el("span", "", t.name + " · " + (t.title_zh || "")));
        const rtag = el("span", "mono-num muted-note", inferToolRisk(t).toUpperCase());
        btn.appendChild(rtag);
        btn.addEventListener("click", function () {
          selectToolForManual(ts.name, t);
        });
        body.appendChild(btn);
      });

      grp.appendChild(hdr);
      grp.appendChild(body);
      container.appendChild(grp);
    });
  }

  function copyTextSafely(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      return navigator.clipboard.writeText(text).catch(function () {
        fallbackCopy(text);
      });
    }
    fallbackCopy(text);
    return Promise.resolve();
  }

  function fallbackCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = String(text || "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
    } catch (_err) {
      // ignore
    }
    document.body.removeChild(ta);
  }

  function buildExampleArgs(toolDef) {
    const props = (toolDef && toolDef.inputSchema && toolDef.inputSchema.properties) || {};
    const sample = {};
    Object.keys(props).forEach(function (k) {
      const p = props[k] || {};
      if (p.default !== undefined) sample[k] = p.default;
      else if (Array.isArray(p.enum) && p.enum.length > 0) sample[k] = p.enum[0];
      else if (p.type === "string") sample[k] = k === "node_path" ? "/root/Demo3D/DemoCoverBox" : k === "parent_path" ? "/root/Demo3D" : "";
      else if (p.type === "integer") sample[k] = 1;
      else if (p.type === "number") sample[k] = 1.0;
      else if (p.type === "boolean") sample[k] = true;
      else if (p.type === "array") sample[k] = [];
      else if (p.type === "object") sample[k] = {};
    });
    return sample;
  }

  function findToolInCatalog(toolName, toolsetHint) {
    if (!state.catalog || !Array.isArray(state.catalog.toolsets)) return null;
    const target = String(toolName || "").trim();
    if (!target) return null;
    let fallbackMatch = null;
    for (let i = 0; i < state.catalog.toolsets.length; i += 1) {
      const ts = state.catalog.toolsets[i];
      const tools = ts.tools || [];
      for (let j = 0; j < tools.length; j += 1) {
        if (tools[j].name === target) {
          if (!toolsetHint || ts.name === toolsetHint) return { toolset: ts.name, tool: tools[j] };
          if (!fallbackMatch) fallbackMatch = { toolset: ts.name, tool: tools[j] };
        }
      }
    }
    return fallbackMatch;
  }

  function selectToolForManual(toolsetName, toolDef) {
    if ($("manual-meta-tool")) $("manual-meta-tool").value = "call_tool";
    if ($("manual-tool-name")) $("manual-tool-name").value = toolDef.name;
    if ($("manual-toolset")) $("manual-toolset").value = toolsetName;
    if ($("manual-schema-desc")) {
      $("manual-schema-desc").textContent =
        "【" + (toolDef.title_zh || toolDef.name) + "】" + (toolDef.description_zh || toolDef.description || "") + " | 风险：" + (toolDef.risk_hint_zh || "");
    }
    const sample = buildExampleArgs(toolDef);
    if ($("manual-args-json")) $("manual-args-json").value = JSON.stringify(sample, null, 2);
  }

  function renderManualDiffBox(d) {
    const box = $("manual-diff-box");
    if (!box) return;
    box.replaceChildren();
    const ver = (d && d.verification) || (d && d.data && d.data.verification) || null;
    const errDetails = d && d.error && d.error.details ? d.error.details : null;

    if (ver && (ver.diff !== undefined || ver.before !== undefined || ver.after !== undefined)) {
      box.classList.remove("hidden");
      const statusTxt = ver.verified ? "PASS · 写后回读一致" : "MISMATCH · 回读校验异常";
      box.appendChild(el("div", "diff-title mono-num", "L4 事务回读验证 · " + statusTxt + " · saved=" + Boolean(ver.saved)));
      const diffPayload = {
        before: ver.before,
        after: ver.after,
        diff: ver.diff,
      };
      box.appendChild(el("pre", "code-block compact", JSON.stringify(diffPayload, null, 2)));
      return;
    }

    if (errDetails && (errDetails.diff !== undefined || errDetails.before !== undefined || errDetails.after !== undefined)) {
      box.classList.remove("hidden");
      box.appendChild(el("div", "diff-title mono-num", "L4 事务回滚证据 · rolled_back=" + Boolean(errDetails.rolled_back)));
      box.appendChild(el("pre", "code-block compact", JSON.stringify({
        before: errDetails.before,
        expected: errDetails.expected,
        after: errDetails.after,
        diff: errDetails.diff,
      }, null, 2)));
      return;
    }

    box.classList.add("hidden");
  }

  async function runManualTool() {
    const metaTool = $("manual-meta-tool") ? $("manual-meta-tool").value : "call_tool";
    const toolName = $("manual-tool-name") ? $("manual-tool-name").value.trim() : "";
    const toolset = $("manual-toolset") ? $("manual-toolset").value.trim() : "";
    const batchCount = Number($("manual-batch-count") ? $("manual-batch-count").value : 1) || 1;
    const isHomo = Boolean($("manual-is-homogeneous") && $("manual-is-homogeneous").checked);
    let parsedArgs = {};
    try {
      const raw = $("manual-args-json") ? $("manual-args-json").value.trim() : "{}";
      parsedArgs = raw ? JSON.parse(raw) : {};
    } catch (err) {
      showToast("参数 JSON 解析失败：" + err.message, "error");
      return;
    }

    const body =
      metaTool === "call_tool"
        ? { tool_name: toolName, toolset: toolset || undefined, arguments: parsedArgs, batch_count: batchCount, is_homogeneous: isHomo }
        : { meta_tool: metaTool, arguments: parsedArgs };

    const res = await apiJson("/api/workbench/tool-call", { method: "POST", body: body });
    const d = res.data || {};
    const okFlag = Boolean(d.success || d.ok);
    const statusEl = $("manual-result-status");
    if (statusEl) {
      statusEl.textContent = okFlag ? "PASS · 已通过五层护栏" : "BLOCKED · " + ((d.error && d.error.code) || "FAILED");
      statusEl.className = "status-pill " + (okFlag ? "pass" : "fail");
    }
    if ($("manual-result-json")) $("manual-result-json").textContent = JSON.stringify(d, null, 2);
    renderManualDiffBox(d);

    const apBox = $("manual-approval-box");
    if (apBox) {
      if (d.pending_approval) {
        state.manualApprovalId = d.pending_approval.approval_id;
        apBox.classList.remove("hidden");
      } else {
        state.manualApprovalId = null;
        apBox.classList.add("hidden");
      }
    }
    await refreshEvents();
    await refreshState();
  }

  async function loadToolCatalog() {
    const res = await apiJson("/api/workbench/tools");
    if (!res.ok || !res.data) return;
    state.catalog = res.data;
    if ($("catalog-count-label")) {
      $("catalog-count-label").textContent = res.data.toolset_count + " 工具集 · " + res.data.total_tool_count + " 工具";
    }
    renderToolCatalog();
    renderPaletteItems("");
  }

  // -------------------- Monitor & MCP Snippets --------------------
  async function loadMcpSnippets() {
    const res = await apiJson("/api/workbench/mcp-snippet");
    if (res.ok && res.data) {
      state.mcpSnippets = res.data;
      renderMcpSnippet();
    }
  }

  function renderMcpSnippet() {
    const pre = $("mcp-snippet-preview");
    if (!pre || !state.mcpSnippets) return;
    const clients = state.mcpSnippets.clients || {};
    const cfg = clients[state.mcpClient] || clients.agy || {};
    const snippetObj = state.mcpTab === "stdio" ? cfg.stdio_fallback : cfg;
    pre.textContent = JSON.stringify(snippetObj, null, 2);
  }

  async function refreshEvents() {
    const res = await apiJson("/api/workbench/events?since_id=" + state.eventCursor + "&limit=100");
    if (!res.ok || !res.data) return;
    const incoming = Array.isArray(res.data.events) ? res.data.events : [];
    if (incoming.length > 0) {
      state.events = state.events.concat(incoming).slice(-250);
      state.eventCursor = res.data.last_id || state.eventCursor;
      const latestTool = incoming.slice().reverse().find(function (ev) {
        return ev.kind === "tool_call" || ev.kind === "meta_tool";
      });
      if (latestTool && latestTool.payload) updateGuardrailCard(latestTool.payload);
      renderEventsList();
    }
  }

  function renderEventsList() {
    const list = $("audit-events-list");
    if (!list) return;
    const filter = $("event-source-filter") ? $("event-source-filter").value : "all";
    const items = state.events.filter(function (ev) {
      return filter === "all" || ev.source === filter;
    });
    if ($("mon-kpi-total")) $("mon-kpi-total").textContent = String(state.events.length);
    const extCount = state.events.filter(function (e) { return e.source === "external_mcp"; }).length;
    if ($("mon-kpi-external")) $("mon-kpi-external").textContent = String(extCount);
    const passCount = state.events.filter(function (e) { return e.payload && e.payload.success === true; }).length;
    const failCount = state.events.filter(function (e) { return e.payload && e.payload.success === false; }).length;
    if ($("mon-kpi-ratio")) $("mon-kpi-ratio").textContent = passCount + " / " + failCount;

    list.replaceChildren();
    items.slice().reverse().slice(0, 60).forEach(function (ev) {
      const ok = !(ev.payload && ev.payload.success === false);
      const row = el("div", "audit-event-row " + (ok ? "pass" : "fail"));
      row.appendChild(el("div", "mono-num", "#" + ev.id + " [" + ev.source + "] " + ev.kind + " · " + ((ev.payload && (ev.payload.tool_name || ev.payload.recipe_id || ev.payload.prefix)) || "")));
      list.appendChild(row);
    });
  }

  async function refreshSystemLogs() {
    const hRes = await apiJson("/api/workbench/system-tools", { method: "POST", body: { action: "health" } });
    const lRes = await apiJson("/api/workbench/system-tools", { method: "POST", body: { action: "log_tail", payload: { lines: 40 } } });
    if ($("system-health-summary")) {
      $("system-health-summary").textContent = hRes.ok && hRes.data && hRes.data.ok
        ? "127.0.0.1:8775 在线 · lease_locked=" + Boolean(hRes.data.lease_locked)
        : "127.0.0.1:8775 未开启或离线（可用 --no-system-server 跳过）";
    }
    if ($("system-logs-tail")) {
      const lines = (lRes.data && lRes.data.lines) || [];
      $("system-logs-tail").textContent = lines.length > 0 ? lines.join("\n") : "[系统通道暂无日志输出]";
    }
  }

  // -------------------- Settings Modal & Command Palette --------------------
  function syncSettingsModal(set) {
    if (!set) return;
    if ($("setting-provider") && set.provider) $("setting-provider").value = set.provider;
    if ($("setting-model") && set.model !== undefined) $("setting-model").value = set.model;
    if ($("setting-base-url") && set.base_url !== undefined) $("setting-base-url").value = set.base_url;
    if ($("setting-temperature") && set.temperature !== undefined) $("setting-temperature").value = String(set.temperature);
    if ($("setting-max-rounds") && set.max_tool_rounds !== undefined) $("setting-max-rounds").value = String(set.max_tool_rounds);
    if ($("setting-key-status")) {
      $("setting-key-status").textContent = set.has_api_key
        ? "已保存脱敏密钥：" + set.api_key_masked
        : "未配置 API Key（Mock 模式无需密钥）";
    }
  }

  function renderPaletteItems(query) {
    const box = $("palette-results");
    if (!box) return;
    const q = (query || "").trim().toLowerCase();
    const cmds = [
      { label: "切换视图：AI 对话工作台", action: function () { switchView("chat"); } },
      { label: "切换视图：工具演练台 (58 工具)", action: function () { switchView("tools"); } },
      { label: "切换视图：MCP & 日志监控", action: function () { switchView("monitor"); } },
      { label: "切换视图：创作工坊 (2D & 3D Studio)", action: function () { switchView("studio"); } },
      { label: "切换后端：Sim 仿真模式", action: function () { switchBackend("sim"); } },
      { label: "切换后端：Auto 自动探测", action: function () { switchBackend("auto"); } },
      { label: "切换后端：Godot 4.x 实机桥接", action: function () { switchBackend("live"); } },
    ];
    if (state.catalog && Array.isArray(state.catalog.toolsets)) {
      state.catalog.toolsets.forEach(function (ts) {
        (ts.tools || []).forEach(function (t) {
          cmds.push({
            label: "工具：" + t.name + " (" + (t.title_zh || "") + ")",
            action: function () {
              switchView("tools");
              selectToolForManual(ts.name, t);
            },
          });
        });
      });
    }
    const filtered = cmds.filter(function (c) {
      return !q || c.label.toLowerCase().indexOf(q) >= 0;
    }).slice(0, 20);
    box.replaceChildren();
    filtered.forEach(function (c) {
      const btn = el("button", "palette-item", c.label);
      btn.type = "button";
      btn.addEventListener("click", function () {
        $("command-palette").classList.add("hidden");
        c.action();
      });
      box.appendChild(btn);
    });
  }

  function bindEvents() {
    document.querySelectorAll(".nav-tab").forEach(function (btn) {
      btn.addEventListener("click", function () { switchView(btn.getAttribute("data-view")); });
    });
    document.querySelectorAll("#backend-switch .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () { switchBackend(btn.getAttribute("data-mode")); });
    });
    if ($("btn-refresh-state")) $("btn-refresh-state").addEventListener("click", refreshState);
    if ($("btn-close-toast")) $("btn-close-toast").addEventListener("click", function () { $("global-toast").classList.add("hidden"); });

    if ($("chat-composer")) {
      $("chat-composer").addEventListener("submit", function (ev) {
        ev.preventDefault();
        sendChatMessage($("chat-input") ? $("chat-input").value : "");
      });
    }
    if ($("chat-input")) {
      $("chat-input").addEventListener("input", function () {
        if ($("chat-char-count")) $("chat-char-count").textContent = $("chat-input").value.length + " 字符";
      });
      $("chat-input").addEventListener("keydown", function (ev) {
        if (ev.ctrlKey && ev.key === "Enter") {
          ev.preventDefault();
          sendChatMessage($("chat-input").value);
        }
      });
    }
    document.querySelectorAll("#quick-prompts .prompt-pill").forEach(function (pill) {
      pill.addEventListener("click", function () { sendChatMessage(pill.getAttribute("data-prompt")); });
    });
    if ($("btn-chat-clear")) {
      $("btn-chat-clear").addEventListener("click", async function () {
        await apiJson("/api/workbench/chat/clear", { method: "POST", body: { session_id: state.sessionId } });
        if ($("chat-messages")) $("chat-messages").replaceChildren();
        renderApprovalCard(null);
      });
    }
    if ($("btn-chat-open-studio")) $("btn-chat-open-studio").addEventListener("click", function () { switchView("studio"); });

    if ($("btn-approve-action")) $("btn-approve-action").addEventListener("click", function () {
      if (state.activeApproval) resolveApproval(state.activeApproval.approval_id, true);
    });
    if ($("btn-reject-action")) $("btn-reject-action").addEventListener("click", function () {
      if (state.activeApproval) resolveApproval(state.activeApproval.approval_id, false);
    });

    if ($("tool-search-input")) $("tool-search-input").addEventListener("input", renderToolCatalog);
    document.querySelectorAll("#catalog-risk-filters .filter-chip").forEach(function (ch) {
      ch.addEventListener("click", function () {
        state.toolRiskFilter = ch.getAttribute("data-risk-filter") || "all";
        document.querySelectorAll("#catalog-risk-filters .filter-chip").forEach(function (x) {
          x.classList.toggle("active", x === ch);
        });
        renderToolCatalog();
      });
    });
    if ($("btn-toggle-all-toolsets")) {
      $("btn-toggle-all-toolsets").addEventListener("click", function () {
        state.allExpanded = !state.allExpanded;
        $("btn-toggle-all-toolsets").textContent = state.allExpanded ? "全折叠" : "全展开";
        renderToolCatalog();
      });
    }
    if ($("btn-format-json")) {
      $("btn-format-json").addEventListener("click", function () {
        const ta = $("manual-args-json");
        if (!ta) return;
        const raw = ta.value.trim();
        try {
          const parsed = raw ? JSON.parse(raw) : {};
          ta.value = JSON.stringify(parsed, null, 2);
          showToast("已格式化参数 JSON", "success");
        } catch (err) {
          showToast("参数 JSON 语法错误：" + err.message, "error");
        }
      });
    }
    if ($("btn-fill-example")) {
      $("btn-fill-example").addEventListener("click", function () {
        const metaTool = $("manual-meta-tool") ? $("manual-meta-tool").value : "call_tool";
        const ta = $("manual-args-json");
        if (metaTool === "list_toolsets") {
          if (ta) ta.value = "{}";
          showToast("已填入 list_toolsets 示例参数", "success");
          return;
        }
        if (metaTool === "describe_toolsets") {
          const ts = ($("manual-toolset") && $("manual-toolset").value.trim()) || "scene_3d";
          if (ta) ta.value = JSON.stringify({ toolsets: [ts] }, null, 2);
          showToast("已填入 describe_toolsets 示例参数", "success");
          return;
        }
        if (metaTool === "describe_tools") {
          const tn = ($("manual-tool-name") && $("manual-tool-name").value.trim()) || "spawn_node_3d";
          if (ta) ta.value = JSON.stringify({ tools: [tn] }, null, 2);
          showToast("已填入 describe_tools 示例参数", "success");
          return;
        }
        const toolName = $("manual-tool-name") ? $("manual-tool-name").value.trim() : "";
        const toolsetHint = $("manual-toolset") ? $("manual-toolset").value.trim() : "";
        const found = findToolInCatalog(toolName, toolsetHint);
        if (found) {
          selectToolForManual(found.toolset, found.tool);
          showToast("已填入 " + found.tool.name + " 示例参数", "success");
        } else {
          if (ta && !ta.value.trim()) ta.value = "{}";
          showToast("未在目录中匹配到工具名「" + (toolName || "空") + "」，请先从左侧选择工具。", "info");
        }
      });
    }
    if ($("btn-copy-manual-result")) {
      $("btn-copy-manual-result").addEventListener("click", function () {
        const txt = $("manual-result-json") ? $("manual-result-json").textContent : "";
        copyTextSafely(txt);
        showToast("已复制响应 JSON", "success");
      });
    }
    if ($("btn-manual-run")) $("btn-manual-run").addEventListener("click", runManualTool);
    if ($("btn-manual-approve")) $("btn-manual-approve").addEventListener("click", function () {
      if (state.manualApprovalId) {
        resolveApproval(state.manualApprovalId, true);
        $("manual-approval-box").classList.add("hidden");
      }
    });
    if ($("btn-manual-reject")) $("btn-manual-reject").addEventListener("click", function () {
      if (state.manualApprovalId) {
        resolveApproval(state.manualApprovalId, false);
        $("manual-approval-box").classList.add("hidden");
      }
    });

    // Monitor
    if ($("mcp-client-select")) $("mcp-client-select").addEventListener("change", function () {
      state.mcpClient = $("mcp-client-select").value;
      renderMcpSnippet();
    });
    document.querySelectorAll("#mcp-tab-switch .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.mcpTab = btn.getAttribute("data-mcp-tab") || "http";
        document.querySelectorAll("#mcp-tab-switch .seg-btn").forEach(function (b) { b.classList.toggle("active", b === btn); });
        if (fx()) fx().syncSegmentedSlider($("mcp-tab-switch"));
        renderMcpSnippet();
      });
    });
    if ($("btn-copy-mcp-config")) $("btn-copy-mcp-config").addEventListener("click", function () {
      const txt = $("mcp-snippet-preview") ? $("mcp-snippet-preview").textContent : "";
      copyTextSafely(txt);
      showToast("已复制 MCP 客户端接入配置", "success");
    });
    if ($("btn-toggle-poll")) {
      $("btn-toggle-poll").addEventListener("click", function () {
        state.pollEnabled = !state.pollEnabled;
        const btn = $("btn-toggle-poll");
        btn.classList.toggle("poll-active", state.pollEnabled);
        btn.textContent = state.pollEnabled ? "轮询中 (2s)" : "轮询已暂停";
        if (state.pollEnabled) {
          refreshEvents();
          showToast("已恢复 2s 事件自动轮询", "info");
        } else {
          showToast("已暂停自动轮询", "info");
        }
      });
    }
    if ($("btn-refresh-events")) $("btn-refresh-events").addEventListener("click", refreshEvents);
    if ($("btn-refresh-system-logs")) $("btn-refresh-system-logs").addEventListener("click", refreshSystemLogs);
    if ($("event-source-filter")) $("event-source-filter").addEventListener("change", renderEventsList);

    // Settings Modal
    const openSet = function () { $("settings-modal").classList.remove("hidden"); };
    const closeSet = function () { $("settings-modal").classList.add("hidden"); };
    if ($("btn-open-settings")) $("btn-open-settings").addEventListener("click", openSet);
    if ($("btn-chat-settings")) $("btn-chat-settings").addEventListener("click", openSet);
    if ($("btn-close-settings")) $("btn-close-settings").addEventListener("click", closeSet);
    if ($("btn-close-settings-x")) $("btn-close-settings-x").addEventListener("click", closeSet);
    if ($("settings-modal-backdrop")) $("settings-modal-backdrop").addEventListener("click", closeSet);
    if ($("btn-save-settings")) $("btn-save-settings").addEventListener("click", async function () {
      const body = {
        provider: $("setting-provider").value,
        model: $("setting-model").value,
        base_url: $("setting-base-url").value,
        temperature: Number($("setting-temperature").value),
        max_tool_rounds: Number($("setting-max-rounds").value),
      };
      if ($("setting-api-key").value.trim()) body.api_key = $("setting-api-key").value.trim();
      const res = await apiJson("/api/workbench/settings", { method: "POST", body: body });
      if (res.ok && res.data.ok) {
        $("setting-api-key").value = "";
        showToast("模型配置已保存", "success");
        closeSet();
        await refreshState();
      } else {
        showToast("保存失败：" + ((res.data && res.data.error) || "参数错误"), "error");
      }
    });
    if ($("btn-test-settings")) $("btn-test-settings").addEventListener("click", async function () {
      const body = {
        provider: $("setting-provider").value,
        model: $("setting-model").value,
        base_url: $("setting-base-url").value,
      };
      if ($("setting-api-key").value.trim()) body.api_key = $("setting-api-key").value.trim();
      const res = await apiJson("/api/workbench/settings/test", { method: "POST", body: body });
      const fb = $("settings-feedback");
      if (fb) {
        fb.classList.remove("hidden");
        fb.textContent = (res.data && (res.data.message || res.data.error)) || "测试完成";
      }
    });

    // Command Palette & Lightbox
    const openPal = function () {
      $("command-palette").classList.remove("hidden");
      renderPaletteItems("");
      if ($("palette-input")) { $("palette-input").value = ""; $("palette-input").focus(); }
    };
    if ($("btn-open-palette")) $("btn-open-palette").addEventListener("click", openPal);
    if ($("palette-backdrop")) $("palette-backdrop").addEventListener("click", function () { $("command-palette").classList.add("hidden"); });
    if ($("palette-input")) $("palette-input").addEventListener("input", function () { renderPaletteItems($("palette-input").value); });

    const closeLb = function () { $("sketch-lightbox").classList.add("hidden"); };
    if ($("btn-close-lightbox")) $("btn-close-lightbox").addEventListener("click", closeLb);
    if ($("sketch-lightbox-backdrop")) $("sketch-lightbox-backdrop").addEventListener("click", closeLb);

    document.addEventListener("keydown", function (ev) {
      if (ev.ctrlKey && ev.key.toLowerCase() === "k") { ev.preventDefault(); openPal(); }
      if (ev.key === "Escape") {
        $("command-palette").classList.add("hidden");
        $("settings-modal").classList.add("hidden");
        $("sketch-lightbox").classList.add("hidden");
      }
      if (ev.altKey && ["1", "2", "3", "4"].indexOf(ev.key) >= 0) {
        ev.preventDefault();
        switchView(["chat", "tools", "monitor", "studio"][Number(ev.key) - 1]);
      }
    });
  }

  window.GodotWorkbenchBridge = {
    switchView: switchView,
    showToast: showToast,
    refreshState: refreshState,
    openLightbox: function (url, caption) {
      const lb = $("sketch-lightbox");
      const img = $("sketch-lightbox-img");
      const cap = $("sketch-lightbox-caption");
      if (img) img.src = url;
      if (cap) cap.textContent = caption || "视觉 QA 预览";
      if (lb) lb.classList.remove("hidden");
    },
    sendStudioToChat: function (promptText, attachmentInfo) {
      if (attachmentInfo) state.pendingAttachments.push(attachmentInfo);
      renderAttachmentChips();
      switchView("chat");
      sendChatMessage(promptText || "请核验当前创作工坊草图并执行构建建议");
    },
  };

  async function boot() {
    bindEvents();
    await Promise.all([refreshState(), loadToolCatalog(), loadMcpSnippets(), refreshEvents()]);
    appendChatMessage(
      "assistant",
      "欢迎使用 Godot Agent Harness 桌面 AI 工作台！当前处于免 Key 离线演练与双模（2D/3D）创作模式，请点击上方演练胶囊或前往「创作工坊 (2D/3D)」设计场景。"
    );
    state.pollTimer = setInterval(function () {
      if (state.pollEnabled) refreshEvents();
    }, 2000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
