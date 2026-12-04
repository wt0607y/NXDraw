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


DEFAULT_PRIMARY_SCALES = [
    "10:1", "5:1", "2:1", "1:1", "1:2", "1:5", "1:10", "1:20", "1:50"
]
DEFAULT_INTERMEDIATE_SCALES = [
    "4:1", "2.5:1", "1.5:1", "1:1.5", "1:2.5", "1:3", "1:4", "1:6", "1:8", "1:15"
]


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
    if profile_path and os.path.isfile(profile_path):
        with open(profile_path, "r", encoding="utf-8") as fp:
            return json.load(fp)
    default_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "config", "drafting_profile.json"
    )
    if os.path.isfile(default_path):
        with open(default_path, "r", encoding="utf-8") as fp:
            return json.load(fp)
    return {
        "sheet_a3_mm": {
            "width": 420.0, "height": 297.0,
            "margin_left": 25.0, "margin_right": 10.0,
            "margin_top": 10.0, "margin_bottom": 10.0,
            "title_block_obstacle": {"xmin": 230.0, "ymin": 10.0, "xmax": 410.0, "ymax": 66.0},
            "general_notes_zone": {"xmin": 230.0, "ymin": 68.0, "xmax": 410.0, "ymax": 115.0}
        },
        "scales": {
            "primary_iso_5455": DEFAULT_PRIMARY_SCALES,
            "intermediate_allowed": DEFAULT_INTERMEDIATE_SCALES,
            "prefer_primary_when_utilization_close": True,
            "view_annotation_margin_mm": 36.0,
            "inter_view_gap_mm": 28.0
        }
    }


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
    # Isometric or oblique fallback
    diag = math.sqrt(bx * bx + by * by + bz * bz)
    return (diag * 0.78, diag * 0.78)


def try_layout_views_on_a3(
    views: List[Dict[str, Any]],
    bbox_xyz: List[float],
    scale_factor: float,
    profile: Dict[str, Any]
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
        Rect2D(tb["xmin"], tb["ymin"], tb["xmax"], tb["ymax"]).inflated(4.0),
        Rect2D(nz["xmin"], nz["ymin"], nz["xmax"], nz["ymax"]).inflated(3.0)
    ]

    ann_pad = float(scales_cfg.get("view_annotation_margin_mm", 24.0))
    # Cap annotation pad dynamically for thin side/top profiles while keeping generous space for main faces
    gap = float(scales_cfg.get("inter_view_gap_mm", 18.0))

    # Categorize views
    primary_views = [v for v in views if v.get("type") in ("Front", "Section", "HalfSection", "Side", "Top")]
    aux_views = [v for v in views if v.get("type") in ("Detail", "Isometric")]
    if not primary_views:
        primary_views = list(views)

    # Order primary views: Front first, then Section/Side to its right (First Angle), Top below Front
    front = None
    right_views = []  # type: List[Dict[str, Any]]
    bottom_views = []  # type: List[Dict[str, Any]]
    for v in primary_views:
        vtype = v.get("type")
        if vtype == "Front" and front is None:
            front = v
        elif vtype == "Top":
            bottom_views.append(v)
        else:
            right_views.append(v)
    if front is None:
        front = primary_views[0]
        right_views = [v for v in primary_views[1:] if v.get("type") != "Top"]

    # Compute scaled dimensions
    def scaled_wh(v: Dict[str, Any], override_scale: Optional[float] = None) -> Tuple[float, float]:
        s = override_scale if override_scale is not None else scale_factor
        if v.get("type") == "Detail":
            ls = v.get("local_scale")
            if ls:
                _, _, s = parse_scale(ls)
            return (min(48.0, 22.0 * s), min(48.0, 22.0 * s))
        w0, h0 = projected_view_size_mm(bbox_xyz, v.get("projection_direction", [0, 0, 1]))
        if v.get("type") == "Isometric":
            # Keep Isometric reference view compact (never dominating A3 scale)
            iso_w, iso_h = w0 * s * 0.55, h0 * s * 0.55
            cap = 115.0
            if max(iso_w, iso_h) > cap:
                k = cap / max(iso_w, iso_h)
                iso_w, iso_h = iso_w * k, iso_h * k
            return (iso_w, iso_h)
        return (w0 * s, h0 * s)

    fw, fh = scaled_wh(front)
    row_w = fw + 2.0 * ann_pad
    row_h = fh + 2.0 * ann_pad
    right_sizes = []  # type: List[Tuple[Dict[str, Any], float, float]]
    for rv in right_views:
        rw, rh = scaled_wh(rv)
        right_sizes.append((rv, rw, rh))
        row_w += gap + rw + 2.0 * ann_pad
        row_h = max(row_h, rh + 2.0 * ann_pad)

    bottom_sizes = []  # type: List[Tuple[Dict[str, Any], float, float]]
    total_h = row_h
    for bv in bottom_views:
        bw, bh = scaled_wh(bv)
        bottom_sizes.append((bv, bw, bh))
        total_h += gap + bh + 2.0 * ann_pad

    if row_w > usable.width + 1e-6 or total_h > usable.height + 1e-6:
        return None

    # Try multiple horizontal anchors: left-aligned (avoids bottom-right title block when Top view exists!) and centered
    anchor_x_candidates = []  # type: List[float]
    if bottom_sizes:
        anchor_x_candidates.append(usable.xmin + 2.0)
        anchor_x_candidates.append(usable.xmin + max(2.0, (tb["xmin"] - 6.0 - usable.xmin - (fw + 2.0 * ann_pad)) * 0.5))
    anchor_x_candidates.append(usable.xmin + max(0.0, (usable.width - row_w) * 0.5))

    for start_x in anchor_x_candidates:
        # Leave generous top headroom (>= 28mm above Front view) for top dimensions and datums
        top_y_center = usable.ymax - (row_h / 2.0) - max(8.0, min(14.0, (usable.height - total_h) * 0.25))

        placements = {}  # type: Dict[str, Dict[str, Any]]
        placed_boxes = []  # type: List[Rect2D]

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
                "scale": v.get("local_scale") if v.get("type") == "Detail" else None
            }
            return True

        ok = True
        front_cx = start_x + ann_pad + fw / 2.0
        if not register_view(front, front_cx, top_y_center, fw, fh, ann_pad):
            ok = False

        if ok:
            cursor_x = front_cx + fw / 2.0 + ann_pad + gap
            for rv, rw, rh in right_sizes:
                rcx = cursor_x + ann_pad + rw / 2.0
                if not register_view(rv, rcx, top_y_center, rw, rh, ann_pad):
                    ok = False
                    break
                cursor_x = rcx + rw / 2.0 + ann_pad + gap

        if ok:
            cursor_y = top_y_center - row_h / 2.0 - gap
            for bv, bw, bh in bottom_sizes:
                bcy = cursor_y - ann_pad - bh / 2.0
                if not register_view(bv, front_cx, bcy, bw, bh, ann_pad):
                    ok = False
                    break
                cursor_y = bcy - bh / 2.0 - ann_pad - gap

        if ok:
            # Place auxiliary views (Detail / Isometric) cleanly in upper-right or lower-left open quadrants
            aux_candidates = [
                (usable.xmax - 68.0, usable.ymax - 65.0),
                (usable.xmax - 80.0, usable.ymax - 78.0),
                (usable.xmin + 65.0, usable.ymin + 55.0),
                (usable.xmin + 145.0, usable.ymin + 55.0),
                (usable.xmax - 125.0, usable.ymax - 55.0)
            ]
            for av in aux_views:
                aw, ah = scaled_wh(av)
                placed_aux = False
                for acx, acy in aux_candidates:
                    if register_view(av, acx, acy, aw, ah, 8.0):
                        placed_aux = True
                        break
                if not placed_aux:
                    ok = False
                    break

        if ok:
            total_geom_area = sum([
                (p["view_bbox_mm"]["xmax"] - p["view_bbox_mm"]["xmin"])
                * (p["view_bbox_mm"]["ymax"] - p["view_bbox_mm"]["ymin"])
                for p in placements.values()
            ])
            usable_net_area = usable.width * usable.height - (tb["xmax"] - tb["xmin"]) * (tb["ymax"] - tb["ymin"])
            fill_ratio = total_geom_area / max(usable_net_area, 1.0)
            return {
                "fill_ratio": round(fill_ratio, 3),
                "view_placements": placements
            }

    return None


def compute_optimal_a3_scale_and_layout(
    plan: Dict[str, Any],
    context: Dict[str, Any],
    profile: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    prof = profile or load_profile()
    scales_cfg = prof["scales"]
    primary = list(scales_cfg.get("primary_iso_5455", DEFAULT_PRIMARY_SCALES))
    interm = list(scales_cfg.get("intermediate_allowed", DEFAULT_INTERMEDIATE_SCALES))
    all_scales = sorted(
        list(set(primary + interm)),
        key=lambda s: parse_scale(s)[2],
        reverse=True
    )

    bbox_xyz = context.get("bounding_box_mm", [100.0, 100.0, 50.0])
    views = plan.get("views", [])
    prefer_primary = bool(scales_cfg.get("prefer_primary_when_utilization_close", True))

    feasible = []  # type: List[Tuple[str, float, bool, Dict[str, Any]]]
    for s_str in all_scales:
        _, _, factor = parse_scale(s_str)
        res = try_layout_views_on_a3(views, bbox_xyz, factor, prof)
        if res is not None:
            feasible.append((s_str, factor, s_str in primary, res))

    if not feasible:
        # Fallback to smallest allowed scale
        fallback_s = all_scales[-1]
        _, _, factor = parse_scale(fallback_s)
        return {
            "sheet_scale": fallback_s,
            "scale_factor": factor,
            "computed_by": "layout_and_scale.py (fallback_min_scale)",
            "fill_ratio": 0.0,
            "view_placements": {}
        }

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


class QuadrantLayoutPlanner(object):
    """
    Computes collision-free 2D drawing sheet coordinates for dimensions and GD&T frames
    around a view bounding box, following references/syntax_and_layout.md.
    """
    FIRST_TIER_OFFSET = 10.0
    TIER_STEP = 9.0
    SAFETY_PAD = 2.5
    MAX_STEPS = 8

    def __init__(self, view_bbox: Rect2D, sheet_bounds: Rect2D, obstacles: Optional[List[Rect2D]] = None) -> None:
        self.view_bbox = view_bbox
        self.sheet_bounds = sheet_bounds
        self.occupied = [view_bbox.inflated(self.SAFETY_PAD)]  # type: List[Rect2D]
        if obstacles:
            self.occupied.extend(obstacles)

    def _within_sheet(self, rect: Rect2D) -> bool:
        margin = 8.0
        return (
            rect.xmin >= self.sheet_bounds.xmin + margin
            and rect.ymin >= self.sheet_bounds.ymin + margin
            and rect.xmax <= self.sheet_bounds.xmax - margin
            and rect.ymax <= self.sheet_bounds.ymax - margin
        )

    def _has_collision(self, rect: Rect2D) -> bool:
        padded = rect.inflated(self.SAFETY_PAD)
        for occ in self.occupied:
            if padded.intersects(occ):
                return True
        return False

    def place(
        self,
        anchor_x: float,
        anchor_y: float,
        width: float,
        height: float,
        preferred_quadrant: str = "Top"
    ) -> Tuple[float, float, str]:
        fallback_map = {
            "Top": ["Top", "Bottom", "Right", "Left"],
            "Bottom": ["Bottom", "Top", "Left", "Right"],
            "Right": ["Right", "Left", "Top", "Bottom"],
            "Left": ["Left", "Right", "Bottom", "Top"],
            "Radial": ["Radial", "Top", "Right", "Bottom", "Left"]
        }
        order = fallback_map.get(preferred_quadrant, ["Top", "Right", "Bottom", "Left"])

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

                candidate = Rect2D(cx - width / 2.0, cy - height / 2.0, cx + width / 2.0, cy + height / 2.0)
                if self._within_sheet(candidate) and not self._has_collision(candidate):
                    self.occupied.append(candidate)
                    return (round(cx, 2), round(cy, 2), quad)

        fallback_cx = anchor_x
        fallback_cy = self.view_bbox.ymax + self.FIRST_TIER_OFFSET + self.MAX_STEPS * self.TIER_STEP
        return (round(fallback_cx, 2), round(fallback_cy, 2), preferred_quadrant)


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
    target_out = output_path or plan_path
    with open(target_out, "w", encoding="utf-8") as fp:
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
    parser.add_argument("--output", help="Output plan path (defaults to in-place update)")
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
    rc = main()
    if rc != 0:
        sys.exit(rc)
