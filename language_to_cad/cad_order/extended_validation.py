"""Geometry and argument checks for operation families added to JSON v2."""

import math

from .drawing import DrawingError


MAX_COUNT = 128
MIN_LENGTH = 1e-6
UNHANDLED = object()


def _point_list(value, minimum, maximum, point):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise DrawingError(f"頂点数を {minimum}～{maximum} 点で指定してください。")
    points = tuple(point(item) for item in value)
    if any(a == b for a, b in zip(points, points[1:])):
        raise DrawingError("連続する頂点が重複しています。")
    return points


def _count(value):
    if type(value) is not int or not 1 <= value <= MAX_COUNT:
        raise DrawingError(f"個数は1～{MAX_COUNT}の整数で指定してください。")
    return value


def _vector(value, point):
    result = point(value)
    if math.hypot(*result) < MIN_LENGTH:
        raise DrawingError("方向ベクトルの長さを正にしてください。")
    return result


def _subtract(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _normal(a, b, c):
    u, v = _subtract(b, a), _subtract(c, a)
    return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def _plane(points):
    normal = _normal(*points[:3])
    if math.hypot(*normal) < MIN_LENGTH ** 2:
        raise DrawingError("最初の3点は同一直線上に置けません。")
    return normal


def _face(points, polygon):
    normal = _plane(points)
    component = max(range(3), key=lambda i: abs(normal[i]))
    origin = points[0]
    if len(points) == 4:
        distance = abs(sum(x * y for x, y in zip(normal, _subtract(points[3], origin)))) / math.hypot(*normal)
        if distance > MIN_LENGTH:
            raise DrawingError("面の4頂点は同一平面上に配置してください。")
    projected = tuple(tuple(x for i, x in enumerate(p) if i != component) for p in points)
    polygon(projected)


def _read_text(value, *, multiline=False, empty=False):
    if (not isinstance(value, str) or len(value) > (2048 if multiline else 256)
            or (not empty and not value.strip())):
        raise DrawingError("文字列の長さが許容範囲外です。")
    if not all(c.isprintable() or (multiline and c == "\n") for c in value):
        raise DrawingError("使用できない制御文字があります。")
    return value


def _table(value):
    if not isinstance(value, list) or not 3 <= len(value) <= 40 or not isinstance(value[0], list):
        raise DrawingError("表は3～40行で指定してください。")
    count = len(value[0])
    if not 2 <= count <= 12 or any(not isinstance(row, list) or len(row) != count for row in value):
        raise DrawingError("表は各行の列数を揃え、2～12列で指定してください。")
    if any(cell != "" for cell in value[0][1:]):
        raise DrawingError("先頭行は表題行です。2列目以降は空欄にしてください。")
    return tuple(tuple(_read_text(cell, empty=True) for cell in row) for row in value)


def convert(kind, value, number, vector, xy, polygon):
    def xyz(raw):
        return vector(raw, 3, number)

    if kind in {"points3", "leader_points", "face3", "face2", "quad2", "plane"}:
        specs = {"points3": (2, 256, xyz), "leader_points": (2, 3, xyz), "face3": (3, 4, xyz),
                 "face2": (3, 4, xy), "quad2": (4, 4, xy), "plane": (3, 3, xyz)}
        points = _point_list(value, *specs[kind])
        if kind == "face3":
            _face(points, polygon)
        elif kind in ("face2", "quad2"):
            polygon(points)
        elif kind == "plane":
            _plane(points)
        return points
    if kind == "vector2":
        return _vector(value, xy)
    if kind == "vector3":
        return _vector(value, xyz)
    if kind == "nonnegative":
        return number(value, 0)
    if kind == "factor":
        return number(value, 0.001, 1000.0)
    if kind == "nonzero":
        parsed = number(value)
        if abs(parsed) < MIN_LENGTH:
            raise DrawingError("距離は0以外を指定してください。")
        return parsed
    if kind == "count":
        return _count(value)
    if kind == "counts":
        return vector(value, 3, _count)
    if kind == "indices":
        if not isinstance(value, list) or not 1 <= len(value) <= 256:
            raise DrawingError("面を1～256組指定してください。")
        rows = []
        for face in value:
            if not isinstance(face, list) or len(face) not in (3, 4):
                raise DrawingError("ポリフェースの面は3個または4個の頂点番号で指定してください。")
            if any(type(i) is not int or not 1 <= i <= 256 for i in face) or len(set(face)) != len(face):
                raise DrawingError("面は1始まりの重複しない頂点番号で指定してください。")
            rows.append(tuple(face))
        return tuple(rows)
    if kind == "profiles":
        if not isinstance(value, list) or len(value) > 8:
            raise DrawingError("内周は8個まで指定できます。")
        loops = tuple(_point_list(item, 3, 128, xy) for item in value)
        for loop in loops:
            polygon(loop)
        return loops
    if kind == "pattern":
        if value not in ("SOLID", "ANSI31", "ANSI32", "ANSI33", "ANSI34", "ANSI35", "ANSI36", "ANSI37", "ANSI38"):
            raise DrawingError("ハッチングはSOLIDまたはANSI31～ANSI38のパターンを指定してください。")
        return value
    if kind == "multitext":
        return _read_text(value, multiline=True)
    if kind == "table":
        return _table(value)
    return UNHANDLED


def _edges(loop):
    return zip(loop, loop[1:] + loop[:1])


def _contains(loop, point):
    x, y = point
    inside = False
    for (ax, ay), (bx, by) in _edges(loop):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def _check_holes(outer, holes, intersects):
    previous = []
    for hole in holes:
        if not _contains(outer, hole[0]):
            raise DrawingError("ハッチングの内周は外周の内側に指定してください。")
        for other in (outer, *previous):
            if any(intersects(a, b, c, d) for a, b in _edges(hole) for c, d in _edges(other)):
                raise DrawingError("ハッチングの境界が交差または接触しています。")
        if any(_contains(other, hole[0]) or _contains(hole, other[0]) for other in previous):
            raise DrawingError("ハッチングの内周を入れ子にできません。")
        previous.append(hole)


def validate_extended(key, p, polygon, cross, intersects):
    if key in {"ray", "xline"} and p["base"] == p["through"]:
        raise DrawingError("基点と通過点を異なる点にしてください。")
    if key == "polyline3d" and p["closed"] and (len(p["vertices"]) < 3 or p["vertices"][0] == p["vertices"][-1]):
        raise DrawingError("閉じた3Dポリラインは3点以上で、終点に始点を重複させず指定してください。")
    if key == "grid_mesh" and (min(p["rows"], p["columns"]) < 2 or p["rows"] * p["columns"] != len(p["vertices"])):
        raise DrawingError("行・列はそれぞれ2以上で、行数×列数と頂点数を一致させてください。")
    if key == "polyface":
        vertices = p["vertices"]
        if len(vertices) < 4 or any(max(face) > len(vertices) for face in p["faces"]):
            raise DrawingError("ポリフェースには4頂点以上と有効な頂点番号が必要です。")
        for face in p["faces"]:
            _face(tuple(vertices[index - 1] for index in face), polygon)
    if key == "hatch":
        _check_holes(p["outer"], p["holes"], intersects)
    if key in {"mirror", "dim_rotated"} and p["start"] == p["end"]:
        raise DrawingError("同一点を2回使用できません。")
    if key == "dim_rotated":
        angle = math.radians(p["angle_deg"])
        dx, dy = _subtract(p["end"], p["start"])
        if abs(dx * math.cos(angle) + dy * math.sin(angle)) < MIN_LENGTH:
            raise DrawingError("計測方向の投影長が0になります。")
    if key in {"dim_angular", "dim_threepoint"} and abs(cross(p["vertex"], p["start"], p["end"])) < MIN_LENGTH ** 2:
        raise DrawingError("角度寸法の頂点・始点・終点は同一直線上に置けません。")
    if key in {"dim_radial", "dim_jogged"} and p["center"] == p["chord"]:
        raise DrawingError("中心と円周点が同一です。")
    if key == "dim_diametric" and p["chord"] == p["far_chord"]:
        raise DrawingError("直径の両端が同一です。")
    if key == "dim_ordinate" and p["point"] == p["leader_end"]:
        raise DrawingError("計測点と引出端が同一です。")
    if key == "dim_arc":
        a, b = math.dist(p["center"], p["start"]), math.dist(p["center"], p["end"])
        if a < MIN_LENGTH or not math.isclose(a, b, rel_tol=1e-9, abs_tol=MIN_LENGTH) or p["start"] == p["end"]:
            raise DrawingError("弧の両端は同じ半径の異なる2点にしてください。")
    if key == "torus" and p["radius"] <= p["tube"]:
        raise DrawingError("中心半径は管半径より大きくしてください。")
    if key in {"elliptical_cylinder", "elliptical_cone"} and p["major"] < p["minor"]:
        raise DrawingError("長半径は短半径以上にしてください。")
    if key == "revolve":
        axis_point = p["axis_point"]
        axis_end = tuple(a + b for a, b in zip(axis_point, p["axis"]))
        signs = [cross(axis_point, axis_end, point) for point in p["profile"]]
        if not MIN_LENGTH <= p["angle_deg"] <= 360 or (min(signs) < -MIN_LENGTH and max(signs) > MIN_LENGTH):
            raise DrawingError("回転角は0度より大きく360度以下で、回転軸は断面を横切らないように指定してください。")
    if key == "sweep":
        path = p["path"]
        if path[0][2] != 0 or any(point[2] <= 0 for point in path[1:]) or path[0][:2] != path[1][:2]:
            raise DrawingError("経路はXY平面から垂直に立ち上げ、残りは正のZ側でつないでください。")
    if key == "rect_array":
        count = math.prod(p["counts"])
        if not 2 <= count <= MAX_COUNT or p["counts"][0] * p["counts"][1] < 2:
            raise DrawingError("矩形配列は2～128個で、行または列を2以上にしてください。")
        if any(n > 1 and abs(distance) < MIN_LENGTH for n, distance in zip(p["counts"], p["spacing"])):
            raise DrawingError("複製する向きには0以外の間隔を指定してください。")
    if key == "polar_array" and (p["count"] < 2 or abs(p["angle_deg"]) < MIN_LENGTH):
        raise DrawingError("円形配列は2個以上で、充填角を0度以外にしてください。")
