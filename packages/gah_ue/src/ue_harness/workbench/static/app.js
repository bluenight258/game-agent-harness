/* UE5 Agent Harness 桌面工作台前端逻辑（ES2020 原生零依赖，安全 DOM 构造，兼容 QtWebEngineView） */
"use strict";

(function () {
  const SESSION_ID = "default";
  const LAYER_META = [
    { id: "L1", title: "L1 Schema 校验" },
    { id: "L2A", title: "L2A RiskGate 风险" },
    { id: "L2B", title: "L2B Budget 预算" },
    { id: "L3", title: "L3 Serial 串行" },
    { id: "L4", title: "L4 Tx + 回读Diff" },
  ];

  const PROVIDER_PRESETS = {
    mock: {
      provider: "mock_demo",
      base_url: "",
      model: "mock-ue5-harness",
    },
    openai: {
      provider: "openai_compat",
      base_url: "https://api.openai.com/v1",
      model: "gpt-4o-mini",
    },
    deepseek: {
      provider: "openai_compat",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
    },
    ollama: {
      provider: "openai_compat",
      base_url: "http://127.0.0.1:11434/v1",
      model: "",
    },
    gemini: {
      provider: "gemini",
      base_url: "https://generativelanguage.googleapis.com",
      model: "gemini-2.5-flash",
    },
  };

  const state = {
    activeView: "workspace",
    backendMode: "sim",
    workbenchPort: 8766,
    systemToolsPort: 8765,
    settings: null,
    tokenStats: null,
    pendingApprovals: [],
    manualPendingApproval: null,
    chatBusy: false,
    chatRecords: [],
    catalog: null,
    selectedTool: null,
    mcpSnippet: null,
    mcpTab: "http",
    mcpClient: "agy",
    events: [],
    seenEventIds: new Set(),
    lastEventId: 0,
    pollingEnabled: true,
    pollTimer: null,
    pollInFlightPromise: null,
    pollEpoch: 0,
    auditDirty: false,
    visibilityPollBound: false,
    eventFilter: "all",
    ablationData: null,
    lastGuardrailSource: "",
    lastGuardrailTool: "",
    riskFilter: "all",
    allToolsetsExpanded: false,
    toastTimer: null,
    thinkingTimer: null,
    thinkingStartMs: 0,
    lastManualResult: null,
    paletteOpen: false,
    paletteItems: [],
    paletteIndex: 0,
    pendingChatAttachments: [],
  };

  function fx() {
    return window.UE5WorkbenchFX || null;
  }

  function renderJsonSafe(preNode, objOrText) {
    const engine = fx();
    if (engine && typeof engine.renderHighlightedJson === "function") {
      engine.renderHighlightedJson(preNode, objOrText);
      return;
    }
    if (preNode) {
      preNode.textContent = typeof objOrText === "string" ? objOrText : formatJson(objOrText);
    }
  }

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function svgEl(tag, attrs, text) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        node.setAttribute(key, String(attrs[key]));
      });
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function buildQueryUrl(basePath, params) {
    const qs = new URLSearchParams();
    Object.keys(params || {}).forEach(function (k) {
      if (params[k] !== undefined && params[k] !== null) {
        qs.set(k, String(params[k]));
      }
    });
    const encoded = qs.toString();
    return encoded ? basePath + "?" + encoded : basePath;
  }

  function formatJson(obj) {
    try {
      return JSON.stringify(obj, null, 2);
    } catch (_err) {
      return String(obj);
    }
  }

  function formatTime(isoText) {
    if (!isoText) {
      return "--:--:--";
    }
    const d = new Date(isoText);
    if (Number.isNaN(d.getTime())) {
      return String(isoText);
    }
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    return hh + ":" + mm + ":" + ss;
  }

  function formatPercent(ratio) {
    const num = Number(ratio);
    if (!Number.isFinite(num)) {
      return "0.0%";
    }
    return (num * 100).toFixed(1) + "%";
  }

  function providerDisplayName(provider) {
    if (provider === "openai_compat") {
      return "OpenAI 兼容";
    }
    if (provider === "gemini") {
      return "Gemini REST";
    }
    return "Mock 免 Key 演练";
  }

  function sourceDisplayName(source) {
    if (source === "external_mcp") {
      return "external_mcp (agy)";
    }
    if (source === "workbench_chat") {
      return "内置对话代理";
    }
    if (source === "workbench_manual") {
      return "工具演练台";
    }
    if (source === "workbench_studio") {
      return "创作工坊直出";
    }
    if (source === "workbench_runtime") {
      return "工作台运行时";
    }
    return source || "system";
  }

  async function apiRequest(url, options) {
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
    } catch (_err) {
      data = { ok: false, error: "服务端返回了非 JSON 响应 (HTTP " + resp.status + ")" };
    }
    return { status: resp.status, ok: resp.ok, data: data };
  }

  function showToast(message, kind, actionObj) {
    const toast = $("global-toast");
    const textNode = $("global-toast-text");
    const actionBtn = $("btn-toast-action");
    const prog = $("toast-progress");
    if (!toast || !textNode) {
      return;
    }
    if (state.toastTimer) {
      clearTimeout(state.toastTimer);
      state.toastTimer = null;
    }
    toast.classList.remove("hidden", "info", "success");
    if (kind === "info" || kind === "success") {
      toast.classList.add(kind);
    }
    textNode.textContent = message;

    if (actionBtn) {
      if (actionObj && actionObj.label && typeof actionObj.onClick === "function") {
        actionBtn.textContent = String(actionObj.label);
        actionBtn.classList.remove("hidden");
        actionBtn.onclick = function () {
          // 先收起当前提示条再执行回调，避免回调内新弹出的提示被 finally 误关闭
          hideToast();
          actionObj.onClick();
        };
      } else {
        actionBtn.classList.add("hidden");
        actionBtn.onclick = null;
      }
    }

    const autoMs = actionObj ? 8000 : kind === "info" || kind === "success" ? 5500 : 8500;
    if (prog) {
      prog.classList.remove("running");
      prog.style.animationDuration = autoMs + "ms";
      void prog.offsetWidth;
      prog.classList.add("running");
    }
    state.toastTimer = setTimeout(function () {
      hideToast();
    }, autoMs);
  }

  function hideToast() {
    if (state.toastTimer) {
      clearTimeout(state.toastTimer);
      state.toastTimer = null;
    }
    const toast = $("global-toast");
    if (toast) {
      toast.classList.add("hidden");
    }
  }

  /* =========================================================
     五层安全护栏推导与渲染
  ========================================================= */
  function mapLayerStatus(rawStatus) {
    if (rawStatus === "passed" || rawStatus === "PASS") {
      return { cls: "pass", text: "PASS" };
    }
    if (rawStatus === "failed" || rawStatus === "BLOCKED") {
      return { cls: "blocked", text: "BLOCKED" };
    }
    if (rawStatus === "skipped" || rawStatus === "SKIPPED") {
      return { cls: "skipped", text: "SKIPPED" };
    }
    return { cls: "idle", text: "IDLE" };
  }

  function deriveLayersFromEntry(entry) {
    if (entry && Array.isArray(entry.layers) && entry.layers.length === 5) {
      return entry.layers;
    }
    const meta = (entry && entry.meta_tool) || "";
    const success = Boolean(entry && entry.success);
    const tier = (entry && entry.risk_tier) || "READ";
    const err = entry && entry.error && typeof entry.error === "object" ? entry.error : {};
    const code = err.code || "";
    const layerName = err.layer || "";
    const msg = err.message || (typeof (entry && entry.error) === "string" ? entry.error : "");

    if (meta === "list_toolsets" || meta === "describe_toolsets" || meta === "describe_tools") {
      if (success) {
        return [
          { id: "L1", status: "passed", detail: "元工具 " + meta + " 校验通过" },
          { id: "L2A", status: "passed", detail: "Tier=READ" },
          { id: "L2B", status: "skipped", detail: "目录发现不消耗执行步数" },
          { id: "L3", status: "skipped", detail: "只读目录查询" },
          { id: "L4", status: "skipped", detail: "无引擎状态变更" },
        ];
      }
      return [
        { id: "L1", status: "failed", detail: (code ? code + ": " : "") + msg },
        { id: "L2A", status: "skipped", detail: "被 L1 拦截" },
        { id: "L2B", status: "skipped", detail: "被 L1 拦截" },
        { id: "L3", status: "skipped", detail: "被 L1 拦截" },
        { id: "L4", status: "skipped", detail: "被 L1 拦截" },
      ];
    }

    if (success) {
      const ver = entry && entry.verification;
      return [
        { id: "L1", status: "passed", detail: "信封与坐标系检查通过" },
        { id: "L2A", status: "passed", detail: "Tier=" + tier },
        { id: "L2B", status: "passed", detail: "step=" + (entry.step_index !== undefined ? entry.step_index : "-") },
        { id: "L3", status: "passed", detail: "Game Thread FIFO 串行" },
        {
          id: "L4",
          status: "passed",
          detail: ver ? "已验证 (" + (ver.transaction_label || "tx") + ")" : "串行执行完成",
        },
      ];
    }

    const detail = (code ? code + ": " : "") + (msg || "执行被拦截");
    const l1Codes = [
      "INVALID_TOOL_NAME",
      "INVALID_PARAMS",
      "HIDDEN_SYSTEM_TOOL_FORBIDDEN",
      "UNKNOWN_TOOL",
      "UNKNOWN_META_TOOL",
      "INVALID_SCHEMA",
      "NON_LOOPBACK_ENDPOINT",
      "BANNED_API_EDITOR_LEVEL_LIBRARY",
      "LEFT_HAND_COORDINATE_VIOLATION",
      "NON_FINITE_NUMBER",
    ];
    const l2bCodes = [
      "MAX_STEPS_EXCEEDED",
      "MAX_TOKENS_EXCEEDED",
      "MAX_COST_EXCEEDED",
      "CIRCUIT_BREAKER_OPEN",
      "INVALID_TIMEOUT",
    ];
    const l2aCodes = [
      "RISK_GATE_BLOCKED",
      "SOURCE_OUTSIDE_LOCK",
      "DESTRUCTIVE_APPROVAL_REQUIRED",
      "PIE_PERSISTENCE_BLOCKED",
      "UNSAFE_ACTION_OVERRIDE",
      "INVALID_PATH_NUL_BYTE",
      "INVALID_PATH_CONTROL_CHAR",
    ];
    const l3Codes = ["CONCURRENT_CALL_VIOLATION", "SERIAL_SCHEDULER_ERROR"];

    if (layerName === "SchemaValidator" || l1Codes.includes(code)) {
      return [
        { id: "L1", status: "failed", detail: detail },
        { id: "L2A", status: "skipped", detail: "被 L1 拦截" },
        { id: "L2B", status: "skipped", detail: "被 L1 拦截" },
        { id: "L3", status: "skipped", detail: "被 L1 拦截" },
        { id: "L4", status: "skipped", detail: "被 L1 拦截" },
      ];
    }
    if (layerName === "BudgetGuard" || l2bCodes.includes(code)) {
      return [
        { id: "L1", status: "passed", detail: "校验通过" },
        { id: "L2A", status: "skipped", detail: "被 L2B 拦截" },
        { id: "L2B", status: "failed", detail: detail },
        { id: "L3", status: "skipped", detail: "被 L2B 拦截" },
        { id: "L4", status: "skipped", detail: "被 L2B 拦截" },
      ];
    }
    if (layerName === "RiskGate" || l2aCodes.includes(code)) {
      return [
        { id: "L1", status: "passed", detail: "校验通过" },
        { id: "L2A", status: "failed", detail: detail },
        { id: "L2B", status: "passed", detail: "预算预检通过" },
        { id: "L3", status: "skipped", detail: "被 L2A 拦截" },
        { id: "L4", status: "skipped", detail: "被 L2A 拦截" },
      ];
    }
    if (layerName === "SerialDispatcher" || l3Codes.includes(code)) {
      return [
        { id: "L1", status: "passed", detail: "校验通过" },
        { id: "L2A", status: "passed", detail: "Tier=" + tier },
        { id: "L2B", status: "passed", detail: "预算预检通过" },
        { id: "L3", status: "failed", detail: detail },
        { id: "L4", status: "skipped", detail: "被 L3 拦截" },
      ];
    }
    return [
      { id: "L1", status: "passed", detail: "校验通过" },
      { id: "L2A", status: "passed", detail: "Tier=" + tier },
      { id: "L2B", status: "passed", detail: "预算检查通过" },
      { id: "L3", status: "passed", detail: "FIFO Game Thread" },
      { id: "L4", status: "failed", detail: detail },
    ];
  }

  function renderGuardrailPipeline(layers, toolLabel, sourceLabel) {
    if (!Array.isArray(layers) || layers.length === 0) {
      return;
    }
    const sourceBadge = $("guardrail-source-badge");
    const lastToolNode = $("guardrail-last-tool");
    if (sourceBadge && sourceLabel) {
      sourceBadge.textContent = sourceDisplayName(sourceLabel);
    }
    if (lastToolNode && toolLabel) {
      lastToolNode.textContent = toolLabel;
    }

    const byId = {};
    layers.forEach(function (item) {
      if (item && item.id) {
        byId[item.id] = item;
      }
    });

    let hasBlocked = false;
    LAYER_META.forEach(function (meta, idx) {
      const card = $("layer-card-" + meta.id);
      const statusNode = $("layer-status-" + meta.id);
      const detailNode = $("layer-detail-" + meta.id);
      const item = byId[meta.id];
      if (!card || !statusNode || !detailNode || !item) {
        return;
      }
      const mapped = mapLayerStatus(item.status);
      if (mapped.cls === "blocked") {
        hasBlocked = true;
      }
      card.classList.remove("idle", "pass", "blocked", "skipped", "pulse-scan", "pulse-shake");
      card.classList.add(mapped.cls);
      statusNode.textContent = mapped.text;
      detailNode.textContent = item.detail || meta.title;

      // 逐层光波扫描动效
      void card.offsetWidth;
      card.style.animationDelay = idx * 45 + "ms";
      card.classList.add(mapped.cls === "blocked" ? "pulse-shake" : "pulse-scan");
    });

    const engine = fx();
    if (engine) {
      engine.pulseConduit(hasBlocked);
      if (sourceLabel === "external_mcp") {
        engine.pushTelemetrySpike("external");
      } else {
        engine.pushTelemetrySpike(hasBlocked ? "blocked" : "pass");
      }
    }
  }

  function renderMiniLayers(layers) {
    const wrap = el("div", "mini-layers");
    (layers || []).forEach(function (layer) {
      const mapped = mapLayerStatus(layer.status);
      const pill = el("span", "mini-layer-pill " + mapped.cls, layer.id + ":" + mapped.text);
      pill.title = layer.detail || "";
      wrap.appendChild(pill);
    });
    return wrap;
  }

  function buildDiffBox(entry) {
    const ver = entry && entry.verification;
    const errDetails = entry && entry.error && entry.error.details ? entry.error.details : null;
    if (ver && typeof ver === "object") {
      const box = el("div", "diff-box" + (ver.rolled_back ? " rollback" : ""));
      const lines = [
        "写后回读校验 (" + (ver.transaction_label || "Transaction") + ") · verified=" + Boolean(ver.verified) +
          (ver.rolled_back ? " · 已自动回滚 (rolled_back=true)" : ""),
        "对象/属性: " + (ver.object_path || "-") + " -> " + (ver.property_name || "-"),
        "Before -> After: " + JSON.stringify(ver.before) + " -> " + JSON.stringify(ver.after),
      ];
      if (ver.diff && Object.keys(ver.diff).length > 0) {
        lines.push("Diff: " + JSON.stringify(ver.diff));
      }
      box.textContent = lines.join("\n");
      return box;
    }
    if (errDetails && (errDetails.before !== undefined || errDetails.after !== undefined)) {
      const box = el("div", "diff-box rollback");
      box.textContent =
        "写后回读异常拦截 (" + (entry.error.code || "SILENT_NO_OP") + ")\n" +
        "Before -> After: " + JSON.stringify(errDetails.before) + " -> " + JSON.stringify(errDetails.after) +
        (errDetails.rolled_back !== undefined ? "\n自动回滚: " + String(errDetails.rolled_back) : "") +
        (errDetails.tx_id ? " · tx_id=" + String(errDetails.tx_id) : "");
      return box;
    }
    return null;
  }

  /* =========================================================
     顶部状态栏 & 端口健康灯 & 后端切换
  ========================================================= */
  function updatePortChip(chipId, info, defaultLabel, extraText) {
    const chip = $(chipId);
    if (!chip) {
      return;
    }
    const dot = chip.querySelector(".port-dot");
    if (dot) {
      dot.classList.remove("online", "offline", "standby", "pending");
      if (info && info.reachable) {
        dot.classList.add("online");
      } else if (chipId === "port-30010" || chipId === "port-8000") {
        dot.classList.add(state.backendMode === "ue5_live" ? "offline" : "standby");
      } else {
        dot.classList.add("offline");
      }
    }
    if (info) {
      const statusTxt = info.reachable ? "在线 (" + info.latency_ms + " ms)" : "未连接 (" + (info.detail || "离线") + ")";
      const httpTxt = info.http_status !== null && info.http_status !== undefined ? " · HTTP " + info.http_status : "";
      chip.title =
        defaultLabel +
        " [127.0.0.1:" +
        info.port +
        " / " +
        info.protocol +
        "] - " +
        statusTxt +
        httpTxt +
        (extraText ? " | " + extraText : "");
    }
  }

  function applyStateSnapshot(snap) {
    if (!snap || typeof snap !== "object") {
      return;
    }
    state.backendMode = snap.backend_mode || "sim";
    state.workbenchPort = snap.workbench_port || 8766;
    state.systemToolsPort = snap.system_tools_port !== undefined ? Number(snap.system_tools_port) : 8765;
    state.settings = snap.settings || state.settings;
    state.tokenStats = snap.token_stats || state.tokenStats;
    state.pendingApprovals = Array.isArray(snap.pending_approvals) ? snap.pending_approvals : [];

    // 4 盏端口健康灯
    const portsObj = snap.ports && snap.ports.ports ? snap.ports.ports : {};
    const rcOnline = Boolean(portsObj.remote_control_http && portsObj.remote_control_http.reachable);
    state.rcOnline = rcOnline;

    // 后端模式按钮高亮
    const simBtn = $("btn-backend-sim");
    const liveBtn = $("btn-backend-live");
    if (simBtn && liveBtn) {
      simBtn.classList.toggle("active", state.backendMode === "sim");
      simBtn.setAttribute("aria-pressed", state.backendMode === "sim" ? "true" : "false");
      liveBtn.classList.toggle("active", state.backendMode === "ue5_live");
      liveBtn.setAttribute("aria-pressed", state.backendMode === "ue5_live" ? "true" : "false");
    }
    if (window.UE5Studio && typeof window.UE5Studio.syncBackendMode === "function") {
      window.UE5Studio.syncBackendMode(state.backendMode, rcOnline);
    }

    const connPill = $("btn-ue-conn-pill");
    const connDot = $("ue-conn-pill-dot");
    const connTxt = $("ue-conn-pill-text");
    if (connPill && connDot && connTxt) {
      const isLiveNow = state.backendMode === "ue5_live" && rcOnline;
      const isBooting = state.backendMode === "ue5_live" && !rcOnline;
      connPill.classList.toggle("is-live", isLiveNow);
      connDot.className = "port-dot " + (isLiveNow ? "online" : rcOnline || isBooting ? "pending" : "offline");
      connTxt.textContent = isLiveNow
        ? "UE5 已连接"
        : rcOnline
          ? "UE5 可连接"
          : isBooting
            ? "等待 UE5 启动..."
            : "本地仿真";
    }
    updatePortChip("port-8765", portsObj.system_tools, (state.systemToolsPort || 8765) + " 系统通道");
    const mcpPortChip = $("port-8766");
    const mcpPortLbl = mcpPortChip?.querySelector?.(".port-label");
    if (mcpPortLbl) mcpPortLbl.textContent = state.workbenchPort + " MCP网关";
    updatePortChip(
      "port-8766",
      {
        port: state.workbenchPort,
        protocol: "http+mcp",
        reachable: true,
        http_status: 200,
        latency_ms: 0.2,
      },
      state.workbenchPort + " 工作台 & MCP 网关"
    );
    const wsInfo = portsObj.remote_control_ws;
    const wsExtra = wsInfo ? "30020 WS: " + (wsInfo.reachable ? "在线" : "未连接") : "";
    updatePortChip("port-30010", portsObj.remote_control_http, "30010 UE Remote Control", wsExtra);
    updatePortChip("port-8000", portsObj.ue5_mcp, "8000 UE 编辑器内 MCP");

    // 预算步数徽标 + 侧栏水位条（工作台默认无上限，max_steps >= 100000 时直接显示无上限）
    const budget = snap.budget || {};
    const usedSteps = Number(budget.steps_used || 0);
    const maxSteps = Math.max(1, Number(budget.max_steps || 1000000));
    const isUnlimitedBudget = maxSteps >= 100000;
    const ratioPct = isUnlimitedBudget ? 0 : Math.min(100, Math.round((usedSteps / maxSteps) * 100));
    const budgetBadge = $("badge-budget");
    if (budgetBadge) {
      const circuitText = budget.circuit_open ? " · 熔断开启" : "";
      budgetBadge.textContent = isUnlimitedBudget
        ? "工具调用 " + usedSteps + " 次 · 无上限" + circuitText
        : "步数 " + usedSteps + "/" + maxSteps + circuitText;
      budgetBadge.classList.toggle("fail", Boolean(budget.circuit_open));
    }
    const sbBudgetText = $("sidebar-budget-text");
    if (sbBudgetText) {
      sbBudgetText.textContent = isUnlimitedBudget
        ? usedSteps + " 次 · 无上限"
        : usedSteps + " / " + maxSteps + " (" + ratioPct + "%)";
    }
    const sbBudgetFill = $("sidebar-budget-fill");
    if (sbBudgetFill) {
      sbBudgetFill.style.width = ratioPct + "%";
      sbBudgetFill.classList.remove("warn", "danger");
      if (budget.circuit_open || (!isUnlimitedBudget && ratioPct >= 85)) {
        sbBudgetFill.classList.add("danger");
      } else if (!isUnlimitedBudget && ratioPct >= 60) {
        sbBudgetFill.classList.add("warn");
      }
    }

    // Token 节省徽标与环形仪
    if (state.tokenStats) {
      const pctNum = Number(state.tokenStats.savings_percent || 91.9);
      const pct = pctNum.toFixed(1);
      const tokenBadge = $("badge-token-savings");
      if (tokenBadge) {
        tokenBadge.textContent = "Token 节省 " + pct + "%";
      }
      const ringArc = $("economy-ring-arc");
      if (ringArc) {
        const circumference = 2 * Math.PI * 22;
        ringArc.style.strokeDashoffset = String((circumference * (1 - pctNum / 100)).toFixed(2));
      }
      const ringText = $("economy-ring-text");
      if (ringText) {
        ringText.textContent = pct + "%";
      }
      const chatTokenSummary = $("chat-token-summary");
      if (chatTokenSummary) {
        chatTokenSummary.textContent =
          state.tokenStats.meta_tool_count +
          " 元工具 " +
          state.tokenStats.meta_schema_tokens +
          " tokens vs " +
          state.tokenStats.flat_tool_count +
          " 扁平工具 " +
          state.tokenStats.flat_schema_tokens +
          " tokens (节省 " +
          pct +
          "%)";
      }
    }

    // Provider 徽标
    if (state.settings) {
      const provBadge = $("chat-provider-badge");
      if (provBadge) {
        provBadge.textContent = providerDisplayName(state.settings.provider) + " · " + (state.settings.model || "");
      }
      const model = $("model-name");
      if (model) {
        model.textContent = state.settings.provider === "mock_demo" ? "配置模型 · 演示" : state.settings.model || providerDisplayName(state.settings.provider);
        model.parentElement.title = "点击配置大模型 API Key · " + (provBadge?.textContent || model.textContent);
      }
    }

    // 待审批数量红点、内联审批卡与背景情绪光温
    const count = state.pendingApprovals.length;
    const navBadge = $("nav-approval-badge");
    if (navBadge) {
      navBadge.textContent = String(count);
      navBadge.classList.toggle("hidden", count === 0);
    }
    const engine = fx();
    if (engine) {
      engine.setBackendMood(state.backendMode);
      engine.setAlertMood(count > 0);
    }
    renderPendingApprovalCard();
  }

  // 按实际换行后的位置计算边界，兼容窄窗口及系统缩放。
  function fitTopbarPopover(panel) {
    if (!panel || panel.classList.contains("hidden")) return;
    panel.style.right = "0px";
    const rect = panel.getBoundingClientRect();
    const edge = 12;
    const right = Math.max(edge, document.documentElement.clientWidth - rect.width - edge);
    const left = Math.max(edge, Math.min(rect.left, right));
    panel.style.right = (rect.left - left) + "px";
    panel.style.maxHeight = Math.max(0, window.innerHeight - rect.top - edge) + "px";
  }

  function bindTopbarPopovers() {
    const fit = () => {
      fitTopbarPopover($("ue-conn-popover"));
      fitTopbarPopover($("studio-draft-menu"));
    };
    window.addEventListener("resize", fit);
    if (window.ResizeObserver) {
      const observer = new window.ResizeObserver(fit);
      for (const selector of [".topbar", ".topbar-controls", ".scene-picker", ".studio-draft-tools", ".ue-conn-wrap"]) {
        const target = document.querySelector(selector);
        if (target) observer.observe(target);
      }
    }
    $("btn-appearance-menu")?.addEventListener("click", function () {
      if ($("appearance-popover")?.classList.contains("hidden")) {
        window.UE5Studio?.closeStudioPopovers?.();
        window.UE5WorkbenchBridge.closeGlobalPopovers();
      }
    }, true);
  }

  let workbenchDisconnected = false;
  function markWorkbenchDisconnected() {
    workbenchDisconnected = true;
    document.body?.setAttribute?.("data-disconnected", "");
    const pill = $("btn-ue-conn-pill");
    if (pill) pill.classList.remove("is-live");
    const dot = $("ue-conn-pill-dot");
    if (dot) dot.className = "port-dot offline";
    const label = $("ue-conn-pill-text");
    if (label) label.textContent = "工作台断连";
    updatePortChip("port-8766", { reachable: false, port: state.workbenchPort, protocol: "http+mcp" }, "工作台断连");
  }

  async function refreshState() {
    try {
      const res = await apiRequest("/api/workbench/state");
      if (res.ok && res.data && res.data.ok) {
        const reconnected = workbenchDisconnected;
        workbenchDisconnected = false;
        document.body?.removeAttribute?.("data-disconnected");
        applyStateSnapshot(res.data);
        if (reconnected) window.UE5Studio?.onWorkbenchReconnect?.();
      } else {
        markWorkbenchDisconnected();
      }
    } catch (_err) {
      markWorkbenchDisconnected();
    }
  }

  async function switchBackend(targetMode) {
    if (state.switchingBackend) return;
    state.switchingBackend = true;
    const simBtn = $("btn-backend-sim");
    const liveBtn = $("btn-backend-live");
    if (simBtn) simBtn.disabled = true;
    if (liveBtn) liveBtn.disabled = true;
    try {
      const res = await apiRequest("/api/workbench/backend", {
        method: "POST",
        body: { mode: targetMode, force: false },
      });
      if (!res.ok || !res.data || !res.data.ok) {
        const errObj = (res.data && res.data.error) || {};
        const rawMsg = typeof errObj === "string" ? errObj
          : errObj.message || "无法连接到 127.0.0.1 UE 5.8.4 实机端口 (30010/8000)";
        const friendlyMsg = /HTTPConnectionPool|ConnectionRefused|timed out|Max retries exceeded/i.test(rawMsg)
          ? "未检测到本机 UE 5.8.4（30010 端口未就绪），请先打开 UE5 编辑器。"
          : rawMsg.slice(0, 140);
        showToast("无法切换实机（仍保持 " + (state.backendMode === "ue5_live" ? "实机" : "本地仿真") + "）：" + friendlyMsg, "error");
      } else {
        showToast(
          "已切换至 " + (targetMode === "ue5_live" ? "UE 5.8.4 实机" : "Sim 仿真") + " 模式。",
          "success"
        );
      }
      await refreshState();
      await pollEvents();
    } catch (err) {
      showToast("后端切换异常：" + err.message, "error");
    } finally {
      state.switchingBackend = false;
      if (simBtn) simBtn.disabled = false;
      if (liveBtn) liveBtn.disabled = false;
    }
  }

  /* =========================================================
     视图导航切换（合并「创作工坊 + AI 对话」为默认主协作台）
  ========================================================= */
  function normalizeViewName(rawView) {
    if (rawView === "tools" || rawView === "monitor") {
      return rawView;
    }
    return "workspace";
  }

  function switchView(viewName, opts) {
    if (!viewName) return;
    const resolved = normalizeViewName(viewName);
    // 编辑器模式下从命令面板或快捷键切往工具台/监控台时，自动开启开发者模式防无侧边栏困死
    if (resolved !== "workspace" && !document.body.classList.contains("dev-mode")) {
      const devBtn = $("btn-dev-mode-toggle");
      if (devBtn) devBtn.click();
    }
    const apply = function () {
      state.activeView = resolved;
      document.querySelectorAll(".nav-tab").forEach(function (btn) {
        btn.classList.toggle("active", btn.dataset.view === resolved);
      });
      document.querySelectorAll(".view-pane").forEach(function (pane) {
        pane.classList.toggle("active", pane.id === "view-" + resolved);
      });
      const engine = fx();
      if (engine) {
        engine.hideChartTooltip();
        if (typeof engine.onViewSwitched === "function") {
          engine.onViewSwitched();
        }
        window.requestAnimationFrame(engine.syncAllSliders);
      }
    };

    const engine = fx();
    if (engine && !(opts && opts.immediate) && state.activeView !== resolved) {
      engine.withViewTransition(apply);
    } else {
      apply();
    }

    if (resolved === "tools" && !state.catalog) {
      loadCatalog();
    } else if (resolved === "monitor") {
      if (state.auditDirty) {
        renderAuditEvents();
      }
      loadMcpSnippet();
      refreshSystemLogs();
      pollEvents();
      setTimeout(function () {
        const eng = fx();
        if (eng) eng.syncAllSliders();
      }, 60);
    } else if (resolved === "workspace") {
      if (window.UE5Studio && typeof window.UE5Studio.onActivated === "function") {
        window.UE5Studio.onActivated();
      }
      setTimeout(function () {
        const eng = fx();
        if (eng) eng.syncAllSliders();
      }, 60);
    }
  }

  /* =========================================================
     视图 1：AI 对话工作台 + ASK 人工审批卡片
  ========================================================= */
  function extractApprovalPaths(approval) {
    const args = approval && approval.arguments ? approval.arguments : {};
    const paths = [];
    if (Array.isArray(args.asset_paths)) {
      args.asset_paths.forEach(function (p) {
        paths.push(String(p));
      });
    }
    ["actor_path", "object_path", "file_path", "package_path", "level_path"].forEach(function (k) {
      if (typeof args[k] === "string" && args[k].trim()) {
        paths.push(args[k].trim());
      }
    });
    if (paths.length === 0) {
      paths.push("(请核对右侧参数快照，批次数: " + (approval.batch_count || 1) + ")");
    }
    return paths;
  }

  function renderPendingApprovalCard() {
    const card = $("chat-approval-card");
    if (!card) {
      return;
    }
    const approval = state.pendingApprovals[0] || null;
    if (!approval) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    $("approval-tool-name").textContent = approval.tool_name || "unknown_tool";
    $("approval-id-badge").textContent = approval.approval_id || "";
    $("approval-meta-badge").textContent =
      "来源: " + sourceDisplayName(approval.source) + " · 批次数: " + (approval.batch_count || 1);
    $("approval-reason").textContent =
      approval.reason || "高危操作触发 Layer 2A DESTRUCTIVE_APPROVAL_REQUIRED 门禁，等待人工确认。";

    const listNode = $("approval-paths-list");
    listNode.replaceChildren();
    extractApprovalPaths(approval).forEach(function (itemPath) {
      listNode.appendChild(el("li", "", itemPath));
    });
    renderJsonSafe($("approval-args-preview"), approval.arguments || {});
  }

  function renderChatTracePanel(toolTrace) {
    const details = el("details", "trace-panel");
    const okCount = toolTrace.filter(function (t) {
      return Boolean(t.success);
    }).length;
    const failCount = toolTrace.length - okCount;
    const summaryText =
      "工具调用轨迹：" +
      toolTrace.length +
      " 步（通过 " +
      okCount +
      (failCount > 0 ? " / 拦截 " + failCount : "") +
      "）— 点击展开五层护栏与回读详情";
    details.appendChild(el("summary", "trace-summary", summaryText));

    const list = el("div", "trace-list");
    toolTrace.forEach(function (entry) {
      const card = el("div", "trace-item " + (entry.success ? "is-pass" : "is-fail"));
      const head = el("div", "trace-item-head");
      const titleWrap = el("div", "trace-item-title");

      const statusBadge = el(
        "span",
        "status-pill " + (entry.success ? "pass" : "fail"),
        entry.success ? "PASS" : "BLOCKED"
      );
      titleWrap.appendChild(statusBadge);
      titleWrap.appendChild(el("strong", "", entry.tool_name || entry.meta_tool || "tool"));
      if (entry.meta_tool && entry.meta_tool !== entry.tool_name) {
        titleWrap.appendChild(el("span", "mono-badge", entry.meta_tool));
      }
      if (entry.risk_tier) {
        titleWrap.appendChild(el("span", "mono-badge", entry.risk_tier));
      }
      if (entry.duration_ms !== null && entry.duration_ms !== undefined) {
        titleWrap.appendChild(el("span", "muted-note mono-num", entry.duration_ms + " ms"));
      }
      head.appendChild(titleWrap);
      head.appendChild(renderMiniLayers(deriveLayersFromEntry(entry)));
      card.appendChild(head);

      const diffBox = buildDiffBox(entry);
      if (diffBox) {
        card.appendChild(diffBox);
      }

      const rawDetails = el("details", "raw-json-details");
      rawDetails.appendChild(el("summary", "", "展开原始参数与观测 JSON"));
      const rawPre = el("pre", "code-block compact");
      const rawPayload = {
        arguments: entry.arguments || {},
        data: entry.data,
        error: entry.error,
        advisories: entry.advisories || [],
      };
      rawDetails.addEventListener("toggle", function () {
        if (rawDetails.open && !rawPre.dataset.rendered) {
          rawPre.dataset.rendered = "1";
          renderJsonSafe(rawPre, rawPayload);
        }
      });
      rawDetails.appendChild(rawPre);
      card.appendChild(rawDetails);
      list.appendChild(card);
    });
    details.appendChild(list);
    return details;
  }

  const HERO_SCENARIOS = [
    {
      title: "查询关卡与工具集",
      tag: "READ",
      tone: "",
      sub: "通过 Tool Search 4 元工具按需发现 16 个子系统",
      prompt: "查询当前关卡与工具集",
    },
    {
      title: "批量摆放 6 根柱子",
      tag: "L3+L4",
      tone: "emerald",
      sub: "单一 Undo 事务沿 X 轴生成 SM_Pillar 并回读坐标",
      prompt: "沿 X 轴摆放 6 根 SM_Pillar 柱子",
    },
    {
      title: "删除 12 个旧资产",
      tag: "ASK 审批",
      tone: "amber",
      sub: "触发 Layer 2A 高危拦截与一次性令牌人工放行",
      prompt: "删除 12 个旧资产（触发 ASK 审批）",
    },
    {
      title: "PIE 期间禁存盘",
      tag: "BLOCK",
      tone: "rose",
      sub: "演练 Play-In-Editor 状态阻断外部磁盘持久化",
      prompt: "演练 PIE 期间禁存盘拦截",
    },
    {
      title: "静默写检测与回滚",
      tag: "DIFF",
      tone: "violet",
      sub: "Write → Read-Back 捕获静默空操作并自动回滚",
      prompt: "演练静默写检测与回滚",
    },
    {
      title: "撤销上一笔事务",
      tag: "UNDO",
      tone: "",
      sub: "单步原子回退最近一次关卡 Actor 事务修改",
      prompt: "撤销上一笔事务 (Undo)",
    },
  ];

  /**
   * 构造紧凑版协作欢迎提示条：替代旧版占满整屏的 Hero 卡片，
   * 保证下方拉帘对话区在较小高度下也能一眼看到协作指引并留足上方白模画板面积。
   */
  function buildWelcomeHero() {
    const welcome = el("div", "collab-welcome-compact");
    const copy = el("div", "");
    copy.appendChild(el("strong", "", "画板 × AI 实时协作已就绪："));
    copy.appendChild(
      document.createTextNode(
        "直接输入中文指令修改上方白模（如“画一圈带门洞外墙”“加 4 根对称柱子和 2 个掩体”“把选中元素右移 200”“锁定全部墙体”），所有改动均支持 Ctrl+Z 一键撤销；拖拽上方分隔条可自由拉大画板或对话区。"
      )
    );
    welcome.appendChild(copy);
    return welcome;
  }

  /**
   * 渲染 AI 即时改画板回执卡片（安全 DOM 构造，严禁原始 HTML 字符串注入）：
   * 展示本轮改动摘要、受 locked 结构锁拦截的条目数，以及一键撤销按钮。
   */
  function renderAiStudioPatchCard(patch) {
    if (!patch || typeof patch !== "object") {
      return null;
    }
    const card = el("div", "ai-patch-card");
    const info = el("div", "ai-patch-info");
    const applied = Number(patch.applied_count ?? (Array.isArray(patch.ops) ? patch.ops.length : 0));
    const blocked = Number(patch.blocked_count || (Array.isArray(patch.blocked_ops) ? patch.blocked_ops.length : 0));
    const brief = document.body?.dataset?.layout === "studio" && !document.body.classList.contains("dev-mode");
    const count = patch.ops?.length || 0;
    const title = patch.pendingPreview ? count + " 项改动待确认" :
      applied ? "已应用 " + applied + " 项改动" : "画板未改动";
    info.appendChild(el("div", "ai-patch-title", title + (blocked ? " · 已拦截 " + blocked + " 项" : "")));
    if (patch.summary && (!brief || !applied)) {
      info.appendChild(el("div", "ai-patch-detail", String(patch.summary)));
    }
    if (blocked > 0 && Array.isArray(patch.blocked_ops)) {
      const reasons = patch.blocked_ops
        .slice(0, 3)
        .map(function (b) {
          return (b.id || "图元") + "：" + (b.reason || "受锁保护");
        })
        .join("；");
      info.appendChild(el("div", "ai-patch-blocked", "结构锁护栏拦截：" + reasons));
    }
    card.appendChild(info);

    if (applied > 0 && patch.undoToken) {
      const undoBtn = el("button", "btn btn-secondary btn-xs", "撤销本次画板改动");
      undoBtn.type = "button";
      undoBtn.addEventListener("click", function () {
        if (window.UE5Studio && typeof window.UE5Studio.undoLastAiPatch === "function") {
          const undone = window.UE5Studio.undoLastAiPatch(patch.undoToken);
          patch.undoToken = null;
          undoBtn.disabled = true;
          undoBtn.textContent = undone ? "已撤销 ✓" : "撤销已失效";
          if (undone) {
            patch.applied_count = 0;
            patch.summary = "已撤销本次改动。";
            renderChatMessages();
          }
        }
      });
      card.appendChild(undoBtn);
    }
    return card;
  }

  function isSafeSketchUrl(url) {
    return typeof url === "string" && /^\/api\/workbench\/studio\/sketches\/[A-Za-z0-9_.-]+\.png$/i.test(url) && !url.includes("..");
  }

  function isSafeLightboxUrl(url) {
    return (
      typeof url === "string" &&
      /^\/api\/workbench\/studio\/sketches\/(?:sketch|orbit)_[A-Za-z0-9_-]+\.(?:png|gif)$/i.test(url)
    );
  }

  function openLightbox(imgUrl, caption) {
    const modal = $("sketch-lightbox");
    const img = $("sketch-lightbox-img");
    const cap = $("sketch-lightbox-caption");
    if (!modal || !img || !isSafeLightboxUrl(imgUrl)) {
      return;
    }
    img.src = imgUrl;
    if (cap) {
      cap.textContent = caption || "草图放大预览";
    }
    modal.classList.remove("hidden");
  }

  function closeLightbox() {
    const modal = $("sketch-lightbox");
    const img = $("sketch-lightbox-img");
    if (modal) {
      modal.classList.add("hidden");
    }
    if (img) {
      img.removeAttribute("src");
    }
  }

  function normalizeAttachmentList(rawList) {
    if (!Array.isArray(rawList)) {
      return [];
    }
    const dedup = [];
    const seen = new Set();
    rawList.forEach(function (att) {
      if (!att || typeof att !== "object" || !att.sketch_id) {
        return;
      }
      const sid = String(att.sketch_id);
      if (seen.has(sid)) {
        return;
      }
      seen.add(sid);
      const url = isSafeSketchUrl(att.url)
        ? att.url
        : `/api/workbench/studio/sketches/${encodeURIComponent(att.filename || sid + ".png")}`;
      dedup.push({
        sketch_id: sid,
        filename: String(att.filename || sid + ".png"),
        url: url,
        width: Number(att.width || 0),
        height: Number(att.height || 0),
        mode: String(att.mode || "topdown_xy"),
        label: String(att.label || ""),
      });
    });
    return dedup.slice(-2);
  }

  function renderChatAttachmentStrip() {
    const strip = $("chat-attachment-strip");
    if (!strip) {
      return;
    }
    strip.replaceChildren();
    if (!Array.isArray(state.pendingChatAttachments) || state.pendingChatAttachments.length === 0) {
      strip.classList.add("hidden");
      return;
    }
    strip.classList.remove("hidden");
    state.pendingChatAttachments.forEach(function (att) {
      const card = el("div", "chat-att-chip");
      const thumb = document.createElement("img");
      thumb.className = "chat-att-chip-img";
      if (isSafeSketchUrl(att.url)) {
        thumb.src = att.url;
      }
      thumb.alt = att.filename || "草图缩略图";
      thumb.title = "点击放大查看草图";
      thumb.addEventListener("click", function () {
        openLightbox(att.url, (att.filename || "") + " (" + (att.mode || "topdown_xy") + ")");
      });
      card.appendChild(thumb);

      const meta = el("div", "chat-att-chip-meta");
      meta.appendChild(el("span", "chat-att-chip-name", att.filename || att.sketch_id));
      const modeTxt = att.mode === "elevation_xz" ? "立面 XZ" : "俯视 XY";
      const dimTxt = att.width && att.height ? att.width + "×" + att.height : "PNG";
      meta.appendChild(el("span", "chat-att-chip-sub", modeTxt + " · " + dimTxt));
      card.appendChild(meta);

      const rmBtn = el("button", "chat-att-chip-remove", "×");
      rmBtn.type = "button";
      rmBtn.setAttribute("aria-label", "移除草图附件");
      rmBtn.title = "移除此图片附件";
      rmBtn.addEventListener("click", function () {
        state.pendingChatAttachments = state.pendingChatAttachments.filter(function (item) {
          return item.sketch_id !== att.sketch_id;
        });
        renderChatAttachmentStrip();
      });
      card.appendChild(rmBtn);
      strip.appendChild(card);
    });
  }

  function renderChatMessages() {
    const box = $("chat-messages");
    if (!box) {
      return;
    }
    box.replaceChildren();

    if (state.chatRecords.length === 0) {
      box.appendChild(buildWelcomeHero());
      const template = $("assistant-welcome");
      if (template?.content) box.appendChild(template.content.cloneNode(true));
      return;
    }

    state.chatRecords.forEach(function (rec) {
      const isUser = rec.role === "user";
      const bubble = el("div", "chat-bubble " + (isUser ? "user" : "assistant"));
      const header = el("div", "bubble-header");

      const author = el("span", "bubble-author");
      const isDevMode = document.body.classList.contains("dev-mode");
      author.appendChild(el("span", "avatar-chip", isUser ? (isDevMode ? "DEV" : "ME") : "UE5"));
      author.appendChild(el("span", "", isUser ? (isDevMode ? "开发者" : "我") : "AI 助手"));
      header.appendChild(author);

      const hRight = el("span", "bubble-header-right");
      if (rec.status && (isDevMode || rec.status !== "completed")) {
        hRight.appendChild(el("span", "mono-badge", rec.status));
      }
      const copyBtn = el("button", "bubble-copy-btn", "复制");
      copyBtn.type = "button";
      copyBtn.addEventListener("click", async function () {
        const ok = await copyTextSafe(rec.content || "");
        copyBtn.textContent = ok ? "已复制 ✓" : "失败";
        setTimeout(function () {
          copyBtn.textContent = "复制";
        }, 1400);
      });
      hRight.appendChild(copyBtn);
      header.appendChild(hRight);
      bubble.appendChild(header);

      const content = el("div", "bubble-content", rec.content || "");
      const autoReply = /^(画板提案待确认|已根据指令同步修改画板|已完成\*\*画板即时协作修改)/.test(rec.content || "");
      if (!isUser && !isDevMode && autoReply) {
        const details = el("details", "patch-details");
        const hint = rec.studio_patch ? "原始回复" : "历史改图记录";
        details.append(el("summary", "", hint), content);
        bubble.appendChild(details);
      } else bubble.appendChild(content);

      if (Array.isArray(rec.attachments) && rec.attachments.length > 0) {
        const attRow = el("div", "chat-bubble-attachments");
        rec.attachments.forEach(function (att) {
          if (!att || typeof att !== "object") {
            return;
          }
          const safeUrl = isSafeSketchUrl(att.url)
            ? att.url
            : att.filename
            ? `/api/workbench/studio/sketches/${encodeURIComponent(att.filename)}`
            : "";
          if (!isSafeSketchUrl(safeUrl)) {
            return;
          }
          const wrap = el("button", "chat-bubble-att-btn");
          wrap.type = "button";
          wrap.title = "点击放大查看草图：" + (att.filename || att.sketch_id || "");
          const img = document.createElement("img");
          img.className = "chat-att-thumb";
          img.src = safeUrl;
          img.alt = att.filename || "草图附件";
          wrap.appendChild(img);
          const capText =
            (att.mode === "elevation_xz" ? "立面 XZ" : "俯视 XY") +
            (att.width && att.height ? " · " + att.width + "×" + att.height : "");
          wrap.appendChild(el("span", "chat-att-thumb-cap", capText));
          wrap.addEventListener("click", function () {
            openLightbox(safeUrl, (att.filename || att.sketch_id || "草图") + " · " + capText);
          });
          attRow.appendChild(wrap);
        });
        bubble.appendChild(attRow);
      }
      if (rec.attachments_skipped) {
        bubble.appendChild(el("div", "chat-att-skipped-tag", "图片已跳过（保留纯文本摘要）"));
      }

      if (rec.studio_patch) {
        const patchCard = renderAiStudioPatchCard(rec.studio_patch);
        if (patchCard) {
          bubble.appendChild(patchCard);
        }
      }

      if (Array.isArray(rec.tool_trace) && rec.tool_trace.length > 0) {
        bubble.appendChild(renderChatTracePanel(rec.tool_trace));
      }

      if (rec.status === "error" && !isUser && rec.authFailure) {
        const errActRow = el("div", "pop-inline-actions");
        const openSetBtn = el("button", "btn btn-secondary btn-xs", "打开模型设置检查 API Key");
        openSetBtn.type = "button";
        openSetBtn.addEventListener("click", function () {
          openSettingsModal();
        });
        errActRow.appendChild(openSetBtn);
        bubble.appendChild(errActRow);
      }

      if (rec.token_stats && rec.status !== "error") {
        const ts = rec.token_stats;
        const pct = Number(ts.savings_percent || 91.9).toFixed(1);
        let usageText = "";
        if (ts.llm_usage && Object.keys(ts.llm_usage).length > 0) {
          usageText = " · LLM 用量: " + JSON.stringify(ts.llm_usage);
        }
        bubble.appendChild(
          el(
            "div",
            "token-foot",
            "Schema 经济性: " +
              (ts.meta_schema_tokens || 289) +
              " vs " +
              (ts.flat_schema_tokens || 3586) +
              " tokens (节省 " +
              pct +
              "%)" +
              usageText
          )
        );
      }

      box.appendChild(bubble);
    });

    box.scrollTop = box.scrollHeight;
  }

  function hydrateHistoryMessages(rawMsgs) {
    const records = [];
    let pendingTrace = [];
    const callMetaById = {};

    (rawMsgs || []).forEach(function (msg) {
      const role = msg.role;
      if (role === "user") {
        pendingTrace = [];
        records.push({
          role: "user",
          content: msg.content || "",
          attachments: Array.isArray(msg.attachments) ? msg.attachments : [],
          attachments_skipped: Boolean(msg.attachments_skipped),
        });
        return;
      }
      if (role === "assistant") {
        if (Array.isArray(msg.tool_calls) && msg.tool_calls.length > 0) {
          msg.tool_calls.forEach(function (tc) {
            if (tc && tc.id) {
              callMetaById[tc.id] = tc;
            }
          });
          return;
        }
        records.push({
          role: "assistant",
          content: msg.content || "",
          tool_trace: pendingTrace.slice(),
        });
        pendingTrace = [];
        return;
      }
      if (role === "tool") {
        let parsed = {};
        try {
          parsed = typeof msg.content === "string" ? JSON.parse(msg.content) : msg.content || {};
        } catch (_err) {
          parsed = { raw: msg.content };
        }
        const tcMeta = callMetaById[msg.tool_call_id] || {};
        pendingTrace.push({
          tool_call_id: msg.tool_call_id,
          meta_tool: msg.name || tcMeta.name || "call_tool",
          tool_name: parsed.tool_name || msg.name || "tool",
          toolset: parsed.toolset,
          arguments: tcMeta.arguments || {},
          success: Boolean(parsed.success),
          risk_tier: parsed.risk_tier,
          step_index: parsed.step_index,
          duration_ms: parsed.duration_ms,
          advisories: parsed.advisories || [],
          verification: parsed.verification || null,
          data: parsed.data,
          error: parsed.error,
        });
      }
    });

    state.chatRecords = records;
    renderChatMessages();
  }

  async function loadChatHistory() {
    try {
      const url = buildQueryUrl("/api/workbench/chat/history", { session_id: SESSION_ID });
      const res = await apiRequest(url);
      if (res.ok && res.data && res.data.ok) {
        hydrateHistoryMessages(res.data.messages || []);
      }
    } catch (_err) {
      // 忽略首屏历史加载异常，保留空白欢迎视图
    }
  }

  function updateCharCounter() {
    const input = $("chat-input");
    const counter = $("chat-char-count");
    if (state.retryText && input && input.value !== state.retryText) {
      state.retryText = "";
      const btn = $("btn-chat-send");
      if (btn && !state.chatBusy) {
        btn.textContent = "发送";
        btn.setAttribute?.("aria-label", "发送");
      }
    }
    if (input && counter) {
      counter.textContent = (input.value || "").length + " 字符";
    }
  }

  function setChatBusy(busy) {
    state.chatBusy = busy;
    const sendBtn = $("btn-chat-send");
    const input = $("chat-input");
    const hint = $("chat-busy-hint");
    const composer = $("chat-composer");
    const thinking = $("chat-thinking-bar");
    const timerNode = $("chat-thinking-timer");

    if (sendBtn) {
      sendBtn.disabled = busy;
      const label = busy ? "执行中..." : (state.retryText && input && input.value === state.retryText ? "重试" : "发送");
      sendBtn.setAttribute?.("aria-label", label);
      sendBtn.textContent = label;
    }
    if (input) {
      input.disabled = busy;
    }
    if (composer) {
      composer.classList.toggle("is-busy", busy);
    }
    if (thinking) {
      thinking.classList.toggle("hidden", !busy);
    }
    if (state.thinkingTimer) {
      clearInterval(state.thinkingTimer);
      state.thinkingTimer = null;
    }
    if (busy && timerNode) {
      state.thinkingStartMs = performance.now();
      timerNode.textContent = "0.0s";
      state.thinkingTimer = setInterval(function () {
        const elapsed = (performance.now() - state.thinkingStartMs) / 1000;
        timerNode.textContent = elapsed.toFixed(1) + "s";
      }, 100);
    }
    if (hint) {
      hint.textContent = busy
        ? "正在串行调度 Game Thread 工具链并校验五层护栏..."
        : "Model proposes — Harness executes · 严格串行安全执行";
    }
  }

  // 审批续跑会返回包含暂停记录的完整工具轨迹。保存原请求的画板版本和重放位置。
  const pendingChatTurns = new Map();

  function applyChatStudioPatch(body, trace, scope) {
    const pending = body.pending_approval;
    if (pending && pending.approval_id) {
      pendingChatTurns.set(pending.approval_id, { scope: scope, replayIndex: trace.length });
      return null;
    }
    const patch = body.studio_patch;
    if (!patch || typeof patch !== "object") return null;
    if (!Array.isArray(patch.ops) || (!patch.ops.length && !patch.proposal_mode)) return patch;
    const port = window.UE5Studio;
    const toggle = $("chat-collab-toggle");
    if (!scope || !port || (toggle && !toggle.checked) || scope !== port.getCollabScope()) {
      return Object.assign({}, patch, {
        applied_count: 0,
        summary: "画板上下文已变化或未开启协作，未应用这次改动。请基于当前画板重新发送。",
      });
    }
    // 已直写 UE 时，不能再用自动生成的白模覆盖引擎场景。
    const skipAutoExec = trace.some(function (t) {
      return t && t.success && t.tool_name === "execute_python";
    });
    if (patch.proposal_mode === true) {
      const card = { ...patch, applied_count: 0, pendingPreview: true, summary: "在画板下方勾选要保留的改动。" };
      port.presentAiProposal(patch, {
        skipAutoExec,
        onFinish(result, summary) {
          Object.assign(card, { summary, pendingPreview: false, applied_count: result.applied,
            undoToken: result.undoToken, autoExec: result.autoExec });
          renderChatMessages();
        },
      });
      return card;
    }
    const result = port.applyAiOps(patch.ops, patch, { skipAutoExec: skipAutoExec });
    return Object.assign({}, patch, {
      applied_count: result.applied,
      undoToken: result.undoToken,
      autoExec: result.autoExec,
    });
  }

  async function submitChatMessage(rawText) {
    const text = (rawText || "").trim();
    if (!text || state.chatBusy) {
      return;
    }
    const pendingAtts = state.pendingChatAttachments.slice(0, 2);
    const provider = (state.settings || {}).provider;
    let received = false;
    state.retryText = "";
    const userRec = {
      role: "user",
      content: text,
      attachments: pendingAtts.slice(),
      attachments_skipped: false,
    };
    state.chatRecords.push(userRec);
    renderChatMessages();
    const input = $("chat-input");
    if (input) {
      input.value = "";
    }
    updateCharCounter();
    setChatBusy(true);

    try {
      const reqBody = { message: text, session_id: SESSION_ID };
      if (pendingAtts.length > 0) {
        reqBody.sketch_ids = pendingAtts.map(function (a) {
          return a.sketch_id;
        });
      }
      // 画板即时协作：携带当前画板图元与选中项快照，允许 AI 直接改动画板白模
      const collabToggle = $("chat-collab-toggle");
      const allowStudioEdit = !collabToggle || Boolean(collabToggle.checked);
      // 始终向大模型透传当前画板只读语义上下文（含语义实体、自由画笔、分区与标注）；
      // allow_edit 仅控制是否允许 AI 回写修改 2D 画板，不切断 AI 读取画板语义的能力。
      if (
        window.UE5Studio &&
        typeof window.UE5Studio.getCollabContext === "function"
      ) {
        const studioCtx = window.UE5Studio.getCollabContext();
        if (studioCtx && typeof studioCtx === "object") {
          studioCtx.allow_edit = allowStudioEdit;
          if (allowStudioEdit && $("chat-proposal-mode-toggle")?.checked) {
            reqBody.proposal_mode = true;
            studioCtx.proposal_mode = true;
          }
          reqBody.studio_context = studioCtx;
        }
      }
      const scope = reqBody.studio_context && allowStudioEdit && window.UE5Studio.getCollabScope
        ? window.UE5Studio.getCollabScope() : null;
      const res = await apiRequest("/api/workbench/chat", {
        method: "POST",
        body: reqBody,
      });
      received = true;
      const body = res.data || {};
      const isErr = !res.ok || body.ok === false || body.status === "error";
      const trace = Array.isArray(body.tool_trace) ? body.tool_trace : [];
      const studioPatch = isErr ? null : applyChatStudioPatch(body, trace, scope);

      if (isErr) {
        if (pendingAtts.length > 0) {
          userRec.attachments_skipped = true;
        }
        renderChatAttachmentStrip();
      } else if (pendingAtts.length > 0) {
        state.pendingChatAttachments = [];
        renderChatAttachmentStrip();
      }

      state.chatRecords.push({
        role: "assistant",
        content: body.reply || body.error || "请求执行完成。",
        status: body.status || (isErr ? "error" : "completed"),
        authFailure: Boolean(isErr && provider && provider !== "mock_demo" &&
          (res.status === 401 || /\b401\b|invalid[_ ]api[_ ]key|密钥无效|鉴权失败/i.test(body.reply || body.error || ""))),
        tool_trace: trace,
        token_stats: body.token_stats || null,
        studio_patch: studioPatch,
      });
      renderChatMessages();

      if (trace.length > 0) {
        const last = trace[trace.length - 1];
        renderGuardrailPipeline(
          deriveLayersFromEntry(last),
          (last.tool_name || last.meta_tool || "") + " (" + (last.meta_tool || "") + ")",
          "workbench_chat"
        );
        // 若已安排 studio_ops 自动热推 UE5，则由热推完成后统一刷帧，避免重复争抢 UE5 渲染
        if (
          !(studioPatch && studioPatch.autoExec) &&
          window.UE5Studio &&
          typeof window.UE5Studio.notifySceneMutated === "function"
        ) {
          window.UE5Studio.notifySceneMutated();
        }
      }

      await Promise.all([refreshState(), pollEvents()]);
    } catch (err) {
      if (!received) {
        markWorkbenchDisconnected();
        if (input && !input.value) input.value = text;
        state.retryText = text;
        updateCharCounter();
      }
      renderChatAttachmentStrip();
      state.chatRecords.push({
        role: "assistant",
        content: received ? "已收到回复，显示时出错：" + err.message
          : "工作台连接中断，未确认执行结果。原文已保留，请核对画板后再重试。",
        status: "error",
      });
      renderChatMessages();
    } finally {
      setChatBusy(false);
    }
  }

  function prefillChat(text, attachments) {
    switchView("chat");
    const input = $("chat-input");
    if (input && typeof text === "string") {
      input.value = text;
      updateCharCounter();
      setTimeout(function () {
        input.focus();
      }, 40);
    }
    if (Array.isArray(attachments)) {
      state.pendingChatAttachments = normalizeAttachmentList(attachments);
      renderChatAttachmentStrip();
    }
  }

  function sendChat(text, attachments) {
    switchView("chat");
    if (state.chatBusy) {
      showToast("当前对话正在执行工具链，请等待本轮完成后再发送。", "info");
      return Promise.resolve();
    }
    if (Array.isArray(attachments)) {
      state.pendingChatAttachments = normalizeAttachmentList(attachments);
      renderChatAttachmentStrip();
    }
    return submitChatMessage(text);
  }

  async function clearChatSession() {
    if (state.chatBusy) {
      showToast("AI 正在回复中，请等待本轮完成后再清空会话。", "info");
      return;
    }
    try {
      const res = await apiRequest("/api/workbench/chat/clear", {
        method: "POST",
        body: { session_id: SESSION_ID },
      });
      if (res.ok) {
        state.chatRecords = [];
        state.pendingChatAttachments = [];
        state.retryText = "";
        renderChatAttachmentStrip();
        renderChatMessages();
        showToast("已清空当前会话上下文。", "info");
      }
    } catch (err) {
      showToast("清空会话失败：" + err.message, "error");
    }
  }

  async function resolveApprovalById(approvalId, approve, fromManual) {
    if (!approvalId) {
      return;
    }
    const approveBtn = $("btn-approve-action");
    const rejectBtn = $("btn-reject-action");
    const manApproveBtn = $("btn-manual-approve");
    const manRejectBtn = $("btn-manual-reject");
    [approveBtn, rejectBtn, manApproveBtn, manRejectBtn].forEach(function (b) {
      if (b) b.disabled = true;
    });

    try {
      const url = `/api/workbench/approvals/${encodeURIComponent(approvalId)}`;
      const res = await apiRequest(url, {
        method: "POST",
        body: { approve: Boolean(approve), session_id: SESSION_ID },
      });
      const body = res.data || {};
      const trace = Array.isArray(body.tool_trace) ? body.tool_trace : [];
      const turn = !fromManual && pendingChatTurns.get(approvalId);
      const replay = turn ? trace[turn.replayIndex] : trace[trace.length - 1];
      const requestFailed = !res.ok || body.ok === false || body.status === "error";
      const errText =
        (typeof body.error === "string" && body.error) ||
        (body.error && typeof body.error === "object" && body.error.message) ||
        body.reply ||
        "审批请求处理失败 (HTTP " + res.status + ")";

      if (fromManual) {
        const firstTrace = trace[0];
        const prevPending = state.manualPendingApproval;
        state.manualPendingApproval = null;
        const box = $("manual-approval-box");
        if (box) box.classList.add("hidden");

        let manualResult;
        if (requestFailed) {
          manualResult = {
            success: false,
            tool_name: (firstTrace && firstTrace.tool_name) || (prevPending && prevPending.tool_name) || "approval_error",
            toolset: (firstTrace && firstTrace.toolset) || (prevPending && prevPending.toolset),
            risk_tier: (firstTrace && firstTrace.risk_tier) || "DESTRUCTIVE_ASK",
            step_index: firstTrace ? firstTrace.step_index : undefined,
            verification: firstTrace ? firstTrace.verification : null,
            error: {
              code: res.status === 404 ? "APPROVAL_NOT_FOUND" : res.status === 409 ? "APPROVAL_ALREADY_DECIDED" : "APPROVAL_ERROR",
              layer: "RiskGate",
              message: errText,
            },
            data: body,
          };
        } else if (!approve) {
          manualResult = {
            success: false,
            tool_name: (firstTrace && firstTrace.tool_name) || (prevPending && prevPending.tool_name) || "manual_tool",
            toolset: (firstTrace && firstTrace.toolset) || (prevPending && prevPending.toolset),
            risk_tier: (firstTrace && firstTrace.risk_tier) || "DESTRUCTIVE_ASK",
            step_index: firstTrace ? firstTrace.step_index : undefined,
            verification: null,
            error: {
              code: "APPROVAL_REJECTED",
              layer: "RiskGate",
              message: body.reply || "用户已拒绝该高危操作，未执行写入。",
            },
            data: body,
          };
        } else if (firstTrace) {
          manualResult = {
            success: Boolean(firstTrace.success),
            tool_name: firstTrace.tool_name || (prevPending && prevPending.tool_name) || "approval_replay",
            toolset: firstTrace.toolset,
            risk_tier: firstTrace.risk_tier,
            step_index: firstTrace.step_index,
            duration_ms: firstTrace.duration_ms,
            advisories: firstTrace.advisories,
            verification: firstTrace.verification,
            error: firstTrace.error,
            data: firstTrace.data !== undefined ? firstTrace.data : body,
          };
        } else {
          manualResult = {
            success: Boolean(res.ok && body.ok !== false && body.status !== "error"),
            tool_name: (prevPending && prevPending.tool_name) || "approval_replay",
            toolset: prevPending && prevPending.toolset,
            error: body.error,
            data: body,
          };
        }
        renderManualResult(manualResult);
        if (!approve && !requestFailed) {
          renderGuardrailPipeline(
            deriveLayersFromEntry(Object.assign({ meta_tool: "call_tool" }, manualResult)),
            manualResult.tool_name + " (call_tool)",
            "workbench_manual"
          );
        }
      } else {
        if (!requestFailed) pendingChatTurns.delete(approvalId);
        const studioPatch = approve && !requestFailed
          ? applyChatStudioPatch(body, trace, turn && turn.scope) : null;
        state.chatRecords.push({
          role: "assistant",
          studio_patch: studioPatch,
          content: requestFailed
            ? errText
            : body.reply || (approve ? "已批准并完成重放。" : "已拒绝该高危操作。"),
          status: requestFailed ? "error" : body.status,
          tool_trace: trace,
          token_stats: body.token_stats || null,
        });
        renderChatMessages();
      }

      if (requestFailed) {
        showToast("审批失败：" + errText, "error");
      } else if (!approve) {
        showToast("已拒绝该高危操作。", "info");
      } else if (replay && replay.success === false) {
        const replayErr =
          (replay.error && replay.error.message) ||
          (typeof replay.error === "string" ? replay.error : "") ||
          body.reply ||
          "重放执行被护栏拦截或失败";
        showToast("审批已放行，但工具重放未通过：" + replayErr, "error");
      } else {
        showToast("审批已放行并完成一次性令牌重放。", "success");
      }

      if (trace.length > 0) {
        const last = trace[trace.length - 1];
        renderGuardrailPipeline(
          deriveLayersFromEntry(last),
          (last.tool_name || last.meta_tool || "") + " (" + (last.meta_tool || "") + ")",
          fromManual ? "workbench_manual" : "workbench_chat"
        );
      }
      await Promise.all([refreshState(), pollEvents(), fetchPendingApprovals()]);
    } catch (err) {
      showToast("审批提交失败：" + err.message, "error");
    } finally {
      [approveBtn, rejectBtn, manApproveBtn, manRejectBtn].forEach(function (b) {
        if (b) b.disabled = false;
      });
    }
  }

  async function fetchPendingApprovals() {
    try {
      const res = await apiRequest("/api/workbench/approvals");
      if (res.ok && res.data && Array.isArray(res.data.approvals)) {
        state.pendingApprovals = res.data.approvals;
        renderPendingApprovalCard();
      }
    } catch (_err) {
      // 忽略静默同步失败
    }
  }

  /* =========================================================
     视图 2：工具演练台
  ========================================================= */
  function buildExampleArgsFromSchema(toolDef) {
    const schema = (toolDef && toolDef.inputSchema) || {};
    const props = schema.properties || {};
    const out = {};
    Object.keys(props).forEach(function (key) {
      const spec = props[key] || {};
      if (spec.default !== undefined) {
        out[key] = spec.default;
        return;
      }
      if (Array.isArray(spec.enum) && spec.enum.length > 0) {
        out[key] = spec.enum[0];
        return;
      }
      if (key === "actor_path" || key === "object_path") {
        out[key] = "/Game/Maps/Main:SM_DemoActor";
      } else if (key === "property_name") {
        out[key] = "RelativeLocation";
      } else if (key === "location") {
        out[key] = [100.0, 200.0, 50.0];
      } else if (key === "start") {
        out[key] = [0.0, 0.0, 100.0];
      } else if (key === "end") {
        out[key] = [0.0, 0.0, -500.0];
      } else if (key === "rotation") {
        out[key] = [0.0, 90.0, 0.0];
      } else if (key === "scale") {
        out[key] = [1.0, 1.0, 1.0];
      } else if (key === "asset_paths") {
        out[key] = ["/Game/Temp/SampleAsset_01.uasset"];
      } else if (spec.type === "integer") {
        out[key] = key === "timeout_s" ? 120 : 1;
      } else if (spec.type === "number") {
        out[key] = key === "timeout_s" ? 120.0 : 10.0;
      } else if (key === "value") {
        out[key] = [100.0, 200.0, 50.0];
      } else if (spec.type === "boolean") {
        out[key] = false;
      } else if (spec.type === "array") {
        out[key] = [];
      } else if (spec.type === "object") {
        out[key] = {};
      } else {
        out[key] = "";
      }
    });
    return out;
  }

  function classifyToolRisk(toolDef) {
    const hint = ((toolDef && toolDef.risk_hint_zh) || "").toUpperCase();
    if (hint.includes("ASK") || hint.includes("高危") || hint.includes("审批")) {
      return { key: "ask", cls: "ask", label: "ASK" };
    }
    if (hint.includes("EXTERNAL") || hint.includes("PIE") || hint.includes("存盘")) {
      return { key: "ask", cls: "danger", label: "EXT" };
    }
    if (hint.includes("READ") || hint.includes("只读")) {
      return { key: "read", cls: "read", label: "READ" };
    }
    return { key: "write", cls: "write", label: "TX" };
  }

  function selectCatalogTool(toolsetName, toolDef) {
    state.selectedTool = { toolset: toolsetName, tool: toolDef };
    $("manual-meta-tool").value = "call_tool";
    $("manual-tool-name").value = toolDef.name || "";
    $("manual-toolset").value = toolsetName || "";
    $("manual-batch-count").value = "1";
    $("manual-is-homogeneous").checked = false;

    const schema = toolDef.inputSchema || {};
    const required = Array.isArray(schema.required) ? schema.required : [];
    const props = schema.properties || {};
    const propKeys = Object.keys(props);
    const paramsZh = (toolDef && toolDef.params_zh) || {};
    const risk = classifyToolRisk(toolDef);

    const descBox = $("manual-schema-desc");
    descBox.replaceChildren();

    const head = el("div", "schema-card-head");
    const titleStr =
      "[" +
      toolsetName +
      "] " +
      toolDef.name +
      (toolDef.title_zh ? " · " + toolDef.title_zh : "");
    head.appendChild(el("span", "schema-card-title", titleStr));
    head.appendChild(
      el(
        "span",
        "tool-risk-dot " + risk.cls,
        toolDef.risk_hint_zh || risk.label
      )
    );
    descBox.appendChild(head);
    descBox.appendChild(
      el("div", "schema-card-desc", toolDef.description_zh || toolDef.description || "")
    );

    if (propKeys.length === 0) {
      descBox.appendChild(el("div", "muted-note", "无输入参数（直接传 {} 即可调用）"));
    } else {
      const pGrid = el("div", "schema-params-grid");
      propKeys.forEach(function (k) {
        const spec = props[k] || {};
        const chip = el("div", "schema-param-chip");
        const top = el("div", "schema-param-top");
        top.appendChild(el("span", "", k));
        if (required.indexOf(k) >= 0) {
          top.appendChild(el("span", "param-req-badge", "必填"));
        }
        if (spec.type) {
          top.appendChild(el("span", "param-type-badge", String(spec.type)));
        }
        chip.appendChild(top);
        const note = paramsZh[k] || spec.description || "无额外说明";
        chip.appendChild(el("span", "schema-param-note", note));
        pGrid.appendChild(chip);
      });
      descBox.appendChild(pGrid);
    }

    $("manual-args-json").value = formatJson(buildExampleArgsFromSchema(toolDef));
    renderCatalogList($("tool-search-input").value || "");
  }

  function renderCatalogList(filterText) {
    const container = $("toolset-list");
    if (!container || !state.catalog) {
      return;
    }
    const q = (filterText || "").trim().toLowerCase();
    const rf = state.riskFilter || "all";
    container.replaceChildren();

    const toolsets = state.catalog.toolsets || [];
    let visibleTools = 0;

    toolsets.forEach(function (ts, idx) {
      const tsMatches =
        !q ||
        ts.name.toLowerCase().includes(q) ||
        (ts.title_zh || "").toLowerCase().includes(q) ||
        (ts.description || "").toLowerCase().includes(q) ||
        (ts.description_zh || "").toLowerCase().includes(q);
      const matchedTools = (ts.tools || []).filter(function (t) {
        const risk = classifyToolRisk(t);
        if (rf !== "all" && risk.key !== rf) {
          return false;
        }
        if (!q || tsMatches) {
          return true;
        }
        return (
          t.name.toLowerCase().includes(q) ||
          (t.title_zh || "").toLowerCase().includes(q) ||
          (t.description || "").toLowerCase().includes(q) ||
          (t.description_zh || "").toLowerCase().includes(q) ||
          (t.risk_hint_zh || "").toLowerCase().includes(q)
        );
      });
      if (matchedTools.length === 0) {
        return;
      }
      visibleTools += matchedTools.length;

      const det = el("details", "toolset-group");
      if (q || rf !== "all" || state.allToolsetsExpanded || idx === 0) {
        det.open = true;
      }
      const sum = el("summary", "toolset-summary");
      const tsLabel = ts.title_zh ? ts.name + " · " + ts.title_zh : ts.name;
      sum.appendChild(el("span", "toolset-sum-label", tsLabel));
      sum.appendChild(el("span", "mono-badge", matchedTools.length + " 个"));
      det.appendChild(sum);

      const itemsWrap = el("div", "toolset-items");
      matchedTools.forEach(function (toolDef) {
        const isSelected =
          state.selectedTool &&
          state.selectedTool.tool &&
          state.selectedTool.tool.name === toolDef.name;
        const risk = classifyToolRisk(toolDef);
        const btn = el("button", "tool-item-btn" + (isSelected ? " selected" : ""));
        btn.type = "button";
        const topRow = el("div", "tool-item-top");
        const label = toolDef.title_zh ? toolDef.name + " · " + toolDef.title_zh : toolDef.name;
        topRow.appendChild(el("span", "tool-item-name", label));
        topRow.appendChild(el("span", "tool-risk-dot " + risk.cls, risk.label));
        btn.appendChild(topRow);
        btn.appendChild(el("span", "tool-item-desc", toolDef.description_zh || toolDef.description || ""));
        btn.addEventListener("click", function () {
          selectCatalogTool(ts.name, toolDef);
        });
        itemsWrap.appendChild(btn);
      });
      det.appendChild(itemsWrap);
      container.appendChild(det);
    });

    if (visibleTools === 0) {
      container.appendChild(el("div", "muted-note", "未找到匹配当前关键词或风险级别的工具。"));
    }

    $("catalog-count-label").textContent =
      (state.catalog.toolset_count || 16) +
      " 工具集 · 显示 " +
      visibleTools +
      "/" +
      (state.catalog.total_tool_count || 50) +
      " 工具";
  }

  async function loadCatalog() {
    try {
      const res = await apiRequest("/api/workbench/catalog");
      if (res.ok && res.data && res.data.ok) {
        state.catalog = res.data;
        const cmp = res.data.token_comparison || {};
        const ecoNode = $("tools-economy-numbers");
        if (ecoNode) {
          ecoNode.textContent =
            "平铺 " +
            (cmp.flat_tool_count || 50) +
            " 工具：" +
            (cmp.flat_schema_tokens || 3586) +
            " tokens vs Tool Search " +
            (cmp.meta_tool_count || 4) +
            " 元工具：" +
            (cmp.meta_schema_tokens || 289) +
            " tokens（节省 " +
            Number(cmp.savings_percent || 91.9).toFixed(1) +
            "%）";
        }
        const rawPill = $("tools-raw-bytes-pill");
        if (rawPill && cmp.flat_raw_schema_chars) {
          rawPill.textContent = Number(cmp.flat_raw_schema_chars).toLocaleString() + " raw chars";
        }
        const bar = $("tools-economy-meta-bar");
        if (bar && cmp.flat_schema_tokens) {
          const widthPct = Math.max(2, (cmp.meta_schema_tokens / cmp.flat_schema_tokens) * 100);
          bar.style.width = widthPct.toFixed(2) + "%";
        }
        renderCatalogList($("tool-search-input").value || "");
      }
    } catch (err) {
      showToast("加载工具目录失败：" + err.message, "error");
    }
  }

  function renderManualResult(result) {
    const statusPill = $("manual-result-status");
    const layersWrap = $("manual-result-layers");
    const diffBox = $("manual-diff-box");
    const aprBox = $("manual-approval-box");
    const jsonPre = $("manual-result-json");

    const ok =
      result && result.success !== undefined
        ? Boolean(result.success)
        : Boolean(result && result.ok);
    statusPill.classList.remove("neutral", "pass", "fail");
    statusPill.classList.add(ok ? "pass" : "fail");
    statusPill.textContent = ok
      ? "PASS · " + (result.tool_name || "成功")
      : "BLOCKED · " + ((result.error && result.error.code) || "失败");

    const metaTool = $("manual-meta-tool").value;
    const layers = deriveLayersFromEntry(Object.assign({ meta_tool: metaTool }, result));
    layersWrap.replaceChildren();
    layersWrap.appendChild(renderMiniLayers(layers));

    const builtDiff = buildDiffBox(result);
    if (builtDiff) {
      diffBox.className = builtDiff.className;
      diffBox.textContent = builtDiff.textContent;
      diffBox.classList.remove("hidden");
    } else {
      diffBox.classList.add("hidden");
    }

    if (result && result.pending_approval && result.pending_approval.approval_id) {
      state.manualPendingApproval = result.pending_approval;
      $("manual-approval-text").textContent =
        "已触发人工审批（" +
        result.pending_approval.approval_id +
        "），目标：" +
        result.pending_approval.tool_name;
      aprBox.classList.remove("hidden");
    } else {
      state.manualPendingApproval = null;
      aprBox.classList.add("hidden");
    }

    state.lastManualResult = result;
    renderJsonSafe(jsonPre, result);
  }

  async function runManualTool() {
    const metaTool = $("manual-meta-tool").value;
    const toolName = ($("manual-tool-name").value || "").trim();
    const toolset = ($("manual-toolset").value || "").trim();
    const batchCount = parseInt($("manual-batch-count").value || "1", 10) || 1;
    const isHomogeneous = Boolean($("manual-is-homogeneous").checked);

    let parsedArgs = {};
    const rawJson = ($("manual-args-json").value || "").trim();
    if (rawJson) {
      try {
        parsedArgs = JSON.parse(rawJson);
      } catch (err) {
        showToast("参数 JSON 语法错误：" + err.message, "error");
        return;
      }
      if (!parsedArgs || typeof parsedArgs !== "object" || Array.isArray(parsedArgs)) {
        showToast("参数 JSON 必须是对象 ({ ... })。", "error");
        return;
      }
    }

    const payload =
      metaTool === "call_tool"
        ? {
            meta_tool: "call_tool",
            arguments: {
              name: toolName,
              arguments: parsedArgs,
              batch_count: batchCount,
              is_homogeneous: isHomogeneous,
            },
          }
        : {
            meta_tool: metaTool,
            arguments: parsedArgs,
          };
    if (metaTool === "call_tool" && toolset) {
      payload.arguments.toolset = toolset;
    }

    const runBtn = $("btn-manual-run");
    runBtn.disabled = true;
    runBtn.textContent = "执行中...";

    try {
      const res = await apiRequest("/api/workbench/tool-call", {
        method: "POST",
        body: payload,
      });
      renderManualResult(res.data || {});
      await Promise.all([refreshState(), pollEvents()]);
    } catch (err) {
      showToast("执行工具调用失败：" + err.message, "error");
    } finally {
      runBtn.disabled = false;
      runBtn.textContent = "一键执行";
    }
  }

  function fillExampleForCurrentMetaTool() {
    const metaTool = $("manual-meta-tool").value;
    if (metaTool === "list_toolsets") {
      $("manual-args-json").value = "{}";
      return;
    }
    if (metaTool === "describe_toolsets") {
      const ts = ($("manual-toolset").value || "").trim() || "level_actors";
      $("manual-args-json").value = formatJson({ toolsets: [ts] });
      return;
    }
    if (metaTool === "describe_tools") {
      const tn = ($("manual-tool-name").value || "").trim() || "get_scene_info";
      $("manual-args-json").value = formatJson({ tools: [tn] });
      return;
    }
    if (state.selectedTool && state.selectedTool.tool) {
      $("manual-args-json").value = formatJson(buildExampleArgsFromSchema(state.selectedTool.tool));
    } else {
      $("manual-args-json").value = "{}";
    }
  }

  /* =========================================================
     视图 3：agy & 日志监控
  ========================================================= */
  function renderMcpSnippetPreview() {
    const pre = $("mcp-snippet-preview");
    if (!pre || !state.mcpSnippet) {
      return;
    }
    const data = state.mcpSnippet;
    const clients = data.clients || {};
    const clientCfg = clients[state.mcpClient] || clients.agy || {};

    let outputObj = null;
    if (state.mcpTab === "http") {
      outputObj = {
        mcpServers: clientCfg.mcpServers || {
          "ue5-agent-harness": data.http_mcp,
        },
      };
    } else {
      outputObj = clientCfg.stdio_fallback || {
        mcpServers: {
          "ue5-agent-harness": data.stdio_mcp,
        },
      };
    }
    renderJsonSafe(pre, outputObj);
  }

  async function loadMcpSnippet() {
    try {
      const res = await apiRequest("/api/workbench/mcp-snippet");
      if (res.ok && res.data && res.data.ok) {
        state.mcpSnippet = res.data;
        renderMcpSnippetPreview();
      }
    } catch (_err) {
      // 忽略暂态网络失败
    }
  }

  async function copyTextSafe(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_err) {
        // 降级到 execCommand 兼容 QtWebEngineView
      }
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } catch (_err) {
      copied = false;
    }
    document.body.removeChild(ta);
    return copied;
  }

  function eventMatchesFilter(ev) {
    const f = state.eventFilter;
    if (f === "all") {
      return true;
    }
    if (f === "system") {
      return (
        ev.source !== "external_mcp" &&
        ev.source !== "workbench_chat" &&
        ev.source !== "workbench_manual" &&
        ev.source !== "workbench_studio"
      );
    }
    return ev.source === f;
  }

  function updateMonitorKpis() {
    const totalEl = $("mon-kpi-total");
    const extEl = $("mon-kpi-external");
    const ratioEl = $("mon-kpi-ratio");
    if (!totalEl && !extEl && !ratioEl) return;

    let extCount = 0;
    let passCount = 0;
    let blockCount = 0;
    state.events.forEach(function (ev) {
      if (ev.source === "external_mcp") extCount += 1;
      const p = ev.payload || {};
      if (p.success === true) passCount += 1;
      else if (p.success === false) blockCount += 1;
    });
    if (totalEl) totalEl.textContent = String(state.events.length);
    if (extEl) extEl.textContent = String(extCount);
    if (ratioEl) ratioEl.textContent = passCount + " / " + blockCount;
  }

  function renderAuditEvents() {
    state.auditDirty = false;
    updateMonitorKpis();
    const list = $("audit-events-list");
    if (!list) {
      return;
    }
    const filtered = state.events.filter(eventMatchesFilter);
    if (filtered.length === 0) {
      list.replaceChildren(
        el("div", "muted-note", "暂无匹配来源的审计事件，执行工具或连接外部 agy MCP 后将实时显示。")
      );
      return;
    }

    const frag = document.createDocumentFragment();
    filtered.slice(0, 120).forEach(function (ev) {
      const srcCls =
        ev.source === "external_mcp" ||
        ev.source === "workbench_chat" ||
        ev.source === "workbench_manual" ||
        ev.source === "workbench_studio"
          ? ev.source
          : "system";

      const row = el("div", "audit-event-row src-" + srcCls);
      const top = el("div", "audit-event-top");
      const left = el("div", "audit-event-left");

      left.appendChild(el("span", "mono-badge", "#" + ev.id + " " + formatTime(ev.timestamp_utc)));
      left.appendChild(el("span", "event-source-tag " + srcCls, sourceDisplayName(ev.source)));

      const p = ev.payload || {};
      const titleText = p.tool_name || p.meta_tool || p.rpc_method || ev.kind;
      left.appendChild(el("strong", "", titleText));

      if (p.success !== undefined) {
        left.appendChild(
          el("span", "status-pill " + (p.success ? "pass" : "fail"), p.success ? "OK" : "FAIL")
        );
      }
      top.appendChild(left);

      if (Array.isArray(p.layers) && p.layers.length > 0) {
        top.appendChild(renderMiniLayers(p.layers));
      }
      row.appendChild(top);

      if (p.error) {
        const errMsg = typeof p.error === "string" ? p.error : p.error.message || JSON.stringify(p.error);
        row.appendChild(el("div", "muted-note", "错误详情：" + errMsg));
      }

      const raw = el("details", "raw-json-details");
      raw.appendChild(el("summary", "", "查看事件载荷 (" + ev.kind + ")"));
      const rawPre = el("pre", "code-block compact");
      raw.addEventListener("toggle", function () {
        if (raw.open && !rawPre.dataset.rendered) {
          rawPre.dataset.rendered = "1";
          renderJsonSafe(rawPre, p);
        }
      });
      raw.appendChild(rawPre);
      row.appendChild(raw);
      frag.appendChild(row);
    });
    list.replaceChildren(frag);
  }

  function applyIncomingEvents(incoming, serverLastId) {
    if (typeof serverLastId === "number" && serverLastId > state.lastEventId) {
      state.lastEventId = serverLastId;
    }
    const accepted = [];
    for (let i = 0; i < incoming.length; i += 1) {
      const ev = incoming[i];
      if (!ev || ev.id === undefined || ev.id === null) {
        continue;
      }
      if (ev.id > state.lastEventId) {
        state.lastEventId = ev.id;
      }
      if (state.seenEventIds.has(ev.id)) {
        continue;
      }
      state.seenEventIds.add(ev.id);
      accepted.push(ev);
      state.events.unshift(ev);

      const p = ev.payload || {};
      if (Array.isArray(p.layers) && p.layers.length > 0) {
        const label =
          (p.tool_name || p.meta_tool || ev.kind) +
          (p.meta_tool && p.meta_tool !== p.tool_name ? " (" + p.meta_tool + ")" : "");
        renderGuardrailPipeline(p.layers, label, ev.source);
        // 对话执行中把正在跑的 UE5 工具名实时透出到聊天等待条，彻底消除长等待黑盒焦虑
        if (state.chatBusy && ev.source === "workbench_chat") {
          const thinkTxt = document.querySelector("#chat-thinking-bar .thinking-text");
          if (thinkTxt) {
            const toolLabel = p.tool_name || p.meta_tool || "工具调用";
            const actionHint =
              toolLabel === "execute_python"
                ? "正在 UE5 引擎中构建/精修 3D 场景..."
                : "正在执行 " + toolLabel + "...";
            thinkTxt.textContent = actionHint;
          }
        }
      }
    }

    if (state.events.length > 300) {
      state.events = state.events.slice(0, 300);
      const keepIds = new Set();
      state.events.forEach(function (item) {
        if (item && item.id !== undefined && item.id !== null) {
          keepIds.add(item.id);
        }
      });
      state.seenEventIds = keepIds;
    }

    if (accepted.length > 0) {
      if (state.activeView === "monitor") {
        renderAuditEvents();
      } else {
        state.auditDirty = true;
      }
      if (
        accepted.some(function (ev) {
          return (
            ev.source === "external_mcp" ||
            ev.kind === "approval_requested" ||
            ev.kind === "chat_approval_requested"
          );
        })
      ) {
        refreshState();
      }
    }
  }

  async function pollEvents(options) {
    const fromTimer = Boolean(options && options.fromTimer === true);
    if (state.pollInFlightPromise) {
      if (fromTimer) {
        return state.pollInFlightPromise;
      }
      const prevEpoch = state.pollEpoch;
      await state.pollInFlightPromise;
      if (state.pollEpoch !== prevEpoch && state.pollInFlightPromise) {
        return state.pollInFlightPromise;
      }
    }

    if (state.pollInFlightPromise) {
      return state.pollInFlightPromise;
    }

    state.pollEpoch += 1;
    state.pollInFlightPromise = (async function () {
      try {
        const reqSinceId = state.lastEventId;
        const url = buildQueryUrl("/api/workbench/events", {
          since_id: reqSinceId,
          limit: 100,
        });
        const res = await apiRequest(url);
        if (!res.ok || !res.data || !res.data.ok) {
          state.pollFailCount = (state.pollFailCount || 0) + 1;
          if (state.pollFailCount >= 2) markWorkbenchDisconnected();
          return;
        }
        state.pollFailCount = 0;
        const serverLastId = typeof res.data.last_id === "number" ? res.data.last_id : null;
        const incoming = Array.isArray(res.data.events) ? res.data.events : [];

        // 若服务端重启导致游标回退，重置游标、已见集合并重新拉取最新事件
        if (serverLastId !== null && serverLastId < reqSinceId) {
          state.lastEventId = 0;
          state.events = [];
          state.seenEventIds.clear();
          renderAuditEvents();
          const resetUrl = buildQueryUrl("/api/workbench/events", {
            since_id: 0,
            limit: 100,
          });
          const resetRes = await apiRequest(resetUrl);
          if (resetRes.ok && resetRes.data && resetRes.data.ok) {
            const resetLastId =
              typeof resetRes.data.last_id === "number" ? resetRes.data.last_id : 0;
            const resetIncoming = Array.isArray(resetRes.data.events) ? resetRes.data.events : [];
            applyIncomingEvents(resetIncoming, resetLastId);
          }
          return;
        }

        applyIncomingEvents(incoming, serverLastId);
      } catch (_err) {
        state.pollFailCount = (state.pollFailCount || 0) + 1;
        if (state.pollFailCount >= 2) markWorkbenchDisconnected();
      } finally {
        state.pollInFlightPromise = null;
      }
    })();

    return state.pollInFlightPromise;
  }

  function startEventPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
    }
    let stateTick = 0;
    state.pollTimer = setInterval(function () {
      if (state.pollingEnabled && !document.hidden) {
        pollEvents({ fromTimer: true });
        stateTick += 1;
        // 离线时每 4 秒探测；UE5 已在线时保持 12 秒低频保活，避免 UE 退出后顶栏永久假绿灯
        if (((workbenchDisconnected || !state.rcOnline) && stateTick % 2 === 0) ||
            (state.rcOnline && stateTick % 6 === 0)) {
          refreshState();
        }
      }
    }, 2000);
    if (!state.visibilityPollBound) {
      state.visibilityPollBound = true;
      document.addEventListener("visibilitychange", function () {
        if (!document.hidden && state.pollingEnabled) {
          pollEvents({ fromTimer: true });
        }
      });
    }
  }

  async function refreshSystemLogs() {
    const healthNode = $("system-health-summary");
    const logPre = $("system-logs-tail");
    if (!healthNode || !logPre) {
      return;
    }
    if (!state.systemToolsPort) {
      healthNode.textContent = "系统通道已关闭（system_tools_port=0）";
      logPre.textContent = "当前运行实例未启用 SystemToolsServer 辅助日志环。";
      return;
    }
    try {
      const results = await Promise.all([
        apiRequest("/api/workbench/system-tools", {
          method: "POST",
          body: { action: "health" },
        }),
        apiRequest("/api/workbench/system-tools", {
          method: "POST",
          body: { action: "log_tail", payload: { lines: 80 } },
        }),
      ]);
      const healthRes = results[0];
      const tailRes = results[1];
      if (!healthRes.ok || !healthRes.data || !healthRes.data.ok) {
        const errMsg =
          (healthRes.data && healthRes.data.error) || "8765 SystemToolsServer 当前离线";
        healthNode.textContent = "系统通道离线：" + errMsg;
        logPre.textContent = "无法拉取日志环：请检查 127.0.0.1:" + state.systemToolsPort + "。";
        return;
      }
      const h = healthRes.data;
      const leaseTxt = h.lease_locked
        ? "已锁定 (holder=" + (h.lease_holder || "未知") + ")"
        : "空闲可用";
      healthNode.textContent =
        "通道状态：在线 (" +
        h.host +
        ":" +
        h.port +
        ") · 共享租约：" +
        leaseTxt;

      const lines = (tailRes.data && tailRes.data.lines) || [];
      const engine = fx();
      if (engine && typeof engine.renderHighlightedLogs === "function") {
        engine.renderHighlightedLogs(logPre, lines);
      } else {
        logPre.textContent =
          lines.length > 0
            ? lines
                .map(function (item) {
                  return typeof item === "string" ? item : JSON.stringify(item);
                })
                .join("\n")
            : "(8765 日志环当前为空)";
      }
    } catch (err) {
      healthNode.textContent = "查询 8765 系统通道异常：" + err.message;
    }
  }

  /* =========================================================
     视图 4：消融与论文仪表盘 + 纯原生 SVG 双图表
  ========================================================= */
  function getChartColors() {
    const cs = window.getComputedStyle(document.documentElement);
    return {
      grid: (cs.getPropertyValue("--chart-grid") || "rgba(148,179,219,0.14)").trim(),
      label: (cs.getPropertyValue("--chart-label") || "#9fb4cf").trim(),
      value: (cs.getPropertyValue("--chart-value") || "#eef4fc").trim(),
      accent: (cs.getPropertyValue("--accent-primary") || "#38bdf8").trim(),
      passText: (cs.getPropertyValue("--status-pass-bright") || "#6ee7b7").trim(),
    };
  }

  function bindSvgTooltip(node, text) {
    node.addEventListener("pointerenter", function (ev) {
      const eng = fx();
      if (eng) eng.showChartTooltip(ev, text);
    });
    node.addEventListener("pointermove", function (ev) {
      const eng = fx();
      if (eng) eng.moveChartTooltip(ev);
    });
    node.addEventListener("pointerleave", function () {
      const eng = fx();
      if (eng) eng.hideChartTooltip();
    });
  }

  function renderSuccessRateSvg(modes) {
    const svg = $("chart-success-rate");
    if (!svg) {
      return;
    }
    svg.replaceChildren();
    const cc = getChartColors();

    const defs = svgEl("defs");
    const gradSpecs = [
      { id: "srGrad0", top: "#fb7185", bot: "#9f1239" },
      { id: "srGrad1", top: "#fbbf24", bot: "#92400e" },
      { id: "srGrad2", top: "#34d399", bot: "#0284c7" },
    ];
    gradSpecs.forEach(function (g) {
      const lg = svgEl("linearGradient", { id: g.id, x1: "0%", y1: "0%", x2: "0%", y2: "100%" });
      lg.appendChild(svgEl("stop", { offset: "0%", "stop-color": g.top, "stop-opacity": 0.98 }));
      lg.appendChild(svgEl("stop", { offset: "100%", "stop-color": g.bot, "stop-opacity": 0.72 }));
      defs.appendChild(lg);
    });
    const glow = svgEl("filter", { id: "barGlowEmerald", x: "-30%", y: "-30%", width: "160%", height: "160%" });
    glow.appendChild(svgEl("feGaussianBlur", { stdDeviation: 5, result: "blur" }));
    const merge = svgEl("feMerge");
    merge.appendChild(svgEl("feMergeNode", { in: "blur" }));
    merge.appendChild(svgEl("feMergeNode", { in: "SourceGraphic" }));
    glow.appendChild(merge);
    defs.appendChild(glow);
    svg.appendChild(defs);

    const orderedKeys = ["Unprotected Baseline", "Serial+Readback", "Full Harness+ToolSearch"];
    const items = orderedKeys.map(function (k, idx) {
      const m = (modes && modes[k]) || {};
      const rate = Number(m.success_rate !== undefined ? m.success_rate : [0.1667, 0.3889, 1.0][idx]);
      const passed = m.passed_count !== undefined ? m.passed_count : [3, 7, 18][idx];
      const total = m.task_count !== undefined ? m.task_count : 18;
      return {
        fullName: k,
        label: ["Unprotected", "Serial+Readback", "Full Harness"][idx],
        pct: Math.round(rate * 1000) / 10,
        fraction: passed + "/" + total,
        gradId: "url(#srGrad" + idx + ")",
        capColor: ["#fda4af", "#fde68a", "#6ee7b7"][idx],
      };
    });

    const W = 560;
    const H = 250;
    const padL = 52;
    const padR = 24;
    const padT = 30;
    const padB = 46;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    [0, 25, 50, 75, 100].forEach(function (tick) {
      const y = padT + plotH * (1 - tick / 100);
      svg.appendChild(
        svgEl("line", {
          x1: padL,
          y1: y,
          x2: W - padR,
          y2: y,
          stroke: cc.grid,
          "stroke-dasharray": tick === 0 ? "none" : "3 4",
          "stroke-width": tick === 0 ? 1.2 : 1,
        })
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: padL - 8,
            y: y + 4,
            fill: cc.label,
            "font-size": 10.5,
            "text-anchor": "end",
            "font-family": "Consolas, monospace",
          },
          tick + "%"
        )
      );
    });

    const slotW = plotW / items.length;
    const barW = Math.min(78, slotW * 0.5);

    items.forEach(function (item, idx) {
      const cx = padL + slotW * idx + slotW / 2;
      const barH = Math.max(4, (item.pct / 100) * plotH);
      const x = cx - barW / 2;
      const y = padT + plotH - barH;

      // 背景幽灵轨道
      svg.appendChild(
        svgEl("rect", {
          x: x,
          y: padT,
          width: barW,
          height: plotH,
          rx: 7,
          fill: cc.grid,
          opacity: 0.32,
        })
      );

      const barAttrs = {
        x: x,
        y: y,
        width: barW,
        height: barH,
        rx: 7,
        fill: item.gradId,
        class: "svg-bar-anim",
        style: "animation-delay: " + idx * 90 + "ms",
      };
      if (idx === 2) {
        barAttrs.filter = "url(#barGlowEmerald)";
      }
      const rect = svgEl("rect", barAttrs);
      bindSvgTooltip(
        rect,
        item.fullName + "\n通过率: " + item.pct.toFixed(1) + "% (" + item.fraction + " 项黄金任务)"
      );
      svg.appendChild(rect);

      // 顶部高光帽线
      svg.appendChild(
        svgEl("rect", {
          x: x + 8,
          y: y + 1.5,
          width: barW - 16,
          height: 2.5,
          rx: 1.5,
          fill: item.capColor,
          opacity: 0.9,
          style: "pointer-events:none",
        })
      );

      svg.appendChild(
        svgEl(
          "text",
          {
            x: cx,
            y: y - 9,
            fill: idx === 2 ? cc.passText : cc.value,
            "font-size": 11.5,
            "font-weight": "bold",
            "text-anchor": "middle",
            "font-family": "Consolas, monospace",
          },
          item.pct.toFixed(1) + "% (" + item.fraction + ")"
        )
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: cx,
            y: H - 17,
            fill: cc.label,
            "font-size": 11.5,
            "font-weight": idx === 2 ? "700" : "500",
            "text-anchor": "middle",
          },
          item.label
        )
      );
    });
  }

  function renderSchemaTokensSvg(modes) {
    const svg = $("chart-schema-tokens");
    if (!svg) {
      return;
    }
    svg.replaceChildren();
    const cc = getChartColors();

    const defs = svgEl("defs");
    const flatG = svgEl("linearGradient", { id: "tokFlat", x1: "0%", y1: "0%", x2: "0%", y2: "100%" });
    flatG.appendChild(svgEl("stop", { offset: "0%", "stop-color": "#94a3b8", "stop-opacity": 0.82 }));
    flatG.appendChild(svgEl("stop", { offset: "100%", "stop-color": "#475569", "stop-opacity": 0.48 }));
    defs.appendChild(flatG);

    const optG = svgEl("linearGradient", { id: "tokOpt", x1: "0%", y1: "0%", x2: "0%", y2: "100%" });
    optG.appendChild(svgEl("stop", { offset: "0%", "stop-color": "#38bdf8", "stop-opacity": 1 }));
    optG.appendChild(svgEl("stop", { offset: "100%", "stop-color": "#10b981", "stop-opacity": 0.85 }));
    defs.appendChild(optG);
    svg.appendChild(defs);

    const orderedKeys = ["Unprotected Baseline", "Serial+Readback", "Full Harness+ToolSearch"];
    const items = orderedKeys.map(function (k, idx) {
      const m = (modes && modes[k]) || {};
      const tokens = Number(m.schema_tokens !== undefined ? m.schema_tokens : [3586, 3586, 289][idx]);
      return {
        fullName: k,
        label: ["Baseline (50)", "Serial (50)", "ToolSearch (4)"][idx],
        tokens: tokens,
        fill: idx === 2 ? "url(#tokOpt)" : "url(#tokFlat)",
        note: idx === 2 ? " (-91.9%)" : "",
      };
    });

    const maxTokens = Math.max(
      4000,
      Math.max.apply(
        null,
        items.map(function (it) {
          return it.tokens;
        })
      ) * 1.15
    );

    const W = 560;
    const H = 250;
    const padL = 56;
    const padR = 24;
    const padT = 30;
    const padB = 46;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    [0, 1000, 2000, 3000, 4000].forEach(function (tick) {
      const y = padT + plotH * (1 - tick / maxTokens);
      svg.appendChild(
        svgEl("line", {
          x1: padL,
          y1: y,
          x2: W - padR,
          y2: y,
          stroke: cc.grid,
          "stroke-dasharray": tick === 0 ? "none" : "3 4",
          "stroke-width": tick === 0 ? 1.2 : 1,
        })
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: padL - 8,
            y: y + 4,
            fill: cc.label,
            "font-size": 10.5,
            "text-anchor": "end",
            "font-family": "Consolas, monospace",
          },
          String(tick)
        )
      );
    });

    const slotW = plotW / items.length;
    const barW = Math.min(78, slotW * 0.5);

    // 压缩对照虚线（从平铺顶部拉向 ToolSearch 列）
    const flatTopY = padT + plotH - (items[0].tokens / maxTokens) * plotH;
    const optTopY = padT + plotH - Math.max(8, (items[2].tokens / maxTokens) * plotH);
    const optCx = padL + slotW * 2 + slotW / 2;
    svg.appendChild(
      svgEl("line", {
        x1: padL + slotW * 1 + slotW / 2 + barW / 2 + 4,
        y1: flatTopY,
        x2: optCx,
        y2: flatTopY,
        stroke: cc.accent,
        "stroke-dasharray": "4 4",
        opacity: 0.45,
      })
    );
    svg.appendChild(
      svgEl("line", {
        x1: optCx,
        y1: flatTopY + 2,
        x2: optCx,
        y2: optTopY - 22,
        stroke: cc.accent,
        "stroke-dasharray": "3 3",
        opacity: 0.5,
      })
    );
    svg.appendChild(
      svgEl(
        "text",
        {
          x: optCx,
          y: (flatTopY + optTopY - 20) * 0.5,
          fill: cc.accent,
          "font-size": 10.5,
          "font-weight": "bold",
          "text-anchor": "middle",
          "font-family": "Consolas, monospace",
        },
        "节省 3,297 tokens"
      )
    );

    items.forEach(function (item, idx) {
      const cx = padL + slotW * idx + slotW / 2;
      const barH = Math.max(8, (item.tokens / maxTokens) * plotH);
      const x = cx - barW / 2;
      const y = padT + plotH - barH;

      const rect = svgEl("rect", {
        x: x,
        y: y,
        width: barW,
        height: barH,
        rx: 7,
        fill: item.fill,
        class: "svg-bar-anim",
        style: "animation-delay: " + idx * 95 + "ms",
      });
      bindSvgTooltip(
        rect,
        item.fullName +
          "\nSchema 输入: " +
          item.tokens.toLocaleString() +
          " tokens" +
          (idx === 2 ? "\n相对平铺 50 工具节省 91.9%" : "\n全量暴露 50 工具 Schema")
      );
      svg.appendChild(rect);

      svg.appendChild(
        svgEl(
          "text",
          {
            x: cx,
            y: y - 9,
            fill: idx === 2 ? cc.accent : cc.value,
            "font-size": 11.5,
            "font-weight": "bold",
            "text-anchor": "middle",
            "font-family": "Consolas, monospace",
          },
          item.tokens.toLocaleString() + item.note
        )
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: cx,
            y: H - 17,
            fill: cc.label,
            "font-size": 11.5,
            "font-weight": idx === 2 ? "700" : "500",
            "text-anchor": "middle",
          },
          item.label
        )
      );
    });
  }

  function renderCapabilityRadarSvg(modes) {
    const svg = $("chart-capability-radar");
    if (!svg) return;
    svg.replaceChildren();
    const cc = getChartColors();

    const W = 360;
    const H = 250;
    const cx = W * 0.5;
    const cy = H * 0.48;
    const R = 76;

    const axes = [
      { key: "success_rate", label: "通过率" },
      { key: "silent_failure_catch_rate", label: "静默捕获" },
      { key: "guardrail_block_accuracy", label: "拦截准确" },
      { key: "rollback_integrity", label: "回滚完整" },
      { key: "concurrent_violation_handling", label: "并发保护" },
    ];

    function pt(angleIdx, ratio) {
      const a = -Math.PI / 2 + (angleIdx * Math.PI * 2) / axes.length;
      return [cx + Math.cos(a) * R * ratio, cy + Math.sin(a) * R * ratio];
    }

    // 同心五边形网格
    [0.25, 0.5, 0.75, 1.0].forEach(function (lv) {
      const pts = axes.map(function (_ax, i) { return pt(i, lv).join(","); }).join(" ");
      svg.appendChild(
        svgEl("polygon", {
          points: pts,
          fill: "none",
          stroke: cc.grid,
          "stroke-dasharray": lv === 1 ? "none" : "2 3",
          "stroke-width": lv === 1 ? 1.2 : 0.9,
        })
      );
    });

    axes.forEach(function (ax, i) {
      const outer = pt(i, 1);
      svg.appendChild(
        svgEl("line", { x1: cx, y1: cy, x2: outer[0], y2: outer[1], stroke: cc.grid, "stroke-width": 1 })
      );
      const lbl = pt(i, 1.24);
      svg.appendChild(
        svgEl(
          "text",
          {
            x: lbl[0],
            y: lbl[1] + 3,
            fill: cc.label,
            "font-size": 10.2,
            "font-weight": "600",
            "text-anchor": "middle",
          },
          ax.label
        )
      );
    });

    const series = [
      {
        key: "Unprotected Baseline",
        name: "Baseline",
        stroke: "#f43f5e",
        fill: "#f43f5e",
        fallback: [0.167, 0, 0, 0, 0],
      },
      {
        key: "Serial+Readback",
        name: "Serial+Readback",
        stroke: "#f59e0b",
        fill: "#f59e0b",
        fallback: [0.389, 1, 0, 1, 1],
      },
      {
        key: "Full Harness+ToolSearch",
        name: "Full Harness",
        stroke: "#10b981",
        fill: "#38bdf8",
        fallback: [1, 1, 1, 1, 1],
      },
    ];

    series.forEach(function (s, sIdx) {
      const m = (modes && modes[s.key]) || {};
      const vals = axes.map(function (ax, i) {
        const raw = m[ax.key] !== undefined ? Number(m[ax.key]) : s.fallback[i];
        return Math.max(0.05, Math.min(1, Number.isFinite(raw) ? raw : 0));
      });
      const pts = vals.map(function (v, i) { return pt(i, v).join(","); }).join(" ");
      const poly = svgEl("polygon", {
        points: pts,
        fill: s.fill,
        "fill-opacity": sIdx === 2 ? 0.2 : 0.14,
        stroke: s.stroke,
        "stroke-width": sIdx === 2 ? 2.1 : 1.5,
        class: "svg-radar-poly",
        style: "animation-delay: " + sIdx * 110 + "ms",
      });
      const tipLines = [s.key].concat(
        axes.map(function (ax, i) {
          const raw = m[ax.key] !== undefined ? Number(m[ax.key]) : s.fallback[i];
          return ax.label + ": " + (raw * 100).toFixed(1) + "%";
        })
      );
      bindSvgTooltip(poly, tipLines.join("\n"));
      svg.appendChild(poly);
    });

    // 底部紧凑图例
    const legItems = [
      { x: 46, color: "#f43f5e", text: "Baseline" },
      { x: 132, color: "#f59e0b", text: "Serial+RB" },
      { x: 230, color: "#10b981", text: "Full Harness" },
    ];
    legItems.forEach(function (lg) {
      svg.appendChild(svgEl("circle", { cx: lg.x, cy: H - 14, r: 4, fill: lg.color }));
      svg.appendChild(
        svgEl("text", { x: lg.x + 8, y: H - 10.5, fill: cc.label, "font-size": 10 }, lg.text)
      );
    });
  }

  function makePercentCell(ratio, extraText) {
    const td = document.createElement("td");
    const num = Number(ratio);
    const pct = Number.isFinite(num) ? Math.max(0, Math.min(100, num * 100)) : 0;
    const wrap = el("div", "cell-bar-wrap");
    wrap.appendChild(el("span", "", formatPercent(num) + (extraText || "")));
    const barCls = pct >= 99.9 ? "full" : pct >= 35 ? "mid" : "low";
    const bar = el("span", "cell-mini-bar " + barCls);
    const fill = document.createElement("i");
    fill.style.width = Math.max(4, pct).toFixed(1) + "%";
    bar.appendChild(fill);
    wrap.appendChild(bar);
    td.appendChild(wrap);
    return td;
  }

  function renderAblationTable(modes) {
    const tbody = $("ablation-table-body");
    if (!tbody) {
      return;
    }
    tbody.replaceChildren();
    const order = ["Unprotected Baseline", "Serial+Readback", "Full Harness+ToolSearch"];
    order.forEach(function (key) {
      const m = modes && modes[key];
      if (!m) {
        return;
      }
      const tr = document.createElement("tr");
      if (key === "Full Harness+ToolSearch") {
        tr.className = "row-winner";
      }
      tr.appendChild(el("td", "", m.mode || key));
      tr.appendChild(el("td", "", String(m.exposed_tool_count || 0)));
      tr.appendChild(makePercentCell(m.success_rate, " (" + m.passed_count + "/" + m.task_count + ")"));
      tr.appendChild(makePercentCell(m.silent_failure_catch_rate));
      tr.appendChild(makePercentCell(m.guardrail_block_accuracy));
      tr.appendChild(makePercentCell(m.rollback_integrity));
      tr.appendChild(makePercentCell(m.concurrent_violation_handling));
      tr.appendChild(el("td", "", String(m.schema_tokens || 0)));
      tr.appendChild(el("td", "", String(m.total_tokens || 0)));
      tbody.appendChild(tr);
    });
  }

  function updateAblationKpis(data) {
    const modes = (data && data.modes) || {};
    const full = modes["Full Harness+ToolSearch"] || {};
    const base = modes["Unprotected Baseline"] || {};
    const engine = fx();
    const fullPct = Number(full.success_rate !== undefined ? full.success_rate * 100 : 100);
    const catchPct = Number(
      full.silent_failure_catch_rate !== undefined ? full.silent_failure_catch_rate * 100 : 100
    );
    const baseTok = Number(base.schema_tokens || 3586);
    const fullTok = Number(full.schema_tokens || 289);
    const savPct = baseTok > 0 ? ((baseTok - fullTok) / baseTok) * 100 : 91.9;

    if (engine) {
      engine.animateCounter($("abl-kpi-success"), fullPct, { decimals: 1, suffix: "%" });
      engine.animateCounter($("abl-kpi-savings"), savPct, { decimals: 1, suffix: "%" });
      engine.animateCounter($("abl-kpi-catch"), catchPct, { decimals: 1, suffix: "%" });
    }
    const seedEl = $("abl-kpi-seed");
    if (seedEl) seedEl.textContent = "SEED " + ((data && data.seed) || 42);
    const hashHint = $("abl-kpi-hash-hint");
    if (hashHint && data && data.sha256) {
      hashHint.textContent = "SHA-256 · " + String(data.sha256).slice(0, 12) + "...";
    }
  }

  async function loadAblationSummary() {
    try {
      const res = await apiRequest("/api/workbench/ablation");
      if (!res.ok || !res.data || !res.data.ok) {
        return;
      }
      state.ablationData = res.data;
      renderSuccessRateSvg(res.data.modes || {});
      renderSchemaTokensSvg(res.data.modes || {});
      renderCapabilityRadarSvg(res.data.modes || {});
      renderAblationTable(res.data.modes || {});
      updateAblationKpis(res.data);

      const pill = $("ablation-status-pill");
      if (pill) {
        pill.textContent =
          "任务数 " +
          (res.data.task_count || 18) +
          " · seed=" +
          (res.data.seed || 42) +
          (res.data.determinism_verified ? " · 确定性已验证" : "");
        pill.classList.toggle("pass", Boolean(res.data.determinism_verified));
      }
      const shaNode = $("ablation-baseline-sha");
      if (shaNode && res.data.sha256) {
        shaNode.textContent = "基线 JSON SHA-256: " + res.data.sha256.slice(0, 16) + "...";
      }
    } catch (err) {
      showToast("加载消融基线数据失败：" + err.message, "error");
    }
  }

  async function runReproducibleAblation() {
    const btn = $("btn-run-ablation");
    const reportNode = $("ablation-run-report");
    btn.disabled = true;
    btn.textContent = "正在复现消融...";

    try {
      const res = await apiRequest("/api/workbench/ablation/run", {
        method: "POST",
        body: { seed: 42 },
      });
      const data = res.data || {};
      if (!res.ok || !data.ok) {
        showToast("消融复现失败：" + (data.error || "未知错误"), "error");
        return;
      }
      renderSuccessRateSvg(data.modes || {});
      renderSchemaTokensSvg(data.modes || {});
      renderCapabilityRadarSvg(data.modes || {});
      renderAblationTable(data.modes || {});
      updateAblationKpis(data);

      reportNode.replaceChildren();
      reportNode.classList.remove("muted-note");
      const rows = [
        ["确定性校验 (determinism_verified)", data.determinism_verified ? "PASS" : "FAIL"],
        ["基线逐字节一致 (baseline_sha256_match)", data.baseline_sha256_match ? "完全一致" : "存在差异"],
        ["JSON SHA-256", (data.generated_sha256 && data.generated_sha256["ablation_results.json"]) || "-"],
        ["Report MD SHA-256", (data.generated_sha256 && data.generated_sha256["ablation_report.md"]) || "-"],
      ];
      rows.forEach(function (pair) {
        const kv = el("div", "report-kv");
        kv.appendChild(el("span", "", pair[0]));
        kv.appendChild(el("strong", "", pair[1]));
        reportNode.appendChild(kv);
      });
      const allExact = Boolean(data.determinism_verified && data.baseline_sha256_match);
      showToast(
        allExact
          ? "已完成隔离目录消融复现，确定性与 SHA-256 逐字节一致！"
          : "消融复现已完成，但检测到确定性或基线 SHA-256 存在差异，请核对报告。",
        allExact ? "success" : "error"
      );
      await pollEvents();
    } catch (err) {
      showToast("执行消融复现异常：" + err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "重新复现消融 (--seed 42)";
    }
  }

  async function runSelfChecks() {
    const btn = $("btn-run-self-check");
    const reportNode = $("self-check-report");
    btn.disabled = true;
    btn.textContent = "自检中...";

    try {
      const res = await apiRequest("/api/workbench/self-check", {
        method: "POST",
        body: {},
      });
      const data = res.data || {};
      const paper = data.paper || {};
      const skills = data.skills || {};

      reportNode.replaceChildren();
      reportNode.classList.remove("muted-note");
      const items = [
        ["整体自检状态", data.passed ? "PASS (全部通过)" : "FAIL (存在错误)"],
        [
          "check-paper 论文一致性",
          (paper.passed ? "PASS" : "FAIL") +
            " · 文件 " +
            ((paper.checked_files && paper.checked_files.length) || 0) +
            " 篇 · 错误 " +
            ((paper.errors && paper.errors.length) || 0),
        ],
        [
          "skill_validator AAIF 规范",
          (skills.passed ? "PASS" : "FAIL") +
            " · 文件 " +
            ((skills.checked_files && skills.checked_files.length) || 0) +
            " 项 · 错误 " +
            ((skills.errors && skills.errors.length) || 0),
        ],
        ["检查时间 (UTC)", data.checked_at_utc || "-"],
      ];
      items.forEach(function (pair) {
        const kv = el("div", "report-kv");
        kv.appendChild(el("span", "", pair[0]));
        kv.appendChild(el("strong", "", pair[1]));
        reportNode.appendChild(kv);
      });
      if ((paper.errors && paper.errors.length) || (skills.errors && skills.errors.length)) {
        const errPre = el(
          "pre",
          "code-block compact",
          formatJson({ paper_errors: paper.errors || [], skills_errors: skills.errors || [] })
        );
        reportNode.appendChild(errPre);
      }
      showToast(data.passed ? "论文一致性与 AAIF 规范自检全部通过。" : "自检发现异常，请查看报告。", data.passed ? "success" : "error");
      await pollEvents();
    } catch (err) {
      showToast("运行规范自检异常：" + err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "运行论文与 AAIF 规范自检";
    }
  }

  /* =========================================================
     模型设置弹窗（严格密钥脱敏与条件提交）
  ========================================================= */
  function showSettingsFeedback(message, isOk) {
    const fb = $("settings-feedback");
    if (!fb) {
      return;
    }
    fb.classList.remove("hidden", "ok", "error");
    fb.classList.add(isOk ? "ok" : "error");
    fb.textContent = message;
  }

  function populateSettingsForm(settings) {
    if (!settings) {
      return;
    }
    $("local-model-options").replaceChildren();
    $("setting-provider").value = settings.provider || "mock_demo";
    $("setting-base-url").value = settings.base_url || "";
    $("setting-model").value = settings.model || "";
    $("setting-temperature").value =
      settings.temperature !== undefined ? String(settings.temperature) : "0.2";
    $("setting-max-rounds").value =
      settings.max_tool_rounds !== undefined && settings.max_tool_rounds !== null
        ? String(settings.max_tool_rounds)
        : "0";
    // 绝不在密码框回显任何密钥，仅在用户输入新 Key 时提交
    $("setting-api-key").value = "";

    const keyStatus = $("setting-key-status");
    if (settings.has_api_key && settings.api_key_masked) {
      keyStatus.textContent =
        "已保存密钥：" + settings.api_key_masked + "（仅限原服务和地址）";
    } else {
      keyStatus.textContent = "当前未保存 API Key（Mock 模式无需密钥）";
    }
  }

  async function openSettingsModal() {
    const modal = $("settings-modal");
    const fb = $("settings-feedback");
    if (fb) fb.classList.add("hidden");
    modal.classList.remove("hidden");

    try {
      const res = await apiRequest("/api/workbench/settings");
      if (res.ok && res.data && res.data.settings) {
        state.settings = res.data.settings;
        populateSettingsForm(state.settings);
      }
    } catch (err) {
      showSettingsFeedback("拉取设置失败：" + err.message, false);
    }
  }

  function closeSettingsModal() {
    $("settings-modal").classList.add("hidden");
    $("setting-api-key").value = "";
  }

  function collectSettingsPayload() {
    const rawMaxRounds = ($("setting-max-rounds").value || "").trim();
    const parsedMaxRounds = rawMaxRounds === "" ? 0 : parseInt(rawMaxRounds, 10);
    const payload = {
      provider: $("setting-provider").value,
      base_url: ($("setting-base-url").value || "").trim(),
      model: ($("setting-model").value || "").trim(),
      temperature: parseFloat($("setting-temperature").value || "0.2"),
      max_tool_rounds: Number.isFinite(parsedMaxRounds) && parsedMaxRounds >= 0 ? parsedMaxRounds : 0,
    };
    const rawKey = ($("setting-api-key").value || "").trim();
    if (rawKey) {
      payload.api_key = rawKey;
    }
    return payload;
  }

  let settingsProbe = 0;
  async function testSettingsConnection({ discover = false } = {}) {
    const probe = ++settingsProbe;
    const body = collectSettingsPayload();
    if (discover) {
      body.api_key = "";
      body.list_models_only = true;
    }
    const btn = $("btn-test-settings");
    btn.disabled = true;
    btn.textContent = "测试中...";
    try {
      const res = await apiRequest("/api/workbench/settings/test", {
        method: "POST",
        body,
      });
      if (probe !== settingsProbe || body.base_url !== $("setting-base-url").value.trim() ||
          body.provider !== $("setting-provider").value) return;
      const data = res.data || {};
      const ok = Boolean(data.ok || data.success);
      if (ok && Array.isArray(data.local_model_ids)) {
        const ids = data.local_model_ids;
        const model = $("setting-model");
        $("local-model-options").replaceChildren(...ids.map(id => new Option(id, id)));
        if (!ids.length) return showSettingsFeedback("本地服务已连接，未找到可用模型。", false);
        if (ids.length === 1 && !model.value.trim()) model.value = ids[0];
        if (ids.includes(model.value.trim())) {
          return showSettingsFeedback("本地服务已连接，已找到模型 " + model.value.trim() + "。", true);
        }
        return showSettingsFeedback("已连接，请在模型名称中选择本机已安装的模型。", false);
      }
      if (discover && !ok) return showSettingsFeedback("未连接到本机 Ollama。启动 Ollama 后请点击「测试连接」。", false);
      showSettingsFeedback(
        data.message || data.error || (ok ? "连接测试成功。" : "连接测试失败。"),
        ok
      );
    } catch (err) {
      showSettingsFeedback("连接测试请求失败：" + err.message, false);
    } finally {
      if (probe === settingsProbe) {
        btn.disabled = false;
        btn.textContent = "测试连接";
      }
    }
  }

  async function saveSettings() {
    if ($("setting-provider").value === "openai_compat" &&
        $("setting-base-url").value.trim() === PROVIDER_PRESETS.ollama.base_url && !$("setting-model").value.trim()) {
      return showSettingsFeedback("请选择或输入本机 Ollama 模型名称。", false);
    }
    const btn = $("btn-save-settings");
    btn.disabled = true;
    btn.textContent = "保存中...";
    try {
      const res = await apiRequest("/api/workbench/settings", {
        method: "POST",
        body: collectSettingsPayload(),
      });
      const data = res.data || {};
      if (!res.ok || !data.ok) {
        showSettingsFeedback("保存失败：" + (data.error || "参数非法"), false);
        return;
      }
      state.settings = data.settings;
      populateSettingsForm(state.settings);
      showSettingsFeedback("设置已保存到本地工作台配置。", true);
      await refreshState();
    } catch (err) {
      showSettingsFeedback("保存请求失败：" + err.message, false);
    } finally {
      btn.disabled = false;
      btn.textContent = "保存设置";
    }
  }

  /* =========================================================
     Raycast 风格全局命令面板 (Ctrl+K)
  ========================================================= */
  function buildPaletteCommands() {
    const cmds = [
      { group: "视图导航", title: "创作与 AI 协作工作台", sub: "上方 2.5D 白模画板 + 下方 AI 实时协作对话", tag: "Alt+1", run: function () { switchView("workspace"); } },
      { group: "视图导航", title: "工具演练台", sub: "浏览 16 工具集 / 50 中文注释 UE5 工具并手动执行", tag: "Alt+2", run: function () { switchView("tools"); } },
      { group: "视图导航", title: "agy & 日志监控", sub: "外部 MCP 一键接入、实时审计流与 8765 日志环", tag: "Alt+3", run: function () { switchView("monitor"); } },

      { group: "创作工坊配方", title: "配方：画板白盒直出 (sketch_blockout)", sub: "将 2D 俯视/立面画板中的墙段、门洞、柱子、掩体与靶标直出 UE5", tag: "STUDIO", run: function () { switchView("workspace"); if (window.UE5Studio && window.UE5Studio.selectRecipe) window.UE5Studio.selectRecipe("sketch_blockout"); } },
      { group: "创作工坊配方", title: "配方：参数化房间 / 靶场大厅 (parametric_room)", sub: "按长宽高、壁厚、门洞与屋顶横梁数量一键生成围合大厅", tag: "STUDIO", run: function () { switchView("workspace"); if (window.UE5Studio && window.UE5Studio.selectRecipe) window.UE5Studio.selectRecipe("parametric_room"); } },
      { group: "创作工坊配方", title: "配方：柱阵 / 掩体阵列 (prop_array)", sub: "以确定性种子生成线性、网格或环形柱阵与掩体", tag: "STUDIO", run: function () { switchView("workspace"); if (window.UE5Studio && window.UE5Studio.selectRecipe) window.UE5Studio.selectRecipe("prop_array"); } },
      { group: "创作工坊配方", title: "配方：氛围三点布光 + 后期曝光 (lighting_rig)", sub: "Candela 主辅轮廓三点光与无界 PostProcessVolume", tag: "STUDIO", run: function () { switchView("workspace"); if (window.UE5Studio && window.UE5Studio.selectRecipe) window.UE5Studio.selectRecipe("lighting_rig"); } },
      { group: "创作工坊配方", title: "配方：PBR / 霓虹动态材质套组 (neon_material_pack)", sub: "母材质与多渐变 MaterialInstanceConstant，带 PIE 存盘双保险", tag: "STUDIO", run: function () { switchView("workspace"); if (window.UE5Studio && window.UE5Studio.selectRecipe) window.UE5Studio.selectRecipe("neon_material_pack"); } },

      { group: "核心操作", title: "切换至 Sim 仿真模式", sub: "零风险本地确定性 UE 仿真适配器", tag: "BACKEND", run: function () { switchBackend("sim"); } },
      { group: "核心操作", title: "切换至 UE 5.8.4 实机模式", sub: "连接 127.0.0.1:30010 / 8000 本地编辑器", tag: "BACKEND", run: function () { switchBackend("ue5_live"); } },
      { group: "核心操作", title: "打开大模型 Provider 设置", sub: "配置 OpenAI / DeepSeek / Gemini / Ollama", tag: "CONFIG", run: openSettingsModal },
      { group: "核心操作", title: "立即刷新端口与事件流", sub: "重新探测 8765 / 8766 / 30010 / 8000", tag: "SYNC", run: function () { refreshState(); pollEvents(); } },
      { group: "核心操作", title: "清空当前对话会话", sub: "重置下方 AI 协作对话记录", tag: "CHAT", run: clearChatSession },

      { group: "工作室主题", title: "主题：极曜黑曜 (Obsidian Aurora)", sub: "深空黑曜 + 虚幻青蓝 + 翡翠遥测（默认）", tag: "THEME", run: function () { if (fx()) fx().setTheme("obsidian"); } },
      { group: "工作室主题", title: "主题：虚幻钛金 (Unreal Gold)", sub: "碳素石墨 + 影院流金 + 冰川青", tag: "THEME", run: function () { if (fx()) fx().setTheme("unreal-gold"); } },
      { group: "工作室主题", title: "主题：量子星云 (Cyber Violet)", sub: "午夜靛紫 + 极光洋红 + 霓虹青", tag: "THEME", run: function () { if (fx()) fx().setTheme("cyber-violet"); } },
      { group: "工作室主题", title: "主题：极昼霜白 (Arctic Slate)", sub: "高对比浅色磨砂玻璃，适合白天或论文截图", tag: "THEME", run: function () { if (fx()) fx().setTheme("arctic-slate"); } },

      { group: "视效与音效", title: "动效档位：极致炫彩 (Ultra)", sub: "全粒子网格 + 3D 微倾 + 胶片噪点 + 示波器", tag: "FX", run: function () { if (fx()) fx().setFxTier("ultra"); } },
      { group: "视效与音效", title: "动效档位：沉浸微动 (Balanced)", sub: "轻量网格粒子与平滑玻璃过渡", tag: "FX", run: function () { if (fx()) fx().setFxTier("balanced"); } },
      { group: "视效与音效", title: "动效档位：极简省电 (Minimal)", sub: "关闭动态画布与模糊，最低 GPU 占用", tag: "FX", run: function () { if (fx()) fx().setFxTier("minimal"); } },
      {
        group: "视效与音效",
        title: "切换 Web Audio 琉璃微音效",
        sub: "纯离线合成点击/通过/拦截提示音",
        tag: "AUDIO",
        run: function () {
          const eng = fx();
          if (eng) eng.setSoundEnabled(!eng.getState().soundEnabled);
        },
      },
    ];

    HERO_SCENARIOS.forEach(function (sc) {
      cmds.push({
        group: "快捷演练",
        title: sc.prompt,
        sub: sc.sub,
        tag: sc.tag,
        run: function () {
          switchView("chat");
          $("chat-input").value = sc.prompt;
          updateCharCounter();
          submitChatMessage(sc.prompt);
        },
      });
    });

    if (state.catalog && Array.isArray(state.catalog.toolsets)) {
      state.catalog.toolsets.forEach(function (ts) {
        (ts.tools || []).forEach(function (toolDef) {
          cmds.push({
            group: "UE5 规范工具",
            title: toolDef.name + (toolDef.title_zh ? " · " + toolDef.title_zh : ""),
            sub: "[" + ts.name + "] " + (toolDef.description_zh || toolDef.description || ""),
            tag: classifyToolRisk(toolDef).label,
            run: function () {
              switchView("tools");
              selectCatalogTool(ts.name, toolDef);
            },
          });
        });
      });
    }
    return cmds;
  }

  function renderPaletteResults(query) {
    const list = $("palette-results");
    const countNode = $("palette-count");
    if (!list) return;
    const q = (query || "").trim().toLowerCase();
    const all = buildPaletteCommands();
    const matched = all.filter(function (c) {
      if (!q) return c.group !== "UE5 规范工具";
      return (
        c.title.toLowerCase().includes(q) ||
        c.sub.toLowerCase().includes(q) ||
        c.group.toLowerCase().includes(q) ||
        c.tag.toLowerCase().includes(q)
      );
    }).slice(0, 36);

    state.paletteItems = matched;
    if (state.paletteIndex >= matched.length) {
      state.paletteIndex = 0;
    }
    list.replaceChildren();

    if (matched.length === 0) {
      list.appendChild(el("div", "muted-note", "未找到匹配的命令或工具，换个关键词试试吧～"));
      if (countNode) countNode.textContent = "0 项";
      return;
    }

    let lastGroup = "";
    matched.forEach(function (item, idx) {
      if (item.group !== lastGroup) {
        lastGroup = item.group;
        list.appendChild(el("div", "palette-group-label", item.group));
      }
      const btn = el("button", "palette-item" + (idx === state.paletteIndex ? " active" : ""));
      btn.type = "button";
      btn.setAttribute("role", "option");
      const left = el("div", "palette-item-left");
      left.appendChild(el("span", "palette-item-title", item.title));
      left.appendChild(el("span", "palette-item-sub", item.sub));
      btn.appendChild(left);
      btn.appendChild(el("span", "palette-item-tag", item.tag));
      btn.addEventListener("pointerenter", function () {
        state.paletteIndex = idx;
        list.querySelectorAll(".palette-item").forEach(function (n, i) {
          n.classList.toggle("active", i === idx);
        });
      });
      btn.addEventListener("click", function () {
        closeCommandPalette();
        item.run();
      });
      list.appendChild(btn);
    });

    if (countNode) {
      countNode.textContent = q ? matched.length + " 项匹配" : matched.length + " 快捷项（输入搜 50 工具）";
    }
  }

  function openCommandPalette() {
    const modal = $("command-palette");
    const input = $("palette-input");
    if (!modal || !input) return;
    state.paletteOpen = true;
    state.paletteIndex = 0;
    modal.classList.remove("hidden");
    input.value = "";
    renderPaletteResults("");
    setTimeout(function () { input.focus(); }, 20);
    if (!state.catalog) {
      loadCatalog().then(function () {
        if (state.paletteOpen) renderPaletteResults(input.value || "");
      });
    }
  }

  function closeCommandPalette() {
    const modal = $("command-palette");
    state.paletteOpen = false;
    if (modal) modal.classList.add("hidden");
  }

  /* =========================================================
     事件绑定与启动初始化
  ========================================================= */
  function renderLiveBenchmarkReport(report) {
    const badge = $("live-benchmark-badge");
    const body = $("live-benchmark-body");
    if (!body) return;
    body.replaceChildren();
    if (!report) {
      if (badge) {
        badge.textContent = "尚无实机报告";
        badge.className = "metric-pill";
      }
      body.appendChild(
        el(
          "div",
          "muted-note",
          "尚无已保存报告。点击右上角「Sim 离线 10 题自检」或连接 UE 5.8.4 后点击「运行 UE 5.8 实机 10 题基准」（绝不保存 .umap）。"
        )
      );
      return;
    }

    const modeTxt = report.mode === "live" ? "UE 5.8.4 实机" : "Sim 离线仿真";
    const passCnt = Number(report.passed_count || 0);
    const totalCnt = Number(report.task_count || 0);
    const rate = report.pass_rate !== undefined ? report.pass_rate : 0;
    if (badge) {
      badge.textContent = modeTxt + " · " + passCnt + "/" + totalCnt + " (" + rate + "%)";
      badge.className = "metric-pill " + (report.ok ? "accent" : "");
    }

    const metaTxt =
      "模式：" +
      modeTxt +
      " · 总耗时 " +
      (report.total_duration_ms || 0) +
      " ms · 关卡零残留恢复：" +
      (report.level_clean_restored ? "是" : "否") +
      (report.mode === "live" && report.baseline_actors !== undefined
        ? "（基线 " + report.baseline_actors + " -> 清理 " + (report.cleanup_removed || 0) + " -> 结束 " + report.final_actors + "）"
        : "");
    body.appendChild(el("div", "muted-note", metaTxt));
    if (report.error) {
      body.appendChild(el("div", "studio-exec-status fail", String(report.error)));
    }

    const tasks = Array.isArray(report.tasks) ? report.tasks : [];
    if (tasks.length === 0) return;

    const tbl = el("table", "live-bench-table");
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    ["ID", "评测任务", "状态", "耗时 (ms)", "实测证据"].forEach(function (h) {
      hr.appendChild(el("th", "", h));
    });
    thead.appendChild(hr);
    tbl.appendChild(thead);

    const tbody = document.createElement("tbody");
    tasks.forEach(function (t) {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "mono-num", String(t.id || "")));
      tr.appendChild(el("td", "", String(t.title || "")));
      const stTd = document.createElement("td");
      stTd.appendChild(el("span", "status-pill " + (t.passed ? "pass" : "fail"), t.passed ? "PASS" : "FAIL"));
      tr.appendChild(stTd);
      tr.appendChild(el("td", "mono-num", String(t.duration_ms || 0)));
      const evStr = JSON.stringify(t.evidence || {});
      tr.appendChild(el("td", "live-bench-evidence", evStr.length > 140 ? evStr.slice(0, 137) + "..." : evStr));
      tbody.appendChild(tr);
    });
    tbl.appendChild(tbody);
    body.appendChild(tbl);
  }

  async function loadLiveBenchmark() {
    try {
      const res = await apiRequest("/api/workbench/live-benchmark");
      if (res.ok && res.data && res.data.ok) {
        renderLiveBenchmarkReport(res.data.has_report ? res.data.report : null);
      }
    } catch (_err) {
      // 忽略网络抖动
    }
  }

  async function runLiveBenchmark(mode) {
    const simBtn = $("btn-run-live-bench-sim");
    const ueBtn = $("btn-run-live-bench-ue");
    const body = $("live-benchmark-body");
    if (simBtn) simBtn.disabled = true;
    if (ueBtn) ueBtn.disabled = true;
    if (body) {
      body.textContent = mode === "live"
        ? "正在连接 127.0.0.1:30010 执行 10 项 UE 5.8.4 实机端到端评测（含布尔门窗/弧形墙/语义着色、360° 环拍 GIF、双向同步与自动清理）..."
        : "正在执行 10 项离线 Sim 端到端评测...";
    }
    try {
      const res = await apiRequest("/api/workbench/live-benchmark/run", {
        method: "POST",
        body: { mode: mode, save_report: false },
      });
      const data = res.data || {};
      if (data.report) {
        renderLiveBenchmarkReport(data.report);
        showToast(
          (mode === "live" ? "UE 5.8 实机" : "Sim 离线") +
            " " +
            (data.report.task_count || 8) +
            " 项基准完成：" +
            (data.report.passed_count || 0) +
            "/" +
            (data.report.task_count || 0),
          data.report.ok ? "success" : "error"
        );
      } else {
        const errMsg = "基准执行失败：" + (data.error || "未知错误");
        if (body) {
          body.textContent = "";
          body.appendChild(el("div", "studio-exec-status fail", errMsg));
        }
        showToast(errMsg, "error");
      }
    } catch (err) {
      const errMsg = "基准请求异常：" + (err && err.message ? err.message : String(err));
      if (body) {
        body.textContent = "";
        body.appendChild(el("div", "studio-exec-status fail", errMsg));
      }
      showToast(errMsg, "error");
    } finally {
      if (simBtn) simBtn.disabled = false;
      if (ueBtn) ueBtn.disabled = false;
    }
  }

  function bindEvents() {
    // 顶部栏
    $("btn-backend-sim").addEventListener("click", function () {
      switchBackend("sim");
    });
    $("btn-backend-live").addEventListener("click", function () {
      switchBackend("ue5_live");
    });
    $("btn-refresh-state").addEventListener("click", async function () {
      const btn = $("btn-refresh-state");
      btn.classList.add("is-spinning");
      try {
        await Promise.all([refreshState(), pollEvents()]);
      } finally {
        setTimeout(function () { btn.classList.remove("is-spinning"); }, 420);
      }
    });
    const palBtn = $("btn-open-palette");
    if (palBtn) {
      palBtn.addEventListener("click", openCommandPalette);
    }
    $("btn-open-settings").addEventListener("click", openSettingsModal);
    $("btn-chat-settings").addEventListener("click", openSettingsModal);
    $("btn-close-toast").addEventListener("click", hideToast);

    // 全局快捷键：Ctrl+K 命令面板、Esc 关闭弹窗、Alt+1..4 速切视图
    document.addEventListener("keydown", function (ev) {
      if (ev.isComposing || ev.keyCode === 229) return;
      if (document.querySelector?.("dialog[open]") || $("editor-dialog")?.open) return;
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        if (state.paletteOpen) closeCommandPalette();
        else openCommandPalette();
        return;
      }
      if (ev.key === "Escape") {
        if (ev.defaultPrevented) return;
        const lb = $("sketch-lightbox");
        if (lb && !lb.classList.contains("hidden")) {
          closeLightbox();
          return;
        }
        if (state.paletteOpen) {
          closeCommandPalette();
          return;
        }
        const sm = $("settings-modal");
        if (sm && !sm.classList.contains("hidden")) {
          closeSettingsModal();
          return;
        }
        const cp = $("ue-conn-popover");
        const cpBtn = $("btn-ue-conn-pill");
        if (cp && !cp.classList.contains("hidden")) {
          cp.classList.add("hidden");
          if (cpBtn) cpBtn.setAttribute("aria-expanded", "false");
          return;
        }
        const ap = $("appearance-popover");
        const apBtn = $("btn-appearance-menu");
        if (ap && !ap.classList.contains("hidden")) {
          ap.classList.add("hidden");
          if (apBtn) apBtn.setAttribute("aria-expanded", "false");
          return;
        }
        if (ev.target && ev.target.closest && ev.target.closest("input, textarea, select, [contenteditable='true']")) {
          ev.target.blur?.();
          return;
        }
        if (window.UE5Studio && typeof window.UE5Studio.handleEscape === "function") {
          window.UE5Studio.handleEscape();
        }
      }
      if (ev.altKey && !ev.ctrlKey && !ev.metaKey) {
        const viewMap = { "1": "workspace", "2": "tools", "3": "monitor" };
        if (viewMap[ev.key]) {
          ev.preventDefault();
          const targetV = viewMap[ev.key];
          // 极简模式下按 Alt+2/3 切换高级视图时自动开启开发者模式，防止藏掉导航栏被困死
          if (targetV !== "workspace" && !document.body.classList.contains("dev-mode")) {
            const devBtn = $("btn-dev-mode-toggle");
            if (devBtn) devBtn.click();
          }
          switchView(targetV);
        }
      }
    });

    // 命令面板事件
    const palBackdrop = $("palette-backdrop");
    if (palBackdrop) palBackdrop.addEventListener("click", closeCommandPalette);
    const palInput = $("palette-input");
    if (palInput) {
      palInput.addEventListener("input", function (ev) {
        state.paletteIndex = 0;
        renderPaletteResults(ev.target.value || "");
      });
      palInput.addEventListener("keydown", function (ev) {
        if (ev.key === "ArrowDown") {
          ev.preventDefault();
          if (state.paletteItems.length > 0) {
            state.paletteIndex = (state.paletteIndex + 1) % state.paletteItems.length;
            renderPaletteResults(palInput.value || "");
          }
        } else if (ev.key === "ArrowUp") {
          ev.preventDefault();
          if (state.paletteItems.length > 0) {
            state.paletteIndex =
              (state.paletteIndex - 1 + state.paletteItems.length) % state.paletteItems.length;
            renderPaletteResults(palInput.value || "");
          }
        } else if (ev.key === "Enter") {
          ev.preventDefault();
          const chosen = state.paletteItems[state.paletteIndex];
          if (chosen) {
            closeCommandPalette();
            chosen.run();
          }
        }
      });
    }

    // 左侧导航 Tab
    document.querySelectorAll(".nav-tab").forEach(function (tabBtn) {
      tabBtn.addEventListener("click", function () {
        switchView(tabBtn.dataset.view);
      });
    });

    // 视图 1：合并协作工作台（居中画板按钮）
    $("btn-chat-clear").addEventListener("click", clearChatSession);
    const openStudioBtn = $("btn-chat-open-studio");
    if (openStudioBtn) {
      openStudioBtn.addEventListener("click", function () {
        switchView("workspace");
        const fitBtn = $("btn-studio-fit");
        if (fitBtn) fitBtn.click();
      });
    }
    const lbBackdrop = $("sketch-lightbox-backdrop");
    if (lbBackdrop) lbBackdrop.addEventListener("click", closeLightbox);
    const lbClose = $("btn-close-lightbox");
    if (lbClose) lbClose.addEventListener("click", closeLightbox);
    document.querySelectorAll(".prompt-pill").forEach(function (pill) {
      pill.addEventListener("click", function () {
        const prompt = pill.dataset.prompt || pill.textContent || "";
        $("chat-input").value = prompt;
        updateCharCounter();
        submitChatMessage(prompt);
      });
    });
    $("chat-composer").addEventListener("submit", function (ev) {
      ev.preventDefault();
      submitChatMessage($("chat-input").value);
    });
    // 极简顶栏 UE5 连接弹层与「开发者模式」切换按钮（互斥关闭全部浮层，防叠罗汉与点击穿透）
    const connPillBtn = $("btn-ue-conn-pill");
    const connPopover = $("ue-conn-popover");
    if (connPillBtn && connPopover) {
      connPillBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        const opening = connPopover.classList.contains("hidden");
        if (opening) {
          const ap = $("appearance-popover");
          const apBtn = $("btn-appearance-menu");
          if (ap) ap.classList.add("hidden");
          if (apBtn) apBtn.setAttribute("aria-expanded", "false");
          if (window.UE5Studio && typeof window.UE5Studio.closeStudioPopovers === "function") {
            window.UE5Studio.closeStudioPopovers();
          }
        }
        connPopover.classList.toggle("hidden", !opening);
        connPillBtn.setAttribute("aria-expanded", opening ? "true" : "false");
        if (opening) fitTopbarPopover(connPopover);
        if (opening && fx()) {
          fx().syncSegmentedSlider($("backend-switch"));
        }
      });
      document.addEventListener(
        "pointerdown",
        function (ev) {
          if (
            !connPopover.classList.contains("hidden") &&
            !connPopover.contains(ev.target) &&
            !connPillBtn.contains(ev.target)
          ) {
            connPopover.classList.add("hidden");
            connPillBtn.setAttribute("aria-expanded", "false");
            if (ev.target && (ev.target.id === "studio-canvas" || $("ue-live-vp-stage")?.contains(ev.target))) {
              ev.preventDefault();
              ev.stopPropagation();
            }
          }
        },
        true
      );
    }

    const devModeBtn = $("btn-dev-mode-toggle");
    if (devModeBtn) {
      devModeBtn.addEventListener("click", function () {
        const on = !document.body.classList.contains("dev-mode");
        document.body.classList.toggle("dev-mode", on);
        devModeBtn.classList.toggle("active", on);
        devModeBtn.setAttribute("aria-pressed", on ? "true" : "false");
        devModeBtn.textContent = on ? "退出开发者" : "开发者";
        // 退出开发者模式时若正停留在工具演练台或日志监控，同步切回主画板防止 ViewTransition 异步撕裂
        if (!on && state.activeView !== "workspace") {
          switchView("workspace", { immediate: true });
        }
        const ci = $("chat-input");
        if (ci) ci.style.height = "";
        if (state.chatRecords.length > 0) renderChatMessages();
        const eng = fx();
        if (eng && typeof eng.onDevModeChange === "function") {
          eng.onDevModeChange(on);
        }
        // 进入开发者模式时，若视口 <1520px 且左右参数/编译栏有展开，自动收起 3D 视口避免五栏挤爆 2D 画布
        if (on && window.innerWidth < 1520) {
          const sGrid = $("studio-grid");
          const hasLeft = sGrid ? !sGrid.classList.contains("is-left-collapsed") : true;
          const hasRight = sGrid ? !sGrid.classList.contains("is-right-collapsed") : true;
          if ((hasLeft || hasRight) && window.UE5Studio && typeof window.UE5Studio.set3dVisible === "function") {
            window.UE5Studio.set3dVisible(false);
          }
        }
        window.requestAnimationFrame(function () {
          if (window.UE5Studio && typeof window.UE5Studio.handleResize === "function") {
            window.UE5Studio.handleResize();
          }
        });
      });
    }

    const chatInputEl = $("chat-input");
    const syncChatInputHeight = function () {
      if (!chatInputEl) return;
      chatInputEl.style.height = "auto";
      chatInputEl.style.height = Math.max(32, Math.min(96, chatInputEl.scrollHeight)) + "px";
    };
    chatInputEl.addEventListener("input", function () {
      updateCharCounter();
      syncChatInputHeight();
    });
    // Enter 直接发送消息，Shift+Enter 换行并自动撑高输入框（兼容中文输入法组合态不误发）
    chatInputEl.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing && ev.keyCode !== 229) {
        ev.preventDefault();
        submitChatMessage(chatInputEl.value);
        window.requestAnimationFrame(syncChatInputHeight);
      }
    });
    $("btn-approve-action").addEventListener("click", function () {
      const apr = state.pendingApprovals[0];
      if (apr) {
        resolveApprovalById(apr.approval_id, true, false);
      }
    });
    $("btn-reject-action").addEventListener("click", function () {
      const apr = state.pendingApprovals[0];
      if (apr) {
        resolveApprovalById(apr.approval_id, false, false);
      }
    });

    // 视图 2：工具演练台
    $("tool-search-input").addEventListener("input", function (ev) {
      renderCatalogList(ev.target.value || "");
    });
    document.querySelectorAll("[data-risk-filter]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        state.riskFilter = chip.dataset.riskFilter || "all";
        document.querySelectorAll("[data-risk-filter]").forEach(function (c) {
          c.classList.toggle("active", c === chip);
        });
        renderCatalogList($("tool-search-input").value || "");
      });
    });
    const toggleAllBtn = $("btn-toggle-all-toolsets");
    if (toggleAllBtn) {
      toggleAllBtn.addEventListener("click", function () {
        state.allToolsetsExpanded = !state.allToolsetsExpanded;
        toggleAllBtn.textContent = state.allToolsetsExpanded ? "全折叠" : "全展开";
        renderCatalogList($("tool-search-input").value || "");
      });
    }
    const fmtBtn = $("btn-format-json");
    if (fmtBtn) {
      fmtBtn.addEventListener("click", function () {
        const ta = $("manual-args-json");
        try {
          const parsed = JSON.parse((ta.value || "{}").trim() || "{}");
          ta.value = formatJson(parsed);
          showToast("参数 JSON 已美化格式化。", "info");
        } catch (err) {
          showToast("JSON 语法错误，无法格式化：" + err.message, "error");
        }
      });
    }
    const copyManBtn = $("btn-copy-manual-result");
    if (copyManBtn) {
      copyManBtn.addEventListener("click", async function () {
        const raw = state.lastManualResult
          ? formatJson(state.lastManualResult)
          : $("manual-result-json").textContent || "";
        const ok = await copyTextSafe(raw);
        copyManBtn.textContent = ok ? "已复制 ✓" : "复制失败";
        setTimeout(function () { copyManBtn.textContent = "复制响应 JSON"; }, 1400);
      });
    }
    $("btn-fill-example").addEventListener("click", fillExampleForCurrentMetaTool);
    $("btn-manual-run").addEventListener("click", runManualTool);
    $("btn-manual-approve").addEventListener("click", function () {
      if (state.manualPendingApproval) {
        resolveApprovalById(state.manualPendingApproval.approval_id, true, true);
      }
    });
    $("btn-manual-reject").addEventListener("click", function () {
      if (state.manualPendingApproval) {
        resolveApprovalById(state.manualPendingApproval.approval_id, false, true);
      }
    });

    // 视图 3：agy & 日志监控
    $("mcp-client-select").addEventListener("change", function (ev) {
      state.mcpClient = ev.target.value || "agy";
      renderMcpSnippetPreview();
    });
    document.querySelectorAll("[data-mcp-tab]").forEach(function (tabBtn) {
      tabBtn.addEventListener("click", function () {
        state.mcpTab = tabBtn.dataset.mcpTab || "http";
        document.querySelectorAll("[data-mcp-tab]").forEach(function (b) {
          b.classList.toggle("active", b === tabBtn);
        });
        if (fx()) fx().syncSegmentedSlider($("mcp-tab-switch"));
        renderMcpSnippetPreview();
      });
    });
    $("btn-copy-mcp-config").addEventListener("click", async function () {
      const text = $("mcp-snippet-preview").textContent || "";
      const btn = $("btn-copy-mcp-config");
      const ok = await copyTextSafe(text);
      $("mcp-copy-feedback").textContent = ok
        ? "已复制到剪贴板，可直接粘贴至客户端 MCP 配置。"
        : "复制未成功，请手动选中上方 JSON 复制。";
      if (ok && btn) {
        btn.textContent = "已复制 ✓";
        setTimeout(function () { btn.textContent = "一键复制 JSON 配置"; }, 1600);
      }
    });
    $("event-source-filter").addEventListener("change", function (ev) {
      state.eventFilter = ev.target.value || "all";
      renderAuditEvents();
    });
    $("btn-toggle-poll").addEventListener("click", function () {
      state.pollingEnabled = !state.pollingEnabled;
      const btn = $("btn-toggle-poll");
      btn.textContent = state.pollingEnabled ? "轮询中 (2s)" : "已暂停";
      btn.classList.toggle("poll-active", state.pollingEnabled);
    });
    $("btn-refresh-events").addEventListener("click", function () {
      pollEvents();
    });
    $("btn-refresh-system-logs").addEventListener("click", refreshSystemLogs);

    // 已移除的消融视图按钮做防御性空值判断，保留向后兼容不抛出空指针异常
    const runAblBtn = $("btn-run-ablation");
    if (runAblBtn) runAblBtn.addEventListener("click", runReproducibleAblation);
    const runSelfBtn = $("btn-run-self-check");
    if (runSelfBtn) runSelfBtn.addEventListener("click", runSelfChecks);
    const lbSimBtn = $("btn-run-live-bench-sim");
    if (lbSimBtn) {
      lbSimBtn.addEventListener("click", function () {
        runLiveBenchmark("sim");
      });
    }
    const lbUeBtn = $("btn-run-live-bench-ue");
    if (lbUeBtn) {
      lbUeBtn.addEventListener("click", function () {
        runLiveBenchmark("live");
      });
    }

    // 主题切换时重绘 SVG 图表以匹配亮/暗配色
    if (fx()) {
      fx().onThemeChange(function () {
        if (state.ablationData && state.ablationData.modes) {
          renderSuccessRateSvg(state.ablationData.modes);
          renderSchemaTokensSvg(state.ablationData.modes);
          renderCapabilityRadarSvg(state.ablationData.modes);
        }
      });
    }

    // 模型设置弹窗
    $("settings-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      saveSettings();
    });
    $("settings-modal-backdrop").addEventListener("click", closeSettingsModal);
    $("btn-close-settings").addEventListener("click", closeSettingsModal);
    $("btn-close-settings-x").addEventListener("click", closeSettingsModal);
    $("btn-test-settings").addEventListener("click", testSettingsConnection);
    $("btn-save-settings").addEventListener("click", saveSettings);
    for (const id of ["setting-provider", "setting-base-url"]) {
      $(id).addEventListener("input", () => {
        $("setting-api-key").value = "";
        $("local-model-options").replaceChildren();
        $("settings-feedback").classList.add("hidden");
      });
    }

    document.querySelectorAll(".preset-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const preset = PROVIDER_PRESETS[btn.dataset.preset];
        if (!preset) {
          return;
        }
        $("setting-api-key").value = "";
        $("local-model-options").replaceChildren();
        $("settings-feedback").classList.add("hidden");
        const previous = collectSettingsPayload();
        $("setting-provider").value = preset.provider;
        $("setting-base-url").value = preset.base_url;
        $("setting-model").value = preset.model;
        if (btn.dataset.preset === "ollama") {
          if (previous.provider === preset.provider && previous.base_url === preset.base_url) {
            $("setting-model").value = previous.model;
          }
          testSettingsConnection({ discover: true });
        }
      });
    });
  }

  /* =========================================================
     v0.3 工作台布局控制器：侧边栏折叠、护栏默认折叠开关、
     左右/上下双拉帘子拖动缩放（带边界夹逼、磁吸缩进与 rAF 重绘节流）
  ========================================================= */
  const LAYOUT_STORAGE_KEYS = {
    sidebarWidth: "ue5_wb_sidebar_width_px",
    sidebarCollapsed: "ue5_wb_sidebar_collapsed",
    chatHeight: "ue5_wb_collab_chat_height_px",
    studioLeftOpen: "ue5_wb_studio_left_open",
    studioRightOpen: "ue5_wb_studio_right_open",
  };
  const SIDEBAR_DEFAULT_W = 224;
  const SIDEBAR_MIN_W = 170;
  const SIDEBAR_MAX_W = 460;
  const SIDEBAR_SNAP_COLLAPSE_W = 110;
  const CHAT_DEFAULT_H = 148;
  const CHAT_MIN_H = 48;
  const CHAT_MINIMIZE_THRESHOLD_H = 74;

  function safeStorageGet(key) {
    try {
      return window.localStorage ? window.localStorage.getItem(key) : null;
    } catch (_err) {
      return null;
    }
  }

  function safeStorageSet(key, val) {
    try {
      if (window.localStorage) {
        window.localStorage.setItem(key, String(val));
      }
    } catch (_err) {
      // 忽略私密模式或沙盒存储不可用
    }
  }

  let layoutResizeRaf = 0;
  /**
   * 节流通知画板重算尺寸算法：
   * 拖拽拉帘子或折叠侧边栏时高频触发，利用 requestAnimationFrame 合并同一帧内
   * 多次尺寸变动，仅在渲染帧前刷新 Canvas 物理 DPR 尺寸与分段滑块，避免布局抖动。
   */
  function scheduleLayoutCanvasSync() {
    if (layoutResizeRaf) return;
    layoutResizeRaf = window.requestAnimationFrame(function () {
      layoutResizeRaf = 0;
      if (window.UE5Studio && typeof window.UE5Studio.handleResize === "function") {
        window.UE5Studio.handleResize();
      }
      const eng = fx();
      if (eng && typeof eng.syncAllSliders === "function") {
        eng.syncAllSliders();
      }
    });
  }

  function applySidebarCollapsed(collapsed) {
    const isCollapsed = Boolean(collapsed);
    document.documentElement.setAttribute("data-sidebar-collapsed", isCollapsed ? "1" : "0");
    const btn = $("btn-sidebar-toggle");
    if (btn) {
      btn.setAttribute("aria-expanded", isCollapsed ? "false" : "true");
      btn.title = isCollapsed ? "展开侧边栏" : "缩进侧边栏以扩大工作台";
      const txt = btn.querySelector(".sidebar-collapse-text");
      if (txt) txt.textContent = isCollapsed ? "展开" : "收起";
    }
    safeStorageSet(LAYOUT_STORAGE_KEYS.sidebarCollapsed, isCollapsed ? "1" : "0");
    scheduleLayoutCanvasSync();
  }

  function applySidebarWidth(px) {
    const clamped = Math.round(Math.max(SIDEBAR_MIN_W, Math.min(SIDEBAR_MAX_W, Number(px) || SIDEBAR_DEFAULT_W)));
    document.documentElement.style.setProperty("--sidebar-width", clamped + "px");
    safeStorageSet(LAYOUT_STORAGE_KEYS.sidebarWidth, clamped);
    scheduleLayoutCanvasSync();
    return clamped;
  }

  function applyCollabChatHeight(px) {
    const ws = $("view-workspace");
    const wsHeight = ws ? ws.getBoundingClientRect().height : window.innerHeight - 60;
    const maxH = Math.max(220, Math.round(wsHeight - 190));
    const clamped = Math.round(Math.max(CHAT_MIN_H, Math.min(maxH, Number(px) || CHAT_DEFAULT_H)));
    document.documentElement.style.setProperty("--collab-chat-height", clamped + "px");
    document.documentElement.setAttribute(
      "data-collab-chat-minimized",
      clamped <= CHAT_MINIMIZE_THRESHOLD_H ? "1" : "0"
    );
    safeStorageSet(LAYOUT_STORAGE_KEYS.chatHeight, clamped);
    scheduleLayoutCanvasSync();
    return clamped;
  }

  function applyStudioSidePanels(leftOpen, rightOpen) {
    const grid = $("studio-grid");
    const leftBtn = $("btn-studio-left-toggle");
    const rightBtn = $("btn-studio-right-toggle");
    if (grid) {
      grid.classList.toggle("is-left-collapsed", !leftOpen);
      grid.classList.toggle("is-right-collapsed", !rightOpen);
    }
    // 开发者模式在 <1520px 屏宽下同时展开左右双栏时，自动收起 3D 视口避免五栏挤爆 2D 画布
    if (
      document.body.classList.contains("dev-mode") &&
      leftOpen &&
      rightOpen &&
      window.innerWidth < 1520 &&
      window.UE5Studio &&
      typeof window.UE5Studio.set3dVisible === "function"
    ) {
      window.UE5Studio.set3dVisible(false);
    }
    if (leftBtn) {
      leftBtn.setAttribute("aria-expanded", leftOpen ? "true" : "false");
      leftBtn.textContent = leftOpen ? "积木/参数 ▾" : "积木/参数 ▸";
      leftBtn.classList.toggle("btn-secondary", leftOpen);
      leftBtn.classList.toggle("btn-ghost", !leftOpen);
    }
    if (rightBtn) {
      rightBtn.setAttribute("aria-expanded", rightOpen ? "true" : "false");
      rightBtn.textContent = rightOpen ? "编译/直出 ▾" : "编译/直出 ▸";
      rightBtn.classList.toggle("btn-secondary", rightOpen);
      rightBtn.classList.toggle("btn-ghost", !rightOpen);
    }
    safeStorageSet(LAYOUT_STORAGE_KEYS.studioLeftOpen, leftOpen ? "1" : "0");
    safeStorageSet(LAYOUT_STORAGE_KEYS.studioRightOpen, rightOpen ? "1" : "0");
    scheduleLayoutCanvasSync();
  }

  function initWorkspaceLayoutControls() {
    // 1. 恢复持久化尺寸（默认侧栏 224px、画板左辅助栏收起、右辅助栏展开、下方对话 230px）
    const savedSideW = parseInt(safeStorageGet(LAYOUT_STORAGE_KEYS.sidebarWidth) || "", 10);
    if (Number.isFinite(savedSideW) && savedSideW >= SIDEBAR_MIN_W) {
      document.documentElement.style.setProperty("--sidebar-width", Math.min(SIDEBAR_MAX_W, savedSideW) + "px");
    }
    applySidebarCollapsed(safeStorageGet(LAYOUT_STORAGE_KEYS.sidebarCollapsed) === "1");

    const savedChatH = parseInt(safeStorageGet(LAYOUT_STORAGE_KEYS.chatHeight) || "", 10);
    if (Number.isFinite(savedChatH) && savedChatH >= CHAT_MIN_H) {
      applyCollabChatHeight(savedChatH);
    } else {
      applyCollabChatHeight(CHAT_DEFAULT_H);
    }

    const leftOpen = safeStorageGet(LAYOUT_STORAGE_KEYS.studioLeftOpen) === "1";
    const rightOpen = safeStorageGet(LAYOUT_STORAGE_KEYS.studioRightOpen) === "1";
    applyStudioSidePanels(leftOpen, rightOpen);

    // 2. 侧边栏展开/缩进按钮
    const sideToggle = $("btn-sidebar-toggle");
    if (sideToggle) {
      sideToggle.addEventListener("click", function () {
        const cur = document.documentElement.getAttribute("data-sidebar-collapsed") === "1";
        applySidebarCollapsed(!cur);
      });
    }

    // 3. 实时护栏折叠开关：缩进态点击护栏小圆点时自动展开侧栏便于查看
    const guardDisclosure = $("guardrail-disclosure");
    if (guardDisclosure) {
      guardDisclosure.addEventListener("toggle", function () {
        if (guardDisclosure.open && document.documentElement.getAttribute("data-sidebar-collapsed") === "1") {
          applySidebarCollapsed(false);
        }
      });
    }

    // 4. 创作工坊左右辅助面板折叠按钮（释放最大画布宽度）
    const leftBtn = $("btn-studio-left-toggle");
    const rightBtn = $("btn-studio-right-toggle");
    if (leftBtn) {
      leftBtn.addEventListener("click", function () {
        const grid = $("studio-grid");
        const curLeftOpen = grid ? !grid.classList.contains("is-left-collapsed") : false;
        const curRightOpen = grid ? !grid.classList.contains("is-right-collapsed") : true;
        applyStudioSidePanels(!curLeftOpen, curRightOpen);
      });
    }
    if (rightBtn) {
      rightBtn.addEventListener("click", function () {
        const grid = $("studio-grid");
        const curLeftOpen = grid ? !grid.classList.contains("is-left-collapsed") : false;
        const curRightOpen = grid ? !grid.classList.contains("is-right-collapsed") : true;
        applyStudioSidePanels(curLeftOpen, !curRightOpen);
      });
    }

    // 5. 竖向拉帘子算法（Pointer Capture + 磁吸缩进阈值 110px + 键盘左右微调）
    const sideSplitter = $("sidebar-splitter");
    if (sideSplitter) {
      let draggingV = false;
      sideSplitter.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0) return;
        draggingV = true;
        sideSplitter.classList.add("is-dragging");
        document.body.classList.add("is-resizing-x");
        if (typeof sideSplitter.setPointerCapture === "function") {
          sideSplitter.setPointerCapture(ev.pointerId);
        }
      });
      sideSplitter.addEventListener("pointermove", function (ev) {
        if (!draggingV) return;
        const x = ev.clientX;
        if (x < SIDEBAR_SNAP_COLLAPSE_W) {
          applySidebarCollapsed(true);
        } else {
          if (document.documentElement.getAttribute("data-sidebar-collapsed") === "1") {
            applySidebarCollapsed(false);
          }
          applySidebarWidth(x);
        }
      });
      const finishV = function (ev) {
        if (!draggingV) return;
        draggingV = false;
        sideSplitter.classList.remove("is-dragging");
        document.body.classList.remove("is-resizing-x");
        if (ev && typeof sideSplitter.releasePointerCapture === "function") {
          try { sideSplitter.releasePointerCapture(ev.pointerId); } catch (_err) {}
        }
        scheduleLayoutCanvasSync();
      };
      sideSplitter.addEventListener("pointerup", finishV);
      sideSplitter.addEventListener("pointercancel", finishV);
      sideSplitter.addEventListener("dblclick", function () {
        applySidebarCollapsed(false);
        applySidebarWidth(SIDEBAR_DEFAULT_W);
      });
      sideSplitter.addEventListener("keydown", function (ev) {
        const curW = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--sidebar-width"), 10) || SIDEBAR_DEFAULT_W;
        if (ev.key === "ArrowLeft") {
          ev.preventDefault();
          applySidebarWidth(curW - 18);
        } else if (ev.key === "ArrowRight") {
          ev.preventDefault();
          applySidebarCollapsed(false);
          applySidebarWidth(curW + 18);
        }
      });
    }

    // 6. 横向拉帘子算法（画板 ↕ 下方 AI 对话区高度缩放 + 极窄自动折叠条 + 三档快捷按钮）
    const hSplitter = $("collab-v-splitter");
    if (hSplitter) {
      let draggingH = false;
      hSplitter.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0 || (ev.target && ev.target.closest && ev.target.closest("button"))) {
          return;
        }
        draggingH = true;
        hSplitter.classList.add("is-dragging");
        document.body.classList.add("is-resizing-y");
        if (typeof hSplitter.setPointerCapture === "function") {
          hSplitter.setPointerCapture(ev.pointerId);
        }
      });
      hSplitter.addEventListener("pointermove", function (ev) {
        if (!draggingH) return;
        const ws = $("view-workspace");
        if (!ws) return;
        const rect = ws.getBoundingClientRect();
        const nextChatH = rect.bottom - ev.clientY - 14;
        applyCollabChatHeight(nextChatH);
      });
      const finishH = function (ev) {
        if (!draggingH) return;
        draggingH = false;
        hSplitter.classList.remove("is-dragging");
        document.body.classList.remove("is-resizing-y");
        if (ev && typeof hSplitter.releasePointerCapture === "function") {
          try { hSplitter.releasePointerCapture(ev.pointerId); } catch (_err) {}
        }
        scheduleLayoutCanvasSync();
      };
      hSplitter.addEventListener("pointerup", finishH);
      hSplitter.addEventListener("pointercancel", finishH);
      hSplitter.addEventListener("dblclick", function (ev) {
        if (ev.target && ev.target.closest && ev.target.closest("button")) return;
        applyCollabChatHeight(CHAT_DEFAULT_H);
      });
      hSplitter.addEventListener("keydown", function (ev) {
        const curH = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--collab-chat-height"), 10) || CHAT_DEFAULT_H;
        if (ev.key === "ArrowUp") {
          ev.preventDefault();
          applyCollabChatHeight(curH + 24);
        } else if (ev.key === "ArrowDown") {
          ev.preventDefault();
          applyCollabChatHeight(curH - 24);
        }
      });
    }

    const minBtn = $("btn-collab-min-chat");
    const midBtn = $("btn-collab-mid-chat");
    const maxBtn = $("btn-collab-max-chat");
    if (minBtn) {
      minBtn.addEventListener("click", function () {
        applyCollabChatHeight(52);
      });
    }
    if (midBtn) {
      midBtn.addEventListener("click", function () {
        applyCollabChatHeight(CHAT_DEFAULT_H);
      });
    }
    if (maxBtn) {
      maxBtn.addEventListener("click", function () {
        const ws = $("view-workspace");
        const target = ws ? Math.round(ws.getBoundingClientRect().height * 0.46) : 380;
        applyCollabChatHeight(Math.max(300, target));
      });
    }

    // 7. 用 ResizeObserver 监听画布容器尺寸变化，自动防抖重绘 Canvas，杜绝模糊与拉伸
    const stageEl = $("studio-canvas-stage");
    if (stageEl && typeof window.ResizeObserver === "function") {
      const ro = new window.ResizeObserver(function () {
        scheduleLayoutCanvasSync();
      });
      ro.observe(stageEl);
    }
  }

  async function init() {
    bindEvents();
    bindTopbarPopovers();
    initWorkspaceLayoutControls();
    renderChatMessages();
    if (window.UE5Studio && typeof window.UE5Studio.onActivated === "function") {
      window.UE5Studio.onActivated();
    }
    await Promise.all([refreshState(), loadChatHistory(), pollEvents()]);
    startEventPolling();
  }

  window.UE5WorkbenchBridge = {
    switchView: switchView,
    getBackendMode: function () {
      return state.backendMode;
    },
    isRcOnline: function () {
      return Boolean(state.rcOnline);
    },
    markDisconnected: markWorkbenchDisconnected,
    fitTopbarPopover: fitTopbarPopover,
    closeGlobalPopovers: function () {
      const cp = $("ue-conn-popover");
      const cpBtn = $("btn-ue-conn-pill");
      if (cp) cp.classList.add("hidden");
      if (cpBtn) cpBtn.setAttribute("aria-expanded", "false");
      const ap = $("appearance-popover");
      const apBtn = $("btn-appearance-menu");
      if (ap) ap.classList.add("hidden");
      if (apBtn) apBtn.setAttribute("aria-expanded", "false");
    },
    showToast: showToast,
    prefillChat: prefillChat,
    sendChat: sendChat,
    refreshTelemetry: function () {
      return Promise.all([refreshState(), pollEvents()]);
    },
    openLightbox: openLightbox,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
