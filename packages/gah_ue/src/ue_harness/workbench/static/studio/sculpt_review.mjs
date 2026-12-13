import { comparisonScenes, drawComparison, validPreview } from "./sculpt_view.mjs";

const shapeNames = {box:"长方体", cylinder:"圆柱", sphere:"球体", cone:"圆锥"};
const initialCamera = () => ({yaw:-.96, pitch:.47, zoom:1});
const clamp = (x,lo,hi) => Math.max(lo, Math.min(hi, x));

function node(tag, cls, text) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (text != null) item.textContent = text;
  return item;
}
function control(label, handler, cls="", title=label) {
  const button = node("button",cls,label);
  button.type = "button";
  button.title = title;
  button.setAttribute("aria-label",title);
  button.onclick = handler;
  return button;
}

// This dialog is a view of a pending proposal. It never owns a sketch or an
// execution path. The original proposal controller decides whether it is valid.
export function createSculptReview({geometry, generation, memberIds, name, onAccept, onDiscard, onRevise}) {
  if (!validPreview(geometry?.before) || !validPreview(geometry?.after)) return null;
  const dialog = node("dialog","sculpt-review");
  if (typeof dialog.showModal !== "function") return null;
  dialog.setAttribute("aria-label","精修预览");
  const {before,after} = geometry;
  const bounds = comparisonScenes(before,after);
  let angles = initialCamera(), mode = "both", selected, frame = 0, drag;
  const header = node("header");
  const title = node("section");
  title.append(node("h2","","精修预览"),node("span","sr-target",name));
  const close = control("×", () => dialog.close(), "sr-close", "收起预览，保留提案 (Esc)");
  header.append(title, close);
  const main = node("div","sr-main");
  const viewer = node("section","sr-viewer");
  const bar = node("div","sr-toolbar");
  const switcher = node("div","sr-switch");
  const panes = node("div","sr-panes");
  const zoomBar = node("div","sr-zoom");
  const percent = control("100%",reset,"sr-reset","重置视角和缩放");
  const less = control("−",() => zoom(1/1.2),"","缩小");
  const more = control("+",() => zoom(1.2),"","放大");
  zoomBar.append(less,percent,more);
  bar.append(switcher,zoomBar);
  const hint = node("div","sr-hint","拖动旋转 · 滚轮缩放 · 双击复位");
  viewer.append(bar,panes,hint);

  function paint() {
    frame = 0;
    if (!dialog.open) return;
    for (const [i,canvas] of canvases.entries()) {
      if (!canvas.parentElement.hidden) drawComparison(canvas, bounds, i, angles, selected);
    }
  }
  function repaint() {
    if (!frame && dialog.open) frame = requestAnimationFrame(paint);
  }
  function zoom(factor) {
    angles.zoom = clamp(angles.zoom*factor, .55, 3.5);
    less.disabled = angles.zoom <= .55;
    more.disabled = angles.zoom >= 3.5;
    percent.textContent = Math.round(angles.zoom*100)+"%";
    repaint();
  }
  function reset() {
    angles = initialCamera();
    zoom(1);
  }
  function orbit(dx,dy) {
    angles.yaw -= dx;
    angles.pitch = clamp(angles.pitch+dy, -1.5, 1.56);
    repaint();
  }
  function onKey(e) {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const action = {
      ArrowLeft:()=>orbit(-.14,0), ArrowRight:()=>orbit(.14,0),
      ArrowUp:()=>orbit(0,.14), ArrowDown:()=>orbit(0,-.14),
      "+":()=>zoom(1.2), "=":()=>zoom(1.2), "-":()=>zoom(1/1.2), "0":reset,
    }[e.key];
    if (typeof action === "function") { e.preventDefault(); action(); }
  }
  const canvases = ["修改前","精修方案"].map((label,i) => {
    const pane = node("figure");
    const canvas = node("canvas");
    canvas.tabIndex = 0;
    canvas.setAttribute("aria-label",label+"，方向键旋转，加减键缩放，数字零复位");
    canvas.onkeydown = onKey;
    canvas.onpointerdown = e => {
      if (e.button !== 0 || drag) return;
      canvas.setPointerCapture(e.pointerId);
      drag = {id:e.pointerId,x:e.clientX,y:e.clientY};
    };
    canvas.onpointermove = e => {
      if (drag?.id !== e.pointerId) return;
      orbit((e.clientX-drag.x)*.012,(e.clientY-drag.y)*.012);
      drag.x=e.clientX; drag.y=e.clientY;
    };
    canvas.onlostpointercapture = canvas.onpointercancel = canvas.onpointerup = e => {
      if (drag?.id === e.pointerId) drag = null;
    };
    canvas.ondblclick = reset;
    canvas.addEventListener("wheel",e => {
      if (e.ctrlKey || e.metaKey) return;
      e.preventDefault();
      zoom(Math.exp(clamp(-e.deltaY*.0014,-.2,.2)));
    },{passive:false});
    const caption = node("figcaption","",label);
    caption.append(node("span","",bounds.scenes[i].bakedBoxes.length+" 件"));
    pane.append(canvas,caption);
    panes.append(pane);
    return canvas;
  });
  const tabs = [["before","原造型"],["both","并排对比"],["after","新方案"]].map(([key,label]) => {
    const button = control(label,() => choose(key));
    switcher.append(button);
    return {button,key};
  });
  function choose(key) {
    mode = key;
    for (const tab of tabs) tab.button.setAttribute("aria-pressed",String(tab.key===mode));
    canvases[0].parentElement.hidden = mode==="after";
    canvases[1].parentElement.hidden = mode==="before";
    repaint();
  }

  const side = node("aside");
  const parts = node("div","sr-parts");
  const legend = node("div","sr-legend");
  const source = generation.generator==="model" ? generation.model : "本地模板";
  legend.append(node("strong","","方案部件 · "+after.length),
    node("span","",source + (generation.attempts>1 ? " · 已纠错" : "")));
  const buttons = after.map((part,i) => {
    const label = part.role || part.part_id || shapeNames[part.shape];
    const row = control("", () => {
      selected = selected===part ? null : part;
      buttons.forEach((b,index)=>b.setAttribute("aria-pressed",String(after[index]===selected)));
      if (selected && mode==="before") choose("both");
      repaint();
    },"sr-part","高亮部件 "+(i+1)+" "+label);
    row.setAttribute("aria-pressed","false");
    const swatch = node("span","sr-swatch");
    swatch.style.backgroundColor = "rgb("+part.color.map(v=>Math.round(v*255)).join(",")+")";
    swatch.title = "#"+part.color.map(v=>Math.round(v*255).toString(16).padStart(2,"0")).join("");
    const info = node("span");
    const kind = shapeNames[part.shape];
    info.append(node("b","",kind+(part.light ? " · 发光" : "")),
      node("small","",part.size.map(v=>Number(v.toFixed(1))).join(" × ")+" cm"));
    const key = node("span","sr-key",String(i+1).padStart(2,"0"));
    row.append(swatch,info,key);
    parts.append(row);
    return row;
  });
  const scope = node("div","sr-scope");
  const affected = memberIds.length > 1 ? "整组更新 · "+memberIds.length+" 个图元" : "仅更新所选实体";
  scope.append(node("strong","",affected),node("small","",memberIds.join("、")));
  side.append(legend,parts,scope);
  main.append(viewer, side);
  const footer = node("footer");
  const status = node("p","","仅预览几何和配色，尚未修改画板或 UE。");
  const actions = node("div","sr-actions");
  actions.append(control("放弃提案",onDiscard,"btn btn-ghost"));
  if (onRevise) actions.append(control("调整方案",onRevise,"btn btn-secondary"));
  actions.append(control("应用到画板",onAccept,"btn btn-primary"));
  footer.append(status,actions);
  dialog.append(header,main,footer);
  const resize = new ResizeObserver(repaint);
  function stop() {
    resize.disconnect();
    if (frame) cancelAnimationFrame(frame);
    frame = 0; drag = null;
  }
  dialog.onclose = () => { if (!dialog.open) stop(); };
  choose(mode);
  return {
    open() {
      if (!dialog.isConnected) document.body.append(dialog);
      if (!dialog.open) dialog.showModal();
      resize.observe(panes);
      canvases[mode==="after" ? 1 : 0].focus({preventScroll:true});
      repaint();
    },
    dispose() {
      stop();
      if (dialog.open) dialog.close();
      dialog.remove();
    },
  };
}
