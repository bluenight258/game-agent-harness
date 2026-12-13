// 本地草稿。只在明确编辑或手动保存后写入，启动时绝不拿默认示例覆盖历史。
(function () {
  "use strict";
  const endpoint = "/api/workbench/studio/drafts";
  const $ = id => document.getElementById(id);

  function create({ workspace, api, snapshot, restore, presets, saveAs, notify, onOffline, onOpen, position }) {
    const tools = $("studio-draft-tools");
    if (!tools || !workspace) return null;
    const save = $("btn-draft-save"), toggle = $("btn-draft-history");
    const menu = $("studio-draft-menu"), list = $("draft-list"), hint = $("draft-hint");
    const named = $("draft-named"), name = $("draft-name");
    // 只有所属窗口明确归档的内容才参与轮转。旧版窗口也不能误清新版暂存。
    const MAX_LOCAL_BACKUPS = 10;
    const legacyPrefix = "ueh:studio:v1:" + workspace + ":";
    const prefix = "ueh:studio:v2:" + workspace + ":";
    const makeKey = () => prefix + Date.now() + "-" + Math.random().toString(36).slice(2);
    let localKey = null, history = [], pending = null, timer = null;
    // 刷新版本列表不能顺带批准本窗口用旧内容覆盖其他窗口的修改。
    let baseId = null, readSeq = 0, conflict = false, busy = false;
    let restoring = false, retryOnReconnect = false;
    let warnedAboutMetadata = false;
    let last = JSON.stringify(snapshot());

    // 旧版工作区草稿和浏览器暂存无画板 ID。恢复时沿用同一工作区标识，避免取版本号作为画板身份。
    function restoreEntry(entry, named = false) {
      if (!entry.sketch || entry.sketch.canvas_id) return restore(entry, named);
      const sketch = { ...entry.sketch, canvas_id: "studio_" + workspace };
      return restore({ ...entry, sketch }, named);
    }

    function backups() {
      const result = [];
      try {
        const storage = window.localStorage;
        for (let i = 0; i < storage.length; i++) {
          const key = storage.key(i);
          if (!key || key === localKey) continue;
          const legacy = key.startsWith(legacyPrefix);
          if (!legacy && !key.startsWith(prefix)) continue;
          try {
            const raw = storage.getItem(key);
            const record = JSON.parse(raw);
            // v1 没有状态，可能来自仍在编辑的旧窗口。允许手工恢复，绝不自动淘汰。
            const entry = legacy ? record : record.entry;
            const at = legacy ? Number(key.slice(legacyPrefix.length).split("-")[0]) : record.at;
            if (entry?.sketch && Array.isArray(entry.sketch.primitives) && Number.isSafeInteger(at)) {
              result.push({ key, raw, entry, at, archived: !legacy && record.state === "archive" });
            }
          } catch (_) { /* 忽略单个不可读的离线副本 */ }
        }
      } catch (_) { /* 禁止浏览器存储时仍可使用工作区草稿 */ }
      return result.sort((a, b) => b.at - a.at || b.key.localeCompare(a.key));
    }

    function status(label, message) {
      save.textContent = label;
      save.title = message + "（Ctrl+S 保存草稿）";
      const stateTag = label === "冲突" ? "conflict" : label === "已保存" ? "saved" : label === "重试" ? "error" : "pending";
      save.setAttribute?.("data-draft-state", stateTag);
      hint.textContent = message;
    }

    function row(entry, label, backup) {
      const btn = document.createElement("button");
      const sketch = entry.sketch;
      btn.type = "button";
      btn.className = "btn btn-ghost btn-sm draft-entry";
      btn.textContent = label + " · " + (sketch.floors || []).length + " 层 · " +
        sketch.primitives.length + " 个图元";
      btn.title = entry.intent_text || "恢复后可按 Ctrl+Z 撤销";
      btn.addEventListener("click", function () {
        if (busy) {
          hint.textContent = "正在保存，请完成后再恢复。";
          return;
        }
        if (!canLeave()) return;
        restoring = true;
        try {
          if (!restoreEntry(entry)) return;
        } finally {
          restoring = false;
        }
        // restore 会同步触发 changed()。等加载成功后再切换暂存槽和基线。
        detachPending();
        show(false);
        if (!backup) {
          conflict = false;
          baseId = history[0].id;
          if (entry.id === baseId) {
            last = JSON.stringify(snapshot());
            status("已保存", "已采用工作区版本 #" + entry.revision + "，继续编辑会自动保存。");
            render();
            return;
          }
        }
        // 旧版本按正常版本校验保存。离线副本本身不能解除冲突。
        capture(true, backup);
        render();
        if (!conflict) flush();
      });
      list.appendChild(btn);
    }

    function render() {
      const local = backups();
      toggle.textContent = local.length ? "待恢复 ▾" : history.length ? "恢复 ▾" : "草稿 ▾";
      list.replaceChildren();
      const showVersion = entry => row(entry, "#" + entry.revision + "  " +
        (conflict && entry === history[0] ? "采用此版本 · " : "") +
        new Date(entry.updated_at_utc).toLocaleString());
      if (conflict && history.length) showVersion(history[0]);
      local.forEach(item => row(item.entry, "浏览器暂存 " +
        new Date(item.at).toLocaleString(), item));
      history.slice(conflict ? 1 : 0).forEach(showVersion);
      if (!local.length && !history.length) list.textContent = "还没有草稿";
      named.replaceChildren();
      const option = document.createElement("option");
      option.textContent = "载入已命名的预设…";
      option.value = "";
      named.appendChild(option);
      presets().forEach(p => {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.name;
        named.appendChild(opt);
      });
      named.value = "";
      $("draft-save-copy").classList.toggle("hidden", !conflict);
    }

    function show(open) {
      if (open) {
        if (onOpen) onOpen();
        render();
      }
      menu.classList.toggle("hidden", !open);
      toggle.setAttribute("aria-expanded", String(open));
      if (open && position) position(menu);
    }

    async function call(options, copy = false) {
      const controller = new AbortController();
      const timeout = window.setTimeout(() => controller.abort(), 15000);
      try {
        const response = await api(copy ? endpoint + "/copy" : endpoint, { ...options, signal: controller.signal, cache: "no-store" });
        const data = response.data || {};
        if (!response.ok || !data.ok) {
          const error = new Error(data.error || "草稿服务不可用");
          error.code = data.code;
          error.httpStatus = response.status;
          throw error;
        }
        return data;
      } finally {
        window.clearTimeout(timeout);
      }
    }

    function failed(error) {
      const local = pending && pending.localOK;
      status(conflict ? "冲突" : local ? "暂存" : "重试",
        (local ? "已在浏览器暂存。" : "尚未写入工作区。") + error.message + " 点击重试。");
    }

    async function refresh() {
      const seq = ++readSeq;
      try {
        const data = await call({ method: "GET" });
        if (seq !== readSeq) return;
        history = data.drafts;
        if (baseId === null) {
          baseId = history.length ? history[0].id : "";
          if (!pending) status("保存", history.length ? "可从最近 5 份草稿中选择恢复。" : "编辑后自动保存到本机。");
        }
        render();
      } catch (error) {
        if (seq !== readSeq) return;
        if (baseId === null) failed(error);
        else hint.textContent = "无法更新版本列表，当前显示上次读取的记录。";
        return error;
      }
    }

    function canLeave() {
      if (!pending) return true;
      try {
        const storage = window.localStorage;
        if (storage.getItem(localKey) !== pending.raw) storage.setItem(localKey, pending.raw);
        if (storage.getItem(localKey) === pending.raw) return true;
      } catch (_) { /* 禁用存储、配额耗尽或读取失败时保留当前画板 */ }
      const message = "无法保留当前编辑，请先保存到工作区再切换。";
      hint.textContent = message;
      notify(message, "error");
      return false;
    }

    function archivePending() {
      // 按切换顺序而非开始编辑的时间轮转。即使同一毫秒连切，也能确定最近十份。
      const newest = backups().find(item => item.archived);
      const at = Math.max(Date.now(), (newest?.at || 0) + 1);
      try {
        const storage = window.localStorage;
        if (storage.getItem(localKey) !== pending.raw) return false;
        // 同一键原子改状态，不先删旧值，也不要求有容纳整张画板第二份副本的空间。
        const archived = JSON.stringify({ state: "archive", at, entry: pending.entry });
        storage.setItem(localKey, archived);
        if (storage.getItem(localKey) !== archived) return false;
        pending.raw = archived;
        return true;
      } catch (_) {
        return false; // 写入失败时先前的 pending 仍可恢复，不能连带删除其它历史。
      }
    }

    function detachPending() {
      window.clearTimeout(timer);
      retryOnReconnect = false;
      const archived = pending && archivePending();
      localKey = null;
      pending = null;
      last = null;
      if (archived) {
        // 写入后重新读取，计入此时其他窗口刚归档的内容。
        backups().filter(item => item.archived).slice(MAX_LOCAL_BACKUPS).forEach(removeIfUnchanged);
      }
    }

    function beforeReplace() {
      if (restoring || !pending) return true;
      if (!canLeave()) return false;
      detachPending();
      render();
      return true;
    }

    function capture(force, backup) {
      const entry = snapshot(), signature = JSON.stringify(entry);
      const unchanged = last === signature;
      if (!force && unchanged) return false;
      last = signature;
      if (!pending) localKey = makeKey();
      const raw = JSON.stringify({ state: "pending", at: Date.now(), entry });
      pending = { entry, raw, key: localKey, backup: backup || (unchanged && pending?.backup) };
      try {
        window.localStorage.setItem(localKey, raw);
        pending.localOK = true;
      } catch (_) { pending.localOK = false; }
      status(conflict ? "冲突" : "待保存", conflict ? "另一窗口已保存，请打开草稿查看。" :
        pending.localOK ? "已暂存，等待写入工作区。" : "浏览器暂存不可用，正在等待写入工作区。");
      window.clearTimeout(timer);
      return true;
    }

    function removeIfUnchanged(item) {
      if (!item) return;
      try {
        if (window.localStorage.getItem(item.key) === item.raw) window.localStorage.removeItem(item.key);
      } catch (_) { /* 清理失败时保留可恢复副本 */ }
    }

    async function flush(mode) {
      const copy = mode === "copy";
      if (busy || !pending || (conflict && !copy)) return;
      busy = true;
      retryOnReconnect = false;
      let sent;
      try {
        if (baseId === null && !copy) {
          const error = await refresh();
          if (error) throw error;
          if (baseId === null || !pending) return;
        }
        sent = pending;
        const data = await call({
          method: "POST",
          body: { ...sent.entry, workspace, head_id: baseId },
        }, copy);
        ++readSeq;
        baseId = data.draft.id;
        conflict = false;
        history = [data.draft, ...history.filter(d => d.id !== baseId)].slice(0, 5);
        // A server started before the object panel update still serves current
        // JS, but its older normalizer can silently drop names and folders.
        // Keep the recoverable browser draft until the server echoes them.
        const incomplete = ["primitives", "strokes", "labels", "zones"].some(key => {
          const saved = new Map((data.draft.sketch?.[key] || []).map(p => [p.id,p]));
          return (sent.entry.sketch?.[key] || []).some(p => {
            const other = saved.get(p.id);
            return (p.editor_group && p.editor_group !== other?.editor_group) ||
              (p.editor_name && p.editor_name !== other?.editor_name) ||
              (p.lock === "locked" && other?.lock !== "locked");
          });
        });
        if (incomplete) {
          if (pending === sent) {
            const message = (sent.localOK ? "完整草稿已暂存在本浏览器。" : "请保留当前页面。") +
              "工作台服务未保存全部物体属性，请重启服务后再次保存。";
            status(sent.localOK ? "暂存" : "重试", message);
            if (!warnedAboutMetadata) notify(message, "info");
            warnedAboutMetadata = true;
          }
          render();
          return;
        }
        removeIfUnchanged(sent.backup);
        if (pending === sent || sent.key !== localKey) removeIfUnchanged(sent);
        if (pending === sent) {
          pending = null;
          status("已保存", "最近一次保存于 " + new Date(data.draft.updated_at_utc).toLocaleString() +
            "。自动保留最近 5 份草稿，可另存为命名预设。");
        } else if (pending) {
          status("待保存", "已有新编辑，稍后继续保存。");
        }
        render();
        if (copy) refresh();
      } catch (error) {
        if (error.code === "DRAFT_CONFLICT") {
          conflict = true;
          const refreshError = await refresh();
          status("冲突", refreshError ? "版本列表刷新失败，请重新打开草稿菜单。" :
            "另一窗口已保存。可采用工作区版本并保留本机副本，或将当前画板另存为新版本。");
          const modalOpen = Boolean(document.querySelector?.(".modal:not(.hidden)") || document.querySelector?.("dialog[open]"));
          if (modalOpen) {
            notify("检测到草稿冲突，请关闭当前弹窗后点击顶栏「冲突」处理。", "info");
          } else {
            show(true);
          }
        } else {
          failed(error);
          // 每次传输失败最多自动补存一次。显式另存、版本冲突与校验失败不自动重放。
          if (!mode && !conflict && pending && !error.httpStatus && (!error.code || error.name === "AbortError")) {
            retryOnReconnect = true;
            if (onOffline) onOffline();
          }
        }
      } finally {
        busy = false;
        if (sent && pending && pending !== sent && !conflict) {
          window.clearTimeout(timer);
          timer = window.setTimeout(flush, 900);
        }
      }
    }

    function onReconnect() {
      if (retryOnReconnect && pending && !conflict && !busy) {
        window.clearTimeout(timer);
        return flush("retry");
      }
    }

    function changed() {
      if (!restoring && capture(false) && !conflict) timer = window.setTimeout(flush, 900);
    }

    save.addEventListener("click", async function () {
      if (baseId === null && !pending && !conflict) {
        if (await refresh()) return;
        if (history.length) { show(true); return; }
      }
      if (conflict) {
        show(true);
        if (!busy) await refresh();
        return;
      }
      capture(true);
      await flush();
    });
    toggle.addEventListener("click", function () {
      const open = menu.classList.contains("hidden");
      show(open);
      if (open && !busy) return refresh();
    });
    $("draft-save-copy").addEventListener("click", function () {
      if (!conflict || busy) return;
      capture(true);
      return flush("copy");
    });
    $("draft-save-as").addEventListener("click", async function () {
      const value = name.value.trim();
      if (!value) { name.focus(); return; }
      try {
        if (await saveAs(value)) { name.value = ""; render(); }
      } catch (error) { notify("另存预设失败，" + error.message, "error"); }
    });
    named.addEventListener("change", function () {
      const preset = presets().find(p => p.id === named.value);
      if (!preset) return;
      if (busy) {
        named.value = "";
        hint.textContent = "正在保存，请完成后再载入预设。";
        return;
      }
      if (!canLeave()) {
        named.value = "";
        return;
      }
      restoring = true;
      let loaded = false;
      try {
        loaded = Boolean(restoreEntry(preset, true));
      } finally {
        restoring = false;
      }
      if (!loaded) {
        named.value = "";
        return;
      }
      // 先将原未保存/冲突画板独立归档到浏览器暂存槽；命名预设是显式选定的新起点，
      // 对齐到最新工作区 head 解除冲突并恢复自动保存（不覆盖 5 槽中另一窗口的历史版本）。
      detachPending();
      if (conflict && history.length) {
        conflict = false;
        baseId = history[0].id;
      }
      capture(true);
      render();
      if (!conflict) flush();
      show(false);
    });
    function close() {
      if (!menu.classList.contains("hidden")) show(false);
    }
    document.addEventListener("pointerdown", function (event) {
      if (menu.classList.contains("hidden") || tools.contains(event.target)) return;
      close();
      if (event.target === $("studio-canvas") || $("ue-live-vp-stage")?.contains(event.target)) {
        event.preventDefault();
        event.stopPropagation();
      }
    }, true);
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !event.isComposing && !menu.classList.contains("hidden")) {
        if (document.querySelector?.(".modal:not(.hidden)") || document.querySelector?.("dialog[open]")) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        close();
        toggle.focus();
      }
    }, true);
    render();
    refresh();
    return { changed, beforeReplace, onReconnect, close };
  }

  window.UE5Drafts = { create };
})();
