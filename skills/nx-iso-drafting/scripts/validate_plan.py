#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ISO GPS Drawing Plan Deterministic Gatekeeper (validate_plan.py)
- Strictly Python 3.6+ compatible, standard library only (zero third-party deps).
- Enforces latest ISO GPS rules: ISO 8015 / 1101 / 2692 / 5458 (CZ) / 5459 (short-axis) /
  14405-1 (Envelope E) / 286 / 22081:2021 (explicit general tolerances), Master Model A3,
  0M / M priority math (both internal & external FOS), and red-line interception.
- Can run via standalone Python CLI OR inside Siemens NX run_journal.exe via NX_DRAFTING_JOB_JSON.
"""

import argparse
import json
import os
import math
import hashlib
import re
import sys
from typing import Any, Dict, List, Optional, Set


SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
from layout_and_scale import load_profile, Rect2D
from job_files import same_file, write_json
from drafting_rules import (CYLINDRICAL_SURFACE_CONTROLS, DATUM_ATTACH, datum_attach,
                            datum_dimension_candidates, datum_geometry, frame_attachment, is_locating)

VALID_VIEW_TYPES = set([
    "Front", "Top", "Side", "Section", "HalfSection",
    "SteppedSection", "RevolvedSection", "Detail", "Auxiliary", "Isometric"
])
VALID_ATTACH_TARGETS = set(["DIMENSION_LINE", "EXT_LINE_OFFSET", "SURFACE_OR_EDGE"])
VALID_TEMPLATE_KINDS = set(["A3_PART_58", "A3_ASM_58"])
VALID_DIM_TYPES = set([
    "Diameter", "Linear", "PCD", "Angle", "CoordX", "CoordY",
    "Thread", "Width", "Depth", "Radius", "Chamfer", "OverallEnvelope"
])
VALID_DIM_MODIFIERS = set(["NONE", "E"])
VALID_SIZE_MODIFIERS = set([
    "LP", "LS", "GG", "GX", "GN", "GC", "CC", "CA", "CV",
    "SX", "SN", "SA", "SM", "SD", "SR", "SQ",
    "UF", "CT", "ACS", "SCS", "ALS", "F", "E"
])
VALID_ZONE_MODIFIERS = set(["NONE", "M", "L"])
PROFILE_SYMBOLS = set(["ProfileLine", "ProfileSurface"])
NON_CYLINDRICAL_FOS_TYPES = set(["Slot", "Groove"])
VALID_GDT_SYMBOLS = set([
    "Position", "Flatness", "Straightness", "Circularity", "Cylindricity",
    "Perpendicularity", "Parallelism", "Angularity", "Concentricity",
    "Symmetry", "Runout", "TotalRunout", "ProfileLine", "ProfileSurface"
])

FORM_SYMBOLS = set(["Flatness", "Straightness", "Circularity", "Cylindricity"])
SURFACE_ONLY_SYMBOLS = set([
    "Flatness", "Circularity", "Cylindricity",
    "Runout", "TotalRunout", "ProfileSurface"
])
NO_DIAMETER_ZONE_SYMBOLS = set([
    "Flatness", "Circularity", "Cylindricity",
    "Runout", "TotalRunout", "ProfileSurface", "ProfileLine", "Symmetry"
])
DIAMETER_ZONE_REQUIRED_FOR_CYLINDER = set(["Position", "Concentricity"])
TED_REQUIRED_SYMBOLS = set(["Position", "ProfileSurface", "ProfileLine", "Angularity"])
LOCATING_DIM_TYPES = set(["PCD", "Angle", "CoordX", "CoordY", "Linear"])
SIZE_DIM_TYPES = set(["Diameter", "Width"])

NON_FOS_GEOM_TYPES = set(["PlanarFace", "FreeformSurface", "ConicalFace"])
CYLINDRICAL_GEOM_TYPES = set([
    "CylindricalFace", "HolePattern", "CounterborePattern",
    "CountersunkHolePattern", "ThreadedHolePattern"
])
EXTERNAL_GEOM_TYPES = set(["Shaft", "Boss", "Spigot_Male", "ExternalCylinder", "Pin"])

REDLINE_NO_M_ROLES = set([
    "Bearing_Bore", "Bearing_Shaft", "Dowel_Press", "Press_Dowel",
    "Gear_Center", "Reducer_Mesh", "Spline", "Face_Gear",
    "Dynamic_Seal", "Oil_Seal", "Seal_Surface"
])
ENVELOPE_REQUIRED_ROLES = set([
    "Bearing_Bore", "Bearing_Shaft", "Dowel_Press", "Press_Dowel", "Precision_Spigot"
])
CLEARANCE_HOLE_ROLES = set(["Bolt_Clearance", "Bolt_Circle", "Clearance_Hole", "Counterbore", "Countersunk_Hole"])
THREADED_ROLES = set(["Threaded_Hole", "Tapped_Hole"])

ROUGHNESS_MAX_BY_ROLE = {
    "Bearing_Bore": 1.6,
    "Bearing_Shaft": 1.6,
    "Dynamic_Seal": 0.8,
    "Oil_Seal": 0.8,
    "Dowel_Press": 1.6,
    "Main_Mounting_Face": 3.2
}

MIN_ZERO_M_CLEARANCE_BANDWIDTH_MM = 0.30
MIN_ZERO_M_SPIGOT_BANDWIDTH_MM = 0.05
MIN_CLEARANCE_WARN_MM = 0.10
MIN_WALL_ERROR_MM = 1.50
MIN_WALL_WARN_MM = 2.00
MIN_SHORT_DATUM_LD_RATIO = 0.30
MAX_RECOMMENDED_GDT_FRAMES = 8

METRIC_THREAD_RE = re.compile(r"\bM(\d+(?:\.\d+)?)\b", re.IGNORECASE)
BOGUS_ISO_22081_CLASS_RE = re.compile(r"ISO\s*22081\s*[-_]\s*[fmcHvKL]+", re.IGNORECASE)
CROSS_STANDARD_CONTAMINATION_RE = re.compile(
    r"(?:ASME\s*Y14\.5|ANSI\s*Y14\.5|Rule\s*#?1|第一法则|GB/T\s*1804|GB/T\s*1184|ISO\s*2768|SEP\s*REQT|SIM\s*REQT|\bRFS\b|\bAVG\b|Ⓢ|Ⓤ)",
    re.IGNORECASE
)
CROSS_STANDARD_CASE_SENSITIVE_RE = re.compile(
    r"(?:\bCR\b|\bCR(?=\d)|\bST\b|<ST>|⟨ST⟩)"
)


class Issue(object):
    def __init__(self, severity: str, code: str, target_id: str, message: str, fix_hint: str) -> None:
        self.severity = severity
        self.code = code
        self.target_id = target_id
        self.message = message
        self.fix_hint = fix_hint

    def to_dict(self) -> Dict[str, str]:
        return {
            "severity": self.severity,
            "code": self.code,
            "target_id": self.target_id,
            "message": self.message,
            "fix_hint": self.fix_hint
        }


def get_feature_roles(feat: Dict[str, Any]) -> Set[str]:
    roles = set()  # type: Set[str]
    if isinstance(feat.get("role"), str) and feat["role"]:
        roles.add(feat["role"])
    for mc in feat.get("mating_constraints", []):
        if isinstance(mc, dict):
            role = mc.get("role")
            if isinstance(role, str) and role:
                roles.add(role)
    return roles


def is_external_feature(feat: Optional[Dict[str, Any]], roles: Set[str]) -> bool:
    if feat is None:
        return False
    if feat.get("is_internal") is False:
        return True
    if feat.get("is_internal") is True:
        return False
    if str(feat.get("type", "")) in EXTERNAL_GEOM_TYPES:
        return True
    for role in roles:
        lower = role.lower()
        if "shaft" in lower or "male" in lower or "pin" in lower:
            return True
    return False


def infer_fastener_max_d(feat: Dict[str, Any]) -> Optional[float]:
    explicit = feat.get("fastener_max_d_mm")
    if isinstance(explicit, (int, float)) and explicit > 0:
        return float(explicit)
    for key in ("fastener_spec", "hole_spec", "mating_spec"):
        val = feat.get(key)
        if isinstance(val, str):
            m = METRIC_THREAD_RE.search(val)
            if m:
                try:
                    return float(m.group(1))
                except ValueError:
                    pass
    return None


def find_size_dimensions(feat_id: str, dimensions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    matched = []  # type: List[Dict[str, Any]]
    for dim in dimensions:
        if (
            dim.get("feat_id") == feat_id
            and dim.get("dim_type") in SIZE_DIM_TYPES
            and not dim.get("is_ted", False)
            and not dim.get("is_reference", False)
        ):
            matched.append(dim)
    return matched


def schema_errors(value, rule, location):
    """Validate the JSON Schema keywords used by the two shipped Draft 7 schemas."""
    kinds = {"object": dict, "array": list, "string": str, "number": (float, int),
             "integer": int, "boolean": bool, "null": type(None)}
    types = rule.get("type", [])
    types = types if isinstance(types, list) else [types]
    if types and not any(isinstance(value, kinds[t]) and
                         (t not in ("number", "integer") or type(value) is not bool)
                         for t in types):
        yield location, "expected " + " or ".join(types)
        return
    if "enum" in rule and value not in rule["enum"]:
        yield location, "not an allowed enum value"
    if "const" in rule and value != rule["const"]:
        yield location, "unexpected constant"
    if isinstance(value, dict):
        props = rule.get("properties", {})
        for key in rule.get("required", []):
            if key not in value:
                yield location + "." + key, "required property is missing"
        for key, child in value.items():
            if key in props:
                for issue in schema_errors(child, props[key], location + "." + key):
                    yield issue
            elif rule.get("additionalProperties") is False:
                yield location + "." + key, "unknown property"
    elif isinstance(value, list):
        if len(value) < rule.get("minItems", 0) or len(value) > rule.get("maxItems", float("inf")):
            yield location, "invalid array length"
        for index, child in enumerate(value):
            for issue in schema_errors(child, rule.get("items", {}), "{}[{}]".format(location, index)):
                yield issue
    elif isinstance(value, str):
        if len(value) < rule.get("minLength", 0) or ("pattern" in rule and not re.search(rule["pattern"], value)):
            yield location, "invalid string"
    elif type(value) in (int, float):
        if not math.isfinite(value) or value < rule.get("minimum", -float("inf")) or value <= rule.get("exclusiveMinimum", -float("inf")):
            yield location, "number outside allowable range"


def worst_wall_mm(edge_distance, mmc, lmc, position_tolerance):
    """Worst material remaining from a position-controlled hole to a fixed boundary."""
    return edge_distance - (lmc + position_tolerance + lmc - mmc) / 2.0


def axis_aligned(left, right):
    a, b = left.get("axis"), right.get("axis")
    if not a or not b:
        return False
    norm_a = math.sqrt(sum(x*x for x in a))
    norm_b = math.sqrt(sum(x*x for x in b))
    if min(norm_a, norm_b) < 1e-12:
        return False
    unit = [x/norm_a for x in a]
    if abs(sum(x*y for x,y in zip(unit,b)) / norm_b) < 1.0 - 1e-8:
        return False
    left_center, right_center = left.get("centroid_mm"), right.get("centroid_mm")
    if not left_center or not right_center:
        return False
    delta = [x-y for x,y in zip(left_center, right_center)]
    offset = sum(x*y for x,y in zip(unit,delta))
    return sum((d - offset*u)**2 for d,u in zip(delta,unit)) <= 1e-6


class PlanValidator(object):
    def __init__(self, plan: Dict[str, Any], context: Optional[Dict[str, Any]] = None,
                 profile: Optional[Dict[str, Any]] = None) -> None:
        self.profile = profile or load_profile()
        scales = self.profile["scales"]
        self.valid_scales = set(scales["primary_iso_5455"] + scales["intermediate_allowed"])
        self.plan = plan
        self.context = context
        self.issues = []  # type: List[Issue]
        self.features_by_id = {}  # type: Dict[str, Dict[str, Any]]
        if isinstance(context, dict) and isinstance(context.get("features"), list):
            for feat in context["features"]:
                if not isinstance(feat, dict):
                    continue
                fid = feat.get("feat_id")
                if isinstance(fid, str):
                    if fid in self.features_by_id:
                        self.add_error("DUPLICATE_FEAT_ID", fid, "Duplicate feature ID.", "Re-extract unique feature IDs.")
                    self.features_by_id[fid] = feat
        self.views_by_id = {}  # type: Dict[str, Dict[str, Any]]
        self.datums_by_label = {}  # type: Dict[str, Dict[str, Any]]
        self.datums_by_feat = {}  # type: Dict[str, List[Dict[str, Any]]]
        self.dims_by_id = {}  # type: Dict[str, Dict[str, Any]]
        self.roughness_by_feat = {}  # type: Dict[str, float]

    def add_error(self, code: str, target_id: str, message: str, fix_hint: str) -> None:
        self.issues.append(Issue("ERROR", code, target_id, message, fix_hint))

    def add_warning(self, code: str, target_id: str, message: str, fix_hint: str) -> None:
        self.issues.append(Issue("WARNING", code, target_id, message, fix_hint))

    def run(self) -> List[Issue]:
        directory = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schemas")
        invalid = False
        for name, data in (("drawing_plan", self.plan), ("part_context", self.context)):
            with open(os.path.join(directory, name + ".schema.json"), encoding="utf-8") as fp:
                schema = json.load(fp)
            for location, error in schema_errors(data, schema, name):
                invalid = True
                self.add_error("SCHEMA_INVALID", location, error, "Correct the field before validating engineering intent.")
        if invalid:
            return self.issues
        self._check_top_level_schema()
        self._index_plan_entities()
        self._check_references()
        self._check_drawing_dependencies()
        self._check_feature_coverage()
        self._check_datums()
        self._check_dimensions()
        self._check_gdt_frames()
        self._check_surface_finish()
        self._check_general_hygiene()
        return self.issues

    def _check_top_level_schema(self) -> None:
        required_keys = [
            "part_name", "master_model_mode", "template_kind", "sheet_size",
            "standard", "projection_method", "general_tolerance",
            "sheet_scale", "views", "datums", "dimensions", "gdt_frames",
            "surface_finish", "general_notes"
        ]
        for key in required_keys:
            if key not in self.plan:
                self.add_error(
                    "SCHEMA_MISSING_KEY", "ROOT",
                    "Missing required top-level key: '{0}'.".format(key),
                    "Add '{0}' per schemas/drawing_plan.schema.json.".format(key)
                )

        if self.plan.get("master_model_mode") is not True:
            self.add_error(
                "MASTER_MODEL_REQUIRED", "ROOT",
                "master_model_mode must be true (two separate files: model .prt + drawing .prt).",
                "Set master_model_mode=true."
            )
        if self.plan.get("sheet_size") != "A3":
            self.add_error(
                "INVALID_SHEET_SIZE", "ROOT",
                "sheet_size must be 'A3' per 58图纸 A3 template policy.",
                "Set sheet_size='A3'."
            )
        if self.plan.get("template_kind") not in VALID_TEMPLATE_KINDS:
            self.add_error(
                "INVALID_TEMPLATE_KIND", "ROOT",
                "template_kind '{0}' is invalid.".format(self.plan.get("template_kind")),
                "Use 'A3_PART_58' or 'A3_ASM_58'."
            )
        if self.plan.get("projection_method") != "ISO_FIRST_ANGLE":
            self.add_error(
                "INVALID_PROJECTION", "ROOT",
                "projection_method must be 'ISO_FIRST_ANGLE'.",
                "Set projection_method to 'ISO_FIRST_ANGLE'."
            )
        if self.plan.get("sheet_scale") not in self.valid_scales:
            self.add_error(
                "INVALID_SCALE", "ROOT",
                "sheet_scale '{0}' is not in allowed ISO 5455 / intermediate scale sequence.".format(self.plan.get("sheet_scale")),
                "Run scripts/layout_and_scale.py to select a valid A3 scale."
            )
        for s_item in self.plan.get("sheets", []):
            if isinstance(s_item, dict) and s_item.get("sheet_scale") and s_item["sheet_scale"] not in self.valid_scales:
                self.add_error(
                    "INVALID_SCALE", str(s_item.get("sheet_id", "SHEETS")),
                    "Per-sheet sheet_scale '{0}' is not in allowed ISO 5455 / intermediate scale sequence.".format(s_item["sheet_scale"]),
                    "Choose a scale configured in drafting_profile.json."
                )

        # ISO 22081:2021 general tolerance validation
        gen_tol = self.plan.get("general_tolerance")
        if not isinstance(gen_tol, dict):
            self.add_error(
                "INVALID_ISO_22081_OBJECT", "GENERAL_TOLERANCE",
                "general_tolerance must be a structured ISO 22081:2021 object (no legacy class string).",
                "Provide {standard: 'ISO 22081:2021', general_profile_mm: 0.2, general_size_tol_mm: 0.15}."
            )
        else:
            if gen_tol.get("standard") != "ISO 22081:2021":
                self.add_error(
                    "OUTDATED_GENERAL_TOL_STANDARD", "GENERAL_TOLERANCE",
                    "general_tolerance.standard must be 'ISO 22081:2021'.",
                    "Upgrade general_tolerance.standard to 'ISO 22081:2021'."
                )
            gp = gen_tol.get("general_profile_mm")
            gs = gen_tol.get("general_size_tol_mm")
            if not isinstance(gp, (int, float)) or float(gp) <= 0.0:
                self.add_error(
                    "MISSING_ISO_22081_PROFILE", "GENERAL_TOLERANCE",
                    "ISO 22081:2021 requires an explicit positive general_profile_mm value.",
                    "Set general_profile_mm (e.g. 0.2 or 0.3)."
                )
            if not isinstance(gs, (int, float)) or float(gs) <= 0.0:
                self.add_error(
                    "MISSING_ISO_22081_SIZE", "GENERAL_TOLERANCE",
                    "ISO 22081:2021 requires an explicit positive general_size_tol_mm value.",
                    "Set general_size_tol_mm (e.g. 0.15 or 0.2)."
                )

    def _index_plan_entities(self) -> None:
        for view in self.plan.get("views", []):
            vid = view.get("view_id")
            if isinstance(vid, str):
                if vid in self.views_by_id:
                    self.add_error("DUPLICATE_VIEW_ID", vid, "Duplicate view_id '{0}'.".format(vid), "Ensure unique view_id values.")
                self.views_by_id[vid] = view
            vtype = view.get("type")
            if vtype not in VALID_VIEW_TYPES:
                self.add_error(
                    "INVALID_VIEW_TYPE", str(vid),
                    "Unsupported view type '{0}'.".format(vtype),
                    "Use one of: {0}.".format(", ".join(sorted(VALID_VIEW_TYPES)))
                )
            local_scale = view.get("local_scale")
            if local_scale is not None and local_scale not in self.valid_scales:
                self.add_error("INVALID_LOCAL_SCALE", str(vid), "Invalid local_scale '{0}'.".format(local_scale), "Use a valid scale.")
            if vtype == "Detail" and not local_scale:
                self.add_warning("DETAIL_MISSING_LOCAL_SCALE", str(vid), "Detail view should declare an explicit local_scale.", "Set local_scale (e.g. '2:1' or '5:1').")

        for datum in self.plan.get("datums", []):
            label = datum.get("datum_label")
            fid = datum.get("feat_id")
            if isinstance(label, str):
                if label in self.datums_by_label:
                    self.add_error("DUPLICATE_DATUM_LABEL", "DATUM_{0}".format(label), "Duplicate datum '{0}'.".format(label), "Keep each datum label unique.")
                self.datums_by_label[label] = datum
            if isinstance(fid, str):
                self.datums_by_feat.setdefault(fid, []).append(datum)

        for dim in self.plan.get("dimensions", []):
            did = dim.get("dim_id")
            if isinstance(did, str):
                if did in self.dims_by_id:
                    self.add_error("DUPLICATE_DIM_ID", did, "Duplicate dim_id '{0}'.".format(did), "Use unique D_xx identifiers.")
                self.dims_by_id[did] = dim

        seen_gdt = set()  # type: Set[str]
        for gdt in self.plan.get("gdt_frames", []):
            gid = gdt.get("gdt_id")
            if isinstance(gid, str):
                if gid in seen_gdt:
                    self.add_error("DUPLICATE_GDT_ID", gid, "Duplicate gdt_id '{0}'.".format(gid), "Use unique G_xx identifiers.")
                seen_gdt.add(gid)

        for sf in self.plan.get("surface_finish", []):
            fid = sf.get("feat_id")
            ra = sf.get("ra_um")
            if isinstance(fid, str) and isinstance(ra, (int, float)):
                self.roughness_by_feat[fid] = float(ra)

    def _check_references(self) -> None:
        if not self.features_by_id:
            self.add_error(
                "NO_CONTEXT_LOADED", "ROOT",
                "part_context.json not provided; context-based red-line, short-datum & MMVS checks skipped.",
                "Pass --context part_context.json for full validation."
            )

        def check_feat(fid: Any, owner_id: str) -> None:
            if self.features_by_id and fid not in self.features_by_id:
                self.add_error(
                    "UNKNOWN_FEAT_ID", owner_id,
                    "Referenced feat_id '{0}' not found in part_context.json.".format(fid),
                    "Use an exact feat_id from NX extraction."
                )

        def check_view(vid: Any, owner_id: str) -> None:
            if vid not in self.views_by_id:
                self.add_error(
                    "UNKNOWN_VIEW_ID", owner_id,
                    "Referenced view_id '{0}' not declared in views[].".format(vid),
                    "Assign a valid view_id."
                )

        for datum in self.plan.get("datums", []):
            tag = "DATUM_{0}".format(datum.get("datum_label"))
            check_feat(datum.get("feat_id"), tag)
            check_view(datum.get("view_id"), tag)
            if datum.get("opposed_feat_id"):
                check_feat(datum["opposed_feat_id"], tag)
        for dim in self.plan.get("dimensions", []):
            did = str(dim.get("dim_id"))
            check_feat(dim.get("feat_id"), did)
            check_view(dim.get("view_id"), did)
            for key in ("reference_feat_id", "origin_feat_id"):
                if dim.get(key):
                    check_feat(dim[key], did)
        for gdt in self.plan.get("gdt_frames", []):
            gid = str(gdt.get("gdt_id"))
            check_feat(gdt.get("feat_id"), gid)
            check_view(gdt.get("view_id"), gid)
        sf_ids = set()
        for sf in self.plan.get("surface_finish", []):
            if sf.get("sf_id") and sf["sf_id"] in sf_ids:
                self.add_error("DUPLICATE_SF_ID", sf["sf_id"], "Duplicate surface finish ID.", "Use a unique ID.")
            sf_ids.add(sf.get("sf_id"))
            check_feat(sf.get("feat_id"), "SURFACE_FINISH")
            if sf.get("view_id"):
                check_view(sf["view_id"], sf.get("sf_id", sf["feat_id"]))

    def _check_drawing_dependencies(self):
        if self.context["part_name"] != self.plan["part_name"]:
            self.add_error("PART_MISMATCH", "ROOT", "Plan and context name different parts.", "Use the same source revision.")
        if self.context.get("is_assembly_drawing"):
            occurrences = {}
            for feature in self.context["features"]:
                for source in feature.get("source_faces", []):
                    if source.get("occurrence_path"):
                        entries = occurrences.setdefault(os.path.normcase(source["part_path"]),{})
                        path = source["occurrence_path"]
                        entries[path] = entries.get(path,True) and bool(source.get("occurrence_instance_key"))
            for paths in occurrences.values():
                if len(paths) > 1 and not all(paths.values()):
                    self.add_error("EXTRACT_OCCURRENCE_IDENTITY", "ASSEMBLY", "Repeated components require persisted instance identities.", "Re-extract the assembly with the updated NXDraw skill.")
        from nx_sheets import page_views
        try:
            pages = page_views(self.plan)
        except ValueError as exc:
            self.add_error("INVALID_SHEET_ASSIGNMENT", "SHEETS", str(exc), "Correct the sheet and parent references.")
            pages = []
        if len(pages) > 1 and any(not item.get("view_id") for item in self.plan["surface_finish"]):
            self.add_error("MISSING_FINISH_VIEW", "SHEETS", "Multiple sheets require an explicit view for every surface finish.", "Choose the owning view.")
        parents = {}
        for vid, view in self.views_by_id.items():
            parent = view.get("parent_view_id")
            kind = view["type"]
            if kind in ("Section", "HalfSection", "SteppedSection", "RevolvedSection", "Detail") or parent:
                if parent not in self.views_by_id:
                    self.add_error("MISSING_PARENT_VIEW", vid, "No valid parent for this view.", "Choose an existing view.")
                else:
                    parents[vid] = parent
            if not any(view["projection_direction"]):
                self.add_error("ZERO_VIEW_DIRECTION", vid, "Projection vector has zero length.", "Supply a direction.")
            if kind in ("Section", "HalfSection", "SteppedSection", "RevolvedSection"):
                sec_fids = list(view.get("section_through_feat_ids") or [])
                if not sec_fids and view.get("section_through_feat_id"):
                    sec_fids = [view.get("section_through_feat_id")]
                if not sec_fids or any(sf not in self.features_by_id for sf in sec_fids):
                    self.add_error("MISSING_VIEW_FEATURE", vid, "Missing geometric target: section_through_feat_id(s)", "Choose extracted feature(s).")
            if kind == "Detail" and view.get("detail_center_feat_id") not in self.features_by_id:
                self.add_error("MISSING_VIEW_FEATURE", vid, "Missing geometric target: detail_center_feat_id", "Choose an extracted feature.")
            if kind == "Detail" and (not view.get("detail_radius_mm") or not view.get("local_scale")):
                self.add_error("INCOMPLETE_DETAIL", vid, "Detail needs a radius in model mm and a local scale.", "Specify the detail extent and scale.")
        for vid in parents:
            node, seen = vid, set()
            while node in parents and node not in seen:
                seen.add(node)
                node = parents[node]
            if node in seen:
                self.add_error("CYCLIC_VIEW_PARENT", vid, "View ancestry contains a cycle.", "Break the parent cycle.")
        layout = self.plan.get("sheet_layout")
        if layout is not None:
            placements = layout.get("view_placements", {})
            if set(placements) != set(self.views_by_id):
                self.add_error("INCOMPLETE_LAYOUT", "SHEET", "Layout view IDs differ from plan.", "Run layout again.")
            sheet = self.profile["sheet_a3_mm"]
            occupied = {}
            first_sheet_id = pages[0][0] if pages else None
            tb_rect = Rect2D(**sheet["title_block_obstacle"])
            notes_rect = Rect2D(**sheet["general_notes_zone"])
            for vid, entry in placements.items():
                if len(pages) > 1 and isinstance(entry, dict) and entry.get("sheet_id") != self.views_by_id.get(vid, {}).get("sheet_id"):
                    self.add_error("WRONG_SHEET_PLACEMENT", vid, "Layout and plan assign different sheets.", "Recompute multi-sheet layout.")
                center = entry.get("center_mm") if isinstance(entry, dict) else None
                if not isinstance(center, list) or len(center) != 2 or not all(type(x) in (int, float) and math.isfinite(x) for x in center) or not (sheet["margin_left"] <= center[0] <= sheet["width"] - sheet["margin_right"] and sheet["margin_bottom"] <= center[1] <= sheet["height"] - sheet["margin_top"]):
                    self.add_error("INVALID_VIEW_PLACEMENT", vid, "View center must lie inside the printable area.", "Run layout again.")
                    continue
                rectangles = []
                for key in ("view_bbox_mm", "outer_zone_mm"):
                    coords = entry.get(key)
                    if not isinstance(coords, dict) or any(type(coords.get(v)) not in (int, float) or not math.isfinite(coords[v])
                            for v in ("xmin","ymin","xmax","ymax")):
                        break
                    rect = Rect2D(coords["xmin"], coords["ymin"], coords["xmax"], coords["ymax"])
                    if rect.width <= 0 or rect.height <= 0:
                        break
                    rectangles.append(rect)
                if len(rectangles) != 2:
                    self.add_error("INVALID_LAYOUT_BOUNDS", vid, "Missing or inverted view/annotation bounding box.", "Run layout again.")
                    continue
                geom, outer = rectangles
                sid = self.views_by_id.get(vid, {}).get("sheet_id")
                sheet_obstacles = [tb_rect, notes_rect] if (not pages or sid == first_sheet_id) else [tb_rect]
                others = occupied.setdefault(sid, [])
                if (max(abs(a-b) for a,b in zip(center, geom.center)) > 0.02 or
                        geom.xmin < outer.xmin or geom.xmax > outer.xmax or geom.ymin < outer.ymin or geom.ymax > outer.ymax or
                        outer.xmin < sheet["margin_left"] or outer.ymin < sheet["margin_bottom"] or
                        outer.xmax > sheet["width"] - sheet["margin_right"] or outer.ymax > sheet["height"] - sheet["margin_top"] or
                        any(outer.intersects(r) for r in sheet_obstacles + others)):
                    self.add_error("LAYOUT_COLLISION", vid, "View placement conflicts with its sheet geometry, borders, or reserved space.", "Recompute the sheet layout.")
                others.append(outer)
        target_ids = set()
        target_points = set()
        for dt in self.plan.get("datum_targets", []):
            tid = str(dt.get("target_id", ""))
            if tid in target_ids or not tid.startswith(dt["datum_label"]) or int(tid[1:]) < 1:
                self.add_error("INVALID_DATUM_TARGET_ID", tid, "Datum target ID must uniquely name its datum and a positive index.", "Use A1, A2, or an equivalent identifier.")
            target_ids.add(tid)
            p = dt.get("target_point_mm")
            key = dt["feat_id"], tuple(p) if p else None
            if key in target_points:
                self.add_error("DUPLICATE_DATUM_TARGET_LOCATION", tid, "Two targets use the same feature and model point.", "Specify a distinct target_point_mm for each contact.")
            target_points.add(key)
            size_keys = {"CircularArea": ("diameter_mm",), "RectangularArea": ("width_mm","height_mm")}
            if any(not dt.get(k) for k in size_keys.get(dt["target_type"], ())):
                self.add_error("INCOMPLETE_DATUM_TARGET_SIZE", tid, "Datum target area lacks a positive size.", "Give the actual model size of the contact area.")
            if dt.get("view_id") not in self.views_by_id:
                self.add_error("UNKNOWN_VIEW_REF", tid, "Datum target references unknown view.", "Use an existing view_id.")
            if dt.get("feat_id") not in self.features_by_id:
                self.add_error("UNKNOWN_FEATURE_REF", tid, "Datum target references unknown feature.", "Use an extracted feat_id.")
            if dt.get("datum_label") not in self.datums_by_label:
                self.add_error("UNKNOWN_DATUM_REF", tid, "Datum target references undefined datum.", "Define datum in datums[].")
        seen_notes = set()
        for ln in self.plan.get("local_notes", []):
            nid = str(ln.get("note_id", ""))
            if nid in seen_notes:
                self.add_error("DUPLICATE_NOTE_ID", nid, "Duplicate local_notes note_id.", "Assign unique N_xx IDs.")
            seen_notes.add(nid)
            if ln.get("view_id") not in self.views_by_id:
                self.add_error("UNKNOWN_VIEW_REF", nid, "Local note references unknown view.", "Use an existing view_id.")
            if ln.get("feat_id") not in self.features_by_id:
                self.add_error("UNKNOWN_FEATURE_REF", nid, "Local note references unknown feature.", "Use an extracted feat_id.")
        parts_list = self.plan.get("parts_list") or {}
        balloons = self.plan.get("balloons", [])
        if (parts_list.get("enabled") or balloons) and self.plan.get("template_kind") != "A3_ASM_58":
            self.add_error("ASSEMBLY_ANNOTATION_ON_PART", "SHEET", "Balloon and parts list objects need the 58 assembly template.", "Choose A3_ASM_58 for the assembly plan.")
        if balloons and not parts_list.get("enabled"):
            self.add_error("BALLOON_WITHOUT_PARTS_LIST", "SHEET", "Balloon numbers must refer to the native parts list.", "Enable parts_list.")
        seen_balloons = set()
        for bl in self.plan.get("balloons", []):
            bno = bl.get("item_no")
            if bno in seen_balloons:
                self.add_error("DUPLICATE_BALLOON_NO", "BALLOON_{0}".format(bno), "Duplicate assembly balloon item_no.", "Assign unique item_no per component.")
            seen_balloons.add(bno)
            if bl.get("view_id") not in self.views_by_id:
                self.add_error("UNKNOWN_VIEW_REF", "BALLOON_{0}".format(bno), "Balloon references unknown view.", "Use an existing view_id.")
        for ref in self.plan["general_tolerance"].get("profile_datums", []):
            if any(label not in self.datums_by_label for label in ref.split("-")):
                self.add_error("UNKNOWN_PROFILE_DATUM", ref, "Unknown general profile datum.", "Define or correct the datum.")

    def _check_feature_coverage(self):
        dims = self.plan["dimensions"]
        for fid, feat in self.features_by_id.items():
            effective = [d for d in dims if d["feat_id"] == fid and not d["is_ted"] and not d["is_reference"]]
            types = {d["dim_type"] for d in effective}
            if feat["type"] == "OverallEnvelope":
                sizes = [d["nominal"] for d in dims if d["feat_id"] == fid and
                         (d["dim_type"] == "OverallEnvelope" or d.get("is_envelope"))]
                # A body of revolution needs its diameter and height. A rectangular
                # envelope needs its three lengths, including independently equal axes.
                expected = [feat.get(key) for key in (("diameter_mm", "depth_mm") if feat.get("diameter_mm") else
                            ("length_mm", "width_mm", "depth_mm"))]
                if (not feat.get("diameter_mm") and expected[0] is not None and expected[1] is not None
                        and abs(expected[0] - expected[1]) <= 1e-3):
                    # Accept one OD only when the model actually has a Z-axis
                    # external cylinder spanning this square XY bounding box.
                    for outer in self.features_by_id.values():
                        axis = outer.get("axis") or []
                        if (outer.get("is_internal") is False and outer.get("type") == "CylindricalFace"
                                and len(axis) == 3 and abs(axis[2]) > .999999
                                and abs((outer.get("diameter_mm") or 0) - expected[0]) <= 1e-3):
                            expected = [expected[0], expected[2]]
                            break
                for value in (v for v in expected if v is not None):
                    found = next((i for i, size in enumerate(sizes) if abs(size-value) < 1e-3), None)
                    if found is None:
                        self.add_error("MISSING_FEATURE_ENVELOPE", fid, "No overall dimension for {} mm extent.".format(value), "Dimension the envelope or mark a closing overall size as reference.")
                    else:
                        sizes.pop(found)
                if not any(v is not None for v in expected) and not sizes:
                    self.add_error("MISSING_FEATURE_ENVELOPE", fid, "Envelope has no dimension.", "Dimension the overall envelope.")
                continue
            if feat["type"] not in CYLINDRICAL_GEOM_TYPES or feat.get("machining_priority") not in ("A_Critical_Fit", "B_Primary_Datum", "C_Clearance_Assembly"):
                continue
            if (self.context.get("is_assembly_drawing") and feat.get("coordinate_space") == "assembly"
                    and not any(m.get("source") in ("AssemblyConstraint","GeometricProximity")
                                for m in feat.get("mating_constraints", []))):
                # A component's own machining callouts belong on its part drawing.
                # Actual assembly constraints and mating interfaces remain subject to the coverage gate.
                continue
            native = feat.get("native_hole") or {}
            if feat["type"] == "CylindricalFace" and (feat.get("cylindrical_span_deg") or 360.0) < 359.99 and not native:
                if not any(g["feat_id"] == fid and g["symbol"] in PROFILE_SYMBOLS for g in self.plan["gdt_frames"]):
                    self.add_error("MISSING_FUNCTIONAL_PROFILE", fid, "Functional partial cylinder needs a profile control.",
                                   "Control the actual trimmed surface with a related profile frame.")
                continue
            if not types.intersection(("Diameter", "Thread")):
                self.add_error("MISSING_FUNCTIONAL_DIAMETER", fid, "Functional cylindrical feature is unsized.", "Specify its diameter or thread.")
            if (feat.get("counterbore_depth_mm") or (feat.get("is_through") is not True and feat.get("depth_mm"))) and "Depth" not in types:
                callout = any(d["dim_type"] == "Thread" or (d["dim_type"] == "Diameter" and d.get("use_hole_callout"))
                              for d in effective)
                through = native.get("through") is True and feat.get("is_through") is not False
                pilot_extent = through or (native.get("depth") or 0.0) > 0.0
                counterbore_depth = feat.get("counterbore_depth_mm")
                matches_counterbore = (not counterbore_depth or
                                       abs((native.get("counterbore_depth") or 0.0) - counterbore_depth) <= 1.0e-4)
                if not (callout and native.get("feature_journal_id") and pilot_extent and matches_counterbore):
                    self.add_error("MISSING_FUNCTIONAL_DEPTH", fid, "Blind, stepped, or unverified hole lacks depth.",
                                   "Dimension its depth or use a native Hole Package callout with a verified extent.")

    def _is_short_cylindrical_datum(self, feat: Optional[Dict[str, Any]]) -> bool:
        if not feat:
            return False
        d = feat.get("diameter_mm")
        depth = feat.get("depth_mm")
        if isinstance(d, (int, float)) and isinstance(depth, (int, float)) and float(d) > 0:
            return (float(depth) / float(d)) < MIN_SHORT_DATUM_LD_RATIO
        return False

    def _check_datums(self) -> None:
        if "A" not in self.datums_by_label:
            self.add_error(
                "MISSING_PRIMARY_DATUM_A", "DATUMS",
                "Primary Datum A is missing.",
                "Select primary assembly mating face or long main axis as Datum A."
            )
        for label, datum in self.datums_by_label.items():
            did = "DATUM_{0}".format(label)
            attach = datum_attach(datum)
            fid = datum.get("feat_id", "")
            feat = self.features_by_id.get(fid)
            if attach not in DATUM_ATTACH:
                self.add_error(
                    "INVALID_DATUM_ATTACH_TARGET", did,
                    "Invalid attach_target '{0}'.".format(attach),
                    "Use SURFACE_EDGE, EXT_LINE_OFFSET or DIM_LINE_ALIGNED."
                )
                continue
            if feat:
                has_mating = bool(feat.get("mating_constraints", []))
                is_priority_b = feat.get("machining_priority") in ("A_Critical_Fit", "B_Primary_Datum")
                if not has_mating and not is_priority_b:
                    self.add_error(
                        "DATUM_WITHOUT_MATING", did,
                        "Datum {0} ({1}) has no mating_constraints or primary datum role.".format(label, fid),
                        "ISO 5459 requires datums from functional mating or primary machining features."
                    )
                opposing = self.features_by_id.get(datum.get("opposed_feat_id"))
                geometry = datum_geometry(feat, opposing)
                if geometry == "surface" and attach == "DIM_LINE_ALIGNED":
                    self.add_error(
                        "PLANAR_DATUM_WRONG_ATTACH", did,
                        "A single surface cannot establish a median plane or axis at a size arrow.",
                        "Use SURFACE_EDGE or EXT_LINE_OFFSET."
                    )
                elif geometry in ("axis", "median_plane") and attach != "DIM_LINE_ALIGNED":
                    self.add_error(
                        "AXIS_DATUM_WRONG_ATTACH", did,
                        "A derived datum must align with its size dimension arrow.",
                        "Use DIM_LINE_ALIGNED."
                    )
                elif geometry is None:
                    self.add_error("UNPROVEN_DATUM_GEOMETRY", did, "Cannot identify a single surface, cylinder axis or opposed plane pair.",
                                   "Provide an extracted feature or the two opposed planar faces.")
                elif attach != "SURFACE_EDGE":
                    choices = list(datum_dimension_candidates(datum, self.plan["dimensions"], geometry))
                    if len(choices) != 1:
                        self.add_error("AMBIGUOUS_DATUM_DIMENSION", did, "Expected one compatible native dimension in the datum view.",
                                       "Give dimension_id and use a supporting dimension in the same view.")
                if label == "A" and geometry == "axis" and self._is_short_cylindrical_datum(feat):
                    self.add_error(
                        "SHORT_AXIS_AS_PRIMARY_DATUM", did,
                        "Short cylinder {0} (L/D < {1}) must not be Primary Datum A.".format(fid, MIN_SHORT_DATUM_LD_RATIO),
                        "Use the perpendicular mounting plane as Datum A and this short spigot as Secondary Datum B."
                    )

    def _check_dimensions(self) -> None:
        has_envelope_dim = False
        for dim in self.plan.get("dimensions", []):
            did = str(dim.get("dim_id"))
            fid = str(dim.get("feat_id"))
            dtype = dim.get("dim_type")
            modifier = dim.get("modifier")
            size_mods = list(dim.get("size_modifiers") or [])
            is_ted = bool(dim.get("is_ted", False))
            is_ref = bool(dim.get("is_reference", False))
            is_env = bool(dim.get("is_envelope", False)) or dtype == "OverallEnvelope"
            upper = dim.get("upper_tol")
            lower = dim.get("lower_tol")
            iso_fit = dim.get("iso_fit_code")

            if is_env:
                has_envelope_dim = True
            if dtype not in VALID_DIM_TYPES:
                self.add_error("INVALID_DIM_TYPE", did, "Unsupported dim_type '{0}'.".format(dtype), "Use valid schema enum.")
            if modifier not in VALID_DIM_MODIFIERS:
                self.add_error("INVALID_DIM_MODIFIER", did, "Invalid modifier '{0}'.".format(modifier), "Use 'NONE' or 'E'.")
            for sm in size_mods:
                if sm not in VALID_SIZE_MODIFIERS:
                    self.add_error("INVALID_SIZE_MODIFIER", did, "Unsupported ISO 14405 size_modifier '{0}'.".format(sm), "Use valid ISO 14405 modifier.")
            if is_ted and size_mods:
                self.add_error("TED_HAS_SIZE_MODIFIER", did, "TED dimension must not carry ISO 14405 size_modifiers.", "Clear size_modifiers on TED.")
            if "F" in size_mods:
                notes_text = " ".join(self.plan.get("general_notes", []))
                if "ISO 10579" not in notes_text:
                    self.add_warning(
                        "MISSING_ISO_10579_NOTE", did,
                        "Free-state modifier 'F' requires an ISO 10579-NR reference in general_notes.",
                        "Add ISO 10579-NR non-rigid inspection condition to general_notes."
                    )

            if is_ted:
                if is_ref:
                    self.add_error("TED_AND_REFERENCE_CONFLICT", did, "Cannot be both TED and Reference.", "Set is_reference=false.")
                if (upper is not None and upper != 0) or (lower is not None and lower != 0) or (iso_fit is not None and iso_fit != ""):
                    self.add_error("TED_HAS_TOLERANCE", did, "TED dimension must not carry tolerances.", "Clear upper_tol, lower_tol, iso_fit_code.")
            else:
                if upper is not None and lower is not None and float(upper) < float(lower):
                    self.add_error("INVERTED_TOLERANCE", did, "upper_tol < lower_tol.", "Ensure upper_tol >= lower_tol.")

            feat = self.features_by_id.get(fid)
            insert_length = dim.get("thread_insert_length_mm")
            if insert_length is not None:
                native = (feat or {}).get("native_hole") or {}
                thread_depth = native.get("thread_depth") or 0.0
                if (dtype != "Thread" or is_ted or is_ref or not native.get("thread") or
                        not native.get("feature_journal_id") or insert_length > thread_depth + 1e-4):
                    self.add_error("INVALID_THREAD_INSERT_LENGTH", did,
                                   "An insert length needs a verified native thread and sufficient effective thread depth.",
                                   "Check the specified insert length and the Hole Package thread depth.")
            if is_locating(dim, feat or {}, self.features_by_id.get(dim.get("reference_feat_id"))):
                if not is_ted and (upper is not None or lower is not None or iso_fit):
                    self.add_error("NON_FOS_LINEAR_TOLERANCE_FORBIDDEN", did,
                                   "The locating dimension carries a size tolerance or fit.",
                                   "Use a TED and link a Position or Profile control of the located feature.")
                elif not is_ted and not is_ref:
                    self.add_error("LOCATION_REQUIRES_TED", did, "The location would inherit a general size tolerance.",
                                   "Specify the theoretically exact location and its geometric control.")
                elif is_ted:
                    supported = any(g.get("symbol") in ("Position", "ProfileLine", "ProfileSurface")
                                    and g.get("feat_id") == fid and did in g.get("related_ted_dim_ids", [])
                                    for g in self.plan["gdt_frames"])
                    if not supported:
                        self.add_error("LOCATING_TED_WITHOUT_CONTROL", did, "The located feature lacks an explicit geometric control referring to this TED.",
                                       "Add the TED ID to the same feature's Position or Profile frame.")
            if feat and dtype in SIZE_DIM_TYPES and not is_ted and not is_ref:
                roles = get_feature_roles(feat)
                hits = roles.intersection(ENVELOPE_REQUIRED_ROLES)
                has_env_e = (modifier == "E") or ("E" in size_mods)
                if hits and not has_env_e:
                    self.add_error(
                        "REDLINE_MISSING_ENVELOPE_E", did,
                        "Precision feature {0} ({1}) requires Envelope 'E'.".format(fid, ", ".join(sorted(hits))),
                        "Set modifier='E' per ISO 8015 / ISO 14405-1."
                    )

        if not has_envelope_dim:
            self.add_error(
                "MISSING_OVERALL_ENVELOPE_DIMS", "DIMENSIONS",
                "No overall envelope dimensions (total L/W/H or OD/H) marked in dimensions[].",
                "Add overall part envelope dimensions with is_envelope=true (use is_reference=true if closing a chain)."
            )
        self._check_closed_chains()

    def _check_closed_chains(self) -> None:
        """Detect explicit closed non-reference linear dimension chains in the same view/direction."""
        graphs = {}  # type: Dict[Any, Dict[str, List[Any]]]
        for dim in self.plan.get("dimensions", []):
            if dim.get("is_ted", False) or dim.get("is_reference", False):
                continue
            dtype = dim.get("dim_type")
            if dtype not in ("Linear", "Depth", "OverallEnvelope"):
                continue
            src = dim.get("feat_id")
            dst = dim.get("reference_feat_id") or dim.get("origin_feat_id")
            if not src or not dst or src == dst:
                continue
            vid = dim.get("view_id")
            quad = dim.get("quadrant_hint")
            axis_bucket = "H" if quad in ("Top", "Bottom") else ("V" if quad in ("Left", "Right") else dtype)
            key = (vid, axis_bucket)
            adj = graphs.setdefault(key, {})
            did = str(dim.get("dim_id"))
            adj.setdefault(src, []).append((dst, did))
            adj.setdefault(dst, []).append((src, did))
        reported = set()  # type: Set[str]
        for key, adj in graphs.items():
            visited = set()  # type: Set[str]
            for start in adj:
                if start in visited:
                    continue
                parent = {start: (None, None)}
                stack = [start]
                visited.add(start)
                while stack:
                    node = stack.pop()
                    p_node, p_dim = parent[node]
                    for nxt, did in adj.get(node, []):
                        if nxt == p_node and did == p_dim:
                            continue
                        if nxt in visited:
                            cycle_sig = "{0}:{1}".format(key[0], min(node, nxt) + "-" + max(node, nxt))
                            if cycle_sig not in reported:
                                reported.add(cycle_sig)
                                self.add_error(
                                    "CLOSED_DIMENSION_CHAIN", did,
                                    "Closed linear dimension chain detected in {0} involving '{1}'.".format(key[0], did),
                                    "Mark the closing overall or non-critical dimension as is_reference=true or remove redundant tolerance."
                                )
                        else:
                            visited.add(nxt)
                            parent[nxt] = (node, did)
                            stack.append(nxt)
        # Also detect closed axial/envelope chains where non-reference step Linear/Depth dims
        # in the same view & axis bucket (or same quadrant side) sum to a non-reference OverallEnvelope dim.
        env_by_bucket = {}  # type: Dict[Any, List[Dict[str, Any]]]
        steps_by_bucket = {}  # type: Dict[Any, List[Dict[str, Any]]]
        for dim in self.plan.get("dimensions", []):
            if dim.get("is_ted", False) or dim.get("is_reference", False):
                continue
            dtype = dim.get("dim_type")
            nom = dim.get("nominal")
            if not isinstance(nom, (int, float)) or float(nom) <= 0.0:
                continue
            vid = dim.get("view_id")
            quad = dim.get("quadrant_hint")
            axis_bucket = "H" if quad in ("Top", "Bottom") else ("V" if quad in ("Left", "Right") else None)
            if not axis_bucket:
                continue
            keys = [(vid, axis_bucket), (vid, quad)]
            for bkey in keys:
                if dtype == "OverallEnvelope" or dim.get("is_envelope", False):
                    env_by_bucket.setdefault(bkey, []).append(dim)
                elif dtype in ("Linear", "Depth"):
                    steps_by_bucket.setdefault(bkey, []).append(dim)
        for bkey, envs in env_by_bucket.items():
            steps = steps_by_bucket.get(bkey, [])
            if len(steps) < 2:
                continue
            step_sum = sum(float(s["nominal"]) for s in steps)
            for env in envs:
                env_val = float(env["nominal"])
                if abs(step_sum - env_val) <= 1e-3:
                    did = str(env.get("dim_id"))
                    sig = "ENVSUM:{0}:{1}".format(bkey[0], did)
                    if sig not in reported:
                        reported.add(sig)
                        self.add_error(
                            "CLOSED_DIMENSION_CHAIN", did,
                            "Closed axial/envelope chain in {0}: non-reference steps ({1}) sum to overall '{2}' ({3:g} mm).".format(
                                bkey[0], ", ".join(str(s.get("dim_id")) for s in steps), did, env_val
                            ),
                            "Leave one non-critical step undimensioned or mark the closing overall dimension as is_reference=true."
                        )

    def _check_gdt_frames(self) -> None:
        dimensions = self.plan.get("dimensions", [])
        gdt_frames = self.plan.get("gdt_frames", [])
        if len(gdt_frames) > MAX_RECOMMENDED_GDT_FRAMES:
            self.add_warning(
                "EXCESSIVE_GDT_COUNT", "GDT_FRAMES",
                "{0} GD&T frames exceed recommended {1}.".format(len(gdt_frames), MAX_RECOMMENDED_GDT_FRAMES),
                "Leave non-functional features to ISO 22081:2021 general tolerance."
            )
        for gdt in gdt_frames:
            gid = str(gdt.get("gdt_id"))
            fid = str(gdt.get("feat_id"))
            symbol = str(gdt.get("symbol"))
            attach = str(gdt.get("attach_target"))
            diam_zone = bool(gdt.get("diameter_zone", False))
            tol_val = gdt.get("tolerance_value")
            zone_mod = str(gdt.get("zone_modifier", "NONE"))
            rpr = bool(gdt.get("reciprocity_modifier", False))
            combined_zone = bool(gdt.get("combined_zone", False))
            separate_zone = bool(gdt.get("separate_zone", False))
            proj_h = gdt.get("projected_zone_height_mm")
            uz_offset = gdt.get("unequal_zone_offset_mm")
            all_around = bool(gdt.get("all_around", False))
            free_state = bool(gdt.get("free_state", False))
            datum_refs = gdt.get("datums", [])
            secondary = gdt.get("secondary_frame")

            feat = self.features_by_id.get(fid)
            roles = get_feature_roles(feat) if feat else set()
            gtype = str(feat.get("type", "")) if feat else ""

            if symbol not in VALID_GDT_SYMBOLS:
                self.add_error("INVALID_GDT_SYMBOL", gid, "Unsupported symbol '{0}'.".format(symbol), "Use valid ISO 1101 symbol.")
                continue
            if attach not in VALID_ATTACH_TARGETS:
                self.add_error("INVALID_GDT_ATTACH_TARGET", gid, "Invalid attach_target '{0}'.".format(attach), "Use schema enum.")
            if zone_mod not in VALID_ZONE_MODIFIERS:
                self.add_error("INVALID_ZONE_MODIFIER", gid, "Invalid zone_modifier '{0}'.".format(zone_mod), "Use 'NONE', 'M', or 'L'.")
            if proj_h is not None and (not isinstance(proj_h, (int, float)) or float(proj_h) <= 0):
                self.add_error("INVALID_PROJECTED_ZONE", gid, "projected_zone_height_mm must be > 0.", "Set positive height or null.")
            if combined_zone and separate_zone:
                self.add_error("CZ_AND_SZ_CONFLICT", gid, "combined_zone (CZ) and separate_zone (SZ) cannot both be true.", "Choose either CZ or SZ.")
            if uz_offset is not None and symbol not in PROFILE_SYMBOLS:
                self.add_error("UZ_PROFILE_ONLY", gid, "unequal_zone_offset_mm (UZ) is only valid for ProfileLine/ProfileSurface.", "Clear unequal_zone_offset_mm or use Profile.")
            if all_around and symbol not in PROFILE_SYMBOLS:
                self.add_error("ALL_AROUND_PROFILE_ONLY", gid, "all_around is only valid for ProfileLine/ProfileSurface.", "Set all_around=false.")
            if rpr:
                if zone_mod not in ("M", "L"):
                    self.add_error("RPR_REQUIRES_M_OR_L", gid, "Reciprocity modifier (R) requires zone_modifier 'M' or 'L'.", "Set zone_modifier='M'/'L' or reciprocity_modifier=false.")
                elif isinstance(tol_val, (int, float)) and float(tol_val) == 0.0:
                    self.add_error("RPR_REDUNDANT_WITH_ZERO_TOL", gid, "0M/0L already merges the entire zone into size; reciprocity (R) is redundant.", "Set reciprocity_modifier=false when tolerance_value=0.")
            if free_state:
                notes_text = " ".join(self.plan.get("general_notes", []))
                if "ISO 10579" not in notes_text:
                    self.add_warning(
                        "MISSING_ISO_10579_NOTE", gid,
                        "Free-state modifier (F) requires an ISO 10579-NR note in general_notes.",
                        "Add ISO 10579-NR non-rigid condition to general_notes."
                    )

            view_type = self.views_by_id.get(gdt.get("view_id"), {}).get("type")
            attach, parents = frame_attachment(gdt, feat or {}, dimensions, view_type)
            if (attach != "SURFACE_OR_EDGE" or gdt.get("dimension_id")) and len(parents) != 1:
                self.add_error("INVALID_GDT_DIMENSION_TARGET", gid, "Expected one compatible size in the same view.",
                               "Select the matching size with dimension_id. A cylindrical surface extension requires a sectional diameter.")
            self._check_diameter_zone(gid, symbol, diam_zone, gtype, attach)
            self._check_attach_syntax(gid, fid, symbol, attach, zone_mod, gtype)
            self._check_gdt_datum_refs(gid, fid, symbol, zone_mod, datum_refs, feat=feat, combined_zone=combined_zone)
            self._check_iso5458_combined_zone(gid, fid, symbol, combined_zone, feat, datum_refs, separate_zone=separate_zone)
            self._check_redlines(gid, fid, tol_val, zone_mod, roles)
            if isinstance(tol_val, (int, float)):
                self._check_form_vs_size(gid, fid, symbol, float(tol_val), attach, free_state, dimensions)
                self._check_zero_m_and_mmvs(gid, fid, float(tol_val), zone_mod, feat, roles, dimensions, gdt)
                self._check_lmr_and_lmvs(gid, fid, float(tol_val), zone_mod, feat, roles, dimensions, gdt)
            if symbol in TED_REQUIRED_SYMBOLS:
                self._check_ted_completeness(gid, fid, feat, gdt, dimensions)
            if isinstance(secondary, dict):
                self._check_secondary_frame(gid, fid, gdt, secondary, feat, roles, gtype, attach, dimensions)

    def _check_diameter_zone(self, gid: str, symbol: str, diam_zone: bool, gtype: str, attach: str) -> None:
        if symbol in NO_DIAMETER_ZONE_SYMBOLS and diam_zone:
            self.add_error(
                "INVALID_DIAMETER_ZONE", gid,
                "Symbol '{0}' must have diameter_zone=false.".format(symbol),
                "Set diameter_zone=false."
            )
        if symbol in DIAMETER_ZONE_REQUIRED_FOR_CYLINDER and gtype in CYLINDRICAL_GEOM_TYPES and attach == "DIMENSION_LINE" and not diam_zone:
            self.add_error(
                "MISSING_DIAMETER_ZONE", gid,
                "Cylindrical '{0}' control requires diameter_zone=true (∅).".format(symbol),
                "Set diameter_zone=true."
            )
        if gtype in NON_CYLINDRICAL_FOS_TYPES and diam_zone:
            self.add_error(
                "NON_CYLINDRICAL_DIAMETER_ZONE", gid,
                "Non-cylindrical feature ({0}) must not use diameter_zone=true (∅).".format(gtype),
                "Set diameter_zone=false for parallel-plane tolerance zone."
            )

    def _check_attach_syntax(self, gid: str, fid: str, symbol: str, attach: str, zone_mod: str, gtype: str) -> None:
        if symbol in SURFACE_ONLY_SYMBOLS:
            if attach == "DIMENSION_LINE":
                self.add_error("SURFACE_SYMBOL_WRONG_ATTACH", gid, "'{0}' controls a surface.".format(symbol),
                               "Use SURFACE_OR_EDGE or the matching cylindrical extension with EXT_LINE_OFFSET.")
            if zone_mod != "NONE":
                self.add_error("SURFACE_SYMBOL_FORBIDS_M", gid, "'{0}' forbids modifier '{1}'.".format(symbol, zone_mod), "Set zone_modifier='NONE'.")
        if attach == "EXT_LINE_OFFSET" and symbol not in CYLINDRICAL_SURFACE_CONTROLS:
            self.add_error("INVALID_GDT_EXTENSION_SYMBOL", gid, "This control cannot attach to a cylindrical surface extension.",
                           "Use the association that represents the controlled element.")
        if attach in ("SURFACE_OR_EDGE", "EXT_LINE_OFFSET") and zone_mod in ("M", "L"):
            self.add_error("ATTACH_SURFACE_FORBIDS_M", gid, "'{0}' cannot carry '{1}'.".format(attach, zone_mod),
                           "Use 'DIMENSION_LINE' for FOS axial control.")
        if zone_mod in ("M", "L"):
            if attach != "DIMENSION_LINE":
                self.add_error("MODIFIER_REQUIRES_DIMENSION_LINE", gid, "Modifier '{0}' requires 'DIMENSION_LINE'.".format(zone_mod), "Set attach_target='DIMENSION_LINE'.")
            if gtype in NON_FOS_GEOM_TYPES:
                self.add_error("NON_FOS_FORBIDS_M", gid, "Non-FOS feature {0} ({1}) forbids '{2}'.".format(fid, gtype, zone_mod), "Set zone_modifier='NONE'.")

    def _check_gdt_datum_refs(
        self, gid: str, fid: str, symbol: str, zone_mod: str,
        datum_refs: List[Dict[str, Any]], feat: Optional[Dict[str, Any]] = None,
        combined_zone: bool = False
    ) -> None:
        owned_labels = set([d.get("datum_label") for d in self.datums_by_feat.get(fid, [])])
        if "A" in owned_labels:
            if symbol not in FORM_SYMBOLS or len(datum_refs) > 0:
                self.add_error("DATUM_A_MUST_BE_FORM_ONLY", gid, "Primary Datum A only allows form tolerances.", "Use Flatness/Cylindricity with empty datums[].")
            if zone_mod != "NONE":
                self.add_error("DATUM_A_FORBIDS_M", gid, "Datum A self-control forbids modifier.", "Set zone_modifier='NONE'.")
        is_pattern_only_position = (
            symbol == "Position" and not datum_refs and combined_zone
            and feat is not None and isinstance(feat.get("count"), int) and feat.get("count", 0) >= 2
        )
        if symbol in ("Perpendicularity", "Parallelism", "Angularity", "Position", "Concentricity", "Symmetry", "Runout", "TotalRunout") and not datum_refs and not is_pattern_only_position:
            self.add_error("DATUM_REQUIRED", gid, symbol + " requires a datum in this drafting profile.", "Supply the functional datum system.")
        if symbol in FORM_SYMBOLS and len(datum_refs) > 0:
            self.add_error("FORM_TOLERANCE_WITH_DATUMS", gid, "Form tolerance must not reference datums.", "Clear datums[].")

        # Short-axis datum cannot be sole primary datum in a frame
        if len(datum_refs) >= 1:
            first_lbl = str(datum_refs[0].get("label", ""))
            if "-" not in first_lbl:
                first_datum = self.datums_by_label.get(first_lbl)
                if first_datum:
                    first_feat = self.features_by_id.get(first_datum.get("feat_id", ""))
                    if self._is_short_cylindrical_datum(first_feat):
                        self.add_error(
                            "SHORT_AXIS_SOLE_PRIMARY_REF", gid,
                            "Short cylindrical datum '{0}' (L/D < {1}) cannot be primary datum in {2}.".format(
                                first_lbl, MIN_SHORT_DATUM_LD_RATIO, symbol
                            ),
                            "Precede it with the primary planar datum, e.g. | A | {0} |.".format(first_lbl)
                        )

        for ref in datum_refs:
            ref_mod = str(ref.get("modifier", "NONE"))
            labels = str(ref.get("label", "")).split("-")
            member_mods = ref.get("member_modifiers")
            if member_mods is not None:
                if len(member_mods) != len(labels):
                    self.add_error(
                        "INVALID_MEMBER_MODIFIERS", gid,
                        "Datum '{0}' member_modifiers length ({1}) != member count ({2}).".format(
                            ref.get("label"), len(member_mods), len(labels)
                        ),
                        "Match member_modifiers count to each letter in the compound datum."
                    )
                    effective_mods = [ref_mod] * len(labels)
                else:
                    effective_mods = [str(m) for m in member_mods]
            else:
                effective_mods = [ref_mod] * len(labels)
            for lbl, eff_mod in zip(labels, effective_mods):
                if lbl in owned_labels:
                    self.add_error("DATUM_SELF_REFERENCE", gid, "Feature {0} references its own datum '{1}'.".format(fid, lbl), "Remove self-reference.")
                datum_obj = self.datums_by_label.get(lbl)
                if not datum_obj:
                    self.add_error("UNKNOWN_DATUM_REF", gid, "Undefined datum '{0}'.".format(lbl), "Define datum in datums[].")
                    continue
                if eff_mod in ("M", "L"):
                    d_attach = datum_attach(datum_obj)
                    dfeat = self.features_by_id.get(datum_obj.get("feat_id", ""))
                    d_opposing = self.features_by_id.get(datum_obj.get("opposed_feat_id"))
                    d_geom = datum_geometry(dfeat, d_opposing) if dfeat else None
                    if d_attach in ("SURFACE_EDGE", "EXT_LINE_OFFSET") or d_geom == "surface":
                        self.add_error("PLANAR_DATUM_REF_FORBIDS_M", gid, "Planar datum '{0}' forbids '{1}'.".format(lbl, eff_mod), "Set datum modifier='NONE'.")
                    if dfeat and get_feature_roles(dfeat).intersection(REDLINE_NO_M_ROLES):
                        self.add_error("REDLINE_DATUM_REF_FORBIDS_M", gid, "Red-line datum '{0}' forbids datum shift.".format(lbl), "Set datum modifier='NONE'.")

    def _check_iso5458_combined_zone(
        self, gid: str, fid: str, symbol: str, combined_zone: bool,
        feat: Optional[Dict[str, Any]], datum_refs: List[Dict[str, Any]],
        separate_zone: bool = False
    ) -> None:
        if symbol not in ("Position", "ProfileSurface") or not feat:
            return
        count = feat.get("count")
        if not isinstance(count, int) or count < 2:
            return
        # Collect constrained DOFs from referenced datums
        constrained_dofs = set()  # type: Set[str]
        for ref in datum_refs:
            for lbl in str(ref.get("label", "")).split("-"):
                d_obj = self.datums_by_label.get(lbl)
                if d_obj:
                    for dof in d_obj.get("dof_constrained", []):
                        constrained_dofs.add(str(dof))
        # Under ISO 5458:2017, a multi-feature Position pattern with partial datum lock (<6 DOF,
        # e.g. 5/6 DOF |A|B|) requires CZ; SZ cannot bypass CZ because separate zones decouple
        # the unlocked DOF between holes in the pattern. SZ opt-out is only allowed for
        # ProfileSurface patches or fully constrained (6/6 DOF) datum systems.
        if len(constrained_dofs) < 6 and not combined_zone:
            if separate_zone and symbol == "ProfileSurface":
                return
            self.add_error(
                "ISO_5458_MISSING_CZ", gid,
                "Multi-feature group {0} ({1}x, {2}) with partial datum lock ({3}/6 DOF) requires 'CZ' per ISO 5458/1101{4}.".format(
                    fid, count, symbol, len(constrained_dofs),
                    " ('SZ' cannot bypass 'CZ' on an under-constrained Position pattern)" if separate_zone else ""
                ),
                "Set combined_zone=true (CZ) and separate_zone=false, or add a tertiary clocking datum C locking the remaining DOF."
            )

    def _check_form_vs_size(
        self, gid: str, fid: str, symbol: str, tol_val: float,
        attach: str, free_state: bool, dimensions: List[Dict[str, Any]]
    ) -> None:
        if symbol not in FORM_SYMBOLS or free_state or attach == "DIMENSION_LINE":
            return
        size_dims = find_size_dimensions(fid, dimensions)
        if not size_dims:
            return
        dim = size_dims[0]
        upper, lower = dim.get("upper_tol"), dim.get("lower_tol")
        if upper is None or lower is None:
            return
        band = float(upper) - float(lower)
        if band <= 0:
            return
        if symbol in ("Circularity", "Cylindricity"):
            if tol_val >= band / 2.0 - 1e-9:
                self.add_error(
                    "FORM_EXCEEDS_SIZE_TOL", gid,
                    "{0} ({1:.4f} mm radial) must be strictly less than half the size tolerance band ({2:.4f} mm).".format(
                        symbol, tol_val, band / 2.0
                    ),
                    "Tighten radial form tolerance below size_band / 2 (unless non-rigid free-state F)."
                )
        elif tol_val >= band - 1e-9:
            self.add_error(
                "FORM_EXCEEDS_SIZE_TOL", gid,
                "{0} ({1:.4f} mm) must be strictly less than the size tolerance band ({2:.4f} mm).".format(
                    symbol, tol_val, band
                ),
                "Tighten form tolerance below size tolerance band (unless non-rigid free-state F)."
            )

    def _check_lmr_and_lmvs(
        self, gid: str, fid: str, tol_val: float, zone_mod: str,
        feat: Optional[Dict[str, Any]], roles: Set[str],
        dimensions: List[Dict[str, Any]], gdt: Dict[str, Any]
    ) -> None:
        if zone_mod != "L":
            return
        if tol_val == 0.0 and roles.intersection(THREADED_ROLES):
            self.add_error("THREADED_HOLE_FORBIDS_ZERO_L", gid, "Threaded hole {0} forbids 0L.".format(fid), "Use non-zero Position or M.")
        size_dims = find_size_dimensions(fid, dimensions)
        if not size_dims:
            self.add_error("LMR_MISSING_SIZE_DIM", gid, "LMR feature {0} lacks size dimension.".format(fid), "Add Diameter/Width dimension.")
            return
        dim = size_dims[0]
        did = str(dim.get("dim_id"))
        has_env_e = (dim.get("modifier", "NONE") == "E") or ("E" in (dim.get("size_modifiers") or []))
        if has_env_e:
            self.add_error(
                "LMR_REDUNDANT_ENVELOPE_E", did,
                "ISO 2692 LMR (L) feature should not stack Envelope 'E' (over-constrains wall-thickness benefit).",
                "Set modifier='NONE' on LMR-controlled feature."
            )
        upper, lower, nominal = dim.get("upper_tol"), dim.get("lower_tol"), dim.get("nominal")
        if upper is None or lower is None or not isinstance(nominal, (int, float)):
            self.add_error("LMR_MISSING_NUMERIC_TOL", did, "LMR dimension requires numeric nominal/upper_tol/lower_tol.", "Specify explicit numeric limits.")
            return
        nom_f = float(nominal)
        external = is_external_feature(feat, roles)
        if not external:
            lmc = nom_f + float(upper)
            lmvs = lmc + float(tol_val)
            if feat is not None and gdt.get("symbol") == "Position" and gdt.get("diameter_zone"):
                evidence = feat.get("wall_evidence") or {}
                edge = feat.get("min_edge_distance_mm")
                if evidence.get("status") == "measured" and type(edge) in (int, float) and math.isfinite(edge):
                    wall = float(edge) - lmvs / 2.0
                    if wall < MIN_WALL_ERROR_MM - 1e-9:
                        self.add_error("LMR_WALL_THICKNESS_VIOLATION", did, "LMR worst wall from LMVB ({:.3f}) is {:.3f} mm.".format(lmvs, wall), "Reduce hole LMC or LMR tolerance.")
                    elif wall < MIN_WALL_WARN_MM - 1e-9:
                        self.add_warning("LMR_WALL_THICKNESS_MARGINAL", did, "LMR worst wall from LMVB ({:.3f}) is {:.3f} mm.".format(lmvs, wall), "Verify required wall strength.")
        else:
            lmc = nom_f + float(lower)
            lmvs = lmc - float(tol_val)
            if lmvs <= 0.0:
                self.add_error("LMVS_NON_POSITIVE", gid, "External LMVS {:.3f} mm <= 0.".format(lmvs), "Tighten LMR tolerance or increase external LMC.")

    def _check_secondary_frame(
        self, gid: str, fid: str, primary: Dict[str, Any], secondary: Dict[str, Any],
        feat: Optional[Dict[str, Any]], roles: Set[str], gtype: str, attach: str,
        dimensions: List[Dict[str, Any]]
    ) -> None:
        sgid = gid + "#2"
        s_sym = str(secondary.get("symbol", ""))
        s_tol = secondary.get("tolerance_value")
        p_tol = primary.get("tolerance_value")
        s_mod = str(secondary.get("zone_modifier", "NONE"))
        s_cz = bool(secondary.get("combined_zone", False))
        s_sz = bool(secondary.get("separate_zone", False))
        s_rpr = bool(secondary.get("reciprocity_modifier", False))
        s_uz = secondary.get("unequal_zone_offset_mm")
        s_datums = secondary.get("datums", [])
        if isinstance(s_tol, (int, float)) and isinstance(p_tol, (int, float)) and float(s_tol) >= float(p_tol) - 1e-9:
            self.add_error(
                "SECONDARY_TOL_NOT_TIGHTER", sgid,
                "Secondary frame tolerance ({0}) must be strictly tighter than primary ({1}).".format(s_tol, p_tol),
                "Tighten secondary_frame.tolerance_value below the upper tier."
            )
        if s_cz and s_sz:
            self.add_error("CZ_AND_SZ_CONFLICT", sgid, "Secondary frame cannot set both CZ and SZ.", "Choose CZ or SZ.")
        if s_uz is not None and s_sym not in PROFILE_SYMBOLS:
            self.add_error("UZ_PROFILE_ONLY", sgid, "Secondary frame UZ is only valid for Profile.", "Clear unequal_zone_offset_mm.")
        if s_rpr and (s_mod not in ("M", "L") or (isinstance(s_tol, (int, float)) and float(s_tol) == 0.0)):
            self.add_error("RPR_INVALID_ON_SECONDARY", sgid, "Secondary reciprocity (R) requires non-zero M or L.", "Fix secondary zone_modifier or clear reciprocity_modifier.")
        self._check_diameter_zone(sgid, s_sym, bool(secondary.get("diameter_zone", False)), gtype, attach)
        self._check_attach_syntax(sgid, fid, s_sym, attach, s_mod, gtype)
        self._check_gdt_datum_refs(sgid, fid, s_sym, s_mod, s_datums, feat=feat, combined_zone=s_cz)
        self._check_iso5458_combined_zone(sgid, fid, s_sym, s_cz, feat, s_datums, separate_zone=s_sz)
        self._check_redlines(sgid, fid, s_tol, s_mod, roles)
        if isinstance(s_tol, (int, float)):
            sec_gdt = dict(secondary)
            sec_gdt.setdefault("mmvs_check", primary.get("mmvs_check"))
            self._check_zero_m_and_mmvs(sgid, fid, float(s_tol), s_mod, feat, roles, dimensions, sec_gdt)
            self._check_lmr_and_lmvs(sgid, fid, float(s_tol), s_mod, feat, roles, dimensions, sec_gdt)

    def _check_redlines(self, gid: str, fid: str, tol_val: Any, zone_mod: str, roles: Set[str]) -> None:
        red_hits = roles.intersection(REDLINE_NO_M_ROLES)
        if red_hits and (zone_mod in ("M", "L") or tol_val == 0):
            self.add_error(
                "REDLINE_FORBIDS_M_OR_ZERO_M", gid,
                "Red-line feature {0} ({1}) strictly forbids 0M/M.".format(fid, ", ".join(sorted(red_hits))),
                "Use ISO 286 fit + E and independent GD&T (zone_modifier='NONE', tolerance_value > 0)."
            )
        if tol_val == 0 and zone_mod == "NONE":
            self.add_error("ZERO_TOL_WITHOUT_M", gid, "tolerance_value=0 without M/L is unmanufacturable.", "Set zone_modifier='M' or positive tolerance.")

    def _check_zero_m_and_mmvs(
        self, gid: str, fid: str, tol_val: float, zone_mod: str,
        feat: Optional[Dict[str, Any]], roles: Set[str],
        dimensions: List[Dict[str, Any]], gdt: Dict[str, Any]
    ) -> None:
        if zone_mod != "M":
            return
        is_zero_m = (tol_val == 0.0)
        if not gdt.get("mmvs_check"):
            self.add_warning("MISSING_MMVS_EXPLANATION", gid, "Missing mmvs_check rationale.", "Document MMVS & wall-thickness math.")
        if is_zero_m and roles.intersection(THREADED_ROLES):
            self.add_error("THREADED_HOLE_FORBIDS_ZERO_M", gid, "Threaded hole {0} forbids 0M.".format(fid), "Use non-zero Position + M (+ optional P).")
        size_dims = find_size_dimensions(fid, dimensions)
        if not size_dims:
            if is_zero_m:
                self.add_error("ZERO_M_MISSING_SIZE_DIM", gid, "0M feature {0} lacks size dimension.".format(fid), "Add Diameter/Width dimension.")
            return
        dim = size_dims[0]
        did = str(dim.get("dim_id"))
        nominal = dim.get("nominal")
        upper = dim.get("upper_tol")
        lower = dim.get("lower_tol")
        if is_zero_m and (dim.get("modifier", "NONE") == "E" or "E" in (dim.get("size_modifiers") or [])):
            self.add_error("ZERO_M_REDUNDANT_ENVELOPE_E", did, "0M feature must not redundantly stack 'E'.", "Set modifier='NONE'.")
        if upper is None or lower is None:
            if is_zero_m:
                self.add_error("ZERO_M_MISSING_NUMERIC_TOL", did, "0M dimension requires numeric upper_tol/lower_tol.", "Specify explicit numeric tolerances.")
            return
        bandwidth = float(upper) - float(lower)
        external = is_external_feature(feat, roles)
        if is_zero_m:
            min_bw = MIN_ZERO_M_CLEARANCE_BANDWIDTH_MM if (roles.intersection(CLEARANCE_HOLE_ROLES) or (not external and not roles)) else MIN_ZERO_M_SPIGOT_BANDWIDTH_MM
            if bandwidth < min_bw - 1e-9:
                self.add_error(
                    "ZERO_M_BANDWIDTH_TOO_NARROW", did,
                    "0M bandwidth {0:.3f} mm < {1:.2f} mm minimum.".format(bandwidth, min_bw),
                    "Merge position tol into size tolerance or downgrade to non-zero M."
                )
            if not external and abs(float(lower)) > 1e-9:
                self.add_warning("ZERO_M_UNILATERAL_RECOMMENDED", did, "Internal 0M prefers unilateral +bandwidth (lower_tol=0).", "Set nominal=MMVS, lower_tol=0.0.")
            if external and abs(float(upper)) > 1e-9:
                self.add_warning("ZERO_M_EXTERNAL_UNILATERAL_RECOMMENDED", did, "External 0M prefers unilateral -bandwidth (upper_tol=0).", "Set nominal=MMVS, upper_tol=0.0.")
        if feat is None or not isinstance(nominal, (int, float)):
            return
        nom_f = float(nominal)
        if not external:
            mmc = nom_f + float(lower)
            lmc = nom_f + float(upper)
            mmvs = mmc - float(tol_val)
            fastener_d = infer_fastener_max_d(feat)
            if fastener_d is not None:
                clearance = mmvs - fastener_d
                if clearance <= 1e-9:
                    self.add_error("MMVS_ASSEMBLY_INTERFERENCE", gid, "MMVS {0:.3f} <= fastener {1:.3f}.".format(mmvs, fastener_d), "Increase hole MMC.")
                elif clearance < MIN_CLEARANCE_WARN_MM - 1e-9 and roles.intersection(CLEARANCE_HOLE_ROLES):
                    self.add_warning("MMVS_TIGHT_CLEARANCE", gid, "Tight clearance {0:.3f} mm.".format(clearance), "Verify 0.1~0.3 mm margin.")
            if gdt.get("symbol") == "Position" and (
                gdt.get("diameter_zone")
                or (feat.get("type") in NON_CYLINDRICAL_FOS_TYPES and feat.get("wall_evidence"))
            ):
                self._check_wall(gid, did, feat, gdt, mmc, lmc, tol_val)
        else:
            mmc = nom_f + float(upper)
            mmvs = mmc + float(tol_val)
            mating_min = feat.get("mating_bore_min_d_mm")
            if isinstance(mating_min, (int, float)) and mmvs >= float(mating_min) - 1e-9:
                self.add_error("MMVS_EXTERNAL_INTERFERENCE", gid, "Shaft MMVS {0:.3f} >= bore min {1:.3f}.".format(mmvs, float(mating_min)), "Lower shaft MMC or tol.")

    def _check_wall(self, gid, did, feat, gdt, mmc, lmc, tol):
        evidence = feat.get("wall_evidence") or {}
        edge = feat.get("min_edge_distance_mm")
        if evidence.get("status") != "measured" or type(edge) not in (int, float) or not math.isfinite(edge):
            self.add_error("WALL_UNVERIFIED", gid, "Measured distance to a real limiting face is unavailable.", "Measure the feature or record verified design evidence.")
            return
        wall = worst_wall_mm(edge, mmc, lmc, tol)
        limiting = "contour"
        # Each circle in a pattern may repeat the same neighbor. Only the
        # minimum center distance for each feature can govern the material.
        adjacent = {}
        for neighbor in evidence.get("neighbor_holes", []):
            key = neighbor.get("feat_id")
            distance = neighbor.get("axis_distance_mm")
            if isinstance(distance, (int, float)) and (key not in adjacent or distance < adjacent[key][0]):
                adjacent[key] = (distance, neighbor.get("nominal_diameter_mm"))
            elif not isinstance(distance, (int, float)):
                self.add_error("NEIGHBOR_LIMITS_UNVERIFIED", gid, "Missing measured center distance.", "Re-extract adjacent hole geometry.")
        general = self.plan["general_tolerance"]
        ref_labels = [ref["label"] for ref in gdt["datums"]]
        for other_id, (distance, measured_diameter) in adjacent.items():
            sizes = find_size_dimensions(other_id, self.plan["dimensions"])
            all_frames = [f for f in self.plan["gdt_frames"] if f["feat_id"] == other_id]
            positions = [f for f in all_frames if f["symbol"] == "Position" and f["diameter_zone"]]
            neighbor_datums = [d["datum_label"] for d in self.datums_by_feat.get(other_id, [])]
            ref = next((r for r in gdt["datums"] if r["label"] in neighbor_datums), None)
            other_radius = None
            if len(sizes) == 1 and sizes[0]["upper_tol"] is not None and sizes[0]["lower_tol"] is not None:
                size = sizes[0]
                band = size["upper_tol"] - size["lower_tol"]
                max_d = size["nominal"] + size["upper_tol"]
                if len(positions) == 1 and positions[0]["zone_modifier"] in ("M", "NONE"):
                    frame = positions[0]
                    bonus = band if frame["zone_modifier"] == "M" else 0.0
                    other_radius = (max_d + frame["tolerance_value"] + bonus) / 2.0
                elif ref is not None and ref["modifier"] in ("M", "NONE"):
                    # The mating datum axis itself locates this pattern.
                    # Include its size mobility at MMB and its orientation control.
                    orientation = sum(f["tolerance_value"] for f in all_frames if f["symbol"] in ("Perpendicularity", "Parallelism", "Angularity"))
                    other_radius = (max_d + (band if ref["modifier"] == "M" else 0.0)) / 2.0 + orientation
            elif (not all_frames and measured_diameter is not None and
                  (self.features_by_id.get(other_id) or {}).get("machining_priority") == "D_General" and
                  general.get("profile_datums") and general["profile_datums"] == ref_labels):
                # Unsized, individually uncontrolled surfaces are subject to
                # the general size and profile limits on the same datum system.
                # Use the full profile tolerance outward (conservative).
                other_radius = (measured_diameter + general["general_size_tol_mm"]) / 2.0 + general["general_profile_mm"]
            if other_radius is None:
                self.add_error("NEIGHBOR_LIMITS_UNVERIFIED", gid, "No common bound for adjacent hole {}.".format(other_id), "Bind the neighbor's size and location or identify a shared controlled datum.")
                continue
            pair_wall = worst_wall_mm(distance, mmc, lmc, tol) - other_radius
            if pair_wall < wall:
                wall, limiting = pair_wall, other_id
        if wall < MIN_WALL_ERROR_MM - 1e-9:
            self.add_error("LMC_WALL_THICKNESS_VIOLATION", did, "Worst wall to {} is {:.3f} mm.".format(limiting, wall), "Revise the design or size/position limits.")
        elif wall < MIN_WALL_WARN_MM - 1e-9:
            self.add_warning("LMC_WALL_THICKNESS_MARGINAL", did, "Worst wall to {} is {:.3f} mm.".format(limiting, wall), "Verify the required strength.")
            if not feat.get("contour_controlled_by_secondary_datum", False) and any(ref.get("modifier") == "M" for ref in gdt["datums"][1:]):
                self.add_warning("VERIFY_DATUM_SHIFT", gid, "Marginal wall excludes secondary datum mobility.", "Check the limiting contour against datum shift.")

    def _check_ted_completeness(
        self, gid: str, fid: str, feat: Optional[Dict[str, Any]],
        gdt: Dict[str, Any], dimensions: List[Dict[str, Any]]
    ) -> None:
        found = []  # type: List[Dict[str, Any]]
        for did in gdt.get("related_ted_dim_ids", []):
            dim = self.dims_by_id.get(did)
            if not dim:
                self.add_error("UNKNOWN_TED_DIM_REF", gid, "Missing TED dim_id '{0}'.".format(did), "Fix related_ted_dim_ids.")
            elif not dim.get("is_ted", False):
                self.add_error("LINKED_DIM_NOT_TED", gid, "Linked '{0}' has is_ted=false.".format(did), "Set is_ted=true.")
            else:
                found.append(dim)
                if dim["dim_type"] == "PCD" and feat:
                    owner = self.features_by_id.get(dim["feat_id"], {})
                    expected = feat.get("pcd_mm")
                    if expected is None or abs(dim["nominal"] - expected) > 1e-3 or (dim["feat_id"] != fid and
                            (owner.get("pcd_mm") is None or abs(owner["pcd_mm"] - expected) > 1e-3 or not axis_aligned(owner, feat))):
                        self.add_error("INCOMPATIBLE_PCD_TED", gid, "PCD TED does not locate this pitch circle.", "Use a coincident equal pitch circle or a separate TED.")
        if not found:
            for dim in dimensions:
                if dim.get("feat_id") == fid and dim.get("is_ted", False) and dim.get("dim_type") in LOCATING_DIM_TYPES:
                    found.append(dim)
                if dim["dim_type"] == "PCD" and feat:
                    owner = self.features_by_id.get(dim["feat_id"], {})
                    expected = feat.get("pcd_mm")
                    if expected is None or abs(dim["nominal"] - expected) > 1e-3 or (dim["feat_id"] != fid and
                            (owner.get("pcd_mm") is None or abs(owner["pcd_mm"] - expected) > 1e-3 or not axis_aligned(owner, feat))):
                        self.add_error("INCOMPATIBLE_PCD_TED", gid, "PCD TED does not locate this pitch circle.", "Use a coincident equal pitch circle or a separate TED.")
        if not found:
            self.add_error("MISSING_TED_DIMENSIONS", gid, "{0} on {1} lacks TED locating dimensions.".format(gdt.get("symbol"), fid), "Add boxed TED dims.")
            return
        if feat and isinstance(feat.get("pcd_mm"), (int, float)):
            if not any(d.get("dim_type") == "PCD" for d in found):
                self.add_error("MISSING_PCD_TED", gid, "Bolt circle {0} lacks TED PCD dimension.".format(fid), "Add dim_type='PCD', is_ted=true.")

    def _check_surface_finish(self) -> None:
        for fid, feat in self.features_by_id.items():
            roles = get_feature_roles(feat)
            for role, max_ra in ROUGHNESS_MAX_BY_ROLE.items():
                if role in roles:
                    if role == "Main_Mounting_Face":
                        area = feat.get("area_mm2")
                        is_datum = fid in self.datums_by_feat
                        if not is_datum and (not isinstance(area, (int, float)) or float(area) < 1000.0):
                            continue
                    if fid not in self.roughness_by_feat:
                        self.add_warning(
                            "MISSING_CRITICAL_ROUGHNESS", fid,
                            "Critical feature {0} ({1}) has no explicit surface_finish Ra.".format(fid, role),
                            "Add surface_finish entry with Ra <= {0} um.".format(max_ra)
                        )
                    elif self.roughness_by_feat[fid] > max_ra + 1e-9:
                        self.add_warning(
                            "ROUGHNESS_TOO_COARSE", fid,
                            "Feature {0} ({1}) Ra={2} um exceeds recommended <= {3} um.".format(
                                fid, role, self.roughness_by_feat[fid], max_ra
                            ),
                            "Tighten ra_um to <= {0}.".format(max_ra)
                        )

    def _check_general_hygiene(self) -> None:
        notes_text = " ".join(self.plan.get("general_notes", []))
        standard_text = str(self.plan.get("standard", ""))
        if BOGUS_ISO_22081_CLASS_RE.search(notes_text):
            self.add_error(
                "BOGUS_ISO_22081_CLASS", "GENERAL_NOTES",
                "ISO 22081:2021 has NO tolerance class suffix (like -mK/-fH).",
                "State explicit general surface profile and linear size tolerance values per ISO 22081."
            )
        hit = (
            CROSS_STANDARD_CONTAMINATION_RE.search(notes_text)
            or CROSS_STANDARD_CONTAMINATION_RE.search(standard_text)
            or CROSS_STANDARD_CASE_SENSITIVE_RE.search(notes_text)
            or CROSS_STANDARD_CASE_SENSITIVE_RE.search(standard_text)
        )
        if hit:
            self.add_error(
                "CROSS_STANDARD_CONTAMINATION", "GENERAL_NOTES",
                "Detected non-ISO / legacy standard token '{0}' in plan standard or general_notes.".format(hit.group(0)),
                "Remove ASME Y14.5 / legacy GB/T 1804 / GB/T 1184 / ISO 2768 conventions; follow references/standard_isolation_iso_vs_asme.md."
            )
        if "ISO 8015" not in notes_text:
            self.add_warning("NOTES_MISSING_ISO_8015", "GENERAL_NOTES", "Missing ISO 8015 independency note.", "State ISO 8015 independency principle.")
        if "ISO 22081" not in notes_text:
            self.add_error("NOTES_MISSING_ISO_22081", "GENERAL_NOTES", "Missing ISO 22081 general tolerance note.", "Add explicit ISO 22081 general profile and size tolerance note.")


def run_self_test() -> int:
    fixture = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples", "01_joint_housing")
    with open(os.path.join(fixture, "expected_plan.json"), encoding="utf-8") as fp:
        plan = json.load(fp)
    with open(os.path.join(fixture, "input_context.json"), encoding="utf-8") as fp:
        ctx = json.load(fp)
    if any(i.severity == "ERROR" for i in PlanValidator(plan, ctx).run()):
        print("[SELF-TEST] Golden plan failed.")
        return 1
    hole = next(f for f in ctx["features"] if f["feat_id"] == "F_04")
    hole["min_edge_distance_mm"] = 3.9
    hole["wall_evidence"]["min_wall_mm"] = 3.9 - hole["diameter_mm"] / 2.0
    issues = PlanValidator(plan, ctx).run()
    passed = any(i.code == "LMC_WALL_THICKNESS_VIOLATION" and "1.400 mm" in i.message for i in issues)
    print("[SELF-TEST] 3.9 mm edge, diameter 4.2..4.6, position 0(M): expected 1.400 mm, intercepted={}".format(passed))
    return 0 if passed else 1


def write_validation_report(path, result, inputs):
    if not path.lower().endswith(".json"):
        raise ValueError("Validation report must be a new JSON file.")
    if any(same_file(path, source) for source in inputs if source):
        raise ValueError("Validation report aliases a protected input.")
    write_json(path, result)  # open('x'): preserves existing files even with concurrent jobs.


def run_job(path):
    with open(path, encoding="utf-8") as stream:
        data = stream.read()
        job = json.loads(data[1:] if data.startswith("\ufeff") else data)
    sources = [path] + [p for key, p in job.items() if key != "report_path" and
                       (key.endswith("_path") or key == "template_file") and isinstance(p, str)]
    if job.get("self_test"):
        rc = run_self_test()
        if job.get("report_path"):
            write_validation_report(job["report_path"], {"self_test_passed": rc == 0}, sources)
        return rc
    return validate_files(job["plan_path"], job.get("context_path"), job.get("report_path"), job.get("profile_path"), sources)


def validate_files(plan_path: str, context_path: Optional[str], report_path: Optional[str], profile_path: Optional[str] = None,
                   extra_inputs=()) -> int:
    fingerprints = {}
    payloads = []
    issues = []
    for name, path in (("plan", plan_path), ("context", context_path)):
        try:
            if not path:
                raise ValueError("A file path is required.")
            with open(path, "rb") as fp:
                raw = fp.read()
            fingerprints[name + "_sha256"] = hashlib.sha256(raw).hexdigest()
            data = raw.decode("utf-8")
            payloads.append(json.loads(data[1:] if data.startswith("\ufeff") else data))
        except (OSError, ValueError) as exc:
            issues.append(Issue("ERROR", "INVALID_INPUT", name, str(exc), "Supply valid UTF-8 JSON."))
    if not issues:
        issues = PlanValidator(payloads[0], payloads[1], load_profile(profile_path)).run()
    errors = [i for i in issues if i.severity == "ERROR"]
    result = {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(issues) - len(errors),
        "issues": [i.to_dict() for i in issues]
    }
    result.update(fingerprints)
    if report_path:
        write_validation_report(report_path, result, list(extra_inputs) + [plan_path, context_path, profile_path, os.environ.get("NX_DRAFTING_JOB_JSON")])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


def main() -> int:
    job_env = os.environ.get("NX_DRAFTING_JOB_JSON")
    # Support invocation inside NX run_journal.exe without CLI args
    if len(sys.argv) <= 1 and job_env and os.path.isfile(job_env):
        return run_job(job_env)

    parser = argparse.ArgumentParser(description="ISO GPS drawing plan validator (Python 3.6+).")
    parser.add_argument("--plan", help="Path to drawing_plan.json")
    parser.add_argument("--context", help="Path to part_context.json")
    parser.add_argument("--profile", help="Optional drafting profile JSON")
    parser.add_argument("--report", help="Optional JSON report output path")
    parser.add_argument("--job", help="Optional JSON job file")
    parser.add_argument("--self-test", action="store_true", help="Run built-in self-test")
    args = parser.parse_args()

    if args.self_test:
        rc = run_self_test()
        if args.report:
            write_validation_report(args.report, {"self_test_passed":rc == 0}, [args.plan, args.context, args.profile, args.job, job_env])
        return rc
    if args.job:
        return run_job(args.job)
    if not args.plan:
        parser.error("--plan or --job is required unless --self-test is used.")
    return validate_files(args.plan, args.context, args.report, args.profile)


if __name__ == "__main__":
    sys.exit(main())
