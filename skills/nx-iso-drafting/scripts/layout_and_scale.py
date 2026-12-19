#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Deterministic A3 Automatic Scale Calculator & Four-Quadrant Anti-Collision Layout Engine
(layout_and_scale.py)
- Strictly Python 3.6+ compatible, standard library only.
- Computes optimal A3 (420 x 297 mm) scale using ISO 5455 primary + allowed intermediate scales,
  avoiding the 58图纸 title block and general notes zones.
- Computes ISO First-Angle multi-view sheet placements and 4-quadrant collision-free annotation positions.
"""

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List, Optional, Tuple


def parse_scale(scale_str: str) -> Tuple[float, float, float]:
    parts = scale_str.split(":")
    num = float(parts[0])
    den = float(parts[1])
    return (num, den, num / den)


class Rect2D(object):
    def __init__(self, xmin: float, ymin: float, xmax: float, ymax: float) -> None:
        self.xmin = float(xmin)
        self.ymin = float(ymin)
        self.xmax = float(xmax)
        self.ymax = float(ymax)

    @property
    def width(self) -> float:
        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        return self.ymax - self.ymin

    @property
    def center(self) -> Tuple[float, float]:
        return ((self.xmin + self.xmax) / 2.0, (self.ymin + self.ymax) / 2.0)

    def inflated(self, pad: float) -> "Rect2D":
        return Rect2D(self.xmin - pad, self.ymin - pad, self.xmax + pad, self.ymax + pad)

    def intersects(self, other: "Rect2D") -> bool:
        return not (
            self.xmax <= other.xmin or self.xmin >= other.xmax
            or self.ymax <= other.ymin or self.ymin >= other.ymax
        )

    def to_dict(self) -> Dict[str, float]:
        return {
            "xmin": round(self.xmin, 2),
            "ymin": round(self.ymin, 2),
            "xmax": round(self.xmax, 2),
            "ymax": round(self.ymax, 2)
        }


def load_profile(profile_path: Optional[str] = None) -> Dict[str, Any]:
    path = profile_path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "drafting_profile.json")
    with open(path, encoding="utf-8") as fp:
        return json.load(fp)


def first_angle_offset(parent_direction, direction):
    """Return sheet-grid offset for a child viewed from the specified model-space side."""
    dx, dy, dz = parent_direction
    if abs(dz) >= max(abs(dx), abs(dy)):
        # NX TOP and BOTTOM both keep model +X to the right. BOTTOM reverses paper up.
        right = (1, 0, 0)
        up = (0, 1 if dz >= 0 else -1, 0)
    else:
        right = (-dy, dx, 0)  # screen right = model up x outward view normal
        up = (0, 0, 1)
    horizontal = sum(x*y for x, y in zip(right, direction))
    vertical = sum(x*y for x, y in zip(up, direction))
    if abs(horizontal) < 1e-8 and abs(vertical) < 1e-8:
        raise ValueError("Cannot project a child parallel to its parent direction")
    if abs(horizontal) >= abs(vertical):
        return (-1 if horizontal > 0 else 1, 0)
    return (0, -1 if vertical > 0 else 1)


def projected_view_size_mm(bbox_xyz: List[float], proj_dir: List[float]) -> Tuple[float, float]:
    """Return unscaled (width_mm, height_mm) of a 3D bounding box along an orthographic/isometric direction."""
    bx, by, bz = float(bbox_xyz[0]), float(bbox_xyz[1]), float(bbox_xyz[2])
    dx, dy, dz = abs(float(proj_dir[0])), abs(float(proj_dir[1])), abs(float(proj_dir[2]))
    if dz >= dx and dz >= dy and (dx + dy) < 1e-3:
        return (bx, by)
    if dx >= dy and dx >= dz and (dy + dz) < 1e-3:
        return (by, bz)
    if dy >= dx and dy >= dz and (dx + dz) < 1e-3:
        return (bx, bz)
    # The viewing direction alone does not specify roll. The model-box
    # diagonal bounds either paper axis for any saved oblique orientation.
    diag = math.sqrt(bx * bx + by * by + bz * bz)
    return (diag, diag)


def parts_list_zone(plan, profile):
    list_plan = plan.get("parts_list") or {}
    if not list_plan.get("enabled"):
        return None
    sheet = profile["sheet_a3_mm"]
    dims = sheet["parts_list"]
    height = dims["header_height_mm"] + max(len(plan.get("balloons",[])),1) * dims["row_height_mm"]
    y = sheet["height"]-sheet["margin_top"]-height if list_plan.get("anchor") == "TopRight" else dims["bottom_mm"]
    right = dims["right_mm"]
    return Rect2D(right-dims["width_mm"],y,right,y+height).inflated(3.)


def try_layout_views_on_a3(
    views: List[Dict[str, Any]],
    bbox_xyz: List[float],
    scale_factor: float,
    profile: Dict[str, Any],
    reserve_notes: bool = True,
    parts_list_box: Optional[Rect2D] = None
) -> Optional[Dict[str, Any]]:
    """
    Attempt to lay out main/section/top/side/detail/isometric views inside A3 usable border
    in ISO First-Angle arrangement without colliding with border, title block, or notes zone.
    """
    sheet = profile["sheet_a3_mm"]
    scales_cfg = profile["scales"]
    usable = Rect2D(
        sheet["margin_left"],
        sheet["margin_bottom"],
        sheet["width"] - sheet["margin_right"],
        sheet["height"] - sheet["margin_top"]
    )
    tb = sheet["title_block_obstacle"]
    nz = sheet["general_notes_zone"]
    obstacles = [
        Rect2D(tb["xmin"], tb["ymin"], tb["xmax"], tb["ymax"]).inflated(4.0)
    ]
    if reserve_notes:
        obstacles.append(Rect2D(nz["xmin"], nz["ymin"], nz["xmax"], nz["ymax"]).inflated(3.0))
    if parts_list_box:
        obstacles.append(parts_list_box)

    if not views:
        raise ValueError("At least one view is required.")

    def scaled_wh(view):
        if view["type"] == "Detail":
            if not view.get("local_scale") or not view.get("detail_radius_mm"):
                raise ValueError("Detail requires local_scale and detail_radius_mm.")
            diameter = 2.0 * float(view["detail_radius_mm"]) * parse_scale(view["local_scale"])[2]
            return diameter, diameter
        width, height = projected_view_size_mm(bbox_xyz, view["projection_direction"])
        factor = parse_scale(view["local_scale"])[2] if view.get("local_scale") else scale_factor
        return width * factor, height * factor

    def _finish_result(placements_map):
        total_geom_area = sum([
            (p["view_bbox_mm"]["xmax"] - p["view_bbox_mm"]["xmin"])
            * (p["view_bbox_mm"]["ymax"] - p["view_bbox_mm"]["ymin"])
            for p in placements_map.values()
        ])
        usable_net_area = usable.width * usable.height - (tb["xmax"] - tb["xmin"]) * (tb["ymax"] - tb["ymin"])
        fill_ratio = total_geom_area / max(usable_net_area, 1.0)
        return {
            "fill_ratio": round(fill_ratio, 3),
            "view_placements": placements_map
        }

    ann_pad = float(scales_cfg["view_annotation_margin_mm"])
    gap = float(scales_cfg["inter_view_gap_mm"])
    primary = [v for v in views if v["type"] not in ("Detail", "Isometric")]
    aux_views = [v for v in views if v not in primary]
    if not primary:
        n_aux = len(aux_views)
        aux_dims = [scaled_wh(av) for av in aux_views]
        col_order = []
        ideal_cols = max(1, min(4, int(math.ceil(math.sqrt(float(n_aux) * 1.4)))))
        for c in [ideal_cols, 3, 2, 4, 1, 5]:
            if 1 <= c <= max(1, n_aux) and c not in col_order:
                col_order.append(c)
        for pad_aux in (max(14.0, ann_pad * 0.75), 12.0, 8.0):
            for ncols in col_order:
                rows = [list(range(i, min(i + ncols, n_aux))) for i in range(0, n_aux, ncols)]
                col_w = [0.0] * ncols
                row_h = [0.0] * len(rows)
                for r_idx, r_items in enumerate(rows):
                    for c_idx, v_idx in enumerate(r_items):
                        w, h = aux_dims[v_idx]
                        col_w[c_idx] = max(col_w[c_idx], w + 2.0 * pad_aux)
                        row_h[r_idx] = max(row_h[r_idx], h + 2.0 * pad_aux)
                grid_w = sum(col_w) + gap * max(0, ncols - 1)
                grid_h = sum(row_h) + gap * max(0, len(rows) - 1)
                if grid_w > usable.width + 1e-6 or grid_h > usable.height + 1e-6:
                    continue
                col_cx = []
                cur_x = 0.0
                for cw in col_w:
                    col_cx.append(cur_x + cw / 2.0)
                    cur_x += cw + gap
                row_cy = []
                cur_y = 0.0
                for rh in row_h:
                    row_cy.append(cur_y + rh / 2.0)
                    cur_y += rh + gap
                free_x = usable.width - grid_w
                free_y = usable.height - grid_h
                for ay in (0.92, 1.0, 0.75, 0.5, 0.0):
                    for ax in (0.5, 0.0, 0.25, 0.75, 1.0):
                        sx = usable.xmin + free_x * ax
                        sy_top = usable.ymin + free_y * ay + grid_h
                        placements = {}
                        placed_boxes = []
                        ok = True
                        for r_idx, r_items in enumerate(rows):
                            for c_idx, v_idx in enumerate(r_items):
                                av = aux_views[v_idx]
                                aw, ah = aux_dims[v_idx]
                                cx = sx + col_cx[c_idx]
                                cy = sy_top - row_cy[r_idx]
                                geom_rect = Rect2D(cx - aw / 2.0, cy - ah / 2.0, cx + aw / 2.0, cy + ah / 2.0)
                                outer_rect = geom_rect.inflated(pad_aux)
                                if (outer_rect.xmin < usable.xmin - 1e-6
                                        or outer_rect.ymin < usable.ymin - 1e-6
                                        or outer_rect.xmax > usable.xmax + 1e-6
                                        or outer_rect.ymax > usable.ymax + 1e-6
                                        or any(outer_rect.intersects(obs) for obs in obstacles)
                                        or any(outer_rect.intersects(prev) for prev in placed_boxes)):
                                    ok = False
                                    break
                                placed_boxes.append(outer_rect)
                                placements[av["view_id"]] = {
                                    "type": av["type"],
                                    "center_mm": [round(cx, 2), round(cy, 2)],
                                    "view_bbox_mm": geom_rect.to_dict(),
                                    "outer_zone_mm": outer_rect.to_dict(),
                                    "scale": av.get("local_scale")
                                }
                            if not ok:
                                break
                        if ok:
                            return _finish_result(placements)
        return None
    front = next((v for v in primary if v["type"] == "Front"), primary[0])
    view_index = {v["view_id"]: v for v in views}
    positions = {front["view_id"]: (0, 0)}
    pending = [v for v in primary if v is not front]
    while pending:
        before = len(pending)
        for view in list(pending):
            parent = view.get("parent_view_id") or front["view_id"]
            if parent not in positions:
                continue
            if view["type"] in ("Side", "Top", "Section", "HalfSection", "SteppedSection", "RevolvedSection", "Auxiliary"):
                try:
                    step_x, step_y = first_angle_offset(view_index[parent]["projection_direction"], view["projection_direction"])
                except ValueError:
                    step_x, step_y = 1, 0
            else:
                step_x, step_y = 1, 0
            x, y = positions[parent]
            while (x, y) in positions.values():
                x, y = x + step_x, y + step_y
            positions[view["view_id"]] = (x, y)
            pending.remove(view)
        if len(pending) == before:
            raise ValueError("Unresolved or cyclic primary view parent.")

    geometry = {v["view_id"]: scaled_wh(v) for v in primary}
    def grid_centers(axis):
        bands = {}
        for vid, pos in positions.items():
            coord = pos[axis]
            bands[coord] = max(bands.get(coord, 0.0), geometry[vid][axis] + 2.0*ann_pad)
        cursor = 0.0
        centers = {}
        for coord, width in sorted(bands.items()):
            centers[coord] = cursor + width/2.0
            cursor += width + gap
        return centers, cursor-gap

    xs, row_w = grid_centers(0)
    ys, total_h = grid_centers(1)
    if row_w > usable.width + 1e-6 or total_h > usable.height + 1e-6:
        return None

    pad_x, pad_y = usable.width - row_w, usable.height - total_h
    anchors = [(usable.xmin + pad_x*x, usable.ymin + pad_y*y)
               for y in (0.85, 1.0, 0.5, 0.0) for x in (0.5, 0.0, 1.0, 0.25, 0.75)]
    for start_x, start_y in anchors:
        placements = {}
        placed_boxes = []

        def register_view(v: Dict[str, Any], cx: float, cy: float, w: float, h: float, pad: float) -> bool:
            geom_rect = Rect2D(cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
            outer_rect = geom_rect.inflated(pad)
            if (
                outer_rect.xmin < usable.xmin - 1e-6
                or outer_rect.ymin < usable.ymin - 1e-6
                or outer_rect.xmax > usable.xmax + 1e-6
                or outer_rect.ymax > usable.ymax + 1e-6
            ):
                return False
            for obs in obstacles:
                if outer_rect.intersects(obs):
                    return False
            for prev in placed_boxes:
                if outer_rect.intersects(prev):
                    return False
            placed_boxes.append(outer_rect)
            placements[v["view_id"]] = {
                "type": v["type"],
                "center_mm": [round(cx, 2), round(cy, 2)],
                "view_bbox_mm": geom_rect.to_dict(),
                "outer_zone_mm": outer_rect.to_dict(),
                "scale": v.get("local_scale")
            }
            return True

        ok = True
        for v in primary:
            vid = v["view_id"]
            grid_x, grid_y = positions[vid]
            width, height = geometry[vid]
            if not register_view(v, start_x+xs[grid_x], start_y+ys[grid_y], width, height, ann_pad):
                ok = False
                break

        if ok:
            # Place auxiliary views (Detail / Isometric) cleanly in open sheet quadrants
            for av in aux_views:
                aw, ah = scaled_wh(av)
                pad_aux = 8.0
                aux_candidates = [
                    (usable.xmax - aw / 2.0 - pad_aux, usable.ymax - ah / 2.0 - pad_aux),
                    (usable.xmax - 68.0, usable.ymax - 65.0),
                    (usable.xmax - 80.0, usable.ymax - 78.0),
                    (usable.xmin + aw / 2.0 + pad_aux, usable.ymin + ah / 2.0 + pad_aux),
                    (usable.xmin + 65.0, usable.ymin + 55.0),
                    (usable.xmin + 145.0, usable.ymin + 55.0),
                    (usable.xmax - 125.0, usable.ymax - 55.0),
                    (usable.xmin + aw / 2.0 + pad_aux, usable.ymax - ah / 2.0 - pad_aux),
                    (usable.xmax - aw / 2.0 - pad_aux, usable.ymin + (tb["ymax"] - usable.ymin) + ah / 2.0 + pad_aux + 6.0),
                ]
                placed_aux = False
                for acx, acy in aux_candidates:
                    if register_view(av, acx, acy, aw, ah, pad_aux):
                        placed_aux = True
                        break
                if not placed_aux:
                    ok = False
                    break

        if ok:
            return _finish_result(placements)

    return None


def compute_optimal_a3_scale_and_layout(
    plan: Dict[str, Any],
    context: Dict[str, Any],
    profile: Optional[Dict[str, Any]] = None,
    requested_scale: Optional[str] = None
) -> Dict[str, Any]:
    prof = profile or load_profile()
    scales_cfg = prof["scales"]
    primary = list(scales_cfg["primary_iso_5455"])
    interm = list(scales_cfg["intermediate_allowed"])
    all_scales = sorted(
        list(set(primary + interm)),
        key=lambda s: parse_scale(s)[2],
        reverse=True
    )

    if not all_scales:
        raise ValueError("No scales configured in drafting profile.")
    if requested_scale:
        if requested_scale not in all_scales:
            raise ValueError("Requested scale is not configured: " + requested_scale)
        all_scales = [requested_scale]
    bbox_xyz = context["bounding_box_mm"]
    if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from nx_sheets import page_views
    groups = page_views(plan)
    prefer_primary = bool(scales_cfg.get("prefer_primary_when_utilization_close", True))

    sheet_scale_overrides = {
        s["sheet_id"]: s["sheet_scale"]
        for s in plan.get("sheets", [])
        if isinstance(s, dict) and s.get("sheet_id") and s.get("sheet_scale")
    }
    if all(sid in sheet_scale_overrides for sid, _ in groups) and not requested_scale:
        all_scales = [sheet_scale_overrides[groups[0][0]]]
    feasible = []  # type: List[Tuple[str, float, bool, Dict[str, Any]]]
    list_box = parts_list_zone(plan,prof)
    for s_str in all_scales:
        _, _, factor = parse_scale(s_str)
        placements, fills = {}, []
        for page_idx, (sid, views) in enumerate(groups):
            page_scale = sheet_scale_overrides.get(sid)
            page_factor = parse_scale(page_scale)[2] if page_scale else factor
            res = try_layout_views_on_a3(views, bbox_xyz, page_factor, prof, reserve_notes=(page_idx == 0),
                                         parts_list_box=list_box if page_idx == 0 else None)
            if res is None:
                break
            for vid, placed in res["view_placements"].items():
                if sid is not None:
                    placed["sheet_id"] = sid
                if page_scale and placed.get("scale") is None:
                    placed["scale"] = page_scale
                placements[vid] = placed
            fills.append(res["fill_ratio"])
        else:
            feasible.append((s_str, factor, s_str in primary,
                             {"view_placements":placements, "fill_ratio":sum(fills)/len(fills)}))

    if not feasible:
        raise ValueError("No complete A3 layout at allowed scales. Change the view distribution or split the drawing into sheets.")

    # Pick largest feasible scale; only prefer a primary scale if it is within 20% linear size of the intermediate scale
    best = feasible[0]
    if prefer_primary and not best[2]:
        for cand in feasible[1:]:
            if cand[2] and (cand[1] / best[1]) >= 0.80:
                best = cand
                break

    chosen_scale, chosen_factor, _, layout_res = best
    for vid, vp in layout_res["view_placements"].items():
        if vp.get("scale") is None:
            vp["scale"] = chosen_scale

    return {
        "sheet_scale": chosen_scale,
        "scale_factor": chosen_factor,
        "computed_by": "layout_and_scale.py",
        "fill_ratio": layout_res["fill_ratio"],
        "view_placements": layout_res["view_placements"]
    }


def apply_scale_adjustment(plan, context, profile, adjustment):
    if not isinstance(adjustment, dict):
        raise ValueError("Expected scale_adjustment object.")
    scale = adjustment.get("suggested_scale") if adjustment.get("need_rescale") else None
    if adjustment.get("need_rescale") and not scale:
        raise ValueError("Rescale requested without a suggested scale.")
    return compute_optimal_a3_scale_and_layout(plan, context, profile, requested_scale=scale)


class QuadrantLayoutPlanner(object):
    """
    Computes collision-free 2D drawing sheet coordinates for dimensions and GD&T frames
    around a view bounding box, following references/syntax_and_layout.md.
    """
    FIRST_TIER_OFFSET = 10.0
    TIER_STEP = 9.0
    SAFETY_PAD = 2.5
    MAX_STEPS = 8

    def __init__(self, view_bbox: Rect2D, sheet_bounds: Rect2D, obstacles: Optional[List[Rect2D]] = None,
                 shared_occupied: Optional[List[Rect2D]] = None) -> None:
        self.view_bbox = view_bbox
        self.sheet_bounds = sheet_bounds
        self.occupied = shared_occupied if shared_occupied is not None else []
        self.obstacles = [view_bbox.inflated(self.SAFETY_PAD)] + list(obstacles or [])

    def _within_sheet(self, rect: Rect2D) -> bool:
        margin = 4.0
        return (
            rect.xmin >= self.sheet_bounds.xmin + margin
            and rect.ymin >= self.sheet_bounds.ymin + margin
            and rect.xmax <= self.sheet_bounds.xmax - margin
            and rect.ymax <= self.sheet_bounds.ymax - margin
        )

    def _has_collision(self, rect: Rect2D) -> bool:
        padded = rect.inflated(self.SAFETY_PAD)
        for occ in self.obstacles + self.occupied:
            if padded.intersects(occ):
                return True
        return False

    def place(
        self,
        anchor_x: float,
        anchor_y: float,
        width: float,
        height: float,
        preferred_quadrant: str = "Top",
        shift: Tuple[float, float] = (0.0, 0.0),
        required_quadrant: bool = False
    ) -> Tuple[float, float, str]:
        fallback_map = {
            "Top": ["Top", "Bottom", "Right", "Left"],
            "Bottom": ["Bottom", "Top", "Left", "Right"],
            "Right": ["Right", "Left", "Top", "Bottom"],
            "Left": ["Left", "Right", "Bottom", "Top"],
            "Radial": ["Radial", "Top", "Right", "Bottom", "Left"]
        }
        order = fallback_map.get(preferred_quadrant, ["Top", "Right", "Bottom", "Left"])

        if required_quadrant:
            order = [preferred_quadrant]
        for quad in order:
            for step in range(self.MAX_STEPS):
                dist = self.FIRST_TIER_OFFSET + step * self.TIER_STEP
                if quad == "Top":
                    cx, cy = anchor_x, self.view_bbox.ymax + dist + height / 2.0
                elif quad == "Bottom":
                    cx, cy = anchor_x, self.view_bbox.ymin - dist - height / 2.0
                elif quad == "Right":
                    cx, cy = self.view_bbox.xmax + dist + width / 2.0, anchor_y
                elif quad == "Left":
                    cx, cy = self.view_bbox.xmin - dist - width / 2.0, anchor_y
                else:
                    vcx, vcy = self.view_bbox.center
                    dx = anchor_x - vcx
                    dy = anchor_y - vcy
                    angle = math.atan2(dy if abs(dy) > 1e-3 else 1.0, dx if abs(dx) > 1e-3 else 1.0)
                    r = math.hypot(self.view_bbox.width / 2.0, self.view_bbox.height / 2.0) + dist
                    cx = vcx + r * math.cos(angle)
                    cy = vcy + r * math.sin(angle)

                cx += shift[0]
                cy += shift[1]
                candidate = Rect2D(cx - width / 2.0, cy - height / 2.0, cx + width / 2.0, cy + height / 2.0)
                if self._within_sheet(candidate) and not self._has_collision(candidate):
                    self.occupied.append(candidate)
                    return (round(cx, 2), round(cy, 2), quad)

        # Crowded drawings often still have room *along* a side. Search the
        # corners of the remaining rectangular spaces after the straight tiers.
        # All candidates still pass the same sheet-wide measured-box checks.
        p = self.SAFETY_PAD + 0.02
        xs = {anchor_x, self.sheet_bounds.xmin + width/2.0 + 4.0,
              self.sheet_bounds.xmax - width/2.0 - 4.0}
        ys = {anchor_y, self.sheet_bounds.ymin + height/2.0 + 4.0,
              self.sheet_bounds.ymax - height/2.0 - 4.0}
        for rect in self.obstacles + self.occupied:
            xs.update((rect.xmin - p - width/2.0, rect.xmax + p + width/2.0))
            ys.update((rect.ymin - p - height/2.0, rect.ymax + p + height/2.0))
        box = self.view_bbox
        for quad in order:
            choices = []
            for x in xs:
                for y in ys:
                    x0, y0 = x+shift[0], y+shift[1]
                    rect = Rect2D(x0-width/2.0, y0-height/2.0, x0+width/2.0, y0+height/2.0)
                    correct_side = {"Top":rect.ymin >= box.ymax+p, "Bottom":rect.ymax <= box.ymin-p,
                                    "Left":rect.xmax <= box.xmin-p, "Right":rect.xmin >= box.xmax+p,
                                    "Radial":not rect.intersects(box)}[quad]
                    if correct_side and self._within_sheet(rect) and not self._has_collision(rect):
                        choices.append((math.hypot(x0-anchor_x, y0-anchor_y), x0, y0, rect))
            if choices:
                _, x, y, rect = min(choices, key=lambda hit:hit[:3])
                self.occupied.append(rect)
                return round(x,2), round(y,2), quad
        raise ValueError("No collision-free annotation position fits on the sheet.")


FIRST_DIMENSION_OFFSET_MM = 10.0
DIMENSION_TIER_MM = 8.5
PAPER_CONTACT_MM = .05


def segment_contact(a, b, c, d, tolerance=PAPER_CONTACT_MM):
    """Return crossing, overlap, junction, endpoint or None in paper millimetres."""
    def cross(u, v):
        return u[0] * v[1] - u[1] * v[0]

    def delta(u, v):
        return u[0] - v[0], u[1] - v[1]

    ab, cd = delta(b, a), delta(d, c)
    n, m = math.hypot(*ab), math.hypot(*cd)
    if min(n, m) <= tolerance:
        return None
    if any(max(a[i], b[i]) + tolerance < min(c[i], d[i]) or
           max(c[i], d[i]) + tolerance < min(a[i], b[i]) for i in (0, 1)):
        return None
    u, v = (ab[0] / n, ab[1] / n), (cd[0] / m, cd[1] / m)
    ac, ad = delta(c, a), delta(d, a)
    denom = cross(u, v)
    if max(abs(cross(u, ac)), abs(cross(u, ad))) <= tolerance:
        p, q = sorted(sum(x * y for x, y in zip(u, point)) for point in (ac, ad))
        overlap = min(n, q) - max(0., p)
        return "overlap" if overlap > tolerance else "endpoint" if overlap >= -tolerance else None
    if abs(denom) < 1.e-10:
        return None
    t, s = cross(ac, v) / denom, cross(ac, u) / denom
    if not (-tolerance <= t <= n + tolerance and -tolerance <= s <= m + tolerance):
        return None
    end1 = min(abs(t), abs(n - t)) <= tolerance
    end2 = min(abs(s), abs(m - s)) <= tolerance
    return "endpoint" if end1 and end2 else "junction" if end1 or end2 else "crossing"


def linear_text_mode(span, text, arrow):
    """Choose the narrowest necessary departure from a centered dimension."""
    if span >= text + 2. * arrow + 4.:
        return "normal"
    if span >= text + 4.:
        return "arrows_outside"
    return "outside_text"


def linear_paths(points, axis, tier, extension_gaps=(1.,1.)):
    other = 1 - axis
    first, second = points
    line = [[0., 0.], [0., 0.]]
    for p, q in zip(points, line):
        q[axis], q[other] = p[axis], tier
    paths = [("dimension", line[0], line[1])]
    for p,q,clearance in zip((first,second),line,extension_gaps):
        gap = q[other]-p[other]
        if abs(gap) > clearance:
            start = list(p)
            start[other] += math.copysign(clearance,gap)
            paths.append(("extension",start,q))
    return paths


def _shared_linear_support(role, a, b, prior_role, c, d, relation):
    if relation == "overlap" and role == prior_role == "extension":
        # Extensions of the same paper station can start at different
        # heights on the projection. They must extend in the same sense.
        return sum((y-x)*(v-u) for x,y,u,v in zip(a,b,c,d))>0.
    if relation in ("endpoint", "junction"):
        if role == prior_role:
            return relation == "endpoint"
        ext_start, ext_end, dim_start, dim_end = (a, b, c, d) if role == "extension" else (c, d, a, b)
        extent = tuple(v-u for u,v in zip(ext_start,ext_end))
        length = math.hypot(*extent)
        for p in (dim_start,dim_end):
            delta = tuple(v-u for u,v in zip(ext_start,p))
            along = sum(t*s for t,s in zip(delta,extent))/length
            offset = abs(delta[0]*extent[1]-delta[1]*extent[0])/length
            if offset<=PAPER_CONTACT_MM and -PAPER_CONTACT_MM<=along<=length+PAPER_CONTACT_MM:
                return True
    return False


def _reserve_size_frames(frames, points, axis, tier, lines, boxes, paths, obstacles, sheet):
    """Find space for both the frame and its connector before fixing a size tier."""
    from nx_annotation_layout import SIDES, frame_join, size_stations

    arrows = [tuple(tier if i!=axis else p[i] for i in (0,1)) for p in points]
    ink = [dict(type="Extension",start=a,end=b) for role,a,b in lines if role=="extension"]
    reserved_boxes, reserved_paths, positions = [],[],{}
    for frame in frames:
        for tip,side in size_stations(arrows,ink,frame["surface"]):
            if frame["side"] not in (None,side):
                continue
            direction, sign = SIDES[side]
            width = frame["length"]
            half = (width/2.,3.5) if direction==0 else (3.5,width/2.)
            for gap in (5.,8.,12.,18.,25.):
                center = list(tip)
                center[direction] += sign*(gap+half[direction])
                rect = Rect2D(center[0]-half[0],center[1]-half[1],center[0]+half[0],center[1]+half[1])
                if not (sheet.xmin+4. <= rect.xmin and rect.xmax <= sheet.xmax-4.
                        and sheet.ymin+4. <= rect.ymin and rect.ymax <= sheet.ymax-4.):
                    continue
                join = frame_join(rect,side)
                occupied = boxes+reserved_boxes+list(obstacles)
                if any(rect.inflated(1.5).intersects(box) or _draw_path_hits_box(tip,join,box)
                       for box in occupied):
                    continue
                if any(segment_contact(tip,join,a,b) or _draw_path_hits_box(a,b,rect)
                       for _,a,b in paths+reserved_paths):
                    continue
                if any(_draw_path_hits_box(a,b,rect) for _,a,b in lines):
                    continue
                positions[frame["id"]] = (tip,side,gap)
                reserved_boxes.append(rect)
                reserved_paths.append(("frame",tip,join))
                break
            if frame["id"] in positions:
                break
        if frame["id"] not in positions:
            return None
    return reserved_boxes,reserved_paths,positions


def pack_linear_dimensions(items, view_boxes, sheet_bounds, view_obstacles):
    """Use actual projected operands to pack outside dimensions on a shared sheet."""
    placed = {}
    boxes = []
    paths = []
    ordered = sorted(items, key=lambda row: (row["span"], row["view"], row["id"]))
    deepest_failure = [-1, ""]
    remaining_trials = [max(1024, 32 * len(ordered))]

    def positions(item):
        axis, points, vid = item["axis"], item["points"], item["view"]
        u, v = sorted(point[axis] for point in points)
        span = v - u
        center = (u + v) / 2.
        text = item["text_width"]
        height = item["text_height"]
        mode = linear_text_mode(span, text, item["arrow"])
        sides = ("Top", "Bottom") if axis == 0 else ("Right", "Left")
        preferred = item.get("side")
        if preferred in sides:
            sides = (preferred,) + tuple(side for side in sides if side != preferred)
        if item.get("locked_side"):
            if preferred not in sides:
                raise ValueError("{} has an incompatible linear side {}".format(item["id"], preferred))
            sides = (preferred,)
        view = view_boxes[vid]
        obstacles = view_obstacles[vid]
        path_obstacles = item.get("path_obstacles", obstacles)
        blocked = {}
        for side in sides:
            points = item.get("side_points", {}).get(side, item["points"])
            gaps = item.get("extension_gaps", {}).get(side, (1.,1.))
            sign = 1 if side in ("Top", "Right") else -1
            edge = {"Top": view.ymax, "Bottom": view.ymin, "Right": view.xmax, "Left": view.xmin}[side]
            first_free = 0
            for row in placed.values():
                if row["view"] == vid and row["side"] == side and min(v, row["interval"][1]) - max(u, row["interval"][0]) > PAPER_CONTACT_MM:
                    first_free = max(first_free, row["tier"] + 1)
            for layer in range(first_free, 1 + int((sheet_bounds.height if axis == 0 else sheet_bounds.width) / DIMENSION_TIER_MM)):
                clearance = FIRST_DIMENSION_OFFSET_MM + layer * DIMENSION_TIER_MM
                if clearance < item.get("min_clearance",FIRST_DIMENSION_OFFSET_MM):
                    continue
                coord = edge + sign * clearance
                origin = (center, coord) if axis == 0 else (coord, center)
                left, right = center - text / 2., center + text / 2.
                gap = 1.05 if mode == "normal" else 1.75
                if mode == "outside_text":
                    # The native narrow leader includes the arrow and landing
                    # offsets in addition to the diagonal's rise/run.
                    left = center + (11.5 if axis==0 else 0.)
                    right = left+text
                    gap = 11.25 if axis==0 else 6.5
                if axis == 0:
                    rect = Rect2D(left, coord + gap, right, coord + gap + height)
                elif mode == "normal":
                    rect = Rect2D(coord - gap - height, left, coord - gap, right)
                else:
                    rect = Rect2D(coord + gap, left, coord + gap + height, right)
                if (rect.xmin < sheet_bounds.xmin + 4. or rect.xmax > sheet_bounds.xmax - 4. or
                        rect.ymin < sheet_bounds.ymin + 4. or rect.ymax > sheet_bounds.ymax - 4.):
                    blocked.setdefault(side, ["margin", layer, rect.to_dict()])
                    continue
                lines = linear_paths(points, axis, coord, gaps)
                if any(rect.inflated(.5).intersects(other) for other in boxes + list(obstacles)):
                    blocked.setdefault(side, ["text", layer, rect.to_dict()])
                    continue
                if any(_draw_path_hits_box(a, b, other) for _, a, b in lines for other in tuple(path_obstacles) + tuple(boxes)):
                    blocked.setdefault(side, ["extension", layer, points])
                    continue
                if any(_draw_path_hits_box(a, b, rect) for _, _, a, b in paths):
                    blocked.setdefault(side, ["text-line", layer, rect.to_dict()])
                    continue
                bad = False
                for role, a, b in lines:
                    for other_vid, other_role, c, d in paths:
                        relation = segment_contact(a, b, c, d)
                        if relation and (other_vid != vid or not _shared_linear_support(role, a, b, other_role, c, d, relation)):
                            blocked.setdefault(side, [relation, layer, (role,a,b), (other_role,c,d)])
                            bad = True
                            break
                    if bad:
                        break
                if bad:
                    continue
                frames = item.get("size_frames",[])
                reservations = _reserve_size_frames(
                    frames,points,axis,coord,lines,boxes+[rect],[(r,a,b) for _,r,a,b in paths],
                    (view,)+tuple(obstacles),sheet_bounds)
                if reservations is None:
                    blocked.setdefault(side, ["control frame", layer, rect.to_dict()])
                    continue
                frame_boxes,frame_paths,stations = reservations
                yield (dict(view=vid, side=side, axis=axis, span=span, interval=(u, v),
                            mode=mode, tier=layer, tier_mm=coord, origin=origin, points=points,
                            text_width=text, arrow=item["arrow"], extension_gaps=gaps,
                            frame_stations=stations), [rect]+frame_boxes, lines+frame_paths)
                # A farther tier cannot remove a crossing along an already
                # clear extension. Keep these chains as close as possible.
                if not frames:
                    break

        return "{} has no collision-free external dimension tier (view {}, operands {}, blocked {})".format(
            item["id"], vid, points, blocked)

    def search(index):
        if index == len(ordered):
            return True
        item = ordered[index]
        ident = item["id"]
        candidates = positions(item)
        while remaining_trials[0]:
            try:
                position, box, lines = next(candidates)
            except StopIteration as stop:
                if index > deepest_failure[0]:
                    deepest_failure[:] = index, stop.value
                return False
            remaining_trials[0] -= 1
            placed[ident] = position
            boxes.extend(box)
            paths.extend((item["view"], role, a, b) for role,a,b in lines)
            if search(index+1):
                return True
            del paths[-len(lines):]
            del boxes[-len(box):]
            del placed[ident]
        return False

    if not search(0):
        reason = deepest_failure[1]
        if not remaining_trials[0]:
            reason += " (side search exhausted its candidate budget)"
        raise ValueError(reason)
    return placed


def _draw_path_hits_box(a, b, box):
    if any(box.xmin < x < box.xmax and box.ymin < y < box.ymax for x, y in (a, b)):
        return True
    corners = ((box.xmin, box.ymin), (box.xmax, box.ymin), (box.xmax, box.ymax), (box.xmin, box.ymax))
    return any(segment_contact(a, b, p, q) in ("crossing", "junction", "overlap")
               for p, q in zip(corners, corners[1:] + corners[:1]))


def layout_patch_requests(review, valid_target_ids):
    if review is None:
        return {}, None
    patches = review if isinstance(review, list) else review.get("layout_patches", [])
    result = {}
    for patch in patches:
        target = patch.get("target_id")
        if target not in valid_target_ids or target in result:
            raise ValueError("Unknown or repeated layout patch target: {}".format(target))
        action = patch.get("action")
        values = [patch.get(key, 0.0) for key in ("shift_dx_mm", "shift_dy_mm")]
        if not all(type(x) in (int, float) and math.isfinite(x) for x in values):
            raise ValueError("Layout patch displacement must be a finite number for {}".format(target))
        if action == "SHIFT":
            if not any(values):
                raise ValueError("SHIFT needs finite, nonzero displacement for {}".format(target))
        elif action == "FLIP_QUADRANT":
            if patch.get("new_quadrant") not in ("Top", "Bottom", "Right", "Left", "Radial"):
                raise ValueError("FLIP_QUADRANT needs a valid quadrant for {}".format(target))
        else:
            raise ValueError("Unknown patch action for {}".format(target))
        result[target] = patch
    scale = None
    if isinstance(review, dict) and review.get("scale_adjustment", {}).get("need_rescale"):
        scale = review["scale_adjustment"].get("suggested_scale")
        if not isinstance(scale, str) or not scale:
            raise ValueError("Missing suggested scale for requested rescale.")
    return result, scale


def run_self_test() -> int:
    profile = load_profile()
    # Test 1: Medium housing (96 x 96 x 38 mm) -> should select 1:1 on A3
    ctx_small = {"bounding_box_mm": [96.0, 96.0, 38.0]}
    plan_two_views = {
        "views": [
            {"view_id": "V_FRONT", "type": "Front", "projection_direction": [0, 0, 1]},
            {"view_id": "V_SECTION", "type": "Section", "projection_direction": [1, 0, 0]}
        ]
    }
    res1 = compute_optimal_a3_scale_and_layout(plan_two_views, ctx_small, profile)
    print("[SELF-TEST] 96x96x38 -> scale={0}, fill={1}".format(res1["sheet_scale"], res1["fill_ratio"]))
    if res1["sheet_scale"] not in ("1:1", "1.5:1"):
        print("[SELF-TEST] FAILED unexpected scale for 96x96x38: {0}".format(res1["sheet_scale"]))
        return 1

    # Test 2: Long robot link (360 x 70 x 40 mm) -> should pick 1:2 or 1:2.5 (NOT tiny 1:5!)
    ctx_link = {"bounding_box_mm": [360.0, 70.0, 40.0]}
    res2 = compute_optimal_a3_scale_and_layout(plan_two_views, ctx_link, profile)
    print("[SELF-TEST] 360x70x40 -> scale={0}, fill={1}".format(res2["sheet_scale"], res2["fill_ratio"]))
    if res2["sheet_scale"] not in ("1:2", "1:2.5", "1:3"):
        print("[SELF-TEST] FAILED unexpected scale for 360mm link: {0}".format(res2["sheet_scale"]))
        return 1

    # Test 3: Collision-free 4-quadrant planner
    sheet_r = Rect2D(25.0, 10.0, 410.0, 287.0)
    view_r = Rect2D(90.0, 140.0, 186.0, 236.0)
    planner = QuadrantLayoutPlanner(view_r, sheet_r)
    p1 = planner.place(138.0, 236.0, 30.0, 8.0, "Top")
    p2 = planner.place(138.0, 236.0, 30.0, 8.0, "Top")
    if p1 == p2:
        print("[SELF-TEST] FAILED overlapping placement returned identical coords.")
        return 1
    print("[SELF-TEST] Quadrant anti-collision p1={0}, p2={1} -> PASSED".format(p1, p2))
    return 0


def apply_layout_to_plan(plan_path: str, context_path: str, output_path: Optional[str], profile_path: Optional[str]) -> int:
    with open(plan_path, "r", encoding="utf-8") as fp:
        plan = json.load(fp)
    with open(context_path, "r", encoding="utf-8") as fp:
        context = json.load(fp)
    prof = load_profile(profile_path)
    layout = compute_optimal_a3_scale_and_layout(plan, context, prof)
    plan["sheet_scale"] = layout["sheet_scale"]
    plan["sheet_layout"] = {
        "computed_by": layout["computed_by"],
        "fill_ratio": layout["fill_ratio"],
        "view_placements": layout["view_placements"]
    }
    if output_path is None:
        base, ext = os.path.splitext(plan_path)
        output_path = base + ".layout" + (ext or ".json")
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from job_files import same_file
    if any(same_file(output_path, input_path) for input_path in (plan_path, context_path, profile_path) if input_path):
        raise ValueError("Layout output must be different from all inputs.")
    with open(output_path, "x", encoding="utf-8") as fp:
        json.dump(plan, fp, ensure_ascii=False, indent=2)
    print(json.dumps(layout, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    job_env = os.environ.get("NX_DRAFTING_JOB_JSON")
    if len(sys.argv) <= 1 and job_env and os.path.isfile(job_env):
        with open(job_env, "r", encoding="utf-8") as fp:
            job = json.load(fp)
        if job.get("self_test"):
            return run_self_test()
        return apply_layout_to_plan(job["plan_path"], job["context_path"], job.get("output_path"), job.get("profile_path"))

    parser = argparse.ArgumentParser(description="A3 auto-scale and view layout engine (Python 3.6+).")
    parser.add_argument("--plan", help="Path to drawing_plan.json")
    parser.add_argument("--context", help="Path to part_context.json")
    parser.add_argument("--output", help="New output plan path (defaults to <plan>.layout.json)")
    parser.add_argument("--profile", help="Optional drafting_profile.json path")
    parser.add_argument("--job", help="Optional JSON job file")
    parser.add_argument("--self-test", action="store_true", help="Run built-in self-test")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()
    if args.job:
        with open(args.job, "r", encoding="utf-8") as fp:
            job = json.load(fp)
        if job.get("self_test"):
            return run_self_test()
        return apply_layout_to_plan(job["plan_path"], job["context_path"], job.get("output_path"), job.get("profile_path"))
    if not args.plan or not args.context:
        parser.error("--plan and --context (or --job) are required unless --self-test is used.")
    return apply_layout_to_plan(args.plan, args.context, args.output, args.profile)


if __name__ == "__main__":
    sys.exit(main())
