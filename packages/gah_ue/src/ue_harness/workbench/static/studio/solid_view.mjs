// Optional depth-buffered pass for the local blockout. Reuse the viewport's
// world geometry and projection so proposal outlines and UE coordinates agree.
// Canvas stays responsible for annotations, the grid and the fallback renderer.
const CLIP_NEAR_T = 0.08;
const CLIP_FAR_T = 6.0;
const CLIP_A = (CLIP_FAR_T + CLIP_NEAR_T) / (CLIP_FAR_T - CLIP_NEAR_T);
const CLIP_B = (-2.0 * CLIP_NEAR_T * CLIP_FAR_T) / (CLIP_FAR_T - CLIP_NEAR_T);

const vertex = `#version 300 es
layout(location=0) in vec3 pos;
layout(location=1) in vec3 normal;
layout(location=2) in vec4 color;
layout(location=3) in vec2 uv;
layout(location=4) in float objectId;
uniform vec2 outlineShift;
uniform float selection;
flat out int chosen;
uniform vec3 origin, rightDir, upDir, eyeDir;
uniform vec2 scale, offset;
uniform float distanceToEye;
uniform vec3 sceneCenter;
uniform float span;
uniform bool sun;
out vec3 N, world, shadowPos;
out vec4 paint;
out vec2 coord;
void main() {
  vec3 rel = (pos - sceneCenter) / span;
  // Parallel projection along the light direction onto a horizontal plane.
  vec3 light = vec3(rel.xy + rel.z * vec2(.52,.38), -rel.z) * 1.35;
  shadowPos = light * .5 + .5;
  if (sun) gl_Position = vec4(light,1.);
  else {
    vec3 v = pos - origin;
    float depth = dot(v,eyeDir);
    float w = 1. - depth / distanceToEye;
    vec2 xy = vec2(dot(v,rightDir),dot(v,upDir)) * scale;
    float zClip = ${CLIP_A.toFixed(6)} * w + (${CLIP_B.toFixed(6)});
    gl_Position = vec4(xy + (offset+outlineShift)*w, zClip, w);
  }
  N = normal;
  chosen = int(selection == objectId);
  paint = color;
  coord = uv;
  world = pos;
}`;

const fragment = `#version 300 es
precision highp float;
precision highp sampler2DShadow;
uniform sampler2DShadow shadowMap;
uniform float dpr;
uniform vec2 outlineShift;
in vec3 N, world, shadowPos;
in vec4 paint;
in vec2 coord;
flat in int chosen;
out vec4 finalColor;
void main() {
  if (any(notEqual(outlineShift,vec2(0.)))) {
    finalColor = vec4(1.,.84,.33,1.);
    return;
  }
  vec3 n = normalize(N);
  float direct = max(dot(n, normalize(vec3(-.52,-.38,1.))),0.);
  float light = 1.;
  if (all(greaterThanEqual(shadowPos.xy, vec2(0.002))) &&
      all(lessThanEqual(shadowPos.xy, vec2(0.998))) &&
      shadowPos.z < 1.0) {
    light = 0.;
    float bias = .00045 + .0011*(1.-direct);
    for(int x=-1;x<=1;x++) for(int y=-1;y<=1;y++) {
      light += texture(shadowMap, vec3(shadowPos.xy + vec2(x,y)*.0012, shadowPos.z-bias));
    }
    light /= 9.;
  }
  float sky = .66 + .105*n.z - .05*n.y + .06*n.x;
  vec3 lit = paint.rgb * (sky*vec3(.91,.98,1.06) + vec3(1.,.95,.85)*direct*light*.45);
  float px = max(1., dpr);
  vec2 d = min(coord,1.-coord)/max(fwidth(coord),vec2(.00001));
  float edge = 1. - smoothstep(.0, px, min(d.x,d.y));
  lit += edge * .105;
  if(paint.a < 0.0 && n.z > .8) {
    vec2 tile = world.xy / 100.;
    vec2 g = abs(fract(tile-.5)-.5) / max(fwidth(tile),vec2(.0001));
    lit *= .93 + .07*smoothstep(.0,.85*px,min(g.x,g.y));
  }
  if(paint.a > 0.0 && paint.a < .2) {
    if(!gl_FrontFacing) discard;
    finalColor = vec4(mix(lit,vec3(.72,.85,.92),.55), paint.a + .30*edge);
    return;
  }
  if(paint.a > 0.0 && paint.a < .6) {
    if(!gl_FrontFacing) discard;
    // 仅对天蓝窗玻璃施加青色折射染色，避免把半透明橙色门误染成青色
    if (paint.b > paint.r) lit = mix(lit,vec3(.38,.76,.84),.64);
  }
  if(chosen == 1) {
    float outline = 1. - smoothstep(1.25*px, 2.25*px, min(d.x,d.y));
    lit = mix(mix(lit,vec3(1.,.72,.17),.22),vec3(1.,.86,.44),outline);
    finalColor = vec4(lit, max(.72, abs(paint.a)));
    return;
  }
  finalColor = vec4(lit,abs(paint.a));
}`;

function program(gl, vert, frag) {
  const p = gl.createProgram();
  const shaders = [];
  try {
    for (const [type, code] of [[gl.VERTEX_SHADER, vert], [gl.FRAGMENT_SHADER, frag]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, code);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
        const log = gl.getShaderInfoLog(shader);
        gl.deleteShader(shader);
        throw Error(log || "shader compile failed");
      }
      gl.attachShader(p, shader);
      shaders.push(shader);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
      throw Error(gl.getProgramInfoLog(p) || "program link failed");
    }
    return p;
  } catch (err) {
    gl.deleteProgram(p);
    throw err;
  } finally {
    for (const s of shaders) gl.deleteShader(s);
  }
}

const uv = [[0,0], [1,0], [1,1], [0,1]];
const STRIDE = 13;
function mesh(boxes) {
  let opaque = 0, glass = 0;
  for (const box of boxes) {
    for (const {idx} of box.worldFaces) {
      if (box.alpha < .6) glass += (idx.length-2)*3;
      else opaque += (idx.length-2)*3;
    }
  }
  const buffer = new Float32Array((opaque+glass)*STRIDE);
  let solidOffset = 0, glassOffset = opaque;
  const glassRanges = [];
  const ids = new Map();
  const outlines = new Map();
  for (const box of boxes) {
    if (!ids.has(box.owner)) ids.set(box.owner, ids.size + 1);
    const id = ids.get(box.owner);
    const transparent = box.alpha < .6;
    const startVert = transparent ? glassOffset : solidOffset;
    let offset = startVert * STRIDE;
    const rgb = box.rgb.map(v => v / 255);
    const alpha = transparent ? box.alpha : box.slab ? -1 : 1;
    function emit(face,i) {
      const vertex = face.idx[i], normal = box.worldNormals?.[vertex];
      const paintEdge = !normal && face.idx.length === 4;
      buffer.set(box.worldCorners[vertex],offset);
      buffer[offset+3] = normal ? normal[0] : face.nx;
      buffer[offset+4] = normal ? normal[1] : face.ny;
      buffer[offset+5] = normal ? normal[2] : face.nz;
      buffer.set(rgb,offset+6);
      buffer[offset+9] = alpha;
      buffer[offset+10] = paintEdge ? uv[i][0] : .5;
      buffer[offset+11] = paintEdge ? uv[i][1] : .5;
      // Kit parts use a separate outline pass, never a material tint.
      buffer[offset+12] = box.kitPart ? -1 : id;
      offset += STRIDE;
    }
    for (const face of box.worldFaces) {
      for (let i=2; i<face.idx.length; i++) {
        emit(face,0); emit(face,i-1); emit(face,i);
      }
    }
    if (transparent) {
      glassOffset = offset/STRIDE;
      const c0 = box.bounds?.lo || box.worldCorners[0], c6 = box.bounds?.hi || box.worldCorners[6];
      glassRanges.push({
        offset: startVert,
        count: glassOffset-startVert,
        cx: (c0[0] + c6[0]) * 0.5,
        cy: (c0[1] + c6[1]) * 0.5,
        cz: (c0[2] + c6[2]) * 0.5,
      });
    } else {
      solidOffset = offset/STRIDE;
      if (box.kitPart) {
        const range = {start:startVert, count:solidOffset-startVert};
        outlines.set(box.kitPart,[range]);
        if (!outlines.has(box.owner)) outlines.set(box.owner,[]);
        outlines.get(box.owner).push(range);
      }
    }
  }
  return {ids, outlines, buffer, opaque, glass, glassRanges};
}

function renderer(onContextRestored) {
  const canvas = document.createElement("canvas");
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: true, premultipliedAlpha: true });
  if (!gl) return null;
  let main, shadow, depth, target, buffer;
  try {
    main = program(gl, vertex, fragment);
    shadow = program(gl, vertex, "#version 300 es\nvoid main(){}");
    const uniforms = (p, names) => Object.fromEntries(names.map(name => [name, gl.getUniformLocation(p,name)]));
    const common = ["sceneCenter","span","sun"];
    const sun = uniforms(shadow, common);
    const camera = uniforms(main, [...common, "origin","rightDir","upDir","eyeDir","scale","offset","distanceToEye","selection","shadowMap","dpr","outlineShift"]);
    const size = 1536;
    depth = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, depth);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.DEPTH_COMPONENT24, size, size);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    target = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, target);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, depth, 0);
    gl.drawBuffers([gl.NONE]);
    gl.readBuffer(gl.NONE);
    if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
      throw Error("shadow framebuffer incomplete");
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    for (const [id, offset, length] of [[0,0,3],[1,3,3],[2,6,4],[3,10,2],[4,12,1]]) {
      gl.enableVertexAttribArray(id);
      gl.vertexAttribPointer(id,length,gl.FLOAT,false,STRIDE*4,offset*4);
    }
    gl.useProgram(main);
    gl.uniform1i(camera.sun, 0);
    gl.uniform1i(camera.shadowMap, 0);
    gl.enable(gl.DEPTH_TEST);
    gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
    let previous, counts;
    // The comparison panes alternate two immutable scenes on a single WebGL context.
    const comparisonMeshes = new WeakMap();
    canvas.addEventListener("webglcontextlost", ev => {
      ev.preventDefault();
      previous = null;
      counts = null;
    });
    canvas.addEventListener("webglcontextrestored", () => {
      previous = null;
      counts = null;
      onContextRestored?.();
    });
    return (ctx, data, view, selected) => {
      if (gl.isContextLost()) return false;
      const {width, height, right, up, eye, origin, scale, distance, cx, cy} = view;
      if (canvas.width !== ctx.canvas.width) canvas.width = ctx.canvas.width;
      if (canvas.height !== ctx.canvas.height) canvas.height = ctx.canvas.height;
      if (gl.drawingBufferWidth <= 0 || gl.drawingBufferHeight <= 0) return false;
      if (previous !== data) {
        counts = comparisonMeshes.get(data) || mesh(data.bakedBoxes);
        if (data.isSculptPreview) comparisonMeshes.set(data, counts);
        previous = data;
        gl.bufferData(gl.ARRAY_BUFFER,counts.buffer,gl.STATIC_DRAW);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, null);
        gl.bindFramebuffer(gl.FRAMEBUFFER,target);
        gl.useProgram(shadow);
        gl.viewport(0,0,size,size);
        gl.uniform1i(sun.sun,1);
        gl.uniform3f(sun.sceneCenter,data.bcx,data.bcy,data.bcz);
        gl.uniform1f(sun.span,data.span);
        gl.enable(gl.POLYGON_OFFSET_FILL);
        gl.polygonOffset(1.5, 2.0);
        gl.clear(gl.DEPTH_BUFFER_BIT);
        gl.drawArrays(gl.TRIANGLES,0,counts.opaque);
        gl.disable(gl.POLYGON_OFFSET_FILL);
        gl.bindFramebuffer(gl.FRAMEBUFFER,null);
      }
      gl.viewport(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, depth);
      gl.useProgram(main);
      gl.uniform1i(camera.sun, 0);
      gl.uniform1i(camera.shadowMap, 0);
      gl.uniform1f(camera.dpr, Math.max(1, ctx.canvas.width / width));
      gl.uniform1f(camera.selection, selected ? counts.ids.get(selected) || 0 : 0);
      gl.uniform3f(camera.sceneCenter,data.bcx,data.bcy,data.bcz);
      gl.uniform1f(camera.span,data.span);
      gl.uniform3fv(camera.origin,origin);
      gl.uniform3fv(camera.rightDir,right);
      gl.uniform3fv(camera.upDir,up);
      gl.uniform3fv(camera.eyeDir,eye);
      gl.uniform2f(camera.scale,2*scale/width,2*scale/height);
      gl.uniform2f(camera.offset,2*cx/width-1,1-2*cy/height);
      gl.uniform1f(camera.distanceToEye,distance);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLES,0,counts.opaque);
      const edges = counts.outlines.get(selected);
      if (edges) {
        // Offset only the back faces. The front faces and nearer objects
        // already own their depth, leaving just the exposed outer silhouette.
        gl.enable(gl.CULL_FACE);
        gl.cullFace(gl.FRONT);
        gl.depthMask(false);
        for (const [x,y] of [[1,0],[-1,0],[0,1],[0,-1]]) {
          gl.uniform2f(camera.outlineShift,4*x/width,4*y/height);
          for (const r of edges) gl.drawArrays(gl.TRIANGLES,r.start,r.count);
        }
        gl.uniform2f(camera.outlineShift,0,0);
        gl.depthMask(true);
        gl.disable(gl.CULL_FACE);
      }
      if (counts.glass) {
        gl.enable(gl.BLEND);
        gl.depthMask(false);
        const sorted = counts.glassRanges.slice().sort((a, b) =>
          (a.cx * eye[0] + a.cy * eye[1] + a.cz * eye[2]) -
          (b.cx * eye[0] + b.cy * eye[1] + b.cz * eye[2])
        );
        for (const r of sorted) gl.drawArrays(gl.TRIANGLES, r.offset, r.count);
        gl.depthMask(true);
        gl.disable(gl.BLEND);
      }
      ctx.drawImage(canvas,0,0,width,height);
      return true;
    };
  } catch (err) {
    if (buffer) gl.deleteBuffer(buffer);
    if (target) gl.deleteFramebuffer(target);
    if (depth) gl.deleteTexture(depth);
    if (main) gl.deleteProgram(main);
    if (shadow) gl.deleteProgram(shadow);
    gl.getExtension?.("WEBGL_lose_context")?.loseContext?.();
    throw err;
  }
}

let draw;
export function drawSolidView(ctx, data, view, selected) {
  // Preserve the original path for freehand and concave extrusions.
  if (!data || !view || data.bakedPolygons?.length || !data.bakedBoxes?.length || !ctx?.canvas) return false;
  if (!(ctx.canvas.width > 0 && ctx.canvas.height > 0 && view.width > 0 && view.height > 0 &&
        Number.isFinite(data.span) && data.span > 0 && Number.isFinite(view.distance) && view.distance > 0 &&
        Number.isFinite(view.scale) && view.scale > 0)) {
    return false;
  }
  if (draw === undefined) {
    try {
      draw = renderer(() => { draw = undefined; });
    } catch (error) {
      draw = null;
      console.warn("WebGL2 初始化失败，退回 Canvas 本地预览", error);
      return false;
    }
  }
  if (!draw) return false;
  try {
    return draw(ctx, data, view, selected);
  } catch (error) {
    console.warn("单帧 WebGL2 渲染退回 Canvas 本地预览", error);
    return false;
  }
}
