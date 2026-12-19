"""Run with python -m unittest discover -s tests -p test_extraction.py."""

import math
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "nx-iso-drafting", "scripts"))
from extract_geometry import cylinder_angular_span, cylinder_interval, dot, hole_wall_evidence, part_units, rectangular_grid
from nx_extract_context import body_sources, cluster_hole_patterns, finalize_features, material_finish, select_instance


def hole(x, y, depth=8.0, spec=None):
    return {
        "feat_id": "F_00",
        "type": "CylindricalFace",
        "is_internal": True,
        "diameter_mm": 5.0,
        "axis": [0.0, 0.0, 1.0],
        "centroid_mm": [x, y, 0.0],
        "axis_point_mm": [x, y, 0.0],
        "axis_interval_mm": [0.0, depth],
        "depth_mm": depth,
        "thread_spec": spec,
        "source_faces": [{"part_path": "a.prt", "face_journal_id": str((x, y))}],
    }


class ExtractionTests(unittest.TestCase):
    def test_oblique_hole_extrema_supply_three_independent_parasolid_directions(self):
        direction = 1.0 / math.sqrt(2.0)
        axis = [direction, 0.0, direction]
        calls = []

        def ask_extreme(tag, primary, secondary, tertiary):
            self.assertEqual(tag, 7)
            for vector in (primary, secondary, tertiary):
                self.assertAlmostEqual(dot(vector, vector), 1.0)
            for a, b in ((primary, secondary), (primary, tertiary), (secondary, tertiary)):
                self.assertAlmostEqual(dot(a, b), 0.0)
            calls.append(primary)
            return tag, [5.0 * c for c in primary]

        uf = SimpleNamespace(Modeling=SimpleNamespace(AskExtreme=ask_extreme))
        lo, hi = cylinder_interval(uf, 7, axis, None, 1.0)
        self.assertEqual(len(calls), 2)
        self.assertAlmostEqual(lo, -5.0)
        self.assertAlmostEqual(hi, 5.0)

    def test_empty_solid_placeholder_is_excluded_from_occurrence_geometry(self):
        faces = [object()]
        solid = SimpleNamespace(IsSolidBody=True, GetFaces=lambda: faces)
        placeholder = SimpleNamespace(IsSolidBody=True, GetFaces=lambda: [])
        component_part = SimpleNamespace(LoadFully=lambda: None, Bodies=[placeholder, solid])
        root = SimpleNamespace(LoadFully=lambda: None, Bodies=[placeholder])
        occurrence_body = object()

        def find_occurrence(body):
            self.assertIs(body, solid)
            return occurrence_body

        occurrence = SimpleNamespace(Prototype=component_part, FindOccurrence=find_occurrence)
        self.assertEqual(body_sources(root, None, [], False), [])
        self.assertEqual(body_sources(root, None, [(None, '/'), (occurrence, '/box')], True),
                         [(occurrence_body, solid, faces, component_part, '/box', occurrence)])

    def test_template_material_attribute(self):
        attributes = {"MATERIALS": "铝合金 6061-T6"}
        part = SimpleNamespace(
            GetStringUserAttribute=lambda title, index: attributes[title],
            GetUserAttributes=lambda: [],
        )
        result = material_finish(part)
        self.assertEqual(result["material"], "铝合金 6061-T6")
        self.assertEqual(result["property_sources"]["material"], "attribute:MATERIALS")

    def test_dissimilar_holes_survive_grouping(self):
        for sample in ([hole(1, 1), hole(4, 7, 2), hole(9, 8, 6)], [hole(1, 1), hole(4, 7), hole(9, 8)]):
            features = cluster_hole_patterns(sample, [0.0, 0.0, 0.0, 20.0, 20.0, 8.0])
            self.assertEqual(len(features), 3)
            self.assertEqual({f["depth_mm"] for f in features}, {f["depth_mm"] for f in sample})

    def test_groups_keep_all_members_and_confirm_design(self):
        sample = [
            hole(20 * math.cos(i * math.pi / 16.0), 20 * math.sin(i * math.pi / 16.0)) for i in range(32)
        ]
        (group,) = cluster_hole_patterns(sample, [0.0, 0.0, 0.0, 60.0, 60.0, 8.0])
        self.assertEqual(group["pattern_kind"], "pcd")
        self.assertEqual(len(group["members"]), 32)
        self.assertEqual(len(group["source_faces"]), 32)
        self.assertAlmostEqual(group["pcd_mm"], 40.0)
        group = [hole(0, 0), hole(12, 0)]
        for f in group:
            f["_declared_pattern"] = "dowels"
            f["_declared_pcd"] = 12.0
        (result,) = cluster_hole_patterns(group, [])
        self.assertEqual(result["pcd_mm"], 12.0)
        self.assertEqual(result["pattern_kind"], "declared")

    def test_distinct_threads_and_planes(self):
        points = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
        features = [hole(x, y, spec=s) for (x, y), s in zip(points, ["M6x1", "M6x1", "M6x0.75", "M6x0.75"])]
        self.assertEqual(len(cluster_hole_patterns(features, [])), 4)
        self.assertTrue(rectangular_grid([[x, y, 0.0] for x, y in points], [0.0, 0.0, 1.0]))
        self.assertFalse(rectangular_grid([[x, y, i] for i, (x, y) in enumerate(points)], [0.0, 0.0, 1.0]))

    def test_grouped_assembly_holes_retain_their_coordinate_space(self):
        sample = [hole(x, y) for x in (0.0, 10.0) for y in (0.0, 20.0)]
        for feature in sample:
            feature["coordinate_space"] = "assembly"
        group, = cluster_hole_patterns(sample, [])
        self.assertEqual(group["coordinate_space"], "assembly")
        sample[0]["coordinate_space"] = "prototype"
        features = cluster_hole_patterns(sample, [])
        self.assertEqual(sum(f.get("count", 1) for f in features if f["coordinate_space"] == "prototype"), 1)

    def test_cylindrical_fillet_array_is_not_a_hole_pattern(self):
        uf = SimpleNamespace(Modeling=SimpleNamespace(
            AskFaceUvMinmax=lambda tag: [0.0, math.pi / 2.0, -0.02, 0.02],
            AskFacePeriodicity=lambda tag: (1, 2.0 * math.pi, 0, 0.0)))
        span = cylinder_angular_span(uf, 7)
        self.assertAlmostEqual(span, 90.0)
        features = [hole(x, y) for x in (0.0, 10.0) for y in (0.0, 20.0)]
        for f in features:
            f["cylindrical_span_deg"] = span
        self.assertEqual(len(cluster_hole_patterns(features, [])), 4)

    def test_identifier_and_instance_ambiguities(self):
        features = finalize_features([{"feat_id": "F_01"}, {"feat_id": "F_03"}], [4.0, 5.0, 6.0])
        self.assertEqual(features[-1]["feat_id"], "F_04")
        with self.assertRaises(ValueError):
            finalize_features([{"feat_id": "F_01"}, {"feat_id": "F_01"}], [4.0, 5.0, 6.0])
        instances = [(SimpleNamespace(Name="plate", DisplayName="plate"), p) for p in ("/top/a", "/top/b")]
        with self.assertRaises(ValueError):
            select_instance(instances, "plate")
        self.assertEqual(select_instance(instances, "/top/b"), instances[1])
        self.assertEqual(part_units(SimpleNamespace(PartUnits="Inches")), ("inch", 25.4))

    def test_real_boundary_beats_parallel_neighbor_and_uf_failure(self):
        target, neighbor = hole(15.2, 15), hole(22.2, 15)

        def row(t, kind, f=None):
            return {
                "obj": SimpleNamespace(Tag=t),
                "kind": kind,
                "direction": [1.0, 0.0, 0.0],
                "feature": f,
                "source": {"face_journal_id": str(t), "part_path": "p.prt"},
            }

        def measure(a, b, *unused):
            return ({2: 2.0, 3: 0.2}[b], None, None)

        rows = [row(1, 16, target), row(2, 16, neighbor), row(3, 22)]
        uf = SimpleNamespace(Modeling=SimpleNamespace(AskMinimumDist=measure))
        ev = hole_wall_evidence(uf, rows[0], rows, 1.0)
        self.assertEqual(ev["status"], "measured")
        self.assertAlmostEqual(ev["min_wall_mm"], 0.2)
        self.assertAlmostEqual(ev["neighbor_holes"][0]["axis_distance_mm"], 7.0)
        upper_boss = row(5, 16)
        upper_boss["bbox_mm"] = [0.0, 0.0, 8.0, 30.0, 30.0, 20.0]
        self.assertEqual(hole_wall_evidence(uf, rows[0], rows + [upper_boss], 1.0)["status"], "measured")
        rows.append(row(4, 43))
        self.assertEqual(hole_wall_evidence(uf, rows[0], rows, 1.0)["status"], "unverified")


if __name__ == "__main__":
    unittest.main()
