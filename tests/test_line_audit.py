"""Regression cases for native annotation line/other-text crossings."""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "nx-iso-drafting", "scripts"))
from nx_line_audit import PAPER_PIXEL_MM, arc_interior_length, crossings, interior_length, line_conflicts, shifted_text_clearances


class LineAuditTests(unittest.TestCase):
    def test_plotted_section_ends_check_ink_without_inventing_a_full_cut_line(self):
        from nx_views import visible_cut_strokes
        ends = visible_cut_strokes((10.,4.),(10.,24.),5.)
        mark = {"lines":[dict(type="CuttingPlane",start=a,end=b) for a,b in ends]}
        row = {"lines":[dict(type="Leader",start=(3.,12.),end=(15.,12.))]}
        self.assertFalse(list(line_conflicts({"marker":mark,"dim":row})))
        row["lines"][0].update(start=(3.,6.),end=(15.,6.))
        self.assertEqual(list(line_conflicts({"marker":mark,"dim":row}))[0]["relationship"],"crossing")

    def test_datum_tip_can_join_only_its_proven_parent_at_the_attachment(self):
        parent = {"lines":[{"type":"Extension","start":[10.,25.],"end":[33.,25.]}]}
        datum = {"parent_dimension":"size","datum_mode":"DIM_LINE_ALIGNED","datum_tip":[31.,25.],
                 "lines":[{"type":"Leader","start":[31.,25.],"end":[31.,36.]}]}
        self.assertEqual(list(line_conflicts({"size":parent,"datum":datum})),[])
        self.assertEqual(list(line_conflicts({"other":parent,"datum":datum}))[0]["relationship"],"junction")
        datum["lines"][0]["start"] = [31.,20.]
        self.assertEqual(list(line_conflicts({"size":parent,"datum":datum}))[0]["relationship"],"crossing")

    def test_radial_leader_does_not_pass_through_linear_dimension_band(self):
        def line(kind, a, b):
            return {"type":kind,"start":a,"end":b}
        rows = {
            "length":{"view_id":"one","linear":{"axis":0,"tier_mm":52.},
                      "lines":[line("Leader",(15.,52.),(70.,52.)),line("Extension",(15.,38.),(15.,54.))]},
            "bore":{"view_id":"one","lines":[line("Leader",(55.,37.),(78.,66.))]},
        }
        hit, = line_conflicts(rows)
        self.assertEqual(hit["relationship"],"crossing")
        rows["bore"]["lines"] = [line("Leader",(55.,37.),(88.,48.))]
        self.assertEqual(list(line_conflicts(rows)),[])

    def test_nearly_parallel_radial_landing_cannot_merge_with_other_ink(self):
        rows = {
            "angle":{"lines":[dict(type="Extension", start=(21.,40.), end=(90.,40.))]},
            "bore":{"radial":True,"lines":[dict(type="Stub", start=(30.,39.88), end=(65.,39.88))]},
        }
        hit, = line_conflicts(rows)
        self.assertEqual(hit["relationship"],"parallel_ink_clearance")
        rows["bore"]["lines"][0].update(start=(30.,38.9),end=(65.,38.9))
        self.assertFalse(list(line_conflicts(rows)))

    def test_unrelated_ink_cannot_separate_a_hole_landing_from_its_frame(self):
        rows = {
            "angle":{"lines":[dict(type="Extension", start=(9.,28.), end=(58.,28.))]},
            "bore":{"lines":[dict(type="Stub", start=(12.,30.), end=(49.,30.))]},
            "frame":{"lines":[],"stacked_radial_parent":"bore",
                     "text_bbox_mm":dict(xmin=14.,xmax=50.,ymin=19.,ymax=26.)},
        }
        hit, = crossings(rows)
        self.assertEqual(hit["region"],"radial_frame_gap")
        rows["angle"]["lines"][0].update(start=(9.,26.),end=(58.,26.))
        self.assertEqual(crossings(rows)[0]["region"],"radial_frame_gap")
        rows["bore"]["lines"][0].update(start=(12.,27.),end=(49.,27.))
        rows["angle"]["lines"][0].update(start=(9.,28.),end=(58.,28.))
        self.assertFalse(crossings(rows))

    def test_foreign_line_at_the_top_of_radial_text_fails_print_clearance(self):
        line = dict(type="Extension", start=(2.,31.1), end=(60.,31.1))
        rows = {"other":{"lines":[line]},
                "hole":{"radial":True,"lines":[],"text_bbox_mm":dict(xmin=12.,xmax=30.,ymin=25.,ymax=31.)}}
        self.assertEqual(crossings(rows)[0]["region"],"radial_text_clearance")
        line.update(start=(2.,32.),end=(60.,32.))
        self.assertFalse(crossings(rows))

    def test_radial_stem_cannot_cross_a_filled_datum_triangle(self):
        leader = dict(type="Leader",start=(2.,20.),end=(18.,0.))
        rows = {"hole":{"radial":True,"lines":[leader]},
                "datum":{"lines":[],"text_bbox_mm":dict(xmin=4.,xmax=8.,ymin=2.,ymax=6.),
                         "datum_triangle_bbox_mm":dict(xmin=9.,xmax=12.,ymin=7.,ymax=10.)}}
        self.assertEqual(crossings(rows)[0]["region"],"datum_triangle")

    def test_angle_arc_can_join_an_equal_baseline_but_cannot_cross_another_ray(self):
        arc = dict(type="DimensionArc",center=(0.,0.),radius=10.,start_angle_rad=0.,end_angle_rad=math.pi,
                   start=(10.,0.),end=(-10.,0.))
        baseline = dict(type="Extension",start=(-4.,0.),end=(-12.,0.))
        phase = dict(type="Extension",start=(-4.,0.),end=(-18.,0.))
        rows = {"straight":dict(view_id="one",lines=[arc,baseline]),"phase":dict(view_id="one",lines=[phase])}
        self.assertEqual(list(line_conflicts(rows)),[])
        phase.update(start=(-4.,1.),end=(-18.,1.))
        self.assertTrue(list(line_conflicts(rows)))
    def test_shifted_360_touches_native_horizontal_measurement_line(self):
        run = {"text":["360"], "origin":[273.7735026918963,248.4], "angle":0.,
               "box":{"xmin":0., "xmax":8.165461725394897, "ymin":0., "ymax":3.5}}
        line = {"type":"Leader","start":[193.,248.39999999999998],"end":[343.,248.39999999999998]}
        rows = {"D_01":{"text_components":[run],"is_dimension":True,"lines":[]},
                "D_07":{"is_dimension":True,"lines":[line]}}
        hit, = shifted_text_clearances(rows, {"D_01"})
        self.assertEqual((hit["text_owner"],hit["line_owner"],hit["line_type"]),("D_01","D_07","Leader"))
        self.assertAlmostEqual(hit["centerline_gap_mm"], 0.)
        self.assertAlmostEqual(hit["ink_gap_mm"], -.5)
        run["origin"][1] += .5 + PAPER_PIXEL_MM - .01
        self.assertTrue(shifted_text_clearances(rows, {"D_01"}))
        run["origin"][1] += .02
        self.assertFalse(shifted_text_clearances(rows, {"D_01"}))

    def test_shift_follows_associated_child_while_excluding_normal_attachment(self):
        run = {"text":["B"],"origin":[1.,2.],"angle":math.pi/2.,
               "box":{"xmin":0.,"xmax":3.,"ymin":0.,"ymax":1.}}
        line = {"type":"Leader","start":[-2.,3.],"end":[4.,3.]}
        rows = {"parent":{"is_dimension":True,"text_components":[],"lines":[line]},
                "child":{"parent_dimension":"parent","attachment_method":"associative_origin",
                         "text_components":[run],"lines":[line]},
                "center_mark":{"is_dimension":False,"lines":[line]}}
        self.assertFalse(shifted_text_clearances(rows, {"parent"}))
        rows["unrelated"] = {"is_dimension":True,"lines":[line]}
        hit, = shifted_text_clearances(rows, {"parent"})
        self.assertEqual((hit["text_owner"],hit["line_owner"]),("child","unrelated"))
        self.assertFalse(shifted_text_clearances(rows, set()))

    def test_finite_extent_keeps_a_projected_line_outside_rotated_text(self):
        run = {"text":["360"],"origin":[10.,20.],"angle":math.pi/2.,
               "box":{"xmin":0.,"xmax":4.,"ymin":0.,"ymax":2.}}
        line = {"type":"Leader","start":[1.,20.],"end":[7.,20.]}
        rows = {"target":{"text_components":[run],"lines":[]},
                "other":{"is_dimension":True,"lines":[line]}}
        self.assertFalse(shifted_text_clearances(rows, {"target"}))
        line["end"] = [7.5,20.]
        hit, = shifted_text_clearances(rows, {"target"})
        self.assertAlmostEqual(hit["centerline_gap_mm"],.5)

    def test_native_arc_enters_other_ted_frame_outside_its_text(self):
        arc = {
            "type": "DimensionArc",
            "center": [152.5, 206.25],
            "radius": 52.25,
            "start_angle_rad": 0.0,
            "end_angle_rad": math.pi,
            "start": [204.75, 206.25],
            "end": [100.25, 206.25],
        }
        frame = {
            "origin": [186.82710915945938, 207.05852574834134],
            "angle": 0.0,
            "box": {"xmin": 0.0, "xmax": 18.908930741190773, "ymin": 0.0, "ymax": 7.0},
        }
        rows = {
            "D10": {
                "text_bbox_mm": {"xmin": 148.0, "xmax": 156.0, "ymin": 268.0, "ymax": 271.0},
                "lines": [arc],
            },
            "D11": {
                "text_bbox_mm": {"xmin": 188.58, "xmax": 203.99, "ymin": 208.81, "ymax": 212.31},
                "frames": [frame],
                "lines": [],
            },
        }
        (hit,) = crossings(rows)
        self.assertEqual(hit["region"], "basic_dimension_frame")
        self.assertAlmostEqual(hit["length_inside_mm"], 6.728, places=3)

    def test_housing_section_letter_clears_shifted_180_degree_arc(self):
        letter = {"xmin": 160.72, "xmax": 164.28, "ymin": 250.75, "ymax": 255.75}
        arc = {"center": [152.5, 206.25], "radius": 46.25, "start_angle_rad": 0.0, "end_angle_rad": math.pi}
        self.assertAlmostEqual(arc_interior_length(arc, letter), 3.340, places=3)
        arc["radius"] += 6.0
        self.assertEqual(arc_interior_length(arc, letter), 0.0)

    def test_reopened_housing_arc_crosses_control_frame(self):
        arc = {
            "center": [152.5, 206.25],
            "radius": 54.51391233131392,
            "start_angle_rad": 0.0,
            "end_angle_rad": math.pi,
        }
        frame = {"xmin": 203.18, "ymin": 202.02, "xmax": 247.08, "ymax": 209.02}
        self.assertAlmostEqual(arc_interior_length(arc, frame), 2.621, places=3)

    def test_dimension_arc_cuts_text_while_its_chord_misses(self):
        box = {"xmin": -2.0, "ymin": 9.0, "xmax": 2.0, "ymax": 11.0}
        arc = {
            "type": "DimensionArc",
            "center": [0.0, 0.0],
            "radius": 10.0,
            "start_angle_rad": 0.0,
            "end_angle_rad": math.pi,
            "start": [10.0, 0.0],
            "end": [-10.0, 0.0],
        }
        self.assertEqual(interior_length(arc["start"], arc["end"], box), 0.0)
        self.assertAlmostEqual(arc_interior_length(arc, box), 20.0 * math.asin(1.85 / 10.0))
        self.assertFalse(crossings({"same": {"lines": [arc], "text_bbox_mm": box}}))
        arc["start_angle_rad"], arc["end_angle_rad"] = 1.5 * math.pi, 0.5 * math.pi
        self.assertAlmostEqual(arc_interior_length(arc, box), 10.0 * math.asin(1.85 / 10.0))

    def test_native_flip_dimensions_cross_frame_in_both_directions(self):
        rows = {
            "D_07": {
                "text_bbox_mm": {"xmin": 270, "ymin": 260, "xmax": 275, "ymax": 264},
                "lines": [
                    {"type": "Extension", "start": [343.0, 217.4], "end": [343.0, 250.4]},
                    {"type": "Leader", "start": [193.0, 248.4], "end": [343.0, 248.4]},
                ],
            },
            "G_01": {
                "text_bbox_mm": {"xmin": 284.81, "ymin": 242.65, "xmax": 348.17, "ymax": 249.65},
                "lines": [],
            },
        }
        expected = [6.7, 58.04]
        for changed in (None, "G_01", "D_07"):
            self.assertEqual([hit["length_inside_mm"] for hit in crossings(rows, changed)], expected)
        self.assertEqual(crossings(rows, "different"), [])

    def test_boundary_tips_and_actual_parent_leader(self):
        box = {"xmin": 0.0, "ymin": 0.0, "xmax": 10.0, "ymax": 5.0}
        self.assertEqual(interior_length([-3, 0], [11, 0], box), 0.0)
        self.assertEqual(interior_length([-3, 1], [0, 1], box), 0.0)
        owner = {
            "text_bbox_mm": box,
            "lines": [{"type": "Leader", "start": [-3.0, 2.0], "end": [0.55, 2.0]}],
            "attachment_method": "dimension_leader",
            "parent_dimension": "D",
        }
        records = {"G": owner, "D": {"text_bbox_mm": box, "lines": []}}
        self.assertFalse(crossings(records))
        owner["parent_dimension"] = "other"
        self.assertTrue(crossings(records))
        owner["parent_dimension"] = "D"
        owner["lines"][0]["end"] = [20.0, 2.0]
        self.assertTrue(crossings(records))


if __name__ == "__main__":
    unittest.main()
