"""Checked journal entry point. Publication is completed by resolve_nx_env.ps1."""
import json
import os
import sys
import traceback

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import job_files


def patches_by_item(plan, review):
    from nx_annotations import _records
    from layout_and_scale import layout_patch_requests
    for defect in review.get("engineering_defects", []):
        if defect.get("severity", "ERROR").upper() == "ERROR":
            raise ValueError("Engineering review requires a corrected plan: {} {}".format(
                defect.get("target_id", ""), defect.get("description", "")))
    if (review.get("overall_passed") is False and not review.get("layout_patches")
            and not review.get("scale_adjustment", {}).get("need_rescale")):
        raise ValueError("Failed visual review has no correction to apply")
    aliases = {}
    for kind, ident, item in _records(plan):
        aliases.setdefault(ident, set()).add(ident)
        if kind == "finish":
            aliases.setdefault("SF_" + item["feat_id"], set()).add(ident)
    requests, _ = layout_patch_requests(review, aliases)
    edits = {}
    for key, request in requests.items():
        matches = aliases[key]
        if len(matches) != 1:
            raise ValueError("Layout patch has several possible targets: " + key)
        ident = next(iter(matches))
        if ident in edits:
            raise ValueError("Two layout patches resolve to " + ident)
        edits[ident] = dict(request, target_id=ident, requested_id=key)
    return edits


def missing_items(plan, report):
    from nx_annotations import _records
    from nx_supplemental import supplemental_ids
    read_views = {row["id"] for row in report.get("views_readback", [])}
    read_items = report.get("annotation_items", {})
    views = [view["view_id"] for view in plan.get("views", []) if view["view_id"] not in read_views]
    items = [key for _, key, _ in _records(plan) if read_items.get(key, {}).get("status") != "verified"]
    items.extend(key for key in supplemental_ids(plan) if read_items.get(key, {}).get("status") != "verified")
    if not plan.get("views"):
        views.append("(no planned drawing views)")
    if not list(_records(plan)):
        items.append("(no planned annotations)")
    return views + items


def observed_sides(text, view):
    """Which sides of the measured outline contain the reopened text centre?"""
    x = (text["xmin"] + text["xmax"]) / 2.0
    y = (text["ymin"] + text["ymax"]) / 2.0
    comparisons = (("Left", x < view["xmin"]), ("Right", x > view["xmax"]),
                   ("Bottom", y < view["ymin"]), ("Top", y > view["ymax"]))
    return [side for side, matches in comparisons if matches]


def run_build(job, report):
    run_id = os.environ["NXDRAW_RUN_ID"]
    control = os.environ["NXDRAW_RECEIPT"]
    receipt = job_files.prepare_build(job, os.environ["NXDRAW_TEMPLATE"], run_id, control)
    before = {key: job_files.sha256(job[key]) for key in job_files.INPUTS if job.get(key)}
    plan = job_files.read_json(job["plan_path"])
    report["missing_items"] = missing_items(plan, report)
    context = job_files.read_json(job["context_path"])
    protected_paths = {job[key] for key in job_files.INPUTS if job.get(key)}
    protected_paths.update(s["part_path"] for s in context.get("model_sources", []))
    mtimes = {os.path.abspath(path): str(os.stat(path).st_mtime_ns) for path in protected_paths}
    hashes = job_files.validate_source(job, plan, context)
    if before != hashes:
        raise RuntimeError("An input changed while loading the drawing plan or context")
    from layout_and_scale import load_profile, compute_optimal_a3_scale_and_layout
    profile = load_profile(job.get("profile_path"))
    review_path = job.get("visual_review_path") or job.get("patches_path")
    review = job_files.read_json(review_path) if review_path else {}
    if isinstance(review, list):
        review = {"layout_patches": review}
    layout = plan.get("sheet_layout")
    patch_map = patches_by_item(plan, review)
    rescale = review.get("scale_adjustment", {}).get("need_rescale")
    if rescale:
        from layout_and_scale import apply_scale_adjustment
        layout = apply_scale_adjustment(plan, context, profile, review["scale_adjustment"])
    if not layout:
        layout = compute_optimal_a3_scale_and_layout(plan, context, profile)
    if not layout.get("view_placements") or any(v["view_id"] not in layout["view_placements"] for v in plan["views"]):
        raise ValueError("No complete A3 layout")
    plan["sheet_scale"] = layout.get("sheet_scale", plan["sheet_scale"])
    plan["sheet_layout"] = {key: layout[key] for key in
                            ("computed_by", "fill_ratio", "view_placements") if key in layout}
    if job_files.validate_source(job, plan, context) != hashes:
        raise RuntimeError("An input changed while resolving the sheet layout")
    staged = job_files.open_stage(job, receipt, control)
    dependencies = {s["part_path"]: s["sha256"] for s in context.get("model_sources", [])}
    report.update({"input_sha256": hashes, "dependency_sha256": dependencies, "protected_mtime_ns": mtimes,
                   "sheet_scale": plan["sheet_scale"],
                   "paths": receipt["paths"]})
    if rescale:
        report["scale_adjustment"] = {"request": review["scale_adjustment"], "applied_scale": plan["sheet_scale"],
                                      "view_placements": layout["view_placements"]}

    import NXOpen
    from nx_views import (create_drawing, create_views, reconcile_views, check_master,
                          update, close_part, open_part, save_part)
    from nx_annotations import build_annotations, curve_inventory, reconcile_annotations
    from nx_export import export_pdf
    from nx_notes import place_notes, reconcile_notes
    from nx_title import bind_title, title_cells, check_title
    from nx_sheets import create_sheets, sheet_plans, check_sheet_membership
    from nx_supplemental import build_sheet_supplemental, check_parts_list_scope, reconcile_supplemental, supplemental_ids

    def checkpoint(step):
        report["step"] = step
        print("NXDraw Build stage: " + step, flush=True)

    session = NXOpen.Session.GetSession()
    checkpoint("master_model")
    part, component, template_cells = create_drawing(session, staged, plan, title_cells)
    part.SetUserAttribute("NXDRAW_RUN_ID", -1, run_id, NXOpen.Update.Option.Now)
    sheets = dict(create_sheets(part, plan, job["template_file"]))
    assembly_drawing = plan["template_kind"] == "A3_ASM_58"
    has_parts_list = bool((plan.get("parts_list") or {}).get("enabled"))
    if assembly_drawing:
        check_parts_list_scope(part, has_parts_list, remove_extra=True)
    template_cells = template_cells * len(sheets)
    bind_title(part, component, template_cells, context)
    from nx_annotations import _records
    report["layout_patches"] = list(patch_map.values())
    all_views = {}
    pages = list(sheet_plans(plan, layout))
    page_views = {}
    for sid, subplan, placement in pages:
        sheets[sid].Open()
        checkpoint("create_views")
        views = create_views(session, part, component, subplan, context, placement, report, existing_views=all_views)
        all_views.update(views)
        page_views[sid] = views
    # Native detail boundaries and section geometry belong to the view stage.
    # Snapshot only after every view is built, before any annotation is created.
    report["_pre_annotation_curves"] = curve_inventory(part)
    for index, (sid, subplan, placement) in enumerate(pages):
        sheets[sid].Open()
        checkpoint("annotations")
        if index == 0:
            place_notes(part, plan, profile)
        patches = [patch_map[ident] for _, ident, _ in _records(subplan) if ident in patch_map]
        build_annotations(part, page_views[sid], subplan, context, placement, profile, patches, report,
                          verify_immediately=False)
        checkpoint("supplemental_annotations")
        list_plan = plan if index == 0 and (plan.get("parts_list") or {}).get("enabled") else None
        build_sheet_supplemental(part,page_views[sid],plan,context,placement,profile,report,list_plan,patches)
    checkpoint("save")
    update(session, "Update drawing before saving")
    save_part(part)
    checkpoint("close_before_reopen")
    close_part(part)
    if any(job_files.same_file(loaded.FullPath, staged["output_dwg_path"])
           for loaded in session.Parts if loaded.FullPath):
        raise ValueError("The saved drawing is still loaded before the reopen check")
    checkpoint("reopen")
    part = open_part(session, staged["output_dwg_path"])
    try:
        report["part_run_id"] = part.GetStringUserAttribute("NXDRAW_RUN_ID", -1)
        if report["part_run_id"] != run_id:
            raise ValueError("Reopened PRT belongs to a different build")
        report["master_model"] = check_master(part, job["master_part_path"])
        views = reconcile_views(part, plan, context, layout, report)
        report["sheet_membership"] = check_sheet_membership(part, plan, views)
        if assembly_drawing:
            check_parts_list_scope(part, has_parts_list)
        checkpoint("reconcile_annotations")
        supplemental = reconcile_supplemental(part,plan,views,context,report,profile)
        items = reconcile_annotations(part, views, plan, context, report, supplemental, profile)
        expected = {ident for _, ident, _ in _records(plan)}.union(supplemental_ids(plan))
        verified = {ident for ident, row in items.items() if row.get("status") == "verified"}
        if not expected or verified != expected:
            raise ValueError("Reopened drawing annotation inventory does not match the plan: "
                             + str(sorted(expected.symmetric_difference(verified))))
        report["reconciliation"] = {"required_annotations": len(expected), "verified_annotations": len(verified),
                                    "verified_views": len(report["views_readback"])}
        report["missing_items"] = missing_items(plan, report)
        report["fallbacks"] = len(expected - verified)
        for edit in report["layout_patches"]:
            item = items[edit["target_id"]]
            box = item["text_bbox_mm"]
            outline = report["view_bounds_readback_mm"][item["view_id"]]
            sides = observed_sides(box, outline)
            if edit["action"] == "FLIP_QUADRANT":
                desired = edit["new_quadrant"]
                if (desired == "Radial" and not sides) or (desired != "Radial" and desired not in sides):
                    raise ValueError("Reopened {} text lies on {}, requested {}".format(edit["target_id"], sides, desired))
            edit.update(status="verified", final_position_mm=item["position_mm"],
                        text_bbox_mm=box, observed_sides=sides, quadrant=item["quadrant"])
        report["general_notes"] = reconcile_notes(part, plan)
        report["title_block"] = check_title(part, template_cells, context, plan)
        if report["errors"] or report["pending_review"] or report["missing_items"]:
            raise ValueError("Reopened PRT did not pass reconciliation")
        checkpoint("export")
        report["sheets"] = export_pdf(part, staged["output_pdf_path"])
    finally:
        print("NXDraw Build: closing reopened drawing", flush=True)
        close_part(part)
    for key, expected in hashes.items():
        if job_files.sha256(job[key]) != expected:
            raise RuntimeError("Protected input changed: " + key)
    for path, expected in dependencies.items():
        if job_files.sha256(path) != expected:
            raise RuntimeError("Protected assembly component changed: " + path)
    for path, expected in mtimes.items():
        if str(os.stat(path).st_mtime_ns) != expected:
            raise RuntimeError("Protected file modification time changed: " + path)
    report.update({"source_model_untouched": True, "status": "OK", "step": "reconciled",
                   "sha256": {k: job_files.sha256(staged[k]) for k in ("output_pdf_path", "output_dwg_path")}})
    job_files.write_json(staged["report_path"], report)
    return 0


def main():
    report = {"stage": "Build", "run_id": os.environ.get("NXDRAW_RUN_ID"),
              "status": "ERROR", "errors": [], "pending_review": [], "step": "preflight"}
    try:
        return run_build(job_files.read_json(os.environ["NX_DRAFTING_JOB_JSON"]), report)
    except Exception as exc:
        report["error"] = str(exc)
        report["errors"].append(str(exc))
        report["traceback"] = traceback.format_exc()
        verified = {key for key, row in report.get("annotation_items", {}).items() if row.get("status") == "verified"}
        verified.update(v["id"] for v in report.get("views_readback", []))
        if "missing_items" in report:
            report["missing_items"] = [key for key in report["missing_items"] if key not in verified]
            report["fallbacks"] = len(report["missing_items"])
        for edit in report.get("layout_patches", []):
            if edit.get("status") != "verified":
                item = report.get("annotation_items", {}).get(edit["target_id"], {})
                edit.update(status="unverified", reason=item.get("error", str(exc)))
        diagnostic = os.environ.get("NXDRAW_DIAGNOSTIC")
        if diagnostic:
            job_files.write_json(diagnostic, report)
        print(json.dumps(report, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
