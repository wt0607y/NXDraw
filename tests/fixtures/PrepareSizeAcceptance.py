"""Exercise Radius and Width on the freshly bound mounting plate, on a second A3 page."""
import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[2] / "skills" / "nx-iso-drafting" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
from job_files import read_json, write_json
from layout_and_scale import compute_optimal_a3_scale_and_layout
from validate_plan import PlanValidator


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-job", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    job = read_json(args.base_job)
    plan = read_json(job["plan_path"])
    context = read_json(job["context_path"])
    plan["sheets"] = [{"sheet_id":"MAIN", "name":"Plate"}, {"sheet_id":"SIZES", "name":"Sizes"}]
    for view in plan["views"]:
        view["sheet_id"] = "MAIN"
    front = next(v for v in plan["views"] if v["type"] == "Front")
    size_view = dict(front, view_id="V_SIZE", sheet_id="SIZES")
    plan["views"].append(size_view)
    dims = plan["dimensions"]
    bore = next(d for d in dims if d["dim_type"] == "Diameter" and abs(d["nominal"]-24.0)<0.001)
    width = next(d for d in dims if d["dim_type"] == "OverallEnvelope" and abs(d["nominal"]-140.0)<0.001)
    for key, kind, item, value, quad in (("D_13","Radius", bore, 12., "Right"), ("D_14","Width", width, 140., "Top")):
        rec = dict(item, dim_id=key, dim_type=kind, nominal=value, view_id="V_SIZE", quadrant_hint=quad,
                   upper_tol=None, lower_tol=None, iso_fit_code=None, modifier="NONE", is_reference=True)
        dims.append(rec)
    layout = compute_optimal_a3_scale_and_layout(plan,context,requested_scale="1:1.5")
    plan["sheet_scale"] = layout["sheet_scale"]
    plan["sheet_layout"] = {k:layout[k] for k in ("computed_by","fill_ratio","view_placements")}
    issues = PlanValidator(plan,context).run()
    errors = [issue.to_dict() for issue in issues if issue.severity=="ERROR"]
    if errors:
        raise ValueError(errors)
    plan_path = args.output/"plan.json"
    write_json(str(plan_path), plan)
    job["plan_path"] = str(plan_path)
    job.pop("validation_report_path",None)
    for key in ("output_dwg_path","output_pdf_path","output_png_path","report_path"):
        job[key] = str(args.output/"delivery"/Path(job[key]).name)
    write_json(str(args.output/"build_job.json"),job)
    return 0


if __name__ == "__main__":
    sys.exit(main())
