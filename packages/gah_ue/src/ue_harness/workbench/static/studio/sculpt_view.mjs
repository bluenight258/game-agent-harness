import { drawSolidView } from "./solid_view.mjs";

const rad = Math.PI / 180;
const dot = (a, b) => a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
const unit = a => { const len = Math.hypot(...a); return a.map(x => x / len); };
const triple = a => Array.isArray(a) && a.length === 3 && a.every(Number.isFinite);

export function validPreview(parts) {
  return Array.isArray(parts) && parts.length > 0 && parts.length <= 512 && parts.every(p =>
    p && ["box", "sphere", "cylinder", "cone"].includes(p.shape) &&
    triple(p.location) && triple(p.rotation) && triple(p.size) && p.size.every(v => v > 0) &&
    triple(p.color) && p.color.every(v => v >= 0 && v <= 1));
}

// The server has resolved parent offsets, mirrors and arrays in UE space.
// Transform positions and inverse-scale normals before applying roll, pitch, yaw.
export function partOrientation(rotation) {
  const [r, p, y] = rotation.map(deg => deg * rad);
  const [cr, cp, cy] = [Math.cos(r), Math.cos(p), Math.cos(y)];
  const [sr, sp, sy] = [Math.sin(r), Math.sin(p), Math.sin(y)];
  return function orient([a,b,c]) {
    const u = b*cr + c*sr, v = c*cr - b*sr;
    const w = a*cp - v*sp;
    return [w*cy - u*sy, w*sy + u*cy, a*sp + v*cp];
  };
}

export function partMesh(part, segments = 32) {
  const orient = partOrientation(part.rotation);
  const vertices = [], normals = [], faces = [];
  function point(xyz, normal) {
    const offset = orient(xyz.map((x,i) => x * part.size[i] / 2));
    vertices.push(offset.map((x,i) => x + part.location[i]));
    normals.push(unit(orient(normal.map((x,i) => x / part.size[i]))));
    return vertices.length - 1;
  }
  function face(idx, normal) {
    const [nx, ny, nz] = normal ? orient(normal) : unit(idx.map(i => normals[i]).reduce(
      (v,n) => v.map((x,i) => x+n[i]), [0,0,0]));
    faces.push({idx, nx, ny, nz});
  }
  if (part.shape === "box") {
    for (const z of [-1,1]) for (const [x,y] of [[-1,-1],[1,-1],[1,1],[-1,1]]) {
      point([x,y,z], [x,y,z]);
    }
    face([3,2,1,0],[0,0,-1]);
    face([4,5,6,7],[0,0,1]);
    face([0,1,5,4],[0,-1,0]);
    face([1,2,6,5],[1,0,0]);
    face([2,3,7,6],[0,1,0]);
    face([3,0,4,7],[-1,0,0]);
  } else {
    const circle = Array.from({length:segments}, (_,i) => {
      const t = i * 2*Math.PI / segments;
      return [Math.cos(t), Math.sin(t)];
    });
    const sphere = part.shape === "sphere", cone = part.shape === "cone";
    const rows = sphere ? segments / 2 : 1;
    let last;
    for (let j = 0; j <= rows; j++) {
      const a = Math.PI * (j / rows - .5);
      const radius = sphere ? Math.cos(a) : cone ? 1-j : 1;
      const z = sphere ? Math.sin(a) : j*2-1;
      const ring = circle.map(([x,y]) => {
        const pos = [radius*x,radius*y,z];
        return point(pos, sphere ? pos : [x,y,cone ? .5 : 0]);
      });
      if (last) for (let i = 0; i < segments; i++) {
        const k = (i+1) % segments;
        if (sphere && j === 1) face([last[i],ring[k],ring[i]]);
        else if ((sphere || cone) && j === rows) face([last[i],last[k],ring[i]]);
        else face([last[i],last[k],ring[k],ring[i]]);
      }
      last = ring;
    }
    if (!sphere) for (const z of cone ? [-1] : [-1,1]) {
      const normal = [0,0,z];
      const center = point([0,0,z], normal);
      const rim = circle.map(([x,y]) => point([x,y,z], normal));
      rim.forEach((a,i) => {
        const b = rim[(i+1) % segments];
        face(z === 1 ? [center,a,b] : [center,b,a]);
      });
    }
  }
  return {owner:part, rgb:part.color.map(x => x*255), alpha:1, worldCorners:vertices,
    worldNormals:part.shape === "box" ? null : normals, worldFaces:faces};
}

export function comparisonScenes(before, after) {
  const lo = [Infinity,Infinity,Infinity], hi = lo.map(v => -v);
  const scenes = [before,after].map(parts => {
    const bakedBoxes = parts.map(part => partMesh(part, parts.length > 36 ? 16 : 32));
    for (const box of bakedBoxes) for (const point of box.worldCorners) {
      for (let i=0;i<3;i++) {
        lo[i] = Math.min(lo[i], point[i]);
        hi[i] = Math.max(hi[i], point[i]);
      }
    }
    return {bakedBoxes, isSculptPreview:true};
  });
  const origin = lo.map((v,i) => (v + hi[i])/2);
  const span = Math.hypot(...hi.map((v,i) => v-lo[i]));
  for (const scene of scenes) Object.assign(scene, {bcx:origin[0], bcy:origin[1], bcz:origin[2], span});
  return {scenes, origin, span, lo, hi};
}

function project(view, point) {
  const v = point.map((x,i) => x-view.origin[i]);
  const depth = dot(v,view.eye);
  const s = view.scale / (1-depth/view.distance);
  return [view.cx + s*dot(v,view.right), view.cy - s*dot(v,view.up), depth];
}

export function camera(bounds, width, height, yaw, pitch, zoom) {
  const c = Math.cos(yaw), s = Math.sin(yaw), h = Math.cos(pitch), z = Math.sin(pitch);
  const view = {width,height, eye:[h*c,h*s,z], right:[-s,c,0], up:[-c*z,-s*z,h],
    distance:bounds.span*3.5, origin:bounds.origin, scale:1, cx:0, cy:0};
  let left=Infinity, right=-Infinity, top=Infinity, bottom=-Infinity;
  for (const a of [bounds.lo,bounds.hi]) for (const b of [bounds.lo,bounds.hi]) {
    for (const d of [bounds.lo,bounds.hi]) {
      const [x,y] = project(view, [a[0],b[1],d[2]]);
      left=Math.min(left,x); right=Math.max(right,x); top=Math.min(top,y); bottom=Math.max(bottom,y);
    }
  }
  view.scale = Math.min(width*.81/(right-left), height*.72/(bottom-top)) * zoom;
  view.cx = width/2 - (left+right)*view.scale/2;
  view.cy = height*.51 - (top+bottom)*view.scale/2;
  return view;
}

function ground(ctx, view, bounds) {
  const {span, origin:[x,y], lo} = bounds;
  const z = lo[2];
  const spacing = Math.pow(10, Math.floor(Math.log10(span/4)));
  const step = spacing * (span/spacing > 18 ? 5 : 2);
  const extent = span*2;
  ctx.save();
  const fade = ctx.createRadialGradient(view.width/2,view.height*.6,0,view.width/2,view.height*.6,
    Math.max(view.width,view.height)*.73);
  fade.addColorStop(0,"#97bcd432"); fade.addColorStop(1,"#97bcd400");
  ctx.strokeStyle = fade;
  ctx.lineWidth = 1;
  ctx.beginPath();
  function line(a,b) {
    const start=project(view,a), end=project(view,b);
    ctx.moveTo(start[0],start[1]); ctx.lineTo(end[0],end[1]);
  }
  for (let i=-Math.floor(extent/step);i<=Math.floor(extent/step);i++) {
    line([x+i*step,y-extent,z],[x+i*step,y+extent,z]);
    line([x-extent,y+i*step,z],[x+extent,y+i*step,z]);
  }
  ctx.stroke();
  const [u,v] = project(view,[x,y,z]);
  ctx.translate(u,v);
  ctx.scale(span*view.scale*.55, span*view.scale*.28);
  const shadow=ctx.createRadialGradient(0,0,.08,0,0,1);
  shadow.addColorStop(0,"#060911bb"); shadow.addColorStop(1,"#06091100");
  ctx.fillStyle=shadow; ctx.fillRect(-1,-1,2,2);
  ctx.restore();
}

// A painter's sort cannot hide a cylinder cap below a larger overlapping cap.
// Compare reciprocal camera distances at each covered pixel, also for intersecting parts.
const depths = new WeakMap();
const selections = new WeakMap();
export function rasterizeMeshes(image, scene, view, selected) {
  const {width, height, data} = image;
  let depth = depths.get(scene);
  if (depth?.length === width*height) depth.fill(0);
  else {
    depth = new Float32Array(width*height);
    depths.set(scene, depth);
  }
  let mask;
  if (selected && scene.hasKits) {
    mask = selections.get(scene);
    if (mask?.length === depth.length) mask.fill(0);
    else {
      mask = new Uint8Array(depth.length);
      selections.set(scene,mask);
    }
  }
  function illuminate([x,y,z]) {
    return .66 + .105*z - .05*y + .06*x + .45*Math.max(0,-.43*x-.32*y+.84*z);
  }
  // As in the WebGL pass, translucent objects read the depth of opaque geometry
  // but never occlude selectable objects behind them.
  const glass = [], solid = [];
  for (const mesh of scene.bakedBoxes) {
    if (mesh.alpha < .6) {
      const center = mesh.bounds?.center || mesh.worldCorners[0].map((v,i) => (v+mesh.worldCorners[6][i])*.5);
      glass.push({mesh,depth:dot(center,view.eye)});
    } else solid.push(mesh);
  }
  for (const g of glass.sort((a,b) => a.depth-b.depth)) solid.push(g.mesh);
  for (const mesh of solid) {
    const points = mesh.worldCorners.map((pt,i) => {
      const [x,y,z] = project(view,pt);
      return {x:x*width/view.width, y:y*height/view.height, d:view.distance/(view.distance-z),
        shade:mesh.worldNormals ? illuminate(mesh.worldNormals[i]) : 0};
    });
    const chosen = !mesh.kitPart && selected && !mesh.ghost && mesh.owner === selected;
    const outlined = mesh.kitPart && (mesh.kitPart === selected || mesh.owner === selected) ? 1 : 0;
    const alpha = mesh.alpha < .6 ? mesh.alpha : 1;
    const [r,g,b] = mesh.rgb;
    for (const {idx,nx,ny,nz} of mesh.worldFaces) {
      const fixed = mesh.worldNormals ? 0 : illuminate([nx,ny,nz]);
      const a = points[idx[0]];
      for (let i=2; i<idx.length; i++) {
        const v=points[idx[i-1]], w=points[idx[i]];
        const dx=v.x-a.x, dy=v.y-a.y, ex=w.x-a.x, ey=w.y-a.y;
        const area=dx*ey-dy*ex;
        if (area >= -1e-8) continue;
        const left = Math.max(0,Math.floor(Math.min(a.x,v.x,w.x)));
        const right = Math.min(width, Math.ceil(Math.max(a.x,v.x,w.x)));
        const top = Math.max(0,Math.floor(Math.min(a.y,v.y,w.y)));
        const bottom = Math.min(height,Math.ceil(Math.max(a.y,v.y,w.y)));
        for (let y=top; y<bottom; y++) {
          const py=y+.5-a.y;
          for (let x=left; x<right; x++) {
            const px=x+.5-a.x;
            const u=(px*ey-py*ex)/area, t=(py*dx-px*dy)/area, s=1-u-t;
            if (Math.min(s,u,t) < -1e-7) continue;
            const index=y*width+x, z=s*a.d+u*v.d+t*w.d;
            if (depth[index] >= z) continue;
            if (alpha === 1) {
              depth[index] = z;
              if (mask) mask[index] = outlined;
            }
            const intensity = (fixed || (s*a.shade*a.d+u*v.shade*v.d+t*w.shade*w.d)/z)
              * (chosen ? .65 : 1);
            const color = 4*index;
            data[color] = data[color]*(1-alpha) + alpha*(r*intensity + (chosen ? 89 : 0));
            data[color+1] = data[color+1]*(1-alpha) + alpha*(g*intensity + (chosen ? 67 : 0));
            data[color+2] = data[color+2]*(1-alpha) + alpha*(b*intensity + (chosen ? 22 : 0));
            data[4*index+3] = 255;
          }
        }
      }
    }
  }
  // Only visible contour pixels are gold. Interiors retain the original
  // material and lighting, even when a selected shape has hundreds of faces.
  if (mask) {
    const step = Math.max(1,Math.round(2*width/view.width));
    for (let y=0; y<height; y++) for (let x=0; x<width; x++) {
      const i = y*width+x;
      if (!mask[i] || (x>=step && x<width-step && y>=step && y<height-step &&
          mask[i-step] && mask[i+step] && mask[i-width*step] && mask[i+width*step])) continue;
      data[i*4]=255; data[i*4+1]=214; data[i*4+2]=84;
    }
  }
}

export function drawComparison(canvas, bounds, index, angles, selected) {
  const {width,height} = canvas.getBoundingClientRect();
  if (width < 2 || height < 2) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.round(width*ratio), h = Math.round(height*ratio);
  if (canvas.width!==w) canvas.width=w;
  if (canvas.height!==h) canvas.height=h;
  const ctx = canvas.getContext("2d");
  const view = camera(bounds,width,height,angles.yaw,angles.pitch,angles.zoom);
  ctx.setTransform(w/width,0,0,h/height,0,0);
  ctx.clearRect(0,0,width,height);
  ground(ctx,view,bounds);
  const scene = bounds.scenes[index];
  if (!drawSolidView(ctx,scene,view,selected)) {
    const image = ctx.getImageData(0,0,w,h);
    rasterizeMeshes(image,scene,view,selected);
    ctx.putImageData(image,0,0);
  }
}
