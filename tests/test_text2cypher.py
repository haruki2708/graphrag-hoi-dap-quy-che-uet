"""Tests for src/retrieval/text2cypher.py and the graphrag_t2c system (no API call, no Neo4j unless RUN_NEO4J_TESTS=1).
Run from the repo root:  python -m unittest discover -s tests -t .

FakeDriver subclasses neo4j.Driver (Text2CypherRetriever checks the type) and answers the version query the package
sends when it is created, the EXPLAIN it sends before running a generated query, and the query itself.
Text2CypherNeo4jTests runs the three prompt examples through the package's retriever on the local Neo4j (read only).
"""

import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

import neo4j

from src.llm import LLMResult
from src.retrieval import text2cypher as t2c
from src.retrieval.graph import GraphConfig

REPO = Path(__file__).resolve().parents[1]
UNIT_RECORDS = [json.loads(line) for line in (REPO / "data" / "processed" / "qc3626_content_units.jsonl")
                .read_text(encoding="utf-8").splitlines() if line.strip()]
UNIT_IDS = {u["id"] for u in UNIT_RECORDS}
LENGTHS = {u["id"]: 100 for u in UNIT_RECORDS}
DEV = {json.loads(line)["id"]: json.loads(line) for line in
       (REPO / "data" / "eval" / "questions_v1_dev.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()}
CFG = t2c.T2CConfig.from_config()
READ_QUERY = 'MATCH (k:KhaiNiem)-[t:TINH_VAO {co: false}]->(x) RETURN k.ten AS ten, t.nguon AS nguon LIMIT 50'


def q(short: str) -> str:
    return f"qc3626.{short}"


class FakeDriver(neo4j.Driver):
    def __init__(self, rows=None, query_type="r", error=None):
        self._pool = SimpleNamespace(pool_config=SimpleNamespace(user_agent=None))
        self._closed = True
        self.rows, self.query_type, self.error = rows or [], query_type, error
        self.sent: list[tuple[str, object]] = []

    def __del__(self):
        pass

    def execute_query(self, query_=None, parameters_=None, routing_=None, database_=None, **kwargs):
        self.sent.append((query_, routing_))
        if query_ == "CALL dbms.components()":
            return [{"versions": ["5.26.0"], "edition": "community", "name": "Neo4j Kernel"}], None, None
        if query_.startswith("EXPLAIN"):
            if self.error:
                raise self.error
            return [], SimpleNamespace(query_type=self.query_type), None
        return [neo4j.Record(r.items()) for r in self.rows], SimpleNamespace(query_type=self.query_type), None

    def cypher_sent(self):
        return [s for s, _ in self.sent if s != "CALL dbms.components()"]


def fake_complete_returning(text):
    calls = []

    def fake(role, system, messages, json_schema=None, run=0, use_cache=True, params_override=None):
        calls.append({"role": role, "system": system, "content": messages[0]["content"], "run": run})
        return LLMResult(text=text, parsed=None, role=role, provider="fake", model_requested="m", model_served="m",
                         run=run, finish_reason="end_turn", input_tokens=100, output_tokens=20, latency_s=0.1,
                         attempts=1, called_at="", from_cache=False, structured_output=False)
    return fake, calls


def retrieval(entry=("d43.k2", "d41.k2", "d5.k2", "d42.k1", "d21.k1"), graph=("d47.k5", "d44.k1")):
    ranked = [{"unit": q(u), "origin": "entry"} for u in entry] + [{"unit": q(u), "origin": "graph"} for u in graph]
    return SimpleNamespace(units=[r["unit"] for r in ranked], ranked=ranked)


def route_obj(driver, text, graph_cfg=GraphConfig()):
    fake, calls = fake_complete_returning(text)
    return t2c.Text2CypherRoute(driver, UNIT_IDS, LENGTHS, graph_cfg, CFG, complete_fn=fake, schema="SCHEMA"), calls


class RouterTests(unittest.TestCase):
    def test_routed_dev_questions(self):
        routed = {qid: t2c.route(item["question"], CFG) for qid, item in DEV.items()}
        self.assertEqual(sorted(k for k, v in routed.items() if v), ["dev-m008", "dev-s04", "dev-s05", "dev-s06"])

    def test_value_questions_with_bao_nhieu_are_not_routed(self):
        for qid in ("dev-m004", "dev-s01", "dev-m005", "dev-m009", "dev-m015"):
            self.assertEqual(t2c.route(DEV[qid]["question"], CFG), [], qid)

    def test_each_signal(self):
        cases = {"Có bao nhiêu trường hợp bị cảnh báo?": "bao nhiêu + danh từ đếm",
                 "Liệt kê các học phần điều kiện": "liệt kê",
                 "Các trường hợp được miễn học GDTC?": "các trường hợp",
                 "Khi nào sinh viên được dự thi phụ?": "khi nào … bị/được (đầu câu)"}
        for text, name in cases.items():
            self.assertIn(name, t2c.route(text, CFG), text)


class WriteGuardTests(unittest.TestCase):
    def test_refuses_writes_and_calls(self):
        for cypher in ("CREATE (n:X)", "MATCH (n) SET n.a = 1", "MATCH (n) DETACH DELETE n", "MERGE (n:X {id: 1})",
                       "MATCH (n) REMOVE n.a", "DROP INDEX x", "CALL apoc.create.node(['X'], {})",
                       "LOAD CSV FROM 'f' AS r RETURN r", "MATCH (n) RETURN n; MATCH (m) RETURN m",
                       "match (n) set n.a = 1", "MATCH (n) FOREACH (x IN [1] | SET n.a = x)"):
            with self.assertRaises(t2c.WriteQueryRefused, msg=cypher):
                t2c.assert_read_only(cypher)

    def test_allows_reads_and_words_inside_strings(self):
        for cypher in [READ_QUERY, 'MATCH (n {ten: "SET và CREATE"}) RETURN n.ten AS t // DELETE in a comment',
                       "MATCH (n) RETURN n;"] + [e.split("Cypher query:\n", 1)[1] for e in t2c.EXAMPLES]:
            t2c.assert_read_only(cypher)


class AdapterTests(unittest.TestCase):
    def test_calls_complete_with_the_role_and_run_0(self):
        fake, calls = fake_complete_returning("```cypher\n" + READ_QUERY + "\n```")
        llm = t2c.CompleteLLM(fake)
        self.assertEqual(llm.invoke("prompt").content, "```cypher\n" + READ_QUERY + "\n```")
        self.assertEqual((calls[0]["role"], calls[0]["system"], calls[0]["content"], calls[0]["run"]),
                         ("text2cypher", t2c.SYSTEM, "prompt", 0))
        self.assertEqual(llm.calls[0]["input_tokens"], 100)

    def test_refuses_a_write_reply(self):
        fake, _ = fake_complete_returning("MATCH (n) DETACH DELETE n")
        with self.assertRaises(t2c.WriteQueryRefused):
            t2c.CompleteLLM(fake).invoke("prompt")


class UnitsAndMergeTests(unittest.TestCase):
    def test_units_from_rows(self):
        rows = [{"a": "x", "nguon": [q("d28.k1.đ"), q("d28.k1.a")]}, {"nguon": [[q("d17.k2")], q("d46")]},
                {"n": q("d43.k2")}, {"nguon": [q("d5.k2.g"), "qc3626.d99.k1"]}]
        self.assertEqual(t2c.units_from_rows(rows, UNIT_IDS, {q("d43.k2")}, 5), [q("d28.k1"), q("d17.k2"), q("d5.k2")])
        self.assertEqual(len(t2c.units_from_rows([{"nguon": sorted(UNIT_IDS)}], UNIT_IDS, set(), 5)), 5)

    def test_merge_order_and_caps(self):
        r = retrieval()
        merged = t2c.merge_units(r.ranked, [q("d21.k2"), q("d43.k2"), q("d17.k2")], LENGTHS, 8, 10_000)
        self.assertEqual([m["unit"] for m in merged],
                         [q(u) for u in ("d43.k2", "d41.k2", "d5.k2", "d42.k1", "d21.k1", "d21.k2", "d17.k2", "d47.k5")])
        self.assertEqual([m["origin"] for m in merged][5:], ["cypher", "cypher", "graph"])
        merged = t2c.merge_units(r.ranked, [q("d21.k2")], LENGTHS, 12, 600)  # 5 entries = 500 chars
        self.assertEqual([m["unit"] for m in merged][5:], [q("d21.k2")])


class RouteRunTests(unittest.TestCase):
    QUESTION = DEV["dev-s04"]["question"]

    def test_not_routed_keeps_the_graph_list_and_calls_nothing(self):
        driver = FakeDriver()
        route_, calls = route_obj(driver, READ_QUERY)
        out = route_.run("Điểm chữ C+ được quy đổi thành bao nhiêu điểm?", retrieval())
        self.assertEqual((out.routed, out.fallback, out.units), (False, "not routed", retrieval().units))
        self.assertEqual((calls, driver.cypher_sent()), ([], []))

    def test_routed_success(self):
        driver = FakeDriver(rows=[{"ten": "học phần tự chọn tự do", "nguon": [q("d21.k2.d")]},
                                  {"ten": "học phần điều kiện", "nguon": [q("d5.k2.g")]}])
        route_, calls = route_obj(driver, "```cypher\n" + READ_QUERY + "\n```")
        out = route_.run(self.QUESTION, retrieval())
        self.assertIsNone(out.fallback)
        self.assertEqual(out.cypher, READ_QUERY)
        self.assertEqual(out.cypher_units, [q("d21.k2")])  # d5.k2 is an entry unit
        self.assertEqual(out.units[5:7], [q("d21.k2"), q("d47.k5")])
        self.assertEqual([s.strip() for s in driver.cypher_sent()], ["EXPLAIN " + READ_QUERY, READ_QUERY])
        self.assertTrue(all(r == neo4j.RoutingControl.READ for _, r in driver.sent))
        self.assertIn(self.QUESTION, calls[0]["content"])
        self.assertIn("SCHEMA", calls[0]["content"])
        self.assertIn('{ten: "chương trình đào tạo chất lượng cao"}', calls[0]["content"])  # QUERY7 example
        self.assertEqual(out.n_rows, 2)
        self.assertEqual(len(out.llm_calls), 1)

    def test_write_reply_is_refused_before_anything_reaches_neo4j(self):
        driver = FakeDriver()
        route_, _ = route_obj(driver, "MATCH (n) DETACH DELETE n")
        out = route_.run(self.QUESTION, retrieval())
        self.assertEqual(out.fallback, "error")
        self.assertIn("WriteQueryRefused", out.error)
        self.assertEqual(driver.cypher_sent(), [])
        self.assertEqual(out.units, retrieval().units)

    def test_non_read_query_type_is_refused_by_the_package(self):
        driver = FakeDriver(query_type="rw")
        route_, _ = route_obj(driver, READ_QUERY)
        out = route_.run(self.QUESTION, retrieval())
        self.assertEqual(out.fallback, "error")
        self.assertEqual(driver.cypher_sent(), ["EXPLAIN " + READ_QUERY])

    def test_cypher_error_falls_back(self):
        from neo4j.exceptions import CypherSyntaxError

        route_, _ = route_obj(FakeDriver(error=CypherSyntaxError("bad")), READ_QUERY)
        out = route_.run(self.QUESTION, retrieval())
        self.assertEqual((out.fallback, out.units), ("error", retrieval().units))

    def test_empty_and_no_new_unit(self):
        route_, _ = route_obj(FakeDriver(rows=[]), READ_QUERY)
        self.assertEqual(route_.run(self.QUESTION, retrieval()).fallback, "empty result")
        route_, _ = route_obj(FakeDriver(rows=[{"nguon": [q("d43.k2")]}]), READ_QUERY)
        out = route_.run(self.QUESTION, retrieval())
        self.assertEqual((out.fallback, out.units), ("no new unit in result", retrieval().units))

    def test_llm_error_falls_back(self):
        from src.llm import LLMError

        def failing(*args, **kwargs):
            raise LLMError("boom", "text2cypher", "fake", 503, 7)
        route_ = t2c.Text2CypherRoute(FakeDriver(), UNIT_IDS, LENGTHS, GraphConfig(), CFG, complete_fn=failing,
                                      schema="S")
        self.assertEqual(route_.run(self.QUESTION, retrieval()).fallback, "error")


class SystemTests(unittest.TestCase):
    def test_unrouted_question_gets_exactly_the_graphrag_prompt(self):
        from src.qa import systems

        seen = []

        def capture(role, system, messages, **kwargs):
            seen.append(messages[0]["content"])
            return fake_complete_returning("ok")[0](role, system, messages, **kwargs)

        r = retrieval()
        retriever = SimpleNamespace(config=GraphConfig(), by_id={u["id"]: u for u in UNIT_RECORDS},
                                    context_units=lambda res: [{u["id"]: u for u in UNIT_RECORDS}[x] for x in res.units])
        route_, _ = route_obj(FakeDriver(), READ_QUERY)
        systems.graphrag("Điểm chữ C+?", retriever, retrieval=r, complete_fn=capture)
        _, units, res = systems.graphrag_t2c("Điểm chữ C+?", retriever, route_, retrieval=r, complete_fn=capture)
        self.assertEqual(seen[0], seen[1])
        self.assertEqual((units, res.fallback), (r.units, "not routed"))


@unittest.skipUnless(os.getenv("RUN_NEO4J_TESTS") == "1",
                     "set RUN_NEO4J_TESTS=1 to run the Text2Cypher examples on the local Neo4j (read only)")
class Text2CypherNeo4jTests(unittest.TestCase):
    def test_examples_run_through_the_package_retriever(self):
        from src.kg.load_neo4j import neo4j_driver

        expected = {0: {q("d17.k2"), q("d44.k1")}, 1: {q("d28.k1")}, 2: {q("d17.k2")}}
        with neo4j_driver() as driver:
            schema = t2c.build_schema(driver)
            self.assertIn("xét công nhận tốt nghiệp", schema)
            for i, example in enumerate(t2c.EXAMPLES):
                question, cypher = example.split("\nCypher query:\n", 1)
                fake, _ = fake_complete_returning(cypher)
                route_ = t2c.Text2CypherRoute(driver, UNIT_IDS, LENGTHS, GraphConfig(), CFG, complete_fn=fake,
                                              schema=schema)
                out = route_.run("Liệt kê: " + question.removeprefix("Question: "), retrieval(entry=(), graph=()))
                with self.subTest(example=i):
                    self.assertIsNone(out.error)
                    self.assertGreater(out.n_rows, 0)
                    self.assertEqual(set(out.cypher_units), expected[i])


if __name__ == "__main__":
    unittest.main()
