"""DXF outline import - script generation for FreeCADCmd."""

from __future__ import annotations

import json

# Loads a DXF outline: closed contours become one face, inner contours are holes.
# readDXF is FreeCAD's C++ importer (honours $INSUNITS, needs no dialog); Import.insert and
# Part.insert refuse .dxf.
DXF_PROFILE = """
def load_dxf_profile(path, doc):
    import Import
    Import.readDXF(path, doc.Name)
    doc.recompute()
    edges = [e for o in doc.Objects if hasattr(o, "Shape") for e in o.Shape.Edges]
    wires = [Part.Wire(group) for group in Part.sortEdges(edges)] if edges else []
    closed = [w for w in wires if w.isClosed()]
    face = Part.makeFace(closed, "Part::FaceMakerBullseye") if closed else None
    return wires, closed, face
"""


def script_import_dxf(
    *,
    file_name: str,
    thickness_mm: float,
    export_path: str,
    label: str = "Board",
    document_label: str = "DxfDoc",
) -> str:
    """Generate script that extrudes a DXF outline to a solid and writes STEP, STL or FCStd."""
    return f"""
import FreeCAD, Part, json, os
{DXF_PROFILE}
doc = FreeCAD.newDocument({json.dumps(document_label)})
export_path = {json.dumps(export_path)}
wires, closed, face = load_dxf_profile({json.dumps(file_name)}, doc)
if face is None:
    message = "No closed outline in the DXF (" + str(len(wires)) + " open contours)"
    print(json.dumps({{"success": False, "error": message}}), flush=True)
    raise SystemExit(0)

shape = face.extrude(FreeCAD.Vector(0, 0, {float(thickness_mm)}))
for old in [o.Name for o in doc.Objects]:
    if doc.getObject(old):
        doc.removeObject(old)
obj = doc.addObject("Part::Feature", {json.dumps(label)})
obj.Shape = shape
doc.recompute()
ext = os.path.splitext(export_path)[1].lower()
if ext == ".fcstd":
    doc.saveAs(export_path)
elif ext == ".stl":
    import Mesh
    Mesh.export([obj], export_path)
else:
    shape.exportStep(export_path)

bbox = shape.BoundBox
payload = {{
    "closed_contours": len(closed),
    "open_contours": len(wires) - len(closed),
    "solids": len(shape.Solids),
    "thickness_mm": {float(thickness_mm)},
    "profile_area_mm2": round(float(face.Area), 3),
    "volume_mm3": round(float(shape.Volume), 3),
    "bounds_mm": {{
        "dx": round(bbox.XLength, 3),
        "dy": round(bbox.YLength, 3),
        "dz": round(bbox.ZLength, 3),
        "xmin": round(bbox.XMin, 3),
        "xmax": round(bbox.XMax, 3),
        "ymin": round(bbox.YMin, 3),
        "ymax": round(bbox.YMax, 3),
        "zmin": round(bbox.ZMin, 3),
        "zmax": round(bbox.ZMax, 3),
    }},
    "is_valid": shape.isValid(),
    "size_kb": round(os.path.getsize(export_path) / 1024, 1),
}}
print(json.dumps({{"success": True, "data": payload}}))
FreeCAD.closeDocument(doc.Name)
"""
