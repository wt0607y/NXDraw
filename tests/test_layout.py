import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL = Path(__file__).resolve().parents[1] / "skills" / "nx-iso-drafting"
sys.path.insert(0, str(SKILL / "scripts"))
from layout_and_scale import (QuadrantLayoutPlanner, Rect2D, apply_scale_adjustment,
                              compute_optimal_a3_scale_and_layout, first_angle_offset, layout_patch_requests,
                              linear_text_mode, load_profile, pack_linear_dimensions, segment_contact)


class LayoutCases(unittest.TestCase):
    def setUp(self):
        fixture = SKILL / "examples" / "01_joint_housing"
        self.plan = json.loads((fixture / "expected_plan.json").read_text(encoding="utf-8"))
        self.context = json.loads((fixture / "input_context.json").read_text(encoding="utf-8"))

    def test_first_angle_with_parent(self):
        self.plan["views"] = [
            {"view_id": "F", "type": "Front", "projection_direction": [0, -1, 0]},
            {"view_id": "R", "type": "Side", "parent_view_id": "F", "projection_direction": [1, 0, 0]},
            {"view_id": "T", "type": "Top", "parent_view_id": "F", "projection_direction": [0, 0, 1]},
        ]
        placements = compute_optimal_a3_scale_and_layout(self.plan, self.context)["view_placements"]
        f, r, t = (placements[v]["center_mm"] for v in ("F", "R", "T"))
        self.assertLess(r[0], f[0])
        self.assertEqual(r[1], f[1])
        self.assertLess(t[1], f[1])
        self.assertEqual(t[0], f[0])

    def test_bottom_parent_keeps_x_direction_and_reverses_paper_up(self):
        self.assertEqual(first_angle_offset([0, 0, -1], [-1, 0, 0]), (1, 0))
        self.assertEqual(first_angle_offset([0, 0, -1], [1, 0, 0]), (-1, 0))
        self.assertEqual(first_angle_offset([0, 0, -1], [0, 1, 0]), (0, 1))
        self.assertEqual(first_angle_offset([0, 0, 1], [0, 1, 0]), (0, -1))

    def test_two_sheets_do_not_compete_for_paper_space(self):
        self.plan["sheets"] = [{"sheet_id":"S1","name":"First"}, {"sheet_id":"S2","name":"Second"}]
        self.plan["views"] = [dict(self.plan["views"][0], view_id="V_ONE", sheet_id="S1"),
                              dict(self.plan["views"][0], view_id="V_TWO", sheet_id="S2")]
        layout = compute_optimal_a3_scale_and_layout(self.plan, self.context)
        p = layout["view_placements"]
        self.assertEqual(p["V_ONE"]["center_mm"], p["V_TWO"]["center_mm"])
        self.assertEqual((p["V_ONE"]["sheet_id"],p["V_TWO"]["sheet_id"]), ("S1","S2"))
        self.plan["views"][1]["parent_view_id"] = "V_ONE"
        with self.assertRaisesRegex(ValueError, "same sheet"):
            compute_optimal_a3_scale_and_layout(self.plan, self.context)

    def test_seven_views_rejected(self):
        self.plan["views"] += [dict(self.plan["views"][1], view_id="V_S" + str(n)) for n in range(5)]
        with self.assertRaisesRegex(ValueError, "No complete A3"):
            compute_optimal_a3_scale_and_layout(self.plan, self.context)

    def test_explicit_sheet_ratios_with_cross_sheet_detail(self):
        self.plan["sheets"] = [dict(sheet_id="MAIN", name="Main", sheet_scale="1:2"),
                               dict(sheet_id="DETAIL", name="Detail", sheet_scale="1:1")]
        self.plan["views"] = [dict(self.plan["views"][0], view_id="V_MAIN", sheet_id="MAIN"),
                              dict(view_id="V_DETAIL", type="Detail", sheet_id="DETAIL",
                                   parent_view_id="V_MAIN", local_scale="2:1", detail_radius_mm=13.,
                                   projection_direction=[0,0,1])]
        layout = compute_optimal_a3_scale_and_layout(self.plan,self.context)
        self.assertEqual(layout["sheet_scale"],"1:2")
        self.assertEqual(layout["view_placements"]["V_MAIN"]["scale"],"1:2")
        self.assertEqual(layout["view_placements"]["V_DETAIL"]["scale"],"2:1")

    def test_shared_occupancy_and_patch_validation(self):
        other_annotations = []
        sheet = Rect2D(0, 0, 420, 297)
        view = Rect2D(90, 140, 186, 236)
        first = QuadrantLayoutPlanner(view, sheet, shared_occupied=other_annotations)
        second = QuadrantLayoutPlanner(view, sheet, shared_occupied=other_annotations)
        a = first.place(138, 236, 24, 6, "Top")
        b = second.place(138, 236, 24, 6, "Top")
        self.assertNotEqual(a, b)
        with self.assertRaisesRegex(ValueError, "collision-free"):
            first.place(138, 236, 24, 6, "Top", shift=(0, 1000), required_quadrant=True)
        with self.assertRaisesRegex(ValueError, "Unknown"):
            layout_patch_requests([{"target_id": "bogus", "action": "SHIFT"}], {"D_01"})
        with self.assertRaisesRegex(ValueError, "finite"):
            layout_patch_requests([{"target_id":"D_01", "action":"FLIP_QUADRANT", "new_quadrant":"Bottom",
                                    "shift_dx_mm":"-75"}], {"D_01"})

    def test_external_dim_chain_on_translated_unequal_spans(self):
        view = Rect2D(80, 65, 227, 164)
        def item(key, a, b, y1=164., y2=164.):
            return dict(id=key, view="new", axis=0, side="Top", span=b-a,
                        points=((a,y1),(b,y2)), text_width=9., text_height=6.5, arrow=3.)
        out = pack_linear_dimensions([item("outer",80.,227.), item("b",111.,211.), item("a",80.,111.)],
                                     {"new":view}, Rect2D(25,10,410,287), {"new":()})
        self.assertEqual(out["a"]["tier_mm"], out["b"]["tier_mm"])
        self.assertEqual(out["a"]["tier_mm"] - view.ymax, 10.)
        self.assertEqual(out["outer"]["tier_mm"] - out["b"]["tier_mm"], 8.5)

    def test_finite_strokes_classify_near_endpoint_and_collinear_extension(self):
        self.assertEqual(segment_contact((0,0),(300,0),(1,-2),(1,2)),"crossing")
        self.assertEqual(segment_contact((0,0),(20,0),(4,0),(4,8)),"junction")
        self.assertEqual(segment_contact((0,0),(20,0),(0,0),(7,0)),"overlap")
        self.assertEqual(segment_contact((0,0),(20,0),(20,0),(30,0)),"endpoint")
        self.assertIsNone(segment_contact((0,0),(20,0),(21,-2),(21,2)))
        self.assertEqual([linear_text_mode(s,9.,3.) for s in (65.,15.,7.)],
                         ["normal","arrows_outside","outside_text"])

    def test_crossing_revisits_a_preferred_side_before_failing(self):
        view = Rect2D(60,80,180,160)
        rows = [
            dict(id="depth",view="V",axis=0,side="Top",span=18,
                 points=((130,100),(148,100)),text_width=5.,text_height=4.,arrow=3.5),
            dict(id="width",view="V",axis=1,side="Right",span=35,locked_side=True,
                 points=((112,122),(112,157)),text_width=8.,text_height=4.,arrow=3.5),
        ]
        layout = pack_linear_dimensions(rows,{"V":view},Rect2D(25,10,410,287),{"V":()})
        self.assertEqual(layout["depth"]["side"],"Bottom")
        self.assertEqual(layout["width"]["side"],"Right")

    def test_size_tier_reserves_the_inline_control_frame_and_its_stroke(self):
        view = Rect2D(80.,100.,120.,180.)
        sheet = Rect2D(25.,10.,410.,287.)
        size = dict(id="bore",view="V",axis=1,side="Right",locked_side=True,span=54.,
                    points=((120.,115.),(120.,169.)),text_width=20.,text_height=6.,arrow=3.)
        occupied = {"V":(Rect2D(126.,109.,134.,114.),)}
        self.assertEqual(pack_linear_dimensions([size],{"V":view},sheet,occupied)["bore"]["tier"],0)
        size["size_frames"] = [dict(id="frame",side="Bottom",surface=False,length=32.)]
        packed = pack_linear_dimensions([size],{"V":view},sheet,occupied)["bore"]
        self.assertGreater(packed["tier"],0)
        self.assertEqual(packed["frame_stations"]["frame"][:2],((packed["tier_mm"],115.),"Bottom"))

    def test_scale_recomputed_without_editing_plan(self):
        before = json.dumps(self.plan, sort_keys=True)
        layout = apply_scale_adjustment(self.plan, self.context, load_profile(),
                                        {"need_rescale": True, "suggested_scale": "1:2"})
        self.assertEqual(layout["sheet_scale"], "1:2")
        self.assertEqual(len(layout["view_placements"]), len(self.plan["views"]))
        self.assertEqual(json.dumps(self.plan, sort_keys=True), before)
        with self.assertRaisesRegex(ValueError, "No complete"):
            apply_scale_adjustment(self.plan, self.context, load_profile(),
                                   {"need_rescale": True, "suggested_scale": "10:1"})

    def test_input_plan_immutable_on_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / "plan.json"
            context = Path(directory) / "context.json"
            raw = json.dumps(self.plan).encode("utf-8")
            plan.write_bytes(raw)
            context.write_text(json.dumps(self.context), encoding="utf-8")
            command = [sys.executable, "-B", str(SKILL / "scripts" / "layout_and_scale.py"),
                       "--plan", str(plan), "--context", str(context)]
            def run(*args):
                return subprocess.run(command + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode
            self.assertEqual(run(), 0)
            self.assertTrue((Path(directory) / "plan.layout.json").is_file())
            self.assertNotEqual(run("--output", str(plan)), 0)
            self.assertEqual(plan.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
