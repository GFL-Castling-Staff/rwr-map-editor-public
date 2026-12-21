"""编辑器的程序化预览几何。局部坐标 Y 向上，贴图从左上角起算。"""

import math
import random
import struct

from rwrmap.core.models import Part


class Surface:
    def __init__(self):
        self.vertices = []
        self.indices = []

    def face(self, points, normal, repeat=(1, 1)):
        start = len(self.vertices)
        u, v = repeat
        uv = [(0, v), (u, v), (u, 0), (0, 0)]
        for p, coords in zip(points, uv):
            self.vertices.append((*p, *normal, *coords))
        self.indices.extend((start, start+1, start+2))
        if len(points) == 4:
            self.indices.extend((start, start+2, start+3))

    def part(self):
        low = tuple(min(p[i] for p in self.vertices) for i in range(3))
        high = tuple(max(p[i] for p in self.vertices) for i in range(3))
        return Part(b"".join(struct.pack("<8f", *v) for v in self.vertices),
                    struct.pack(f"<{len(self.indices)}I", *self.indices), low, high)


def surface(kind, u=1, v=1):
    """立面朝向局部 +Z。屋顶与墙体分批，避免给屋面套用立面图集。"""
    s = Surface()
    if kind == "face":
        s.face([(-.5, 0, 0), (.5, 0, 0), (.5, 1, 0), (-.5, 1, 0)], (0, 0, 1), (u, v))
    elif kind == "flat":
        s.face([(-.5, 0, .5), (.5, 0, .5), (.5, 0, -.5), (-.5, 0, -.5)], (0, 1, 0), (u, v))
    elif kind == "raised":
        # 四坡顶，长轴沿 X。外轮廓略伸出墙体。
        for z in (-1, 1):
            s.face([(-.5*z, 0, .5*z), (.5*z, 0, .5*z), (.26*z, 1, 0), (-.26*z, 1, 0)],
                   (0, .94, .34*z), (u, v))
            s.face([(.5*z, 0, .5*z), (.5*z, 0, -.5*z), (.26*z, 1, 0)],
                   (.34*z, .94, 0), (v, v))
    else:
        raise ValueError(kind)
    return s.part()


def _limb(surface, origin, end, r0, r1):
    # 横截面始终近似垂直枝干。
    x, y, z = (b-a for a, b in zip(origin, end))
    length = math.hypot(x, y, z)
    span = math.hypot(x, y)
    ax = (y/span, -x/span, 0)
    az = (x*z/span/length, y*z/span/length, -span/length)

    def ring(p, r, t):
        return tuple(a+r*(math.cos(t)*b+math.sin(t)*c) for a,b,c in zip(p, ax, az))

    for i in range(6):
        a, b = i*math.pi/3, (i+1)*math.pi/3
        surface.face([ring(origin, r0, a), ring(origin, r0, b), ring(end, r1, b), ring(end, r1, a)],
                     ring((0, 0, 0), 1, (a+b)/2))


def tree(variant, branches):
    """稳定的枝干与交错叶簇，整片林地共享有限组几何。"""
    rng = random.Random(variant)
    bark, leaves = Surface(), Surface()
    _limb(bark, (0, -.04, 0), (.013, .91, 0), .036, .009)
    for i in range(branches):
        t = i*2.39996 + variant
        level = i / branches
        reach = (.32 - .19*level) * rng.uniform(.78, 1.1)
        x, z = math.cos(t)*reach, math.sin(t)*reach
        y = .49 + level*.43 + rng.uniform(-.05, .05)
        _limb(bark, (0, y-.18, 0), (x, y, z), .015, .005)
        for j in range(3):
            a = t + j*math.pi/3
            size = rng.uniform(.16, .25) * (1-.24*level)
            dx, dz = math.cos(a)*size, math.sin(a)*size
            tilt = (.2, .8, 1.35)[j]
            nx, nz = -math.sin(a), math.cos(a)
            side = size*math.sin(tilt)
            rise = size*math.cos(tilt)*.76
            leaves.face([(x+dx*k+nx*side*l, y+rise*l, z+dz*k+nz*side*l)
                         for k,l in ((-1,-1),(1,-1),(1,1),(-1,1))],
                        (-nx*math.cos(tilt), math.sin(tilt), -nz*math.cos(tilt)))
    return bark.part(), leaves.part()
