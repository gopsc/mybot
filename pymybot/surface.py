"""Local-space visual primitives shared by Qt and the offscreen camera.

Positions and UV distances are in metres. Split vertices at seams, never round
repeat counts: the last tile is clipped by the edge, not resized to fit.
"""
import math


def tile_extent(options, pixels):
    if options.get("texture_mode") == "stretch":
        return None
    width = options.get("tile_size", 0.1)
    return width, width * pixels[1] / pixels[0]


def surface_mesh(kind, dimensions, tile):
    """Return (position, normal, uv) vertices and CCW triangles, Y up.

    Capsules use the length of the straight section for dimensions[1].
    """
    x, y, z = (v / 2 for v in dimensions)
    vertices, faces = [], []

    def vertex(point, normal, u, v, width, height):
        du, dv = tile or (width, height)
        vertices.append((point, normal, (u / du, v / dv)))

    def quad(a, b, c, d):
        faces.extend(((a, b, c), (a, c, d)))

    if kind == "cube":
        # U cross V points out of each face. All faces start at a tile edge.
        for axis, u, v in ((2, 0, 1), (0, 2, 1), (1, 0, 2)):
            for sign in (1, -1):
                base = len(vertices)
                normal = [0, 0, 0]
                normal[axis] = sign
                for i, j in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    p = [0, 0, 0]
                    p[axis] = dimensions[axis] * sign / 2
                    p[u] = dimensions[u] * (i - 0.5) * sign * (1 if axis == 2 else -1)
                    p[v] = dimensions[v] * (j - 0.5)
                    vertex(tuple(p), tuple(normal), i * dimensions[u], j * dimensions[v],
                           dimensions[u], dimensions[v])
                quad(base, base + 1, base + 2, base + 3)
        return vertices, faces

    steps = 48
    circle = [(math.sin(math.tau * i / steps), math.cos(math.tau * i / steps)) for i in range(steps)]
    circle.append(circle[0])
    # Integrate the elliptical circumference rather than scaling by diameter.
    def arc(a, b, start, end):
        mid = (start + end) / 2
        return (end - start) * math.hypot(a * math.cos(mid), b * math.sin(mid))

    distances = [0.0]
    for i in range(steps):
        distances.append(distances[-1] + arc(x, z, math.tau * i / steps, math.tau * (i + 1) / steps))
    if kind == "cylinder":
        rings = [(1, -y, 0, 0), (1, y, 0, 2 * y)]
    else:
        # Latitude/longitude has an unavoidable singularity at each pole.
        cap = kind == "capsule"
        ry = x if cap else y
        half = y if cap else 0
        rings = []
        distance = 0
        for i in range(-12, 13):
            angle = i * math.pi / 24
            if rings:
                distance += arc(ry, (x + z) / 2, angle - math.pi / 24, angle)
            rings.append((math.cos(angle), ry * math.sin(angle) + (half if i > 0 else -half),
                          math.sin(angle) / ry, distance))
            if i == 0 and cap:
                distance += 2 * half
                rings.append((1, half, 0, distance))
    for row, (r, h, ny, distance) in enumerate(rings):
        for i, (s, c) in enumerate(circle):
            normal = (r * s / x, ny, r * c / z)
            length = math.hypot(*normal)
            vertex((r * x * s, h, r * z * c), tuple(t / length for t in normal),
                   distances[i], distance, distances[-1], rings[-1][-1])
            if row and i:
                d = len(vertices) - 1
                a = d - steps - 2
                if rings[row - 1][0] > 1e-8:
                    faces.append((a, a + 1, d))
                if r > 1e-8:
                    faces.append((a, d, d - 1))
    if kind == "cylinder":
        for sign in (-1, 1):
            center = len(vertices)
            normal = (0, sign, 0)
            vertex((0, sign * y, 0), normal, x, z, 2 * x, 2 * z)
            for i, (s, c) in enumerate(circle):
                vertex((x * s, sign * y, z * c), normal, x * (1 + s), z * (1 - sign * c), 2 * x, 2 * z)
                if i:
                    a = center + i
                    faces.append((center, a, a + 1) if sign > 0 else (center, a + 1, a))
    return vertices, faces
