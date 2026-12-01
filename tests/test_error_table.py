"""Tests for eval/error_table.py (which context units count, KG hops). Run: python -m unittest discover -s tests -t ."""

import csv
import tempfile
import unittest
from pathlib import Path

from eval import error_table as et

R = [f"qc3626.d{i}.k1" for i in range(1, 13)]  # a retrieved list of 12 units


class ContextTests(unittest.TestCase):
    def test_rag_baseline_counts_only_top_k(self):
        items = et.context_items("rag_baseline", R[:10], None, size=5)
        self.assertEqual([u for u, _ in items], R[:5])
        present, missing = et.source_presence([R[0], R[6]], items)  # R[6] is retrieved at 7 but not in the prompt
        self.assertEqual((present, missing), (["d1.k1@1:vector"], [R[6]]))

    def test_k12_counts_twelve(self):
        items = et.context_items("rag_baseline_k12", R, None, size=12)
        self.assertEqual(et.source_presence([R[11]], items), (["d12.k1@12:vector"], []))

    def test_dense_system_needs_a_size(self):
        with self.assertRaises(ValueError):
            et.context_items("rag_baseline", R, None)

    def test_size_from_metadata(self):
        self.assertEqual(et.context_size({"system": "rag_baseline", "retrieval_config": {"dense": {"top_k": 5}}}), 5)
        self.assertEqual(et.context_size({"system": "rag_baseline_k12", "context_units": 12}), 12)
        self.assertIsNone(et.context_size({"system": "graphrag"}))

    def test_graph_origins_from_trace(self):
        trace = {"ranked": [{"unit": R[0], "origin": "entry"}, {"unit": R[1], "origin": "graph"},
                            {"unit": R[2], "origin": "vector"}]}
        items = et.context_items("graphrag_fill", R[:3], trace)
        self.assertEqual(et.source_presence([R[2], R[1], R[5]], items),
                         (["d3.k1@3:vector", "d2.k1@2:graph"], [R[5]]))

    def test_t2c_uses_its_own_ranked_list(self):
        trace = {"ranked": [{"unit": R[0], "origin": "entry"}],
                 "t2c": {"ranked": [{"unit": R[0], "origin": "entry"}, {"unit": R[4], "origin": "cypher"}]}}
        items = et.context_items("graphrag_t2c", [R[0], R[4]], trace)
        self.assertEqual(items, [(R[0], "entry"), (R[4], "cypher")])
        # not routed: the t2c record has no list of its own, the graphrag list is used
        items = et.context_items("graphrag_t2c", [R[0]], {"ranked": trace["ranked"], "t2c": {"ranked": []}})
        self.assertEqual(items, [(R[0], "entry")])

    def test_trace_mismatch_raises(self):
        with self.assertRaises(ValueError):
            et.context_items("graphrag", [R[1]], {"ranked": [{"unit": R[0], "origin": "entry"}]})


class KGHopsTests(unittest.TestCase):
    UNITS = {"qc3626.d1.k1", "qc3626.d2.k1", "qc3626.d3.k1"}

    def kg(self, hub_cap=20):
        edges = [("a", "b", "qc3626.d1.k1"), ("b", "c", "qc3626.d2.k1.a"),  # a point maps to its clause
                 ("hub", "x", "qc3626.d3.k1")] + [("hub", f"n{i}", "qc3626.d1.k1") for i in range(3)] + [("a", "hub", "qc3626.d1.k1")]
        return et.KG({"edges": [{"from": f, "to": t, "props": {"nguon": [s]}} for f, t, s in edges]},
                     self.UNITS, hub_cap)

    def test_hops_and_point_mapping(self):
        self.assertEqual(self.kg().hops(["a"], "qc3626.d2.k1"), 2)
        self.assertEqual(self.kg().hops(["a"], "qc3626.d1.k1"), 1)

    def test_hub_is_not_walked_through(self):
        self.assertEqual(self.kg(hub_cap=20).hops(["a"], "qc3626.d3.k1"), 2)
        self.assertEqual(self.kg(hub_cap=2).hops(["a"], "qc3626.d3.k1"), float("inf"))

    def test_unit_without_edges(self):
        self.assertEqual(self.kg().hops(["a"], "qc3626.d9.k9"), float("inf"))


class CauseFileTests(unittest.TestCase):
    def test_every_row_needs_one_known_cause(self):
        rows = [{"id": "dev-x", "system": "graphrag", "type": "multi"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.csv"
            for content, ok in (([("dev-x", "graphrag", "R1")], True), ([("dev-x", "graphrag", "Z")], False),
                                ([], False)):
                with path.open("w", encoding="utf-8", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(["id", "system", "cause"])
                    w.writerows(content)
                if ok:
                    et.check_causes(rows, path)
                else:
                    with self.assertRaises(ValueError):
                        et.check_causes(rows, path)


if __name__ == "__main__":
    unittest.main()
