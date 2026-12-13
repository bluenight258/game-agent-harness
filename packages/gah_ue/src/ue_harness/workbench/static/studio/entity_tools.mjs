export function createEntityTools({
  studio, $, el, apiJson, notify, proposal, incremental, buildCompilePayload, canvasExecutionScope,
  pushUndoSnapshot, preserveSelectionIfExists, renderSelectionBar, markSketchChanged, updateHistoryButtons,
}) {
  let active;
  function close() {
    if (!active) return false;
    active.panel.hidden = true;
    active.panel.replaceChildren();
    active = null;
    return true;
  }
  function invalidate() {
    if (active && (studio.selectedItem?.group !== "primitive" || studio.selectedItem.id !== active.id ||
        studio.sketch.mode !== active.mode || !studio.sketch.primitives.some(
          p => p.id === active.id && p.entity_uid === active.uid))) close();
  }
  function button(id, text, onclick) {
    const b = el("button", "btn btn-xs", text);
    if (id) b.id = id;
    b.type = "button";
    b.onclick = onclick;
    return b;
  }
  function open(rec, panel) {
    close();
    const uid = rec.entity_uid;
    const session = active = {panel, uid, id:rec.id, mode:studio.sketch.mode};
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
      session.busy = true;
      try {
        const {ok,data} = await apiJson(url, body ? {method:"POST", body} : {});
        invalidate();
        if (session !== active) return;
        if (scope !== canvasExecutionScope() || studio.interaction || studio.executing) {
          close();
          return notify("画板已变化或正在同步，请稍后重新打开。", "info");
        }
        if (!ok || !data?.ok) {
          const errors = {
            TARGET_LOCKED:"目标实体已锁定，请先解锁。",
            INVALID_TARGET:"请选择自定义建筑或掩体进行精修。",
            VERSION_HEAD_CONFLICT:"版本历史已更新，请重新打开后再恢复。",
          };
          return notify(errors[data?.code] || "请检查实体和输入：" + (data?.error || "请求失败"), "error");
        }
        session.busy = false;
        return done(data);
      } catch (err) {
        if (session === active) notify("实体操作失败：" + err.message, "error");
      } finally {
        session.busy = false;
      }
    }
    return {uid, row, input, request};
  }
  function openSculpt(rec) {
    const {uid,row,input,request} = open(rec, $("studio-sculpt-panel"));
    const style = el("select", "text-input");
    style.id = "sculpt-style";
    style.title = "精修风格";
    for (const [value,label] of Object.entries({
      wasteland:"废土工业风", scifi:"科幻能源站", cyber:"赛博霓虹", industrial:"工业设施",
    })) {
      const option = el("option", "", label);
      option.value = value;
      style.append(option);
    }
    style.value = "wasteland";
    input.id = "sculpt-prompt-input";
    input.placeholder = "精修指令，例如增加外露管线和警示灯";
    const submit = () => request("/api/workbench/studio/sculpt", {
      ...buildCompilePayload(), entity_uid:uid, style:style.value, prompt:input.value.trim(), proposal_mode:true,
    }, ({studio_patch:patch}) => {
      if (patch.target_entity_uid !== uid) throw new Error("精修目标不匹配");
      close();
      proposal.presentProposal(patch, {
        skipAutoExec:true,
        onFinish(result) {
          if (result.applied) return incremental.runIncrementalExecute({targetUid:uid});
        },
      });
    });
    row.append(style, input, button("btn-sculpt-submit", "生成精修提案", submit),
      button("btn-sculpt-cancel", "取消", close));
    input.focus?.();
  }
  function openVersions(rec) {
    const panel = $("studio-versions-panel");
    const {uid,row,input,request} = open(rec, panel);
    const uidPart = encodeURIComponent(uid);
    const versions = `/api/workbench/studio/entities/${uidPart}/versions`;
    const {params,sketch} = buildCompilePayload();
    const query = [];
    if (params.prefix) query.push("prefix=" + encodeURIComponent(params.prefix));
    if (params.floor_scope === "active") query.push("floor_id=" + encodeURIComponent(sketch.active_floor_id));
    const list = el("div", "");
    input.id = "version-label-input";
    input.placeholder = "快照备注（可选）";
    const save = () => request(versions, {...buildCompilePayload(), label:input.value.trim()}, () => {
      input.value = "";
      return load();
    });
    row.append(input, button("btn-version-save", "保存当前快照", save),
      button("btn-versions-close", "关闭", close));
    panel.append(list);
    function load() {
      return request(versions + (query.length ? "?" + query.join("&") : ""), null, data => {
        list.replaceChildren();
        const head = data.head_version_id;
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
          const compare = () => request(
            `/api/workbench/studio/entities/${uidPart}/versions/${encodeURIComponent(vid)}` +
            "?compare_to=" + encodeURIComponent(head) + (query.length ? "&" + query.join("&") : ""), null,
            ({diff:d}) => {
              output.textContent = "HEAD → " + title + " · 新增 " + d.added_member_ids.length +
                " · 删除 " + d.removed_member_ids.length + " · 几何变化 " + Object.keys(d.geometry_changes).length +
                " · 属性变化 " + Object.keys(d.attribute_changes).length +
                (d.kit_hash_changed ? " · Kit 部件 " + d.part_count.before + " → " + d.part_count.after : " · Kit 未变");
            });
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
          line.append(button("", "对比", compare), button("", "恢复此版本", restore));
          item.append(line, output);
          list.append(item);
        }
      });
    }
    return load();
  }
  return {openSculpt, openVersions, invalidate, close, isOpen:() => Boolean(active)};
}
