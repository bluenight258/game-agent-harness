// The compiler produces UE world anchors and local parts in centimetres.
// Only the plan view reflects XY. Keep the same winding as the original mesh.
import { partMesh, validPreview } from "./sculpt_view.mjs";

const axes = (xyz, elevation) => elevation ? xyz : [xyz[1],xyz[0],xyz[2]];
export function localPoint(sketch, point) {
  const origin = sketch.origin_cm || [0,0,0];
  return axes(point.map((v,i) => v - origin[i]), sketch.mode === "elevation_xz");
}
export function uePoint(sketch, point) {
  const origin = sketch.origin_cm || [0,0,0];
  return axes(point, sketch.mode === "elevation_xz").map((v,i) => v + origin[i]);
}

function bounds(points) {
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity,-Infinity,-Infinity];
  for (const pt of points) for (let i = 0; i < 3; i++) {
    lo[i] = Math.min(lo[i], pt[i]);
    hi[i] = Math.max(hi[i], pt[i]);
  }
  return {lo, hi, center: lo.map((v,i) => (v+hi[i])/2), span: Math.hypot(...hi.map((v,i) => v-lo[i]))};
}

export function sceneKits(sketch, kits, visible) {
  const meshes = [], replaced = new Set(), entities = new Map();
  if (!kits?.length) return {meshes, replaced, entities};
  const elevation = sketch.mode === "elevation_xz";
  const records = [...(sketch.primitives || []), ...(sketch.strokes || [])];
  const hosts = new Map((sketch.primitives || []).map(p => [p.id,p]));
  for (const kit of kits) {
    const {entity_uid, host_id, member_ids, parts, anchor} = kit;
    const owner = hosts.get(host_id);
    if (!owner || !entity_uid || (owner.entity_uid && owner.entity_uid !== entity_uid) ||
        !Array.isArray(anchor) || anchor.length !== 3 || !anchor.every(Number.isFinite) ||
        !validPreview(parts) || parts.some(p => !p.part_id)) continue;
    const members = new Set(member_ids || []);
    replaced.add(owner);
    for (const p of records) {
      if (p.entity_uid === entity_uid || (!p.entity_uid && members.has(p.id))) replaced.add(p);
    }
    if (!visible(owner)) continue;
    const offset = localPoint(sketch, anchor);
    const extremes = [];
    for (const part of parts) {
      const mesh = partMesh(part, parts.length > 36 ? 16 : 32);
      mesh.owner = owner;
      mesh.kitPart = {entity_uid, part_id: part.part_id};
      for (const v of mesh.worldCorners) {
        if (!elevation) [v[0],v[1]] = [v[1],v[0]];
        for (let i=0; i<3; i++) v[i] += offset[i];
      }
      if (!elevation) {
        for (const n of mesh.worldNormals || []) [n[0],n[1]] = [n[1],n[0]];
        for (const face of mesh.worldFaces) {
          [face.nx,face.ny] = [face.ny,face.nx];
          const idx = face.idx;
          [idx[1],idx[idx.length-1]] = [idx[idx.length-1],idx[1]];
        }
      }
      mesh.bounds = bounds(mesh.worldCorners);
      extremes.push(mesh.bounds.lo, mesh.bounds.hi);
      meshes.push(mesh);
    }
    entities.set(entity_uid, bounds(extremes));
  }
  return {meshes, replaced, entities};
}

// The existing box sectioner assumes vertical edges. Here an oblique box,
// cylinder, cone or ellipsoid is convex, so its section is a single convex cap.
function section(mesh, cut) {
  if (cut == null || mesh.bounds.hi[2] <= cut) return mesh;
  if (mesh.bounds.lo[2] >= cut) return null;
  const vertices = [], normals = mesh.worldNormals ? [] : null, faces = [], rim = new Map();
  const source = mesh.worldCorners;
  function vertex(point, normal) {
    if (normals) normals.push(normal);
    return vertices.push(point) - 1;
  }
  for (const face of mesh.worldFaces) {
    const idx = [];
    let a = face.idx.at(-1);
    for (const b of face.idx) {
      const start = source[a], end = source[b];
      if ((start[2] > cut) !== (end[2] > cut)) {
        const t = (cut - start[2]) / (end[2] - start[2]);
        const lerp = (p,q) => p.map((v,i) => v + t*(q[i]-v));
        const p = lerp(start, end);
        p[2] = cut;
        rim.set(p[0].toFixed(7) + "," + p[1].toFixed(7), p);
        if (t > 0 && t < 1) {
          const n = normals && lerp(mesh.worldNormals[a],mesh.worldNormals[b]);
          idx.push(vertex(p,n));
        }
      }
      if (end[2] <= cut) idx.push(vertex(end,mesh.worldNormals?.[b]));
      a = b;
    }
    if (idx.length >= 3) faces.push({...face,idx});
  }
  if (rim.size >= 3) {
    const points = [...rim.values()];
    const cx = points.reduce((sum,p) => sum+p[0],0)/points.length;
    const cy = points.reduce((sum,p) => sum+p[1],0)/points.length;
    points.sort((a,b) => Math.atan2(a[1]-cy,a[0]-cx)-Math.atan2(b[1]-cy,b[0]-cx));
    faces.push({idx:points.map(p => vertex(p,[0,0,1])),nx:0,ny:0,nz:1});
  }
  return {...mesh, worldCorners:vertices, worldNormals:normals, worldFaces:faces, bounds:bounds(vertices)};
}

export function visibleParts(meshes, visibility) {
  const result = [];
  for (const mesh of meshes) {
    const mode = visibility.mode(mesh.owner);
    if (mode === "hidden") continue;
    const clipped = section(mesh, visibility.cut);
    if (clipped) result.push(mode === "ghost" ? {...clipped, ghost:true, alpha:.15} : clipped);
  }
  return result;
}

// Freehand solids normally use Canvas paths. In a mixed Kit scene triangulate
// simple, possibly concave rings so that they share the same depth buffer.
export function prismMesh(poly) {
  const {botPts,topPts,sides,owner,rgb,alpha,ghost} = poly;
  const n=botPts.length, ring=botPts.map((_,i) => i);
  const faces=sides.map(({i,j,nx,ny}) => ({idx:[i,j,n+j,n+i],nx,ny,nz:0}));
  const cross=(i,j,k) => {
    const a=botPts[i], b=botPts[j], c=botPts[k];
    return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]);
  };
  while (ring.length>=3) {
    const ear = ring.findIndex((b,i) => {
      const a=ring.at(i-1), c=ring[(i+1)%ring.length];
      return cross(a,b,c)>1e-8 && !ring.some(p =>
        p!==a && p!==b && p!==c && cross(a,b,p)>=0 && cross(b,c,p)>=0 && cross(c,a,p)>=0);
    });
    if (ear<0) return null;
    const a=ring.at(ear-1), b=ring[ear], c=ring[(ear+1)%ring.length];
    faces.push({idx:[a+n,b+n,c+n],nx:0,ny:0,nz:1}, {idx:[c,b,a],nx:0,ny:0,nz:-1});
    ring.splice(ear,1);
  }
  const worldCorners=botPts.concat(topPts);
  return {owner,rgb,alpha,ghost,worldCorners,worldFaces:faces,bounds:bounds(worldCorners)};
}

// Test the mesh's bounds once, then use the exact same triangle fan as WebGL.
// Distances are in camera-ray units, comparable to ordinary box intersections.
export function meshHit(mesh, start, ray, near, far) {
  const {lo,hi} = mesh.bounds;
  let enter=near, exit=far;
  for (let i=0; i<3; i++) {
    if (Math.abs(ray[i]) < 1e-10) {
      if (start[i] < lo[i] || start[i] > hi[i]) return Infinity;
    } else {
      const a=(lo[i]-start[i])/ray[i], b=(hi[i]-start[i])/ray[i];
      enter=Math.max(enter,Math.min(a,b));
      exit=Math.min(exit,Math.max(a,b));
      if (enter>exit) return Infinity;
    }
  }
  const [dx,dy,dz] = ray, points=mesh.worldCorners;
  let closest=Infinity;
  for (const {idx} of mesh.worldFaces) {
    const a=points[idx[0]];
    const sx=start[0]-a[0], sy=start[1]-a[1], sz=start[2]-a[2];
    for (let i=2; i<idx.length; i++) {
      const b=points[idx[i-1]], c=points[idx[i]];
      const ux=b[0]-a[0], uy=b[1]-a[1], uz=b[2]-a[2];
      const vx=c[0]-a[0], vy=c[1]-a[1], vz=c[2]-a[2];
      const px=dy*vz-dz*vy, py=dz*vx-dx*vz, pz=dx*vy-dy*vx;
      const det=ux*px+uy*py+uz*pz;
      if (Math.abs(det)<1e-10) continue;
      const u=(sx*px+sy*py+sz*pz)/det;
      if (u < -1e-8 || u > 1+1e-8) continue;
      const qx=sy*uz-sz*uy, qy=sz*ux-sx*uz, qz=sx*uy-sy*ux;
      const v=(dx*qx+dy*qy+dz*qz)/det;
      if (v < -1e-8 || u+v > 1+1e-8) continue;
      const t=(vx*qx+vy*qy+vz*qz)/det;
      if (t>=near && t<far && t<closest) closest=t;
    }
  }
  return closest;
}
