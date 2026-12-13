/* UE5 Agent Harness 桌面工作台 — 纯离线动态视觉特效引擎 (零外链 · 纯安全 DOM 构造) */
"use strict";

(function () {
  const STORAGE_THEME = "ue5_wb_theme";
  const STORAGE_FX = "ue5_wb_fx";
  const STORAGE_SOUND = "ue5_wb_sound";

  const VALID_THEMES = ["obsidian", "unreal-gold", "cyber-violet", "arctic-slate"];
  const VALID_FX = ["ultra", "balanced", "minimal"];
  const FX_LABELS = {
    ultra: "FX · 极致",
    balanced: "FX · 均衡",
    minimal: "FX · 省电",
  };

  const THEME_PALETTES = {
    obsidian: {
      grid: [56, 189, 248],
      nodeA: [56, 189, 248],
      nodeB: [129, 140, 248],
      nodeC: [16, 185, 129],
      lineAlpha: 0.16,
      gridAlpha: 0.125,
      isLight: false,
    },
    "unreal-gold": {
      grid: [245, 185, 66],
      nodeA: [245, 185, 66],
      nodeB: [251, 146, 60],
      nodeC: [56, 189, 248],
      lineAlpha: 0.16,
      gridAlpha: 0.115,
      isLight: false,
    },
    "cyber-violet": {
      grid: [192, 132, 252],
      nodeA: [192, 132, 252],
      nodeB: [34, 211, 238],
      nodeC: [244, 114, 182],
      lineAlpha: 0.17,
      gridAlpha: 0.125,
      isLight: false,
    },
    "arctic-slate": {
      grid: [2, 132, 199],
      nodeA: [2, 132, 199],
      nodeB: [79, 70, 229],
      nodeC: [5, 150, 105],
      lineAlpha: 0.10,
      gridAlpha: 0.075,
      isLight: true,
    },
  };

  const fxState = {
    theme: "obsidian",
    fxTier: "ultra",
    soundEnabled: false,
    backendMode: "sim",
    audioCtx: null,
    pointerX: 0.5,
    pointerY: 0.4,
    smoothX: 0.5,
    smoothY: 0.4,
    pointerPxX: -9999,
    pointerPxY: -9999,
    reducedMotion: false,
    themeListeners: [],
    pulses: [],
    heroCubeRaf: 0,
    heroCubeResume: null,
    busyDepth: 0,
  };

  function safeStorageGet(key, fallback) {
    try {
      const val = window.localStorage.getItem(key);
      return val !== null ? val : fallback;
    } catch (_err) {
      return fallback;
    }
  }

  function safeStorageSet(key, val) {
    try {
      window.localStorage.setItem(key, String(val));
    } catch (_err) {
      // 忽略隐私/沙盒存储异常
    }
  }

  function prefersReducedMotion() {
    return Boolean(
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  let activeViewTransition = null;
  const IS_QT_WEBENGINE = /QtWebEngine/i.test((navigator && navigator.userAgent) || "");

  function withViewTransition(callback) {
    // QtWebEngine 在叠加多层 backdrop-filter + 全屏 Canvas 时，连续触发 ViewTransition 偶发前景丢帧，
    // 改走原生 GPU CSS 弹簧过渡保证 100% 零闪屏；标准桌面浏览器保留 View Transitions API 并防重入。
    if (
      !IS_QT_WEBENGINE &&
      fxState.fxTier !== "minimal" &&
      !fxState.reducedMotion &&
      typeof document.startViewTransition === "function"
    ) {
      try {
        if (activeViewTransition && typeof activeViewTransition.skipTransition === "function") {
          activeViewTransition.skipTransition();
        }
        const vt = document.startViewTransition(function () {
          callback();
        });
        activeViewTransition = vt;
        if (vt && vt.finished && typeof vt.finished.finally === "function") {
          vt.finished.finally(function () {
            if (activeViewTransition === vt) {
              activeViewTransition = null;
            }
          });
        }
        return;
      } catch (_err) {
        activeViewTransition = null;
      }
    }
    callback();
  }

  /* =========================================================
     1. 离线 Web Audio 琉璃微交互合成音效（默认关闭）
  ========================================================= */
  function playSound(kind) {
    if (!fxState.soundEnabled) {
      return;
    }
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) {
      return;
    }
    try {
      if (!fxState.audioCtx) {
        fxState.audioCtx = new AudioCtx();
      }
      const ctx = fxState.audioCtx;
      if (ctx.state === "suspended") {
        ctx.resume();
      }
      const now = ctx.currentTime;
      const gain = ctx.createGain();
      gain.connect(ctx.destination);

      const osc = ctx.createOscillator();
      osc.connect(gain);

      if (kind === "pass") {
        osc.type = "sine";
        osc.frequency.setValueAtTime(523.25, now);
        osc.frequency.exponentialRampToValueAtTime(783.99, now + 0.09);
        gain.gain.setValueAtTime(0.0001, now);
        gain.gain.exponentialRampToValueAtTime(0.032, now + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.16);
        osc.start(now);
        osc.stop(now + 0.17);
      } else if (kind === "blocked") {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(240, now);
        osc.frequency.exponentialRampToValueAtTime(148, now + 0.14);
        gain.gain.setValueAtTime(0.0001, now);
        gain.gain.exponentialRampToValueAtTime(0.038, now + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.2);
        osc.start(now);
        osc.stop(now + 0.21);
      } else if (kind === "theme") {
        osc.type = "sine";
        osc.frequency.setValueAtTime(440, now);
        osc.frequency.exponentialRampToValueAtTime(659.25, now + 0.08);
        gain.gain.setValueAtTime(0.0001, now);
        gain.gain.exponentialRampToValueAtTime(0.025, now + 0.012);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.13);
        osc.start(now);
        osc.stop(now + 0.14);
      } else {
        osc.type = "sine";
        osc.frequency.setValueAtTime(680, now);
        osc.frequency.exponentialRampToValueAtTime(510, now + 0.035);
        gain.gain.setValueAtTime(0.0001, now);
        gain.gain.exponentialRampToValueAtTime(0.018, now + 0.006);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.048);
        osc.start(now);
        osc.stop(now + 0.055);
      }
    } catch (_err) {
      // 忽略音频设备不可用异常
    }
  }

  /* =========================================================
     2. 过程式胶片微噪点纹理（Canvas dataURL，消除深色渐变断层）
  ========================================================= */
  function initNoiseTexture() {
    const overlay = document.getElementById("noise-overlay");
    if (!overlay) {
      return;
    }
    try {
      const c = document.createElement("canvas");
      c.width = 128;
      c.height = 128;
      const ctx = c.getContext("2d");
      if (!ctx) return;
      const img = ctx.createImageData(128, 128);
      const data = img.data;
      let seed = 1337;
      for (let i = 0; i < data.length; i += 4) {
        seed = (seed * 16807) % 2147483647;
        const v = (seed & 255);
        data[i] = v;
        data[i + 1] = v;
        data[i + 2] = v;
        data[i + 3] = 255;
      }
      ctx.putImageData(img, 0, 0);
      overlay.style.backgroundImage = "url(" + c.toDataURL("image/png") + ")";
    } catch (_err) {
      // 忽略无头环境 canvas 异常
    }
  }

  /* =========================================================
     3. 3D 透视 Unreal 视口网格 + 神经网络粒子 + 响应式能量波纹
  ========================================================= */
  const ambient = {
    canvas: null,
    ctx: null,
    width: 0,
    height: 0,
    dpr: 1,
    nodes: [],
    rafId: 0,
    t: 0,
    lastFrameMs: 0,
  };

  function seedAmbientNodes(count) {
    const list = [];
    for (let i = 0; i < count; i += 1) {
      list.push({
        x: Math.random() * Math.max(1, ambient.width),
        y: Math.random() * Math.max(1, ambient.height),
        vx: (Math.random() - 0.5) * 0.28,
        vy: (Math.random() - 0.5) * 0.24,
        r: 1.0 + Math.random() * 1.9,
        depth: 0.35 + Math.random() * 0.85,
        tone: i % 3,
        phase: Math.random() * Math.PI * 2,
      });
    }
    ambient.nodes = list;
  }

  function resizeAmbientCanvas() {
    if (!ambient.canvas) return;
    const maxDpr = IS_QT_WEBENGINE ? 1 : 1.25;
    ambient.dpr = Math.min(window.devicePixelRatio || 1, maxDpr);
    ambient.width = window.innerWidth;
    ambient.height = window.innerHeight;
    const tw = Math.max(1, Math.floor(ambient.width * ambient.dpr));
    const th = Math.max(1, Math.floor(ambient.height * ambient.dpr));
    if (ambient.canvas.width !== tw || ambient.canvas.height !== th) {
      ambient.canvas.width = tw;
      ambient.canvas.height = th;
    }
    if (ambient.ctx) {
      ambient.ctx.setTransform(ambient.dpr, 0, 0, ambient.dpr, 0, 0);
    }
    const targetCount = fxState.fxTier === "ultra" ? (IS_QT_WEBENGINE ? 30 : 42) : fxState.fxTier === "balanced" ? 18 : 0;
    if (ambient.nodes.length !== targetCount) {
      seedAmbientNodes(targetCount);
    }
  }

  function isStaticAmbientMode() {
    return IS_QT_WEBENGINE && fxState.fxTier === "balanced";
  }

  function scheduleAmbientFrame() {
    if (!ambient.canvas || !ambient.ctx || document.hidden || fxState.fxTier === "minimal") {
      return;
    }
    if (!ambient.rafId) {
      ambient.rafId = window.requestAnimationFrame(renderAmbientFrame);
    }
  }

  function triggerPulse(kind) {
    if (fxState.fxTier === "minimal" || fxState.reducedMotion) {
      return;
    }
    const colorMap = {
      pass: [16, 185, 129],
      blocked: [244, 63, 94],
      warn: [245, 158, 11],
      external: [192, 132, 252],
      switch: [56, 189, 248],
    };
    const originX = kind === "switch" ? ambient.width * 0.5 : 155;
    const originY = kind === "switch" ? 28 : ambient.height * 0.62;
    fxState.pulses.push({
      x: originX,
      y: originY,
      r: 12,
      maxR: Math.max(ambient.width, ambient.height) * (kind === "switch" ? 0.9 : 0.62),
      alpha: 0.42,
      color: colorMap[kind] || colorMap.switch,
    });
    if (fxState.pulses.length > 6) {
      fxState.pulses.shift();
    }
    scheduleAmbientFrame();
  }

  function drawPerspectiveGrid(ctx, w, h, rgb, alpha, offsetX, offsetY, time) {
    const horizonY = h * 0.46 + (offsetY - 0.5) * 34;
    const vanishX = w * 0.56 + (offsetX - 0.5) * 68;
    const bottomY = h + 20;
    const gridH = bottomY - horizonY;
    if (gridH <= 40) return;

    ctx.save();
    ctx.lineWidth = 1;

    // 水平透视线（按透明度分 2 桶批处理，减少每帧 Canvas 绘制调用）
    const rows = 12;
    const scroll = (time * 0.16) % 1;
    ctx.strokeStyle = "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + "," + (alpha * 0.52).toFixed(4) + ")";
    ctx.beginPath();
    for (let i = 0; i < rows; i += 1) {
      const norm = (i + scroll) / rows;
      if (norm >= 0.35 && norm <= 0.85) continue;
      const y = horizonY + norm * norm * norm * gridH;
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
    }
    ctx.stroke();

    ctx.strokeStyle = "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + "," + (alpha * 0.92).toFixed(4) + ")";
    ctx.beginPath();
    for (let i = 0; i < rows; i += 1) {
      const norm = (i + scroll) / rows;
      if (norm < 0.35 || norm > 0.85) continue;
      const y = horizonY + norm * norm * norm * gridH;
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
    }
    ctx.stroke();

    // 纵向汇聚透视线（共享单一纵向渐变，零每线分配）
    const cols = 14;
    const spread = w * 1.95;
    const vGrad = ctx.createLinearGradient(0, horizonY, 0, bottomY);
    vGrad.addColorStop(0, "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ",0)");
    vGrad.addColorStop(0.55, "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + "," + (alpha * 0.72).toFixed(4) + ")");
    vGrad.addColorStop(1, "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ",0)");
    ctx.strokeStyle = vGrad;
    ctx.beginPath();
    for (let j = -cols / 2; j <= cols / 2; j += 1) {
      const ratio = j / (cols / 2);
      const bx = vanishX + ratio * spread * 0.5;
      const tx = vanishX + ratio * 120;
      ctx.moveTo(tx, horizonY);
      ctx.lineTo(bx, bottomY);
    }
    ctx.stroke();
    ctx.restore();
  }

  function activePalette() {
    const base = THEME_PALETTES[fxState.theme] || THEME_PALETTES.obsidian;
    if (fxState.backendMode === "ue5_live" && !base.isLight) {
      return {
        grid: [245, 158, 11],
        nodeA: [245, 185, 66],
        nodeB: base.nodeA,
        nodeC: [251, 146, 60],
        lineAlpha: base.lineAlpha,
        gridAlpha: base.gridAlpha * 1.12,
        isLight: false,
      };
    }
    return base;
  }

  function renderAmbientFrame(nowMs) {
    ambient.rafId = 0;
    if (!ambient.ctx || !ambient.canvas) return;
    if (!document.body.classList.contains("dev-mode")) return;
    if (document.hidden || fxState.fxTier === "minimal") {
      ambient.ctx.clearRect(0, 0, ambient.width, ambient.height);
      return;
    }
    // 创作工坊高频拖拽/缩放期间暂停全屏背景重绘，把全部主线程与 GPU 留给交互画板
    if (fxState.busyDepth > 0) {
      ambient.rafId = window.requestAnimationFrame(renderAmbientFrame);
      return;
    }

    const staticMode = isStaticAmbientMode();
    const ts = typeof nowMs === "number" ? nowMs : performance.now();
    const minInterval =
      staticMode
        ? fxState.pulses.length > 0
          ? 33
          : 0
        : IS_QT_WEBENGINE
        ? 42
        : fxState.fxTier === "balanced"
        ? 50
        : 20;
    if (minInterval > 0 && ambient.lastFrameMs > 0 && ts - ambient.lastFrameMs < minInterval) {
      ambient.rafId = window.requestAnimationFrame(renderAmbientFrame);
      return;
    }
    const dtSec = ambient.lastFrameMs > 0 ? Math.min(0.08, Math.max(0.008, (ts - ambient.lastFrameMs) / 1000)) : 0.016;
    ambient.lastFrameMs = ts;

    const ctx = ambient.ctx;
    const w = ambient.width;
    const h = ambient.height;
    if (!staticMode && !fxState.reducedMotion) {
      ambient.t += dtSec;
      fxState.smoothX += (fxState.pointerX - fxState.smoothX) * 0.055;
      fxState.smoothY += (fxState.pointerY - fxState.smoothY) * 0.055;
    }

    ctx.clearRect(0, 0, w, h);
    const pal = activePalette();

    // 1. Unreal 3D 透视地坪网格
    const gAlpha = fxState.fxTier === "ultra" ? pal.gridAlpha : pal.gridAlpha * 0.58;
    drawPerspectiveGrid(ctx, w, h, pal.grid, gAlpha, fxState.smoothX, fxState.smoothY, ambient.t);

    // 2. 漂浮节点与突触连线（按色系/透明度批处理路径，避免逐线段 stroke 飙高 CPU）
    const nodes = ambient.nodes;
    const maxDist = fxState.fxTier === "ultra" ? 128 : 96;
    const maxDist2 = maxDist * maxDist;
    const px = fxState.pointerPxX;
    const py = fxState.pointerPxY;

    for (let i = 0; i < nodes.length; i += 1) {
      const n = nodes[i];
      if (!staticMode && !fxState.reducedMotion) {
        n.x += n.vx * n.depth;
        n.y += n.vy * n.depth;
        if (n.x < -20) n.x = w + 20;
        if (n.x > w + 20) n.x = -20;
        if (n.y < -20) n.y = h + 20;
        if (n.y > h + 20) n.y = -20;
      }
      n.dx = n.x + (fxState.smoothX - 0.5) * -28 * n.depth;
      n.dy = n.y + (fxState.smoothY - 0.5) * -18 * n.depth;
    }

    ctx.lineWidth = 0.85;
    const cA = pal.nodeA;
    ctx.strokeStyle = "rgba(" + cA[0] + "," + cA[1] + "," + cA[2] + "," + (pal.lineAlpha * 0.62).toFixed(4) + ")";
    ctx.beginPath();
    for (let i = 0; i < nodes.length; i += 1) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j += 1) {
        const b = nodes[j];
        const dx = a.dx - b.dx;
        const dy = a.dy - b.dy;
        if (dx * dx + dy * dy < maxDist2) {
          ctx.moveTo(a.dx, a.dy);
          ctx.lineTo(b.dx, b.dy);
        }
      }
    }
    ctx.stroke();

    // 鼠标引力光丝（仅浏览器 ultra 档启用，批处理成 1 次 stroke）
    if (!IS_QT_WEBENGINE && fxState.fxTier === "ultra" && px > -100) {
      const mc = pal.nodeC;
      ctx.strokeStyle = "rgba(" + mc[0] + "," + mc[1] + "," + mc[2] + ",0.16)";
      ctx.beginPath();
      for (let i = 0; i < nodes.length; i += 1) {
        const a = nodes[i];
        const mdx = a.dx - px;
        const mdy = a.dy - py;
        if (mdx * mdx + mdy * mdy < 170 * 170) {
          ctx.moveTo(a.dx, a.dy);
          ctx.lineTo(px, py);
        }
      }
      ctx.stroke();
    }

    // 节点按 3 色系合批绘制（3 次 fill 替代 46 次）
    const toneColors = [pal.nodeA, pal.nodeB, pal.nodeC];
    for (let tone = 0; tone < 3; tone += 1) {
      const rgb = toneColors[tone];
      ctx.fillStyle = "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ",0.58)";
      ctx.beginPath();
      for (let i = 0; i < nodes.length; i += 1) {
        const n = nodes[i];
        if (n.tone !== tone) continue;
        const rad = n.r * (0.7 + 0.35 * n.depth);
        ctx.moveTo(n.dx + rad, n.dy);
        ctx.arc(n.dx, n.dy, rad, 0, Math.PI * 2);
      }
      ctx.fill();
    }

    // 3. 响应式能量扩散波纹
    for (let k = fxState.pulses.length - 1; k >= 0; k -= 1) {
      const p = fxState.pulses[k];
      p.r += (p.maxR - p.r) * 0.055 + 5.5;
      p.alpha *= 0.945;
      if (p.alpha < 0.008 || p.r >= p.maxR) {
        fxState.pulses.splice(k, 1);
        continue;
      }
      const c = p.color;
      ctx.strokeStyle = "rgba(" + c[0] + "," + c[1] + "," + c[2] + "," + p.alpha.toFixed(3) + ")";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      ctx.stroke();
    }

    // QtWebEngine 均衡档无扩散脉冲时自动停帧，做到静息 0% 背景重绘开销
    if (!staticMode || fxState.pulses.length > 0) {
      ambient.rafId = window.requestAnimationFrame(renderAmbientFrame);
    }
  }

  function startAmbientLoop() {
    if (!ambient.canvas) return;
    if (ambient.rafId) {
      window.cancelAnimationFrame(ambient.rafId);
      ambient.rafId = 0;
    }
    ambient.lastFrameMs = 0;
    resizeAmbientCanvas();
    if (fxState.fxTier !== "minimal" && !document.hidden) {
      ambient.rafId = window.requestAnimationFrame(renderAmbientFrame);
    } else if (ambient.ctx) {
      ambient.ctx.clearRect(0, 0, ambient.width, ambient.height);
    }
  }

  /* =========================================================
     4. 双路实时遥测波形示波器（侧栏 + 视图 3 监控台）
  ========================================================= */
  const osc = {
    samples: [],
    maxLen: 96,
    phase: 0,
    pendingQueue: [],
    activeColor: "#38bdf8",
    colorDecay: 0,
    rafId: 0,
    lastStepMs: 0,
  };

  for (let i = 0; i < osc.maxLen; i += 1) {
    osc.samples.push(0);
  }

  function pushTelemetrySpike(kind) {
    if (kind === "pass") {
      osc.pendingQueue.push(0.25, 0.88, -0.32, 0.38, -0.1, 0.05);
      osc.activeColor = "#10b981";
      osc.colorDecay = 55;
      triggerPulse("pass");
      playSound("pass");
    } else if (kind === "blocked") {
      osc.pendingQueue.push(-0.4, 0.96, -0.82, 0.65, -0.35, 0.14);
      osc.activeColor = "#f43f5e";
      osc.colorDecay = 70;
      triggerPulse("blocked");
      playSound("blocked");
    } else if (kind === "external") {
      osc.pendingQueue.push(0.55, 0.92, -0.18, 0.72, -0.22, 0.12);
      osc.activeColor = "#c084fc";
      osc.colorDecay = 65;
      triggerPulse("external");
    } else if (kind === "warn") {
      osc.pendingQueue.push(0.42, 0.76, -0.42, 0.3, -0.12);
      osc.activeColor = "#f59e0b";
      osc.colorDecay = 60;
      triggerPulse("warn");
    } else {
      osc.pendingQueue.push(0.28, -0.14, 0.1);
    }
  }

  const oscCache = new WeakMap();

  function measureOscCanvas(canvas) {
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 8) return null;
    const dpr = Math.min(window.devicePixelRatio || 1, IS_QT_WEBENGINE ? 1.5 : 2);
    const info = { w: rect.width, h: rect.height, dpr: dpr, gradKey: "", grad: null };
    oscCache.set(canvas, info);
    return info;
  }

  function refreshOscCanvasCache() {
    measureOscCanvas(document.getElementById("telemetry-sparkline"));
    measureOscCanvas(document.getElementById("monitor-oscilloscope"));
  }

  function drawOscCanvas(canvas, strokeColor, showGrid) {
    if (!canvas) return;
    let info = oscCache.get(canvas);
    if (!info) {
      if (canvas.offsetParent === null) return;
      info = measureOscCanvas(canvas);
      if (!info) return;
    }
    const dpr = info.dpr;
    const w = info.w;
    const h = info.h;
    const tw = Math.floor(w * dpr);
    const th = Math.floor(h * dpr);
    if (canvas.width !== tw || canvas.height !== th) {
      canvas.width = tw;
      canvas.height = th;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const midY = h * 0.54;
    ctx.clearRect(0, 0, w, h);

    if (showGrid) {
      ctx.strokeStyle = "rgba(148, 179, 219, 0.09)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let gx = 24; gx < w; gx += 32) {
        ctx.moveTo(gx, 0);
        ctx.lineTo(gx, h);
      }
      ctx.stroke();
    }

    // 中线
    ctx.strokeStyle = "rgba(148, 179, 219, 0.14)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, midY);
    ctx.lineTo(w, midY);
    ctx.stroke();

    const len = osc.samples.length;
    const stepX = w / (len - 1);
    const amp = h * 0.42;

    // 区域渐变填充（按色值+高度复用，避免每帧分配）
    const gradKey = strokeColor + "|" + th;
    if (info.gradKey !== gradKey || !info.grad) {
      const g = ctx.createLinearGradient(0, 0, 0, h);
      g.addColorStop(0, strokeColor + "40");
      g.addColorStop(1, strokeColor + "00");
      info.gradKey = gradKey;
      info.grad = g;
    }

    ctx.beginPath();
    ctx.moveTo(0, midY);
    for (let i = 0; i < len; i += 1) {
      ctx.lineTo(i * stepX, midY - osc.samples[i] * amp);
    }
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    ctx.fillStyle = info.grad;
    ctx.fill();

    // 双层轻量霓虹描边（替代耗 CPU 的高开销画布高斯模糊）
    ctx.save();
    ctx.lineJoin = "round";
    ctx.beginPath();
    for (let i = 0; i < len; i += 1) {
      const x = i * stepX;
      const y = midY - osc.samples[i] * amp;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = strokeColor + "44";
    ctx.lineWidth = 4.2;
    ctx.stroke();
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 1.65;
    ctx.stroke();

    // 末端扫描光点
    const lastY = midY - osc.samples[len - 1] * amp;
    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.arc(w - 2.5, lastY, 2.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  function getAccentHex() {
    if (fxState.backendMode === "ue5_live" && fxState.theme !== "arctic-slate") {
      return "#f59e0b";
    }
    if (fxState.theme === "unreal-gold") return "#f5b942";
    if (fxState.theme === "cyber-violet") return "#c084fc";
    if (fxState.theme === "arctic-slate") return "#0284c7";
    return "#38bdf8";
  }

  function isDevMode() {
    return Boolean(document.body && document.body.classList.contains("dev-mode"));
  }

  function stepOscilloscope(nowMs) {
    osc.rafId = 0;
    if (document.hidden || fxState.fxTier === "minimal" || !isDevMode()) {
      return;
    }
    if (fxState.busyDepth > 0) {
      osc.rafId = window.requestAnimationFrame(stepOscilloscope);
      return;
    }
    const isActivePulse = osc.pendingQueue.length > 0 || osc.colorDecay > 0;
    const stepMs = isActivePulse ? 48 : 125;
    if (osc.lastStepMs === 0 || nowMs - osc.lastStepMs >= stepMs) {
      osc.lastStepMs = nowMs;
      osc.phase += isActivePulse ? 0.24 : 0.38;
      let val = 0;
      if (osc.pendingQueue.length > 0) {
        val = osc.pendingQueue.shift();
      } else {
        // 细腻有机心跳基底
        const beat = Math.sin(osc.phase * 0.55);
        val = Math.sin(osc.phase) * 0.06 + (beat > 0.965 ? 0.34 : beat < -0.97 ? -0.14 : 0);
      }
      osc.samples.shift();
      osc.samples.push(val);
      if (osc.colorDecay > 0) {
        osc.colorDecay -= 1;
      }

      const col = osc.colorDecay > 0 ? osc.activeColor : getAccentHex();
      drawOscCanvas(document.getElementById("telemetry-sparkline"), col, false);
      const monPane = document.getElementById("view-monitor");
      if (monPane && monPane.classList.contains("active")) {
        drawOscCanvas(document.getElementById("monitor-oscilloscope"), col, true);
      }
    }

    osc.rafId = window.requestAnimationFrame(stepOscilloscope);
  }

  function startOscLoop() {
    if (osc.rafId) {
      window.cancelAnimationFrame(osc.rafId);
      osc.rafId = 0;
    }
    if (fxState.fxTier !== "minimal" && !document.hidden && isDevMode()) {
      osc.rafId = window.requestAnimationFrame(stepOscilloscope);
    }
  }

  /* =========================================================
     5. 欢迎舱交互式 3D Unreal 左手 Z-Up 线框立方体（支持拖拽旋转）
  ========================================================= */
  function mountHeroCube(canvas) {
    if (fxState.heroCubeRaf) {
      window.cancelAnimationFrame(fxState.heroCubeRaf);
      fxState.heroCubeRaf = 0;
    }
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const W = 168;
    const H = 152;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    let rotX = -0.46;
    let rotY = 0.68;
    let velX = 0;
    let velY = 0.0085;
    let dragging = false;
    let lastX = 0;
    let lastY = 0;
    let ringAngle = 0;

    canvas.addEventListener("pointerdown", function (ev) {
      dragging = true;
      lastX = ev.clientX;
      lastY = ev.clientY;
      try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
    });
    canvas.addEventListener("pointermove", function (ev) {
      if (!dragging) return;
      const dx = ev.clientX - lastX;
      const dy = ev.clientY - lastY;
      lastX = ev.clientX;
      lastY = ev.clientY;
      rotY += dx * 0.013;
      rotX += dy * 0.013;
      velY = dx * 0.0032;
      velX = dy * 0.0032;
    });
    const endDrag = function () { dragging = false; };
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);

    const verts = [
      [-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
      [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1],
    ];
    const edges = [
      [0, 1], [1, 2], [2, 3], [3, 0],
      [4, 5], [5, 6], [6, 7], [7, 4],
      [0, 4], [1, 5], [2, 6], [3, 7],
    ];
    const oct = [
      [0.52, 0, 0], [-0.52, 0, 0], [0, 0.52, 0],
      [0, -0.52, 0], [0, 0, 0.52], [0, 0, -0.52],
    ];
    const octEdges = [
      [0, 2], [0, 3], [0, 4], [0, 5],
      [1, 2], [1, 3], [1, 4], [1, 5],
      [2, 4], [4, 3], [3, 5], [5, 2],
    ];

    function proj(p, scale) {
      const cy = Math.cos(rotY);
      const sy = Math.sin(rotY);
      const cx = Math.cos(rotX);
      const sx = Math.sin(rotX);
      const x1 = p[0] * cy - p[2] * sy;
      const z1 = p[0] * sy + p[2] * cy;
      const y2 = p[1] * cx - z1 * sx;
      const z2 = p[1] * sx + z1 * cx;
      const fov = 4.2 / (4.2 - z2);
      return [W * 0.5 + x1 * scale * fov, H * 0.48 - y2 * scale * fov, z2];
    }

    let lastCubeMs = 0;
    let cachedCoreAccent = "";
    let cachedCoreGrad = null;
    let cubeVisible = true;

    function isHeroCubeVisible() {
      if (!canvas.isConnected || document.hidden || !cubeVisible) return false;
      const pane = canvas.closest ? canvas.closest(".view-pane") : null;
      if (pane && !pane.classList.contains("active")) return false;
      return true;
    }

    function scheduleHeroCube() {
      if (!fxState.heroCubeRaf && isHeroCubeVisible()) {
        fxState.heroCubeRaf = window.requestAnimationFrame(frame);
      }
    }

    if (typeof IntersectionObserver === "function") {
      const io = new IntersectionObserver(function (entries) {
        cubeVisible = entries.some(function (e) { return e.isIntersecting; });
        if (cubeVisible) {
          scheduleHeroCube();
        } else if (fxState.heroCubeRaf) {
          window.cancelAnimationFrame(fxState.heroCubeRaf);
          fxState.heroCubeRaf = 0;
        }
      });
      io.observe(canvas);
    }
    fxState.heroCubeResume = scheduleHeroCube;

    function frame(nowMs) {
      fxState.heroCubeRaf = 0;
      if (!isHeroCubeVisible()) {
        return;
      }
      if (fxState.busyDepth > 0) {
        fxState.heroCubeRaf = window.requestAnimationFrame(frame);
        return;
      }
      const ts = typeof nowMs === "number" ? nowMs : performance.now();
      if (!dragging && lastCubeMs > 0 && ts - lastCubeMs < 33) {
        fxState.heroCubeRaf = window.requestAnimationFrame(frame);
        return;
      }
      lastCubeMs = ts;

      if (!dragging && !fxState.reducedMotion && fxState.fxTier !== "minimal") {
        rotY += velY;
        rotX += velX;
        velX *= 0.94;
        velY += (0.0075 - velY) * 0.03;
        ringAngle += 0.012;
      }

      ctx.clearRect(0, 0, W, H);
      const accent = getAccentHex();

      // 外圈全息虚线轨道环
      ctx.save();
      ctx.translate(W * 0.5, H * 0.48);
      ctx.rotate(ringAngle);
      ctx.strokeStyle = accent + "42";
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 5]);
      ctx.beginPath();
      ctx.ellipse(0, 0, 58, 22, 0.28, 0, Math.PI * 2);
      ctx.stroke();
      ctx.setLineDash([2, 6]);
      ctx.strokeStyle = "#10b98144";
      ctx.beginPath();
      ctx.ellipse(0, 0, 54, 54, 0, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      // 内核发光八面体（合批 1 次 stroke）
      const po = oct.map(function (v) { return proj(v, 31); });
      ctx.strokeStyle = "#10b981aa";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      octEdges.forEach(function (e) {
        ctx.moveTo(po[e[0]][0], po[e[0]][1]);
        ctx.lineTo(po[e[1]][0], po[e[1]][1]);
      });
      ctx.stroke();

      // 核心光球（复用渐变）
      if (cachedCoreAccent !== accent || !cachedCoreGrad) {
        const g = ctx.createRadialGradient(W * 0.5, H * 0.48, 1, W * 0.5, H * 0.48, 16);
        g.addColorStop(0, "#ffffffcc");
        g.addColorStop(0.45, accent + "66");
        g.addColorStop(1, "transparent");
        cachedCoreAccent = accent;
        cachedCoreGrad = g;
      }
      ctx.fillStyle = cachedCoreGrad;
      ctx.beginPath();
      ctx.arc(W * 0.5, H * 0.48, 16, 0, Math.PI * 2);
      ctx.fill();

      // 外层立方体线框（按深度着透明）
      const pv = verts.map(function (v) { return proj(v, 30); });
      edges.forEach(function (e) {
        const a = pv[e[0]];
        const b = pv[e[1]];
        const depth = (a[2] + b[2]) * 0.5;
        const alpha = Math.max(0.22, Math.min(0.95, 0.58 + depth * 0.28));
        ctx.strokeStyle = accent;
        ctx.globalAlpha = alpha;
        ctx.lineWidth = depth > 0 ? 1.75 : 1.05;
        ctx.beginPath();
        ctx.moveTo(a[0], a[1]);
        ctx.lineTo(b[0], b[1]);
        ctx.stroke();
      });
      ctx.globalAlpha = 1;

      // 顶点光珠
      pv.forEach(function (p) {
        ctx.fillStyle = p[2] > 0 ? "#e0f2fe" : accent;
        ctx.beginPath();
        ctx.arc(p[0], p[1], p[2] > 0 ? 2.4 : 1.5, 0, Math.PI * 2);
        ctx.fill();
      });

      // Unreal 左手 Z-Up 坐标轴 (+X 红, +Y 绿, +Z 蓝向上)
      const origin = proj([0, 0, 0], 30);
      const axes = [
        { p: proj([1.28, 0, 0], 30), c: "#fb7185", l: "X" },
        { p: proj([0, 0, 1.28], 30), c: "#34d399", l: "Y" },
        { p: proj([0, 1.32, 0], 30), c: "#38bdf8", l: "Z" },
      ];
      ctx.font = "bold 9px Consolas, monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      axes.forEach(function (ax) {
        ctx.strokeStyle = ax.c;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(origin[0], origin[1]);
        ctx.lineTo(ax.p[0], ax.p[1]);
        ctx.stroke();
        ctx.fillStyle = ax.c;
        ctx.fillText(ax.l, ax.p[0] + (ax.p[0] - origin[0]) * 0.2, ax.p[1] + (ax.p[1] - origin[1]) * 0.2);
      });

      if (!fxState.reducedMotion && fxState.fxTier !== "minimal") {
        fxState.heroCubeRaf = window.requestAnimationFrame(frame);
      }
    }

    scheduleHeroCube();
  }

  /* =========================================================
     6. 光标追踪高光边框 + 3D 微倾 + 水波纹点击
  ========================================================= */
  function initSpotlightAndTilt() {
    let pendingEv = null;
    let raf = 0;
    let lastTiltCard = null;
    let lastSpotlightNode = null;
    let lastSpotX = -9999;
    let lastSpotY = -9999;

    function clearLastSpotlight() {
      if (lastSpotlightNode) {
        lastSpotlightNode.style.setProperty("--spot-alpha", "0");
        lastSpotlightNode = null;
        lastSpotX = -9999;
        lastSpotY = -9999;
      }
    }

    function flush() {
      raf = 0;
      if (!pendingEv) return;
      const ev = pendingEv;
      pendingEv = null;

      fxState.pointerPxX = ev.clientX;
      fxState.pointerPxY = ev.clientY;
      fxState.pointerX = Math.max(0, Math.min(1, ev.clientX / Math.max(1, window.innerWidth)));
      fxState.pointerY = Math.max(0, Math.min(1, ev.clientY / Math.max(1, window.innerHeight)));

      // 编辑器模式、QtWebEngine 与均衡/省电档完全跳过全局径向渐变重绘，将鼠标移动 DOM 读写降至 0
      if (!isDevMode() || IS_QT_WEBENGINE || fxState.fxTier !== "ultra" || fxState.reducedMotion || fxState.busyDepth > 0) {
        clearLastSpotlight();
        if (lastTiltCard) {
          lastTiltCard.style.transform = "";
          lastTiltCard = null;
        }
        return;
      }

      // 仅对当前悬停的单张卡片做 O(1) 定位，杜绝遍历全页 20+ 卡片触发批量重绘
      const spotTarget = ev.target && ev.target.closest ? ev.target.closest(".spotlight-surface") : null;
      const spotRect = spotTarget ? spotTarget.getBoundingClientRect() : null;
      const tiltTarget = ev.target && ev.target.closest ? ev.target.closest(".tilt-card") : null;
      const tiltRect = tiltTarget ? tiltTarget.getBoundingClientRect() : null;

      if (lastSpotlightNode && lastSpotlightNode !== spotTarget) {
        lastSpotlightNode.style.setProperty("--spot-alpha", "0");
        lastSpotX = -9999;
        lastSpotY = -9999;
      }
      lastSpotlightNode = spotTarget;
      if (spotTarget && spotRect && spotRect.width > 0 && spotRect.height > 0) {
        const rx = Math.round(ev.clientX - spotRect.left);
        const ry = Math.round(ev.clientY - spotRect.top);
        if (Math.abs(rx - lastSpotX) >= 3 || Math.abs(ry - lastSpotY) >= 3) {
          spotTarget.style.setProperty("--mx", rx + "px");
          spotTarget.style.setProperty("--my", ry + "px");
          spotTarget.style.setProperty("--spot-alpha", "1");
          lastSpotX = rx;
          lastSpotY = ry;
        }
      }

      if (lastTiltCard && lastTiltCard !== tiltTarget) {
        lastTiltCard.style.transform = "";
      }
      lastTiltCard = tiltTarget;
      if (tiltTarget && tiltRect && tiltRect.width > 0 && tiltRect.height > 0) {
        const nx = (ev.clientX - tiltRect.left) / tiltRect.width - 0.5;
        const ny = (ev.clientY - tiltRect.top) / tiltRect.height - 0.5;
        const rx = (-ny * 7.5).toFixed(2);
        const ry = (nx * 7.5).toFixed(2);
        tiltTarget.style.transform =
          "perspective(820px) rotateX(" + rx + "deg) rotateY(" + ry + "deg) translateY(-2px)";
      }
    }

    document.addEventListener(
      "pointermove",
      function (ev) {
        // 编辑器模式与 QtWebEngine 静态背景档无需每帧排入 rAF
        if (!isDevMode() || (IS_QT_WEBENGINE && fxState.fxTier !== "ultra")) {
          return;
        }
        pendingEv = ev;
        if (!raf) {
          raf = window.requestAnimationFrame(flush);
        }
      },
      { passive: true }
    );

    document.addEventListener("pointerleave", function () {
      fxState.pointerPxX = -9999;
      fxState.pointerPxY = -9999;
      clearLastSpotlight();
      if (lastTiltCard) {
        lastTiltCard.style.transform = "";
        lastTiltCard = null;
      }
    });
  }

  function initRipples() {
    document.addEventListener("pointerdown", function (ev) {
      if (!isDevMode() || fxState.fxTier === "minimal" || !ev.target || !ev.target.closest) return;
      const target = ev.target.closest(".btn, .prompt-pill, .nav-tab, .seg-btn, .scenario-card");
      if (!target || target.disabled) return;
      const rect = target.getBoundingClientRect();
      const size = Math.max(rect.width, rect.height) * 0.9;
      const ripple = document.createElement("span");
      ripple.className = "fx-ripple";
      ripple.style.width = size + "px";
      ripple.style.height = size + "px";
      ripple.style.left = ev.clientX - rect.left - size / 2 + "px";
      ripple.style.top = ev.clientY - rect.top - size / 2 + "px";
      target.appendChild(ripple);
      ripple.addEventListener("animationend", function () {
        ripple.remove();
      });
      setTimeout(function () {
        if (ripple.parentNode) ripple.remove();
      }, 650);
      playSound("click");
    });
  }

  /* =========================================================
     7. 弹性滑动胶囊指示器（侧栏导航 + 分段控制器）
  ========================================================= */
  function syncNavRail() {
    const nav = document.getElementById("sidebar-nav");
    const rail = document.getElementById("nav-active-rail");
    if (!nav || !rail) return;
    const active = nav.querySelector(".nav-tab.active");
    if (!active || active.offsetHeight === 0) return;
    rail.style.transform = "translateY(" + active.offsetTop + "px)";
    rail.style.height = active.offsetHeight + "px";
  }

  function syncSegmentedSlider(container) {
    if (!container) return;
    const slider = container.querySelector(".seg-slider");
    const active = container.querySelector(".seg-btn.active");
    if (!slider || !active) return;
    if (active.offsetWidth === 0) return;
    slider.style.width = active.offsetWidth + "px";
    slider.style.transform = "translateX(" + (active.offsetLeft - 3) + "px)";
  }

  function syncAllSliders() {
    syncNavRail();
    document.querySelectorAll(".segmented-control.has-slider").forEach(syncSegmentedSlider);
  }

  /* =========================================================
     8. 主题、动效档位与后端情绪光温管理
  ========================================================= */
  function setTheme(themeName, options) {
    const next = VALID_THEMES.includes(themeName) ? themeName : "obsidian";
    const silent = Boolean(options && options.silent);
    const apply = function () {
      fxState.theme = next;
      document.documentElement.setAttribute("data-theme", next);
      safeStorageSet(STORAGE_THEME, next);
      document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
        btn.classList.toggle("active", btn.dataset.setTheme === next);
      });
      fxState.themeListeners.forEach(function (fn) {
        try { fn(next); } catch (_e) { /* 忽略 */ }
      });
      scheduleAmbientFrame();
    };
    if (silent) {
      apply();
    } else {
      withViewTransition(apply);
      triggerPulse("switch");
      playSound("theme");
    }
  }

  function setFxTier(tierName, options) {
    const next = VALID_FX.includes(tierName) ? tierName : "ultra";
    fxState.fxTier = next;
    document.documentElement.setAttribute("data-fx", next);
    safeStorageSet(STORAGE_FX, next);
    document.querySelectorAll("[data-set-fx]").forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.setFx === next);
    });
    const badge = document.getElementById("sidebar-fx-badge");
    if (badge) {
      badge.textContent = FX_LABELS[next] || "FX · 极致";
    }
    startAmbientLoop();
    startOscLoop();
    if (typeof fxState.heroCubeResume === "function") {
      fxState.heroCubeResume();
    }
    if (!(options && options.silent)) {
      playSound("click");
    }
  }

  function setSoundEnabled(enabled) {
    fxState.soundEnabled = Boolean(enabled);
    safeStorageSet(STORAGE_SOUND, fxState.soundEnabled ? "1" : "0");
    const chk = document.getElementById("toggle-ui-sound");
    if (chk) {
      chk.checked = fxState.soundEnabled;
    }
    if (fxState.soundEnabled) {
      playSound("pass");
    }
  }

  function setBackendMood(mode) {
    const next = mode === "ue5_live" ? "ue5_live" : "sim";
    const changed = fxState.backendMode !== next;
    fxState.backendMode = next;
    document.documentElement.setAttribute("data-backend", next);
    syncSegmentedSlider(document.getElementById("backend-switch"));
    if (changed) {
      triggerPulse("switch");
    }
  }

  function setBusy(active) {
    if (active) {
      fxState.busyDepth += 1;
    } else {
      fxState.busyDepth = Math.max(0, fxState.busyDepth - 1);
    }
  }

  function onViewSwitched() {
    refreshOscCanvasCache();
    if (typeof fxState.heroCubeResume === "function") {
      fxState.heroCubeResume();
    }
  }

  function setAlertMood(hasPending) {
    if (hasPending) {
      document.documentElement.setAttribute("data-alert", "pending");
    } else {
      document.documentElement.removeAttribute("data-alert");
    }
  }

  function onThemeChange(listener) {
    if (typeof listener === "function") {
      fxState.themeListeners.push(listener);
    }
  }

  /* =========================================================
     9. 数字平滑滚动计数 & 护栏能量束脉冲
  ========================================================= */
  function animateCounter(node, endValue, opts) {
    if (!node) return;
    const options = opts || {};
    const decimals = options.decimals !== undefined ? options.decimals : 1;
    const suffix = options.suffix || "";
    const prefix = options.prefix || "";
    if (fxState.fxTier === "minimal" || fxState.reducedMotion) {
      node.textContent = prefix + Number(endValue).toFixed(decimals) + suffix;
      return;
    }
    const duration = options.duration || 620;
    const startVal = Number(node.dataset.lastVal !== undefined ? node.dataset.lastVal : 0);
    const target = Number(endValue);
    node.dataset.lastVal = String(target);
    const t0 = performance.now();
    function tick(now) {
      const p = Math.min(1, (now - t0) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      const cur = startVal + (target - startVal) * eased;
      node.textContent = prefix + cur.toFixed(decimals) + suffix;
      if (p < 1) {
        window.requestAnimationFrame(tick);
      }
    }
    window.requestAnimationFrame(tick);
  }

  function pulseConduit(hasBlocked) {
    const beam = document.getElementById("conduit-beam");
    const liveDot = document.getElementById("guardrail-live-dot");
    if (liveDot) {
      liveDot.classList.remove("pass", "blocked");
      liveDot.classList.add(hasBlocked ? "blocked" : "pass");
    }
    if (!beam || fxState.fxTier === "minimal") return;
    beam.classList.remove("burst", "blocked");
    void beam.offsetWidth;
    if (hasBlocked) beam.classList.add("blocked");
    beam.classList.add("burst");
    setTimeout(function () {
      beam.classList.remove("burst");
    }, 780);
  }

  /* =========================================================
     10. 安全 DOM JSON 与终端日志语法高亮（纯 textContent 构造）
  ========================================================= */
  const JSON_TOKEN_RE = /("(?:\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*"(?:\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|[{}[\],:])/g;

  function renderHighlightedJson(preNode, textOrObj) {
    if (!preNode) return;
    let text = "";
    if (typeof textOrObj === "string") {
      text = textOrObj;
    } else {
      try {
        text = JSON.stringify(textOrObj, null, 2);
      } catch (_err) {
        text = String(textOrObj);
      }
    }
    // 超大报文降级为纯文本保证渲染流畅
    if (text.length > 28000) {
      preNode.textContent = text;
      return;
    }
    const frag = document.createDocumentFragment();
    let lastIdx = 0;
    JSON_TOKEN_RE.lastIndex = 0;
    let m;
    while ((m = JSON_TOKEN_RE.exec(text)) !== null) {
      if (m.index > lastIdx) {
        frag.appendChild(document.createTextNode(text.slice(lastIdx, m.index)));
      }
      const tok = m[0];
      const span = document.createElement("span");
      if (tok[0] === '"') {
        if (tok.endsWith(":")) {
          span.className = "j-key";
        } else {
          span.className = "j-str";
        }
      } else if (tok === "true" || tok === "false") {
        span.className = "j-bool";
      } else if (tok === "null") {
        span.className = "j-null";
      } else if (tok.length === 1 && "{}[],:".includes(tok)) {
        span.className = "j-punct";
      } else {
        span.className = "j-num";
      }
      span.textContent = tok;
      frag.appendChild(span);
      lastIdx = m.index + tok.length;
    }
    if (lastIdx < text.length) {
      frag.appendChild(document.createTextNode(text.slice(lastIdx)));
    }
    preNode.replaceChildren(frag);
  }

  function renderHighlightedLogs(preNode, lines) {
    if (!preNode) return;
    if (!Array.isArray(lines) || lines.length === 0) {
      preNode.textContent = "(8765 日志环当前为空)";
      return;
    }
    const frag = document.createDocumentFragment();
    lines.forEach(function (item) {
      const txt = typeof item === "string" ? item : JSON.stringify(item);
      const low = txt.toLowerCase();
      const row = document.createElement("span");
      row.className = "log-line";
      if (low.includes("error") || low.includes("fail") || low.includes("blocked") || low.includes("exception")) {
        row.classList.add("log-err");
      } else if (low.includes("warn") || low.includes("rollback") || low.includes("approval")) {
        row.classList.add("log-warn");
      } else if (low.includes("started") || low.includes("pass") || low.includes("online") || low.includes("200")) {
        row.classList.add("log-ok");
      } else if (txt.startsWith("[")) {
        row.classList.add("log-meta");
      }
      row.textContent = txt + "\n";
      frag.appendChild(row);
    });
    preNode.replaceChildren(frag);
    preNode.scrollTop = preNode.scrollHeight;
  }

  /* =========================================================
     11. SVG 悬浮提示框
  ========================================================= */
  function showChartTooltip(ev, text) {
    const tip = document.getElementById("chart-tooltip");
    if (!tip) return;
    tip.textContent = text;
    tip.classList.remove("hidden");
    moveChartTooltip(ev);
  }

  function moveChartTooltip(ev) {
    const tip = document.getElementById("chart-tooltip");
    if (!tip || tip.classList.contains("hidden")) return;
    const pad = 14;
    const x = Math.min(window.innerWidth - tip.offsetWidth - 12, ev.clientX + pad);
    const y = Math.max(12, ev.clientY - tip.offsetHeight - 10);
    tip.style.left = Math.max(10, x) + "px";
    tip.style.top = y + "px";
  }

  function hideChartTooltip() {
    const tip = document.getElementById("chart-tooltip");
    if (tip) tip.classList.add("hidden");
  }

  /* =========================================================
     12. 视效浮窗与启动初始化
  ========================================================= */
  function bindAppearancePopover() {
    const btn = document.getElementById("btn-appearance-menu");
    const pop = document.getElementById("appearance-popover");
    if (!btn || !pop) return;

    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      const willOpen = pop.classList.contains("hidden");
      pop.classList.toggle("hidden", !willOpen);
      btn.setAttribute("aria-expanded", String(willOpen));
    });

    document.addEventListener("click", function (ev) {
      if (!pop.classList.contains("hidden") && !pop.contains(ev.target) && ev.target !== btn) {
        pop.classList.add("hidden");
        btn.setAttribute("aria-expanded", "false");
      }
    });

    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !pop.classList.contains("hidden")) {
        ev.preventDefault();
        ev.stopPropagation();
        pop.classList.add("hidden");
        btn.setAttribute("aria-expanded", "false");
      }
    });

    document.querySelectorAll("[data-set-theme]").forEach(function (card) {
      card.addEventListener("click", function () {
        setTheme(card.dataset.setTheme);
      });
    });
    document.querySelectorAll("[data-set-fx]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        setFxTier(chip.dataset.setFx);
      });
    });
    const snd = document.getElementById("toggle-ui-sound");
    if (snd) {
      snd.addEventListener("change", function () {
        setSoundEnabled(snd.checked);
      });
    }
  }

  function initFx() {
    if (IS_QT_WEBENGINE) {
      document.documentElement.setAttribute("data-qt-engine", "1");
    }
    fxState.reducedMotion = prefersReducedMotion();
    ambient.canvas = document.getElementById("ambient-canvas");
    if (ambient.canvas) {
      ambient.ctx = ambient.canvas.getContext("2d");
    }

    initNoiseTexture();
    setTheme(safeStorageGet(STORAGE_THEME, "obsidian"), { silent: true });
    const defaultTier = IS_QT_WEBENGINE || fxState.reducedMotion ? "balanced" : "ultra";
    setFxTier(safeStorageGet(STORAGE_FX, defaultTier), { silent: true });
    const savedSound = safeStorageGet(STORAGE_SOUND, "0") === "1";
    fxState.soundEnabled = savedSound;
    const snd = document.getElementById("toggle-ui-sound");
    if (snd) snd.checked = savedSound;

    bindAppearancePopover();
    document.getElementById("btn-dev-mode-toggle")?.addEventListener("click", scheduleAmbientFrame);
    initSpotlightAndTilt();
    initRipples();

    let resizeRaf = 0;
    window.addEventListener("resize", function () {
      if (resizeRaf) return;
      resizeRaf = window.requestAnimationFrame(function () {
        resizeRaf = 0;
        resizeAmbientCanvas();
        refreshOscCanvasCache();
        syncAllSliders();
        scheduleAmbientFrame();
      });
    });

    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) {
        refreshOscCanvasCache();
        startAmbientLoop();
        startOscLoop();
        if (typeof fxState.heroCubeResume === "function") {
          fxState.heroCubeResume();
        }
      }
    });

    // 首帧对齐滑动胶囊并缓存示波器尺寸
    window.requestAnimationFrame(function () {
      refreshOscCanvasCache();
      syncAllSliders();
      setTimeout(function () {
        refreshOscCanvasCache();
        syncAllSliders();
      }, 120);
    });
  }

  function onDevModeChange(isDev) {
    if (isDev) {
      window.requestAnimationFrame(function () {
        resizeAmbientCanvas();
        refreshOscCanvasCache();
        syncAllSliders();
        startAmbientLoop();
        startOscLoop();
      });
    } else {
      if (osc.rafId) {
        window.cancelAnimationFrame(osc.rafId);
        osc.rafId = 0;
      }
      fxState.pulses.length = 0;
    }
  }

  window.UE5WorkbenchFX = {
    withViewTransition: withViewTransition,
    setTheme: setTheme,
    setFxTier: setFxTier,
    onDevModeChange: onDevModeChange,
    setSoundEnabled: setSoundEnabled,
    setBusy: setBusy,
    onViewSwitched: onViewSwitched,
    getState: function () {
      return {
        theme: fxState.theme,
        fxTier: fxState.fxTier,
        soundEnabled: fxState.soundEnabled,
      };
    },
    setBackendMood: setBackendMood,
    setAlertMood: setAlertMood,
    onThemeChange: onThemeChange,
    syncAllSliders: syncAllSliders,
    syncNavRail: syncNavRail,
    syncSegmentedSlider: syncSegmentedSlider,
    pushTelemetrySpike: pushTelemetrySpike,
    triggerPulse: triggerPulse,
    pulseConduit: pulseConduit,
    playSound: playSound,
    mountHeroCube: mountHeroCube,
    animateCounter: animateCounter,
    renderHighlightedJson: renderHighlightedJson,
    renderHighlightedLogs: renderHighlightedLogs,
    showChartTooltip: showChartTooltip,
    moveChartTooltip: moveChartTooltip,
    hideChartTooltip: hideChartTooltip,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initFx);
  } else {
    initFx();
  }
})();
