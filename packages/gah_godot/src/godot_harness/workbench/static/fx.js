/* Godot Agent Harness 桌面工作台 — 纯离线动态视觉特效与遥测示波器 */
"use strict";

(function () {
  const STORAGE_THEME = "godot_wb_theme";
  const STORAGE_FX = "godot_wb_fx";

  const VALID_THEMES = ["obsidian", "unreal-gold", "cyber-violet", "arctic-slate"];
  const VALID_FX = ["ultra", "balanced", "minimal"];
  const FX_LABELS = {
    ultra: "FX · 极致",
    balanced: "FX · 均衡",
    minimal: "FX · 省电",
  };

  const THEME_PALETTES = {
    obsidian: { grid: [56, 189, 248], nodeA: [56, 189, 248], nodeB: [129, 140, 248], nodeC: [16, 185, 129], lineAlpha: 0.14, gridAlpha: 0.11 },
    "unreal-gold": { grid: [245, 185, 66], nodeA: [245, 185, 66], nodeB: [251, 146, 60], nodeC: [56, 189, 248], lineAlpha: 0.14, gridAlpha: 0.11 },
    "cyber-violet": { grid: [192, 132, 252], nodeA: [192, 132, 252], nodeB: [34, 211, 238], nodeC: [244, 114, 182], lineAlpha: 0.15, gridAlpha: 0.11 },
    "arctic-slate": { grid: [2, 132, 199], nodeA: [2, 132, 199], nodeB: [79, 70, 229], nodeC: [5, 150, 105], lineAlpha: 0.09, gridAlpha: 0.07 },
  };

  const fxState = {
    theme: "obsidian",
    fxTier: "ultra",
    backendMode: "sim",
    pointerX: 0.5,
    pointerY: 0.4,
    smoothX: 0.5,
    smoothY: 0.4,
    themeListeners: [],
    pulses: [],
  };

  function safeGet(k, fb) {
    try { const v = window.localStorage.getItem(k); return v !== null ? v : fb; } catch (_e) { return fb; }
  }
  function safeSet(k, v) {
    try { window.localStorage.setItem(k, String(v)); } catch (_e) { /* 忽略 */ }
  }

  const ambient = { canvas: null, ctx: null, width: 0, height: 0, dpr: 1, nodes: [], rafId: 0, t: 0, lastFrameMs: 0 };

  function seedNodes(cnt) {
    const out = [];
    for (let i = 0; i < cnt; i += 1) {
      out.push({
        x: Math.random() * Math.max(1, ambient.width),
        y: Math.random() * Math.max(1, ambient.height),
        vx: (Math.random() - 0.5) * 0.25,
        vy: (Math.random() - 0.5) * 0.22,
        r: 1.0 + Math.random() * 1.8,
        depth: 0.4 + Math.random() * 0.7,
        tone: i % 3,
      });
    }
    ambient.nodes = out;
  }

  function resizeAmbient() {
    if (!ambient.canvas) return;
    ambient.dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    ambient.width = window.innerWidth;
    ambient.height = window.innerHeight;
    const tw = Math.max(1, Math.floor(ambient.width * ambient.dpr));
    const th = Math.max(1, Math.floor(ambient.height * ambient.dpr));
    if (ambient.canvas.width !== tw || ambient.canvas.height !== th) {
      ambient.canvas.width = tw;
      ambient.canvas.height = th;
    }
    if (ambient.ctx) ambient.ctx.setTransform(ambient.dpr, 0, 0, ambient.dpr, 0, 0);
    const target = fxState.fxTier === "ultra" ? 36 : fxState.fxTier === "balanced" ? 18 : 0;
    if (ambient.nodes.length !== target) seedNodes(target);
  }

  function renderAmbient(nowMs) {
    ambient.rafId = 0;
    if (!ambient.ctx || !ambient.canvas || document.hidden || fxState.fxTier === "minimal") return;
    if (ambient.lastFrameMs > 0 && nowMs - ambient.lastFrameMs < 33) {
      ambient.rafId = window.requestAnimationFrame(renderAmbient);
      return;
    }
    ambient.lastFrameMs = nowMs;
    ambient.t += 0.016;
    const ctx = ambient.ctx;
    const w = ambient.width;
    const h = ambient.height;
    ctx.clearRect(0, 0, w, h);
    const pal = THEME_PALETTES[fxState.theme] || THEME_PALETTES.obsidian;

    // 透视地面网格
    const horizonY = h * 0.48;
    ctx.strokeStyle = "rgba(" + pal.grid.join(",") + "," + pal.gridAlpha + ")";
    ctx.lineWidth = 1;
    const rows = 10;
    const scroll = (ambient.t * 0.14) % 1;
    for (let i = 0; i < rows; i += 1) {
      const norm = (i + scroll) / rows;
      const y = horizonY + norm * norm * norm * (h - horizonY);
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }

    // 漂浮粒子
    for (let i = 0; i < ambient.nodes.length; i += 1) {
      const n = ambient.nodes[i];
      n.x += n.vx * n.depth;
      n.y += n.vy * n.depth;
      if (n.x < 0) n.x = w;
      if (n.x > w) n.x = 0;
      if (n.y < 0) n.y = h;
      if (n.y > h) n.y = 0;
      const rgb = n.tone === 0 ? pal.nodeA : n.tone === 1 ? pal.nodeB : pal.nodeC;
      ctx.fillStyle = "rgba(" + rgb.join(",") + "," + (0.45 * n.depth).toFixed(2) + ")";
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ambient.rafId = window.requestAnimationFrame(renderAmbient);
  }

  const osc = {
    samples: new Array(90).fill(0),
    phase: 0,
    pending: [],
    activeColor: "#38bdf8",
    decay: 0,
    rafId: 0,
    lastMs: 0,
  };

  function pushTelemetrySpike(kind) {
    if (kind === "pass") {
      osc.pending.push(0.3, 0.85, -0.25, 0.35, 0.05);
      osc.activeColor = "#10b981";
      osc.decay = 50;
    } else if (kind === "blocked") {
      osc.pending.push(-0.4, 0.95, -0.78, 0.55, -0.2);
      osc.activeColor = "#f43f5e";
      osc.decay = 65;
    } else if (kind === "external") {
      osc.pending.push(0.5, 0.88, -0.15, 0.65);
      osc.activeColor = "#c084fc";
      osc.decay = 60;
    } else {
      osc.pending.push(0.35, -0.15, 0.1);
    }
  }

  function drawOsc(canvas, col) {
    if (!canvas || canvas.offsetParent === null) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 12 || rect.height < 8) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const tw = Math.floor(rect.width * dpr);
    const th = Math.floor(rect.height * dpr);
    if (canvas.width !== tw || canvas.height !== th) {
      canvas.width = tw;
      canvas.height = th;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const w = rect.width;
    const h = rect.height;
    const midY = h * 0.55;
    ctx.clearRect(0, 0, w, h);

    ctx.strokeStyle = "rgba(148,179,219,0.16)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, midY);
    ctx.lineTo(w, midY);
    ctx.stroke();

    const stepX = w / (osc.samples.length - 1);
    const amp = h * 0.4;
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    for (let i = 0; i < osc.samples.length; i += 1) {
      const x = i * stepX;
      const y = midY - osc.samples[i] * amp;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }

  function stepOsc(nowMs) {
    osc.rafId = 0;
    if (document.hidden || fxState.fxTier === "minimal") return;
    if (nowMs - osc.lastMs >= 55) {
      osc.lastMs = nowMs;
      osc.phase += 0.25;
      const val = osc.pending.length > 0 ? osc.pending.shift() : Math.sin(osc.phase) * 0.07;
      osc.samples.shift();
      osc.samples.push(val);
      if (osc.decay > 0) osc.decay -= 1;
      const col = osc.decay > 0 ? osc.activeColor : "#38bdf8";
      drawOsc(document.getElementById("telemetry-sparkline"), col);
      drawOsc(document.getElementById("monitor-oscilloscope"), col);
    }
    osc.rafId = window.requestAnimationFrame(stepOsc);
  }

  function applyTheme(theme) {
    const next = VALID_THEMES.includes(theme) ? theme : "obsidian";
    fxState.theme = next;
    document.documentElement.setAttribute("data-theme", next);
    safeSet(STORAGE_THEME, next);
    document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-set-theme") === next);
    });
  }

  function applyFxTier(tier) {
    const next = VALID_FX.includes(tier) ? tier : "ultra";
    fxState.fxTier = next;
    document.documentElement.setAttribute("data-fx", next);
    safeSet(STORAGE_FX, next);
    const badge = document.getElementById("sidebar-fx-badge");
    if (badge) badge.textContent = FX_LABELS[next] || "FX";
    document.querySelectorAll("[data-set-fx]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-set-fx") === next);
    });
    resizeAmbient();
    if (next !== "minimal") {
      if (!ambient.rafId) ambient.rafId = window.requestAnimationFrame(renderAmbient);
      if (!osc.rafId) osc.rafId = window.requestAnimationFrame(stepOsc);
    }
  }

  function syncSegmentedSlider(container) {
    if (!container) return;
    const slider = container.querySelector(".seg-slider");
    const active = container.querySelector(".seg-btn.active");
    if (!slider || !active) return;
    slider.style.width = active.offsetWidth + "px";
    slider.style.transform = "translateX(" + active.offsetLeft + "px)";
    slider.style.opacity = "1";
  }

  function syncNavRail() {
    const rail = document.getElementById("nav-active-rail");
    const active = document.querySelector(".nav-tab.active");
    if (!rail || !active) return;
    rail.style.height = active.offsetHeight + "px";
    rail.style.transform = "translateY(" + active.offsetTop + "px)";
    rail.style.opacity = "1";
  }

  function init() {
    ambient.canvas = document.getElementById("ambient-canvas");
    ambient.ctx = ambient.canvas ? ambient.canvas.getContext("2d") : null;
    applyTheme(safeGet(STORAGE_THEME, "obsidian"));
    applyFxTier(safeGet(STORAGE_FX, "ultra"));

    document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
      btn.addEventListener("click", function () { applyTheme(btn.getAttribute("data-set-theme")); });
    });
    document.querySelectorAll("[data-set-fx]").forEach(function (btn) {
      btn.addEventListener("click", function () { applyFxTier(btn.getAttribute("data-set-fx")); });
    });

    const appBtn = document.getElementById("btn-appearance-menu");
    const pop = document.getElementById("appearance-popover");
    if (appBtn && pop) {
      appBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        pop.classList.toggle("hidden");
      });
      document.addEventListener("click", function (ev) {
        if (!pop.contains(ev.target) && ev.target !== appBtn) pop.classList.add("hidden");
      });
    }

    window.addEventListener("resize", function () {
      resizeAmbient();
      syncNavRail();
      document.querySelectorAll(".segmented-control.has-slider").forEach(syncSegmentedSlider);
    });
    setTimeout(function () {
      syncNavRail();
      document.querySelectorAll(".segmented-control.has-slider").forEach(syncSegmentedSlider);
    }, 60);
  }

  window.GodotWorkbenchFX = {
    applyTheme: applyTheme,
    applyFxTier: applyFxTier,
    setBackendMode: function (m) {
      fxState.backendMode = m || "sim";
      document.documentElement.setAttribute("data-backend", fxState.backendMode);
    },
    pushTelemetrySpike: pushTelemetrySpike,
    syncSegmentedSlider: syncSegmentedSlider,
    syncNavRail: syncNavRail,
    withViewTransition: function (cb) { cb(); },
    animateNumber: function (el, target, fmt) {
      if (!el) return;
      el.textContent = fmt ? fmt(target) : String(target);
    },
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
