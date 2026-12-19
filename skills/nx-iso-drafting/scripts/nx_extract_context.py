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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from extract_geometry import (axis_distance, cylinder_angular_span, cylinder_interval, dot, hole_wall_evidence, mark_wall_unknown,
                              measure_area_mm2, minus, part_units, rectangular_grid, scaled, source_face,
                              trimmed_planar_overlap, uf_method)
from nx_geom_map import stable_instance_chain
import job_files


MATING_PART_ROLE_RULES = [
    (["bearing", "6810", "6808", "6708", "6806", "6000", "6200", "71800", "轴承"], "Bearing_Bore"),
    (["dowel", "pin", "销", "gb119", "iso2338", "iso8734"], "Dowel_Press"),
    (["screw", "bolt", "gb70", "gb-t 70", "din7984", "din912", "iso4762", "螺钉", "螺栓", "螺丝"], "Bolt_Clearance"),
    (["dynamic seal", "shaft seal", "动密封", "油封"], "Dynamic_Seal"),
    (["seal", "oring", "o-ring", "o型", "密封"], "Seal_Surface"),
    (["gear", "harmonic", "reducer", "spline", "齿轮", "谐波", "减速", "花键"], "Reducer_Mesh"),
    (["actuator", "motor", "joint", "housing", "frame", "箱体", "电源板", "算控", "电池", "电机", "关节", "壳体", "机架", "传感器", "雷达"], "Main_Mounting_Face")
]

FEATURE_NAME_HINTS = [
    (["轴承", "bearing"], "Bearing_Bore"),
    (["定位销", "销孔", "dowel", "pin"], "Dowel_Press"),
    (["dynamic seal", "shaft seal", "动密封", "油封"], "Dynamic_Seal"),
    (["密封", "seal", "oring"], "Seal_Surface"),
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
        return "Countersunk_Hole"
    if native_hole_kind == "Counterbore":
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
    if role_set.intersection(set(["Bolt_Clearance", "Counterbore", "Countersunk_Hole", "Threaded_Hole", "Dowel_Clearance"])):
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


def map_faces_to_feature_semantics(proto_part: Any, warnings: List[str]) -> Dict[int, Dict[str, Any]]:
    """Map face tags to native NX feature types (SYMBOLIC_THREAD, CSUNK_HOLE, HOLE PACKAGE, etc.)."""
    import NXOpen.Features
    from nx_hole_callouts import package_values

    face_sem = {}  # type: Dict[int, Dict[str, Any]]
    try:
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
            # Symbolic threads may have no faces. Follow explicit parent links.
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
                faces = linked
            native_hole = None
            if faces and isinstance(feat, NXOpen.Features.HolePackage):
                try:
                    native_hole = package_values(feat)
                    native_hole["feature_journal_id"] = str(feat.JournalIdentifier)
                except Exception as exc:
                    warnings.append("Cannot read Hole Package {}: {}".format(feat.JournalIdentifier, exc))
            for face in faces:
                rec = face_sem.setdefault(face.Tag, {"feature_types": [], "feature_name": label, "hole_kind": None})
                if ftype and ftype not in rec["feature_types"]:
                    rec["feature_types"].append(ftype)
                if fname:
                    rec["feature_name"] = fname
                if "PATTERN" in ft_up:
                    rec["native_pattern"] = str(feat.JournalIdentifier)
                thread = re.search(r"(?i)\bM\s*(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\b", fname)
                if thread:
                    rec["thread_spec"] = "M{}x{}".format(thread.group(1), thread.group(2))
                if native_hole is not None:
                    rec.setdefault("hole_packages", []).append(native_hole)
                if "SYMBOLIC_THREAD" in ft_up or "THREAD" in ft_up:
                    rec["hole_kind"] = "Threaded_Hole"
                elif "CSUNK" in ft_up:
                    if rec["hole_kind"] != "Threaded_Hole":
                        rec["hole_kind"] = "Countersunk_Hole"
                elif "CBORE" in ft_up:
                    if rec["hole_kind"] != "Threaded_Hole":
                        rec["hole_kind"] = "Counterbore"
    except Exception as exc:
        warnings.append("Cannot read feature semantics on {}: {}".format(proto_part.FullPath, exc))
    return face_sem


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
            and float(f["diameter_mm"]) > 0.0
            and f.get("centroid_mm")
            and f.get("axis")
        ):
            candidates.append(f)
        else:
            others.append(f)

    groups = {}  # type: Dict[Tuple[Any, ...], List[Dict[str, Any]]]
    for f in candidates:
        hkind = f.get("_hole_kind") or ""
        # Do not equate oppositely drilled blind holes, unknown thread pitches or
        # holes on unrelated bodies. Preserve identity until the pattern is proved.
        depth = f.get("depth_mm")
        spec = f.get("thread_spec")
        native_hole = f.get("native_hole")
        if (depth is None or (hkind == "Threaded_Hole" and not spec)
                or (not native_hole and (f.get("cylindrical_span_deg", 360.0) or 0.0) < 359.99)):
            others.append(f)
            continue
        ax = f["axis"]
        key = (
            round(float(f["diameter_mm"]), 4),
            tuple(round(x, 5) for x in ax),
            round(depth, 3),
            hkind,
            spec,
            native_hole.get("feature_journal_id") if native_hole else None,
            f.get("is_through"),
            f.get("coordinate_space"),
            f.get("_body_identity"),
            f.get("_native_pattern"),
            f.get("_declared_pattern"),
            f.get("fastener_spec"),
            tuple(sorted({m.get("role", "") for m in f.get("mating_constraints", [])})),
        )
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
        centers = [m["centroid_mm"] for m in members]
        heights = [dot(p, ax) for p in centers]
        planar = max(heights) - min(heights) <= 0.05
        native = members[0].get("_native_pattern")
        native = native and all(m.get("_native_pattern") == native for m in members)
        declared = members[0].get("_declared_pattern")
        on_circle = on_circle and planar
        grid = rectangular_grid(centers, ax)
        if declared and len(members) == 2 and planar:
            d = members[0].get("_declared_pcd")
            on_circle = bool(
                d and all(m.get("_declared_pcd") == d for m in members) and abs(2.0 * avg_r - d) <= 0.05
            )
        if not (native or declared or on_circle or grid):
            merged.extend(members)
            continue

        all_mates = []  # type: List[Dict[str, Any]]
        seen_mk = set()
        for m in members:
            for mc in m.get("mating_constraints", []):
                mk = (mc.get("mating_part"), mc.get("role"))
                if mk not in seen_mk:
                    seen_mk.add(mk)
                    all_mates.append(mc)

        evidence = [m.get("wall_evidence", {}) for m in members]
        wall = mark_wall_unknown("one or more pattern members have unverified boundaries")
        min_edge = None
        if all(e.get("status") == "measured" for e in evidence):
            wall = dict(min(evidence, key=lambda e: e["min_wall_mm"]))
            wall["method"] = "member_minimum"
            wall["neighbor_holes"] = [n for e in evidence for n in e["neighbor_holes"]]
            min_edge = wall["min_wall_mm"] + members[0]["diameter_mm"] * 0.5

        diam = members[0]["diameter_mm"]
        hkind = members[0].get("_hole_kind") or ""
        fname = members[0].get("feature_name") or ""
        mate_names = " ".join([mc.get("mating_part", "") for mc in all_mates])
        is_threaded = (hkind == "Threaded_Hole") or any(mc.get("role") == "Threaded_Hole" for mc in all_mates)
        f_spec = members[0].get("fastener_spec") or infer_fastener_from_name_or_diam(
            fname + " " + mate_names, diam, is_threaded
        )

        if is_threaded:
            pattern_type = "ThreadedHolePattern"
            if not any(mc.get("role") == "Threaded_Hole" for mc in all_mates):
                all_mates.append(
                    {
                        "source": "FeatureSemantic",
                        "type": "SymbolicThread",
                        "mating_part": fname or "ThreadedFeature",
                        "role": "Threaded_Hole",
                    }
                )
        elif hkind == "Countersunk_Hole":
            pattern_type = "CountersunkHolePattern"
            if not any(mc.get("role") == "Countersunk_Hole" for mc in all_mates):
                all_mates.append(
                    {
                        "source": "FeatureSemantic",
                        "type": hkind,
                        "mating_part": fname or hkind,
                        "role": "Countersunk_Hole",
                    }
                )
        elif hkind == "Counterbore":
            pattern_type = "CounterborePattern"
            if not any(mc.get("role") == "Counterbore" for mc in all_mates):
                all_mates.append(
                    {
                        "source": "FeatureSemantic",
                        "type": hkind,
                        "mating_part": fname or hkind,
                        "role": "Counterbore",
                    }
                )
        else:
            pattern_type = "HolePattern"

        roles = [mc.get("role", "") for mc in all_mates]
        hole_centers = [
            [round(m["centroid_mm"][0], 2), round(m["centroid_mm"][1], 2), round(m["centroid_mm"][2], 2)]
            for m in members
        ]

        pat = {
            "feat_id": members[0]["feat_id"],
            "type": pattern_type,
            "is_internal": True,
            "diameter_mm": diam,
            "depth_mm": members[0].get("depth_mm"),
            "count": len(members),
            "pcd_mm": round(avg_r * 2.0, 2) if on_circle else None,
            "pattern_span_xyz_mm": span_xyz,
            "member_centers_mm": hole_centers,
            "members": [
                {
                    "source_faces": m.get("source_faces", []),
                    "depth_mm": m.get("depth_mm"),
                    "axis_point_mm": m.get("axis_point_mm"),
                    "centroid_mm": m["centroid_mm"],
                    "wall_evidence": m.get("wall_evidence"),
                }
                for m in members
            ],
            "source_faces": [s for m in members for s in m.get("source_faces", [])],
            "is_through": members[0].get("is_through"),
            "thread_spec": members[0].get("thread_spec"),
            "pattern_kind": "native" if native else ("declared" if declared else ("pcd" if on_circle else "grid")),
            "pattern_source_id": native or declared or None,
            "fastener_spec": f_spec,
            "min_edge_distance_mm": min_edge,
            "wall_evidence": wall,
            "axis": ax,
            "centroid_mm": [round(cx, 3), round(cy, 3), round(cz, 3)],
            "feature_name": fname or None,
            "machining_priority": classify_machining_priority(roles, None),
            "mating_constraints": all_mates,
        }
        if members[0].get("coordinate_space"):
            pat["coordinate_space"] = members[0]["coordinate_space"]
        if members[0].get("native_hole"):
            pat["native_hole"] = members[0]["native_hole"]
        merged.append(pat)

    # Remove internal helper key on single features too
    for f in merged:
        f.pop("_hole_kind", None)

    merged.sort(
        key=lambda x: (
            {"A_Critical_Fit": 0, "B_Primary_Datum": 1, "C_Clearance_Assembly": 2, "D_General": 3}.get(
                x.get("machining_priority", "D_General"), 3
            ),
            -(x.get("area_mm2") or 0.0),
            -(x.get("count") or 0),
            -(x.get("diameter_mm") or 0.0),
        )
    )
    for idx, feat in enumerate(merged):
        feat["feat_id"] = "F_{0:02d}".format(idx + 1)
    return merged


def finalize_features(features, bounds):
    # Keep general features as well: dropping an otherwise ordinary adjacent
    # bore removes the diameter/tolerance reference needed for a ligament check.
    features = list(features)
    maximum = max([int(f["feat_id"][2:]) for f in features] or [0])
    features.append(
        {
            "feat_id": "F_{:02d}".format(maximum + 1),
            "type": "OverallEnvelope",
            "is_internal": False,
            "length_mm": bounds[0],
            "width_mm": bounds[1],
            "depth_mm": bounds[2],
            "feature_name": "零件外轮廓包络",
            "machining_priority": "D_General",
            "mating_constraints": [],
        }
    )
    ids = [f["feat_id"] for f in features]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate feature identifiers in extraction")
    by_face = {tuple(sorted(s.items())): f["feat_id"] for f in features for s in f.get("source_faces", [])}
    for feat in features:
        for ev in [feat.get("wall_evidence", {})] + [
            m.get("wall_evidence") or {} for m in feat.get("members", [])
        ]:
            for n in ev.get("neighbor_holes", []):
                n["feat_id"] = by_face.get(tuple(sorted(n["source_face"].items())))
            if ev is feat.get("wall_evidence"):
                feat["min_neighbor_hole_center_dist_mm"] = min(
                    [n["axis_distance_mm"] for n in ev.get("neighbor_holes", [])] or [None]
                )
        for key in list(feat):
            if key.startswith("_"):
                del feat[key]
    return features


def component_instances(root):
    if root is None:
        return []
    found = []

    def visit(comp, parent):
        if getattr(comp, "IsSuppressed", False):
            return
        identity = str(comp.JournalIdentifier or comp.Name)
        path = parent + "/" + identity
        found.append((comp, path))
        for child in comp.GetChildren():
            visit(child, path)

    visit(root, "")
    if len({path for comp, path in found}) != len(found):
        raise ValueError("Assembly contains indistinguishable occurrence paths")
    return found


def select_instance(instances, selector):
    if not selector:
        return None, None
    exact = [(c, p) for c, p in instances if p.casefold() == selector.casefold()]
    matches = exact or [
        (c, p)
        for c, p in instances
        if selector.casefold() in (str(c.DisplayName).casefold(), str(c.Name).casefold())
    ]
    if len(matches) != 1:
        raise ValueError(
            "Component {!r}: expected one occurrence. Matching paths: {}".format(selector, [p for _, p in matches])
        )
    return matches[0]


def solid_body_faces(part):
    part.LoadFully()
    for body in part.Bodies:
        if body.IsSolidBody:
            # NX can expose an empty feature result as a solid, even in MODEL.
            faces = body.GetFaces()
            if len(faces):
                yield body, faces


def body_sources(part, selected_path, instances, aggregate):
    result = []

    def add(proto, path, component):
        for body, faces in solid_body_faces(proto):
            obj = component.FindOccurrence(body) if component is not None else body
            if obj is None:
                raise ValueError("Solid body is unavailable in occurrence " + str(path))
            result.append((obj, body, faces, proto, path, component))

    add(part, selected_path, None)
    if aggregate:
        for comp, path in instances[1:]:
            add(comp.Prototype, path, comp)
    return result


def part_property(part, aliases):
    for alias in aliases:
        try:
            text = str(part.GetStringUserAttribute(alias, -1)).strip()
            if text:
                return text, "attribute:" + alias
        except Exception:
            continue
    for attr in part.GetUserAttributes():
        if attr is None:
            continue
        if str(attr.Title).casefold() in {a.casefold() for a in aliases}:
            value = str(getattr(attr, "StringValue", "") or "").strip()
            if value:
                return value, "attribute:" + str(attr.Title)
    return None, None


def material_finish(part):
    material, material_source = part_property(
        part, ("NX_DRAW_MATERIAL", "MATERIALS", "MATERIAL", "MATERIAL_NAME", "材料", "材料名称")
    )
    if not material:
        try:
            names = sorted({str(m.Name) for m in part.MaterialManager.PhysicalMaterials.GetUsedMaterials()})
            material = ", ".join(names) or None
            material_source = "physical_material" if material else None
        except Exception:
            pass
    finish, finish_source = part_property(part, ("FINISH", "SURFACE_FINISH", "SURFACE_TREATMENT", "表面处理"))
    return {
        "material": material,
        "surface_treatment": finish,
        "property_sources": {"material": material_source, "surface_treatment": finish_source},
    }


def face_ref(uf, face, part, path):
    ref = source_face(face, part.FullPath, path)
    try:
        ref["face_handle"] = str(uf.Tag.AskHandleFromTag(face.Tag))
    except Exception:
        pass
    return ref


def design_attributes(face):
    attrs = {}
    for a in face.GetUserAttributes():
        if a is None:
            continue
        key = str(a.Title).upper()
        if key == "NX_DRAW_PCD_MM":
            attrs[key] = float(a.RealValue)
        elif key in (
            "NX_DRAW_ROLE",
            "NX_DRAW_PRIORITY",
            "NX_DRAW_PATTERN_ID",
            "NX_DRAW_FASTENER_SPEC",
            "NX_DRAW_THREAD_SPEC",
        ):
            attrs[key] = str(a.StringValue).strip()
    return attrs


def detect_through(uf, row, faces, body_bbox, scale):
    feature = row["feature"]
    axis, point = feature["axis"], feature["axis_point_mm"]
    interval = feature.get("axis_interval_mm")
    if not interval:
        return None
    end_states = []
    target_edges = {edge.Tag for edge in row["obj"].GetEdges()}
    for end in interval:
        sample = [v + (end - dot(point, axis)) * d for v, d in zip(point, axis)]
        states = []
        for face in faces:
            if face.get("kind") != 22 or abs(dot(face["direction"], axis)) < 0.99999:
                continue
            if abs(dot(face["point_mm"], axis) - end) > 0.01:
                continue
            if not any(edge.Tag in target_edges for edge in face["obj"].GetEdges()):
                continue
            states.append(uf_method(uf, "AskPointContainment")(scaled(sample, 1.0 / scale), face["obj"].Tag))
        if 1 in states:
            return False
        end_states.append(bool(states) and all(s == 2 for s in states))
    # Confirm the two openings reach both ends of the same body.
    limits = [
        sum(min(body_bbox[i] * a, body_bbox[i + 3] * a) for i, a in enumerate(axis)),
        sum(max(body_bbox[i] * a, body_bbox[i + 3] * a) for i, a in enumerate(axis)),
    ]
    if all(end_states) and all(abs(a - b) < 0.01 for a, b in zip(limits, interval)):
        return True
    if all(end_states):
        trace = uf_method(uf, "TraceARay")
        transform = [float(i % 5 == 0) for i in range(16)]
        middle = scaled(feature["centroid_mm"], 1.0 / scale)
        body_tag = row["obj"].GetBody().Tag
        if uf_method(uf, "AskPointContainment")(middle, body_tag) == 2:
            if all(trace(1, [body_tag], middle, scaled(axis, sign), transform, 1)[0] == 0 for sign in (-1.0, 1.0)):
                return True
    return None


def constraint_evidence(instances, target, target_path, by_tag, stats, errors):
    # Nested positioners describe occurrences in that subassembly's own context.
    # Only visit ancestors of the selected occurrence; resolve their direct
    # references against that same prototype's relative occurrence route.
    for ancestor, path in instances:
        if not target_path.startswith(path + "/"):
            continue
        try:
            parent_part = ancestor.Prototype
            local = component_instances(parent_part.ComponentAssembly.RootComponent)
            suffix = target_path[len(path) :]
            local_target = next((c for c, p in local if p[len(local[0][1]) :] == suffix), None)
            if local_target is None:
                continue
            constraints = parent_part.ComponentAssembly.Positioner.Constraints
        except Exception as exc:
            stats["explicit_failed"] += 1
            errors.append("positioner {}: {}".format(path, exc))
            continue
        for constraint in constraints:
            try:
                refs = []
                for ref in constraint.GetReferences():
                    geom = ref.GetGeometry()
                    comp = getattr(geom, "OwningComponent", None)
                    proto = ref.GetPrototypeGeometry() if hasattr(ref, "GetPrototypeGeometry") else geom.Prototype
                    refs.append((comp, proto))
                selected = [g for c, g in refs if c is not None and c.Tag == local_target.Tag]
                others = [str(c.DisplayName) for c, g in refs if c is not None and c.Tag != local_target.Tag]
                for proto in selected:
                    f = by_tag.get(proto.Tag)
                    if f is None or not others:
                        continue
                    for peer in others:
                        f["mating_constraints"].append(
                            {
                                "source": "AssemblyConstraint",
                                "type": str(constraint.ConstraintType),
                                "mating_part": peer,
                                "role": infer_role_from_part_name(
                                    peer, f["type"], f["is_internal"], f.get("_hole_kind")
                                ),
                            }
                        )
                    stats["explicit_matched"] += 1
                stats["explicit_read"] += 1
            except Exception as exc:
                stats["explicit_failed"] += 1
                errors.append("constraint {}: {}".format(path, exc))


def inspect_occurrence_mates(uf, target, path, rows, instances, assembly_scale, stats, errors):
    ask = uf_method(uf, "AskFaceData")
    targets = []
    for row in rows:
        feature = row.get("feature")
        if feature is None:
            continue
        obj = target.FindOccurrence(row["proto_face"])
        if obj is None:
            continue
        data = ask(obj.Tag)
        targets.append((feature, obj, data))
    for comp, other_path in instances[1:]:
        if comp.Tag == target.Tag or other_path.startswith(path + "/"):
            continue
        for b, faces in solid_body_faces(comp.Prototype):
            ob = comp.FindOccurrence(b)
            if ob is None:
                continue
            bb = ask_bbox(uf, ob.Tag)
            near = [(f, obj, d) for f, obj, d in targets if bbox_intersects(d[3], bb, 2.0 / assembly_scale)]
            if not near:
                continue
            for proto_face in faces:
                peer = comp.FindOccurrence(proto_face)
                if peer is None:
                    continue
                try:
                    e = ask(peer.Tag)
                    for f, obj, d in near:
                        if d[0] != e[0] or not bbox_intersects(d[3], e[3], 2.0 / assembly_scale):
                            continue
                        n1, n2 = vec_unit(d[2]), vec_unit(e[2])
                        evidence = {}
                        max_gap_mm = 0.6
                        if d[0] == 22:
                            # Plane normal from AskFaceData can be surface-sense reversed.
                            if dot(n1, n2) * d[6] * e[6] > -0.99999:
                                continue
                            if abs(dot(minus(d[1], e[1]), n1)) * assembly_scale > 0.05:
                                continue
                            area = trimmed_planar_overlap(uf, obj, peer, d[1], e[1], n1, assembly_scale)
                            if area <= 0:
                                continue
                            evidence["overlap_area_lower_bound_mm2"] = area
                            contact_type = "OpposedTrimmedPlanes"
                        elif d[0] == 16:
                            if d[6] * e[6] >= 0 or abs(dot(n1, n2)) < 0.99999:
                                continue
                            if axis_distance(d[1], e[1], n1) * assembly_scale > 0.05:
                                continue
                            t = cylinder_interval(uf, obj.Tag, n1, d[3], assembly_scale)
                            s = cylinder_interval(uf, peer.Tag, n1, e[3], assembly_scale)
                            overlap = min(t[1], s[1]) - max(t[0], s[0])
                            if overlap <= 0.01:
                                continue
                            evidence["axial_overlap_mm"] = overlap
                            contact_type = "CoaxialCylinders"
                            # ISO 273 medium/coarse clearance holes M12..M24 have radial gaps up to ~1.5 mm.
                            nom_d = float(f.get("diameter_mm") or 0.0)
                            max_gap_mm = max(0.6, min(2.0, nom_d * 0.12))
                        else:
                            continue
                        gap = ask_min_dist(uf, obj.Tag, peer.Tag) * assembly_scale
                        if gap > max_gap_mm:
                            continue
                        role = infer_role_from_part_name(
                            comp.DisplayName, f["type"], f.get("is_internal"), f.get("_hole_kind")
                        )
                        if role == "Spigot_Clearance" and d[0] == 16:
                            if ((f.get("cylindrical_span_deg") or 0.0) < 359.99
                                    or cylinder_angular_span(uf, peer.Tag) < 359.99):
                                role = "General_Mating"
                        if any(
                            m.get("occurrence_path") == other_path and m["role"] == role
                            for m in f["mating_constraints"]
                        ):
                            continue
                        evidence.update(
                            {
                                "source": "GeometricProximity",
                                "type": contact_type,
                                "role": role,
                                "mating_part": comp.DisplayName,
                                "occurrence_path": other_path,
                                "clearance_mm": gap,
                            }
                        )
                        f["mating_constraints"].append(evidence)
                        stats["proximity_inferred"] += 1
                except Exception as exc:
                    stats["proximity_failed"] += 1
                    if len(errors) < 20:
                        errors.append("occurrence {}: {}".format(other_path, exc))


def extract_part_context_from_nx(job: Dict[str, Any]) -> Dict[str, Any]:
    import NXOpen
    import NXOpen.UF

    job_files.validate_extract_paths(job)
    session = NXOpen.Session.GetSession()
    uf = NXOpen.UF.UFSession.GetUFSession()
    session.Parts.LoadOptions.ComponentLoadMethod = NXOpen.LoadOptions.LoadMethod.AsSaved
    session.Parts.LoadOptions.UsePartialLoading = False
    session.Parts.LoadOptions.ComponentsToLoad = NXOpen.LoadOptions.LoadComponents.All
    part, status = session.Parts.OpenBaseDisplay(job["input_path"])
    try:
        if status and status.NumberUnloadedParts:
            raise ValueError("Assembly contains unloaded parts: {}".format([
                (status.GetPartName(i), status.GetStatusDescription(i)) for i in range(status.NumberUnloadedParts)]))
    finally:
        if status:
            status.Dispose()
    stats = {
        "explicit_read": 0,
        "explicit_matched": 0,
        "explicit_failed": 0,
        "proximity_inferred": 0,
        "proximity_failed": 0,
    }
    warnings = []
    try:
        instances = component_instances(part.ComponentAssembly.RootComponent)
        target, target_path = select_instance(
            instances, job.get("target_component_path") or job.get("target_component_name")
        )
        proto = target.Prototype if target is not None else part
        local_instances = (
            component_instances(proto.ComponentAssembly.RootComponent) if target is not None else instances
        )
        aggregate = bool(job.get("is_assembly_drawing") and local_instances)
        bodies = body_sources(proto, None if aggregate else target_path, local_instances, aggregate)
        if not bodies:
            raise ValueError("No loaded solid bodies for requested target")
        unit, scale = part_units(proto)
        assembly_unit, assembly_scale = part_units(part)
        bounds = [float("inf")] * 3 + [-float("inf")] * 3
        source_metadata = {}
        for dependency in [part, proto] + [c.Prototype for c, p in instances]:
            src_path = dependency.FullPath
            if src_path not in source_metadata:
                source_metadata[src_path] = {
                    "part_path": src_path,
                    "source_units": part_units(dependency)[0],
                    "sha256": job_files.sha256(src_path),
                    "mtime_ns": os.stat(src_path).st_mtime_ns,
                }
        data_rows = []
        by_tag = {}
        features = []
        for obj, proto_body, proto_faces, owner, path, occ in bodies:
            occurrence_key = json.dumps(stable_instance_chain(uf,occ),ensure_ascii=False) if occ is not None else None
            src_path = owner.FullPath
            factor = scale
            bb = scaled(ask_bbox(uf, obj.Tag), factor)
            if any(not math.isfinite(v) for v in bb) or any(bb[i + 3] <= bb[i] for i in range(3)):
                raise ValueError("Invalid bounding box of solid: {}".format(path or src_path))
            for i in range(3):
                bounds[i] = min(bounds[i], bb[i])
                bounds[i + 3] = max(bounds[i + 3], bb[i + 3])
            semantics = map_faces_to_feature_semantics(owner, warnings)
            rows = []
            for pf in proto_faces:
                face = occ.FindOccurrence(pf) if occ is not None else pf
                ref = face_ref(uf, pf, owner, path)
                if occurrence_key is not None:
                    ref["occurrence_instance_key"] = occurrence_key
                data = ask_face_data(uf, face.Tag)
                kind, point, direction, fbox, radius, rad_data, sense = data
                vector = vec_unit(direction)
                row = {
                    "obj": face,
                    "proto_face": pf,
                    "source": ref,
                    "kind": kind,
                    "direction": vector,
                    "body_bbox_mm": bb,
                    "bbox_mm": scaled(fbox, factor),
                    "point_mm": scaled(point, factor),
                }
                rows.append(row)
                if kind not in (16, 17, 18, 19, 22, 43):
                    continue
                sem = semantics.get(pf.Tag, {})
                attrs = design_attributes(pf)
                f = {
                    "feat_id": "F_{:02d}".format(len(features) + 1),
                    "feature_name": sem.get("feature_name"),
                    "_hole_kind": sem.get("hole_kind"),
                    "_native_pattern": sem.get("native_pattern"),
                    "_body_identity": (src_path, path, str(proto_body.JournalIdentifier)),
                    "thread_spec": attrs.get("NX_DRAW_THREAD_SPEC") or sem.get("thread_spec"),
                    "mating_constraints": [],
                    "fastener_spec": attrs.get("NX_DRAW_FASTENER_SPEC"),
                    "_declared_pattern": attrs.get("NX_DRAW_PATTERN_ID"),
                    "_declared_pcd": attrs.get("NX_DRAW_PCD_MM"),
                    "design_attributes": attrs,
                    "source_faces": [ref],
                    "coordinate_space": "assembly" if aggregate else "prototype",
                    "face_color_id": getattr(pf, "Color", None),
                }
                center = [(fbox[i] + fbox[i + 3]) * factor / 2.0 for i in range(3)]
                if kind == 22:
                    f.update(
                        type="PlanarFace",
                        is_internal=None,
                        normal=scaled(vector, float(sense)),
                        centroid_mm=center,
                        plane_point_mm=scaled(point, factor),
                    )
                    try:
                        f["area_mm2"] = measure_area_mm2(owner, pf)
                        f["area_method"] = "nx_trimmed_face"
                    except Exception as exc:
                        f["area_mm2"] = None
                        warnings.append("Face area unavailable {}: {}".format(ref, exc))
                elif kind == 16:
                    start = scaled(point, factor)
                    try:
                        angular_span = cylinder_angular_span(uf, pf.Tag)
                    except Exception as exc:
                        angular_span = None
                        warnings.append("Cannot measure cylinder angular span {}: {}".format(ref, exc))
                    try:
                        ends = cylinder_interval(uf, face.Tag, vector, fbox, factor)
                    except Exception as exc:
                        ends = None
                        warnings.append("Cannot measure hole limits {}: {}".format(ref, exc))
                    mid = sum(ends) / 2.0 if ends else dot(center, vector)
                    center = [x + (mid - dot(start, vector)) * a for x, a in zip(start, vector)]
                    f.update(
                        type="CylindricalFace",
                        is_internal=int(sense) == -1,
                        diameter_mm=float(radius) * 2 * factor,
                        cylindrical_span_deg=angular_span,
                        depth_mm=ends[1] - ends[0] if ends else None,
                        axis_interval_mm=ends,
                        axis=vector,
                        axis_point_mm=start,
                        centroid_mm=center,
                    )
                    native = [pkg for pkg in sem.get("hole_packages", [])
                              if f["is_internal"] and abs(pkg["diameter"] - f["diameter_mm"]) <= 1.0e-4]
                    if len(native) == 1:
                        f["native_hole"] = native[0]
                        if "counterbore_depth" in native[0]:
                            f["counterbore_depth_mm"] = native[0]["counterbore_depth"]
                            f["counterbore_diameter_mm"] = native[0]["counterbore_diameter"]
                        if native[0].get("thread"):
                            f["thread_spec"] = native[0]["thread"].replace("×", "x")
                            f["_hole_kind"] = "Threaded_Hole"
                    elif native:
                        warnings.append("Multiple native Hole Packages match the cylinder {}".format(ref))
                elif kind == 17:
                    f.update(
                        type="ConicalFace",
                        is_internal=int(sense) == -1,
                        diameter_mm=float(radius) * 2 * factor if float(radius) > 0 else None,
                        half_angle_deg=round(math.degrees(abs(float(rad_data))), 3),
                        axis=vector,
                        axis_point_mm=scaled(point, factor),
                        centroid_mm=center,
                    )
                else:
                    subtype = {18: "sphere", 19: "torus_fillet", 43: "bsurface"}.get(kind, "freeform")
                    f.update(
                        type="FreeformSurface",
                        surface_subtype=subtype,
                        is_internal=int(sense) == -1 if kind in (18, 19) else None,
                        radius_mm=(float(rad_data) * factor if kind == 19 and float(rad_data) > 0
                                   else float(radius) * factor if kind == 18 and float(radius) > 0 else None),
                        centroid_mm=center,
                    )
                    try:
                        f["area_mm2"] = measure_area_mm2(owner, pf)
                        f["area_method"] = "nx_trimmed_face"
                    except Exception:
                        f["area_mm2"] = None
                role = {
                    "Countersunk_Hole": "Countersunk_Hole",
                    "Counterbore": "Counterbore",
                    "Threaded_Hole": "Threaded_Hole",
                }.get(f.get("_hole_kind"))
                if not role and f["feature_name"]:
                    role = next(
                        (
                            hint
                            for words, hint in FEATURE_NAME_HINTS
                            if any(w in str(f["feature_name"]).lower() for w in words)
                        ),
                        None,
                    )
                if attrs.get("NX_DRAW_ROLE"):
                    f["mating_constraints"].append(
                        {
                            "source": "FeatureSemantic",
                            "type": "FaceAttribute",
                            "mating_part": "NX_DRAW_ROLE",
                            "role": attrs["NX_DRAW_ROLE"],
                        }
                    )
                if role and role != attrs.get("NX_DRAW_ROLE"):
                    f["mating_constraints"].append(
                        {
                            "source": "FeatureSemantic",
                            "type": sem.get("hole_kind") or "FeatureNameHint",
                            "mating_part": f["feature_name"] or role,
                            "role": role,
                        }
                    )
                features.append(f)
                row["feature"] = f
                by_tag[pf.Tag] = f
            for row in rows:
                f = row.get("feature")
                if not f or f["type"] != "CylindricalFace" or not f.get("is_internal"):
                    continue
                if not f.get("native_hole") and (f.get("cylindrical_span_deg") or 0.0) < 359.99:
                    continue
                try:
                    f["is_through"] = detect_through(uf, row, rows, bb, factor)
                except Exception:
                    f["is_through"] = None
                ev = hole_wall_evidence(uf, row, rows, factor)
                f["wall_evidence"] = ev
                f["min_edge_distance_mm"] = (
                    ev["min_wall_mm"] + f["diameter_mm"] / 2.0 if ev["status"] == "measured" else None
                )
            data_rows.extend(rows)
        if target is not None and not aggregate:
            constraint_evidence(instances, target, target_path, by_tag, stats, warnings)
            inspect_occurrence_mates(
                uf, target, target_path, data_rows, instances, assembly_scale, stats, warnings
            )
        for f in features:
            f["machining_priority"] = classify_machining_priority(
                [m["role"] for m in f["mating_constraints"]], f.get("area_mm2")
            )
            declared_priority = f["design_attributes"].get("NX_DRAW_PRIORITY")
            if declared_priority in ("A_Critical_Fit", "B_Primary_Datum", "C_Clearance_Assembly", "D_General"):
                f["machining_priority"] = declared_priority
        sizes = [bounds[i + 3] - bounds[i] for i in range(3)]
        ctx = {
            "nx_version": str(session.GetEnvironmentVariableValue("UGII_VERSION")),
            "part_name": target.DisplayName
            if target is not None
            else os.path.splitext(os.path.basename(proto.FullPath))[0],
            "part_path": proto.FullPath,
            "assembly_path": part.FullPath if instances else None,
            "is_assembly_drawing": bool(job.get("is_assembly_drawing")),
            "source_sha256": job_files.sha256(proto.FullPath),
            "source_mtime_ns": os.stat(proto.FullPath).st_mtime_ns,
            "source_units": unit,
            "geometry_units": "mm",
            "assembly_units": assembly_unit,
            "component_path": target_path,
            "coordinate_space": "assembly" if aggregate else "prototype",
            "model_sources": list(source_metadata.values()),
            "bounding_box_mm": sizes,
            "bounding_box_limits_mm": bounds,
            "expressions": extract_expressions(proto),
            "features": finalize_features(cluster_hole_patterns(features, bounds), sizes),
            "assembly_evidence_counts": stats,
            "extraction_warnings": warnings,
        }
        ctx.update(material_finish(proto))
        job_files.write_json(job["output_context_path"], ctx)
        return ctx
    finally:
        part.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)


def main() -> int:
    job_path = os.environ.get("NX_DRAFTING_JOB_JSON")
    if not job_path or not os.path.isfile(job_path):
        raise RuntimeError("NX_DRAFTING_JOB_JSON environment variable must point to a valid job JSON file.")
    with open(job_path, "r", encoding="utf-8") as fp:
        job = json.load(fp)

    # This validation must precede the exception/report path. Never open an
    # untrusted report destination after validation itself has failed.
    job_files.validate_extract_paths(job)
    report = {"stage": "Stage1_Extract", "status": "STARTED", "input_path": job.get("input_path")}
    try:
        ctx = extract_part_context_from_nx(job)
        report["status"] = "OK"
        report["feature_count"] = len(ctx.get("features", []))
        report["bounding_box_mm"] = ctx.get("bounding_box_mm")
        report["assembly_evidence_counts"] = ctx["assembly_evidence_counts"]
        report["warnings"] = ctx["extraction_warnings"]
        report["output_context_path"] = job["output_context_path"]
        rc = 0
    except Exception as exc:
        report["status"] = "ERROR"
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc()
        rc = 1

    if job.get("report_path"):
        job_files.write_json(job["report_path"], report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
