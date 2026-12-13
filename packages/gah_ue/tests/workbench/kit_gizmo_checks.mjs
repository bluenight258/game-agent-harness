// Exercise the real handle geometry independently of a particular WebGL device.
import assert from "node:assert/strict";
import { createKitGizmo, hitGizmo, projectGizmo, turnPart } from "../../src/ue_harness/workbench/static/studio/kit_gizmo.mjs";
import { partOrientation } from "../../src/ue_harness/workbench/static/studio/sculpt_view.mjs";

const close = (a,b) => assert.ok(Math.abs(a-b)<1e-7, a+" != "+b);
const vector = (a,b) => a.forEach((x,i) => close(x,b[i]));
const xyz = [[1,0,0],[0,1,0],[0,0,1]];
for (const initial of [[0,0,0],[13,-52,77],[-15,90,33],[10,-90,170]]) {
  for (const axis of [0,1,2]) for (const delta of [0,90,-45,360,755]) {
    const original = partOrientation(initial);
    const expected = partOrientation(xyz[axis].map(v => v*delta));
    const actual = partOrientation(turnPart(initial,axis,delta));
    for (const v of xyz) vector(actual(v), expected(original(v)));
  }
}
const camera = {width:640,height:480,scale:2,distance:1000,origin:[0,0,0],
  right:[1,0,0],up:[0,1,0],eye:[0,0,1],cx:320,cy:240};
const sketch = {mode:"topdown_xy",origin_cm:[120,-25,10]};
const part = {location:[0,0,20],size:[20,30,40],rotation:[0,0,0]};
const target = {mode:"location",anchor:[120,-25,-10],ref:{part_id:"cap"},part};
function projected() {return projectGizmo(camera,sketch,target);}
function axis(i) {return projected().handles.find(h => h.axis===i);}
vector(projected().center,[320,240]);
vector(axis(0).dir,[0,-1]);
vector(axis(1).dir,[1,0]);
assert.ok(projected().handles.every(h=>h.speed>0), "Straight-on axis remains usable");
target.mode = "size";
part.rotation = [0,0,90];
vector(axis(0).dir,[1,0]);
vector(axis(1).dir,[0,1]);
sketch.mode = "elevation_xz";
vector(axis(0).dir,[0,-1]);
part.rotation = [0,0,0];
sketch.mode = "topdown_xy";
const t = Math.sqrt(.5);
const oblique = {...camera,right:[t,-t,0],up:[.5,.5,t],eye:[-.5,-.5,t]};
for (const mode of ["rotation","location","size"]) {
  target.mode=mode;
  for (const view of [camera,oblique]) {
    const frame = projectGizmo(view,sketch,target);
    for (const handle of frame.handles) {
      assert.equal(hitGizmo(frame,handle.label)?.axis,handle.axis);
      assert.equal(hitGizmo(frame,[10,15]),null);
    }
  }
}
assert.equal(projectGizmo({...camera,origin:[0,0,-1001]},sketch,target),null);
const events = [];
const api = {getTransform:()=>target,beginTransform:()=>true,
  updateTransform(key,values){events.push([key,values]);return true;},
  endTransform(){events.push("up");},cancelTransform(){events.push("cancel");}};
const gizmo = createKitGizmo(()=>api,()=>{});
const rect = {left:40,top:55,width:320,height:240};
const canvas = {getBoundingClientRect:()=>({...rect}),parentElement:{style:{}}};
const ctx = new Proxy({measureText:()=>({width:64})},{get:(obj,k)=>obj[k]??(()=>{})});
function event([x,y],opts={}) {
  return {pointerId:44,button:0,clientX:40+x/2,clientY:55+y/2,...opts};
}
function begin(i) {
  gizmo.draw(ctx,camera,sketch);
  const h=axis(i);
  assert.ok(!gizmo.pointerDown(event(h.label,{altKey:true}),canvas));
  assert.ok(gizmo.pointerDown(event(h.label),canvas));
  assert.ok(gizmo.dragging());
  return h.label;
}
target.mode="location";
const [x,y]=begin(1);
rect.left = 64; // reflow after an error must not change the pointer delta
assert.equal(gizmo.pointerMove(event([x+50,y],{pointerId:45}),canvas),false);
gizmo.pointerMove(event([x+33,y],{shiftKey:true}),canvas);
assert.deepEqual(events.at(-1),["location",[0,15,20]]);
assert.ok(gizmo.cancel());
assert.ok(!gizmo.pointerEnd(event([x+30,y],{type:"pointerup"}),canvas));
assert.equal(events.at(-1),"cancel");
rect.left = 40;

target.mode="size";
const [sx,sy]=begin(0);
gizmo.pointerMove(event([sx,sy+200]),canvas);
assert.deepEqual(events.at(-1),["size",[.1,30,40]]);
gizmo.pointerEnd(event([sx,sy],{type:"lostpointercapture"}),canvas);
assert.equal(events.at(-1),"cancel");

target.mode="rotation";
const [rx,ry]=begin(2);
const [cx,cy]=projected().center;
const q=[cx-(ry-cy),cy+(rx-cx)];
gizmo.pointerMove(event(q),canvas);
vector(events.at(-1)[1],[0,0,90]);
gizmo.pointerEnd(event(q,{type:"pointerup"}),canvas);
assert.equal(events.at(-1),"up");
assert.equal(gizmo.dragging(),false);
assert.equal(canvas.parentElement.style.cursor,"");
console.log("Kit gizmo projection, hit areas, world rotation, local scale, snap and cancellation passed");
