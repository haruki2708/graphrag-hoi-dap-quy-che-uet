"""Tests for the T8 demo (src/app/service.py, src/app/streamlit_app.py) and the DenseIndex device option.
Run: python -m unittest discover -s tests -t ."""

import json
import unittest
from pathlib import Path
from unittest import mock

from src.app import service
from src.llm import LLMResult
from src.qa.answer import SYSTEM_PROMPT
from src.retrieval import dense
from src.retrieval.graph import GraphConfig

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "src" / "app"
UNITS = service.load_units()


def uid(short: str) -> str:
    return f"qc3626.{short}"


def reply(text: str, from_cache: bool = True):
    def complete(role, system, messages, run=0, params_override=None, **kwargs):
        assert role == "answer" and system == SYSTEM_PROMPT and run == 0 and params_override is None
        complete.messages.append(messages[0]["content"])
        return LLMResult(text=text, parsed=None, role=role, provider="fake", model_requested="claude-haiku-5-5",
                         model_served="claude-haiku-5-5", run=run, finish_reason="end_turn", input_tokens=1000,
                         output_tokens=200, latency_s=0.5, attempts=1, called_at="2026-12-01T00:00:00+07:00",
                         from_cache=from_cache, structured_output=False)
    complete.messages = []
    return complete


class FakeIndex:
    top_k = 5
    units = list(UNITS.values())

    def __init__(self, order):
        self.order = order

    def search(self, question, k):
        return [(u, 0.5) for u in self.order[:k]]


class FakeRetrieval:
    def __init__(self, ranked, triples=(), names=None):
        self.ranked = ranked
        self.triples, self.names = list(triples), names or {}

    @property
    def units(self):
        return [r["unit"] for r in self.ranked]

    def record(self):
        return {"units": self.units, "ranked": self.ranked, "triples": self.triples, "names": self.names}


class FakeRetriever:
    def __init__(self, retrieval):
        self.config = GraphConfig()
        self.retrieval = retrieval
        self.by_id = UNITS

    def retrieve(self, question):
        return self.retrieval

    def context_units(self, retrieval):
        return [UNITS[u] for u in retrieval.units]


def resources(retrievers=None, index=None, t2c=None, edge_co=None):
    return service.Resources(index=index, retrievers=retrievers or {}, t2c=t2c, units=UNITS, unit_ids=set(UNITS),
                             article_ids={u["dieu_id"] for u in UNITS.values()}, edge_co=edge_co or {},
                             pricing={"input_per_mtok": 0.10, "output_per_mtok": 0.50}, model="claude-haiku-5-5")


class AskTests(unittest.TestCase):
    def test_citations_valid_invalid_coarse(self):
        order = [uid(s) for s in ("d44.k1", "d17.k2", "d16", "d5.k2", "d46.k1", "d21.k1", "d42.k1", "d43.k1",
                                  "d43.k2", "d41.k2", "d47.k1", "d47.k2")]
        complete = reply("Theo Điều 44 khoản 1 điểm a, Điều 46 và Điều 16 khoản 2. Xem Điều 17 khoản 2.")
        view = service.ask(resources(index=FakeIndex(order)), "q?", "rag_baseline", complete_fn=complete)
        self.assertEqual([c.unit_id for c in view.cited], [uid("d44.k1"), uid("d17.k2")])
        self.assertTrue(all(c.in_context for c in view.cited))
        self.assertEqual(view.coarse, [(uid("d46"), "Điều 46. " + UNITS[uid("d46.k1")]["dieu_title"])])
        self.assertEqual(view.invalid, [uid("d16.k2")])
        self.assertEqual([c.unit_id for c in view.context], order[:5])  # top_k of the 10 retrieved
        self.assertEqual(view.cited[0].pages, service._pages(UNITS[uid("d44.k1")]))
        self.assertTrue(view.cited[0].pages.startswith("tr. "))
        self.assertEqual(view.cost_paid_usd, 0.0)  # from the cache
        self.assertAlmostEqual(view.cost_usd, (1000 * 0.10 + 200 * 0.50) / 1e6)

    def test_k12_uses_twelve_units(self):
        order = [u for u in UNITS][:12]
        view = service.ask(resources(index=FakeIndex(order)), "q?", "rag_baseline_k12", complete_fn=reply("x"))
        self.assertEqual(len(view.context), 12)
        self.assertTrue(all(c.origin_label == "vector" for c in view.context))

    def test_answer_without_citation(self):
        view = service.ask(resources(), "q?", "llm_only", complete_fn=reply("Quy chế không quy định nội dung này."))
        self.assertEqual((view.cited, view.coarse, view.invalid, view.context), ([], [], [], []))

    def test_llm_only_has_no_context_message(self):
        complete = reply("x")
        service.ask(resources(), "Câu hỏi?", "llm_only", complete_fn=complete)
        self.assertEqual(complete.messages, ["CÂU HỎI: Câu hỏi?"])

    def test_cited_unit_outside_context_is_flagged(self):
        retrieval = FakeRetrieval([{"unit": uid("d44.k1"), "origin": "entry"}])
        view = service.ask(resources({"graphrag": FakeRetriever(retrieval)}), "q?", "graphrag",
                           complete_fn=reply("Điều 17 khoản 2."))
        self.assertFalse(view.cited[0].in_context)

    def test_graphrag_fill_vector_origin_and_triples(self):
        ranked = [{"unit": uid("d44.k1"), "origin": "entry"}, {"unit": uid("d17.k2"), "origin": "graph"},
                  {"unit": uid("d5.k3"), "origin": "vector"}]
        triples = [
            {"from": "sem.A.x", "type": "GOM", "to": "sem.B.y", "units": [uid("d44.k1")], "via": "hop", "hop": 1},
            {"from": "sem.A.x", "type": "TINH_VAO", "to": "sem.C.z", "units": [uid("d99.k9")], "via": "hop",
             "hop": 2},
            {"from": "sem.C.z", "type": "GIAO_QUY_DINH", "to": "sem.D.w", "units": [uid("d17.k2")],
             "via": "inherited", "hop": 2}]
        names = {"sem.A.x": "học phần tự chọn tự do", "sem.B.y": "điều kiện", "sem.C.z": "điểm TBC tích lũy",
                 "sem.D.w": "thủ trưởng đơn vị đào tạo"}
        res = resources({"graphrag_fill": FakeRetriever(FakeRetrieval(ranked, triples, names))},
                        edge_co={("sem.A.x", "TINH_VAO", "sem.C.z"): False})
        complete = reply("x")
        view = service.ask(res, "q?", "graphrag_fill", complete_fn=complete)
        self.assertEqual([(c.unit_id, c.origin, c.origin_label) for c in view.context], [
            (uid("d44.k1"), "entry", "vector hạng 1–5 (điểm vào)"), (uid("d17.k2"), "graph", "mở rộng đồ thị"),
            (uid("d5.k3"), "vector", "lấp chỗ trống theo vector (graphrag_fill)")])
        self.assertIn("(mã qc3626.d5.k3)", complete.messages[0])  # the filled unit really is in the prompt
        self.assertEqual([t["sentence"] for t in view.triples], [
            "«học phần tự chọn tự do» gồm «điều kiện»",
            "«học phần tự chọn tự do» không được tính vào «điểm TBC tích lũy»",
            "«điểm TBC tích lũy» giao cho «thủ trưởng đơn vị đào tạo» quy định"])
        self.assertEqual([t["in_context"] for t in view.triples], [True, False, True])

    def test_t2c_view(self):
        from src.retrieval.text2cypher import T2CResult

        base = FakeRetrieval([{"unit": uid("d5.k2"), "origin": "entry"}])
        t2c_ranked = [{"unit": uid("d5.k2"), "origin": "entry"}, {"unit": uid("d21.k2"), "origin": "cypher"}]
        t2c_result = T2CResult("q?", ["liệt kê"], [uid("d5.k2"), uid("d21.k2")], t2c_ranked, cypher="MATCH (n) RETURN n",
                               n_rows=3, cypher_units=[uid("d21.k2")],
                               llm_calls=[{"from_cache": False, "input_tokens": 2000, "output_tokens": 100}])
        t2c = mock.Mock()
        t2c.run.return_value = t2c_result
        view = service.ask(resources({"graphrag_t2c": FakeRetriever(base)}, t2c=t2c), "q?", "graphrag_t2c",
                           complete_fn=reply("x"))
        self.assertEqual(view.context[1].origin_label, "Text2Cypher")
        self.assertTrue(view.t2c["routed"])
        self.assertEqual(view.t2c["cypher"], "MATCH (n) RETURN n")
        self.assertAlmostEqual(view.cost_paid_usd, (2000 * 0.10 + 100 * 0.50) / 1e6)  # the new Cypher call only

    def test_unknown_system_and_empty_question(self):
        with self.assertRaises(ValueError):
            service.ask(resources(), "q?", "lightrag", complete_fn=reply("x"))
        with self.assertRaises(service.AppError):
            service.ask(resources(), "   ", "llm_only", complete_fn=reply("x"))

    def test_all_seven_systems_offered(self):
        from eval import run_eval

        self.assertEqual(set(service.SYSTEMS), set(run_eval.SYSTEMS))
        self.assertEqual(service.DEFAULT_SYSTEM, "graphrag")


class ExampleTests(unittest.TestCase):
    def test_examples_are_dev_only(self):
        examples = service.example_questions()
        self.assertTrue(4 <= len(examples) <= 6)
        self.assertTrue(all(e["id"].startswith("dev-") for e in examples))
        self.assertIn("dev-s08", [e["id"] for e in examples])  # test question 7 (schema 2.4)

    def test_refuses_a_test_file(self):
        with self.assertRaises(ValueError):
            service.example_questions(REPO_ROOT / "data" / "eval" / "questions_v2_1_test.jsonl")

    def test_app_code_never_names_a_test_file(self):
        for path in APP_DIR.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("_test.jsonl", text, path.name)
            self.assertNotIn("questions_v1_test", text, path.name)


class DenseDeviceTests(unittest.TestCase):
    META = REPO_ROOT / "eval" / "results" / "2026-12-01_graphrag_dev_qv2.json"

    def test_gpu_cache_key_unchanged(self):
        meta = json.loads(self.META.read_text(encoding="utf-8"))["retrieval_index"]
        key = dense.cache_key(meta["model_id"], meta["revision"], meta["with_heading"], meta["units_sha256"],
                              meta["max_seq_length"])
        self.assertEqual(key, meta["embedding_cache_key"])
        self.assertEqual(key, dense.cache_key(meta["model_id"], meta["revision"], meta["with_heading"],
                                              meta["units_sha256"], meta["max_seq_length"], device="cuda"))

    def test_cpu_uses_another_cache_file(self):
        args = ("BAAI/bge-m3", "rev", False, "sha", 8192)
        self.assertNotEqual(dense.cache_key(*args, device="cpu"), dense.cache_key(*args))
        self.assertTrue(dense.cache_key(*args, device="cpu").endswith("-cpu"))

    def test_no_device_still_refuses_cpu(self):
        import torch

        with mock.patch.object(torch.cuda, "is_available", return_value=False):
            with self.assertRaises(RuntimeError):
                dense.DenseIndex("BAAI/bge-m3", False, revision="x")
            with self.assertRaises(RuntimeError):
                dense.DenseIndex.from_config()

    def test_unknown_device(self):
        with self.assertRaises(ValueError):
            dense.DenseIndex("BAAI/bge-m3", False, revision="x", device="gpu")


class StreamlitSmokeTests(unittest.TestCase):
    """The app script with a fake service: renders, answers an example, shows a setup error without a traceback."""

    def run_app(self, build):
        import streamlit as st
        from streamlit.testing.v1 import AppTest

        st.cache_resource.clear()  # the resource cache outlives one AppTest within the process
        with mock.patch.object(service, "build_resources", build):
            at = AppTest.from_file(str(APP_DIR / "streamlit_app.py"), default_timeout=60)
            at.run()
            return at

    def test_answers_an_example(self):
        view = service.AnswerView(system="graphrag", question="q", answer="Trả lời (Điều 44 khoản 1).", cited=[],
                                  coarse=[], invalid=[], context=[])

        def build(device):
            return resources()

        with mock.patch.object(service, "ask", return_value=view) as ask:
            at = self.run_app(build)
            self.assertFalse(at.exception)
            self.assertEqual(at.sidebar.radio[0].value, "graphrag")
            self.assertIn("Hỏi về quy chế đào tạo", " ".join(m.value for m in at.markdown))  # welcome screen
            at.sidebar.button[0].click().run()  # first example question
            self.assertFalse(at.exception)
            self.assertTrue(ask.called)
            self.assertIn("Trả lời", " ".join(m.value for m in at.markdown))

    def test_setup_error_is_a_message(self):
        def build(device):
            raise service.AppError("Không kết nối được Neo4j tại bolt://localhost:7687.")

        at = self.run_app(build)
        self.assertFalse(at.exception)
        self.assertIn("Neo4j", at.error[0].value)


if __name__ == "__main__":
    unittest.main()
