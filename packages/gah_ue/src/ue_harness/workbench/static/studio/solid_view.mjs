// Optional depth-buffered pass for the local blockout. Reuse the viewport's
// world geometry and projection so proposal outlines and UE coordinates agree.
// Canvas stays responsible for annotations, the grid and the fallback renderer.
const vertex = `#version 300 es
layout(location=0) in vec3 pos;
layout(location=1) in vec3 normal;
layout(location=2) in vec4 color;
layout(location=3) in vec2 uv;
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
    gl_Position = vec4(xy + offset*w, -depth / span, w);
  }
  N = normal;
  paint = color;
  coord = uv;
  world = pos;
}`;

const fragment = `#version 300 es
precision highp float;
precision highp sampler2DShadow;
uniform sampler2DShadow shadowMap;
in vec3 N, world, shadowPos;
in vec4 paint;
in vec2 coord;
out vec4 finalColor;
void main() {
  vec3 n = normalize(N);
  float direct = max(dot(n, normalize(vec3(-.52,-.38,1.))),0.);
  float light = 0.;
  float bias = .0007 + .0016*(1.-direct);
  for(int x=-1;x<=1;x++) for(int y=-1;y<=1;y++) {
    light += texture(shadowMap, vec3(shadowPos.xy + vec2(x,y)*.0012, shadowPos.z-bias));
  }
  light /= 9.;
  float sky = .66 + .105*n.z - .05*n.y + .06*n.x;
  vec3 lit = paint.rgb * (sky*vec3(.91,.98,1.06) + vec3(1.,.95,.85)*direct*light*.45);
  vec2 d = min(coord,1.-coord)/max(fwidth(coord),vec2(.00001));
  float edge = 1. - smoothstep(.0,1.,min(d.x,d.y));
  lit += edge * .105;
  if(paint.a < 0.0 && n.z > .8) {
    vec2 tile = world.xy / 100.;
    vec2 g = abs(fract(tile-.5)-.5) / max(fwidth(tile),vec2(.0001));
    lit *= .93 + .07*smoothstep(.0,.85,min(g.x,g.y));
  }
  if(paint.a > 0.0 && paint.a < .6) lit = mix(lit,vec3(.38,.76,.84),.64);
  finalColor = vec4(lit,abs(paint.a));
}`;

function program(gl, vert, frag) {
  const p = gl.createProgram();
  for (const [type, code] of [[gl.VERTEX_SHADER, vert], [gl.FRAGMENT_SHADER, frag]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, code);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(shader));
    gl.attachShader(p, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(p));
  return p;
}

const uv = [[0,0], [1,0], [1,1], [0,1]];
function mesh(boxes) {
  const solid = [], glass = [];
  for (const box of boxes) {
    const transparent = box.alpha < .6;
    const output = transparent ? glass : solid;
    const rgb = box.rgb.map(v => v / 255);
    const alpha = transparent ? box.alpha : box.slab ? -1 : 1;
    for (const face of box.worldFaces) {
      for (const i of [0,1,2,0,2,3]) {
        output.push(...box.worldCorners[face.idx[i]], face.nx, face.ny, face.nz, ...rgb, alpha, ...uv[i]);
      }
    }
  }
  return { buffer: new Float32Array(solid.concat(glass)), opaque: solid.length/12, glass: glass.length/12 };
}

function renderer() {
  const canvas = document.createElement("canvas");
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: true, premultipliedAlpha: true });
  if (!gl) return null;
  const main = program(gl, vertex, fragment);
  const shadow = program(gl, vertex, "#version 300 es\nvoid main(){}");
  const uniforms = (p, names) => Object.fromEntries(names.map(name => [name, gl.getUniformLocation(p,name)]));
  const common = ["sceneCenter","span","sun"];
  const sun = uniforms(shadow, common);
  const camera = uniforms(main, [...common, "origin","rightDir","upDir","eyeDir","scale","offset","distanceToEye"]);
  const size = 1536;
  const depth = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, depth);
  gl.texStorage2D(gl.TEXTURE_2D, 1, gl.DEPTH_COMPONENT24, size, size);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  const target = gl.createFramebuffer();
  gl.bindFramebuffer(gl.FRAMEBUFFER, target);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, depth, 0);
  gl.drawBuffers([gl.NONE]);
  gl.readBuffer(gl.NONE);
  if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) return null;
  const buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  for (const [id, offset, length] of [[0,0,3],[1,3,3],[2,6,4],[3,10,2]]) {
    gl.enableVertexAttribArray(id);
    gl.vertexAttribPointer(id,length,gl.FLOAT,false,48,offset*4);
  }
  gl.enable(gl.DEPTH_TEST);
  gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
  let previous, counts;
  return (ctx, data, view) => {
    if (gl.isContextLost()) return false;
    const {width, height, right, up, eye, origin, scale, distance, cx, cy} = view;
    if (canvas.width !== ctx.canvas.width) canvas.width = ctx.canvas.width;
    if (canvas.height !== ctx.canvas.height) canvas.height = ctx.canvas.height;
    if (previous !== data) {
      previous = data;
      counts = mesh(data.bakedBoxes);
      gl.bufferData(gl.ARRAY_BUFFER,counts.buffer,gl.STATIC_DRAW);
      gl.bindFramebuffer(gl.FRAMEBUFFER,target);
      gl.useProgram(shadow);
      gl.viewport(0,0,size,size);
      gl.uniform1i(sun.sun,1);
      gl.uniform3f(sun.sceneCenter,data.bcx,data.bcy,data.bcz);
      gl.uniform1f(sun.span,data.span);
      gl.clear(gl.DEPTH_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLES,0,counts.opaque);
      gl.bindFramebuffer(gl.FRAMEBUFFER,null);
    }
    gl.viewport(0,0,canvas.width,canvas.height);
    gl.useProgram(main);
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
    if (counts.glass) {
      gl.enable(gl.BLEND);
      gl.depthMask(false);
      gl.drawArrays(gl.TRIANGLES,counts.opaque,counts.glass);
      gl.depthMask(true);
      gl.disable(gl.BLEND);
    }
    ctx.drawImage(canvas,0,0,width,height);
    return true;
  };
}

let draw;
export function drawSolidView(ctx, data, view) {
  // Preserve the original path for freehand and concave extrusions.
  if (data.bakedPolygons.length || !data.bakedBoxes.length || !ctx.canvas) return false;
  try {
    if (draw === undefined) draw = renderer();
    return draw ? draw(ctx, data, view) : false;
  } catch (error) {
    draw = null;
    console.warn("使用 Canvas 本地预览", error);
    return false;
  }
}
