"""Index of AutoCAD 2026 and Mechanical 2026 ActiveX methods."""

from functools import lru_cache
import json
from pathlib import Path

from .drawing import DrawingError

LIBRARIES = ("AutoCAD", "AcadmAuto", "SymBBAuto", "GEAuto")
JP_METHODS = {
    "線分を追加": "AddLine", "円を追加": "AddCircle", "円弧を追加": "AddArc", "点を追加": "AddPoint",
    "円柱を追加": "AddCylinder", "直方体を追加": "AddBox", "球を追加": "AddSphere",
    "文字を追加": "AddText", "複数行文字を追加": "AddMText", "寸法を追加": "AddDimAligned",
    "移動": "Move", "回転": "Rotate", "コピー": "Copy", "削除": "Delete",
    "外接ボックス": "GetBoundingBox", "全体表示": "ZoomExtents", "図面を再作図": "Regen",
    "部品表管理": "BOMMgr", "部品リストを出力": "ExportPartList",
    "拡張機能を取得": "GetInterfaceObject",
}


@lru_cache(maxsize=1)
def reference() -> dict:
    path = Path(__file__).with_name("autodesk_2026_methods.json")
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def method_index() -> dict[str, dict]:
    return {entry["name"].casefold(): entry for entry in reference()["methods"]}


def method_entry(name: str) -> dict:
    try:
        return method_index()[name.casefold()]
    except KeyError as error:
        raise DrawingError(f"AutoCAD 2026のカタログにないメソッドです。{name}") from error


def _owner_matches(owner: str, interface: str) -> bool:
    if owner in {"All drawing objects", "All collections"}:
        return True
    return interface.casefold() in {owner.casefold(), ("IAcad" + owner).casefold(), ("Acad" + owner).casefold()}


def select_interfaces(entry: dict, library: str | None, interface: str | None) -> list[dict]:
    variants = entry["declarations"]
    return [
        item for item in variants
        if (library is None or item["library"] == library)
        and (interface is None or any(_owner_matches(owner, interface) for owner in item["owners"]))
    ]


def search_methods(query: str = "", library: str | None = None) -> dict:
    """Select methods while preserving the declarations applicable to the selected library."""
    data = reference()
    query = query.casefold().strip()
    methods = []
    for entry in data["methods"]:
        declarations = select_interfaces(entry, library, None)
        if not declarations:
            continue
        aliases = [alias for alias, name in JP_METHODS.items() if name == entry["name"]]
        if query and not any(query in word.casefold() for word in (entry["name"], *aliases)):
            declarations = [
                item for item in declarations
                if any(query in owner.casefold() for owner in item["owners"])
            ]
            if not declarations:
                continue
        result = {"name": entry["name"], "declarations": declarations}
        if aliases:
            result["ja_aliases"] = aliases
        methods.append(result)
    return {"release": data["release"], "sources": data["sources"], "method_count": len(methods), "methods": methods}
