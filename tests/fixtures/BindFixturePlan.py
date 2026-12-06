"""Bind an engineering example to freshly extracted fixture faces. The context stays immutable."""
import argparse
import csv
import hashlib
import json
import os
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "skills" / "nx-iso-drafting"
EXAMPLES = {"Hip_Housing_L": "01_joint_housing", "Robot_Link": "02_robot_leg_link",
            "Mounting_Plate": "03_mounting_plate"}


def read_json(path):
    data = path.read_text(encoding="utf-8")
    return json.loads(data[1:] if data.startswith("\ufeff") else data)


def bind_plate_coordinates(plan, features, evidence):
    # Locate the upper row and left column explicitly. A diagonal has the
    # same coordinate projection but is not the intended orthogonal spacing.
    design_supports = {"D_07": ((20, 75, 16), (120, 75, 16)),
                       "D_08": ((20, 15, 16), (20, 75, 16))}
    for dim in plan["dimensions"]:
        if dim["dim_id"] not in design_supports:
            continue
        feature = features[dim["feat_id"]]
        faces = {f["face_journal_id"] for f in feature["source_faces"]}
        edges = []
        for center in design_supports[dim["dim_id"]]:
            matches = set()
            for c in evidence["views"][dim["view_id"]]:
                if (c["type"] != "arc" or not faces.intersection(c["source_faces"])
                        or abs(c["radius"]*2 - feature["diameter_mm"]) > .005
                        or any(abs(x-y) > .005 for x,y in zip(center, c["model"]))):
                    continue
                matches.update(c["source_edges"])
            if len(matches) != 1:
                raise ValueError("Expected one source edge at {}, got {}.".format(center, matches))
            edges.append(matches.pop())
        if edges[0] == edges[1]:
            raise ValueError("Fixture pitch endpoints are on the same source edge.")
        dim["source_edge_ids"] = edges


def offset_bracket_plan(context, part):
    """Engineering recipe for the independent notched-bracket datum test."""
    if any(abs(a-b)>.01 for a,b in zip(context["bounding_box_mm"],(126.,78.,18.))):
        raise ValueError("Offset bracket envelope differs from the test design")
    features = context["features"]

    def unique(candidates):
        matches = list(candidates)
        if len(matches) != 1:
            raise ValueError("Expected one verified offset-bracket feature, found {}".format(len(matches)))
        return matches[0]["feat_id"]

    def plane(axis, normal, station):
        return unique(f for f in features if f["type"] == "PlanarFace" and
                      abs(f["normal"][axis] - normal) < .001 and abs(f["centroid_mm"][axis] - station) < .001)

    underside, left, bottom, top = plane(2,-1,0), plane(0,-1,0), plane(1,-1,0), plane(1,1,78)
    notch_x, notch_y = plane(0,-1,90), plane(1,-1,48)
    hole = unique(f for f in features if f["type"] == "CylindricalFace" and f.get("is_internal")
                  and abs(f.get("diameter_mm",0.)-18.) < .001
                  and abs(f["centroid_mm"][0]-49.) < .001 and abs(f["centroid_mm"][1]-39.) < .001)
    envelope = unique(f for f in features if f["type"] == "OverallEnvelope")
    plan = read_json(SKILL / "examples" / "02_robot_leg_link" / "expected_plan.json")
    plan.update(part_name=part.stem, part_category="Other")
    plan["datums"] = [
        dict(datum_label="A", feat_id=underside, view_id="V_SIDE", attach_target="SURFACE_EDGE",
             dof_constrained=["Tz","Rx","Ry"], reason="Mounting face of the notched bracket."),
        dict(datum_label="B", feat_id=left, view_id="V_FRONT", attach_target="EXT_LINE_OFFSET", dimension_id="D_01",
             dof_constrained=["Tx","Rz"], reason="Single seating face at X=0."),
        dict(datum_label="C", feat_id=bottom, opposed_feat_id=top, view_id="V_FRONT", attach_target="DIM_LINE_ALIGNED",
             dimension_id="D_02", dof_constrained=["Ty"], reason="Median plane of the 78 mm outside width."),
    ]

    def dimension(ident, feat, kind, value, side, view="V_FRONT", **options):
        row = dict(dim_id=ident, feat_id=feat, dim_type=kind, nominal=value, quadrant_hint=side, view_id=view,
                   upper_tol=None, lower_tol=None, iso_fit_code=None, modifier="NONE", is_ted=False, is_reference=False)
        row.update(options)
        return row

    plan["dimensions"] = [
        dimension("D_01", envelope, "OverallEnvelope",126., "Top", is_envelope=True),
        dimension("D_02", envelope, "OverallEnvelope",78., "Left", is_envelope=True),
        dimension("D_03", envelope, "OverallEnvelope",18., "Top","V_SIDE",is_envelope=True),
        dimension("D_04", hole, "Diameter",18., "Bottom",upper_tol=.03,lower_tol=0.),
        dimension("D_05", hole, "CoordX",49., "Bottom",is_ted=True,reference_feat_id=left),
        dimension("D_06", notch_x, "Linear",90., "Top",reference_feat_id=left),
        dimension("D_07", notch_y, "Linear",48., "Right",reference_feat_id=bottom),
    ]
    plan["gdt_frames"][0].update(feat_id=hole, combined_zone=False, related_ted_dim_ids=["D_05"])
    plan["surface_finish"][0]["feat_id"] = underside
    return plan


def bind(context_file, face_table, output, projections=None):
    real = read_json(context_file)
    part = Path(real["part_path"]).resolve()
    name = real["part_name"]
    if name not in set(EXAMPLES) | {"Offset_Bracket"} or part.parent != face_table.resolve().parent:
        raise ValueError("Face registry must be from the same generation directory as the extracted part.")
    if hashlib.sha256(part.read_bytes()).hexdigest() != real.get("source_sha256"):
        raise ValueError("Source part revision differs from extraction.")
    if name == "Offset_Bracket":
        plan = offset_bracket_plan(real,part)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(plan, stream, ensure_ascii=False, indent=2)
        return {}
    expected = SKILL / "examples" / EXAMPLES[name]
    plan = read_json(expected / "expected_plan.json")
    nominal = read_json(expected / "input_context.json")
    if any(abs(a-b) > 0.01 for a,b in zip(real["bounding_box_mm"], nominal["bounding_box_mm"])):
        raise ValueError("Body envelope does not match the fixture design.")
    registered = {}
    with face_table.open(encoding="utf-8", newline="") as stream:
        if stream.read(1) != "\ufeff":
            stream.seek(0)
        for row in csv.DictReader(stream, delimiter="\t"):
            if row["part"] == name:
                registered.setdefault(row["golden_feat_id"], set()).add(row["face_journal_id"])
    mapping = {}
    for expected_feat in nominal["features"]:
        fid = expected_feat["feat_id"]
        if expected_feat["type"] == "OverallEnvelope":
            matches = [f for f in real["features"] if f["type"] == "OverallEnvelope"]
        else:
            ids = registered.get(fid)
            if not ids or len(ids) != expected_feat.get("count", 1):
                raise ValueError("Incomplete NX face registry for " + fid)
            matches = []
            for feature in real["features"]:
                sources = feature.get("source_faces", [])
                if (len(sources) == len(ids) and all(Path(s["part_path"]).resolve() == part for s in sources)
                        and {s["face_journal_id"] for s in sources} == ids):
                    matches.append(feature)
        if len(matches) != 1:
            raise ValueError("Expected exactly one extracted source match for {}, found {}.".format(fid, len(matches)))
        mapping[fid] = matches[0]["feat_id"]
    for collection in ("views", "dimensions", "gdt_frames", "datums", "surface_finish"):
        for entity in plan[collection]:
            for key in ("feat_id", "reference_feat_id", "origin_feat_id", "section_through_feat_id", "detail_center_feat_id", "opposed_feat_id"):
                if entity.get(key):
                    entity[key] = mapping[entity[key]]
    if projections is not None:
        evidence = read_json(projections)
        if evidence["master_sha256"] != real["source_sha256"] or evidence["context_sha256"] != hashlib.sha256(context_file.read_bytes()).hexdigest():
            raise ValueError("Projected source geometry belongs to a different model or extraction.")
        if name == "Mounting_Plate":
            bind_plate_coordinates(plan, {f["feat_id"]:f for f in real["features"]}, evidence)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(plan, stream, ensure_ascii=False, indent=2)
    return mapping


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", type=Path, required=True)
    parser.add_argument("--faces", type=Path, required=True)
    parser.add_argument("--projections", type=Path, help="Native projected geometry report for this version and extraction")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(bind(args.context, args.faces, args.output, args.projections), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
