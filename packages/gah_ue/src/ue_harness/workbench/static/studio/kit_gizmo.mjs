// The docked camera and all pointer math use CSS pixels. Its canvas already
// has the device-pixel transform; do not multiply the hit radius by DPR.
import { localPoint } from "./kit_scene.mjs";
import { partOrientation } from "./sculpt_view.mjs";

const basis = [[1,0,0],[0,1,0],[0,0,1]];
const colors = ["#ff6864","#67e19e","#68adff"];
const ink = "#101923";
const tau = 2*Math.PI;
const dot = (a,b) => a.reduce((s,x,i) => s+x*b[i],0);
const sub = (a,b) => a.map((x,i) => x-b[i]);
const add = (a,b,k=1) => a.map((x,i) => x+k*b[i]);
const mul = (a,k) => a.map(x => x*k);
const norm = v => Math.hypot(...v);
const distance = (a,b) => norm(sub(a,b));
const clamp = (v,lo,hi) => Math.max(lo,Math.min(hi,v));
const cross = (a,b) => a[0]*b[1]-a[1]*b[0];

function lineDistance(p,a,b) {
  const v = sub(b,a);
  return distance(p,add(a,v,clamp(dot(sub(p,a),v)/(dot(v,v)||1),0,1)));
}

// Compose a rotation about a *world* axis with the original UE orientation.
// Just incrementing a Euler component would rotate around a different axis
// when the part already has a non-zero pitch or yaw.
export function turnPart(rotation, axis, angle) {
  if (angle % 360 === 0) return rotation.slice();
  const delta = partOrientation(basis[axis].map(x => x*angle));
  const [x,y,z] = basis.map(partOrientation(rotation)).map(delta);
  const c = Math.hypot(x[0],x[1]);
  const pitch = Math.atan2(x[2],c);
  const roll = c > 1e-10 ? Math.atan2(-y[2],z[2]) : 0;
  const yaw = c > 1e-10 ? Math.atan2(x[1],x[0]) : Math.atan2(-y[0],y[1]);
  return [roll,pitch,yaw].map(n => Number((n*360/tau).toFixed(9)));
}

function placeLabels(handles) {
  // Place letters away from other handles, including edge-on projected rings.
  const used = [];
  for (const h of handles) {
    let best = -Infinity;
    const points = h.points;
    for (let i=0;i<points.length;i+=4) {
      const pt = points[i];
      let score = distance(pt,h.center)*.32;
      let gap = 48;
      for (const other of handles) {
        if (other === h) continue;
        for (let j=0;j<other.points.length;j+=4) gap = Math.min(gap,distance(pt,other.points[j]));
      }
      for (const label of used) gap = Math.min(gap,distance(pt,label)*.55);
      score += gap;
      if (score > best) { best = score; h.label = pt; }
    }
    used.push(h.label);
  }
}

export function projectGizmo(camera, sketch, target) {
  const {eye,right,up,origin,distance:dist,scale,cx,cy,width,height} = camera;
  const {part,anchor,mode} = target;
  const pivot = sub(localPoint(sketch,add(anchor,part.location)),origin);
  const depth = dist-dot(pivot,eye);
  if (depth <= Math.max(12,.08*dist) || !(scale>0)) return null;
  const zoom = scale*dist/depth;
  const plane = v => [dot(right,v),-dot(up,v)];
  const offset = mul(plane(pivot),zoom);
  const center = add([cx,cy],offset);
  if (center[0]<0 || center[0]>width || center[1]<0 || center[1]>height) return null;
  const radius = clamp(Math.min(width,height)*.16,48,88);
  const swap = v => sketch.mode === "elevation_xz" ? v : [v[1],v[0],v[2]];
  // In CSS pixels a move by t projects to v*t/(1-w*t). Its inverse is
  // used on drag so sensitivity stays calibrated at any camera distance.
  function projectAxis(ue) {
    const vector = swap(ue);
    const w = dot(eye,vector)/depth;
    return {v:add(mul(plane(vector),zoom),offset,w),w};
  }
  const handles = [];
  if (mode === "rotation") {
    for (let axis=0;axis<3;axis++) {
      // Roll and pitch use the opposite sign to yaw in Unreal coordinates.
      const a = projectAxis(basis[(axis+1)%3]);
      const b = projectAxis(mul(basis[(axis+2)%3],axis===2 ? 1 : -1));
      const r = Math.min(radius/zoom,depth*.35);
      const u = mul(a.v,r), v = mul(b.v,r);
      const points = [], back = [];
      for (let i=0;i<=80;i++) {
        const angle = i*tau/80, co = Math.cos(angle), si = Math.sin(angle);
        const d = r*(a.w*co+b.w*si);
        points.push(add(center,add(mul(u,co),v,si),1/(1-d)));
        back.push(d<0);
      }
      handles.push({axis,center,points,back,u,v,radius});
    }
    placeLabels(handles);
  } else {
    const axes = mode==="size" ? basis.map(partOrientation(part.rotation)) : basis;
    const ordered = axes.map((vector,axis) => ({axis,...projectAxis(vector)}))
      .sort((a,b) => norm(b.v)-norm(a.v));
    for (const {axis,v,w} of ordered) {
      let speed = norm(v);
      let dir = speed ? mul(v,1/speed) : [0,-1];
      // Straight down an axis there is no unique depth from a pointer.
      // Use a distinct screen direction at the same scale as the other axes.
      const headOn = speed < .16*zoom;
      if (headOn || handles.some(h => dot(dir,h.dir)>.94)) {
        const choices = [[0,-1],[1,0],[-1,0],[0,1]];
        const separation = d => Math.max(-1,...handles.map(h => dot(d,h.dir)));
        dir = choices.sort((a,b) => separation(a)-separation(b))[0];
        speed = zoom;
      }
      const tip = add(center,dir,radius);
      handles.push({axis,center,tip,dir,speed,w:headOn ? 0 : w,
        label:add(tip,dir,16),points:[add(center,dir,15),tip]});
    }
  }
  return {center,handles,mode,target,width,height};
}

export function hitGizmo(frame,point,touch=false) {
  if (!frame) return null;
  let nearest = null, best = touch ? 13 : 8;
  for (const h of frame.handles) {
    if (distance(point,h.label) <= (touch ? 17 : 11)) return h;
    for (let i=1;i<h.points.length;i++) {
      const gap = lineDistance(point,h.points[i-1],h.points[i]);
      if (gap < best) { nearest = h; best = gap; }
    }
  }
  return nearest;
}

function ringAngle(h,p) {
  const d = sub(p,h.center), det = cross(h.u,h.v);
  if (Math.abs(det)<h.radius*h.radius*.12 || norm(d)<5) return null;
  return Math.atan2(cross(h.u,d)/det,cross(d,h.v)/det);
}
function dragValues(d,p,snap) {
  const {handle:h,mode,start,part} = d;
  const along = sub(p,start);
  const axis = h.axis;
  let delta;
  if (mode==="rotation") {
    const angle = ringAngle(h,p);
    if (d.lastAngle === null) {
      // An edge-on ring appears as a line. Use travel along that line.
      const line = norm(h.u)>norm(h.v) ? h.u : h.v;
      delta = dot(line,along)/norm(line)*90/h.radius;
    } else {
      if (angle!==null) {
        const step = angle-d.lastAngle;
        d.travel += Math.atan2(Math.sin(step),Math.cos(step));
        d.lastAngle = angle;
      }
      delta = d.travel*360/tau;
    }
    delta = snap ? Math.round(delta/15)*15 : Math.round(delta*2)/2;
    return {values:turnPart(part.rotation,axis,delta),delta};
  }
  const px = dot(along,h.dir);
  delta = px/Math.max(.15*h.speed,h.speed+px*h.w);
  if (mode==="size") delta *= 2; // positive face moves around a fixed center
  delta = snap ? Math.round(delta/5)*5 : Math.round(delta*10)/10;
  const values = part[mode].slice();
  const next = values[axis]+delta;
  values[axis] = mode==="size" ? Math.max(.1,next) : next;
  return {values,delta:values[axis]-part[mode][axis]};
}

function drawHandles(ctx,frame,hot,drag) {
  const {center,mode,handles} = frame;
  ctx.save();
  ctx.lineCap = ctx.lineJoin = "round";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = "bold 11px system-ui, sans-serif";
  function circle(point,r,fill,border) {
    ctx.beginPath();
    ctx.arc(...point,r,0,tau);
    ctx.fillStyle = fill;
    ctx.fill();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = border;
    ctx.stroke();
  }
  const ordered = handles.slice().sort((a,b) => Number(a.axis===hot)-Number(b.axis===hot));
  for (const h of ordered) {
    const color = colors[h.axis], selected = hot===h.axis;
    const width = selected ? 4 : 2.6;
    ctx.globalAlpha = drag && !selected ? .38 : 1;
    function stroke() {
      ctx.lineWidth = width+2.5;
      ctx.strokeStyle = "#09131fd4";
      ctx.stroke();
      ctx.lineWidth = width;
      ctx.strokeStyle = color;
      ctx.stroke();
    }
    if (mode==="rotation") {
      for (const back of [true,false]) {
        ctx.globalAlpha = (drag && !selected ? .32 : 1)*(back ? .62 : 1);
        ctx.setLineDash(back ? [4,5] : []);
        ctx.beginPath();
        for (let i=1;i<h.points.length;i++) {
          if (h.back[i]!==back) continue;
          if (i===1 || h.back[i-1]!==back) ctx.moveTo(...h.points[i-1]);
          ctx.lineTo(...h.points[i]);
        }
        stroke();
      }
    } else {
      const {dir,tip} = h;
      ctx.beginPath();
      ctx.moveTo(...center);
      ctx.lineTo(...add(tip,dir,mode==="size" ? -3 : -9));
      stroke();
      ctx.beginPath();
      if (mode==="size") ctx.rect(tip[0]-6,tip[1]-6,12,12);
      else {
        const normal = [-dir[1],dir[0]];
        ctx.moveTo(...tip);
        for (const side of [-1,1]) ctx.lineTo(...add(add(tip,dir,-14),normal,side*6));
        ctx.closePath();
      }
      ctx.lineWidth = 1.8;
      ctx.strokeStyle = ink;
      ctx.fillStyle = color;
      ctx.fill();
      ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;
  circle(center,5,"#fbfdff",ink);
  for (const h of ordered) {
    const selected = h.axis===hot, color = colors[h.axis];
    circle(h.label,selected ? 11 : 9,selected ? color : ink,color);
    ctx.fillStyle = selected ? ink : color;
    ctx.fillText("XYZ"[h.axis],h.label[0],h.label[1]+.5);
  }
  if (drag) {
    const {delta,point,handle} = drag;
    const value = Number(delta.toFixed(2));
    const label = "XYZ"[handle.axis] + "   " + (value>0 ? "+" : "") + value +
      (mode==="rotation" ? "°" : " cm");
    const w = ctx.measureText(label).width+24;
    const x = clamp(point[0]+18,4,frame.width-w-4), y = clamp(point[1]-41,4,frame.height-30);
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x,y,w,26,6);
    else ctx.rect(x,y,w,26);
    ctx.fillStyle = ink;
    ctx.fill();
    ctx.fillStyle = colors[handle.axis];
    ctx.fillText(label,x+w/2,y+13);
  }
  ctx.restore();
}

export function createKitGizmo(editor, repaint) {
  let frame = null, drag = null, hot = null, stage = null;
  function cursor(value) {
    if (stage?.style) stage.style.cursor = value;
  }
  function leave() {
    if (drag || hot===null) return;
    hot = null;
    cursor("");
    repaint();
  }
  function clear() {
    frame = null;
    leave();
  }
  function reset() {
    drag = null;
    cursor("");
    stage = null;
    clear();
  }
  function draw(ctx,camera,sketch) {
    const target = editor()?.getTransform();
    if (!target) return clear();
    if (frame?.mode !== target.mode) leave();
    frame = projectGizmo(camera,sketch,target);
    if (frame) drawHandles(ctx,frame,hot,drag);
    else leave();
  }
  function pointer(ev,canvas) {
    // A status message can wrap above the viewport. Use the frame from
    // pointerdown for the whole gesture so a reflow never adds movement.
    const rect = drag?.rect || canvas.getBoundingClientRect();
    const ref = drag || frame;
    return [(ev.clientX-rect.left)*ref.width/rect.width,(ev.clientY-rect.top)*ref.height/rect.height];
  }
  function pointerDown(ev,canvas) {
    if (!frame || drag || ev.altKey || ev.button!==0) return false;
    const start = pointer(ev,canvas);
    const rect = canvas.getBoundingClientRect();
    const handle = hitGizmo(frame,start,ev.pointerType==="touch");
    const target = editor()?.getTransform();
    if (!handle || !target || target.ref!==frame.target.ref || target.mode!==frame.mode ||
        !editor().beginTransform()) return false;
    stage = canvas.parentElement;
    hot = handle.axis;
    drag = {handle,start,rect,point:start,id:ev.pointerId,mode:frame.mode,part:target.part,
      width:frame.width,height:frame.height,travel:0,delta:0,
      lastAngle:frame.mode==="rotation" ? ringAngle(handle,start) : null};
    cursor("grabbing");
    repaint();
    return true;
  }
  function pointerMove(ev,canvas) {
    if (!drag && !frame) return false;
    const point = pointer(ev,canvas);
    if (!drag) {
      const next = ev.altKey ? null : hitGizmo(frame,point,ev.pointerType==="touch")?.axis ?? null;
      if (next!==hot) {
        stage = canvas.parentElement;
        hot = next;
        cursor(hot===null ? "" : "grab");
        repaint();
      }
      return hot!==null;
    }
    if (ev.pointerId!==drag.id) return false;
    if (!drag.moved && distance(point,drag.start)<2) return true;
    drag.moved = true;
    drag.point = point;
    const {values,delta} = dragValues(drag,point,ev.shiftKey);
    drag.delta = delta;
    if (!editor().updateTransform(drag.mode,values)) cancel();
    return true;
  }
  function cancel() {
    if (!drag) return false;
    reset();
    editor()?.cancelTransform();
    return true;
  }
  function pointerEnd(ev,canvas) {
    if (!drag || ev.pointerId!==drag.id) return false;
    if (ev.type!=="pointerup") return cancel();
    if (Number.isFinite(ev.clientX) && Number.isFinite(ev.clientY)) pointerMove(ev,canvas);
    if (drag) {
      reset();
      editor().endTransform();
    }
    return true;
  }
  return {draw,clear,leave,pointerDown,pointerMove,pointerEnd,dragging:() => Boolean(drag),reset,cancel};
}
