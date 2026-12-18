const vertexSource = `#version 300 es
in vec3 aPosition;
uniform vec3 uCenter;
uniform vec3 uRight;
uniform vec3 uUp;
uniform vec3 uFront;
uniform vec2 uScale;
uniform float uDepth;
out vec3 vPosition;
void main() {
  vec3 point = aPosition - uCenter;
  vPosition = point;
  gl_Position = vec4(dot(point, uRight) * uScale.x, dot(point, uUp) * uScale.y,
                     -dot(point, uFront) * uDepth, 1.0);
}`;

const fragmentSource = `#version 300 es
precision highp float;
in vec3 vPosition;
uniform vec3 uColor;
uniform vec3 uLight;
uniform bool uLit;
out vec4 color;
void main() {
  float brightness = 1.0;
  if (uLit) {
    vec3 normal = normalize(cross(dFdx(vPosition), dFdy(vPosition)));
    brightness = 0.63 + 0.37 * max(dot(normal, uLight), 0.0);
  }
  color = vec4(uColor * brightness, 1.0);
}`;

function rgb(hex) {
  return [1, 3, 5].map((index) => parseInt(hex.slice(index, index + 2), 16) / 255);
}

function programFor(gl) {
  const program = gl.createProgram();
  for (const [kind, source] of [[gl.VERTEX_SHADER, vertexSource], [gl.FRAGMENT_SHADER, fragmentSource]]) {
    const shader = gl.createShader(kind);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
      throw new Error(gl.getShaderInfoLog(shader));
    }
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
  return program;
}

function makeView(canvas) {
  const gl = canvas.getContext("webgl2", {alpha: true, antialias: true});
  if (!gl) throw new Error("このブラウザーではWebGL 2の3D表示を利用できません。");
  const problem = new Error("このブラウザーの3D描画を開始できません。");
  let program;
  try {
    program = programFor(gl);
  } catch (error) {
    problem.cause = error;
    throw problem;
  }
  const position = gl.getAttribLocation(program, "aPosition");
  const names = ["Center", "Right", "Up", "Front", "Scale", "Depth", "Light", "Color", "Lit"];
  const uniforms = Object.fromEntries(names.map((name) => [name, gl.getUniformLocation(program, "u" + name)]));
  gl.useProgram(program);
  gl.enable(gl.DEPTH_TEST);
  gl.enableVertexAttribArray(position);
  let objects = [];

  function buffer(target, array) {
    const handle = gl.createBuffer();
    gl.bindBuffer(target, handle);
    gl.bufferData(target, array, gl.STATIC_DRAW);
    return handle;
  }

  function setModel(model, changed) {
    for (const object of objects) {
      gl.deleteBuffer(object.vertices);
      if (object.indices) gl.deleteBuffer(object.indices);
    }
    objects = [];
    for (const part of model?.parts ?? []) {
      objects.push({
        id: part.id, color: rgb(changed.has(part.id) ? "#29a19a" : part.color),
        vertices: buffer(gl.ARRAY_BUFFER, new Float32Array(part.points)),
        indices: buffer(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(part.indices)),
        count: part.indices.length,
      });
    }
    for (const line of model?.lines ?? []) {
      objects.push({color: rgb("#529092"), vertices: buffer(gl.ARRAY_BUFFER, new Float32Array(line)),
        count: line.length / 3});
    }
  }

  function draw(camera, frame, selected) {
    const resolution = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(1, Math.round(canvas.clientWidth * resolution));
    const height = Math.max(1, Math.round(canvas.clientHeight * resolution));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    gl.viewport(0, 0, width, height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    const sx = Math.sin(camera.yaw);
    const cx = Math.cos(camera.yaw);
    const sy = Math.sin(camera.pitch);
    const cy = Math.cos(camera.pitch);
    gl.uniform3fv(uniforms.Center, frame.center);
    gl.uniform3f(uniforms.Right, cx, sx, 0);
    gl.uniform3f(uniforms.Up, -sx * sy, cx * sy, cy);
    gl.uniform3f(uniforms.Front, sx * cy, -cx * cy, sy);
    gl.uniform3f(uniforms.Light, 0.34, -0.38, 0.86);
    const scale = 0.84 * camera.zoom / frame.radius;
    gl.uniform2f(uniforms.Scale, scale * Math.min(1, height / width), scale * Math.min(1, width / height));
    gl.uniform1f(uniforms.Depth, 0.7 / frame.radius);
    for (const object of objects) {
      if (selected && object.id !== selected) continue;
      gl.bindBuffer(gl.ARRAY_BUFFER, object.vertices);
      gl.vertexAttribPointer(position, 3, gl.FLOAT, false, 0, 0);
      gl.uniform3fv(uniforms.Color, object.color);
      gl.uniform1i(uniforms.Lit, object.indices ? 1 : 0);
      if (object.indices) {
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, object.indices);
        gl.drawElements(gl.TRIANGLES, object.count, gl.UNSIGNED_INT, 0);
      } else {
        gl.drawArrays(gl.LINE_STRIP, 0, object.count);
      }
    }
  }

  return {setModel, draw};
}

function frameFor(models, selected) {
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  for (const model of models) {
    const vertices = (model?.parts ?? []).filter((part) => !selected || part.id === selected).map((part) => part.points);
    if (!selected) vertices.push(...(model?.lines ?? []));
    for (const points of vertices) {
      for (let index = 0; index < points.length; index++) {
        const axis = index % 3;
        min[axis] = Math.min(min[axis], points[index]);
        max[axis] = Math.max(max[axis], points[index]);
      }
    }
  }
  if (!Number.isFinite(min[0])) return {center: [0, 0, 0], radius: 1};
  return {center: min.map((coordinate, i) => (coordinate + max[i]) / 2),
    radius: Math.max(Math.hypot(...min.map((coordinate, i) => max[i] - coordinate)) / 2, 0.001)};
}

export function comparison(canvases) {
  const views = canvases.map(makeView);
  const camera = {yaw: 0.55, pitch: 1.03, zoom: 1};
  let frame = frameFor([], "");
  let models = [];
  let selection = "";
  let pending = false;

  function redraw() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      for (const view of views) view.draw(camera, frame, selection);
    });
  }
  function zoom(factor) {
    camera.zoom = Math.min(8, Math.max(0.45, camera.zoom * factor));
    redraw();
  }
  for (const canvas of canvases) {
    let drag;
    canvas.addEventListener("pointerdown", (event) => {
      drag = [event.pointerId, event.clientX, event.clientY];
      canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", (event) => {
      if (drag?.[0] !== event.pointerId) return;
      camera.yaw += (event.clientX - drag[1]) * 0.009;
      camera.pitch = Math.max(-Math.PI / 2, Math.min(Math.PI / 2, camera.pitch + (event.clientY - drag[2]) * 0.009));
      drag = [event.pointerId, event.clientX, event.clientY];
      redraw();
    });
    canvas.addEventListener("lostpointercapture", () => { drag = undefined; });
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      zoom(Math.exp(-event.deltaY * 0.001));
    }, {passive: false});
    new ResizeObserver(redraw).observe(canvas);
  }
  return {
    zoom,
    look(top) {
      Object.assign(camera, {yaw: top ? 0 : 0.55, pitch: top ? Math.PI / 2 : 1.03});
      redraw();
    },
    setModels(before, after, selected) {
      models = [before, after];
      const sourceRefs = new Map((before?.parts ?? []).map((part) => [part.id, part.ref]));
      const changed = new Set((after?.parts ?? []).filter((part) => sourceRefs.get(part.id) !== part.ref).map((part) => part.id));
      views[0].setModel(before, new Set());
      views[1].setModel(after, changed);
      this.select(selected);
    },
    select(id) {
      selection = id;
      frame = frameFor(models, id);
      camera.zoom = 1;
      redraw();
    },
  };
}
