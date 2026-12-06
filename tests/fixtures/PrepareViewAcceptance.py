"""Prepare production Build inputs for view and review-patch acceptance."""

import argparse
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "skills", "nx-iso-drafting", "scripts"))
from job_files import read_json, write_json
from layout_and_scale import compute_optimal_a3_scale_and_layout, load_profile
from validate_plan import PlanValidator


def view(ident, kind, direction, sheet, **extra):
    return dict(
        view_id=ident,
        type=kind,
        projection_direction=direction,
        purpose="Verify {} through production drafting and reopening".format(kind),
        sheet_id=sheet,
        **extra,
    )


def configure_views(plan, ctx):
    bore = next(
        f
        for f in ctx["features"]
        if f.get("is_internal") and abs((f.get("diameter_mm") or 0) - 24.0) < 1.0e-6
    )
    front = "V_FRONT"
    plan["sheets"] = [{"sheet_id": "P1", "name": "Projection"}, {"sheet_id": "P2", "name": "Bore"}]
    plan["views"] = [
        view(front, "Front", [0, 0, 1], "P1"),
        view("V_SIDE", "Side", [1, 0, 0], "P1", parent_view_id=front),
        view("V_TOP", "Top", [0, 1, 0], "P1", parent_view_id=front),
        view("V_BORE", "Front", [0, 0, 1], "P2"),
        view(
            "V_HALF",
            "HalfSection",
            [1, 0, 0],
            "P2",
            parent_view_id="V_BORE",
            section_through_feat_id=bore["feat_id"],
        ),
        view(
            "V_DETAIL",
            "Detail",
            [0, 0, 1],
            "P2",
            parent_view_id="V_BORE",
            detail_center_feat_id=bore["feat_id"],
            detail_radius_mm=15.0,
            local_scale="2:1",
        ),
    ]
    for group in ("datums", "dimensions", "gdt_frames", "surface_finish"):
        for item in plan[group]:
            if item.get("view_id") == "V_SECTION":
                item["view_id"] = "V_HALF" if item.get("dim_type") == "Depth" else "V_SIDE"
            elif item.get("feat_id") == bore["feat_id"]:
                item["view_id"] = "V_BORE"
            if item.get("feat_id") == bore["feat_id"] and item.get("dim_type") in ("CoordX", "Depth"):
                # The native half-section label and cutting arrow occupy the top edge.
                item["quadrant_hint"] = "Bottom"
    diameter = next(
        d for d in plan["dimensions"] if d["dim_type"] == "Diameter" and d["feat_id"] == bore["feat_id"]
    )
    plan["dimensions"].append(
        dict(diameter, dim_id="D_13", view_id="V_DETAIL", is_reference=True, lower_tol=None, upper_tol=None)
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source_dir")
    ap.add_argument("output_dir")
    ap.add_argument("variant", choices=("views", "patch_baseline", "shift", "flip", "scale"))
    ap.add_argument("--suggested-scale", default="1:2.5")
    ap.add_argument("--flip-target", default="D_01")
    ap.add_argument("--flip-quadrant", choices=("Top", "Bottom", "Left", "Right"), default="Bottom")
    args = ap.parse_args()
    release = os.path.join(args.output_dir, "delivery")
    os.makedirs(args.output_dir)
    job = read_json(os.path.join(args.source_dir, "build_job.json"))
    plan = read_json(job["plan_path"])
    ctx = read_json(job["context_path"])
    if args.variant == "views":
        configure_views(plan, ctx)
        layout = compute_optimal_a3_scale_and_layout(plan, ctx, load_profile(), requested_scale="1:2")
        plan["sheet_scale"] = layout["sheet_scale"]
        plan["sheet_layout"] = {k: layout[k] for k in ("computed_by", "fill_ratio", "view_placements")}
    request = None
    if args.variant == "shift":
        request = {
            "layout_patches": [
                {"target_id": "D_01", "action": "SHIFT", "shift_dx_mm": 0.0, "shift_dy_mm": 3.0}
            ]
        }
    elif args.variant == "flip":
        request = {
            "layout_patches": [
                {"target_id": args.flip_target, "action": "FLIP_QUADRANT", "new_quadrant": args.flip_quadrant}
            ]
        }
    elif args.variant == "scale":
        request = {"scale_adjustment": {"need_rescale": True, "suggested_scale": args.suggested_scale}}
    if request:
        review = os.path.join(args.output_dir, "review.json")
        write_json(review, request)
        job["visual_review_path"] = review
    plan_path = os.path.join(args.output_dir, "plan.json")
    problems = PlanValidator(plan, ctx).run()
    errors = [i.to_dict() for i in problems if i.severity == "ERROR"]
    validation = os.path.join(args.output_dir, "validation.json")
    write_json(
        validation,
        {"passed": not errors, "error_count": len(errors), "issues": [x.to_dict() for x in problems]},
    )
    if errors:
        raise ValueError(errors)
    write_json(plan_path, plan)
    for k in ("output_pdf_path", "output_dwg_path", "output_png_path", "report_path"):
        job[k] = os.path.join(release, os.path.basename(job[k]))
    job["plan_path"] = plan_path
    job["validation_report_path"] = validation
    write_json(os.path.join(args.output_dir, "build_job.json"), job)


if __name__ == "__main__":
    sys.exit(main())
