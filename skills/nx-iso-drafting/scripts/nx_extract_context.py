#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Stage 1: Read-Only 3-Layer NX Assembly & Machining Semantic Extractor (nx_extract_context.py)
- Strictly Python 3.6+ compatible, zero third-party deps.
- Compatible with Siemens NX 12 through NX 2606+ via runtime feature detection.
- NEVER modifies or saves the original 3D model .prt (Master Model clean-source guarantee).
- Uses verified NXOpen.UF submodules: uf.ModlGeneral.AskBoundingBox, uf.Modeling.AskFaceData,
  uf.Modeling.AskMinimumDist, and native Feature Tree (HOLE PACKAGE / SYMBOLIC_THREAD / CSUNK_HOLE).
- Combines:
    Layer 1: Recursive Assembly Constraints (root + sub-assemblies)
    Layer 2: 3D Geometric Contact & Coaxiality Proximity Analysis (works on Fixed / STEP assemblies)
    Layer 3: Native Feature Tree (Threads/Countersinks/Counterbores), Expressions, Face Colors & Pattern Clustering
"""

import json
import math
import os
import re
import sys
import traceback
from typing import Any, Dict, List, Optional, Tuple


MATING_PART_ROLE_RULES = [
    (["bearing", "6810", "6808", "6708", "6806", "6000", "6200", "71800", "轴承"], "Bearing_Bore"),
    (["dowel", "pin", "销", "gb119", "iso2338", "iso8734"], "Dowel_Press"),
    (["screw", "bolt", "gb70", "gb-t 70", "din7984", "din912", "iso4762", "螺钉", "螺栓", "螺丝"], "Bolt_Clearance"),
    (["seal", "oring", "o-ring", "o型", "油封", "密封"], "Dynamic_Seal"),
    (["gear", "harmonic", "reducer", "spline", "齿轮", "谐波", "减速", "花键"], "Reducer_Mesh"),
    (["actuator", "motor", "joint", "housing", "frame", "箱体", "电源板", "算控", "电池", "电机", "关节", "壳体", "机架", "传感器", "雷达"], "Main_Mounting_Face")
]

FEATURE_NAME_HINTS = [
    (["轴承", "bearing"], "Bearing_Bore"),
    (["定位销", "销孔", "dowel", "pin"], "Dowel_Press"),
    (["密封", "油封", "seal", "oring"], "Dynamic_Seal"),
    (["止口", "spigot", "pilot"], "Spigot_Clearance"),
    (["基准", "安装面", "贴合面", "mounting", "datum"], "Main_Mounting_Face"),
    (["螺纹", "攻丝", "tap", "thread", "symbolic_thread"], "Threaded_Hole"),
    (["沉头", "埋头", "csunk", "counterbore", "cbore"], "Counterbore"),
    (["通孔", "过孔", "clearance", "bolt"], "Bolt_Clearance")
]

METRIC_SPEC_RE = re.compile(r"\bM(\d+(?:\.\d+)?)\b", re.IGNORECASE)


def vec_norm(v: List[float]) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def vec_unit(v: List[float]) -> List[float]:
    n = vec_norm(v)
    if n < 1e-9:
        return [0.0, 0.0, 1.0]
    return [round(v[0] / n, 6), round(v[1] / n, 6), round(v[2] / n, 6)]


def canonical_axis(ax: List[float]) -> List[float]:
    if ax[2] < -1e-4 or (abs(ax[2]) <= 1e-4 and ax[1] < -1e-4) or (abs(ax[2]) <= 1e-4 and abs(ax[1]) <= 1e-4 and ax[0] < 0):
        return [-ax[0], -ax[1], -ax[2]]
    return list(ax)


def ask_bbox(uf: Any, tag: int) -> List[float]:
    if hasattr(uf, "ModlGeneral") and hasattr(uf.ModlGeneral, "AskBoundingBox"):
        return list(uf.ModlGeneral.AskBoundingBox(tag))
    if hasattr(uf, "Modeling") and hasattr(uf.Modeling, "AskBoundingBox"):
        return list(uf.Modeling.AskBoundingBox(tag))
    return list(uf.Modl.AskBoundingBox(tag))


def ask_face_data(uf: Any, tag: int) -> Any:
    if hasattr(uf, "Modeling") and hasattr(uf.Modeling, "AskFaceData"):
        return uf.Modeling.AskFaceData(tag)
    return uf.Modl.AskFaceData(tag)


def ask_min_dist(uf: Any, tag1: int, tag2: int) -> float:
    mod = uf.Modeling if hasattr(uf, "Modeling") and hasattr(uf.Modeling, "AskMinimumDist") else uf.Modl
    res = mod.AskMinimumDist(tag1, tag2, 0, [0.0, 0.0, 0.0], 0, [0.0, 0.0, 0.0])
    return float(res[0])


def infer_role_from_part_name(part_name: str, face_type: str, is_internal: Optional[bool], native_hole_kind: Optional[str]) -> str:
    if native_hole_kind == "Threaded_Hole":
        return "Threaded_Hole"
    if native_hole_kind == "Countersunk_Hole":
        return "Counterbore"
    lower = part_name.lower()
    for keywords, role in MATING_PART_ROLE_RULES:
        for kw in keywords:
            if kw in lower:
                if role == "Bearing_Bore" and is_internal is False:
                    return "Bearing_Shaft"
                if role == "Main_Mounting_Face" and face_type == "CylindricalFace":
                    return "Spigot_Clearance"
                return role
    return "General_Mating"


def infer_fastener_from_name_or_diam(name: str, diam_mm: Optional[float], is_threaded: bool) -> Optional[str]:
    m = METRIC_SPEC_RE.search(name or "")
    if m:
        return "M{0}".format(m.group(1))
    if diam_mm is None:
        return None
    if is_threaded:
        # Tap drill diameters for metric coarse threads
        tap_map = [
            (1.5, 1.75, "M2"), (1.95, 2.2, "M2.5"), (2.4, 2.7, "M3"),
            (3.2, 3.5, "M4"), (4.1, 4.4, "M5"), (4.9, 5.2, "M6"),
            (6.6, 7.0, "M8"), (8.3, 8.8, "M10"), (10.0, 10.5, "M12")
        ]
        for lo, hi, spec in tap_map:
            if lo <= diam_mm <= hi:
                return spec
    else:
        clr_map = [
            (2.1, 2.6, "M2"), (2.6, 3.0, "M2.5"), (3.1, 3.6, "M3"),
            (4.1, 4.8, "M4"), (5.1, 5.8, "M5"), (6.2, 7.0, "M6"),
            (8.2, 9.5, "M8"), (10.3, 11.5, "M10"), (12.5, 14.5, "M12")
        ]
        for lo, hi, spec in clr_map:
            if lo <= diam_mm <= hi:
                return spec
    return None


def classify_machining_priority(roles: List[str], area_mm2: Optional[float]) -> str:
    role_set = set(roles)
    critical = set(["Bearing_Bore", "Bearing_Shaft", "Dowel_Press", "Reducer_Mesh", "Gear_Center", "Dynamic_Seal", "Oil_Seal"])
    if role_set.intersection(critical):
        return "A_Critical_Fit"
    if role_set.intersection(set(["Main_Mounting_Face", "Spigot_Clearance", "Precision_Spigot"])):
        return "B_Primary_Datum"
    if role_set.intersection(set(["Bolt_Clearance", "Counterbore", "Threaded_Hole", "Dowel_Clearance"])):
        return "C_Clearance_Assembly"
    if area_mm2 is not None and area_mm2 >= 1500.0:
        return "B_Primary_Datum"
    return "D_General"


def bbox_intersects(a: List[float], b: List[float], tol: float = 2.0) -> bool:
    return not (
        a[3] + tol < b[0] or a[0] - tol > b[3]
        or a[4] + tol < b[1] or a[1] - tol > b[4]
        or a[5] + tol < b[2] or a[2] - tol > b[5]
    )


def collect_all_components(root_comp: Any) -> List[Any]:
    result = []  # type: List[Any]
    stack = [root_comp]
    while stack:
        c = stack.pop()
        result.append(c)
        try:
            children = c.GetChildren()
            if children:
                stack.extend(children)
        except Exception:
            pass
    return result


def extract_expressions(proto_part: Any) -> List[Dict[str, Any]]:
    exprs = []  # type: List[Dict[str, Any]]
    try:
        for exp in proto_part.Expressions:
            name = getattr(exp, "Name", "")
            if name and (not re.match(r"^p\d+$", name)):
                try:
                    val = round(float(exp.Value), 4)
                except Exception:
                    val = str(getattr(exp, "RightHandSide", ""))
                unit_str = None
                try:
                    if exp.Units:
                        unit_str = str(exp.Units.Abbreviation)
                except Exception:
                    pass
                exprs.append({"name": name, "value": val, "unit": unit_str})
                if len(exprs) >= 60:
                    break
    except Exception:
        pass
    return exprs


def map_faces_to_feature_semantics(proto_part: Any) -> Dict[int, Dict[str, Any]]:
    """Map face tags to native NX feature types (SYMBOLIC_THREAD, CSUNK_HOLE, HOLE PACKAGE, etc.)."""
    face_sem = {}  # type: Dict[int, Dict[str, Any]]
    try:
        prev_hole_faces = []  # type: List[Any]
        for feat in proto_part.Features:
            if getattr(feat, "Suppressed", False):
                continue
            ftype = str(getattr(feat, "FeatureType", "") or "")
            fname = str(getattr(feat, "Name", "") or "")
            label = fname if fname else ftype
            ft_up = ftype.upper()
            try:
                faces = list(feat.GetFaces())
            except Exception:
                faces = []
            # In NX, SYMBOLIC_THREAD often returns no faces directly; link to its parent or immediately preceding SIMPLE HOLE!
            if "SYMBOLIC_THREAD" in ft_up and not faces:
                linked = []  # type: List[Any]
                try:
                    for par in feat.GetParents():
                        try:
                            linked.extend(list(par.GetFaces()))
                        except Exception:
                            pass
                except Exception:
                    pass
                faces = linked if linked else list(prev_hole_faces)
            if "HOLE" in ft_up and faces:
                prev_hole_faces = list(faces)

            for face in faces:
                rec = face_sem.setdefault(face.Tag, {"feature_types": [], "feature_name": label, "hole_kind": None})
                if ftype and ftype not in rec["feature_types"]:
                    rec["feature_types"].append(ftype)
                if fname:
                    rec["feature_name"] = fname
                if "SYMBOLIC_THREAD" in ft_up or "THREAD" in ft_up:
                    rec["hole_kind"] = "Threaded_Hole"
                elif "CSUNK" in ft_up:
                    if rec["hole_kind"] != "Threaded_Hole":
                        rec["hole_kind"] = "Countersunk_Hole"
                elif "CBORE" in ft_up:
                    if rec["hole_kind"] != "Threaded_Hole":
                        rec["hole_kind"] = "Counterbore"
    except Exception:
        pass
    return face_sem


def estimate_min_edge_dist(pt: List[float], ax: List[float], part_bbox: List[float]) -> Optional[float]:
    if len(part_bbox) != 6:
        return None
    # Check distances to bounding box walls perpendicular to hole axis
    dists = []  # type: List[float]
    if abs(ax[0]) < 0.8:
        dists.extend([abs(pt[0] - part_bbox[0]), abs(part_bbox[3] - pt[0])])
    if abs(ax[1]) < 0.8:
        dists.extend([abs(pt[1] - part_bbox[1]), abs(part_bbox[4] - pt[1])])
    if abs(ax[2]) < 0.8:
        dists.extend([abs(pt[2] - part_bbox[2]), abs(part_bbox[5] - pt[2])])
    return round(min(dists), 2) if dists else None


def cluster_hole_patterns(raw_features: List[Dict[str, Any]], part_bbox: List[float]) -> List[Dict[str, Any]]:
    """
    Cluster identical-diameter, parallel-axis internal holes into patterns (supporting BOTH
    circular PCD patterns AND rectangular X-Y mounting-plate grid patterns!).
    """
    candidates = []  # type: List[Dict[str, Any]]
    others = []  # type: List[Dict[str, Any]]
    for f in raw_features:
        if (
            f.get("type") == "CylindricalFace"
            and f.get("is_internal") is True
            and isinstance(f.get("diameter_mm"), (int, float))
            and float(f["diameter_mm"]) <= 24.0
            and f.get("centroid_mm")
            and f.get("axis")
        ):
            candidates.append(f)
        else:
            others.append(f)

    groups = {}  # type: Dict[Tuple[Any, ...], List[Dict[str, Any]]]
    for f in candidates:
        ax = canonical_axis(f["axis"])
        hkind = f.get("_hole_kind") or ""
        key = (round(float(f["diameter_mm"]), 2), round(ax[0], 2), round(ax[1], 2), round(ax[2], 2), hkind)
        groups.setdefault(key, []).append(f)

    merged = list(others)
    for _key, members in groups.items():
        if len(members) < 2:
            m0 = dict(members[0])
            m0.pop("_hole_kind", None)
            merged.append(m0)
            continue

        ax = canonical_axis(members[0]["axis"])
        cx = sum([m["centroid_mm"][0] for m in members]) / float(len(members))
        cy = sum([m["centroid_mm"][1] for m in members]) / float(len(members))
        cz = sum([m["centroid_mm"][2] for m in members]) / float(len(members))

        radii = []  # type: List[float]
        for m in members:
            dx = m["centroid_mm"][0] - cx
            dy = m["centroid_mm"][1] - cy
            dz = m["centroid_mm"][2] - cz
            proj = dx * ax[0] + dy * ax[1] + dz * ax[2]
            rx = dx - proj * ax[0]
            ry = dy - proj * ax[1]
            rz = dz - proj * ax[2]
            radii.append(math.sqrt(rx * rx + ry * ry + rz * rz))

        avg_r = sum(radii) / float(len(radii))
        on_circle = False
        if len(members) >= 3 and avg_r > 2.0 and all([abs(r - avg_r) <= 0.25 for r in radii]):
            # Verify angular equi-spacing so rectangular 4-hole grids (e.g. 234x164) are NOT misclassified as PCD!
            # Build orthonormal basis (u, v) perpendicular to ax
            ref = [1.0, 0.0, 0.0] if abs(ax[0]) < 0.8 else [0.0, 1.0, 0.0]
            ux = ax[1] * ref[2] - ax[2] * ref[1]
            uy = ax[2] * ref[0] - ax[0] * ref[2]
            uz = ax[0] * ref[1] - ax[1] * ref[0]
            un = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
            ux, uy, uz = ux / un, uy / un, uz / un
            vx = ax[1] * uz - ax[2] * uy
            vy = ax[2] * ux - ax[0] * uz
            vz = ax[0] * uy - ax[1] * ux
            angles = []  # type: List[float]
            for m in members:
                dx = m["centroid_mm"][0] - cx
                dy = m["centroid_mm"][1] - cy
                dz = m["centroid_mm"][2] - cz
                ang = math.degrees(math.atan2(dx * vx + dy * vy + dz * vz, dx * ux + dy * uy + dz * uz))
                angles.append(ang % 360.0)
            angles.sort()
            gaps = [(angles[(i + 1) % len(angles)] - angles[i]) % 360.0 for i in range(len(angles))]
            expected_step = 360.0 / float(len(angles))
            on_circle = all([abs(g - expected_step) <= 5.0 for g in gaps])

        # Also check rectangular grid spans (crucial for Mounting_Plate!)
        xs = sorted([round(m["centroid_mm"][0], 2) for m in members])
        ys = sorted([round(m["centroid_mm"][1], 2) for m in members])
        zs = sorted([round(m["centroid_mm"][2], 2) for m in members])
        span_xyz = [round(xs[-1] - xs[0], 2), round(ys[-1] - ys[0], 2), round(zs[-1] - zs[0], 2)]

        all_mates = []  # type: List[Dict[str, Any]]
        seen_mk = set()
        for m in members:
            for mc in m.get("mating_constraints", []):
                mk = (mc.get("mating_part"), mc.get("role"))
                if mk not in seen_mk:
                    seen_mk.add(mk)
                    all_mates.append(mc)

        edge_dists = [estimate_min_edge_dist(m["centroid_mm"], ax, part_bbox) for m in members]
        valid_ed = [d for d in edge_dists if d is not None]
        min_edge = round(min(valid_ed), 2) if valid_ed else None

        diam = members[0]["diameter_mm"]
        hkind = members[0].get("_hole_kind") or ""
        fname = members[0].get("feature_name") or ""
        mate_names = " ".join([mc.get("mating_part", "") for mc in all_mates])
        is_threaded = (hkind == "Threaded_Hole") or any(mc.get("role") == "Threaded_Hole" for mc in all_mates)
        f_spec = infer_fastener_from_name_or_diam(fname + " " + mate_names, diam, is_threaded)

        if is_threaded:
            pattern_type = "ThreadedHolePattern"
            if not any(mc.get("role") == "Threaded_Hole" for mc in all_mates):
                all_mates.append({"source": "FeatureSemantic", "type": "SymbolicThread", "mating_part": fname or "ThreadedFeature", "role": "Threaded_Hole"})
        elif hkind in ("Countersunk_Hole", "Counterbore"):
            pattern_type = "CounterborePattern"
            if not any(mc.get("role") == "Counterbore" for mc in all_mates):
                all_mates.append({"source": "FeatureSemantic", "type": hkind, "mating_part": fname or hkind, "role": "Counterbore"})
        else:
            pattern_type = "HolePattern"

        roles = [mc.get("role", "") for mc in all_mates]
        hole_centers = [[round(m["centroid_mm"][0], 2), round(m["centroid_mm"][1], 2), round(m["centroid_mm"][2], 2)] for m in members]

        pat = {
            "feat_id": members[0]["feat_id"],
            "type": pattern_type,
            "is_internal": True,
            "diameter_mm": diam,
            "depth_mm": members[0].get("depth_mm"),
            "count": len(members),
            "pcd_mm": round(avg_r * 2.0, 2) if on_circle else None,
            "pattern_span_xyz_mm": span_xyz,
            "member_centers_mm": hole_centers[:24],
            "fastener_spec": f_spec,
            "min_edge_distance_mm": min_edge,
            "axis": ax,
            "centroid_mm": [round(cx, 3), round(cy, 3), round(cz, 3)],
            "feature_name": fname or None,
            "machining_priority": classify_machining_priority(roles, None),
            "mating_constraints": all_mates
        }
        merged.append(pat)

    # Remove internal helper key on single features too
    for f in merged:
        f.pop("_hole_kind", None)

    merged.sort(key=lambda x: (
        {"A_Critical_Fit": 0, "B_Primary_Datum": 1, "C_Clearance_Assembly": 2, "D_General": 3}.get(x.get("machining_priority", "D_General"), 3),
        -(x.get("area_mm2") or 0.0),
        -(x.get("count") or 0),
        -(x.get("diameter_mm") or 0.0)
    ))
    for idx, feat in enumerate(merged):
        feat["feat_id"] = "F_{0:02d}".format(idx + 1)
    return merged


def extract_part_context_from_nx(job: Dict[str, Any]) -> Dict[str, Any]:
    import NXOpen  # type: ignore
    import NXOpen.UF  # type: ignore
    import NXOpen.Assemblies  # type: ignore

    session = NXOpen.Session.GetSession()
    uf = NXOpen.UF.UFSession.GetUFSession()

    try:
        session.Parts.LoadOptions.UsePartialLoading = False
        session.Parts.LoadOptions.ComponentsToLoad = NXOpen.LoadOptions.LoadComponents.All
    except Exception:
        pass

    input_path = job["input_path"]
    target_comp_name = job.get("target_component_name")
    is_asm_drawing = bool(job.get("is_assembly_drawing", False))
    output_json_path = job["output_context_path"]

    part, _load_status = session.Parts.OpenBaseDisplay(input_path)
    try:
        if _load_status is not None:
            _load_status.Dispose()
    except Exception:
        pass
    try:
        part.LoadFully()
    except Exception:
        pass

    nx_ver = None
    try:
        nx_ver = str(session.GetEnvironmentVariableValue("UGII_VERSION"))
    except Exception:
        pass

    root_comp = None
    try:
        root_comp = part.ComponentAssembly.RootComponent
    except Exception:
        root_comp = None

    target_comp = None
    all_comps = []  # type: List[Any]
    if root_comp is not None:
        all_comps = collect_all_components(root_comp)
        if target_comp_name:
            for c in all_comps:
                if c.DisplayName.lower() == target_comp_name.lower() or c.Name.lower() == target_comp_name.lower():
                    target_comp = c
                    break
            if target_comp is None:
                raise ValueError("Component '{0}' not found in assembly '{1}'.".format(target_comp_name, input_path))

    proto_part = target_comp.Prototype if target_comp is not None else part
    try:
        proto_part.LoadFully()
    except Exception:
        pass

    part_name = target_comp.DisplayName if target_comp is not None else os.path.splitext(os.path.basename(input_path))[0]
    proto_path = getattr(proto_part, "FullPath", input_path)

    # Bounding box of solid bodies
    part_bbox = [1e9, 1e9, 1e9, -1e9, -1e9, -1e9]
    solid_bodies = []
    for body in proto_part.Bodies:
        if getattr(body, "IsSolidBody", False):
            solid_bodies.append(body)
            try:
                bb = ask_bbox(uf, body.Tag)
                part_bbox[0] = min(part_bbox[0], bb[0])
                part_bbox[1] = min(part_bbox[1], bb[1])
                part_bbox[2] = min(part_bbox[2], bb[2])
                part_bbox[3] = max(part_bbox[3], bb[3])
                part_bbox[4] = max(part_bbox[4], bb[4])
                part_bbox[5] = max(part_bbox[5], bb[5])
            except Exception:
                pass

    if part_bbox[3] < part_bbox[0]:
        bbox_dims = [0.0, 0.0, 0.0]
        part_bbox = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    else:
        bbox_dims = [
            round(part_bbox[3] - part_bbox[0], 3),
            round(part_bbox[4] - part_bbox[1], 3),
            round(part_bbox[5] - part_bbox[2], 3)
        ]

    face_sem_map = map_faces_to_feature_semantics(proto_part)
    face_tag_to_entry = {}  # type: Dict[int, Dict[str, Any]]
    raw_features = []  # type: List[Dict[str, Any]]
    feat_counter = 1

    # Layer 3: Geometry + Native Feature Semantics (READ-ONLY)
    for body in solid_bodies:
        for face in body.GetFaces():
            try:
                ftype_uf, _point, dir_vec, fbox, radius, _rad_data, norm_dir = ask_face_data(uf, face.Tag)
            except Exception:
                continue

            sem = face_sem_map.get(face.Tag, {})
            fname = sem.get("feature_name")
            hkind = sem.get("hole_kind")
            color_id = getattr(face, "Color", None)
            cx = round((fbox[0] + fbox[3]) / 2.0, 3)
            cy = round((fbox[1] + fbox[4]) / 2.0, 3)
            cz = round((fbox[2] + fbox[5]) / 2.0, 3)
            ex = abs(fbox[3] - fbox[0])
            ey = abs(fbox[4] - fbox[1])
            ez = abs(fbox[5] - fbox[2])

            entry = None  # type: Optional[Dict[str, Any]]
            if ftype_uf == 22:  # Planar
                n_unit = vec_unit([dir_vec[0], dir_vec[1], dir_vec[2]])
                dims_sorted = sorted([ex, ey, ez], reverse=True)
                approx_area = round(dims_sorted[0] * dims_sorted[1], 2)
                # Ignore tiny chamfer/fillet end-slivers unless mated
                entry = {
                    "feat_id": "F_{0:02d}".format(feat_counter),
                    "type": "PlanarFace",
                    "is_internal": None,
                    "area_mm2": approx_area,
                    "normal": n_unit,
                    "centroid_mm": [cx, cy, cz],
                    "feature_name": fname,
                    "face_color_id": color_id,
                    "mating_constraints": []
                }
            elif ftype_uf == 16:  # Cylindrical
                ax_unit = vec_unit([dir_vec[0], dir_vec[1], dir_vec[2]])
                is_internal = (int(norm_dir) == -1)
                depth = round(abs(ex * ax_unit[0]) + abs(ey * ax_unit[1]) + abs(ez * ax_unit[2]), 3)
                diam = round(float(radius) * 2.0, 4)
                entry = {
                    "feat_id": "F_{0:02d}".format(feat_counter),
                    "type": "CylindricalFace",
                    "is_internal": is_internal,
                    "diameter_mm": diam,
                    "depth_mm": depth,
                    "axis": ax_unit,
                    "centroid_mm": [cx, cy, cz],
                    "min_edge_distance_mm": estimate_min_edge_dist([cx, cy, cz], ax_unit, part_bbox) if is_internal else None,
                    "feature_name": fname,
                    "face_color_id": color_id,
                    "_hole_kind": hkind,
                    "mating_constraints": []
                }
                if hkind == "Threaded_Hole":
                    entry["mating_constraints"].append({
                        "source": "FeatureSemantic",
                        "type": "SymbolicThread",
                        "mating_part": fname or "SYMBOLIC_THREAD",
                        "role": "Threaded_Hole"
                    })
                elif hkind in ("Countersunk_Hole", "Counterbore"):
                    entry["mating_constraints"].append({
                        "source": "FeatureSemantic",
                        "type": hkind,
                        "mating_part": fname or hkind,
                        "role": "Counterbore"
                    })

            if entry is not None:
                if fname:
                    fl = fname.lower()
                    for kws, hinted_role in FEATURE_NAME_HINTS:
                        if any(k in fl for k in kws):
                            if not any(m.get("role") == hinted_role for m in entry["mating_constraints"]):
                                entry["mating_constraints"].append({
                                    "source": "FeatureSemantic",
                                    "type": "FeatureNameHint",
                                    "mating_part": fname,
                                    "role": hinted_role
                                })
                            break
                face_tag_to_entry[face.Tag] = entry
                raw_features.append(entry)
                feat_counter += 1

    # Layer 1: Recursive Assembly Constraints (root + all sub-assemblies)
    if target_comp is not None:
        visited_parts = set()
        for comp in all_comps:
            c_proto = getattr(comp, "Prototype", None)
            if c_proto is None or id(c_proto) in visited_parts:
                continue
            visited_parts.add(id(c_proto))
            try:
                positioner = c_proto.ComponentAssembly.Positioner
                for constraint in positioner.Constraints:
                    refs = constraint.GetReferences()
                    comp_names = [
                        r.Geometry.OwningComponent.DisplayName
                        for r in refs
                        if hasattr(r.Geometry, "OwningComponent") and r.Geometry.OwningComponent
                    ]
                    if target_comp.DisplayName not in comp_names:
                        continue
                    others = [n for n in comp_names if n != target_comp.DisplayName]
                    mating_name = others[0] if others else "Assembly_Mate"
                    for ref in refs:
                        geom = ref.Geometry
                        p_geom = getattr(geom, "Prototype", None)
                        if p_geom is not None and p_geom.Tag in face_tag_to_entry:
                            fe = face_tag_to_entry[p_geom.Tag]
                            fe["mating_constraints"].append({
                                "source": "AssemblyConstraint",
                                "type": str(constraint.ConstraintType),
                                "mating_part": mating_name,
                                "role": infer_role_from_part_name(mating_name, fe["type"], fe.get("is_internal"), fe.get("_hole_kind"))
                            })
            except Exception:
                pass

        # Layer 2: 3D Geometric Contact & Clearance Proximity Detection
        try:
            t_bb = [1e9, 1e9, 1e9, -1e9, -1e9, -1e9]
            for sb in solid_bodies:
                occ_b = target_comp.FindOccurrence(sb)
                if occ_b is not None:
                    bb = ask_bbox(uf, occ_b.Tag)
                    for i in range(3):
                        t_bb[i] = min(t_bb[i], bb[i])
                        t_bb[i + 3] = max(t_bb[i + 3], bb[i + 3])

            neighbor_comps = []  # type: List[Tuple[Any, List[Any]]]
            for comp in all_comps:
                if comp == target_comp or comp == root_comp:
                    continue
                try:
                    if comp.IsSuppressed:
                        continue
                    c_proto = comp.Prototype
                    if c_proto is None:
                        continue
                    try:
                        c_proto.LoadFully()
                    except Exception:
                        pass
                    occ_bodies = []
                    for cb in c_proto.Bodies:
                        if getattr(cb, "IsSolidBody", False):
                            ob = comp.FindOccurrence(cb)
                            if ob is not None:
                                cbb = ask_bbox(uf, ob.Tag)
                                if bbox_intersects(t_bb, cbb, tol=1.5):
                                    occ_bodies.append(ob)
                    if occ_bodies:
                        neighbor_comps.append((comp, occ_bodies))
                except Exception:
                    pass

            for sb in solid_bodies:
                for face in sb.GetFaces():
                    if face.Tag not in face_tag_to_entry:
                        continue
                    fe = face_tag_to_entry[face.Tag]
                    # Skip tiny planar slivers to keep proximity scan fast
                    if fe["type"] == "PlanarFace" and (fe.get("area_mm2") or 0.0) < 25.0:
                        continue
                    occ_face = target_comp.FindOccurrence(face)
                    if occ_face is None:
                        continue
                    for n_comp, n_bodies in neighbor_comps:
                        for nb in n_bodies:
                            try:
                                min_dist = ask_min_dist(uf, occ_face.Tag, nb.Tag)
                            except Exception:
                                continue
                            if min_dist <= 0.60:
                                role = infer_role_from_part_name(
                                    n_comp.DisplayName, fe["type"], fe.get("is_internal"), fe.get("_hole_kind")
                                )
                                existing = [(m.get("mating_part"), m.get("role")) for m in fe["mating_constraints"]]
                                if (n_comp.DisplayName, role) not in existing:
                                    fe["mating_constraints"].append({
                                        "source": "GeometricProximity",
                                        "type": "Contact" if min_dist <= 0.05 else "ClearanceFit",
                                        "mating_part": n_comp.DisplayName,
                                        "role": role,
                                        "clearance_mm": round(min_dist, 4)
                                    })
        except Exception:
            pass

    for fe in raw_features:
        roles = [m.get("role", "") for m in fe.get("mating_constraints", [])]
        fe["machining_priority"] = classify_machining_priority(roles, fe.get("area_mm2"))

    clustered_features = cluster_hole_patterns(raw_features, part_bbox)
    important = [
        f for f in clustered_features
        if f.get("mating_constraints") or f.get("machining_priority") in ("A_Critical_Fit", "B_Primary_Datum", "C_Clearance_Assembly")
    ]
    if not important:
        important = clustered_features[:25]

    # Always append OverallEnvelope synthetic feature for envelope dimension referencing
    env_id = "F_{0:02d}".format(len(important) + 1)
    important.append({
        "feat_id": env_id,
        "type": "OverallEnvelope",
        "is_internal": False,
        "length_mm": bbox_dims[0],
        "width_mm": bbox_dims[1],
        "depth_mm": bbox_dims[2],
        "feature_name": "零件外轮廓包络",
        "machining_priority": "D_General",
        "mating_constraints": []
    })

    context = {
        "nx_version": nx_ver,
        "assembly_path": input_path if root_comp is not None else None,
        "part_name": part_name,
        "part_path": proto_path,
        "is_assembly_drawing": is_asm_drawing,
        "bounding_box_mm": bbox_dims,
        "expressions": extract_expressions(proto_part),
        "features": important
    }

    with open(output_json_path, "w", encoding="utf-8") as fp:
        json.dump(context, fp, ensure_ascii=False, indent=2)

    try:
        part.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        pass
    return context


def main() -> int:
    job_path = os.environ.get("NX_DRAFTING_JOB_JSON")
    if not job_path or not os.path.isfile(job_path):
        raise RuntimeError("NX_DRAFTING_JOB_JSON environment variable must point to a valid job JSON file.")
    with open(job_path, "r", encoding="utf-8") as fp:
        job = json.load(fp)

    report = {"stage": "Stage1_Extract", "status": "STARTED", "input_path": job.get("input_path")}
    try:
        ctx = extract_part_context_from_nx(job)
        report["status"] = "OK"
        report["feature_count"] = len(ctx.get("features", []))
        report["bounding_box_mm"] = ctx.get("bounding_box_mm")
        report["output_context_path"] = job["output_context_path"]
        rc = 0
    except Exception as exc:
        report["status"] = "ERROR"
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc()
        rc = 1

    if job.get("report_path"):
        with open(job["report_path"], "w", encoding="utf-8") as rfp:
            json.dump(report, rfp, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    rc = main()
    if rc != 0:
        sys.exit(rc)
