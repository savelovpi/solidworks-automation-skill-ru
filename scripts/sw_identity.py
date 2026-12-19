"""Map SOLIDWORKS faces to persistent references and tessellation data."""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

try:
    from .sw_connect import connect_solidworks, get_com_member, open_document
except ImportError:
    from sw_connect import connect_solidworks, get_com_member, open_document

SCHEMA_VERSION = "1.0"
IDENTITY_KIND = "solidworks-face-identity"
SURFACE_PROBES = ("IsPlane", "IsCylinder", "IsCone", "IsSphere", "IsTorus")
SURFACE_PARAMS = {
    "cylinder": "CylinderParams",
    "cone": "ConeParams",
    "sphere": "SphereParams",
    "torus": "TorusParams",
}


class IdentityExtractionError(RuntimeError):
    """Stable face identity could not be obtained."""


def _face_pid(extension: Any, face: Any) -> bytes:
    value = get_com_member(extension, "GetPersistReference3", face)
    if isinstance(value, (bytes, memoryview)):
        data = bytes(value)
    elif isinstance(value, (list, tuple)) and value:
        data = bytes(bytearray(int(item) & 0xFF for item in value))
    else:
        raise IdentityExtractionError("Face lacks a persistent reference ID")
    if not data:
        raise IdentityExtractionError("Persistent face reference ID is empty")
    return data


def _surface_info(face: Any) -> tuple[str, list[float] | None]:
    surface = get_com_member(face, "GetSurface", default=None)
    if surface is None:
        return "unknown", None
    for probe in SURFACE_PROBES:
        try:
            if not get_com_member(surface, probe):
                continue
        except Exception:
            continue
        kind = probe[2:].lower()
        params_name = SURFACE_PARAMS.get(kind)
        params = None
        if params_name:
            try:
                params = [float(value) for value in get_com_member(surface, params_name)]
            except Exception:
                params = None
        return kind, params
    return "other", None


def _face_triangles(face: Any) -> list[float]:
    """Read triangles in meters and retry with the alternate tessellation flag if necessary."""
    value = get_com_member(face, "GetTessTriangles", True)
    if value:
        return [float(item) for item in value]
    value = get_com_member(face, "GetTessTriangles", False)
    if not value:
        return []
    return [float(item) / 1000.0 for item in value]


def _component_matrix(component: Any) -> list[float] | None:
    """Convert SOLIDWORKS ArrayData into a component transform."""
    try:
        transform = get_com_member(component, "Transform2")
        data = [float(value) for value in get_com_member(transform, "ArrayData")]
    except Exception:
        return None
    if len(data) < 12:
        return None
    identity = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
    if all(abs(data[index] - identity[index]) < 1e-12 for index in range(12)):
        return None
    return data


def _apply_matrix(matrix: list[float] | None, x: float, y: float, z: float) -> tuple[float, float, float]:
    if matrix is None:
        return x, y, z
    return (
        matrix[0] * x + matrix[1] * y + matrix[2] * z + matrix[9],
        matrix[3] * x + matrix[4] * y + matrix[5] * z + matrix[10],
        matrix[6] * x + matrix[7] * y + matrix[8] * z + matrix[11],
    )


def _compose_matrix(parent: list[float] | None, child: list[float] | None) -> list[float] | None:
    """Compose parent and child transforms in model order."""
    if parent is None:
        return child
    if child is None:
        return parent
    a, b = parent, child
    rotation = [
        a[0] * b[0] + a[1] * b[3] + a[2] * b[6],
        a[0] * b[1] + a[1] * b[4] + a[2] * b[7],
        a[0] * b[2] + a[1] * b[5] + a[2] * b[8],
        a[3] * b[0] + a[4] * b[3] + a[5] * b[6],
        a[3] * b[1] + a[4] * b[4] + a[5] * b[7],
        a[3] * b[2] + a[4] * b[5] + a[5] * b[8],
        a[6] * b[0] + a[7] * b[3] + a[8] * b[6],
        a[6] * b[1] + a[7] * b[4] + a[8] * b[7],
        a[6] * b[2] + a[7] * b[5] + a[8] * b[8],
    ]
    translation = [
        a[0] * b[9] + a[1] * b[10] + a[2] * b[11] + a[9],
        a[3] * b[9] + a[4] * b[10] + a[5] * b[11] + a[10],
        a[6] * b[9] + a[7] * b[10] + a[8] * b[11] + a[11],
    ]
    return rotation + translation


def _walk_component_faces(
    assembly_doc: Any,
    parent_matrix: list[float] | None,
    prefix: str,
    depth: int,
) -> Iterable[tuple[Any, Any, list[float] | None, str, str]]:
    if depth > 4:
        return
    try:
        components = get_com_member(assembly_doc, "GetComponents", False) or []
    except Exception:
        components = []
    for component in components:
        component_doc = get_com_member(component, "GetModelDoc2", default=None)
        if component_doc is None:
            continue
        try:
            doc_type = int(get_com_member(component_doc, "GetType", default=0))
        except Exception:
            continue
        matrix = _compose_matrix(parent_matrix, _component_matrix(component))
        name = prefix + str(get_com_member(component, "Name", default="") or "")
        if doc_type == 2:
            yield from _walk_component_faces(component_doc, matrix, name + "/", depth + 1)
            continue
        if doc_type != 1:
            continue
        path = str(get_com_member(component_doc, "GetPathName", default="") or "")
        try:
            component_bodies = get_com_member(component_doc, "GetBodies2", 0, True) or []
        except Exception:
            component_bodies = []
        for body in component_bodies:
            face = get_com_member(body, "GetFirstFace")
            while face is not None:
                yield component_doc, face, matrix, name, path
                face = get_com_member(face, "GetNextFace")


def _iter_face_sources(model: Any) -> Iterable[tuple[Any, Any, list[float] | None, str, str]]:
    """Collect part faces directly or traverse transformed assembly components recursively."""
    try:
        bodies = get_com_member(model, "GetBodies2", 0, True) or []
    except Exception:
        bodies = []
    if bodies:
        for body in bodies:
            face = get_com_member(body, "GetFirstFace")
            while face is not None:
                yield model, face, None, "", ""
                face = get_com_member(face, "GetNextFace")
        return
    yield from _walk_component_faces(model, None, "", 0)


def collect_identity(model: Any) -> dict[str, Any]:
    """Extract face identities and per-face triangles in meters from all bodies."""
    faces: list[dict[str, Any]] = []
    positions: list[float] = []
    normals: list[float] = []
    face_ids: list[float] = []
    for owner_doc, face, matrix, component_name, component_path in _iter_face_sources(model):
        extension = get_com_member(owner_doc, "Extension")
        pid = _face_pid(extension, face)
        feature = get_com_member(face, "GetFeature", default=None)
        feature_name = str(get_com_member(feature, "Name", default="")) if feature is not None else ""
        surface, params = _surface_info(face)
        if params and len(params) >= 3:
            center = _apply_matrix(matrix, params[0], params[1], params[2])
            params = [center[0], center[1], center[2], *params[3:]]
        triangles = _face_triangles(face)
        face_index = len(faces)
        record: dict[str, Any] = {
            "faceIndex": face_index,
            "pid": pid.hex(),
            "feature": feature_name,
            "surface": surface,
            "surfaceParams": params,
            "triangleCount": len(triangles) // 9,
        }
        if component_name:
            record["component"] = component_name
            record["componentPath"] = component_path
        if triangles:
            start = len(face_ids)
            for offset in range(0, len(triangles), 9):
                ax, ay, az, bx, by, bz, cx, cy, cz = triangles[offset:offset + 9]
                ax, ay, az = _apply_matrix(matrix, ax, ay, az)
                bx, by, bz = _apply_matrix(matrix, bx, by, bz)
                cx, cy, cz = _apply_matrix(matrix, cx, cy, cz)
                ux, uy, uz = bx - ax, by - ay, bz - az
                vx, vy, vz = cx - ax, cy - ay, cz - az
                nx = uy * vz - uz * vy
                ny = uz * vx - ux * vz
                nz = ux * vy - uy * vx
                length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
                nx, ny, nz = nx / length, ny / length, nz / length
                for px, py, pz in ((ax, ay, az), (bx, by, bz), (cx, cy, cz)):
                    positions.extend((px, py, pz))
                    normals.extend((nx, ny, nz))
                    face_ids.append(float(face_index))
            record["vertexStart"] = start
            record["vertexCount"] = len(face_ids) - start
        faces.append(record)
    if not faces:
        raise IdentityExtractionError("No solid faces available (Empty part or sketch only)")
    zs = positions[2::3]
    bounds = None
    if zs:
        xs = positions[0::3]
        ys = positions[1::3]
        bounds = {"min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)]}
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": IDENTITY_KIND,
        "unit": "m",
        "faces": faces,
        "faceCount": len(faces),
        "triangleCount": len(face_ids) // 3,
        "vertexCount": len(face_ids),
        "bounds": bounds,
        "positions": positions,
        "normals": normals,
        "faceIds": face_ids,
    }


def write_identity_glb(path: str | Path, identity: Mapping[str, Any]) -> dict[str, Any]:
    """Write the face mesh as a GLB with positions and triangle indices."""
    positions = [float(value) for value in identity["positions"]]
    normals = [float(value) for value in identity["normals"]]
    face_ids = [float(value) for value in identity["faceIds"]]
    bins: list[bytes] = []
    views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []

    def add_accessor(data: list[float], component: int, type_name: str, count: int, minmax=None) -> int:
        blob = struct.pack(f"<{len(data)}f", *data)
        while len(blob) % 4:
            blob += b"\x00"
        offset = sum(len(item) for item in bins)
        bins.append(blob)
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(blob)})
        accessor: dict[str, Any] = {"bufferView": len(views) - 1, "componentType": component, "count": count, "type": type_name}
        if minmax:
            accessor["min"], accessor["max"] = minmax
        accessors.append(accessor)
        return len(accessors) - 1

    vertex_count = len(positions) // 3
    if vertex_count == 0 or vertex_count != len(face_ids):
        raise IdentityExtractionError("Mesh vertices missing or face ID counts differ")
    xs, ys, zs = positions[0::3], positions[1::3], positions[2::3]
    pos_accessor = add_accessor(positions, 5126, "VEC3", vertex_count, [[min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]])
    nrm_accessor = add_accessor(normals, 5126, "VEC3", vertex_count)
    fid_accessor = add_accessor(face_ids, 5126, "SCALAR", vertex_count)
    gltf = {
        "asset": {"version": "2.0", "generator": "solidworks-automation/sw_identity"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "identity-mesh"}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": pos_accessor, "NORMAL": nrm_accessor, "_FACEID": fid_accessor}, "mode": 4}]}],
        "buffers": [{"byteLength": sum(len(item) for item in bins)}],
        "bufferViews": views,
        "accessors": accessors,
        "extras": {"faceCount": identity["faceCount"], "schemaVersion": SCHEMA_VERSION},
    }
    json_blob = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_blob) % 4:
        json_blob += b" "
    bin_blob = b"".join(bins)
    total = 12 + 8 + len(json_blob) + 8 + len(bin_blob)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as handle:
        handle.write(struct.pack("<III", 0x46546C67, 2, total))
        handle.write(struct.pack("<II", len(json_blob), 0x4E4F534A))
        handle.write(json_blob)
        handle.write(struct.pack("<II", len(bin_blob), 0x004E4942))
        handle.write(bin_blob)
    return {"path": str(target), "bytes": total, "vertices": vertex_count, "triangles": identity["triangleCount"]}


def identity_mapping(identity: Mapping[str, Any], glb_path: str | Path) -> dict[str, Any]:
    """Associate triangle ranges with persistent face identities for picking."""
    faces = [
        {
            "faceIndex": face["faceIndex"],
            "pid": face["pid"],
            "feature": face["feature"],
            "surface": face["surface"],
            "surfaceParams": face.get("surfaceParams"),
            "triangleCount": face["triangleCount"],
            **({"component": face["component"], "componentPath": face["componentPath"]} if face.get("component") else {}),
        }
        for face in identity["faces"]
    ]
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": IDENTITY_KIND,
        "unit": identity["unit"],
        "glb": str(glb_path),
        "faceCount": identity["faceCount"],
        "triangleCount": identity["triangleCount"],
        "bounds": identity.get("bounds"),
        "faces": faces,
    }


def export_identity(model: Any, output_dir: str | Path, stem: str = "identity") -> dict[str, Any]:
    """Export the GLB and matching face map under the same stem."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    identity = collect_identity(model)
    glb_path = out_dir / f"{stem}.glb"
    mapping_path = out_dir / f"{stem}.mapping.json"
    glb_info = write_identity_glb(glb_path, identity)
    mapping = identity_mapping(identity, glb_path)
    mapping_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "status": "pass",
        "glb": str(glb_path),
        "mapping": str(mapping_path),
        "faceCount": identity["faceCount"],
        "triangleCount": identity["triangleCount"],
        "vertices": glb_info["vertices"],
        "bytes": glb_info["bytes"],
        "unit": identity["unit"],
        "bounds": identity.get("bounds"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export SolidWorks face identity GLB + mapping manifest")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stem", default="identity")
    parser.add_argument("--file", type=Path, help="File to open SLDPRT. Defaults to the active document")
    parser.add_argument("--version", default=None, help="SolidWorks versions ProgID year, for example 2026")
    args = parser.parse_args(argv)
    sw = connect_solidworks(version=args.version)
    if isinstance(sw, tuple):
        sw = sw[0]
    if args.file:
        model = open_document(sw, str(args.file), read_only=True, silent=True)
    else:
        model = get_com_member(sw, "ActiveDoc")
        if model is None:
            raise SystemExit("No active document. Use --file to specify SLDPRT")
    result = export_identity(model, args.out_dir, args.stem)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
