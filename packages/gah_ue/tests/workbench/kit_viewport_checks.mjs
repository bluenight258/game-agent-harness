// node tests/workbench/kit_viewport_checks.mjs
import assert from "node:assert/strict";
import { createViewport3D } from "../../src/ue_harness/workbench/static/studio/viewport3d.mjs";
import { createVisibility } from "../../src/ue_harness/workbench/static/studio/visibility.mjs";
import { sceneKits, visibleParts, meshHit, localPoint, uePoint, prismMesh } from "../../src/ue_harness/workbench/static/studio/kit_scene.mjs";

const noop = () => {};
const width=500,height=400;
const canvas = {width,height, getBoundingClientRect:()=>({left:0,top:0,width,height})};
let pixels;
const ctx = {canvas, save:noop,restore:noop,setTransform:noop,fillRect:noop,beginPath:noop,
  moveTo:noop,lineTo:noop,closePath:noop,stroke:noop,fill:noop,
  getImageData:()=>({width,height,data:new Uint8ClampedArray(width*height*4)}),
  putImageData:img=>{pixels=img.data;}};
canvas.getContext=()=>ctx;
const environment={document:globalThis.document,window:globalThis.window};
globalThis.document={body:{dataset:{}},querySelectorAll:()=>[],createElement:()=>({getContext:()=>null})};
globalThis.window={devicePixelRatio:1,clearTimeout,requestAnimationFrame:fn=>fn()};

try {
  const host={kind:"custom",id:"host",entity_uid:"A",x:70,y:30,width_cm:220,depth_cm:150,height_cm:250,floor_id:"one"};
  const member={...host,id:"member",y:150};
  const base={...host,kind:"cover",id:"base",entity_uid:"B",width_cm:340,depth_cm:240,height_cm:20};
  const sketch={mode:"topdown_xy",origin_cm:[1000,-800,40],active_floor_id:"one",
    floors:[{id:"one",elevation_cm:200},{id:"two",elevation_cm:610}],primitives:[host,member,base]};
  const sphere={part_id:"orb",shape:"sphere",location:[0,0,100],size:[100,100,100],color:[1,0,0],rotation:[0,0,0]};
  const post={...sphere,part_id:"post",shape:"cylinder",location:[0,110,80],size:[50,50,80],color:[0,1,0]};
  const kit={host_id:"host",entity_uid:"A",member_ids:["member","host"],anchor:[1030,-730,240],parts:[sphere,post]};
  const original=JSON.stringify([sketch,kit]);
  const studio={sketch,sketchRevision:1,view3d:{floorFilter:"all",yawDeg:0,pitchDeg:90,zoom:1},
    liveVp:{open:true,mode:"orbit",frameSeq:0,orbit:{yaw_deg:0,pitch_deg:-90,distance_cm:1300,target:[1030,-730,340]}}};
  const visibility=createVisibility(studio);
  const image={hidden:false,classList:{add(){image.hidden=true;},remove(){image.hidden=false;}}};
  let picked, selected, focus, force=true, floorEnabled=false, requestCount=0, resolveRequest;
  const events={}, captures=new Set(), ends=[];
  const stage={
    addEventListener:(type,fn)=>{events[type]=fn;},focus:noop,classList:{add:noop,remove:noop},
    setPointerCapture:id=>captures.add(id), hasPointerCapture:id=>captures.has(id),
    releasePointerCapture(id) {
      captures.delete(id);
      events.lostpointercapture({type:"lostpointercapture",pointerId:id});
    },
  };
  const send=(type,options={})=>{
    const event={type,pointerId:7,button:0,clientX:250,clientY:224,
      preventDefault(){this.prevented=true;},stopPropagation(){this.stopped=true;},...options};
    events[type](event);
    return event;
  };
  let gizmoCamera=null, dragging=null, hovers=0, leaves=0, moves=0;
  const kitGizmo={
    draw(context,camera,sk) {
      assert.equal(context,ctx);
      assert.equal(sk,sketch);
      gizmoCamera=camera;
    },
    clear(){gizmoCamera=null;},
    dragging:()=>dragging!==null,
    pointerDown(ev,target) {
      assert.equal(target,canvas);
      if (!gizmoCamera || ev.clientX!==250) return false;
      dragging=ev.pointerId;
      return true;
    },
    pointerMove(ev,target) {
      assert.equal(target,canvas);
      if (dragging===null) hovers++;
      else { assert.equal(ev.pointerId,dragging); moves++; }
      return true;
    },
    pointerEnd(ev,target) {
      assert.equal(target,canvas);
      if (dragging!==null) ends.push(ev.type);
      dragging=null;
    },
    leave(){leaves++;},
  };
  const viewport = createViewport3D({
    studio,visibility,kitGizmo,invalidateCanvasRectCache:noop,renderCanvas:noop,
    $:id=>({"studio-live-3d-canvas":canvas,"ue-live-vp-img":image,"ue-live-vp-stage":stage})[id],
    getActiveParams:()=>({floor_enabled:floorEnabled}),getSortedFloors:s=>s.floors,getFallbackFloorId:()=>"one",
    getActiveFloor:s=>s.floors.find(f=>f.id===s.active_floor_id),belongsToFloor:(p,id)=>p.floor_id===id,
    sanitizeHexColor:(_,fallback)=>fallback,getCanvasPalette:()=>({}),simplifyPoints2D:pts=>pts,
    proposal:{hasActiveProposal:()=>false,getPreviewSketch:()=>null},findSelectedRecord:()=>selected ? host : null,
    selectPreviewItem:(owner,list,event)=>{picked={owner,list,event};},getSceneKits:()=>[kit],
    getSelectedPart:()=>selected,forceLocalParts:()=>force,focusKitUid:()=>focus,
    apiJson:()=>{requestCount++; return new Promise(resolve=>{resolveRequest=resolve;});},
  });
  viewport.bindViewportEvents();
  const render=()=>viewport.renderDocked3dPreviewCanvas();
  const pixel=(x,y)=>Array.from(pixels.slice((y*width+x)*4,(y*width+x+1)*4));
  function pick(x=250,y=224,alt=false) { picked=null; viewport.pickPreviewAt(canvas,x,y,alt); return picked; }

  render();
  const scene=studio.cache3dData;
  assert.equal(scene.bakedBoxes.length,3);
  assert.equal(scene.labels3d.length,0);
  assert(!scene.bakedBoxes.some(b=>b.owner===member));
  const orb=scene.bakedBoxes.find(b=>b.kitPart?.part_id==="orb");
  assert.deepEqual(orb.bounds.center,[70,30,300]);
  assert.equal(orb.owner,host);
  assert.deepEqual(pick().event.kitPart,{entity_uid:"A",part_id:"orb"});
  assert.equal(picked.owner,host);
  assert.deepEqual(picked.list,[host,base]);
  assert.deepEqual(pick(250,224,true).list,[host,base]);
  assert(!("kitPart" in picked.event));
  assert.equal(pick(287,261).owner,base,"empty corner of sphere bounds must pick through");
  assert.equal(pick(343,224).event.kitPart.part_id,"post");
  const before=pixel(250,224), other=pixel(343,224);
  assert(before[0]>180 && before[1]===0);
  assert(other[1]>180 && other[0]===0);
  selected={entity_uid:"A",part_id:"orb"};
  render();
  assert.equal(scene,studio.cache3dData,"selection should not rebuild geometry");
  assert.deepEqual(pixel(250,224),before,"sphere material must not be tinted");
  assert.deepEqual(pixel(343,224),other,"highlight must not spread to a sibling");
  const gold = (x,y) => {
    const [r,g,b]=pixel(x,y);
    return r>225 && g>175 && b<140;
  };
  const rim = (cx,r) => {
    let count=0;
    for (let x=cx-r; x<=cx+r; x++) for (let y=224-r; y<=224+r; y++) {
      if (gold(x,y)) count++;
    }
    return count;
  };
  assert(rim(250,48)>250 && !rim(250,21),"gold silhouette only at the sphere rim");
  assert(!rim(343,27),"no edge on unselected sibling");
  selected={entity_uid:"A",part_id:"post"};
  render();
  assert.deepEqual(pixel(343,224),other,"cap material must not be tinted");
  assert(rim(343,27)>100 && !rim(343,13),"cylinder cap needs a clear, narrow outline");
  const originalPost=kit.parts[1];
  kit.parts[1]={...post,shape:"box",color:[.09,.09,.09]};
  viewport.invalidate3dCache();
  selected=null;
  render();
  const dark=pixel(343,224);
  selected={entity_uid:"A",part_id:"post"};
  render();
  assert.deepEqual(pixel(343,224),dark,"no brown cast on neutral box materials");
  assert(rim(343,27)>100 && !rim(343,13));
  kit.parts[1]=originalPost;
  kit.parts[0]={...sphere,shape:"cone",color:[.14,.14,.14]};
  studio.liveVp.orbit.pitch_deg=-26;
  selected=null;
  viewport.invalidate3dCache();
  render();
  const cone=pixel(250,224);
  selected={entity_uid:"A",part_id:"orb"};
  render();
  assert.deepEqual(pixel(250,224),cone,"cone material must retain lighting at grazing angles");
  assert(rim(250,48)>90 && !rim(250,8));
  kit.parts[0]=sphere;
  studio.liveVp.orbit.pitch_deg=-90;
  viewport.invalidate3dCache();
  selected=null;

  visibility.apply("ghost",[host]);
  render();
  assert.equal(pick().owner,base);
  assert.equal(studio.cache3dData.bakedBoxes.filter(b=>b.ghost).length,2);
  visibility.reset();
  visibility.apply("isolate",[base]);
  render();
  assert.equal(pick().owner,base);
  visibility.reset();
  visibility.apply("hide",[host]);
  render();
  assert.equal(studio.cache3dData.bakedBoxes.length,1);
  visibility.reset();
  visibility.apply("cut",[],260);
  render();
  assert.equal(pick().event.kitPart.part_id,"orb");
  assert.equal(studio.cache3dData.bakedBoxes.find(b=>b.kitPart).bounds.hi[2],260);
  assert.equal(pick(283,224).owner,base);
  visibility.apply("cut",[],245);
  render();
  assert.equal(pick().owner,base);
  visibility.reset();
  studio.view3d.floorFilter="active";
  sketch.active_floor_id="two";
  render();
  assert.equal(pick().owner,null);
  sketch.active_floor_id="one";
  studio.view3d.floorFilter="all";
  render();

  const wall={...base,id:"wall",entity_uid:"C",z_cm:180};
  sketch.primitives.push(wall);
  viewport.invalidate3dCache();
  render();
  assert.equal(pick().owner,wall,"opaque solids must occlude Kit parts");
  assert(!("kitPart" in picked.event));
  assert.deepEqual(picked.list,[wall,host,base]);
  assert.notDeepEqual(pixel(250,224),before);
  sketch.primitives.pop();
  viewport.invalidate3dCache();
  render();
  const cap={...post,location:[0,0,190]};
  for (const order of [[cap,sphere],[sphere,cap]]) {
    kit.parts=order;
    viewport.invalidate3dCache();
    render();
    assert.equal(pick().event.kitPart.part_id,"post","nearest part wins regardless of draw order");
    assert.deepEqual(picked.list,[host,base],"members with the same host appear once in the overlap menu");
    assert(pixel(250,224)[1]>180 && pixel(250,224)[0]===0);
  }
  kit.parts=[sphere,post];
  floorEnabled=true;
  sketch.primitives.push({...base,id:"second",floor_id:"two",entity_uid:"D",x:210,width_cm:20});
  viewport.invalidate3dCache();
  render();
  assert.equal(pick().owner,null,"generated slab is opaque but unselectable");
  assert.deepEqual(pick(250,224,true).list,[],"the overlap menu must stop at the floor slab");
  floorEnabled=false;
  sketch.primitives.pop();
  viewport.invalidate3dCache();
  render();
  focus="A";
  render();
  assert.equal(pick(190,224).owner,host,"close-up fits entity around its own center");
  studio.liveVp.orbit.target[1]+=70;
  render();
  assert.equal(pick(190,224).owner,base,"orbit pan still moves a close-up");
  studio.liveVp.orbit.target[1]-=70;
  selected={entity_uid:"A",part_id:"post"};
  render();
  assert.equal(gizmoCamera.width,width);
  assert.equal(gizmoCamera.height,height);
  assert(send("pointermove").stopped && hovers===1);
  send("pointerleave");
  assert.equal(leaves,1);
  const orbitBefore=JSON.stringify(studio.liveVp.orbit);
  const cameraBefore=gizmoCamera;
  picked=null;
  assert(send("pointerdown",{shiftKey:true,pointerType:"touch"}).stopped);
  assert(captures.has(7) && !studio.liveVp.orbitDrag,"Shift snaps on a handle instead of panning");
  assert(send("pointerdown",{pointerId:9}).stopped);
  send("pointermove",{pointerId:9});
  send("pointerup",{pointerId:9});
  assert.equal(moves,0);
  assert.equal(dragging,7);
  assert(send("wheel",{deltaY:10}).prevented);
  send("pointermove",{clientX:300});
  assert.equal(moves,1);
  kit.parts[1]={...post,location:[0,920,180],size:[100,120,190]};
  viewport.invalidate3dCache();
  render();
  assert.deepEqual(gizmoCamera,cameraBefore,"gizmo drag must not move the camera");
  send("pointerup",{clientX:300});
  assert(!captures.size && dragging===null);
  assert.deepEqual(ends,["pointerup"],"lost capture after release must not submit twice");
  render();
  assert.deepEqual(gizmoCamera,cameraBefore,"the edited preview must keep the original close-up bounds");
  assert.equal(JSON.stringify(studio.liveVp.orbit),orbitBefore);
  kit.parts[1]=post;
  viewport.invalidate3dCache();
  render();
  for (const end of ["pointercancel","lostpointercapture"]) {
    send("pointerdown");
    send(end);
    send("pointerup");
    assert.equal(ends.at(-1),end);
    assert(!captures.size && !studio.liveVp.orbitDrag);
  }
  send("pointerdown");
  dragging=null; // Esc or blur is handled by the gizmo, then the browser releases the pointer.
  send("pointerup");
  assert.equal(picked,null,"a cancelled or released gizmo must not click through");
  send("pointerdown");
  dragging=null; // A blur can also lose the pointerup entirely.
  const previousHovers=hovers;
  send("pointermove",{buttons:0});
  assert(!captures.size && hovers===previousHovers+1,"hover recovers after a missing release");
  assert.equal(picked,null);
  send("pointerdown",{shiftKey:true,clientX:150});
  assert.equal(studio.liveVp.orbitDrag.mode,"pan","Shift pans away from handles");
  send("pointerup",{clientX:150});
  send("pointerdown",{altKey:true});
  send("pointerup",{altKey:true});
  assert(picked.event.altKey && !picked.event.kitPart,"Alt retains the existing overlap menu");
  for (const mode of ["hide","ghost","cut"]) {
    visibility.apply(mode,[host],235);
    render();
    assert.equal(gizmoCamera,null,"a hidden part cannot leave an active handle");
    visibility.reset();
  }
  member.lock="locked";
  render();
  assert.equal(gizmoCamera,null,"a locked member makes the whole group read-only");
  delete member.lock;
  studio.liveVp.mode="preset";
  render();
  const presetBefore=gizmoCamera;
  kit.parts[1]={...post,location:[0,950,100]};
  viewport.invalidate3dCache();
  render();
  assert.deepEqual(gizmoCamera,presetBefore,"preset focus cannot reframe on a tentative edit");
  viewport.beginOrbit();
  studio.liveVp.orbit.target[1]+=10;
  render();
  assert.equal(gizmoCamera.origin[0],presetBefore.origin[0]+10,"first pan delta survives preset-to-orbit transition");
  kit.parts[1]=post;
  viewport.invalidate3dCache();
  studio.liveVp.orbit.target=[1030,-730,340];
  selected=null;
  focus=null;
  render();
  assert.equal(gizmoCamera,null);
  assert.equal(pick().owner,host);

  const elevation={...sketch,mode:"elevation_xz"};
  for (const sk of [sketch,elevation]) {
    assert.deepEqual(uePoint(sk,localPoint(sk,kit.anchor)),kit.anchor);
    const rotated={...post,shape:"box",rotation:[44,30,85]};
    const meshes=sceneKits(sk,[{...kit,parts:[rotated]}],()=>true).meshes;
    assert.deepEqual(meshes[0].bounds.center,sk===sketch?[180,30,280]:[30,180,280]);
    const clipped=visibleParts(meshes,{mode:()=>"",cut:280})[0];
    assert.equal(clipped.bounds.hi[2],280);
    assert.equal(meshHit(clipped,[...clipped.bounds.center.slice(0,2),380],[0,0,-100],.08,6),1);
  }
  const l=[[0,0],[5,0],[5,1],[1,1],[1,5],[0,5]];
  const prism=prismMesh({botPts:l.map(p=>[...p,0]),topPts:l.map(p=>[...p,1]),sides:[]});
  assert.equal(meshHit(prism,[3,3,4],[0,0,-4],.08,6),Infinity);
  assert.equal(meshHit(prism,[.5,3,4],[0,0,-4],.08,6),.75);
  assert.equal(JSON.stringify([sketch,kit]),original);

  studio.backendMode="ue5_live";
  studio.rcOnline=true;
  studio.liveVp.ueFrameFresh=true;
  await viewport.requestLiveViewportFrame("hd",{forceFetch:true});
  assert.equal(requestCount,0);
  assert(image.hidden && !studio.liveVp.ueFrameFresh);
  force=false;
  const pending=viewport.requestLiveViewportFrame("hd");
  assert.equal(requestCount,1);
  force=true;
  render();
  resolveRequest({ok:true,data:{ok:true,data_url:"data:image/png;base64,AAAA"}});
  await pending;
  assert(image.hidden && !studio.liveVp.ueFrameFresh,"late UE still cannot obscure selectable parts");
  selected={entity_uid:"A",part_id:"orb"};
  render();
  assert(gizmoCamera);
  force=false;
  const photo=viewport.requestLiveViewportFrame("hd");
  resolveRequest({ok:true,data:{ok:true,data_url:"data:image/png;base64,AAAA"}});
  await photo;
  assert(!image.hidden && studio.liveVp.ueFrameFresh);
  assert.equal(gizmoCamera,null,"the real UE photo has no local gizmo hit targets");
  force=true;
  render();
  send("pointerdown");
  viewport.setDocked3dVisible(false);
  assert(!captures.size && !gizmoCamera && ends.at(-1)==="pointercancel");
  console.log("Kit scene projection, depth, visibility, picking and gizmo gestures passed");
} finally {
  for (const [name,value] of Object.entries(environment)) {
    if (value===undefined) delete globalThis[name];
    else globalThis[name]=value;
  }
}
