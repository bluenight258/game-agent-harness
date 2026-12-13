// node tests/workbench/kit_editor_checks.mjs
import assert from "node:assert/strict";
import { createKitEditor } from "../../src/ue_harness/workbench/static/studio/kit_editor.mjs";

function el(tag, classes = "", textContent = "") {
  const names = new Set(classes.split(" "));
  return {
    tag, children: [], textContent, disabled: false,
    classList: {
      add: name => names.add(name), remove: name => names.delete(name), contains: name => names.has(name),
      toggle: (name, on) => on ? names.add(name) : names.delete(name),
    },
    append(...items) {
      for (const item of items) { this.children.push(item); item.parentNode = this; }
    },
    replaceChildren(...items) {
      for (const item of this.children) item.parentNode = null;
      this.children = [];
      this.append(...items);
    },
    find(id) {
      if (id === this.id) return this;
      for (const child of this.children) {
        const match = child.find(id);
        if (match) return match;
      }
    },
    setAttribute(k, v) { this[k] = v; },
    addEventListener(type, fn) { this["on" + type] = fn; },
    get valueAsNumber() { return this.value === "" ? NaN : Number(this.value); },
    click() { if (!this.disabled) this.onclick(); },
  };
}

const timers = new Set();
function fixture(rotation = [0,0,0]) {
  const base = {part_id:"base", shape:"box", size:[60,50,10], location:[0,0,5], rotation:[0,0,0], color:[0,0,0]};
  const part = {part_id:"column", shape:"cylinder", color:[0.2,0.4,0.6], rotation,
    size:[18.123456789,16.456789,9.87654321], location:[0.123456789,2.98765,14.938271605]};
  const kit = {entity_uid:"A", host_id:"h", member_ids:["h","m"], anchor:[325,-80,120], parts:[base,part]};
  const other = {entity_uid:"B", host_id:"b", member_ids:["b"], anchor:[0,0,0], parts:[base]};
  // The server exposes scene angles in XYZ order, but stores pitch, yaw, roll.
  const blueprint = k => ({version:1, entity_uid:k.entity_uid, parts:k.parts.map(({color,rotation,...p}) => {
    const [roll,pitch,yaw] = rotation;
    return structuredClone({...p, rotation:[pitch,yaw,roll], material:{color}});
  })});
  const host = {id:"h", entity_uid:"A", kit_blueprint:blueprint(kit)};
  const member = {id:"m", entity_uid:"A"};
  const sketch = {primitives:[host,member,{id:"b",entity_uid:"B",kit_blueprint:blueprint(other)}]};
  const studio = {sketch, selectedItem:{group:"primitive",id:"h"}, backendMode:"ue5_live", liveVp:{open:true}, rev:1};
  const bar = el("div"), mode = el("button"), commits = [], syncs = [], calls = [];
  const proposal = {sketch:null, kit:null, hasActiveProposal:() => Boolean(proposal.sketch),
    getPreviewSketch:() => proposal.sketch, getPreviewKit:() => proposal.kit};
  const ref = {entity_uid:"A",part_id:"column"};
  const render = () => {
    const selected = sketch.primitives.find(p => p.id === studio.selectedItem?.id);
    if (!editor.render(bar, selected)) bar.replaceChildren();
  };
  const editor = createKitEditor({
    studio, el, $: id => id === "btn-kit-mode" ? mode : null,
    visibility:{mode:p => p.hidden ? "hidden" : ""}, notify() {}, redraw() {}, beforeEdit() {},
    proposal, compileNow:async () => editor.compiled([kit,other]),
    buildCompilePayload:() => ({recipe_id:"sketch_blockout", sketch}),
    canvasExecutionScope:() => studio.rev, renderSelectionBar:render,
    selectPreviewItem(rec, _, ev) {
      studio.selectedItem.id = rec.id;
      editor.select(ev.kitPart, ev.focusKit);
      render();
    },
    apiJson:(url, options) => new Promise(resolve => calls.push({url, options, resolve})),
    applyOps(ops, meta) {
      commits.push({ops,meta});
      host.kit_blueprint = structuredClone(ops[0].fields.kit_blueprint);
      studio.rev++;
      editor.changed(); // Same invalidation that happens on a real undoable edit.
      return {applied:1};
    },
    syncEntity:uid => syncs.push(uid),
  });
  editor.compiled([kit,other]);
  const pick = () => { assert.ok(editor.select(ref)); render(); };
  const get = id => {
    const control = bar.find(id);
    assert.ok(control, "Missing control " + id);
    return control;
  };
  const input = (id, value) => {
    const target = get("kit-" + id);
    target.value = String(value);
    bar.children[0].oninput({target});
  };
  const button = name => get("btn-kit-" + name);
  const visible = (view = sketch) => editor.getSceneKits(view).find(k => k.entity_uid === "A");
  function request() {
    assert.equal(timers.size, 1, "Only the last edit should be sent");
    const [run] = timers;
    timers.delete(run);
    const done = run();
    assert.equal(calls.length, 1);
    const {url, options, resolve} = calls.shift();
    assert.equal(url, "/api/workbench/studio/kit/edit");
    assert.equal(options.method, "POST");
    const {changes, entity_uid, part_id} = options.body;
    assert.deepEqual({entity_uid,part_id}, ref);
    assert.deepEqual(options.body.sketch, sketch);
    const next = structuredClone(kit);
    const edited = next.parts[1];
    const {color, ...pose} = changes;
    Object.assign(edited, pose);
    if (color) edited.color = color.slice(1).match(/../g).map(c => parseInt(c,16) / 255);
    function reply({expanded = false, mutate = () => {}, error} = {}) {
      if (expanded) edited.part_id = "piece1";
      const patch = {target_entity_uid:"A", edited_part_id:edited.part_id, expanded_parts:expanded,
        ops:[{op:"update_primitive",id:"h",fields:{kit_blueprint:blueprint(next)}}]};
      mutate(patch, next);
      resolve(error ? {ok:false,data:{code:error}} : {ok:true,data:{ok:true,studio_patch:patch,scene_kits:[next]}});
      return done;
    }
    return {changes,next,reply};
  }
  function noRequest() {
    assert.equal(timers.size, 0, "Unexpected validation timer");
    assert.equal(calls.length, 0, "Unexpected immediate validation request");
  }
  return {studio,editor,sketch,kit,other,part,ref,host,member,proposal,commits,syncs,
    pick,get,input,button,visible,request,noRequest};
}

async function checkTransforms() {
  const f = fixture([0.12345678, -6.7777777, 0]);
  const {editor,kit,sketch,button,get,visible,request,noRequest} = f;
  const original = structuredClone({kit,sketch});
  assert.equal(editor.getTransform(), null);
  assert.equal(editor.beginTransform(), false);
  f.pick();
  const expected = {};
  for (const [tool, key, axis, value] of [
    ["move", "location", 0, -7.25],
    ["scale", "size", 1, 23.5],
    ["rotate", "rotation", 2, 42.125],
  ]) {
    button(tool).click();
    const target = editor.getTransform();
    assert.equal(target.mode, key);
    assert.deepEqual(target.anchor, kit.anchor);
    assert.deepEqual(target.part, visible().parts[1]);
    assert.ok(editor.beginTransform());
    for (const n of [value + 1, value]) {
      const xyz = [...original.kit.parts[1][key]];
      xyz[axis] = n;
      expected[key] = xyz;
      editor.updateTransform(key, [...xyz]);
      assert.equal(Number(get("kit-" + key + "-" + "xyz"[axis]).value), n);
      for (const [name, vector] of Object.entries(expected)) {
        assert.deepEqual(editor.getTransform().part[name], vector);
        assert.deepEqual(visible().parts[1][name], vector);
      }
      assert.deepEqual(visible().parts[0], original.kit.parts[0]);
      assert.ok(button("apply").disabled, "A live drag has not been validated yet");
      noRequest();
    }
    editor.endTransform();
    const sent = request();
    assert.deepEqual(sent.changes, expected, "Do not round untouched axes or lose previous edits");
    assert.ok(button("apply").disabled);
    await sent.reply();
    assert.deepEqual(editor.getTransform().part, sent.next.parts[1]);
    assert.deepEqual({kit,sketch}, original);
    assert.equal(f.commits.length, 0);
    noRequest();
  }
  const apply = button("apply");
  apply.click();
  apply.click();
  assert.equal(f.commits.length, 1);
  assert.equal(f.commits[0].meta.skipAutoExec, true);
  const updated = f.host.kit_blueprint.parts[1];
  assert.deepEqual(updated.location, expected.location);
  assert.deepEqual(updated.size, expected.size);
  const [roll,pitch,yaw] = expected.rotation;
  assert.deepEqual(updated.rotation, [pitch,yaw,roll]);
  assert.deepEqual(editor.getTransform().part.rotation, expected.rotation);
  assert.equal(editor.isDirty(), false);
  assert.deepEqual(f.syncs, []);
  noRequest();
}

async function checkTransformCancellation() {
  const {editor,kit,part,pick,get,button,input,request,visible,noRequest,commits} = fixture();
  pick();
  button("rotate").click();
  assert.ok(editor.beginTransform());
  editor.updateTransform("rotation", [0,0,33]);
  editor.endTransform(true);
  assert.equal(editor.cancelTransform(), false);
  assert.equal(editor.isDirty(), false);
  assert.equal(Number(get("kit-rotation-z").value), 0);
  assert.deepEqual(visible(), kit);
  noRequest();

  input("rotation-z", -25.5);
  input("color", "#ffcc00");
  const pending = request();
  assert.deepEqual(pending.changes, {rotation:[0,0,-25.5],color:"#ffcc00"});
  await pending.reply();
  const saved = structuredClone(visible());
  const previous = get("kit-size-x").value;
  button("scale").click();
  assert.ok(editor.beginTransform());
  editor.updateTransform("size", [45,...part.size.slice(1)]);
  assert.equal(visible().parts[1].size[0], 45);
  assert.deepEqual(visible().parts[1].color, saved.parts[1].color);
  input("color", "#123456"); // A second input device must not leak a color past Escape.
  assert.equal(editor.cancelTransform(), true);
  assert.equal(editor.cancelTransform(), false);
  assert.equal(get("kit-size-x").value, previous);
  assert.equal(get("kit-color").value, "#ffcc00");
  assert.equal(Number(get("kit-rotation-z").value), -25.5);
  assert.deepEqual(visible(), saved, "Cancel must restore the validated, unapplied preview");
  assert.ok(editor.isDirty() && !button("apply").disabled && button("sync").disabled);
  noRequest();
  button("reset").click();
  assert.equal(editor.isDirty(), false);
  assert.deepEqual(visible(), kit);
  assert.equal(Number(get("kit-rotation-z").value), 0);
  assert.equal(get("kit-color").value, "#336699");
  assert.equal(commits.length, 0);
  noRequest();
}

async function checkTransformRace() {
  const {editor,kit,part,pick,button,get,request,visible,noRequest,commits} = fixture();
  pick();
  button("move").click();
  const move = x => {
    assert.ok(editor.beginTransform());
    editor.updateTransform("location", [x,...part.location.slice(1)]);
  };
  move(1);
  editor.endTransform();
  const first = request();
  move(2);
  await first.reply();
  assert.equal(visible().parts[1].location[0], 2);
  assert.ok(button("apply").disabled);
  noRequest();
  editor.endTransform();
  const second = request();
  move(3);
  editor.endTransform();
  const third = request();
  await third.reply();
  await second.reply({error:"KIT_OUT_OF_BOUNDS"});
  assert.equal(visible().parts[1].location[0], 3);
  assert.ok(!button("apply").disabled && !get("kit-edit-status").classList.contains("is-error"));
  move(4);
  editor.endTransform();
  const interrupted = request();
  move(5);
  assert.ok(editor.cancelTransform());
  assert.equal(visible().parts[1].location[0], 4);
  assert.ok(button("apply").disabled);
  const resumed = request();
  assert.deepEqual(resumed.changes, interrupted.changes);
  await interrupted.reply({error:"KIT_OUT_OF_BOUNDS"});
  assert.equal(visible().parts[1].location[0], 4);
  await resumed.reply();
  assert.ok(!button("apply").disabled);
  move(6);
  editor.close();
  editor.endTransform();
  assert.equal(editor.getTransform(), null);
  assert.deepEqual(visible(), kit);
  assert.equal(commits.length, 0);
  noRequest();
}

async function checkRejectedDrag(hasPreview) {
  const {editor,host,part,pick,button,input,get,visible,request,noRequest,commits,syncs} = fixture();
  pick();
  const original = structuredClone(host);
  if (hasPreview) {
    input("color", "#112233");
    input("rotation-z", 15);
    await request().reply();
  }
  const prior = structuredClone(visible());
  const previousX = get("kit-location-x").value;
  const apply = button("apply");
  const queuedClick = apply.onclick;
  assert.equal(apply.disabled, !hasPreview);
  assert.ok(editor.beginTransform());
  editor.updateTransform("location", [500,...part.location.slice(1)]);
  assert.equal(visible().parts[1].location[0], 500);
  assert.ok(apply.disabled);
  queuedClick(); // A queued handler must also be safe if it bypasses the disabled button.
  button("reset").onclick();
  button("sync").onclick();
  assert.ok(editor.isDirty() && button("sync").disabled);
  assert.deepEqual(syncs, []);
  assert.equal(visible().parts[1].location[0], 500);
  assert.equal(commits.length, 0);
  editor.endTransform();
  const pending = request();
  queuedClick();
  assert.equal(commits.length, 0);
  await pending.reply({error:"KIT_OUT_OF_BOUNDS"});
  assert.ok(get("kit-edit-status").classList.contains("is-error"));
  assert.deepEqual(visible(), prior);
  assert.deepEqual(editor.getTransform().part, prior.parts[1]);
  assert.equal(get("kit-location-x").value, previousX);
  assert.equal(editor.isDirty(), hasPreview);
  assert.equal(button("sync").disabled, hasPreview);
  assert.equal(apply.disabled, !hasPreview);
  assert.deepEqual(host, original);
  noRequest();
  if (hasPreview) {
    apply.click();
    assert.equal(commits.length, 1);
    assert.deepEqual(host.kit_blueprint.parts[1].location, original.kit_blueprint.parts[1].location);
    assert.deepEqual(host.kit_blueprint.parts[1].material.color, [17/255,34/255,51/255]);
    assert.deepEqual(editor.getTransform().part.rotation, [0,0,15]);
  }
}

async function checkConsecutiveRejectedDrags() {
  const f = fixture();
  f.pick();
  f.input("color", "#00ff00");
  await f.request().reply();
  const validated = structuredClone(f.visible());
  const originalX = f.get("kit-location-x").value;
  const drag = x => {
    assert.ok(f.editor.beginTransform());
    f.editor.updateTransform("location", [x,...f.part.location.slice(1)]);
    f.editor.endTransform();
    return f.request();
  };
  const first = drag(400);
  const last = drag(500);
  await first.reply({error:"KIT_OUT_OF_BOUNDS"});
  assert.equal(f.visible().parts[1].location[0], 500);
  await last.reply({error:"KIT_OUT_OF_BOUNDS"});
  f.noRequest(); // X=400 never passed validation and must not be retried as a fallback.
  assert.deepEqual(f.visible(), validated);
  assert.equal(f.get("kit-location-x").value, originalX);
  assert.equal(f.get("kit-color").value, "#00ff00");
  assert.ok(f.editor.isDirty() && !f.button("apply").disabled);
  f.button("apply").click();
  assert.equal(f.commits.length, 1);
  assert.deepEqual(f.host.kit_blueprint.parts[1].location, f.part.location);
  assert.deepEqual(f.host.kit_blueprint.parts[1].material.color, [0,1,0]);
}

async function checkExpandedTransform() {
  const f = fixture();
  f.pick();
  f.input("location-x", 11);
  await f.request().reply({expanded:true});
  const checkDisplayedPart = x => {
    const shown = f.visible().parts[1];
    assert.equal(shown.location[0], x);
    assert.equal(f.editor.getSelectedPart().part_id, shown.part_id);
    assert.deepEqual(f.editor.getTransform().part, shown);
  };
  checkDisplayedPart(11);
  assert.ok(f.editor.beginTransform());
  checkDisplayedPart(11); // Before the first pointermove the gizmo still belongs to the visible piece.
  f.editor.updateTransform("location", [13,...f.part.location.slice(1)]);
  checkDisplayedPart(13);
  assert.ok(f.editor.cancelTransform());
  checkDisplayedPart(11);
  assert.equal(f.editor.getSelectedPart().part_id, "piece1");
  f.noRequest();
}

const original = {setTimeout, clearTimeout};
globalThis.setTimeout = fn => { timers.add(fn); return fn; };
globalThis.clearTimeout = fn => timers.delete(fn);
try {
  {
    const {editor,host,studio,kit,other} = fixture();
    studio.sketch.primitives[2].x = 12;
    editor.changed();
    assert.deepEqual(editor.getSceneKits(studio.sketch), [kit], "Keep unaffected meshes during compile");
    editor.compiled([kit, other]);
    host.x = 200;
    editor.changed();
    const opening = editor.open(host);
    studio.selectedItem.id = "b";
    await opening;
    assert.ok(!editor.isOpen(), "Late compilation cannot reselect the previous entity");
    assert.equal(studio.selectedItem.id, "b");
  }
  {
    const {editor,studio,sketch,kit,other,part,host,member,proposal,get,input,button,request,visible,commits,syncs} = fixture();
    const before = structuredClone(sketch);
    studio.selectedItem.id = member.id;
    await editor.open(member);
    assert.equal(studio.selectedItem.id, host.id);
    assert.equal(editor.focusKitUid(), "A");
    const picker = get("kit-part");
    assert.equal(picker.value, "base");
    picker.value = "column";
    picker.onchange();
    assert.equal(get("kit-color").value, "#336699");
    assert.equal(get("kit-size-x").value, "18.1235");
    input("size-y", 19);
    input("location-x", -4);
    input("color", "#ff0088");
    assert.ok(button("sync").disabled && button("apply").disabled);
    const pending = request();
    assert.deepEqual(pending.changes, {
      size:[part.size[0],19,part.size[2]], location:[-4,...part.location.slice(1)], color:"#ff0088",
    });
    assert.equal(visible(), kit);
    await pending.reply({expanded:true});
    assert.equal(visible(), pending.next);
    assert.equal(editor.isDirty(), true);
    assert.equal(visible(structuredClone(sketch)), kit, "Only this canvas should display the tentative mesh");
    proposal.sketch = structuredClone(sketch);
    proposal.kit = structuredClone(kit);
    assert.equal(visible(proposal.sketch), proposal.kit);
    button("apply").click();
    proposal.sketch = null;
    assert.ok(editor.getSceneKits(sketch).includes(other));
    assert.deepEqual(sketch, before);
    assert.equal(commits.length, 0);
    assert.match(get("kit-edit-status").textContent, /拆/);
    assert.equal(editor.getSelectedPart().part_id, "piece1");
    studio.executing = true;
    button("apply").click();
    studio.executing = false;
    assert.equal(commits.length, 0);
    const apply = button("apply");
    apply.click();
    apply.click();
    assert.equal(commits.length, 1, "A detached panel must not apply the edit twice");
    assert.equal(editor.isDirty(), false);
    assert.equal(commits[0].meta.skipAutoExec, true);
    assert.deepEqual(host.kit_blueprint.parts[1].size, pending.changes.size);
    assert.deepEqual(host.kit_blueprint.parts[1].material.color, [1,0,136/255]);
    assert.deepEqual(sketch.primitives.slice(1), before.primitives.slice(1));
    assert.equal(visible(), pending.next);
    assert.ok(editor.getSceneKits(sketch).includes(other));
    assert.equal(get("kit-part").value, "piece1");
    assert.equal(editor.focusKitUid(), "A");
    assert.ok(button("apply").disabled && !button("sync").disabled);
    assert.deepEqual(syncs, []);
    button("sync").click();
    assert.deepEqual(syncs, ["A"]);
  }

  {
    const {editor,kit,host,member,ref,pick,get,input,button,visible,request,commits} = fixture();
    member.lock = "locked";
    assert.equal(editor.select(ref), false);
    delete member.lock;
    host.hidden = true;
    assert.equal(editor.select(ref), false);
    delete host.hidden;
    pick();
    for (const value of ["", "0.09"]) {
      input("size-x", value);
      assert.ok(button("apply").disabled && get("kit-edit-status").classList.contains("is-error"));
      assert.equal(timers.size, 0);
    }
    input("size-x", 25);
    button("reset").click();
    assert.equal(timers.size, 0);
    input("color", "#00ff00");
    const old = request();
    assert.deepEqual(old.changes, {color:"#00ff00"});
    input("color", "#ff0000");
    const fresh = request();
    await fresh.reply();
    await old.reply();
    assert.equal(visible(), fresh.next);
    member.lock = "locked";
    button("apply").click();
    assert.equal(commits.length, 0);
    delete member.lock;
    button("reset").click();
    assert.equal(visible(), kit);
    assert.equal(get("kit-color").value, "#336699");
    assert.equal(get("kit-size-x").value, "18.1235");
    assert.ok(button("reset").disabled && button("apply").disabled && !button("sync").disabled);
  }

  for (const cancel of [
    f => f.button("reset").click(),
    f => { f.editor.close(); f.pick(); },
    f => { f.get("kit-part").value = "base"; f.get("kit-part").onchange(); },
    f => { f.studio.rev++; },
    f => { f.studio.selectedItem.id = "b"; },
    f => { f.member.lock = "locked"; },
    f => { f.editor.changed(); f.editor.compiled([f.kit,f.other]); f.pick(); },
  ]) {
    const f = fixture();
    f.pick();
    f.input("location-y", 5);
    const late = f.request();
    cancel(f);
    await late.reply();
    assert.equal(f.visible(), f.kit, "Stale response after " + cancel);
    assert.ok(f.button("apply").disabled);
    assert.equal(f.commits.length, 0);
  }

  for (const invalid of [
    {error:"KIT_OUT_OF_BOUNDS"},
    {mutate:patch => { patch.ops[0].id = "b"; }},
    {mutate:patch => { patch.edited_part_id = "base"; }},
    {mutate:patch => { patch.ops.push(patch.ops[0]); }},
    {mutate:patch => { patch.ops[0].fields.kit_blueprint.entity_uid = "B"; }},
    {mutate:(_,next) => { next.member_ids = ["h","b"]; }},
  ]) {
    const f = fixture();
    f.pick();
    f.input("size-y", 20);
    await f.request().reply(invalid);
    assert.ok(f.button("apply").disabled && f.get("kit-edit-status").classList.contains("is-error"));
    assert.equal(f.visible(), f.kit);
    assert.equal(f.commits.length, 0);
  }
  await checkTransforms();
  await checkTransformCancellation();
  await checkTransformRace();
  await checkRejectedDrag(false);
  await checkRejectedDrag(true);
  await checkConsecutiveRejectedDrags();
  await checkExpandedTransform();
  assert.equal(timers.size, 0);
  console.log("Kit editor transforms, precision, isolated preview, commit, reset and stale-response checks passed");
} finally {
  Object.assign(globalThis, original);
}
