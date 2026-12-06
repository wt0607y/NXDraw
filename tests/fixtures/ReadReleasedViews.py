"""Reopen a production release and measure its actual model/paper geometry."""

import math
import os
import sys
import traceback

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "skills", "nx-iso-drafting", "scripts"))


def run():
    import NXOpen
    import NXOpen.UF
    import NXOpen.Drawings
    from job_files import read_json, write_json, sha256
    from nx_compat import editing, item_id
    from nx_geom_map import ViewGeometry
    from nx_views import open_part, close_part, VIEW_ID

    job = read_json(os.environ["NX_VIEW_RELEASE_JOB"])
    output = os.environ["NX_VIEW_RELEASE_RESULT"]
    result = {"passed": False}
    try:
        ctx = read_json(job["context_path"])
        saved = read_json(job["report_path"])
        assert saved["status"] == "OK" and not saved["pending_review"] and not saved["errors"]
        assert len(saved["rendered_pages"]) == 2
        bore = next(
            f
            for f in ctx["features"]
            if f.get("is_internal") and abs((f.get("diameter_mm") or 0) - 24.0) < 0.001
        )
        part = open_part(NXOpen.Session.GetSession(), job["output_dwg_path"])
        uf = NXOpen.UF.UFSession.GetUFSession()
        centers = {}
        diameters = {}
        for sheet in part.DrawingSheets:
            sheet.Open()
            assert sheet.ProjectionAngle == NXOpen.Drawings.DrawingSheet.ProjectionAngleType.FirstAngle
            for view in sheet.GetDraftingViews():
                if not view.HasUserAttribute(VIEW_ID, NXOpen.NXObject.AttributeType.String, -1):
                    continue
                ident = view.GetStringUserAttribute(VIEW_ID, -1)
                point = view.GetDrawingReferencePoint()
                centers[ident] = [point.X, point.Y]
                if ident not in ("V_BORE", "V_DETAIL"):
                    continue
                curves = ViewGeometry(uf, view).candidates(bore, {})
                radii = [c["radius"] for c in curves if "radius" in c]
                observed = 2.0 * min(radii, key=lambda r: abs(r - 12.0))
                assert abs(observed - 24.0) < 0.0001
                p = bore["centroid_mm"]
                left = uf.View.MapModelToDrawing(view.Tag, [p[0] - observed / 2.0, p[1], p[2]])
                right = uf.View.MapModelToDrawing(view.Tag, [p[0] + observed / 2.0, p[1], p[2]])
                paper = math.hypot(left[0] - right[0], left[1] - right[1])
                assert abs(paper - (12.0 if ident == "V_BORE" else 48.0)) < 0.001
                dim_id = "D_09" if ident == "V_BORE" else "D_13"
                item = saved["annotation_items"][dim_id]
                (dimension,) = [dim for dim in part.Dimensions if item_id(dim) == dim_id]
                with editing(part.Dimensions.CreateRadialDimensionBuilder(dimension)) as builder:
                    style = builder.Style.DimensionStyle
                    if hasattr(style, "ShowAsReferenceDimension"):
                        reference = bool(style.ShowAsReferenceDimension)
                    else:
                        reference = bool(dimension.ReferenceDimensionFlag)
                assert reference == (ident == "V_DETAIL")
                assert abs(dimension.ComputedSize - observed) < 0.001
                assert (
                    item["view_id"] == ident
                    and abs(item["computed_size"] - 24.0) < 0.001
                    and item["actual_supports"]
                )
                diameters[ident] = {
                    "model_diameter_mm": observed,
                    "paper_diameter_mm": paper,
                    "dimension_value_mm": dimension.ComputedSize,
                    "reference_dimension": reference,
                    "associated_faces": item["associated_faces"],
                }
        assert centers["V_SIDE"][0] < centers["V_FRONT"][0] and centers["V_TOP"][1] < centers["V_FRONT"][1]
        assert abs(centers["V_SIDE"][1] - centers["V_FRONT"][1]) < 0.1
        assert abs(centers["V_TOP"][0] - centers["V_FRONT"][0]) < 0.1
        assert set(diameters) == {"V_BORE", "V_DETAIL"}
        result.update(
            {
                "passed": True,
                "sheet_view_centers_mm": centers,
                "bore": diameters,
                "verified_views": saved["views_readback"],
                "sheets": saved["sheets"],
                "file_sha256": {
                    k: sha256(job[k]) for k in ("output_dwg_path", "output_pdf_path", "output_png_path")
                },
            }
        )
        close_part(part)
    except Exception:
        result["error"] = traceback.format_exc()
    write_json(output, result)
    return result["passed"]


if __name__ == "__main__":
    if not run():
        raise RuntimeError("Independent production readback failed")
