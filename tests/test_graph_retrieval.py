"""Tests for src/retrieval/graph.py. Run from the repo root:  python -m unittest discover -s tests -t .

FakeGraphSession answers the three graph-retrieval queries (src/kg/queries.py GRAPH_*) from an in-memory graph, with
the same semantics as the Cypher. GraphRetrievalNeo4jTests loads the same fixture into the local Neo4j inside a
transaction that is rolled back and checks that the real Cypher gives the same walk; it is skipped unless
RUN_NEO4J_TESTS=1. It also checks the inheritance of d44.k1.g6 on the loaded semantic layer (read only).
"""

import math
import os
import unittest
from collections import Counter

from src.kg import queries as q
from src.retrieval import graph as gr

DOC = "test.g"


def U(path: str) -> str:
    return f"{DOC}.{path}"


class FakeGraph:
    def __init__(self, nodes: dict[str, dict], edges: list[tuple[str, str, str, list[str]]]):
        """nodes: id -> {label, ten?, ket_hop?, sources}; edges: (from, type, to, nguon)."""
        self.nodes, self.edges = nodes, edges

    def degree(self, node_id: str) -> int:
        return sum(1 for f, t, d, _ in self.edges if t in gr.SEMANTIC_TYPES and node_id in (f, d))

    def anchors(self, unit_ids):
        rows = []
        for nid, n in self.nodes.items():
            if any(s == u or s.startswith(u + ".") for s in n["sources"] for u in unit_ids):
                rows.append({"id": nid, "label": n["label"], "ten": n.get("ten"), "sources": list(n["sources"])})
        return rows

    def neighbours(self, ids, plain, consequence):
        rows = []
        for a in ids:
            for f, t, d, nguon in self.edges:
                if a not in (f, d) or f == d:
                    continue
                b = d if f == a else f
                if not (t in plain or (t in consequence and (d == a or self.nodes[a]["label"] != "NhomDieuKien"))):
                    continue
                rows.append({"src": a, "dst": b, "dst_label": self.nodes[b]["label"], "dst_ten": self.nodes[b].get("ten"),
                             "from_id": f, "type": t, "to_id": d, "nguon": nguon, "dst_degree": self.degree(b)})
        return rows

    def inherited(self, ids, consequence):
        rows = []
        for rid in ids:
            if self.nodes[rid]["label"] != "NhomDieuKien":
                continue
            # (h, levels): r itself, then ancestors reached through OR groups only (h itself must be OR)
            level, frontier, seen = 0, [rid], {rid}
            holders = [(rid, 0)]
            while frontier:
                level += 1
                nxt = []
                for x in frontier:
                    for f, t, d, _ in self.edges:
                        if t == "GOM" and d == x and f not in seen and self.nodes[f].get("ket_hop") == "OR":
                            seen.add(f)
                            nxt.append(f)
                            holders.append((f, level))
                frontier = nxt
            for h, levels in holders:
                for f, t, d, nguon in self.edges:
                    if f == h and t in consequence:
                        rows.append({"nhom": rid, "from_id": f, "type": t, "to_id": d,
                                     "to_label": self.nodes[d]["label"], "to_ten": self.nodes[d].get("ten"),
                                     "nguon": nguon, "levels": levels, "to_degree": self.degree(d)})
        return rows


class FakeGraphSession:
    def __init__(self, graph: FakeGraph):
        self.graph, self.calls = graph, []

    def run(self, query, parameters=None):
        p = parameters or {}
        self.calls.append((query, p))
        if query == q.GRAPH_ANCHORS:
            return self.graph.anchors(p["unit_ids"])
        if query == q.GRAPH_NEIGHBOURS:
            return self.graph.neighbours(p["ids"], p["plain"], p["consequence"])
        if query == q.GRAPH_INHERITED:
            return self.graph.inherited(p["ids"], p["consequence"])
        raise AssertionError(f"unexpected query: {query[:60]}")


def fixture() -> tuple[dict, list]:
    """A small graph modelled on d44.k1 (OR g1 -> OR g2 -> AND g6), d17.k2, d26.k1 (AND parent) and d13.k3
    (a group with no consequence at any level)."""
    nodes = {
        # d44.k1: consequence and delegation on the top OR group, two GOM levels above the year group g6
        "g1": {"label": "NhomDieuKien", "ket_hop": "OR", "sources": [U("d44.k1")]},
        "g2": {"label": "NhomDieuKien", "ket_hop": "OR", "sources": [U("d44.k1.a")]},
        "g6": {"label": "NhomDieuKien", "ket_hop": "AND", "sources": [U("d44.k1.a")]},
        "c_year2": {"label": "DieuKien", "ten": "năm thứ hai", "sources": [U("d44.k1.a")]},
        "cb": {"label": "HeQua", "ten": "bị cảnh báo học vụ", "sources": [U("d44.k1"), U("d28.k1")]},
        "ttdv": {"label": "DoiTuong", "ten": "thủ trưởng đơn vị đào tạo", "sources": [U("d44.k1")]},
        # pattern A bridge: year condition -XET-> "năm đào tạo" <-LA_MOT- "năm thứ hai" <-DAN_DEN- d17.k2 row
        "nd": {"label": "KhaiNiem", "ten": "năm đào tạo", "sources": [U("d17.k2")]},
        "nam2": {"label": "KhaiNiem", "ten": "năm thứ hai", "sources": [U("d17.k2")]},
        "row": {"label": "NhomDieuKien", "ket_hop": "AND", "sources": [U("d17.k2")]},
        # AND parent blocks: and_top -GOM-> leaf_and, and_top -DAN_DEN-> hq_and
        "and_top": {"label": "NhomDieuKien", "ket_hop": "AND", "sources": [U("d26.k1")]},
        "leaf_and": {"label": "NhomDieuKien", "ket_hop": "AND", "sources": [U("d26.k1.c")]},
        "hq_and": {"label": "HeQua", "ten": "hq_and", "sources": [U("d26.k1")]},
        # mixed: or_top -GOM-> and_mid -GOM-> leaf_mix: or_top's consequence is blocked by and_mid
        "or_top": {"label": "NhomDieuKien", "ket_hop": "OR", "sources": [U("d27.k1")]},
        "and_mid": {"label": "NhomDieuKien", "ket_hop": "AND", "sources": [U("d27.k1")]},
        "leaf_mix": {"label": "NhomDieuKien", "ket_hop": "AND", "sources": [U("d27.k2")]},
        "hq_mix": {"label": "HeQua", "ten": "hq_mix", "sources": [U("d27.k1")]},
        # no consequence anywhere: a group reached only through YEU_CAU from a procedure
        "nodq": {"label": "NhomDieuKien", "ket_hop": "AND", "sources": [U("d13.k3")]},
        "c_nodq": {"label": "DieuKien", "ten": "bậc 3", "sources": [U("d13.k3")]},
        "hd": {"label": "HoatDong", "ten": "xét tốt nghiệp", "sources": [U("d46.k1")]},
        # a shared node with many sources (not a start node with local_cap 5)
        "sv": {"label": "DoiTuong", "ten": "sinh viên",
               "sources": [U(f"d{i}.k1") for i in range(1, 8)]},
    }
    edges = [
        ("g1", "GOM", "g2", [U("d44.k1")]),
        ("g2", "GOM", "g6", [U("d44.k1.a")]),
        ("g6", "GOM", "c_year2", [U("d44.k1.a")]),
        ("g1", "DAN_DEN", "cb", [U("d44.k1")]),
        ("g1", "GIAO_QUY_DINH", "ttdv", [U("d44.k1")]),
        ("c_year2", "XET", "nd", [U("d44.k1.a")]),
        ("nam2", "LA_MOT", "nd", [U("d17.k2")]),
        ("row", "DAN_DEN", "nam2", [U("d17.k2")]),
        ("and_top", "GOM", "leaf_and", [U("d26.k1")]),
        ("and_top", "DAN_DEN", "hq_and", [U("d26.k1")]),
        ("or_top", "GOM", "and_mid", [U("d27.k1")]),
        ("and_mid", "GOM", "leaf_mix", [U("d27.k2")]),
        ("or_top", "DAN_DEN", "hq_mix", [U("d27.k1")]),
        ("hd", "YEU_CAU", "nodq", [U("d46.k1")]),
        ("nodq", "GOM", "c_nodq", [U("d13.k3")]),
        ("hd", "AP_DUNG_CHO", "sv", [U("d46.k1")]),
    ]
    return nodes, edges


UNIT_IDS = {U(p) for p in ("d44.k1", "d17.k2", "d26.k1", "d27.k1", "d27.k2", "d13.k3", "d46.k1", "d28.k1",
                           "d35")} | {U(f"d{i}.k1") for i in range(1, 8)}
CFG = gr.GraphConfig()


def walk(entry, cfg=CFG, nodes_edges=None):
    nodes, edges = nodes_edges or fixture()
    session = FakeGraphSession(FakeGraph(nodes, edges))
    return gr.expand(session, entry, UNIT_IDS, cfg), session


def keys(expansion, via=None):
    return {(t["from"], t["type"], t["to"]) for t in expansion.triples if via is None or t["via"] == via}


class ToUnitTests(unittest.TestCase):
    def test_point_maps_to_clause(self):
        self.assertEqual(gr.to_unit(U("d44.k1.a"), UNIT_IDS), U("d44.k1"))

    def test_article_unit_and_missing_article(self):
        self.assertEqual(gr.to_unit(U("d35"), UNIT_IDS), U("d35"))
        self.assertIsNone(gr.to_unit(U("d46"), UNIT_IDS))


class InheritanceTests(unittest.TestCase):
    def test_g6_inherits_through_two_or_levels_without_using_a_hop(self):
        # depth 0: only the start nodes and the inheritance rule; g1 is on another unit so it is not a start node
        nodes, edges = fixture()
        nodes["g1"]["sources"] = [U("d28.k1")]
        nodes["g2"]["sources"] = [U("d28.k1")]
        exp, _ = walk([U("d44.k1")], gr.GraphConfig(depth=0), (nodes, edges))
        self.assertIn("g6", exp.start_nodes)
        self.assertNotIn("g1", exp.start_nodes)
        inherited = {(t["from"], t["type"], t["to"], t["levels"]) for t in exp.triples if t["via"] == "inherited"}
        self.assertIn(("g1", "DAN_DEN", "cb", 2), inherited)
        self.assertIn(("g1", "GIAO_QUY_DINH", "ttdv", 2), inherited)
        self.assertEqual(exp.hits[U("d44.k1")], 2)

    def test_and_ancestor_blocks(self):
        exp, _ = walk([U("d26.k1")], gr.GraphConfig(depth=0))  # start: and_top, leaf_and (d26.k1.c -> d26.k1)
        self.assertIn(("and_top", "DAN_DEN", "hq_and"), keys(exp, "inherited"))  # its own consequence
        leaf_rows = [t for t in exp.triples if t["via"] == "inherited" and t.get("levels", 0) > 0]
        self.assertEqual(leaf_rows, [])  # leaf_and does not get and_top's consequence

    def test_and_between_or_ancestor_and_leaf_blocks(self):
        exp, session = walk([U("d27.k2")], gr.GraphConfig(depth=0))
        self.assertEqual(exp.start_nodes, ["leaf_mix"])
        self.assertEqual(keys(exp, "inherited"), set())

    def test_hub_cap_does_not_stop_inheritance(self):
        exp, _ = walk([U("d44.k1")], gr.GraphConfig(depth=0, hub_cap=0))
        self.assertIn(("g1", "DAN_DEN", "cb"), keys(exp, "inherited"))


class ExpansionTests(unittest.TestCase):
    def test_question7_bridge_reaches_d17k2_at_depth_2(self):
        exp1, _ = walk([U("d44.k1")], gr.GraphConfig(depth=1))
        self.assertNotIn(U("d17.k2"), exp1.hits)
        exp2, _ = walk([U("d44.k1")], gr.GraphConfig(depth=2))
        self.assertIn(U("d17.k2"), exp2.hits)  # via the LA_MOT edge "năm thứ hai" -> "năm đào tạo" (nguon d17.k2)

    def test_hub_is_collected_but_not_walked_through(self):
        nodes, edges = fixture()
        edges += [("nd", "LA_MOT", f"x{i}", [U("d35")]) for i in range(3)]
        nodes.update({f"x{i}": {"label": "KhaiNiem", "sources": [U("d35")]} for i in range(3)})
        exp, _ = walk([U("d44.k1")], gr.GraphConfig(depth=2, hub_cap=3), (nodes, edges))  # nd has 5 edges now
        self.assertIn(("c_year2", "XET", "nd"), keys(exp))       # the hub is reached
        self.assertNotIn(("nam2", "LA_MOT", "nd"), keys(exp))    # but nothing beyond it
        self.assertNotIn(U("d17.k2"), exp.hits)

    def test_shared_node_is_not_a_start_node(self):
        exp, _ = walk([U("d1.k1")])
        self.assertEqual(exp.start_nodes, [])
        self.assertEqual(exp.hits, Counter())

    def test_group_without_consequence_gives_its_unit(self):
        exp, _ = walk([U("d46.k1")], gr.GraphConfig(depth=1))
        self.assertIn(("hd", "YEU_CAU", "nodq"), keys(exp))
        exp2, _ = walk([U("d46.k1")], gr.GraphConfig(depth=2))
        self.assertIn(U("d13.k3"), exp2.hits)
        self.assertEqual(keys(exp2, "inherited"), set())  # no DAN_DEN anywhere, no error

    def test_entry_without_semantic_nodes(self):
        exp, session = walk([U("d35")])
        self.assertEqual((exp.start_nodes, exp.triples), ([], []))
        self.assertEqual([c["name"] for c in exp.cypher], ["anchors"])

    def test_group_forward_consequence_only_through_inheritance(self):
        # From and_top (start), DAN_DEN hq_and is taken once, by the inheritance rule, not as a hop
        exp, _ = walk([U("d26.k1")], gr.GraphConfig(depth=1))
        vias = [t["via"] for t in exp.triples if (t["from"], t["type"]) == ("and_top", "DAN_DEN")]
        self.assertEqual(vias, ["inherited"])

    def test_cypher_log_names_and_ids(self):
        exp, session = walk([U("d44.k1")])
        self.assertEqual(exp.cypher[0], {"name": "anchors", "params": {"unit_ids": [U("d44.k1")]}})
        self.assertEqual({c["name"] for c in exp.cypher}, {"anchors", "inherited", "neighbours"})
        self.assertEqual(len(exp.cypher), len(session.calls))


class RankingTests(unittest.TestCase):
    def test_entries_first_then_fused_score_and_caps(self):
        entry = ["e1", "e2"]
        hits = Counter({"e1": 3, "a": 1, "b": 5, "c": 1, "big": 9})
        cosine = {"e1": 0.5, "e2": 0.4, "a": 0.6, "b": 0.55, "c": 0.1, "big": 0.9}
        lengths = {"e1": 100, "e2": 100, "a": 100, "b": 100, "c": 100, "big": 5000}
        cfg = gr.GraphConfig(max_units=4, max_chars=500, touch_weight=0.05)
        ranked = gr.rank_units(entry, hits, cosine, lengths, cfg)
        self.assertEqual([r["unit"] for r in ranked], ["e1", "e2", "b", "a"])  # big skipped (chars), cut at 4
        self.assertAlmostEqual(ranked[2]["score"], 0.55 + 0.05 * math.log1p(5), places=6)
        self.assertEqual([r["origin"] for r in ranked], ["entry", "entry", "graph", "graph"])

    def test_entries_kept_beyond_max_chars(self):
        ranked = gr.rank_units(["e1"], Counter({"a": 1}), {"e1": 0.5, "a": 0.5}, {"e1": 9000, "a": 10},
                               gr.GraphConfig(max_chars=6000))
        self.assertEqual([r["unit"] for r in ranked], ["e1"])


class FakeIndex:
    def __init__(self, units, scores):
        import numpy as np
        self.units = units
        self.unit_ids = [u["id"] for u in units]
        self.matrix = np.eye(len(units), dtype=np.float32)
        self._query = np.array([scores[uid] for uid in self.unit_ids], dtype=np.float32)

    def encode_query(self, question):
        return self._query

    def search(self, question, k):
        order = sorted(range(len(self.unit_ids)), key=lambda i: -self._query[i])[:k]
        return [(self.unit_ids[i], float(self._query[i])) for i in order]


class RetrieverTests(unittest.TestCase):
    def test_retrieve_end_to_end_on_fake_graph(self):
        ids = sorted(UNIT_IDS)
        units = [{"id": uid, "text": "x" * 100, "heading": uid} for uid in ids]
        scores = {uid: 0.1 for uid in ids} | {U("d44.k1"): 0.9, U("d28.k1"): 0.8}
        index = FakeIndex(units, scores)
        session = FakeGraphSession(FakeGraph(*fixture()))
        retriever = gr.GraphRetriever(index, session, gr.GraphConfig(k_entry=2))
        result = retriever.retrieve("q")
        self.assertEqual(result.units[:2], [U("d44.k1"), U("d28.k1")])
        self.assertIn(U("d17.k2"), result.units)
        rec = result.record()
        self.assertEqual(rec["units"], result.units)
        self.assertTrue(rec["cypher"] and rec["triples"])
        self.assertEqual([u["id"] for u in retriever.context_units(result)], result.units)

    def test_config_file_has_the_approved_values(self):
        cfg = gr.GraphConfig.from_config()
        self.assertEqual((cfg.k_entry, cfg.depth, cfg.local_cap, cfg.hub_cap, cfg.max_units, cfg.max_chars,
                          cfg.touch_weight, cfg.triples_in_context), (5, 2, 5, 20, 12, 6000, 0.02, False))


# --- Real Neo4j: same fixture, inside a rolled-back transaction ---------------------------------------------------
NEO4J_FIXTURE_NODES = ("UNWIND $rows AS row CALL apoc.create.node([row.label], row.props) YIELD node "
                       "RETURN count(node) AS n")
NEO4J_FIXTURE_UNITS = "UNWIND $ids AS id CREATE (:Khoan {id: id}) RETURN count(*) AS n"
NEO4J_FIXTURE_NGUON = ("UNWIND $rows AS row MATCH (n {id: row.node}) MATCH (u:Khoan {id: row.unit}) "
                       "CREATE (n)-[:NGUON]->(u) RETURN count(*) AS n")
NEO4J_FIXTURE_EDGES = ("UNWIND $rows AS row MATCH (a {id: row.src}) MATCH (b {id: row.dst}) "
                       "CALL apoc.create.relationship(a, row.type, {nguon: row.nguon}, b) YIELD rel "
                       "RETURN count(rel) AS n")
PREFIX = "test.graphret."


def neo4j_rows():
    nodes, edges = fixture()
    pid = lambda x: PREFIX + x  # noqa: E731
    node_rows = [{"label": n["label"], "props": {"id": pid(k), **{p: n[p] for p in ("ten", "ket_hop") if p in n}}}
                 for k, n in nodes.items()]
    sources = sorted({s for n in nodes.values() for s in n["sources"]})
    nguon_rows = [{"node": pid(k), "unit": s} for k, n in nodes.items() for s in n["sources"]]
    edge_rows = [{"src": pid(f), "type": t, "dst": pid(d), "nguon": ng} for f, t, d, ng in edges]
    return node_rows, sources, nguon_rows, edge_rows


def strip(triples):
    return sorted((t["from"].removeprefix(PREFIX), t["type"], t["to"].removeprefix(PREFIX), t["via"], t["hop"],
                   tuple(t["units"])) for t in triples)


@unittest.skipUnless(os.getenv("RUN_NEO4J_TESTS") == "1",
                     "set RUN_NEO4J_TESTS=1 to run the graph retrieval Cypher on the local Neo4j (rolled back)")
class GraphRetrievalNeo4jTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.kg.load_neo4j import neo4j_driver

        cls.driver = neo4j_driver()
        cls.session = cls.driver.session()
        cls.tx = cls.session.begin_transaction()
        try:
            node_rows, sources, nguon_rows, edge_rows = neo4j_rows()
            cls.tx.run(NEO4J_FIXTURE_NODES, {"rows": node_rows}).consume()
            cls.tx.run(NEO4J_FIXTURE_UNITS, {"ids": sources}).consume()
            cls.tx.run(NEO4J_FIXTURE_NGUON, {"rows": nguon_rows}).consume()
            cls.tx.run(NEO4J_FIXTURE_EDGES, {"rows": edge_rows}).consume()
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.tx.rollback()
        cls.session.close()
        cls.driver.close()

    def compare(self, entry, cfg):
        fake, _ = walk(entry, cfg)
        real = gr.expand(self.tx, entry, UNIT_IDS, cfg)
        self.assertEqual(strip(real.triples), strip(fake.triples))
        self.assertEqual(real.hits, fake.hits)
        return real

    def test_same_walk_as_fake(self):
        for entry in ([U("d44.k1")], [U("d26.k1")], [U("d27.k2")], [U("d46.k1")], [U("d1.k1")]):
            for depth in (0, 1, 2):
                with self.subTest(entry=entry, depth=depth):
                    self.compare(entry, gr.GraphConfig(depth=depth))

    def test_real_d44k1_g6_inherits_from_g1(self):
        rows = [r.data() for r in self.tx.run(q.GRAPH_INHERITED, {**gr._FIXED_PARAMS,
                                                                    "ids": ["sem.NhomDieuKien.qc3626.d44.k1.g6"]})]
        got = {(r["from_id"], r["type"], r["levels"]) for r in rows}
        self.assertIn(("sem.NhomDieuKien.qc3626.d44.k1.g1", "DAN_DEN", 2), got)
        self.assertIn(("sem.NhomDieuKien.qc3626.d44.k1.g1", "GIAO_QUY_DINH", 2), got)

class NoCharCapTests(unittest.TestCase):
    def test_max_chars_none_fills_to_max_units(self):
        hits = Counter({f"u{i}": 1 for i in range(20)})
        cosine = {f"u{i}": 0.5 - i / 100 for i in range(20)} | {"e1": 0.9}
        lengths = {f"u{i}": 5000 for i in range(20)} | {"e1": 100}
        capped = gr.rank_units(["e1"], hits, cosine, lengths, gr.GraphConfig(max_units=12, max_chars=6000))
        uncapped = gr.rank_units(["e1"], hits, cosine, lengths, gr.GraphConfig(max_units=12, max_chars=None))
        self.assertEqual(len(capped), 2)
        self.assertEqual([r["unit"] for r in uncapped], ["e1"] + [f"u{i}" for i in range(11)])

    def test_c12_overrides(self):
        import dataclasses

        from src.qa import systems

        cfg = dataclasses.replace(gr.GraphConfig.from_config(), **systems.C12_OVERRIDES)
        self.assertEqual((cfg.max_units, cfg.max_chars), (12, None))
        self.assertEqual(gr.GraphConfig.from_config().max_chars, 6000)  # the [graph] table is unchanged


class VectorFillTests(unittest.TestCase):
    """graphrag_fill: free slots under max_units / max_chars are filled with vector-ranked units, in vector order."""
    ENTRY = ["e1", "e2"]
    HITS = Counter({"g1": 2, "g2": 1})
    COSINE = {"e1": 0.9, "e2": 0.8, "v1": 0.7, "g1": 0.65, "v2": 0.6, "big": 0.55, "v3": 0.5, "g2": 0.4, "v4": 0.3}
    ORDER = ["e1", "e2", "v1", "g1", "v2", "big", "v3", "g2", "v4"]  # COSINE in decreasing order
    LENGTHS = {u: 100 for u in COSINE} | {"big": 5000}

    def rank(self, **cfg):
        return gr.rank_units(self.ENTRY, self.HITS, self.COSINE, self.LENGTHS, gr.GraphConfig(**cfg), self.ORDER)

    def test_graph_list_is_a_prefix_then_vector_order(self):
        plain = self.rank(max_units=7, max_chars=1000)
        filled = self.rank(max_units=7, max_chars=1000, fill_vector=True)
        self.assertEqual([r["unit"] for r in plain], ["e1", "e2", "g1", "g2"])
        self.assertEqual(filled[:4], plain)
        # g1 (already in the list) is passed over; big does not fit in max_chars and ends the fill
        self.assertEqual([r["unit"] for r in filled], ["e1", "e2", "g1", "g2", "v1", "v2"])
        self.assertEqual([r["origin"] for r in filled[4:]], ["vector"] * 2)

    def test_no_fill_when_full_or_off(self):
        self.assertEqual(len(self.rank(max_units=4, max_chars=6000, fill_vector=True)), 4)
        self.assertEqual(self.rank(max_units=12, max_chars=6000), self.rank(max_units=12, max_chars=6000,
                                                                              fill_vector=False))

    def test_char_cap_holds(self):
        filled = self.rank(max_units=12, max_chars=550, fill_vector=True)
        self.assertLessEqual(sum(self.LENGTHS[r["unit"]] for r in filled), 550)
        self.assertEqual([r["unit"] for r in filled], ["e1", "e2", "g1", "g2", "v1"])

    def test_present_units_passed_over_and_max_units_cut(self):
        lengths = self.LENGTHS | {"big": 100}
        filled = gr.rank_units(self.ENTRY, self.HITS, self.COSINE, lengths,
                               gr.GraphConfig(max_units=8, max_chars=6000, fill_vector=True), self.ORDER)
        # g1 and g2 are graph units: passed over in the vector order, v4 cut by max_units
        self.assertEqual([r["unit"] for r in filled], ["e1", "e2", "g1", "g2", "v1", "v2", "big", "v3"])

    def test_fill_needs_vector_order(self):
        with self.assertRaises(ValueError):
            gr.rank_units(self.ENTRY, self.HITS, self.COSINE, self.LENGTHS, gr.GraphConfig(fill_vector=True))

    def test_retriever_fills_from_dense_order(self):
        ids = sorted(UNIT_IDS)
        units = [{"id": uid, "text": "x" * 100, "heading": uid} for uid in ids]
        scores = {uid: 0.1 - i / 1000 for i, uid in enumerate(ids)} | {U("d44.k1"): 0.9, U("d28.k1"): 0.8}
        index = FakeIndex(units, scores)
        session = FakeGraphSession(FakeGraph(*fixture()))
        plain = gr.GraphRetriever(index, session, gr.GraphConfig(k_entry=2)).retrieve("q")
        filled = gr.GraphRetriever(index, session, gr.GraphConfig(k_entry=2, fill_vector=True)).retrieve("q")
        self.assertEqual(filled.units[:len(plain.units)], plain.units)
        extra = filled.units[len(plain.units):]
        dense = [u for u, _ in index.search("q", len(ids)) if u not in plain.units]
        self.assertEqual(extra, dense[:len(extra)])
        self.assertEqual(len(filled.units), min(12, len(ids)))

    def test_fill_overrides(self):
        import dataclasses

        from src.qa import systems

        cfg = dataclasses.replace(gr.GraphConfig.from_config(), **systems.SYSTEM_OVERRIDES["graphrag_fill"])
        self.assertEqual((cfg.max_units, cfg.max_chars, cfg.fill_vector), (12, 6000, True))
        self.assertFalse(gr.GraphConfig.from_config().fill_vector)  # graphrag itself does not fill


if __name__ == "__main__":
    unittest.main()
