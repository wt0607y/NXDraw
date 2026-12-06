import math
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "nx-iso-drafting", "scripts"))
from nx_annotation_text import _basic_frames, component_crossings, dimension_presentation
from nx_compat import VerificationError


class OwnTextTests(unittest.TestCase):
    def test_radial_text_measures_over_connected_horizontal_landing(self):
        text = {"origin":[14.,10.],"angle":0.,"box":{"xmin":0.,"xmax":15.,"ymin":0.,"ymax":3.5}}
        leader = {"type":"Leader","start":[5.,13.],"end":[12.,9.]}
        landing = {"type":"Stub","start":[12.,9.],"end":[30.,9.]}
        with patch("nx_annotation_text.native_lines",return_value=[leader,landing]) as strokes, \
                patch("nx_annotation_text.native_arrows",return_value=[(5.,13.)]), \
                patch("nx_annotation_text.native_basic_frames",return_value=[]), \
                patch("nx_annotation_text.text_components",return_value=[text]):
            self.assertEqual(dimension_presentation(None,object())["paper_text_span_mm"],15.)
            strokes.return_value = [leader,dict(landing,end=[15.,9.])]
            with self.assertRaises(VerificationError):
                dimension_presentation(None,object())
            strokes.return_value = [leader,landing]
            text["angle"] = .1
            with self.assertRaises(VerificationError):
                dimension_presentation(None,object())

    def test_angular_lettering_uses_available_paper_arc_length(self):
        obj = type("MinorAngularDimension", (), {"ComputedSize":60.,
                   "GetLineAndArrowPreferences":lambda self:SimpleNamespace(ArrowheadLength=3.)})()
        text = dict(origin=[10.,20.],angle=0.,box={"xmin":0.,"xmax":16.,"ymin":0.,"ymax":3.5})
        arc = dict(type="DimensionArc",radius=39.,start_angle_rad=math.pi/3.,end_angle_rad=2.*math.pi/3.)
        narrow = dict(type="NarrowLeader",start=[10.,15.],end=[12.,17.])
        with patch("nx_annotation_text.native_lines",return_value=[arc]) as strokes, \
                patch("nx_annotation_text.native_basic_frames",return_value=[]), \
                patch("nx_annotation_text.text_components",return_value=[text]):
            self.assertFalse(dimension_presentation(None,obj)["narrow_leader"])
            strokes.return_value = [arc,narrow]
            with self.assertRaisesRegex(VerificationError,"fits"):
                dimension_presentation(None,obj)
            arc["radius"] = 10.
            self.assertTrue(dimension_presentation(None,obj)["narrow_leader"])

    def test_ted_baseline_touch_enters_the_observed_box(self):
        x0, x1, y0, y1 = 199.54982376368, 218.458754504871, 204.52782046692, 211.52782046692
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        edges = [
            {"type": "Tolerance", "start": a, "end": b} for a, b in zip(corners, corners[1:] + corners[:1])
        ]
        text = {
            "text": ["22.5°"],
            "origin": [201.29982376368, 206.27782046692],
            "angle": 0.0,
            "box": {"xmin": 0.0, "xmax": 15.408930741, "ymin": 0.0, "ymax": 3.5},
        }
        extension = {"type": "Extension", "start": [186.516666667, 206.25], "end": [211.32316321619, 206.25]}
        frames = _basic_frames(edges, [text])
        self.assertEqual(len(frames), 1)
        self.assertFalse(component_crossings([text], [extension], ("Extension",)))
        self.assertEqual(
            component_crossings(frames, edges + [extension], ("Extension",))[0]["length_inside_mm"], 11.623
        )

    def test_fcf_leader_crosses_text_but_border_and_underline_do_not_count(self):
        text = {
            "origin": [349.17, 176.8333],
            "angle": 0.0,
            "text": ["0.02"],
            "box": {"xmin": 0.0, "xmax": 26.8139, "ymin": -1.75, "ymax": 5.25},
        }
        line = {"type": "Leader", "start": [375.9839, 178.5833], "end": [295.17, 178.5833]}
        self.assertEqual(component_crossings([text], [line], ("Leader",))[0]["length_inside_mm"], 26.514)
        self.assertFalse(component_crossings([text], [dict(line, type="Annotation")], ("Leader",)))
        self.assertFalse(component_crossings([text], [dict(line, start=[349.17, 178.5833])], ("Leader",)))

    def test_rotated_component_keeps_its_own_axes(self):
        text = {
            "origin": [10.0, 20.0],
            "angle": math.pi / 2,
            "text": ["45°"],
            "box": {"xmin": 0.0, "xmax": 6.0, "ymin": 0.0, "ymax": 3.0},
        }
        crossing = {"type": "Leader", "start": [5.0, 23.0], "end": [12.0, 23.0]}
        self.assertEqual(component_crossings([text], [crossing], ("Leader",))[0]["length_inside_mm"], 2.7)


if __name__ == "__main__":
    unittest.main()
