export function createEntityTools({
  studio, $, el, apiJson, notify, proposal, incremental, buildCompilePayload, canvasExecutionScope,
  pushUndoSnapshot, preserveSelectionIfExists, renderSelectionBar, markSketchChanged, updateHistoryButtons,
}) {
  let active;
  function stopTimer(session) {
    if (session.timer == null) return;
    window.clearInterval(session.timer);
    session.timer = null;
  }
  function close() {
    if (!active) return false;
    stopTimer(active);
    active.panel.hidden = true;
    active.panel.replaceChildren();
    active = null;
    return true;
  }
  function currentTarget(session) {
    if (studio.selectedItem?.group !== "primitive" || studio.selectedItem.id !== session.id ||
        studio.sketch.mode !== session.mode || canvasExecutionScope() !== session.scope) return null;
    return studio.sketch.primitives.find(p => p.id === session.id && p.entity_uid === session.uid);
  }
  function invalidate() {
    if (active && !currentTarget(active)) close();
  }
  function button(id, text, onclick, variant = "btn-secondary") {
    const b = el("button", "btn " + variant + " btn-xs", text);
    if (id) b.id = id;
    b.type = "button";
    b.onclick = onclick;
    return b;
  }
  function setPanelBusy(panel, busy) {
    const btns = panel?.querySelectorAll?.("button");
    if (!btns) return;
    btns.forEach(b => {
      if (b.id !== "btn-sculpt-cancel" && b.id !== "btn-versions-close") b.disabled = busy;
    });
  }
  function open(rec, panel) {
    if (studio.executing || studio.syncApplying) {
      notify("正在同步场景，请稍候再操作。", "info");
      return null;
    }
    if (proposal?.hasActiveProposal?.()) {
      notify("请先应用或放弃当前 AI 提案。", "info");
      return null;
    }
    incremental?.cancel?.();
    close();
    const uid = rec.entity_uid;
    const session = active = {panel, uid, id:rec.id, mode:studio.sketch.mode, scope:canvasExecutionScope()};
    const row = el("div", "entity-row");
    const input = el("input", "text-input");
    input.value = "";
    panel.replaceChildren();
    panel.append(el("strong", "", [rec.name || rec.kind, rec.id, uid].join(" · ")), row);
    panel.hidden = false;
    panel.scrollIntoView?.({block:"nearest"});
    async function request(url, body, done) {
      if (session !== active || session.busy) return;
      const scope = canvasExecutionScope();
      let enteredDone = false;
      session.busy = true;
      setPanelBusy(panel, true);
      try {
        const {ok,data} = await apiJson(url, body ? {method:"POST", body} : {});
        if (session !== active) return;
        if (!currentTarget(session)) return close();
        if (scope !== canvasExecutionScope() || studio.interaction || studio.executing) {
          close();
          return notify("画板已变化或正在同步，请稍后重新打开。", "info");
        }
        if (!ok || !data?.ok) {
          if (data?.code?.startsWith("SCULPT_")) return notify(data.error, "error");
          const errors = {
            TARGET_LOCKED:"目标实体已锁定，请先解锁。",
            INVALID_TARGET:"请选择自定义建筑或掩体进行精修。",
            VERSION_HEAD_CONFLICT:"版本历史已更新，请重新打开后再恢复。",
            VERSION_NOT_FOUND:"目标版本不存在，请刷新版本列表。",
            MEMBER_ID_CONFLICT:"恢复会导致图元归属冲突，请先处理冲突图元。",
            INVALID_HISTORY:"实体版本记录文件异常，无法读取。",
            INCOMPLETE_PROBE:"场景回读不完整，请检查连接后重试。",
            INVALID_PROPOSAL_MODE:"精修必须通过提案预览模式执行。",
            RESTORE_SOURCE_MISMATCH:"恢复来源校验不匹配，请重新打开版本面板。",
          };
          return notify(errors[data?.code] || "请检查实体和输入：" + (data?.error || "请求失败"), "error");
        }
        session.busy = false;
        setPanelBusy(panel, false);
        enteredDone = true;
        return await done(data);
      } catch (err) {
        if (session === active || enteredDone) notify("实体操作失败：" + err.message, "error");
      } finally {
        session.busy = false;
        if (session === active) setPanelBusy(panel, false);
      }
    }
    return {uid, row, input, request, session};
  }
  function openSculpt(rec, draft) {
    const opened = open(rec, $("studio-sculpt-panel"));
    if (!opened) return;
    const {uid,row,input,request,session} = opened;
    const memberIds = () => studio.sketch.primitives.filter(p => p.entity_uid === uid).map(p => p.id);
    const members = memberIds();
    const sameMembers = ids => Array.isArray(ids) && ids.length === members.length && members.every(id => ids.includes(id));
    if (members.length > 1) {
      const warning = el("div", "entity-row", "这个实体由 " + members.length + " 个图元融合，精修将改变整组外观。");
      warning.title = members.join("、");
      $("studio-sculpt-panel").append(warning);
    }
    const generator = el("select", "select-input compact");
    generator.id = "sculpt-generator";
    generator.title = "精修方式";
    for (const [value, label] of [["template", "本地模板"], ["model", "工作台大模型"]]) {
      const option = el("option", "", label);
      option.value = value;
      generator.append(option);
    }
    generator.value = draft?.generator || "template";
    const style = el("select", "select-input compact");
    style.id = "sculpt-style";
    style.title = "精修风格";
    const custom = el("option", "", "按指令设计");
    custom.value = "";
    style.append(custom);
    for (const [value,label] of Object.entries({
      wasteland:"废土工业风", scifi:"科幻能源站", cyber:"赛博霓虹", industrial:"工业设施",
    })) {
      const option = el("option", "", label);
      option.value = value;
      style.append(option);
    }
    input.id = "sculpt-prompt-input";
    input.maxLength = 1500;
    input.placeholder = "精修指令，例如增加外露管线和警示灯";
    const status = el("div", "entity-row");
    const info = el("span");
    info.setAttribute?.("role", "status");
    const elapsed = el("strong");
    elapsed.id = "sculpt-elapsed";
    elapsed.setAttribute?.("role", "timer");
    elapsed.hidden = true;
    status.append(info, elapsed);
    const submitButton = button("btn-sculpt-submit", "生成精修提案", submit, "btn-primary");
    const settings = button("btn-sculpt-settings", "模型设置", () => $("btn-open-settings")?.click(), "btn-ghost");
    function describe() {
      const model = generator.value === "model";
      info.textContent = model
        ? "向当前模型发送指令、风格、目标尺寸和已有部件参数。校验失败时会重试一次，确认后才应用。"
        : "使用预设造型，无需联网。切换到工作台大模型可输入自定义指令。";
    }
    generator.onchange = () => {
      const model = generator.value === "model";
      custom.disabled = input.hidden = !model;
      style.value = model ? "" : "wasteland";
      describe();
      if (model) input.focus?.();
    };
    async function submit() {
      if (session !== active || submitButton.disabled) return;
      const source = generator.value;
      const values = {generator:source, style:style.value, prompt:source === "model" ? input.value : ""};
      const prompt = values.prompt.trim();
      if (!prompt && !values.style) return notify("请输入精修指令或选择一种风格。", "info");
      generator.disabled = style.disabled = input.disabled = submitButton.disabled = true;
      try {
        if (source === "model") {
          const start = performance.now();
          info.textContent = "模型正在生成和校验提案，可能需要几分钟。关闭面板后将忽略结果。";
          elapsed.hidden = false;
          elapsed.textContent = "已等待 0 秒";
          session.timer = window.setInterval(() => {
            if (session !== active || !session.busy) return;
            if (!currentTarget(session)) return close();
            elapsed.textContent = "已等待 " + Math.floor((performance.now() - start) / 1000) + " 秒";
          }, 1000);
        }
        await request("/api/workbench/studio/sculpt", {
          ...buildCompilePayload(), entity_uid:uid, generator:source, style:values.style, prompt, proposal_mode:true,
        }, ({studio_patch:patch}) => {
          if (patch.target_entity_uid !== uid) throw new Error("精修目标不匹配");
          if (!sameMembers(memberIds()) || (patch.member_ids && !sameMembers(patch.member_ids))) {
            throw new Error("融合范围已变化，请检查图元后重试。");
          }
          if (source === "model" && patch.generation?.generator !== source) throw new Error("未收到大模型提案，请检查服务版本。");
          close();
          proposal.presentProposal(patch, {
            skipAutoExec:true,
            onRevise() {
              const target = currentTarget(session);
              if (active || !target || !sameMembers(memberIds()) || studio.interaction) {
                return notify("精修目标或范围已变化，请重新选择物体。", "info");
              }
              openSculpt(target, values);
            },
            onFinish(result) {
              if (result.applied) return incremental.runIncrementalExecute({targetUid:uid});
            },
          });
        });
      } finally {
        stopTimer(session);
        if (session === active) {
          elapsed.hidden = true;
          generator.disabled = style.disabled = input.disabled = submitButton.disabled = false;
          describe();
        }
      }
    }
    row.append(generator, style, input, submitButton, settings, button("btn-sculpt-cancel", "关闭", close, "btn-ghost"));
    $("studio-sculpt-panel").append(status);
    generator.onchange();
    if (draft) {
      style.value = draft.style;
      input.value = draft.prompt;
    }
    if (generator.value !== "model") generator.focus?.();
  }
  function openVersions(rec) {
    const panel = $("studio-versions-panel");
    const opened = open(rec, panel);
    if (!opened) return;
    const {uid,row,input,request} = opened;
    const uidPart = encodeURIComponent(uid);
    const versions = `/api/workbench/studio/entities/${uidPart}/versions`;
    function buildQuery() {
      const {params,sketch} = buildCompilePayload();
      const query = [];
      if (params.prefix) query.push("prefix=" + encodeURIComponent(params.prefix));
      if (params.floor_scope === "active") query.push("floor_id=" + encodeURIComponent(sketch.active_floor_id));
      return query;
    }
    let lastHeadId = null;
    const list = el("div", "");
    input.id = "version-label-input";
    input.placeholder = "快照备注（可选）";
    const save = () => request(versions, {...buildCompilePayload(), label:input.value.trim()}, data => {
      const savedId = data?.version?.version_id;
      const revNum = data?.version?.rev_num;
      input.value = "";
      if (lastHeadId && savedId && savedId === lastHeadId) {
        notify("当前实体与最新版本完全一致，未重复创建快照。", "info");
      } else {
        notify("已保存实体快照" + (revNum ? " V" + revNum : "") + "。", "success");
      }
      return load();
    });
    row.append(input, button("btn-version-save", "保存当前快照", save, "btn-primary"),
      button("btn-versions-close", "关闭", close, "btn-ghost"));
    panel.append(list);
    function load() {
      const query = buildQuery();
      return request(versions + (query.length ? "?" + query.join("&") : ""), null, data => {
        list.replaceChildren();
        const head = data.head_version_id;
        lastHeadId = head || null;
        if (!data.versions.length) list.append(el("p", "", "暂无版本，点击「保存当前快照」记录首个版本。"));
        for (const v of data.versions.slice().reverse()) {
          const vid = v.version_id;
          const item = el("article", "");
          const line = el("div", "entity-row");
          const output = el("output", "");
          const title = "V" + v.rev_num;
          line.append(el("span", "", [title, v.label !== title && v.label,
            new Date(v.created_at_utc).toLocaleString("zh-CN")].filter(Boolean).join(" · ")));
          if (vid === head) line.append(el("b", "mono-badge", "HEAD"));
          if (v.has_kit_blueprint) line.append(el("b", "mono-badge", "Kit"));
          const compare = () => {
            const cmpQuery = buildQuery();
            return request(
              `/api/workbench/studio/entities/${uidPart}/versions/${encodeURIComponent(vid)}` +
              "?compare_to=" + encodeURIComponent(head) + (cmpQuery.length ? "&" + cmpQuery.join("&") : ""), null,
              ({diff:d}) => {
                output.textContent = "HEAD → " + title + " · 新增 " + d.added_member_ids.length +
                  " · 删除 " + d.removed_member_ids.length + " · 几何变化 " + Object.keys(d.geometry_changes).length +
                  " · 属性变化 " + Object.keys(d.attribute_changes).length +
                  (d.kit_hash_changed ? " · Kit 部件 " + d.part_count.before + " → " + d.part_count.after : " · Kit 未变");
              });
          };
          const restore = () => request(`/api/workbench/studio/entities/${uidPart}/restore`, {
            ...buildCompilePayload(), version_id:vid, expected_head:head,
          }, ({canvas_patch,restore_meta}) => {
            const members = canvas_patch.upsert;
            const others = studio.sketch.primitives.filter(p => p.entity_uid !== uid);
            const ids = new Set(others.map(p => p.id));
            if (!members.length || members.some(p => p.entity_uid !== uid || ids.has(p.id))) {
              throw new Error("恢复成员归属冲突");
            }
            close();
            pushUndoSnapshot();
            studio.sketch.primitives = others.concat(members);
            studio.selectedItem = preserveSelectionIfExists(studio.selectedItem);
            markSketchChanged(false);
            renderSelectionBar();
            updateHistoryButtons();
            notify("画板已恢复至 " + title + "，可按 Ctrl+Z 撤销。", "success");
            return incremental.runIncrementalExecute({targetUid:uid, restoreMeta:restore_meta});
          });
          line.append(button("", "对比", compare, "btn-secondary"), button("", "恢复此版本", restore, "btn-primary"));
          item.append(line, output);
          list.append(item);
        }
      });
    }
    return load();
  }
  return {openSculpt, openVersions, invalidate, close, isOpen:() => Boolean(active)};
}
