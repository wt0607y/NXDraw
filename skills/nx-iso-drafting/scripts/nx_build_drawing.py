#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Stage 4: Multi-Version Siemens NX Open Master Model ISO GPS Drawing Builder
(nx_build_drawing.py)
- Strictly Python 3.6+ compatible, zero third-party deps.
- Compatible with NX 12 through NX 2606+ via runtime hasattr/try-except feature detection.
- Two-file Master Model workflow:
    1. Creates standalone <PartName>_dwg1.prt from 58图纸 A3 template
       (58A3-noviews-template.prt / 58A3-noviews-asm-template.prt).
    2. References source 3D model via MODEL Reference Set (source model remains strictly read-only).
    3. Preserves template title block and linked attributes untouched.
    4. Applies deterministic A3 auto-scale & First-Angle view placements (layout_and_scale.py).
    5. Turns OFF hidden lines & smooth edges; generates native Automatic Centerlines.
    6. Extracts real 2D DraftingCurves from each view and creates NATIVE NX Drafting Dimensions
       (Linear/Radial with tolerances, ISO fits, Envelope E, TED Basic box), NATIVE Datum Feature
       Symbols (A/B/C), NATIVE Feature Control Frames (0M / M / CZ / P), NATIVE Surface Finish
       symbols (Ra), and ISO 22081:2021 General Notes using 4-quadrant collision avoidance.
    7. Exports monochrome BlackOnWhite vector PDF + crisp 300-DPI PNG and verifies source model untouched.
"""

import json
import math
import os
import subprocess
import sys
import traceback
from typing import Any, Dict, List, Optional, Tuple


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from layout_and_scale import (  # noqa: E402
    QuadrantLayoutPlanner,
    Rect2D,
    compute_optimal_a3_scale_and_layout,
    load_profile,
    parse_scale
)


def create_master_model_drawing(
    session: Any,
    template_file: str,
    master_part_path: str,
    output_dwg_path: str,
    refset_name: str,
    overwrite: bool,
    report: Dict[str, Any]
) -> Tuple[Any, Any]:
    """
    Create a standalone Master Model drawing .prt from 58图纸 A3 template.
    Uses headless-safe OpenBaseDisplay(template) -> SaveAs(output_dwg_path) -> AddComponent(MODEL),
    which preserves 100% of the template title block & linked attributes across NX 12 ~ NX 2606+
    without triggering FileNew GUI callbacks in run_journal.exe.
    """
    import NXOpen  # type: ignore

    out_dir = os.path.dirname(output_dwg_path)
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)

    if os.path.isfile(output_dwg_path):
        if overwrite:
            try:
                os.remove(output_dwg_path)
            except Exception:
                pass
        if os.path.isfile(output_dwg_path):
            base, ext = os.path.splitext(output_dwg_path)
            idx = 2
            while os.path.isfile("{0}_v{1}{2}".format(base, idx, ext)):
                idx += 1
            output_dwg_path = "{0}_v{1}{2}".format(base, idx, ext)
            report.setdefault("warnings", []).append("Existing drawing preserved; writing to: {0}".format(output_dwg_path))

    # Open 58 A3 template read-only and immediately SaveAs to new drawing file (never mutates template!)
    dwg_part, load_st = session.Parts.OpenBaseDisplay(template_file)
    try:
        if load_st is not None:
            load_st.Dispose()
    except Exception:
        pass

    save_as_st = dwg_part.SaveAs(output_dwg_path)
    try:
        if save_as_st is not None:
            save_as_st.Dispose()
    except Exception:
        pass

    # Attach source 3D model as Master Model component using MODEL Reference Set
    base_pt = NXOpen.Point3d(0.0, 0.0, 0.0)
    orient = NXOpen.Matrix3x3()
    orient.Xx = 1.0
    orient.Xy = 0.0
    orient.Xz = 0.0
    orient.Yx = 0.0
    orient.Yy = 1.0
    orient.Yz = 0.0
    orient.Zx = 0.0
    orient.Zy = 0.0
    orient.Zz = 1.0
    part_name = os.path.splitext(os.path.basename(master_part_path))[0]

    # Try MODEL reference set first, fall back to Entire Part if model lacks MODEL refset
    master_comp = None
    for rs in (refset_name, "Entire Part", ""):
        try:
            master_comp, add_st = dwg_part.ComponentAssembly.AddComponent(
                master_part_path, rs, part_name, base_pt, orient, -1
            )
            try:
                if add_st is not None:
                    add_st.Dispose()
            except Exception:
                pass
            report["master_model_refset_used"] = rs or "default"
            break
        except Exception as exc:
            report.setdefault("warnings", []).append("AddComponent refset '{0}' fallback: {1}".format(rs, exc))

    if master_comp is None:
        raise RuntimeError("Failed to attach Master Model component: {0}".format(master_part_path))

    try:
        if master_comp.Prototype is not None:
            master_comp.Prototype.LoadFully()
    except Exception:
        pass

    report["output_dwg_path"] = output_dwg_path
    return dwg_part, master_comp


def ensure_drafting_app_and_sheet(session: Any, dwg_part: Any, scale_str: str, report: Dict[str, Any]) -> Any:
    """Open active template A3 sheet and configure scale & ISO First Angle (also updates 58 title block scale!)."""
    import NXOpen.Drawings  # type: ignore

    sheets = list(dwg_part.DrawingSheets)
    if not sheets:
        raise RuntimeError("A3 template contains no DrawingSheet. Verify 58A3-noviews-template.prt.")
    active_sheet = sheets[0]
    try:
        active_sheet.Open()
    except Exception:
        pass

    num, den, _ = parse_scale(scale_str)
    # SetParameters takes 6 args in NX 12~2606 (height, length, num, den, units, projAngle)
    # and automatically updates the 58图纸 title block's linked 比例 cell!
    scale_set = False
    try:
        active_sheet.SetParameters(
            float(active_sheet.Height),
            float(active_sheet.Length),
            float(num),
            float(den),
            NXOpen.Drawings.DrawingSheet.Unit.Millimeters,
            NXOpen.Drawings.DrawingSheet.ProjectionAngleType.FirstAngle
        )
        scale_set = True
    except Exception:
        pass

    if not scale_set:
        try:
            sheet_builder = dwg_part.DrawingSheets.DrawingSheetBuilder(active_sheet)
            try:
                sheet_builder.ScaleNumerator = float(num)
                sheet_builder.ScaleDenominator = float(den)
                if hasattr(sheet_builder, "ProjectionAngle"):
                    sheet_builder.ProjectionAngle = NXOpen.Drawings.DrawingSheetBuilder.SheetProjectionAngle.First
                sheet_builder.Commit()
            finally:
                sheet_builder.Destroy()
        except Exception as exc:
            report.setdefault("warnings", []).append("Sheet scale update note: {0}".format(exc))
    # Also sync 58 template scale via UF.Draw.SetDrawingScale if SetParameters didn't update title block
    try:
        if hasattr(dwg_part, "HasUserAttribute") and dwg_part.HasUserAttribute("比例", NXOpen.NXObject.AttributeType.String, -1):
            dwg_part.SetUserAttribute("比例", -1, scale_str, NXOpen.Update.Option.Now)
    except Exception:
        pass
    return active_sheet


def configure_view_cleanliness(view_builder: Any) -> None:
    """Force ISO drafting cleanliness: hidden lines OFF, smooth/tangent edges OFF."""
    import NXOpen.Preferences  # type: ignore
    try:
        style = view_builder.Style
        if hasattr(style, "ViewStyleHiddenLines"):
            style.ViewStyleHiddenLines.Hiddenline = NXOpen.Preferences.HiddenLineOption.Invisible
        if hasattr(style, "ViewStyleSmoothEdges"):
            style.ViewStyleSmoothEdges.SmoothEdge = False
    except Exception:
        pass


def map_direction_to_model_view_name(proj_dir: List[float], view_type: str) -> str:
    if view_type == "Isometric":
        return "ISOMETRIC"
    dx, dy, dz = float(proj_dir[0]), float(proj_dir[1]), float(proj_dir[2])
    ax, ay, az = abs(dx), abs(dy), abs(dz)
    if az >= ax and az >= ay:
        return "TOP" if dz >= 0 else "BOTTOM"
    if ay >= ax and ay >= az:
        return "FRONT" if dy >= 0 else "BACK"
    return "RIGHT" if dx >= 0 else "LEFT"


def add_automatic_centerlines(dwg_part: Any, views_dict: Dict[str, Any], report: Dict[str, Any]) -> None:
    """Apply native NX Automatic Centerlines to all orthogonal/section views."""
    try:
        cl_builder = dwg_part.Annotations.Centerlines.CreateAutomaticCenterlineBuilder()
        try:
            for vid, vobj in views_dict.items():
                if vid == "V_ISO":
                    continue
                try:
                    cl_builder.Views.Add(vobj)
                except Exception:
                    pass
            cl_builder.Commit()
            report["automatic_centerlines"] = True
        finally:
            cl_builder.Destroy()
    except Exception as exc:
        report.setdefault("warnings", []).append("AutomaticCenterline note: {0}".format(exc))


def set_placement_point(placement_prop: Any, work_view: Any, pt: Any) -> None:
    import NXOpen  # type: ignore
    try:
        placement_prop.SetValue(NXOpen.NXObject.Null, work_view, pt)
    except Exception:
        placement_prop.SetValue(NXOpen.NXObject.Null, NXOpen.View.Null, pt)


def set_origin_point(origin_builder: Any, work_view: Any, pt: Any) -> None:
    """
    Set annotation/dimension origin BEFORE Commit() so NX does not fall back to (0,0)
    and falsely trigger Narrow Dimension leader elbows!
    """
    import NXOpen  # type: ignore
    # Try Origin.SetValue first (required by LinearDimensionBuilder / RadialDimensionBuilder!)
    if hasattr(origin_builder, "Origin"):
        try:
            origin_builder.Origin.SetValue(NXOpen.NXObject.Null, work_view, pt)
        except Exception:
            try:
                origin_builder.Origin.SetValue(NXOpen.NXObject.Null, NXOpen.View.Null, pt)
            except Exception:
                pass
    if hasattr(origin_builder, "OriginPoint"):
        try:
            origin_builder.OriginPoint = pt
        except Exception:
            pass


def create_views_from_plan(
    dwg_part: Any,
    master_comp: Any,
    plan: Dict[str, Any],
    layout: Dict[str, Any],
    report: Dict[str, Any]
) -> Dict[str, Any]:
    """Create Base, Projected, Section, Detail, and Isometric views at deterministic A3 coordinates."""
    import NXOpen  # type: ignore
    import NXOpen.Drawings  # type: ignore

    created_views = {}  # type: Dict[str, Any]
    placements = layout.get("view_placements", {})
    sheet_num, sheet_den, _ = parse_scale(plan["sheet_scale"])

    master_proto = master_comp.Prototype if master_comp is not None else dwg_part
    model_views_by_name = {}  # type: Dict[str, Any]
    try:
        for mv in master_proto.ModelingViews:
            model_views_by_name[mv.Name.upper()] = mv
    except Exception:
        pass

    for vdef in plan.get("views", []):
        vid = vdef["view_id"]
        vtype = vdef["type"]
        vp = placements.get(vid, {})
        cx, cy = vp.get("center_mm", [130.0, 195.0])
        pt = NXOpen.Point3d(float(cx), float(cy), 0.0)

        v_scale_str = vdef.get("local_scale") if (vtype == "Detail" and vdef.get("local_scale")) else plan["sheet_scale"]
        v_num, v_den, _ = parse_scale(v_scale_str)
        if vtype == "Isometric":
            # Keep isometric view visually balanced (~0.6x of sheet scale)
            v_num, v_den = v_num * 0.65, v_den

        try:
            if vtype in ("Front", "Isometric") or (vtype in ("Side", "Top") and not vdef.get("parent_view_id")):
                bv = dwg_part.DraftingViews.CreateBaseViewBuilder(NXOpen.Drawings.BaseView.Null)
                try:
                    mv_name = map_direction_to_model_view_name(vdef.get("projection_direction", [0, 0, 1]), vtype)
                    target_mv = model_views_by_name.get(mv_name) or model_views_by_name.get("FRONT") or model_views_by_name.get("TOP")
                    if target_mv is not None and hasattr(bv, "SelectModelView"):
                        bv.SelectModelView.SelectedView = target_mv
                    if hasattr(bv, "Scale"):
                        bv.Scale.Numerator = float(v_num)
                        bv.Scale.Denominator = float(v_den)
                    set_placement_point(bv.Placement.Placement, dwg_part.Views.WorkView, pt)
                    configure_view_cleanliness(bv)
                    view_obj = bv.Commit()
                    created_views[vid] = view_obj
                finally:
                    bv.Destroy()

            elif vtype in ("Side", "Top") and vdef.get("parent_view_id") in created_views:
                pv = dwg_part.DraftingViews.CreateProjectedViewBuilder(NXOpen.Drawings.ProjectedView.Null)
                try:
                    pv.Parent.View.Value = created_views[vdef["parent_view_id"]]
                    set_placement_point(pv.Placement.Placement, dwg_part.Views.WorkView, pt)
                    if hasattr(pv, "Style") and hasattr(pv.Style, "ViewStyleGeneral"):
                        try:
                            pv.Style.ViewStyleGeneral.Scale.Numerator = float(sheet_num)
                            pv.Style.ViewStyleGeneral.Scale.Denominator = float(sheet_den)
                        except Exception:
                            pass
                    configure_view_cleanliness(pv)
                    view_obj = pv.Commit()
                    created_views[vid] = view_obj
                finally:
                    pv.Destroy()

            elif vtype in ("Section", "HalfSection"):
                bv = dwg_part.DraftingViews.CreateBaseViewBuilder(NXOpen.Drawings.BaseView.Null)
                try:
                    mv_name = map_direction_to_model_view_name(vdef.get("projection_direction", [1, 0, 0]), "Side")
                    target_mv = model_views_by_name.get(mv_name) or model_views_by_name.get("RIGHT")
                    if target_mv is not None and hasattr(bv, "SelectModelView"):
                        bv.SelectModelView.SelectedView = target_mv
                    if hasattr(bv, "Scale"):
                        bv.Scale.Numerator = float(sheet_num)
                        bv.Scale.Denominator = float(sheet_den)
                    set_placement_point(bv.Placement.Placement, dwg_part.Views.WorkView, pt)
                    configure_view_cleanliness(bv)
                    view_obj = bv.Commit()
                    created_views[vid] = view_obj
                finally:
                    bv.Destroy()

            elif vtype == "Detail":
                parent_v = created_views.get(vdef.get("parent_view_id")) or (list(created_views.values())[0] if created_views else None)
                if parent_v is not None and hasattr(dwg_part.DraftingViews, "CreateDetailViewBuilder"):
                    db = dwg_part.DraftingViews.CreateDetailViewBuilder(NXOpen.Drawings.DetailView.Null)
                    try:
                        db.Parent.View.Value = parent_v
                        if hasattr(db, "Scale"):
                            db.Scale.Numerator = float(v_num)
                            db.Scale.Denominator = float(v_den)
                        set_placement_point(db.Placement.Placement, dwg_part.Views.WorkView, pt)
                        configure_view_cleanliness(db)
                        view_obj = db.Commit()
                        created_views[vid] = view_obj
                    finally:
                        db.Destroy()

            report.setdefault("views_created", []).append({
                "view_id": vid, "type": vtype, "scale": v_scale_str, "center_mm": [cx, cy]
            })
        except Exception as exc:
            report.setdefault("errors", []).append("Failed to create view '{0}': {1}".format(vid, exc))

    try:
        dwg_part.DraftingViews.UpdateViews(NXOpen.Drawings.DraftingViewCollection.ViewUpdateOption.All)
    except Exception:
        pass

    add_automatic_centerlines(dwg_part, created_views, report)
    return created_views


def analyze_view_curves(uf: Any, view_obj: Any, sheet_scale_factor: float) -> Dict[str, Any]:
    """
    Inspect real 2D DraftingCurves inside an updated NX DraftingView to obtain:
    - Exact 2D bounding box in sheet coordinates
    - Horizontal & vertical line segments (sorted by X / Y for silhouette & step linear dims)
    - Full circles / arcs (sorted by radius & center for hole diameter & hole-pattern TED dims)
    """
    lines_h = []  # type: List[Dict[str, Any]]
    lines_v = []  # type: List[Dict[str, Any]]
    circles = []  # type: List[Dict[str, Any]]
    xmin, ymin, xmax, ymax = 1e9, 1e9, -1e9, -1e9

    try:
        visible_objs = view_obj.AskVisibleObjects()
    except Exception:
        visible_objs = []

    for obj in visible_objs:
        tag = getattr(obj, "Tag", 0)
        if not tag:
            continue
        # Map curve geometry to drawing sheet space via AskViewBorders / MapModelToDrawing
        try:
            ctype, _subtype = uf.Obj.AskTypeAndSubtype(tag)
        except Exception:
            continue

        # Line type = 3 (UF_line_type), Arc/Circle type = 5 (UF_circle_type)
        if ctype == 3:
            try:
                ldata = uf.Curve.AskLineData(tag)
                p1_m = list(ldata.StartPoint)
                p2_m = list(ldata.EndPoint)
                p1 = list(uf.View.MapModelToDrawing(view_obj.Tag, p1_m))
                p2 = list(uf.View.MapModelToDrawing(view_obj.Tag, p2_m))
                x1, y1 = float(p1[0]), float(p1[1])
                x2, y2 = float(p2[0]), float(p2[1])
                xmin, xmax = min(xmin, x1, x2), max(xmax, x1, x2)
                ymin, ymax = min(ymin, y1, y2), max(ymax, y1, y2)
                length = math.hypot(x2 - x1, y2 - y1)
                if length < 0.3:
                    continue
                if abs(y2 - y1) < 0.08:
                    lines_h.append({"obj": obj, "y": (y1 + y2) / 2.0, "x1": min(x1, x2), "x2": max(x1, x2), "len": length, "mid": [(x1 + x2) / 2.0, (y1 + y2) / 2.0]})
                elif abs(x2 - x1) < 0.08:
                    lines_v.append({"obj": obj, "x": (x1 + x2) / 2.0, "y1": min(y1, y2), "y2": max(y1, y2), "len": length, "mid": [(x1 + x2) / 2.0, (y1 + y2) / 2.0]})
            except Exception:
                pass
        elif ctype == 5:
            try:
                adata = uf.Curve.AskArcData(tag)
                # Center in arc CSYS -> map to absolute -> drawing
                center_abs = list(uf.Csys.MapPoint(
                    NXOpen_UF_CONST_ARC_TO_ABS(uf), adata.ArcCenter, adata.MatrixTag
                )) if False else None
                # Safer cross-version approach: use DraftingCurve / Arc properties directly
                if hasattr(obj, "CenterPoint"):
                    cp = obj.CenterPoint
                    center_m = [cp.X, cp.Y, cp.Z]
                    r_model = float(getattr(obj, "Radius", adata.Radius))
                else:
                    # Fallback: use curve endpoints via uf.ModlGeneral.AskBoundingBox on drafting curve
                    bb = uf.ModlGeneral.AskBoundingBox(tag)
                    center_m = [(bb[0] + bb[3]) / 2.0, (bb[1] + bb[4]) / 2.0, (bb[2] + bb[5]) / 2.0]
                    r_model = float(adata.Radius)
                p_dwg = list(uf.View.MapModelToDrawing(view_obj.Tag, center_m))
                cx, cy = float(p_dwg[0]), float(p_dwg[1])
                r_dwg = r_model * sheet_scale_factor
                xmin, xmax = min(xmin, cx - r_dwg), max(xmax, cx + r_dwg)
                ymin, ymax = min(ymin, cy - r_dwg), max(ymax, cy + r_dwg)
                span_rad = abs(float(adata.EndAngle) - float(adata.StartAngle))
                circles.append({
                    "obj": obj, "cx": cx, "cy": cy,
                    "r_dwg": r_dwg, "diam_model": round(r_model * 2.0, 3),
                    "is_full": span_rad >= (2.0 * math.pi - 0.15)
                })
            except Exception:
                pass

    # Prefer exact NX view border (minus 6.35mm NX border margin) for rock-solid sheet bbox
    bbox = None
    try:
        vb = list(uf.Draw.AskViewBorders(view_obj.Tag))
        if len(vb) == 4 and vb[2] > vb[0] and vb[3] > vb[1]:
            pad = min(6.35, (vb[2] - vb[0]) * 0.08, (vb[3] - vb[1]) * 0.08)
            bbox = Rect2D(vb[0] + pad, vb[1] + pad, vb[2] - pad, vb[3] - pad)
    except Exception:
        pass
    if bbox is None and xmax > xmin:
        bbox = Rect2D(xmin, ymin, xmax, ymax)
    return {
        "bbox": bbox,
        "lines_h": lines_h,
        "lines_v": lines_v,
        "circles": circles
    }


def NXOpen_UF_CONST_ARC_TO_ABS(uf: Any) -> int:
    return 1


def apply_dim_style(dim_builder: Any, dim: Dict[str, Any]) -> None:
    """
    Configure native NX DimensionStyle for normal ISO dimensions (NEVER narrow elbow style!),
    filled solid arrowheads, ISO fits, Envelope E, TED Basic box, Reference ().
    """
    import NXOpen.Annotations  # type: ignore

    dstyle = dim_builder.Style.DimensionStyle
    # 1. For LINEAR dims only: disable Narrow Dimension mode & center text between arrows!
    #    (NEVER set TextCentered=True on Radial/Hole dims — that snaps hole callouts onto the circle center!)
    is_radial_dim = dim.get("dim_type") in ("Diameter", "Thread", "Radius", "PCD")
    if not is_radial_dim:
        try:
            if hasattr(dstyle, "NarrowDisplayType") and hasattr(NXOpen.Annotations, "NarrowDisplayOption"):
                dstyle.NarrowDisplayType = NXOpen.Annotations.NarrowDisplayOption.NotSet
        except Exception:
            pass
        try:
            if hasattr(dstyle, "TextCentered"):
                dstyle.TextCentered = True
        except Exception:
            pass
        try:
            if hasattr(dstyle, "LineBetweenArrows"):
                dstyle.LineBetweenArrows = True
        except Exception:
            pass
    else:
        try:
            if hasattr(dstyle, "TextCentered"):
                dstyle.TextCentered = False
        except Exception:
            pass
    try:
        if hasattr(dim_builder.Style, "LineArrowStyle"):
            las = dim_builder.Style.LineArrowStyle
            if hasattr(las, "FirstArrowType"):
                las.FirstArrowType = NXOpen.Annotations.ArrowheadType.FilledArrow
            if hasattr(las, "SecondArrowType"):
                las.SecondArrowType = NXOpen.Annotations.ArrowheadType.FilledArrow
    except Exception:
        pass
    if dim.get("is_ted"):
        try:
            dstyle.ToleranceType = NXOpen.Annotations.ToleranceType.Basic
        except Exception:
            pass
    elif dim.get("is_reference"):
        try:
            dstyle.ReferenceDimension = True
        except Exception:
            pass
    elif dim.get("iso_fit_code"):
        fit = str(dim["iso_fit_code"])
        # Only set LimitAndFit for ISO 286 fits like H7, g6, k5 (not thread class 6H)
        if dim.get("dim_type") != "Thread" and len(fit) >= 2 and fit[0].isalpha():
            try:
                dstyle.ToleranceType = NXOpen.Annotations.ToleranceType.LimitAndFit
                dstyle.LimitFitDeviation = fit[0]
                dstyle.LimitFitGrade = int(fit[1:])
            except Exception:
                pass
    elif dim.get("upper_tol") is not None and dim.get("lower_tol") is not None:
        u = float(dim["upper_tol"])
        l = float(dim["lower_tol"])
        try:
            if abs(u + l) < 1e-9 and u > 0:
                dstyle.ToleranceType = NXOpen.Annotations.ToleranceType.BilateralOneLine
                dstyle.UpperToleranceMetric = u
            else:
                dstyle.ToleranceType = NXOpen.Annotations.ToleranceType.BilateralTwoLines
                dstyle.UpperToleranceMetric = u
                dstyle.LowerToleranceMetric = l
        except Exception:
            pass

    # Appended text (count prefix, thread spec, Envelope E)
    before = []
    after = []
    if dim.get("count_prefix") and int(dim["count_prefix"]) > 1:
        before.append("{0}x".format(int(dim["count_prefix"])))
    if dim.get("dim_type") == "Thread":
        spec = "M{0:g}".format(float(dim["nominal"]))
        if dim.get("iso_fit_code"):
            spec += "-" + str(dim["iso_fit_code"])
        # Suppress diameter symbol before M thread callout!
        if hasattr(dim_builder.Style, "RadialStyle"):
            try:
                dim_builder.Style.RadialStyle.DiameterSymbolType = NXOpen.Annotations.DiameterSymbol.UserDefined
                dim_builder.Style.RadialStyle.DiameterSymbol = ""
            except Exception:
                pass
        try:
            dstyle.OverrideDimensionText = True
            dstyle.SetOverriddenDimensionText([("".join(before) + spec)])
            before = []
        except Exception:
            after.append(" ({0})".format(spec))
    if dim.get("modifier") == "E":
        after.append(" (E)")

    # Keep radial/hole callout text horizontal for crisp ISO readability
    if dim.get("dim_type") in ("Diameter", "Thread", "PCD", "Radius"):
        try:
            dstyle.Orientation = NXOpen.Annotations.TextOrientation.Horizontal
        except Exception:
            pass

    try:
        if before:
            dim_builder.AppendedText.SetBefore(before)
        if after:
            dim_builder.AppendedText.SetAfter(after)
    except Exception:
        pass


def create_native_linear_dim(
    dwg_part: Any,
    view_obj: Any,
    obj1: Any,
    pt1_xy: List[float],
    obj2: Any,
    pt2_xy: List[float],
    origin_xy: Tuple[float, float],
    orientation: str,
    dim: Dict[str, Any]
) -> Any:
    """
    Create a real associative NX Linear Dimension with normal centered straight dimension line
    (no narrow-dimension elbow!). Snaps origin along the measured axis to the exact midpoint
    between pt1 and pt2 so NX keeps text centered cleanly between arrows.
    """
    import NXOpen  # type: ignore
    import NXOpen.Annotations  # type: ignore

    ox, oy = float(origin_xy[0]), float(origin_xy[1])
    if orientation == "Horizontal":
        ox = (float(pt1_xy[0]) + float(pt2_xy[0])) / 2.0
    elif orientation == "Vertical":
        oy = (float(pt1_xy[1]) + float(pt2_xy[1])) / 2.0

    lb = dwg_part.Dimensions.CreateLinearDimensionBuilder(NXOpen.Annotations.Dimension.Null)
    try:
        if orientation == "Horizontal":
            lb.Measurement.Method = NXOpen.Annotations.DimensionMeasurementBuilder.MeasurementMethod.Horizontal
        elif orientation == "Vertical":
            lb.Measurement.Method = NXOpen.Annotations.DimensionMeasurementBuilder.MeasurementMethod.Vertical

        lb.FirstAssociativity.SetValue(
            NXOpen.InferSnapType.SnapType.Exist, obj1, view_obj,
            NXOpen.Point3d(float(pt1_xy[0]), float(pt1_xy[1]), 0.0),
            NXOpen.NXObject.Null, NXOpen.View.Null, NXOpen.Point3d(0.0, 0.0, 0.0)
        )
        lb.SecondAssociativity.SetValue(
            NXOpen.InferSnapType.SnapType.Exist, obj2, view_obj,
            NXOpen.Point3d(float(pt2_xy[0]), float(pt2_xy[1]), 0.0),
            NXOpen.NXObject.Null, NXOpen.View.Null, NXOpen.Point3d(0.0, 0.0, 0.0)
        )
        apply_dim_style(lb, dim)
        if hasattr(lb, "IsAutoplaced"):
            try:
                lb.IsAutoplaced = False
            except Exception:
                pass
        if hasattr(lb.Origin, "SetInferRelativeToGeometry"):
            try:
                lb.Origin.SetInferRelativeToGeometry(False)
            except Exception:
                pass
        pt_origin = NXOpen.Point3d(ox, oy, 0.0)
        set_origin_point(lb.Origin, dwg_part.Views.WorkView, pt_origin)
        committed = lb.Commit()
        if committed is not None and hasattr(committed, "AnnotationOrigin"):
            try:
                committed.AnnotationOrigin = pt_origin
            except Exception:
                pass
        return committed
    finally:
        lb.Destroy()


def map_dwg_to_model_pt(uf: Any, view_obj: Any, xy: List[float]) -> Any:
    """Convert a 2D drawing sheet point [x, y] into 3D model space Point3d for NX Leader.SetValue."""
    import NXOpen  # type: ignore
    try:
        m_pt = list(uf.View.MapDrawingToModel(view_obj.Tag, [float(xy[0]), float(xy[1])]))
        return NXOpen.Point3d(float(m_pt[0]), float(m_pt[1]), float(m_pt[2]))
    except Exception:
        return NXOpen.Point3d(float(xy[0]), float(xy[1]), 0.0)


def create_native_radial_dim(
    dwg_part: Any,
    view_obj: Any,
    circle_obj: Any,
    pt_xy: List[float],
    origin_xy: Tuple[float, float],
    dim: Dict[str, Any]
) -> Any:
    """Create a real associative NX Diameter / Hole Dimension with horizontal callout text outside the view."""
    import NXOpen  # type: ignore
    import NXOpen.Annotations  # type: ignore

    rb = dwg_part.Dimensions.CreateRadialDimensionBuilder(NXOpen.Annotations.Dimension.Null)
    try:
        if hasattr(rb, "IsHoleStyle"):
            rb.IsHoleStyle = True
        rb.FirstAssociativity.SetValue(
            NXOpen.InferSnapType.SnapType.Exist, circle_obj, view_obj,
            NXOpen.Point3d(float(pt_xy[0]), float(pt_xy[1]), 0.0),
            NXOpen.NXObject.Null, NXOpen.View.Null, NXOpen.Point3d(0.0, 0.0, 0.0)
        )
        apply_dim_style(rb, dim)
        if hasattr(rb, "IsAutoplaced"):
            try:
                rb.IsAutoplaced = False
            except Exception:
                pass
        if hasattr(rb.Origin, "SetInferRelativeToGeometry"):
            try:
                rb.Origin.SetInferRelativeToGeometry(False)
            except Exception:
                pass
        pt_origin = NXOpen.Point3d(float(origin_xy[0]), float(origin_xy[1]), 0.0)
        # Note: For RadialDimensionBuilder, set OriginPoint only (calling Origin.SetValue locks it to hole center!)
        if hasattr(rb.Origin, "OriginPoint"):
            rb.Origin.OriginPoint = pt_origin
        committed = rb.Commit()
        if committed is not None and hasattr(committed, "AnnotationOrigin"):
            try:
                committed.AnnotationOrigin = pt_origin
            except Exception:
                pass
        return committed
    finally:
        rb.Destroy()


def create_native_datum_symbol(
    uf: Any,
    dwg_part: Any,
    view_obj: Any,
    target_obj: Any,
    anchor_xy: List[float],
    origin_xy: Tuple[float, float],
    label: str
) -> Any:
    """
    Create a real native NX ISO Datum Feature Symbol:
    - Filled datum triangle with FLAT BASE flush on surface (FilledDatum / FilledDatumArrow)
    - Origin.Anchor = MidCenter (4) so stem connects cleanly to CENTER of the datum box (not its corner/side!)
    """
    import NXOpen  # type: ignore
    import NXOpen.Annotations  # type: ignore

    null_arg = getattr(NXOpen.Annotations, "GdtDatum", getattr(NXOpen.Annotations, "Datum", None))
    null_val = null_arg.Null if null_arg is not None else None
    db = dwg_part.Annotations.Datums.CreateDraftingDatumFeatureSymbolBuilder(null_val)
    try:
        if hasattr(db, "Letter"):
            db.Letter = label

        # Set Anchor = MidCenter (4) so stem meets the center of box [A]/[B]/[C]
        try:
            db.Origin.Anchor = NXOpen.Annotations.OriginBuilder.AlignmentPosition.MidCenter
        except Exception:
            pass

        ld = dwg_part.Annotations.CreateLeaderData()
        ld.Leader.SetValue(target_obj, view_obj, map_dwg_to_model_pt(uf, view_obj, anchor_xy))
        db.Leader.Leaders.Append(ld)

        # CRITICAL NX 12~2606 RULE: Set LeaderType.ValueOf(4) (Datum base-on-surface terminator)
        # + FilledDatum (17) + LeaderSide.ValueOf(1/2) on the ENUM CLASS (not MemberType)!
        try:
            ld.TerminatorType = NXOpen.Annotations.LeaderData.LeaderType.ValueOf(4)
        except Exception:
            pass
        try:
            ld.Arrowhead = NXOpen.Annotations.LeaderData.ArrowheadType.FilledDatum
        except Exception:
            try:
                ld.Arrowhead = NXOpen.Annotations.LeaderData.ArrowheadType.ValueOf(17)
            except Exception:
                pass
        try:
            ld.StubSide = NXOpen.Annotations.LeaderSide.ValueOf(1)
        except Exception:
            pass
        try:
            ld.StubSize = 0.0
        except Exception:
            pass
        try:
            if hasattr(db.Style, "LineArrowStyle"):
                las = db.Style.LineArrowStyle
                if hasattr(las, "FirstArrowType"):
                    las.FirstArrowType = NXOpen.Annotations.ArrowheadType.FilledDatumArrow
                if hasattr(las, "SecondArrowType"):
                    las.SecondArrowType = NXOpen.Annotations.ArrowheadType.FilledDatumArrow
                if hasattr(las, "LeaderOrientation"):
                    las.LeaderOrientation = NXOpen.Annotations.LeaderSide.ValueOf(2)
        except Exception:
            pass

        pt_origin = NXOpen.Point3d(float(origin_xy[0]), float(origin_xy[1]), 0.0)
        set_origin_point(db.Origin, dwg_part.Views.WorkView, pt_origin)
        committed = db.Commit()
        if committed is not None:
            try:
                lp = committed.GetLineAndArrowPreferences()
                lp.FirstArrowType = NXOpen.Annotations.ArrowheadType.FilledDatumArrow
                committed.SetLineAndArrowPreferences(lp)
            except Exception:
                pass
            if hasattr(committed, "AnnotationOrigin"):
                try:
                    committed.AnnotationOrigin = pt_origin
                except Exception:
                    pass
        return committed
    finally:
        db.Destroy()


def create_native_fcf(
    uf: Any,
    dwg_part: Any,
    view_obj: Any,
    target_obj: Any,
    anchor_xy: List[float],
    origin_xy: Tuple[float, float],
    gdt: Dict[str, Any],
    attach_leader: bool = True
) -> Any:
    """
    Create a real native NX Feature Control Frame:
    - For surface/edge FCFs (attach_leader=True): SOLID FILLED ARROW (FilledArrow) with short orthogonal leader!
    - For hole/FOS FCFs stacked directly under their callout dimension (attach_leader=False): leader_count=0!
    """
    import NXOpen  # type: ignore
    import NXOpen.Annotations  # type: ignore

    fb = dwg_part.Annotations.CreateDraftingFeatureControlFrameBuilder(NXOpen.Annotations.Gdt.Null)
    try:
        char_enum = NXOpen.Annotations.FeatureControlFrameBuilder.FcfCharacteristic
        char_map = {
            "Position": char_enum.Position,
            "Flatness": char_enum.Flatness,
            "Straightness": char_enum.Straightness,
            "Circularity": char_enum.Circularity,
            "Cylindricity": char_enum.Cylindricity,
            "Perpendicularity": char_enum.Perpendicularity,
            "Parallelism": char_enum.Parallelism,
            "Angularity": char_enum.Angularity,
            "Concentricity": char_enum.Concentricity,
            "Symmetry": char_enum.Symmetry,
            "Runout": char_enum.CircularRunout,
            "TotalRunout": char_enum.TotalRunout,
            "ProfileLine": char_enum.ProfileOfALine,
            "ProfileSurface": char_enum.ProfileOfASurface
        }
        fb.Characteristic = char_map.get(gdt["symbol"], char_enum.Position)

        try:
            if hasattr(fb.Style, "LineArrowStyle") and hasattr(fb.Style.LineArrowStyle, "FirstArrowType"):
                fb.Style.LineArrowStyle.FirstArrowType = NXOpen.Annotations.ArrowheadType.FilledArrow
        except Exception:
            pass

        data_b = None
        if fb.FeatureControlFrameDataList.Length > 0:
            data_b = fb.FeatureControlFrameDataList.FindItem(0)
        else:
            data_b = dwg_part.Annotations.CreateFeatureControlFrameDataBuilder(NXOpen.Annotations.FeatureControlFrameData.Null)
            fb.FeatureControlFrameDataList.Append(data_b)

        if gdt.get("diameter_zone") and hasattr(data_b, "ZoneShape"):
            data_b.ZoneShape = NXOpen.Annotations.FeatureControlFrameDataBuilder.ToleranceZoneShape.Diameter
        else:
            data_b.ZoneShape = NXOpen.Annotations.FeatureControlFrameDataBuilder.ToleranceZoneShape.NotSet

        data_b.ToleranceValue = "{0:g}".format(float(gdt["tolerance_value"]))

        if gdt.get("zone_modifier") == "M":
            data_b.MaterialModifier = NXOpen.Annotations.FeatureControlFrameDataBuilder.ToleranceMaterialModifier.MaximumMaterialCondition
        elif gdt.get("zone_modifier") == "L":
            data_b.MaterialModifier = NXOpen.Annotations.FeatureControlFrameDataBuilder.ToleranceMaterialModifier.LeastMaterialCondition
        else:
            data_b.MaterialModifier = NXOpen.Annotations.FeatureControlFrameDataBuilder.ToleranceMaterialModifier.NotSet

        if hasattr(data_b, "CommonZone"):
            data_b.CommonZone = bool(gdt.get("combined_zone", False))

        if gdt.get("projected_zone_height_mm") and hasattr(data_b, "Projected"):
            data_b.Projected = True
            if hasattr(data_b, "ProjectedValue"):
                data_b.ProjectedValue = "{0:g}".format(float(gdt["projected_zone_height_mm"]))

        datum_list = gdt.get("datums", [])
        datum_slots = ["PrimaryDatumReference", "SecondaryDatumReference", "TertiaryDatumReference"]
        for idx, dref in enumerate(datum_list[:3]):
            slot = getattr(data_b, datum_slots[idx], None)
            if slot is not None:
                slot.Letter = str(dref["label"])
                if dref.get("modifier") == "M":
                    slot.MaterialCondition = NXOpen.Annotations.DatumReferenceBuilder.DatumReferenceMaterialCondition.MaximumMaterialCondition
                elif dref.get("modifier") == "L":
                    slot.MaterialCondition = NXOpen.Annotations.DatumReferenceBuilder.DatumReferenceMaterialCondition.LeastMaterialCondition
                else:
                    slot.MaterialCondition = NXOpen.Annotations.DatumReferenceBuilder.DatumReferenceMaterialCondition.NotSet

        if attach_leader and target_obj is not None:
            ld = dwg_part.Annotations.CreateLeaderData()
            try:
                ld.Arrowhead = NXOpen.Annotations.LeaderData.ArrowheadType.FilledArrow
            except Exception:
                pass
            ld.Leader.SetValue(target_obj, view_obj, map_dwg_to_model_pt(uf, view_obj, anchor_xy))
            fb.Leader.Leaders.Append(ld)

        pt_origin = NXOpen.Point3d(float(origin_xy[0]), float(origin_xy[1]), 0.0)
        set_origin_point(fb.Origin, dwg_part.Views.WorkView, pt_origin)
        committed = fb.Commit()
        if committed is not None and hasattr(committed, "AnnotationOrigin"):
            try:
                committed.AnnotationOrigin = pt_origin
            except Exception:
                pass
        return committed
    finally:
        fb.Destroy()


def create_native_surface_finish(
    uf: Any,
    dwg_part: Any,
    view_obj: Any,
    target_obj: Any,
    anchor_xy: List[float],
    origin_xy: Tuple[float, float],
    ra_um: float
) -> Any:
    """Create a real native NX ISO Surface Finish symbol (Ra) with SOLID FILLED ARROWHEAD."""
    import NXOpen  # type: ignore
    import NXOpen.Annotations  # type: ignore

    sb = dwg_part.Annotations.DraftingSurfaceFinishSymbols.CreateDraftingSurfaceFinishBuilder(
        NXOpen.Annotations.DraftingSurfaceFinish.Null
    )
    try:
        # In ISO 1302:2002 / GB/T 131-2006 (standard 4), use ModifierMaterialRemovalRequired (with horizontal top bar) + field C!
        if hasattr(sb, "Finish"):
            try:
                sb.Finish = sb.FinishType.ModifierMaterialRemovalRequired
            except Exception:
                try:
                    sb.Finish = NXOpen.Annotations.DraftingSurfaceFinishBuilder.FinishType.ValueOf(4)
                except Exception:
                    pass
        if hasattr(sb, "C"):
            sb.C = "Ra{0:g}".format(float(ra_um))
        if hasattr(sb, "SingleRoughnessValue"):
            try:
                sb.SingleRoughnessValue = False
            except Exception:
                pass
        if target_obj is not None:
            ld = dwg_part.Annotations.CreateLeaderData()
            ld.Leader.SetValue(target_obj, view_obj, map_dwg_to_model_pt(uf, view_obj, anchor_xy))
            sb.Leader.Leaders.Append(ld)
            # Set SOLID FILLED ARROWHEAD AFTER SetValue & Append!
            try:
                ld.Arrowhead = NXOpen.Annotations.LeaderData.ArrowheadType.FilledArrow
            except Exception:
                pass
        try:
            if hasattr(sb.Style, "LineArrowStyle") and hasattr(sb.Style.LineArrowStyle, "FirstArrowType"):
                sb.Style.LineArrowStyle.FirstArrowType = NXOpen.Annotations.ArrowheadType.FilledArrow
        except Exception:
            pass

        pt_origin = NXOpen.Point3d(float(origin_xy[0]), float(origin_xy[1]), 0.0)
        set_origin_point(sb.Origin, dwg_part.Views.WorkView, pt_origin)
        committed = sb.Commit()
        if committed is not None:
            try:
                lp = committed.GetLineAndArrowPreferences()
                lp.FirstArrowType = NXOpen.Annotations.ArrowheadType.FilledArrow
                committed.SetLineAndArrowPreferences(lp)
            except Exception:
                pass
            if hasattr(committed, "AnnotationOrigin"):
                try:
                    committed.AnnotationOrigin = pt_origin
                except Exception:
                    pass
        return committed
    finally:
        sb.Destroy()


def format_gdt_fallback(gdt: Dict[str, Any]) -> str:
    sym_map = {
        "Position": "⌖", "Flatness": "⏥", "Straightness": "⏤", "Circularity": "○",
        "Cylindricity": "⌭", "Perpendicularity": "⊥", "Parallelism": "∥",
        "Angularity": "∠", "Concentricity": "◎", "Symmetry": "≡",
        "Runout": "↗", "TotalRunout": "⌰", "ProfileLine": "⌒", "ProfileSurface": "⌓"
    }
    sym = sym_map.get(gdt["symbol"], gdt["symbol"])
    zone = ("∅" if gdt.get("diameter_zone") else "") + "{0:g}".format(float(gdt["tolerance_value"]))
    if gdt.get("zone_modifier") == "M":
        zone += " Ⓜ"
    elif gdt.get("zone_modifier") == "L":
        zone += " Ⓛ"
    if gdt.get("combined_zone"):
        zone += " CZ"
    d_parts = [d["label"] + (" Ⓜ" if d.get("modifier") == "M" else "") for d in gdt.get("datums", [])]
    return "[{0} | {1} | {2}]".format(sym, zone, " | ".join(d_parts)) if d_parts else "[{0} | {1}]".format(sym, zone)


def sanitize_nx_note_text(line: str) -> str:
    """Convert Unicode symbols unsupported by NX Chinese stroke fonts into 100%-safe plain text."""
    s = line
    s = s.replace("±", "+/-")
    s = s.replace("°", "度")
    s = s.replace("∅", "D")
    s = s.replace("Ø", "D")
    s = s.replace("~", "-")
    s = s.replace("⌓", "")
    s = s.replace("|", "/")
    while "  " in s:
        s = s.replace("  ", " ")
    return s.strip()


def place_general_notes(dwg_part: Any, notes: List[str], profile: Dict[str, Any], report: Dict[str, Any]) -> None:
    """
    Replace template's legacy GB/T 1804/1184 technical note with clean ISO 8015 + ISO 22081:2021
    notes in general_notes_zone using NX-font-safe characters. Never touches title block!
    """
    import NXOpen  # type: ignore
    import NXOpen.Annotations  # type: ignore

    nz = profile["sheet_a3_mm"]["general_notes_zone"]
    origin = NXOpen.Point3d(float(nz["xmin"]) + 2.0, float(nz["ymax"]) - 4.0, 0.0)
    lines = ["技术要求："]
    for raw_n in notes:
        s = sanitize_nx_note_text(raw_n)
        if len(s) > 42 and "：" in s:
            parts = s.split("：", 1)
            lines.append(parts[0] + "：")
            lines.append("   " + parts[1].strip())
        else:
            lines.append(s)

    # Remove legacy GB/T 1804/1184 template technical note so there are no conflicting standards
    removed_legacy = False
    try:
        to_delete = []
        for note in dwg_part.Notes:
            txt = " ".join(list(note.GetText()))
            if "GB/T 1804" in txt or "GB/T 1184" in txt or ("技术要求" in txt and "ISO 22081" not in txt):
                to_delete.append(note)
        if to_delete:
            session = NXOpen.Session.GetSession()
            mark_id = session.SetUndoMark(NXOpen.Session.MarkVisibility.Invisible, "ReplaceLegacyNotes")
            session.UpdateManager.ClearErrorList()
            for old_n in to_delete:
                session.UpdateManager.AddToDeleteList(old_n)
            session.UpdateManager.DoUpdate(mark_id)
            removed_legacy = True
    except Exception as exc:
        report.setdefault("warnings", []).append("Legacy note delete note: {0}".format(exc))

    try:
        nb = dwg_part.Annotations.CreateDraftingNoteBuilder(NXOpen.Annotations.SimpleDraftingAid.Null)
        try:
            nb.Text.TextBlock.SetText(lines)
            if hasattr(nb.Style, "LetteringStyle"):
                ls = nb.Style.LetteringStyle
                try:
                    ls.GeneralTextSize = 2.6
                except Exception:
                    pass
                # Strictly LEFT-ALIGNED technical notes!
                try:
                    ls.HorizontalTextJustification = NXOpen.Annotations.TextJustification.Left
                except Exception:
                    pass
                try:
                    ls.AlignPosition = NXOpen.Annotations.AlignmentPosition.TopLeft
                except Exception:
                    pass
            set_origin_point(nb.Origin, dwg_part.Views.WorkView, origin)
            committed = nb.Commit()
            if committed is not None:
                try:
                    lp = committed.GetLetteringPreferences()
                    lp.HorizontalTextJustification = NXOpen.Annotations.TextJustification.Left
                    lp.AlignmentPosition = NXOpen.Annotations.AlignmentPosition.TopLeft
                    committed.SetLetteringPreferences(lp)
                except Exception:
                    pass
                if hasattr(committed, "AnnotationOrigin"):
                    try:
                        committed.AnnotationOrigin = origin
                    except Exception:
                        pass
            report["general_notes_placed"] = True
            report["legacy_notes_removed"] = removed_legacy
        finally:
            nb.Destroy()
    except Exception as exc:
        report.setdefault("warnings", []).append("General notes creation failed: {0}".format(exc))


def find_matching_span_pair(
    items: List[Dict[str, Any]],
    coord_key: str,
    target_span_dwg: float,
    tol: float = 1.5
) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Find a pair of 2D lines or circles whose separation along coord_key matches target_span_dwg."""
    best_pair = None
    best_err = tol
    n = len(items)
    for i in range(n):
        for j in range(i + 1, n):
            dist = abs(items[j][coord_key] - items[i][coord_key])
            err = abs(dist - target_span_dwg)
            if err < best_err:
                best_err = err
                best_pair = (items[i], items[j])
    return best_pair


def place_native_annotations(
    uf: Any,
    dwg_part: Any,
    created_views: Dict[str, Any],
    plan: Dict[str, Any],
    context: Dict[str, Any],
    layout: Dict[str, Any],
    profile: Dict[str, Any],
    patches: Optional[List[Dict[str, Any]]],
    report: Dict[str, Any]
) -> None:
    """
    Create real native NX Drafting Dimensions, Datum Feature Symbols, Feature Control Frames,
    and Surface Finish Symbols attached to real 2D projected curves, laid out via QuadrantLayoutPlanner.
    """
    import NXOpen  # type: ignore
    import NXOpen.Annotations  # type: ignore

    _, _, scale_factor = parse_scale(plan["sheet_scale"])
    sheet = profile["sheet_a3_mm"]
    sheet_bounds = Rect2D(
        sheet["margin_left"], sheet["margin_bottom"],
        sheet["width"] - sheet["margin_right"], sheet["height"] - sheet["margin_top"]
    )
    tb = sheet["title_block_obstacle"]
    nz = sheet["general_notes_zone"]
    base_obstacles = [
        Rect2D(tb["xmin"], tb["ymin"], tb["xmax"], tb["ymax"]).inflated(4.0),
        Rect2D(nz["xmin"], nz["ymin"], nz["xmax"], nz["ymax"]).inflated(3.0)
    ]

    feat_by_id = dict([(f["feat_id"], f) for f in context.get("features", [])])
    patch_by_id = dict([(str(p["target_id"]), p) for p in (patches or []) if p.get("target_id")])

    # Analyze real 2D curves in every created view
    view_geom = {}  # type: Dict[str, Dict[str, Any]]
    placements = layout.get("view_placements", {})
    for vid, vobj in created_views.items():
        g = analyze_view_curves(uf, vobj, scale_factor)
        view_geom[vid] = g
        # Update layout bbox with true measured 2D curve bounds when available
        if g["bbox"] is not None and vid in placements:
            placements[vid]["view_bbox_mm"] = g["bbox"].to_dict()

    planners = {}  # type: Dict[str, QuadrantLayoutPlanner]
    for vid, vp in placements.items():
        vb = vp["view_bbox_mm"]
        other_obs = [
            Rect2D(ovp["view_bbox_mm"]["xmin"], ovp["view_bbox_mm"]["ymin"], ovp["view_bbox_mm"]["xmax"], ovp["view_bbox_mm"]["ymax"]).inflated(5.0)
            for ovid, ovp in placements.items() if ovid != vid
        ]
        planners[vid] = QuadrantLayoutPlanner(
            Rect2D(vb["xmin"], vb["ymin"], vb["xmax"], vb["ymax"]),
            sheet_bounds,
            base_obstacles + other_obs
        )

    native_stats = {"dims_native": 0, "datums_native": 0, "fcfs_native": 0, "sf_native": 0, "fallbacks": 0}
    dim_objects_by_feat = {}  # type: Dict[str, Tuple[Any, Tuple[float, float]]]

    # Clamp fallback inside sheet usable bounds (never clip past A3 top/right/left/bottom borders!)
    def pick_pos(target_id: str, vid: str, ax: float, ay: float, w: float, h: float, quad: str) -> Tuple[float, float, str]:
        planner = planners.get(vid)
        if planner is None:
            return (ax, ay + 15.0, quad)
        patch = patch_by_id.get(target_id)
        if patch and patch.get("action") == "FLIP_QUADRANT" and patch.get("new_quadrant"):
            quad = str(patch["new_quadrant"])
        cx, cy, fq = planner.place(ax, ay, w, h, quad)
        if patch and patch.get("action") == "SHIFT":
            cx += float(patch.get("shift_dx_mm", 0.0))
            cy += float(patch.get("shift_dy_mm", 0.0))
        cx = max(sheet_bounds.xmin + w / 2.0 + 4.0, min(sheet_bounds.xmax - w / 2.0 - 4.0, cx))
        cy = max(sheet_bounds.ymin + h / 2.0 + 4.0, min(sheet_bounds.ymax - h / 2.0 - 4.0, cy))
        return (round(cx, 2), round(cy, 2), fq)

    # Track which features have a stacked hole FCF so we reserve space right below their hole callout!
    feats_with_dim_fcf = set([
        g["feat_id"] for g in plan.get("gdt_frames", []) if g.get("attach_target") == "DIMENSION_LINE"
    ])
    dim_meta_by_feat = {}  # type: Dict[str, Dict[str, Any]]

    # 1. Native Dimensions: place Linear/Envelope/CoordX/CoordY FIRST (clean nested tiers!),
    #    then Radial/Hole callouts (with extra reserved vertical room below for stacked FCFs!).
    def dim_sort_key(d: Dict[str, Any]) -> Tuple[int, float]:
        is_radial = 1 if d.get("dim_type") in ("Diameter", "Thread", "Radius", "PCD") else 0
        return (is_radial, float(d.get("nominal", 0.0)))

    radial_right_tier = 0
    for dim in sorted(plan.get("dimensions", []), key=dim_sort_key):
        did = dim["dim_id"]
        vid = dim["view_id"]
        fid = dim["feat_id"]
        vobj = created_views.get(vid)
        g = view_geom.get(vid)
        if vobj is None or g is None or g["bbox"] is None:
            continue

        dtype = dim["dim_type"]
        nom_dwg = float(dim["nominal"]) * scale_factor
        quad = dim.get("quadrant_hint") or ("Top" if dtype in ("CoordX", "Linear") else "Right")
        vcx, vcy = g["bbox"].center
        created_dim = None

        try:
            if dtype in ("Diameter", "Thread"):
                feat = feat_by_id.get(fid, {})
                target_d = float(feat.get("diameter_mm") or dim["nominal"])
                matching_c = [c for c in g["circles"] if abs(c["diam_model"] - target_d) <= 0.65]
                if not matching_c:
                    matching_c = sorted(g["circles"], key=lambda c: abs(c["diam_model"] - target_d))[:1]
                if matching_c:
                    has_stacked_fcf = fid in feats_with_dim_fcf
                    two_line_tol = (dim.get("upper_tol") is not None and dim.get("lower_tol") is not None and abs(float(dim["upper_tol"]) + float(dim["lower_tol"])) > 1e-9)
                    block_w = 64.0 if has_stacked_fcf else 36.0
                    block_h = 18.0 if has_stacked_fcf else 9.0
                    # Prefer top-left hole for Diameter (0M clearance) so it sits cleanly ABOVE top-left; top-right for threads
                    left_top = [item for item in matching_c if item["cx"] < vcx]
                    right_top = [item for item in matching_c if item["cx"] >= vcx]
                    if dtype == "Diameter" and left_top:
                        c = sorted(left_top, key=lambda item: (-item["cy"], item["cx"]))[0]
                        ox = max(g["bbox"].xmin + 36.0, min(vcx - 8.0, c["cx"] + 28.0))
                        oy = min(sheet_bounds.ymax - 7.0, g["bbox"].ymax + 34.0)
                    else:
                        pool = right_top if right_top else matching_c
                        c = sorted(pool, key=lambda item: (-item["cy"], -item["cx"]))[0]
                        ox = g["bbox"].xmax + 38.0
                        oy = min(sheet_bounds.ymax - 12.0, g["bbox"].ymax + 20.0 - radial_right_tier * 22.0)
                        radial_right_tier += 1
                    if vid in planners:
                        planners[vid].occupied.append(Rect2D(ox - 10.0, oy - block_h, ox + block_w, oy + 6.0))
                    created_dim = create_native_radial_dim(dwg_part, vobj, c["obj"], [c["cx"], c["cy"]], (ox, oy), dim)
                    dim_objects_by_feat[fid] = (created_dim, (ox, oy))
                    dim_meta_by_feat[fid] = {"pos": (ox, oy), "two_line": two_line_tol}
                    native_stats["dims_native"] += 1

            elif dtype in ("OverallEnvelope", "Linear", "Depth"):
                if quad in ("Top", "Bottom") and len(g["lines_v"]) >= 2:
                    pair = find_matching_span_pair(g["lines_v"], "x", nom_dwg, tol=max(2.0, nom_dwg * 0.04))
                    if pair is None:
                        vs = sorted(g["lines_v"], key=lambda l: l["x"])
                        pair = (vs[0], vs[-1])
                    mid_x = (pair[0]["x"] + pair[1]["x"]) / 2.0
                    h_w = 88.0 if dtype == "OverallEnvelope" else 24.0
                    ox, oy, _ = pick_pos(did, vid, mid_x, vcy, h_w, 8.0, quad)
                    created_dim = create_native_linear_dim(
                        dwg_part, vobj, pair[0]["obj"], pair[0]["mid"], pair[1]["obj"], pair[1]["mid"],
                        (mid_x, oy), "Horizontal", dim
                    )
                    dim_objects_by_feat[fid] = (created_dim, (mid_x, oy))
                    native_stats["dims_native"] += 1
                elif len(g["lines_h"]) >= 2:
                    pair = find_matching_span_pair(g["lines_h"], "y", nom_dwg, tol=max(1.2, nom_dwg * 0.06))
                    if pair is None:
                        hs = sorted(g["lines_h"], key=lambda l: l["y"])
                        pair = (hs[0], hs[-1])
                    mid_y = (pair[0]["y"] + pair[1]["y"]) / 2.0
                    v_quad = "Left" if (quad == "Left" and g["bbox"].xmin > 44.0) else "Right"
                    ox, oy, _ = pick_pos(did, vid, vcx, mid_y, 9.0, 22.0, v_quad)
                    created_dim = create_native_linear_dim(
                        dwg_part, vobj, pair[0]["obj"], pair[0]["mid"], pair[1]["obj"], pair[1]["mid"],
                        (ox, mid_y), "Vertical", dim
                    )
                    dim_objects_by_feat[fid] = (created_dim, (ox, mid_y))
                    native_stats["dims_native"] += 1

            elif dtype in ("CoordX", "CoordY"):
                feat = feat_by_id.get(fid, {})
                target_d = float(feat.get("diameter_mm") or 3.0)
                matching_c = [c for c in g["circles"] if abs(c["diam_model"] - target_d) <= 0.65]
                coord_key = "cx" if dtype == "CoordX" else "cy"
                orient = "Horizontal" if dtype == "CoordX" else "Vertical"
                pair = find_matching_span_pair(matching_c, coord_key, nom_dwg, tol=2.0)
                if pair is not None:
                    mid_x = (pair[0]["cx"] + pair[1]["cx"]) / 2.0
                    mid_y = (pair[0]["cy"] + pair[1]["cy"]) / 2.0
                    if orient == "Horizontal":
                        ox, oy, _ = pick_pos(did, vid, mid_x, mid_y, 24.0, 8.0, quad)
                        dim_pt = (mid_x, oy)
                    else:
                        v_quad = "Left" if (quad == "Left" and g["bbox"].xmin > 44.0) else "Right"
                        ox, oy, _ = pick_pos(did, vid, mid_x, mid_y, 9.0, 22.0, v_quad)
                        dim_pt = (ox, mid_y)
                    created_dim = create_native_linear_dim(
                        dwg_part, vobj, pair[0]["obj"], [pair[0]["cx"], pair[0]["cy"]],
                        pair[1]["obj"], [pair[1]["cx"], pair[1]["cy"]],
                        dim_pt, orient, dim
                    )
                    native_stats["dims_native"] += 1
        except Exception as exc:
            report.setdefault("warnings", []).append("Native dim '{0}' error: {1}".format(did, exc))

        if created_dim is None:
            native_stats["fallbacks"] += 1
            report.setdefault("warnings", []).append("Dim '{0}' ({1}={2}) had no matching 2D curve pair in '{3}'.".format(did, dtype, dim["nominal"], vid))

    # 2. Native Datum Feature Symbols (A, B, C): STRICTLY ORTHOGONAL short stub (vertical/horizontal) + FilledDatum triangle!
    for d in plan.get("datums", []):
        lbl = d["datum_label"]
        vid = d["view_id"]
        vobj = created_views.get(vid)
        g = view_geom.get(vid)
        if vobj is None or g is None or g["bbox"] is None:
            continue
        try:
            target_line = None
            anchor_pt = None
            origin_pt = None
            if lbl == "A" and g["lines_h"]:
                # Bottom datum face -> short VERTICAL stub straight DOWN
                target_line = sorted(g["lines_h"], key=lambda l: (l["y"], -l["len"]))[0]
                ax = max(target_line["x1"] + 6.0, min(target_line["x2"] - 6.0, g["bbox"].center[0] - 12.0))
                ay = target_line["y"]
                anchor_pt = [ax, ay]
                origin_pt = (ax, ay - 14.0)
            elif lbl == "B" and g["lines_h"]:
                # Top datum edge -> short VERTICAL stub straight UP (clear right of [234])
                target_line = sorted(g["lines_h"], key=lambda l: (-l["y"], -l["len"]))[0]
                ax = max(target_line["x1"] + 4.0, min(target_line["x2"] - 4.0, g["bbox"].xmax - 8.0))
                ay = target_line["y"]
                anchor_pt = [ax, ay]
                origin_pt = (ax, ay + 12.0)
            elif g["lines_v"]:
                # Left datum edge -> short HORIZONTAL stub straight LEFT (below vertical dim tiers)
                target_line = sorted(g["lines_v"], key=lambda l: (l["x"], -l["len"]))[0]
                ax = target_line["x"]
                ay = max(target_line["y1"] + 4.0, min(target_line["y2"] - 4.0, g["bbox"].ymin + 6.0))
                anchor_pt = [ax, ay]
                origin_pt = (ax - 14.0, ay)

            if target_line is not None and anchor_pt is not None and origin_pt is not None:
                create_native_datum_symbol(uf, dwg_part, vobj, target_line["obj"], anchor_pt, origin_pt, lbl)
                if vid in planners:
                    planners[vid].occupied.append(Rect2D(origin_pt[0] - 7.0, origin_pt[1] - 7.0, origin_pt[0] + 7.0, origin_pt[1] + 7.0))
                native_stats["datums_native"] += 1
        except Exception as exc:
            native_stats["fallbacks"] += 1
            report.setdefault("warnings", []).append("Native Datum '{0}' error: {1}".format(lbl, exc))

    # 3. Native Feature Control Frames (GD&T):
    #    - Hole / DIMENSION_LINE FCFs: stacked DIRECTLY underneath their callout dimension (leader_count=0)!
    #    - Surface / SURFACE_OR_EDGE FCFs: SOLID FILLED ARROW + strictly VERTICAL short leader stub!
    for gdt in plan.get("gdt_frames", []):
        gid = gdt["gdt_id"]
        vid = gdt["view_id"]
        fid = gdt["feat_id"]
        vobj = created_views.get(vid)
        g = view_geom.get(vid)
        if vobj is None or g is None or g["bbox"] is None:
            continue

        target_obj = None
        anchor_xy = list(g["bbox"].center)
        attach_leader = True

        if gdt["attach_target"] == "DIMENSION_LINE" and fid in dim_meta_by_feat:
            # Stack directly under hole callout with NO redundant leader!
            meta = dim_meta_by_feat[fid]
            dx, dy = meta["pos"]
            y_drop = 9.0 if meta.get("two_line") else 5.5
            ox, oy = dx, dy - y_drop
            attach_leader = False
        elif g["lines_h"]:
            if gdt["symbol"] == "Flatness":
                line = sorted(g["lines_h"], key=lambda l: (l["y"], -l["len"]))[0]
                ax = max(line["x1"] + 6.0, min(line["x2"] - 6.0, g["bbox"].center[0] + 18.0))
                ay = line["y"]
                target_obj = line["obj"]
                anchor_xy = [ax, ay]
                # Strictly VERTICAL short leader down from bottom face (right of Datum A)
                ox, oy = ax, ay - 14.0
            else:
                line = sorted(g["lines_h"], key=lambda l: (-l["y"], -l["len"]))[0]
                ax = max(line["x1"] + 6.0, min(line["x2"] - 6.0, g["bbox"].center[0] + 8.0))
                ay = line["y"]
                target_obj = line["obj"]
                anchor_xy = [ax, ay]
                # Strictly VERTICAL short leader up from top pad face
                ox, oy = ax, ay + 14.0
        else:
            ox, oy, _ = pick_pos(gid, vid, anchor_xy[0], anchor_xy[1], 44.0, 10.0, "Right")

        try:
            create_native_fcf(uf, dwg_part, vobj, target_obj, anchor_xy, (ox, oy), gdt, attach_leader=attach_leader)
            native_stats["fcfs_native"] += 1
        except Exception as exc:
            native_stats["fallbacks"] += 1
            report.setdefault("warnings", []).append("Native FCF '{0}' fallback ({1})".format(gid, exc))
            try:
                nb = dwg_part.Annotations.CreateDraftingNoteBuilder(NXOpen.Annotations.SimpleDraftingAid.Null)
                try:
                    nb.Text.TextBlock.SetText([format_gdt_fallback(gdt)])
                    set_origin_point(nb.Origin, dwg_part.Views.WorkView, NXOpen.Point3d(ox, oy, 0.0))
                    nb.Commit()
                finally:
                    nb.Destroy()
            except Exception:
                pass

    # 4. Native Surface Finish Symbols (Ra) placed cleanly on top & bottom horizontal faces of V_TOP
    for idx, sf in enumerate(plan.get("surface_finish", [])):
        fid = sf["feat_id"]
        ra = sf["ra_um"]
        target_vid = "V_TOP" if "V_TOP" in created_views else (list(created_views.keys())[0] if created_views else None)
        if target_vid and view_geom.get(target_vid) and view_geom[target_vid]["lines_h"]:
            g = view_geom[target_vid]
            if idx == 0:
                line = sorted(g["lines_h"], key=lambda l: (l["y"], -l["len"]))[0]
                ax = min(line["x2"] - 4.0, g["bbox"].xmax - 12.0)
                ay = line["y"]
                ox, oy = ax + 10.0, ay - 16.0
            else:
                line = sorted(g["lines_h"], key=lambda l: (-l["y"], -l["len"]))[0]
                ax = max(line["x1"] + 4.0, g["bbox"].xmin + 14.0)
                ay = line["y"]
                ox, oy = ax - 8.0, ay + 10.0
            try:
                create_native_surface_finish(uf, dwg_part, created_views[target_vid], line["obj"], [ax, ay], (ox, oy), ra)
                native_stats["sf_native"] += 1
            except Exception as exc:
                report.setdefault("warnings", []).append("SurfaceFinish '{0}' note: {1}".format(fid, exc))

    # Trigger NX update so moved AnnotationOrigin coordinates refresh before PDF export
    try:
        dwg_part.UpdateManager.DoUpdate(0)
    except Exception:
        pass
    report["native_annotation_stats"] = native_stats


def export_monochrome_pdf_and_png(
    dwg_part: Any,
    active_sheet: Any,
    output_pdf_path: Optional[str],
    output_png_path: Optional[str],
    report: Dict[str, Any]
) -> None:
    """Export pure-white monochrome BlackOnWhite vector PDF via PrintPDFBuilder (PNG rasterized post-NX)."""
    import NXOpen  # type: ignore

    if output_pdf_path:
        try:
            creator = getattr(dwg_part.PlotManager, "CreatePrintPdfbuilder", None) or getattr(dwg_part.PlotManager, "CreatePrintPDFbuilder", None)
            if creator is None:
                raise AttributeError("PlotManager has neither CreatePrintPdfbuilder nor CreatePrintPDFbuilder")
            pdf_b = creator()
            try:
                pdf_b.Filename = output_pdf_path
                pdf_b.Colors = NXOpen.PrintPDFBuilder.Color.BlackOnWhite
                pdf_b.Scale = 1.0
                if hasattr(pdf_b, "OutputText"):
                    pdf_b.OutputText = NXOpen.PrintPDFBuilder.OutputTextOption.Polylines
                pdf_b.SourceBuilder.SetSheets([active_sheet])
                pdf_b.Commit()
                report["output_pdf_path"] = output_pdf_path
            finally:
                pdf_b.Destroy()
        except Exception as exc:
            report.setdefault("warnings", []).append("PrintPDFBuilder failed: {0}".format(exc))
    if output_png_path:
        report["pending_png_path"] = output_png_path


def run_build(job: Dict[str, Any]) -> int:
    import NXOpen  # type: ignore
    import NXOpen.UF  # type: ignore

    master_part_path = job["master_part_path"]
    template_file = job["template_file"]
    output_dwg_path = job["output_dwg_path"]
    plan_path = job["plan_path"]
    context_path = job["context_path"]
    patches_path = job.get("patches_path")
    profile_path = job.get("profile_path")
    overwrite = bool(job.get("overwrite", False))

    if not os.path.isfile(master_part_path):
        raise FileNotFoundError("Master model not found: {0}".format(master_part_path))
    if not os.path.isfile(template_file):
        raise FileNotFoundError("58图纸 A3 template not found: {0}".format(template_file))

    source_mtime_before = os.path.getmtime(master_part_path)

    with open(plan_path, "r", encoding="utf-8") as fp:
        plan = json.load(fp)
    with open(context_path, "r", encoding="utf-8") as fp:
        context = json.load(fp)

    patches = None
    if patches_path and os.path.isfile(patches_path):
        with open(patches_path, "r", encoding="utf-8") as fp:
            pdata = json.load(fp)
            patches = pdata.get("layout_patches", pdata) if isinstance(pdata, dict) else pdata

    profile = load_profile(profile_path)
    layout = plan.get("sheet_layout")
    if not layout or not layout.get("view_placements"):
        layout = compute_optimal_a3_scale_and_layout(plan, context, profile)
        plan["sheet_scale"] = layout["sheet_scale"]

    report = {
        "stage": "Stage4_BuildDrawing",
        "status": "STARTED",
        "master_part_path": master_part_path,
        "template_file": template_file,
        "sheet_scale": plan["sheet_scale"],
        "warnings": [],
        "errors": []
    }  # type: Dict[str, Any]

    def flush_report(step_label: str) -> None:
        report["last_step"] = step_label
        if job.get("report_path"):
            with open(job["report_path"], "w", encoding="utf-8") as rfp:
                json.dump(report, rfp, ensure_ascii=False, indent=2)

    session = NXOpen.Session.GetSession()
    uf = NXOpen.UF.UFSession.GetUFSession()
    refset = profile.get("nx_discovery", {}).get("master_model_refset", "MODEL")

    flush_report("create_master_model_drawing")
    dwg_part, master_comp = create_master_model_drawing(
        session, template_file, master_part_path, output_dwg_path, refset, overwrite, report
    )
    flush_report("ensure_drafting_sheet")
    active_sheet = ensure_drafting_app_and_sheet(session, dwg_part, plan["sheet_scale"], report)
    flush_report("create_views")
    created_views = create_views_from_plan(dwg_part, master_comp, plan, layout, report)
    flush_report("place_general_notes")
    place_general_notes(dwg_part, plan.get("general_notes", []), profile, report)
    flush_report("place_native_annotations")
    place_native_annotations(uf, dwg_part, created_views, plan, context, layout, profile, patches, report)
    flush_report("save_dwg_only")

    # Save ONLY the standalone drawing .prt (NEVER save master_part_path!)
    save_status = dwg_part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
    try:
        if save_status is not None:
            save_status.Dispose()
    except Exception:
        pass

    flush_report("export_pdf")
    export_monochrome_pdf_and_png(
        dwg_part, active_sheet, job.get("output_pdf_path"), job.get("output_png_path"), report
    )

    try:
        dwg_part.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        pass

    source_mtime_after = os.path.getmtime(master_part_path)
    report["source_model_untouched"] = (abs(source_mtime_after - source_mtime_before) < 1e-6)
    if not report["source_model_untouched"]:
        report["errors"].append("CRITICAL: Source 3D model modification timestamp changed during drafting!")

    report["status"] = "OK" if len(report["errors"]) == 0 else "ERROR"
    flush_report("completed")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "OK" else 1


def main() -> int:
    job_path = os.environ.get("NX_DRAFTING_JOB_JSON")
    if not job_path or not os.path.isfile(job_path):
        raise RuntimeError("NX_DRAFTING_JOB_JSON environment variable must point to a valid job JSON file.")
    with open(job_path, "r", encoding="utf-8") as fp:
        job = json.load(fp)
    try:
        return run_build(job)
    except Exception as exc:
        err_report = {
            "stage": "Stage4_BuildDrawing",
            "status": "ERROR",
            "error": str(exc),
            "traceback": traceback.format_exc()
        }
        if job.get("report_path"):
            with open(job["report_path"], "w", encoding="utf-8") as rfp:
                json.dump(err_report, rfp, ensure_ascii=False, indent=2)
        print(json.dumps(err_report, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    main()
