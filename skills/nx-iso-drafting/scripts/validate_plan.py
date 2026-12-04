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
import re
import sys
from typing import Any, Dict, List, Optional, Set


VALID_PRIMARY_SCALES = set([
    "10:1", "5:1", "2:1", "1:1", "1:2", "1:5", "1:10", "1:20", "1:50"
])
VALID_INTERMEDIATE_SCALES = set([
    "4:1", "2.5:1", "1.5:1", "1:1.5", "1:2.5", "1:3", "1:4", "1:6", "1:8", "1:15"
])
VALID_SCALES = VALID_PRIMARY_SCALES.union(VALID_INTERMEDIATE_SCALES)

VALID_VIEW_TYPES = set(["Front", "Top", "Side", "Section", "HalfSection", "Detail", "Isometric"])
VALID_ATTACH_TARGETS = set(["DIMENSION_LINE", "SURFACE_OR_EDGE"])
VALID_TEMPLATE_KINDS = set(["A3_PART_58", "A3_ASM_58"])
VALID_DIM_TYPES = set([
    "Diameter", "Linear", "PCD", "Angle", "CoordX", "CoordY",
    "Thread", "Width", "Depth", "Radius", "OverallEnvelope"
])
VALID_DIM_MODIFIERS = set(["NONE", "E"])
VALID_ZONE_MODIFIERS = set(["NONE", "M", "L"])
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
CYLINDRICAL_GEOM_TYPES = set(["CylindricalFace", "HolePattern", "CounterborePattern", "ThreadedHolePattern"])
EXTERNAL_GEOM_TYPES = set(["Shaft", "Boss", "Spigot_Male", "ExternalCylinder", "Pin"])

REDLINE_NO_M_ROLES = set([
    "Bearing_Bore", "Bearing_Shaft", "Dowel_Press", "Press_Dowel",
    "Gear_Center", "Reducer_Mesh", "Spline", "Face_Gear",
    "Dynamic_Seal", "Oil_Seal"
])
ENVELOPE_REQUIRED_ROLES = set([
    "Bearing_Bore", "Bearing_Shaft", "Dowel_Press", "Press_Dowel", "Precision_Spigot"
])
CLEARANCE_HOLE_ROLES = set(["Bolt_Clearance", "Bolt_Circle", "Clearance_Hole", "Counterbore"])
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


class PlanValidator(object):
    def __init__(self, plan: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> None:
        self.plan = plan
        self.context = context
        self.issues = []  # type: List[Issue]
        self.features_by_id = {}  # type: Dict[str, Dict[str, Any]]
        if context and isinstance(context.get("features"), list):
            for feat in context["features"]:
                fid = feat.get("feat_id")
                if isinstance(fid, str):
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
        self._check_top_level_schema()
        self._index_plan_entities()
        self._check_references()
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
        if self.plan.get("sheet_scale") not in VALID_SCALES:
            self.add_error(
                "INVALID_SCALE", "ROOT",
                "sheet_scale '{0}' is not in allowed ISO 5455 / intermediate scale sequence.".format(self.plan.get("sheet_scale")),
                "Run scripts/layout_and_scale.py to select a valid A3 scale."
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
            if local_scale is not None and local_scale not in VALID_SCALES:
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
            self.add_warning(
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
        for dim in self.plan.get("dimensions", []):
            did = str(dim.get("dim_id"))
            check_feat(dim.get("feat_id"), did)
            check_view(dim.get("view_id"), did)
        for gdt in self.plan.get("gdt_frames", []):
            gid = str(gdt.get("gdt_id"))
            check_feat(gdt.get("feat_id"), gid)
            check_view(gdt.get("view_id"), gid)
        for sf in self.plan.get("surface_finish", []):
            check_feat(sf.get("feat_id"), "SURFACE_FINISH")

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
            attach = datum.get("attach_target")
            fid = datum.get("feat_id", "")
            feat = self.features_by_id.get(fid)
            if attach not in VALID_ATTACH_TARGETS:
                self.add_error(
                    "INVALID_DATUM_ATTACH_TARGET", did,
                    "Invalid attach_target '{0}'.".format(attach),
                    "Use 'SURFACE_OR_EDGE' or 'DIMENSION_LINE'."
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
                gtype = feat.get("type", "")
                if gtype in NON_FOS_GEOM_TYPES and attach != "SURFACE_OR_EDGE":
                    self.add_error(
                        "PLANAR_DATUM_WRONG_ATTACH", did,
                        "Planar Datum {0} must use 'SURFACE_OR_EDGE'.".format(label),
                        "Set attach_target='SURFACE_OR_EDGE'."
                    )
                elif gtype in CYLINDRICAL_GEOM_TYPES and attach != "DIMENSION_LINE":
                    self.add_error(
                        "AXIS_DATUM_WRONG_ATTACH", did,
                        "Cylindrical/FOS Datum {0} must use 'DIMENSION_LINE'.".format(label),
                        "Set attach_target='DIMENSION_LINE'."
                    )
                if label == "A" and gtype in CYLINDRICAL_GEOM_TYPES and self._is_short_cylindrical_datum(feat):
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

            if is_ted:
                if is_ref:
                    self.add_error("TED_AND_REFERENCE_CONFLICT", did, "Cannot be both TED and Reference.", "Set is_reference=false.")
                if (upper is not None and upper != 0) or (lower is not None and lower != 0) or (iso_fit is not None and iso_fit != ""):
                    self.add_error("TED_HAS_TOLERANCE", did, "TED dimension must not carry tolerances.", "Clear upper_tol, lower_tol, iso_fit_code.")
            else:
                if upper is not None and lower is not None and float(upper) < float(lower):
                    self.add_error("INVERTED_TOLERANCE", did, "upper_tol < lower_tol.", "Ensure upper_tol >= lower_tol.")

            feat = self.features_by_id.get(fid)
            if feat and dtype in SIZE_DIM_TYPES and not is_ted and not is_ref:
                roles = get_feature_roles(feat)
                hits = roles.intersection(ENVELOPE_REQUIRED_ROLES)
                if hits and modifier != "E":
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
            combined_zone = bool(gdt.get("combined_zone", False))
            proj_h = gdt.get("projected_zone_height_mm")
            datum_refs = gdt.get("datums", [])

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

            self._check_diameter_zone(gid, symbol, diam_zone, gtype, attach)
            self._check_attach_syntax(gid, fid, symbol, attach, zone_mod, gtype)
            self._check_gdt_datum_refs(gid, fid, symbol, zone_mod, datum_refs)
            self._check_iso5458_combined_zone(gid, fid, symbol, combined_zone, feat, datum_refs)
            self._check_redlines(gid, fid, tol_val, zone_mod, roles)
            if isinstance(tol_val, (int, float)):
                self._check_zero_m_and_mmvs(gid, fid, float(tol_val), zone_mod, feat, roles, dimensions, gdt)
            if symbol in TED_REQUIRED_SYMBOLS:
                self._check_ted_completeness(gid, fid, feat, gdt, dimensions)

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

    def _check_attach_syntax(self, gid: str, fid: str, symbol: str, attach: str, zone_mod: str, gtype: str) -> None:
        if symbol in SURFACE_ONLY_SYMBOLS:
            if attach != "SURFACE_OR_EDGE":
                self.add_error("SURFACE_SYMBOL_WRONG_ATTACH", gid, "'{0}' must use 'SURFACE_OR_EDGE'.".format(symbol), "Set attach_target='SURFACE_OR_EDGE'.")
            if zone_mod != "NONE":
                self.add_error("SURFACE_SYMBOL_FORBIDS_M", gid, "'{0}' forbids modifier '{1}'.".format(symbol, zone_mod), "Set zone_modifier='NONE'.")
        if attach == "SURFACE_OR_EDGE" and zone_mod in ("M", "L"):
            self.add_error("ATTACH_SURFACE_FORBIDS_M", gid, "'SURFACE_OR_EDGE' cannot carry '{0}'.".format(zone_mod), "Use 'DIMENSION_LINE' for FOS axial control.")
        if zone_mod in ("M", "L"):
            if attach != "DIMENSION_LINE":
                self.add_error("MODIFIER_REQUIRES_DIMENSION_LINE", gid, "Modifier '{0}' requires 'DIMENSION_LINE'.".format(zone_mod), "Set attach_target='DIMENSION_LINE'.")
            if gtype in NON_FOS_GEOM_TYPES:
                self.add_error("NON_FOS_FORBIDS_M", gid, "Non-FOS feature {0} ({1}) forbids '{2}'.".format(fid, gtype, zone_mod), "Set zone_modifier='NONE'.")

    def _check_gdt_datum_refs(self, gid: str, fid: str, symbol: str, zone_mod: str, datum_refs: List[Dict[str, Any]]) -> None:
        owned_labels = set([d.get("datum_label") for d in self.datums_by_feat.get(fid, [])])
        if "A" in owned_labels:
            if symbol not in FORM_SYMBOLS or len(datum_refs) > 0:
                self.add_error("DATUM_A_MUST_BE_FORM_ONLY", gid, "Primary Datum A only allows form tolerances.", "Use Flatness/Cylindricity with empty datums[].")
            if zone_mod != "NONE":
                self.add_error("DATUM_A_FORBIDS_M", gid, "Datum A self-control forbids modifier.", "Set zone_modifier='NONE'.")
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
            for lbl in str(ref.get("label", "")).split("-"):
                if lbl in owned_labels:
                    self.add_error("DATUM_SELF_REFERENCE", gid, "Feature {0} references its own datum '{1}'.".format(fid, lbl), "Remove self-reference.")
                datum_obj = self.datums_by_label.get(lbl)
                if not datum_obj:
                    self.add_error("UNKNOWN_DATUM_REF", gid, "Undefined datum '{0}'.".format(lbl), "Define datum in datums[].")
                    continue
                if ref_mod in ("M", "L"):
                    if datum_obj.get("attach_target") == "SURFACE_OR_EDGE":
                        self.add_error("PLANAR_DATUM_REF_FORBIDS_M", gid, "Planar datum '{0}' forbids '{1}'.".format(lbl, ref_mod), "Set datum modifier='NONE'.")
                    dfeat = self.features_by_id.get(datum_obj.get("feat_id", ""))
                    if dfeat and get_feature_roles(dfeat).intersection(REDLINE_NO_M_ROLES):
                        self.add_error("REDLINE_DATUM_REF_FORBIDS_M", gid, "Red-line datum '{0}' forbids datum shift.".format(lbl), "Set datum modifier='NONE'.")

    def _check_iso5458_combined_zone(
        self, gid: str, fid: str, symbol: str, combined_zone: bool,
        feat: Optional[Dict[str, Any]], datum_refs: List[Dict[str, Any]]
    ) -> None:
        if symbol != "Position" or not feat:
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
        # If pattern is not fully locked (e.g. Rz unconstrained), ISO 5458 requires CZ!
        if len(constrained_dofs) < 6 and not combined_zone:
            self.add_error(
                "ISO_5458_MISSING_CZ", gid,
                "Multi-feature pattern {0} ({1}x) with partial datum lock ({2}/6 DOF) requires 'CZ' per ISO 5458:2018.".format(
                    fid, count, len(constrained_dofs)
                ),
                "Set combined_zone=true (CZ) or add a tertiary clocking datum C locking the remaining DOF."
            )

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
        if is_zero_m and dim.get("modifier", "NONE") == "E":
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
            edge_dist = feat.get("min_edge_distance_mm")
            if isinstance(edge_dist, (int, float)):
                res_wall = float(edge_dist) - (lmc / 2.0)
                if res_wall < MIN_WALL_ERROR_MM - 1e-9:
                    self.add_error("LMC_WALL_THICKNESS_VIOLATION", did, "Residual wall {0:.3f} mm < {1:.2f} mm.".format(res_wall, MIN_WALL_ERROR_MM), "Tighten upper_tol or use non-zero M.")
                elif res_wall < MIN_WALL_WARN_MM - 1e-9:
                    self.add_warning("LMC_WALL_THICKNESS_MARGINAL", did, "Residual wall {0:.3f} mm < 2.00 mm.".format(res_wall), "Verify aluminum edge strength.")
        else:
            mmc = nom_f + float(upper)
            mmvs = mmc + float(tol_val)
            mating_min = feat.get("mating_bore_min_d_mm")
            if isinstance(mating_min, (int, float)) and mmvs >= float(mating_min) - 1e-9:
                self.add_error("MMVS_EXTERNAL_INTERFERENCE", gid, "Shaft MMVS {0:.3f} >= bore min {1:.3f}.".format(mmvs, float(mating_min)), "Lower shaft MMC or tol.")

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
        if not found:
            for dim in dimensions:
                if dim.get("feat_id") == fid and dim.get("is_ted", False) and dim.get("dim_type") in LOCATING_DIM_TYPES:
                    found.append(dim)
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
        if BOGUS_ISO_22081_CLASS_RE.search(notes_text):
            self.add_error(
                "BOGUS_ISO_22081_CLASS", "GENERAL_NOTES",
                "ISO 22081:2021 has NO tolerance class suffix (like -mK/-fH).",
                "State explicit general surface profile and linear size tolerance values per ISO 22081."
            )
        if "ISO 8015" not in notes_text:
            self.add_warning("NOTES_MISSING_ISO_8015", "GENERAL_NOTES", "Missing ISO 8015 independency note.", "State ISO 8015 independency principle.")
        if "ISO 22081" not in notes_text:
            self.add_error("NOTES_MISSING_ISO_22081", "GENERAL_NOTES", "Missing ISO 22081 general tolerance note.", "Add explicit ISO 22081 general profile and size tolerance note.")


def run_self_test() -> int:
    ctx = {
        "part_name": "Hip_Housing_L",
        "part_path": "Hip_Housing_L.prt",
        "is_assembly_drawing": False,
        "bounding_box_mm": [96.0, 96.0, 38.0],
        "features": [
            {"feat_id": "F_01", "type": "PlanarFace", "mating_constraints": [{"mating_part": "Actuator", "role": "Main_Mounting_Face"}]},
            {"feat_id": "F_02", "type": "CylindricalFace", "is_internal": True, "diameter_mm": 62.0, "depth_mm": 12.0, "mating_constraints": [{"mating_part": "Bearing_6810", "role": "Bearing_Bore"}]},
            {"feat_id": "F_03", "type": "CylindricalFace", "is_internal": True, "diameter_mm": 70.0, "depth_mm": 4.0, "mating_constraints": [{"mating_part": "Actuator", "role": "Spigot_Clearance"}]},
            {"feat_id": "F_04", "type": "HolePattern", "is_internal": True, "count": 8, "pcd_mm": 80.0, "fastener_spec": "M4", "min_edge_distance_mm": 5.0, "mating_constraints": [{"mating_part": "Actuator", "role": "Bolt_Clearance"}]}
        ]
    }
    bad = {
        "part_name": "Hip_Housing_L",
        "master_model_mode": False,
        "template_kind": "A3_PART_58",
        "sheet_size": "A4",
        "standard": "ISO",
        "projection_method": "ISO_FIRST_ANGLE",
        "general_tolerance": "ISO 22081-mK",
        "sheet_scale": "1:1",
        "views": [{"view_id": "V_1", "type": "Front", "projection_direction": [0, 0, 1], "purpose": "Main"}],
        "datums": [
            {"datum_label": "A", "feat_id": "F_01", "attach_target": "SURFACE_OR_EDGE", "dof_constrained": ["Tz", "Rx", "Ry"], "view_id": "V_1", "reason": "Main"},
            {"datum_label": "B", "feat_id": "F_03", "attach_target": "DIMENSION_LINE", "dof_constrained": ["Tx", "Ty"], "view_id": "V_1", "reason": "Spigot"}
        ],
        "dimensions": [
            {"dim_id": "D_01", "feat_id": "F_02", "dim_type": "Diameter", "nominal": 62.0, "upper_tol": 0.03, "lower_tol": 0.0, "iso_fit_code": "H7", "modifier": "NONE", "is_ted": False, "is_reference": False, "view_id": "V_1"},
            {"dim_id": "D_02", "feat_id": "F_04", "dim_type": "Diameter", "nominal": 4.0, "upper_tol": 0.1, "lower_tol": 0.0, "iso_fit_code": None, "modifier": "E", "is_ted": False, "is_reference": False, "view_id": "V_1"}
        ],
        "gdt_frames": [
            {"gdt_id": "G_01", "feat_id": "F_02", "symbol": "Cylindricity", "attach_target": "DIMENSION_LINE", "diameter_zone": True, "tolerance_value": 0.008, "zone_modifier": "M", "combined_zone": False, "projected_zone_height_mm": None, "datums": [], "view_id": "V_1"},
            {"gdt_id": "G_02", "feat_id": "F_02", "symbol": "Runout", "attach_target": "SURFACE_OR_EDGE", "diameter_zone": False, "tolerance_value": 0.015, "zone_modifier": "NONE", "combined_zone": False, "projected_zone_height_mm": None, "datums": [{"label": "B", "modifier": "NONE"}], "view_id": "V_1"},
            {"gdt_id": "G_03", "feat_id": "F_04", "symbol": "Position", "attach_target": "SURFACE_OR_EDGE", "diameter_zone": True, "tolerance_value": 0.0, "zone_modifier": "M", "combined_zone": False, "projected_zone_height_mm": None, "datums": [{"label": "A", "modifier": "M"}, {"label": "B", "modifier": "M"}], "related_ted_dim_ids": [], "view_id": "V_1"}
        ],
        "surface_finish": [],
        "general_notes": ["ISO 8015 / ISO 22081-mK"]
    }
    bad_errs = [i for i in PlanValidator(bad, ctx).run() if i.severity == "ERROR"]
    codes = sorted(set([i.code for i in bad_errs]))
    print("[SELF-TEST] Bad plan intercepted {0} errors: {1}".format(len(bad_errs), ", ".join(codes)))
    expected_codes = set([
        "MASTER_MODEL_REQUIRED", "INVALID_SHEET_SIZE", "INVALID_ISO_22081_OBJECT",
        "REDLINE_MISSING_ENVELOPE_E", "MISSING_OVERALL_ENVELOPE_DIMS",
        "INVALID_DIAMETER_ZONE", "SHORT_AXIS_SOLE_PRIMARY_REF", "ISO_5458_MISSING_CZ",
        "BOGUS_ISO_22081_CLASS", "ZERO_M_BANDWIDTH_TOO_NARROW", "ZERO_M_REDUNDANT_ENVELOPE_E"
    ])
    missing = expected_codes.difference(set(codes))
    if missing:
        print("[SELF-TEST] FAILED - missing expected error codes: {0}".format(", ".join(sorted(missing))))
        return 1
    print("[SELF-TEST] PASSED")
    return 0


def validate_files(plan_path: str, context_path: Optional[str], report_path: Optional[str]) -> int:
    with open(plan_path, "r", encoding="utf-8") as fp:
        plan = json.load(fp)
    context = None
    if context_path:
        with open(context_path, "r", encoding="utf-8") as fp:
            context = json.load(fp)
    issues = PlanValidator(plan, context).run()
    errors = [i for i in issues if i.severity == "ERROR"]
    result = {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(issues) - len(errors),
        "issues": [i.to_dict() for i in issues]
    }
    if report_path:
        with open(report_path, "w", encoding="utf-8") as fp:
            json.dump(result, fp, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


def main() -> int:
    job_env = os.environ.get("NX_DRAFTING_JOB_JSON")
    # Support invocation inside NX run_journal.exe without CLI args
    if len(sys.argv) <= 1 and job_env and os.path.isfile(job_env):
        with open(job_env, "r", encoding="utf-8") as fp:
            job = json.load(fp)
        if job.get("self_test"):
            rc = run_self_test()
            if job.get("report_path"):
                with open(job["report_path"], "w", encoding="utf-8") as rfp:
                    json.dump({"self_test_passed": rc == 0}, rfp, ensure_ascii=False, indent=2)
            return rc
        return validate_files(job["plan_path"], job.get("context_path"), job.get("report_path"))

    parser = argparse.ArgumentParser(description="ISO GPS drawing plan validator (Python 3.6+).")
    parser.add_argument("--plan", help="Path to drawing_plan.json")
    parser.add_argument("--context", help="Path to part_context.json")
    parser.add_argument("--report", help="Optional JSON report output path")
    parser.add_argument("--job", help="Optional JSON job file")
    parser.add_argument("--self-test", action="store_true", help="Run built-in self-test")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()
    if args.job:
        with open(args.job, "r", encoding="utf-8") as fp:
            job = json.load(fp)
        if job.get("self_test"):
            return run_self_test()
        return validate_files(job["plan_path"], job.get("context_path"), job.get("report_path"))
    if not args.plan:
        parser.error("--plan or --job is required unless --self-test is used.")
    return validate_files(args.plan, args.context, args.report)


if __name__ == "__main__":
    rc = main()
    # Avoid throwing SystemExit tracebacks inside NX run_journal when rc == 0
    if rc != 0:
        sys.exit(rc)
