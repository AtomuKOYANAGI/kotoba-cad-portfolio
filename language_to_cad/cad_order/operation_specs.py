"""Additional JSON v2 operations and their documented ActiveX methods."""

from dataclasses import dataclass


@dataclass(frozen=True)
class OperationSpec:
    japanese: str
    category: str
    result: str
    fields: tuple[tuple[str, str, str], ...]
    activex: str


def op(japanese, category, result, methods, *fields):
    return OperationSpec(japanese, category, result, fields, methods)


POS = ("position", "位置", "xyz")
XY = ("position", "位置", "xy")
POINTS = ("vertices", "頂点", "points3")
PROFILE = ("profile", "断面", "profile")
CENTER = ("center", "中心", "xyz")
HEIGHT = ("height", "高さ", "length")
TEXT = ("text", "内容", "text")
SOURCE = ("source", "元図形", "ref")
SOLID = ("source", "立体", "ref")
BASE = ("base", "基点", "xyz")
ANGLE = ("angle_deg", "角度", "angle")
PLANE = ("plane", "平面上の3点", "plane")
START = ("start", "始点", "xy")
END = ("end", "終点", "xy")
LABEL = ("label_at", "寸法線位置", "xy")
VERTEX = ("vertex", "頂点", "xy")
LEADER = ("leader", "引出線長", "nonnegative")
AXIS = ("axis", "軸方向", "vector3")
MAJOR = ("major", "長半径", "length")
MINOR = ("minor", "短半径", "length")

EXTENDED_SPECS = {
    "point": op("点", "2D・曲線", "point", "AddPoint", POS),
    "ray": op("半直線", "2D・曲線", "curve", "AddRay", BASE, ("through", "通過点", "xyz")),
    "xline": op("構築直線", "2D・曲線", "curve", "AddXline", BASE, ("through", "通過点", "xyz")),
    "polyline3d": op("3Dポリライン", "2D・曲線", "curve", "Add3DPoly", POINTS, ("closed", "閉じる", "boolean")),
    "spline": op("スプライン", "2D・曲線", "curve", "AddSpline", POINTS,
                 ("start_tangent", "始点接線", "vector3"), ("end_tangent", "終点接線", "vector3")),
    "face": op("3D面", "面・メッシュ", "surface", "Add3DFace", ("vertices", "頂点", "face3")),
    "flat_fill": op("塗りつぶし面", "面・メッシュ", "surface", "AddSolid", ("vertices", "頂点", "face2")),
    "trace": op("トレース", "面・メッシュ", "surface", "AddTrace", ("vertices", "頂点", "quad2")),
    "grid_mesh": op("格子メッシュ", "面・メッシュ", "mesh", "Add3DMesh", POINTS,
                    ("rows", "行数", "count"), ("columns", "列数", "count")),
    "polyface": op("ポリフェースメッシュ", "面・メッシュ", "mesh", "AddPolyfaceMesh", POINTS, ("faces", "面", "indices")),
    "region": op("領域", "面・メッシュ", "region", "AddLightWeightPolyline, AddRegion", PROFILE),
    "hatch": op("ハッチング", "注記", "annotation", "AddLightWeightPolyline, AddHatch, AppendOuterLoop, AppendInnerLoop, Evaluate",
                ("outer", "外周", "profile"), ("holes", "内周", "profiles"), ("pattern", "パターン", "pattern"),
                ("scale", "尺度", "factor"), ("angle_deg", "角度", "angle")),
    "mtext": op("複数行文字", "注記", "annotation", "AddMText", XY, ("width", "幅", "length"),
                ("height", "文字高", "length"), ("text", "内容", "multitext")),
    "leader": op("引出線", "注記", "annotation", "AddLeader", ("vertices", "頂点", "leader_points"),
                 ("arrow", "矢印", "boolean")),
    "table": op("表", "注記", "annotation", "AddTable, SetText", XY, ("row_height", "行高", "length"),
                ("col_width", "列幅", "length"), ("cells", "セル", "table")),
    "tolerance": op("幾何公差枠", "注記", "annotation", "AddTolerance", TEXT, XY, ("direction", "方向", "vector2")),
    "dim_rotated": op("回転寸法", "寸法", "annotation", "AddDimRotated", START, END, LABEL, ANGLE),
    "dim_radial": op("半径寸法", "寸法", "annotation", "AddDimRadial", ("center", "中心", "xy"),
                    ("chord", "円周点", "xy"), LEADER),
    "dim_diametric": op("直径寸法", "寸法", "annotation", "AddDimDiametric", ("chord", "直径始点", "xy"),
                      ("far_chord", "直径終点", "xy"), LEADER),
    "dim_angular": op("角度寸法", "寸法", "annotation", "AddDimAngular", VERTEX, START, END, LABEL),
    "dim_threepoint": op("3点角度寸法", "寸法", "annotation", "AddDim3PointAngular", VERTEX, START, END, LABEL),
    "dim_ordinate": op("座標寸法", "寸法", "annotation", "AddDimOrdinate", ("point", "計測点", "xy"),
                      ("leader_end", "引出端", "xy"), ("x_axis", "X座標", "boolean")),
    "dim_arc": op("弧長寸法", "寸法", "annotation", "AddDimArc", ("center", "円弧中心", "xy"), START, END, LABEL),
    "dim_jogged": op("折り曲げ半径寸法", "寸法", "annotation", "AddDimRadialLarge", ("center", "円弧中心", "xy"),
                    ("chord", "円周点", "xy"), ("override", "仮中心", "xy"), ("jog", "折点", "xy"), ANGLE),
    "wedge": op("くさび", "3D", "solid", "AddWedge", CENTER, ("size", "サイズ", "size")),
    "torus": op("トーラス", "3D", "solid", "AddTorus", CENTER,
                ("radius", "中心半径", "length"), ("tube", "管半径", "length")),
    "elliptical_cylinder": op("楕円柱", "3D", "solid", "AddEllipticalCylinder", CENTER, MAJOR, MINOR, HEIGHT),
    "elliptical_cone": op("楕円錐", "3D", "solid", "AddEllipticalCone", CENTER, MAJOR, MINOR, HEIGHT),
    "revolve": op("回転体", "3D", "solid", "AddLightWeightPolyline, AddRegion, AddRevolvedSolid",
                  PROFILE, ("axis_point", "軸上点", "xy"), ("axis", "軸方向", "vector2"), ANGLE),
    "sweep": op("経路押し出し", "3D", "solid", "AddLightWeightPolyline, AddRegion, AddLine, Add3DPoly, AddExtrudedSolidAlongPath",
                PROFILE, ("path", "経路", "points3")),
    "scale": op("等倍尺度変更", "変形", "inherits", "ScaleEntity", SOURCE, BASE, ("factor", "倍率", "factor")),
    "mirror": op("2D鏡像", "変形", "inherits", "Mirror", SOURCE, START, END),
    "mirror3d": op("3D鏡像", "変形", "inherits", "Mirror3D", SOURCE, PLANE),
    "rotate": op("回転", "変形", "inherits", "Rotate", SOURCE, BASE, ANGLE),
    "move": op("移動", "変形", "inherits", "Move", SOURCE, ("translation", "変位", "xyz")),
    "offset": op("オフセット", "変形", "group", "Offset", SOURCE, ("distance", "距離", "nonzero")),
    "explode": op("分解", "変形", "group", "Explode", SOURCE),
    "rect_array": op("矩形配列", "組立", "group", "ArrayRectangular", SOURCE,
                    ("counts", "行列層数", "counts"), ("spacing", "行列層間隔", "xyz")),
    "polar_array": op("円形配列", "組立", "group", "ArrayPolar", SOURCE, BASE,
                     ("count", "個数", "count"), ANGLE),
    "section": op("断面領域", "3D", "region", "SectionSolid", SOLID, PLANE),
    "slice": op("立体切断", "3D", "solid", "SliceSolid", SOLID, PLANE, ("negative", "負側を残す", "boolean")),
    "block_insert": op("ブロック挿入", "組立", "block", "Blocks.Add, InsertBlock",
                       ("members", "ブロック構成", "refs"), POS, ("factor", "倍率", "factor"), ANGLE),
}

EXTENDED_ALIASES = {
    "補助直線": "xline", "面ハッチ": "hatch", "引き出し線": "leader",
    "集計表": "table", "GD&T": "tolerance", "弧の長さ寸法": "dim_arc",
    "リング": "torus", "旋削": "revolve", "スイープ": "sweep",
    "ミラー": "mirror", "対称複製": "mirror3d", "パターン配列": "rect_array",
    "繰り返し": "polar_array", "断面抽出": "section", "半割り": "slice",
    "ブロック": "block_insert", "等方スケール": "scale",
}
