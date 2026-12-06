"""Native multi-page PDF smoke test. Set NX_DRAFTING_JOB_JSON to its fixture job."""
import json
import os
import sys
import traceback

script_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                          "skills", "nx-iso-drafting", "scripts")
sys.path.insert(0, script_dir)
from job_files import read_json, sha256, write_json
from layout_and_scale import compute_optimal_a3_scale_and_layout
from nx_sheets import create_sheets, check_sheet_membership, sheet_plans
from nx_views import create_drawing, create_views, update, save_part, close_part, open_part, check_master
from nx_export import export_pdf
from nx_title import title_cells
from nx_views import VIEW_ID


def main():
    import NXOpen
    job = read_json(os.environ["NX_DRAFTING_JOB_JSON"])
    report = {"stage":"native-multipage", "status":"ERROR"}
    try:
        plan = read_json(job["plan_path"])
        context = read_json(job["context_path"])
        sources = {key: sha256(job[key]) for key in ("template_file", "master_part_path")}
        layout = compute_optimal_a3_scale_and_layout(plan, context)
        plan["sheet_scale"] = layout["sheet_scale"]
        session = NXOpen.Session.GetSession()
        part, comp, before = create_drawing(session, job, plan, title_cells)
        report["step"] = "create_template_sheets"
        pages = dict(create_sheets(part, plan, job["template_file"]))
        # Template formula cells on each added sheet must be native table cells.
        actual_cells = title_cells(part)
        if len(actual_cells) < len(before) * len(pages):
            raise ValueError("Missing title block formulas on an imported sheet.")
        report["formula_cells"] = len(actual_cells)
        for sid, local, placement in sheet_plans(plan, layout):
            pages[sid].Open()
            create_views(session, part, comp, local, context, placement)
        update(session, "Update native two-sheet fixture")
        save_part(part)
        close_part(part)
        part = open_part(session, job["output_dwg_path"])
        try:
            check_master(part, job["master_part_path"])
            views = {}
            for sheet in part.DrawingSheets:
                sheet.Open()
                for v in sheet.GetDraftingViews():
                    if v.HasUserAttribute(VIEW_ID, NXOpen.NXObject.AttributeType.String, -1):
                        views[v.GetStringUserAttribute(VIEW_ID, -1)] = v
            report["view_membership"] = check_sheet_membership(part, plan, views)
            report["reopened_views"] = sorted(views)
            report["sheets"] = export_pdf(part, job["output_pdf_path"])
            report["pdf_sha256"] = sha256(job["output_pdf_path"])
        finally:
            close_part(part)
        if sources != {key: sha256(job[key]) for key in sources}:
            raise ValueError("A protected fixture input changed.")
        report["status"] = "OK"
        report["step"] = "exported"
        return 0
    except Exception:
        report["traceback"] = traceback.format_exc()
        return 1
    finally:
        write_json(job["report_path"], report)


if __name__ == "__main__":
    sys.exit(main())
