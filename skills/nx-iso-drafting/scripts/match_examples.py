#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Golden Example Few-Shot Retriever (match_examples.py)
- Strictly Python 3.6+ compatible, zero third-party deps.
- Reads Stage 1 part_context.json and examples/catalog.json, derives geometric/process
  feature tags, and returns the top-K closest ISO GPS golden examples so Agents load ONLY
  1-2 relevant examples into context during Stage 2 planning.
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Set, Tuple


SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CATALOG = os.path.join(SKILL_ROOT, "examples", "catalog.json")


def derive_tags_from_context(context: Dict[str, Any]) -> Set[str]:
    """Infer normalized engineering feature tags from a Stage 1 part_context.json."""
    tags = set()  # type: Set[str]
    if context.get("is_assembly_drawing"):
        tags.update(["assembly_drawing", "balloons", "parts_list"])

    cat = str(context.get("part_category") or "")
    proc = str(context.get("process") or "").lower()
    mat = str(context.get("material") or "").lower()
    if any(k in proc or k in mat for k in ("cast", "ht200", "adc12", "铸")):
        tags.add("sand_casting")
    if "die" in proc or "adc12" in mat or "压铸" in mat:
        tags.add("die_casting")
    if "thin" in proc or "薄壁" in str(context.get("part_name", "")):
        tags.update(["thin_wall", "non_rigid_free_state"])
    if "gear" in proc or "gear" in str(context.get("part_name", "")).lower():
        tags.add("spur_gear")

    bbox = context.get("bounding_box_mm") or []
    if len(bbox) == 3:
        dims = sorted(float(x) for x in bbox)
        if dims[1] > 0 and dims[2] / dims[1] >= 2.5 and abs(dims[0] - dims[1]) / max(dims[1], 1.0) <= 0.25:
            tags.add("stepped_shaft")
        elif dims[0] > 0 and dims[2] / dims[0] >= 5.0:
            tags.add("flat_plate")

    bearing_count = 0
    journal_count = 0
    for feat in context.get("features", []):
        ftype = str(feat.get("type") or "")
        fname = str(feat.get("feature_name") or "").lower()
        roles = {str(m.get("role") or "") for m in feat.get("mating_constraints", [])}
        if feat.get("role"):
            roles.add(str(feat["role"]))

        if "Bearing_Bore" in roles:
            bearing_count += 1
            tags.add("bearing_bore")
        if "Bearing_Shaft" in roles:
            journal_count += 1
            tags.add("bearing_journal")
        if "Dowel_Press" in roles:
            tags.add("dowel_press")
        if "Dynamic_Seal" in roles or "Oil_Seal" in roles:
            tags.add("dynamic_seal")
        if "Bolt_Clearance" in roles or "Counterbore" in roles:
            tags.add("zero_m_cz")
        if "Spigot_Clearance" in roles:
            tags.add("spigot_short_datum")
        if "Gear_Center" in roles or "Reducer_Mesh" in roles:
            tags.add("gear_parameter_table")

        if ftype == "Slot" or "键槽" in fname or "keyway" in fname:
            tags.add("keyway_slot")
        if ftype == "ConicalFace":
            tags.add("conical_face")
            if "Dynamic_Seal" in roles or "阀座" in fname:
                tags.add("conical_seal_seat")
        if ftype == "FreeformSurface":
            tags.add("unequal_profile_UZ")
        if ftype == "ThreadedHolePattern":
            tags.add("threaded_hole_pattern")
        if ftype == "CounterborePattern":
            tags.add("counterbore_pattern")
        if feat.get("pcd_mm") is not None:
            tags.add("bolt_circle_pcd")
        elif ftype == "HolePattern" and (feat.get("count") or 0) >= 4:
            tags.add("rectangular_hole_grid")

    if bearing_count >= 2:
        tags.update(["dual_bearing_bore", "stepped_section"])
    if journal_count >= 2:
        tags.update(["common_datum_AB", "stepped_shaft", "runout"])
    if cat == "Shaft_Flange":
        tags.add("runout")
    return tags


def match_examples(
    context: Dict[str, Any],
    catalog_path: str = DEFAULT_CATALOG,
    top_k: int = 2
) -> List[Dict[str, Any]]:
    """Rank golden examples by part_category + overlapping feature_tags."""
    with open(catalog_path, encoding="utf-8") as fp:
        catalog = json.load(fp)
    query_cat = str(context.get("part_category") or "")
    is_asm = bool(context.get("is_assembly_drawing"))
    query_tags = derive_tags_from_context(context)

    scored = []  # type: List[Tuple[float, str, Dict[str, Any], List[str]]]
    for entry in catalog.get("examples", []):
        entry_tags = set(entry.get("feature_tags", []))
        overlap = sorted(query_tags.intersection(entry_tags))
        score = float(len(overlap) * 2)
        if is_asm and entry.get("part_category") == "Assembly":
            score += 10.0
        elif not is_asm and entry.get("part_category") == "Assembly":
            score -= 10.0
        elif query_cat and entry.get("part_category") == query_cat:
            score += 3.0
        scored.append((score, entry["id"], entry, overlap))

    scored.sort(key=lambda row: (-row[0], row[1]))
    results = []
    for score, _eid, entry, overlap in scored[:max(1, int(top_k))]:
        results.append({
            "id": entry["id"],
            "score": score,
            "part_category": entry.get("part_category"),
            "source_ref": entry.get("source_ref"),
            "matched_tags": overlap,
            "view_strategy": entry.get("view_strategy"),
            "datum_strategy": entry.get("datum_strategy"),
            "key_takeaways": entry.get("key_takeaways", []),
            "plan_path": entry.get("plan_path"),
            "context_path": entry.get("context_path"),
        })
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Match Stage 1 part_context.json against golden ISO GPS examples.")
    parser.add_argument("--context", required=True, help="Path to Stage 1 part_context.json")
    parser.add_argument("--catalog", default=DEFAULT_CATALOG, help="Path to examples/catalog.json")
    parser.add_argument("--top", type=int, default=2, help="Number of top matching examples to return (default: 2)")
    args = parser.parse_args()

    with open(args.context, encoding="utf-8") as fp:
        context = json.load(fp)
    matches = match_examples(context, catalog_path=args.catalog, top_k=args.top)
    payload = json.dumps({
        "part_name": context.get("part_name"),
        "derived_tags": sorted(derive_tags_from_context(context)),
        "top_matches": matches,
    }, ensure_ascii=False, indent=2) + "\n"
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(payload.encode("utf-8"))
        sys.stdout.buffer.flush()
    else:
        print(payload)


if __name__ == "__main__":
    main()
