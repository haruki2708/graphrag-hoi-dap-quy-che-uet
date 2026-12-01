"""Tests for src/qa (citation extraction, systems) and eval/run_eval.py with a fake LLM (no API calls).
Run from the repo root:  python -m unittest discover -s tests -t .
"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from eval import run_eval
from src.llm import LLMResult
from src.qa import citations as cit
from src.qa import systems
from src.qa.answer import SYSTEM_PROMPT

_UNIT_RECORDS = [json.loads(line) for line in
                 (Path(__file__).resolve().parents[1] / "data" / "processed" / "qc3626_content_units.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line.strip()]
UNITS = {u["id"] for u in _UNIT_RECORDS}
ARTICLES = {u["dieu_id"] for u in _UNIT_RECORDS}


def ids(*short: str) -> list[str]:
    return [f"qc3626.{s}" for s in short]


class CitationTests(unittest.TestCase):
    def check(self, text: str, cited: list[str], invalid: list[str] | None = None, coarse: list[str] | None = None):
        got = cit.citations(text, UNITS, ARTICLES)
        self.assertEqual(got, (ids(*cited), ids(*(coarse or [])), ids(*(invalid or []))), text)

    def test_forms(self):
        self.check("Theo Điều 44 khoản 1 điểm a, sinh viên bị cảnh báo.", ["d44.k1"])
        self.check("Căn cứ khoản 2 Điều 17.", ["d17.k2"])
        self.check("Xem điểm a khoản 1 Điều 44.", ["d44.k1"])
        self.check("Theo Điều 44, khoản 2, điểm c.", ["d44.k2"])
        self.check("khoản 2, 3 Điều 10 quy định…", ["d10.k2", "d10.k3"])
        self.check("Điều 44 khoản 1 và 2.", ["d44.k1", "d44.k2"])

    def test_article_units(self):
        self.check("Điều 16 quy định học kỳ.", ["d16"])
        self.check("Theo Điều 35, sinh viên tài năng phải…", ["d35"])  # article-level doan_khong_so unit
        self.check("Điều 44 quy định xử lý học vụ.", ["d44"])           # article with lead text

    def test_point_d_with_stroke(self):
        self.check("Điều 46 khoản 1 điểm đ: ngoại ngữ.", ["d46.k1"])

    def test_coarse_whole_article(self):
        self.check("Theo Điều 46.", [], coarse=["d46"])               # article with clauses, no lead text
        self.check("Điều 46 và Điều 44 khoản 1.", ["d44.k1"], coarse=["d46"])
        self.assertEqual(len(ARTICLES), 51)

    def test_invalid_only_for_nonexistent_ids(self):
        self.check("Điều 16 khoản 2.", [], ["d16.k2"])                # clause does not exist
        self.check("Điều 99 khoản 1.", [], ["d99.k1"])
        self.check("Theo Điều 99.", [], ["d99"])                      # article does not exist

    def test_raw_codes_and_dedup(self):
        self.check("(mã qc3626.d44.k1.a) và Điều 44 khoản 1.", ["d44.k1"])

    def test_point_list_does_not_swallow_next_article(self):
        self.check("Theo Điều 44 khoản 1 điểm a và Điều 51.", ["d44.k1", "d51"])
        self.check("điểm a, b khoản 2 Điều 6 và Điều 16", ["d6.k2", "d16"])

    def test_order_and_mix(self):
        self.check("Điều 17 khoản 2; điểm a khoản 1 Điều 44; Điều 51.", ["d17.k2", "d44.k1", "d51"])


def fake_complete(role, system, messages, json_schema=None, run=0, use_cache=True, params_override=None):
    assert role == "answer" and system == SYSTEM_PROMPT
    text = "Theo Điều 44 khoản 1 điểm a và Điều 46."
    return LLMResult(text=text, parsed=None, role=role, provider="fake", model_requested="m", model_served="m",
                     run=run, finish_reason="end_turn", input_tokens=10, output_tokens=5, latency_s=0.1, attempts=1,
                     called_at="2026-10-27T00:00:00+07:00", from_cache=False, structured_output=False,
                     truncated=False, params=params_override or {"effort": "medium"})


class FakeIndex:
    top_k = 2
    units = [{"id": u, "heading": "H", "text": "T"} for u in ids("d44.k1", "d17.k2", "d16")]

    def search(self, query, k):
        return [(u["id"], 1.0) for u in self.units][:k]


def question(qid="dev-x", sources=("d44.k1", "d17.k2"), qtype="conditional", split="dev"):
    return {"id": qid, "question": "q?", "answer": "a", "source_ids": ids(*sources), "type": qtype, "split": split,
            "delegated": False, "origin": "manual", "ref_points": []}


class RunEvalTests(unittest.TestCase):
    def test_refuses_test_split(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(run_eval.main(["--system", "llm_only", "--split", "test"]), 2)

    def test_refuses_to_overwrite_without_flag(self):
        import tempfile
        from datetime import datetime
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            stem = f"{datetime.now(run_eval.VN_TZ):%Y-%m-%d}_llm_only_dev"
            (Path(tmp) / f"{stem}.csv").write_text("x", encoding="utf-8")
            err = io.StringIO()
            with mock.patch.object(run_eval, "RESULTS_DIR", Path(tmp)), redirect_stderr(err):
                self.assertEqual(run_eval.main(["--system", "llm_only", "--ids", "dev-m001"]), 2)
            self.assertIn("--overwrite", err.getvalue())
            self.assertEqual((Path(tmp) / f"{stem}.csv").read_text(encoding="utf-8"), "x")

    def test_judge_refuses_to_overwrite_without_flag(self):
        import tempfile

        from eval import judge_answers

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "2026-01-01_llm_only_dev.csv"
            source.write_text("id\n", encoding="utf-8")
            (Path(tmp) / "2026-01-01_llm_only_dev_judged.csv").write_text("keep", encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(judge_answers.main([str(source)]), 2)
            self.assertEqual((Path(tmp) / "2026-01-01_llm_only_dev_judged.csv").read_text(encoding="utf-8"), "keep")

    def test_rejects_non_dev_question(self):
        with self.assertRaises(ValueError):
            run_eval.evaluate("llm_only", [question(split="test")], 1, None, UNITS, ARTICLES, complete_fn=fake_complete)

    def test_llm_only_rows(self):
        rows = run_eval.evaluate("llm_only", [question()], 2, "low", UNITS, ARTICLES, complete_fn=fake_complete)
        self.assertEqual([r["run"] for r in rows], [0, 1])
        row = rows[0]
        self.assertEqual(row["cited_ids"], ids("d44.k1"))
        self.assertEqual(row["coarse_citations"], ids("d46"))       # "Điều 46": whole article, not invalid
        self.assertEqual(row["invalid_citations"], [])
        # coarse citations are left out: precision 1/1 (not 1/2), recall 1/2
        self.assertEqual((row["citation_recall"], row["citation_precision"]), (0.5, 1.0))
        self.assertIsNone(row["retrieved_ids"])
        self.assertIsNone(row["recall@5"])
        self.assertEqual(row["effort"], "low")

    def test_rag_rows_and_context(self):
        seen = {}

        def capture(role, system, messages, **kwargs):
            seen["content"] = messages[0]["content"]
            return fake_complete(role, system, messages, **kwargs)

        rows = run_eval.evaluate("rag_baseline", [question()], 1, None, UNITS, ARTICLES, complete_fn=capture, index=FakeIndex())
        self.assertEqual(rows[0]["retrieved_ids"], ids("d44.k1", "d17.k2", "d16"))
        self.assertEqual((rows[0]["recall@5"], rows[0]["mrr"]), (1.0, 1.0))
        self.assertIn("[H] (mã qc3626.d17.k2)", seen["content"])
        self.assertNotIn("qc3626.d16", seen["content"])  # only top_k = 2 units go into the prompt

    def test_out_of_scope_blank_metrics(self):
        rows = run_eval.evaluate("llm_only", [question(sources=(), qtype="out_of_scope")], 1, None, UNITS, ARTICLES,
                                 complete_fn=fake_complete)
        self.assertEqual((rows[0]["citation_recall"], rows[0]["citation_precision"]), (None, None))

    def test_failed_call_gives_error_row_and_continues(self):
        from src.llm import LLMError

        calls = []

        def flaky(role, system, messages, **kwargs):
            calls.append(kwargs["run"])
            if kwargs["run"] == 0:
                raise LLMError("boom", "answer", "fake", 503, 7)
            return fake_complete(role, system, messages, **kwargs)

        with redirect_stdout(io.StringIO()):
            rows = run_eval.evaluate("llm_only", [question()], 2, None, UNITS, ARTICLES, complete_fn=flaky)
        self.assertEqual(calls, [0, 1])
        self.assertTrue(rows[0]["error"].startswith("HTTP 503"))
        self.assertIsNone(rows[0]["answer"])
        self.assertIsNone(rows[1]["error"])
        self.assertEqual(rows[1]["cited_ids"], ids("d44.k1"))

    def test_cost_cap_stops_the_run(self):
        pricing = {"input_per_mtok": 1_000_000.0, "output_per_mtok": 0.0}  # every fresh call costs $10
        with self.assertRaises(run_eval.CostCapExceeded):
            run_eval.evaluate("llm_only", [question()], 3, None, UNITS, ARTICLES, complete_fn=fake_complete,
                              pricing=pricing, max_cost=15.0)

    def test_same_prompt_for_both_systems(self):
        self.assertIs(systems.SYSTEM_PROMPT, SYSTEM_PROMPT)


class BigIndex:
    """14 real unit ids, ranked in file order; top_k = 5 like the [dense] config."""
    top_k = 5
    units = [{"id": u["id"], "heading": "H", "text": "T"} for u in _UNIT_RECORDS[:14]]

    def search(self, query, k):
        return [(u["id"], 1.0) for u in self.units][:k]


class FakeRetrieval:
    def __init__(self, units):
        self.units = units

    def record(self):
        return {"units": self.units, "ranked": [], "triples": [{"x": 1}], "names": {"a": "b"}, "cypher": [{"name": "anchors"}]}


class FakeRetriever:
    def __init__(self, units, triples_in_context=False):
        from src.retrieval.graph import GraphConfig

        self.config = GraphConfig(triples_in_context=triples_in_context)
        self.units, self.calls = units, 0

    def retrieve(self, question):
        self.calls += 1
        return FakeRetrieval(self.units)

    def context_units(self, result):
        return [{"id": u, "heading": "G", "text": "T"} for u in result.units]


def capturing():
    seen = []

    def capture(role, system, messages, **kwargs):
        seen.append((system, messages[0]["content"]))
        return fake_complete(role, system, messages, **kwargs)
    return capture, seen


class NewSystemsTests(unittest.TestCase):
    def test_k12_puts_12_units_in_the_prompt_and_keeps_rag_baseline_at_top_k(self):
        capture, seen = capturing()
        rows = run_eval.evaluate("rag_baseline_k12", [question()], 1, None, UNITS, ARTICLES, complete_fn=capture,
                                 index=BigIndex())
        self.assertEqual(len(rows[0]["retrieved_ids"]), 12)
        self.assertEqual(seen[0][1].count("(mã "), 12)
        rows = run_eval.evaluate("rag_baseline", [question()], 1, None, UNITS, ARTICLES, complete_fn=capture,
                                 index=BigIndex())
        self.assertEqual(len(rows[0]["retrieved_ids"]), 10)
        self.assertEqual(seen[1][1].count("(mã "), 5)

    def test_graphrag_context_is_the_final_list_and_retrieval_runs_once(self):
        capture, seen = capturing()
        retriever = FakeRetriever(ids("d44.k1", "d17.k2", "d16"))
        records = {}
        rows = run_eval.evaluate("graphrag", [question()], 3, None, UNITS, ARTICLES, complete_fn=capture,
                                 retriever=retriever, graph_records=records)
        self.assertEqual(retriever.calls, 1)
        self.assertEqual([r["retrieved_ids"] for r in rows], [ids("d44.k1", "d17.k2", "d16")] * 3)
        self.assertEqual((rows[0]["recall@5"], rows[0]["mrr"]), (1.0, 1.0))
        self.assertEqual(seen[0][0], SYSTEM_PROMPT)
        self.assertIn("[G] (mã qc3626.d16)", seen[0][1])
        self.assertEqual(records["dev-x"], {"units": ids("d44.k1", "d17.k2", "d16"), "ranked": [],
                                            "cypher": [{"name": "anchors"}], "n_triples": 1})

    def test_graphrag_and_rag_share_the_context_format(self):
        from src.qa.answer import context_message

        capture, seen = capturing()
        units = ids("d44.k1", "d17.k2")
        run_eval.evaluate("graphrag", [question()], 1, None, UNITS, ARTICLES, complete_fn=capture,
                          retriever=FakeRetriever(units))
        self.assertEqual(seen[0][1], context_message("q?", [{"id": u, "heading": "G", "text": "T"} for u in units]))

    def test_context_id_that_is_not_a_unit_is_refused(self):
        with self.assertRaises(ValueError):
            run_eval.evaluate("graphrag", [question()], 1, None, UNITS, ARTICLES, complete_fn=fake_complete,
                              retriever=FakeRetriever(["qc3626.d99.k1"]))

    def test_triples_in_context_not_implemented(self):
        with self.assertRaises(NotImplementedError):
            systems.graphrag("q?", FakeRetriever(ids("d44.k1"), triples_in_context=True), complete_fn=fake_complete)

    def test_estimate_counts_each_distinct_prompt_once(self):
        counted = []

        def count(system, messages):
            counted.append(messages[0]["content"])
            return 1000

        fake = run_eval.estimating_complete(count, 400.4, "m")
        rows = run_eval.evaluate("llm_only", [question(), question(qid="dev-y")], 3, None, UNITS, ARTICLES,
                                 complete_fn=fake)
        self.assertEqual(len(counted), 1)  # same question text -> same prompt
        self.assertEqual(sum(r["input_tokens"] for r in rows), 6000)
        self.assertEqual(rows[0]["output_tokens"], 400)
        self.assertEqual(run_eval.cost_usd(rows, {"input_per_mtok": 0.1, "output_per_mtok": 0.5}, False),
                         round(6000 / 1e6 * 0.1 + 2400 / 1e6 * 0.5, 6))



class JudgeNameTests(unittest.TestCase):
    def test_judge_accepts_dev_and_dev_qv2_names_only(self):
        import tempfile

        from eval import judge_answers

        with tempfile.TemporaryDirectory() as tmp:
            for name, code in (("2026-01-01_llm_only_test.csv", 2), ("2026-01-01_llm_only_dev_qv2.csv", 2)):
                (Path(tmp) / name).write_text("id\n", encoding="utf-8")
            (Path(tmp) / "2026-01-01_llm_only_dev_qv2_judged.csv").write_text("keep", encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(judge_answers.main([str(Path(tmp) / "2026-01-01_llm_only_test.csv")]), 2)
            self.assertIn("chỉ chấm file kết quả trên dev", err.getvalue())
            err = io.StringIO()
            with redirect_stderr(err):  # a v2 dev name passes the name check and stops at the overwrite check
                self.assertEqual(judge_answers.main([str(Path(tmp) / "2026-01-01_llm_only_dev_qv2.csv")]), 2)
            self.assertIn("--overwrite", err.getvalue())


class QuestionSetRunEvalTests(unittest.TestCase):
    def test_v2_result_names_carry_qv2(self):
        import tempfile
        from datetime import datetime
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            stem = f"{datetime.now(run_eval.VN_TZ):%Y-%m-%d}_llm_only_dev_qv2"
            (Path(tmp) / f"{stem}.csv").write_text("x", encoding="utf-8")
            err = io.StringIO()
            with mock.patch.object(run_eval, "RESULTS_DIR", Path(tmp)), redirect_stderr(err):
                code = run_eval.main(["--system", "llm_only", "--question-set", "v2", "--ids", "dev-g001"])
            self.assertEqual(code, 2)
            self.assertIn(stem, err.getvalue())



class JudgeInvalidVerdictTests(unittest.TestCase):
    """A reply that is not a valid verdict counts as an error in the log, the metadata and the exit code."""

    def test_invalid_verdicts_are_errors(self):
        import csv
        import tempfile
        from unittest import mock

        from eval import judge_answers as ja
        from eval import retrieval_metrics as rm

        replies = {0: {"label": "dung", "reason": "ok"}, 1: None, 2: {"label": "tot", "reason": "?"}}

        def fake_complete(role, system, messages, json_schema=None, run=0, **kwargs):
            run_no = int(messages[0]["content"].split("RUN=")[1][0])
            return LLMResult(text="x", parsed=replies[run_no], role=role, provider="fake", model_requested="m",
                             model_served="m", run=0, finish_reason="stop", input_tokens=1, output_tokens=1,
                             latency_s=0.0, attempts=1, called_at="2026-12-01T00:00:00+07:00", from_cache=True,
                             structured_output=True)

        questions = {q["id"]: q for q in rm.load_dev_questions()}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "2026-12-01_graphrag_dev.csv"
            with path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=["id", "run", "answer", "error", "source_ids"])
                writer.writeheader()
                for run in range(3):
                    writer.writerow({"id": "dev-m001", "run": run, "answer": f"RUN={run}", "error": "",
                                     "source_ids": "qc3626.d16"})
            out = io.StringIO()
            with mock.patch.object(ja, "complete", fake_complete), redirect_stdout(out):
                code = ja.judge_file(path, "v2", None, False, questions, {"qc3626.d16": "t"}, None)
            self.assertEqual(code, 1)
            self.assertIn("lỗi: 2", out.getvalue())
            self.assertEqual(out.getvalue().count(ja.INVALID_VERDICT), 2)
            meta = json.loads((Path(tmp) / "2026-12-01_graphrag_dev_judged_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["invalid_verdicts"], 2)
            self.assertEqual([(e["run"], e["http_code"]) for e in meta["errors"]], [("1", None), ("2", None)])
            with (Path(tmp) / "2026-12-01_graphrag_dev_judged_v2.csv").open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["judge_label"] for r in rows], ["dung", "", ""])
            self.assertEqual([bool(r["judge_error"]) for r in rows], [False, True, True])

class GraphragC12Tests(unittest.TestCase):
    def test_graphrag_c12_uses_the_graphrag_call(self):
        capture, seen = capturing()
        retriever = FakeRetriever(ids("d44.k1", "d17.k2"))
        rows = run_eval.evaluate("graphrag_c12", [question()], 1, None, UNITS, ARTICLES, complete_fn=capture,
                                 retriever=retriever, graph_records={})
        self.assertEqual(rows[0]["retrieved_ids"], ids("d44.k1", "d17.k2"))
        self.assertEqual(seen[0][0], SYSTEM_PROMPT)
        self.assertIn("graphrag_c12", run_eval.SYSTEMS)

    def test_graphrag_fill_uses_the_graphrag_call(self):
        capture, seen = capturing()
        retriever = FakeRetriever(ids("d44.k1", "d17.k2"))
        rows = run_eval.evaluate("graphrag_fill", [question()], 1, None, UNITS, ARTICLES, complete_fn=capture,
                                 retriever=retriever, graph_records={})
        self.assertEqual(rows[0]["retrieved_ids"], ids("d44.k1", "d17.k2"))
        self.assertEqual(seen[0][0], SYSTEM_PROMPT)
        self.assertIn("graphrag_fill", run_eval.GRAPH_SYSTEMS)


if __name__ == "__main__":
    unittest.main()
