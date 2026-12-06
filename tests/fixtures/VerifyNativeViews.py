"""Exercise independent section/detail geometry and reopen a disposable master drawing."""
import json
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "skills", "nx-iso-drafting", "scripts"))


def main():
    import NXOpen
    import NXOpen.UF
    from job_files import read_json, write_json, sha256
    from nx_views import create_drawing, create_views, reconcile_views, save_part, open_part, close_part
    from nx_export import export_pdf
    from nx_title import title_cells
    from layout_and_scale import load_profile, compute_optimal_a3_scale_and_layout
    job = read_json(os.environ["NXDRAW_VIEW_PROBE_JOB"])
    result = {}
    try:
        plan = read_json(job["plan_path"])
        ctx = read_json(job["context_path"])
        if job.get("target_feat_id"):
            center = next(f for f in ctx["features"] if f["feat_id"] == job["target_feat_id"])
        else:
            center = next(f for f in ctx["features"] if f.get("is_internal")
                          and abs((f.get("diameter_mm") or 0) - 24.0) < 0.001)
        extra = {"section_through_feat_id": center["feat_id"], "parent_view_id": "FRONT", "projection_direction": [1.0, 0.0, 0.0]}
        specs = [{"view_id": "FRONT", "type": "Front", "projection_direction":[0.0,0.0,1.0]}]
        if job["variant"] == "detail":
            specs.append({"view_id":"DETAIL","type":"Detail","parent_view_id":"FRONT",
                          "projection_direction":[0.0,0.0,1.0], "detail_center_feat_id":center["feat_id"],
                          "detail_radius_mm":15.0,"local_scale":"2:1"})
        elif job["variant"] == "projected":
            specs.extend([{"view_id":"SIDE","type":"Side","parent_view_id":"FRONT","projection_direction":[1.0,0.0,0.0]},
                          {"view_id":"TOP","type":"Top","parent_view_id":"FRONT","projection_direction":[0.0,1.0,0.0]}])
        else:
            specs.append(dict(extra, view_id="CUT", type=job["variant"]))
        plan["views"] = specs
        layout = compute_optimal_a3_scale_and_layout(plan, ctx, load_profile(), requested_scale="1:2")
        plan["sheet_scale"] = layout["sheet_scale"]
        before = sha256(job["master_part_path"])
        session = NXOpen.Session.GetSession()
        part, comp, _ = create_drawing(session,job,plan,title_cells)
        create_views(session,part,comp,plan,ctx,layout)
        save_part(part)
        close_part(part)
        part = open_part(session,job["output_dwg_path"])
        views = reconcile_views(part,plan,ctx,layout,result)
        result["target"] = {"feat_id": center["feat_id"], "centroid_mm": center["centroid_mm"]}
        if job["variant"] == "detail":
            # Independent model-space back projection of opposite points on the actual bore.
            from nx_geom_map import ViewGeometry
            uf = NXOpen.UF.UFSession.GetUFSession()
            measured = {}
            for vid,view in views.items():
                geom = ViewGeometry(uf,view)
                curves = geom.candidates(center,{})
                radii = [c["radius"] for c in curves if "radius" in c]
                if not any(abs(rad-12.0)<1e-4 for rad in radii):
                    raise ValueError("{} has no 24 mm bore projected from the specified face".format(vid))
                measured[vid] = 2 * min(radii, key=lambda rad:abs(rad-12.0))
            result["actual_bore_diameters_mm"] = measured
        export_pdf(part,job["output_pdf_path"])
        close_part(part)
        if sha256(job["master_part_path"]) != before:
            raise RuntimeError("Source model changed")
        result.update({"status":"OK","source_sha256":before})
    except Exception as exc:
        result.update({"status":"ERROR","error":str(exc),"traceback":traceback.format_exc()})
    write_json(job["report_path"],result)
    return 0 if result["status"]=="OK" else 1


if __name__ == "__main__":
    sys.exit(main())
