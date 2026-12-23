"""Offscreen OpenGL renderer. World axes are axial Z, radial X, depth (mm)."""

import sys

import numpy as np

from .stock_model import body_for
from .tool_shape import blade_outline, drill_outline, turning_outline, turning_tool

SIDES = 144
STEEL = (0.54, 0.63, 0.73)
GOLD = (1.0, 0.65, 0.14)

# Each stock profile edge instances one strip. Even a long taper needs only
# four floats per step on the CPU. Outlines run back to front along the OD.
STRIP = """
in vec4 edge;
uniform float angle;
void main() {
    float a = float(gl_VertexID / 2) * angle;
    vec2 radial = vec2(cos(a), sin(a));
    vec2 p = gl_VertexID % 2 == 0 ? edge.xy : edge.zw;
    vec2 delta = edge.zw - edge.xy;
    project(vec3(p.x, p.y * radial), vec3(-delta.y, delta.x * radial));
}
"""
SOLID = """
in vec3 position, normal;
void main() { project(position, normal); }
"""
VERTEX = """#version 330
uniform mat3 camera;
uniform vec3 offset, scale;
uniform vec2 pan;
out vec3 n, pos;
void project(vec3 p, vec3 norm) {
    pos = p;
    n = camera * normalize(norm);
    gl_Position = vec4((camera * (p + offset)) * scale + vec3(pan,0), 1);
}
"""
FRAGMENT = """#version 330
in vec3 n, pos;
uniform vec3 metal;
uniform bool unlit;
out vec4 pixel;
void main() {
    if (unlit) { pixel = vec4(metal,1); return; }
    vec3 N = normalize(n);
    if (N.z < 0.) N = -N;
    vec3 R = reflect(vec3(0,0,-1),N);
    float band = dot(R,normalize(vec3(.18,1.,.04)));
    float softbox = exp(-18.*pow(abs(band-.55),2.))
                  + .52 * exp(-65.*pow(abs(band+.76),2.));
    float light = .44 + .34 * max(dot(N,normalize(vec3(.72,.86,.46))),0.);
    float rim = pow(1.-clamp(N.z,0.,1.),3.);
    float rings = (length(pos.yz) + pos.x) * 21.;
    float face = smoothstep(.1,.8,abs(dFdx(pos.y)*dFdy(pos.z)-dFdy(pos.y)*dFdx(pos.z)) /
                         max(.000001,length(cross(dFdx(pos),dFdy(pos)))));
    float polish = dot(normalize(pos.yz+vec2(.0001)),vec2(.82,.57));
    float finish = face*(.26*polish*polish-.05) + .045 * sin(rings) / (1. + fwidth(rings));
    vec3 rgb = metal * (light + .58*softbox + finish)
             + vec3(.33,.56,.72)*rim;
    pixel = vec4(rgb,1);
}
"""


def smooth(loop):
    """Replace runs of fine staircase steps by their cell midpoints.

    Only interior cells of a monotone ramp qualify. Keep the two faces,
    isolated shoulders, thin lands and groove bottoms at their exact Z.
    """
    for i in range(0, len(loop), 2):
        a, b = loop[i : i + 2]
        if i and i + 2 < len(loop):
            before, after = loop[i - 1], loop[i + 2]
            left, right = a[1] - before[1], after[1] - b[1]
            if (
                left * right > 0
                and max(abs(left), abs(right)) <= 0.45
                and abs(b[0] - a[0]) <= 0.11
                and (a[0] - loop[i - 2][0]) * (loop[i + 3][0] - b[0]) > 0
                and (b[0] - a[0]) * (a[0] - loop[i - 2][0]) > 0
            ):
                yield ((a[0] + b[0]) / 2, a[1])
                continue
        yield a
        yield b


def edges(outlines):
    """Close each piece separately. X in a stock outline is a diameter."""
    return [
        (z, x / 2, zz, xx / 2)
        for loop in (list(smooth(piece)) for piece in outlines)
        for (z, x), (zz, xx) in zip(loop, loop[1:] + loop[:1])
        if (x or xx) and (z != zz or x != xx)
    ]


def prism(points, low, high):
    """Extrude a tool polygon, clipping ears to cap concave holders."""

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    pairs = list(zip(points, points[1:] + points[:1]))
    if sum(cross((0, 0), a, b) for a, b in pairs) < 0:
        pairs = [(b, a) for a, b in reversed(pairs)]
    vertices = []
    for a, b in pairs:
        normal = (b[1] - a[1], a[0] - b[0], 0)
        vertices.extend(
            (*p, d, *normal)
            for p, d in ((a, low), (b, low), (b, high), (b, high), (a, high), (a, low))
        )
    rest = [a for a, b in pairs]
    while len(rest) >= 3:
        for i, b in enumerate(rest):
            a, c = rest[i - 1], rest[(i + 1) % len(rest)]
            if cross(a, b, c) <= 1e-10:
                continue
            if any(
                min(cross(a, b, p), cross(b, c, p), cross(c, a, p)) >= 0
                for p in rest
                if p not in (a, b, c)
            ):
                continue
            for depth, sign in ((high, 1), (low, -1)):
                vertices.extend((*p, depth, 0, 0, sign) for p in (a, b, c))
            rest.pop(i)
            break
        else:
            break
    return vertices


def tool_mesh(record):
    shape, body = turning_tool(record), body_for(record)
    if shape or body.kind == "blade":
        parts = turning_outline(shape) if shape else blade_outline(body.width)
        # Library outlines are planar. Depth is illustrative only.
        yield "solid", prism(parts["holder"], -9, -2), (0.28, 0.36, 0.44)
        yield "solid", prism(parts["insert"], -2, 1), GOLD
        if "hole" in parts:
            (z, r), radius = parts["hole"]
            screw = [
                (z + radius * np.cos(t), r + radius * np.sin(t)) for t in np.arange(24) * np.pi / 12
            ]
            yield "solid", prism(screw, 1, 1.4), (0.16, 0.21, 0.29)
    elif body.kind == "drill":
        _, (z, r), (end, _) = drill_outline(2 * body.radius)[:3]
        yield "strip", [(0, 0, z, r), (z, r, end, r), (end, r, end, 0)], GOLD
    else:
        yield "strip", [(-1, 0, 0, 1), (0, 1, 1, 0)], GOLD


class Renderer:
    def __init__(self):
        import moderngl as gl

        self.gl = gl
        opts = dict(backend="egl") if sys.platform.startswith("linux") else {}
        self.ctx = gl.create_standalone_context(require=330, **opts)
        self.programs = {
            k: self.ctx.program(vertex_shader=VERTEX + src, fragment_shader=FRAGMENT)
            for k, src in [("strip", STRIP), ("solid", SOLID)]
        }
        self.programs["strip"]["angle"] = 2 * np.pi / SIDES
        self.groups = {}
        self.target = None
        self.msaa = None

    def replace(self, name, key, build):
        if name in self.groups:
            old, meshes = self.groups[name]
            if old is key:
                return
            for vao, buf, *_ in meshes:
                vao.release()
                buf.release()
        meshes = []
        self.groups[name] = key, meshes
        for kind, data, color in build():
            if not len(data):
                continue
            strip = kind == "strip"
            program = self.programs["strip" if strip else "solid"]
            buf = self.ctx.buffer(np.asarray(data, dtype="f4"))
            layout = (buf, "4f /i", "edge") if strip else (buf, "3f 3f", "position", "normal")
            vao = self.ctx.vertex_array(program, [layout])
            meshes.append((vao, buf, kind, color, len(data)))

    def draw(self, size, camera, scale, pan, centre, tip, paths):
        ctx, gl = self.ctx, self.gl
        if not self.target or self.target.size != size:
            self.free_target()
            self.target = ctx.simple_framebuffer(size, components=4)
            if ctx.max_samples >= 4:
                self.msaa = ctx.simple_framebuffer(size, components=4, samples=4)
        target = self.msaa or self.target
        target.use()
        ctx.enable_only(gl.DEPTH_TEST)
        target.clear(0, 0, 0, 0)
        for prog in self.programs.values():
            prog["camera"].write(np.array(camera, dtype="f4").T.copy())
            prog["scale"] = scale
            prog["pan"] = pan
        for name, (_, meshes) in self.groups.items():
            if (name == "tool" and tip is None) or (name == "path" and not paths):
                continue
            offset = np.subtract(tip if name == "tool" else (0, 0, 0), centre)
            for vao, _, kind, color, count in meshes:
                prog = vao.program
                prog["offset"] = tuple(offset)
                prog["metal"] = color
                prog["unlit"] = kind == "line"
                if kind == "strip":
                    vao.render(gl.TRIANGLE_STRIP, 2 * (SIDES + 1), instances=count)
                else:
                    vao.render(gl.LINES if kind == "line" else gl.TRIANGLES, count)
        if self.msaa:
            ctx.copy_framebuffer(self.target, self.msaa)
        return self.target.read(components=4)

    def free_target(self):
        for target in (self.msaa, self.target):
            if target:
                for attachment in (*target.color_attachments, target.depth_attachment):
                    attachment.release()
                target.release()
        self.target = self.msaa = None

    def close(self):
        with self.ctx:
            for name in self.groups:
                self.replace(name, object(), list)
            self.free_target()
            for program in self.programs.values():
                program.release()
        self.ctx.release()
