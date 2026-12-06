"""NX journal: read NX_LINE_AUDIT_JOB, a JSON list of {build_job, result} paths."""

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "skills", "nx-iso-drafting", "scripts"))

from job_files import read_json, write_json
from nx_line_audit import (INTERIOR_MARGIN_MM, MINIMUM_CROSSING_MM, crossings, native_lines,
                           shift_clearance_criteria, shifted_text_clearances)


def audit(job_path):
    import NXOpen
    import NXOpen.UF
    from nx_annotation_text import native_basic_frames, self_text_hits, text_components
    from nx_annotations import _text_box
    from nx_compat import item_id
    from nx_sheets import section_letter_rows
    from nx_views import close_part, open_part, VIEW_ID

    job = read_json(job_path)
    report = read_json(job["report_path"])
    part = open_part(NXOpen.Session.GetSession(), job["output_dwg_path"])
    try:
        uf = NXOpen.UF.UFSession.GetUFSession()
        annotations = {}
        for group in (
            part.Dimensions,
            part.Annotations.Datums,
            part.Annotations.Fcfs,
            part.Gdts,
            part.Annotations.DraftingSurfaceFinishSymbols,
        ):
            for obj in group:
                ident = item_id(obj)
                if ident:
                    annotations[ident] = obj
        drawn = {}
        hits = []
        own_hits = []
        shifted_contacts = []
        shifted_ids = {p["target_id"] for p in report.get("layout_patches", []) if p["action"] == "SHIFT"}
        section_letters = {}
        for sheet in part.DrawingSheets:
            sheet.Open()
            views = {
                v.GetStringUserAttribute(VIEW_ID, -1)
                for v in sheet.GetDraftingViews()
                if v.HasUserAttribute(VIEW_ID, NXOpen.NXObject.AttributeType.String, -1)
            }
            rows = {}
            for ident, item in report["annotation_items"].items():
                if item["view_id"] not in views:
                    continue
                obj = annotations[ident]
                lines = native_lines(part, obj)
                rows[ident] = {
                    "text_bbox_mm": _text_box(uf, obj).to_dict(),
                    "lines": lines,
                    "frames": native_basic_frames(part, obj, lines),
                    "text_components": text_components(part, obj),
                    "is_dimension": isinstance(obj, NXOpen.Annotations.Dimension),
                    "parent_dimension": item.get("parent_dimension"),
                    "attachment_method": item.get("attachment_method"),
                }
                if item.get("iso_fit_code") and type(obj).__name__ != "HoleCalloutDimension":
                    rows[ident]["fit_readback"] = {
                        "size": obj.ComputedSize,
                        "fit": obj.LimitFitDeviation + str(obj.LimitFitGrade),
                    }
                if item.get("attachment_method") == "associative_origin" and item.get("parent_dimension"):
                    parent_id = item["parent_dimension"]
                    origin, _ = uf.Drf.AskAssociativeOrigin(obj.Tag)
                    rows[ident]["parent_origin_matches"] = (
                        origin.OriginType == NXOpen.UF.Drf.AssociativeOriginType.ORIGIN_OFFSET_FROM_TEXT
                        and origin.OffsetAnnotation == annotations[parent_id].Tag
                    )
                own_hits.extend(dict(h, id=ident, sheet=sheet.Name) for h in self_text_hits(part, obj))
            drawn[sheet.Name] = rows
            shifted_contacts.extend(dict(hit,sheet=sheet.Name) for hit in shifted_text_clearances(rows,shifted_ids))
            labels = section_letter_rows(part, uf, sheet.Tag)
            section_letters[sheet.Name] = labels
            all_rows = dict(rows)
            all_rows.update(labels)
            hits.extend(dict(hit, sheet=sheet.Name) for hit in crossings(all_rows))
        assert sum(len(items) for items in drawn.values()) == len(report["annotation_items"])
        return {
            "source_build_job": job_path,
            "passed": not hits and not own_hits and not shifted_contacts,
            "cross_annotation_passed": not hits,
            "interior_margin_mm": INTERIOR_MARGIN_MM,
            "minimum_length_mm": MINIMUM_CROSSING_MM,
            "intersections": hits,
            "own_text_intersections": own_hits,
            "shifted_text_clearance_failures": shifted_contacts,
            "shifted_text_clearance_criteria": shift_clearance_criteria(shifted_ids),
            "section_letter_geometry_mm": section_letters,
            "sheet_geometry_mm": drawn,
        }
    finally:
        close_part(part)


if __name__ == "__main__":
    for request in read_json(os.environ["NX_LINE_AUDIT_JOB"]):
        write_json(request["result"], audit(request["build_job"]))
