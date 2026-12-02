"""Tests for the T9 test split (PLAN 5b exception): eval/retrieval_metrics.py, run_eval.py, judge_answers.py,
summarize.py with --split test --question-set v2.1. No API call; the real test questions are never read (fake files,
or the loader is mocked).
Run from the repo root:  python -m unittest discover -s tests -t .
"""

import csv
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from eval import judge_answers
from eval import retrieval_metrics as rm
from eval import run_eval
from eval import summarize as sm
from src.llm import LLMError
from tests.test_qa import ARTICLES, UNITS, fake_complete, question

TEST_ARGS = ["--split", "test", "--question-set", "v2.1", "--runs", "3"]


def write_jsonl(path: Path, records: list[dict]) -> str:
    raw = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def no_real_test_read(*args, **kwargs):
    raise AssertionError("the real test file must not be read here")


class LoadTestQuestionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "questions_fake_test.jsonl"
        self.sha = write_jsonl(self.path, [question("test-001", split="test"), question("test-002", split="test")])

    def tearDown(self):
        self.tmp.cleanup()

    def test_right_sha_loads(self):
        got = rm.load_test_questions("v2.1", self.path, self.sha)
        self.assertEqual([q["id"] for q in got], ["test-001", "test-002"])

    def test_wrong_sha_is_refused(self):
        with self.assertRaisesRegex(ValueError, "sha256"):
            rm.load_test_questions("v2.1", self.path, "0" * 64)

    def test_locked_sha_is_the_default(self):
        # a fake file can never match the locked hash of the real test v2.1 file
        with self.assertRaisesRegex(ValueError, rm.TEST_SHA256["v2.1"]):
            rm.load_test_questions("v2.1", self.path)
        self.assertEqual(rm.TEST_SHA256["v2.1"], "f5ced542b061c91612d90ae7b7b2caa4553b3c847bafd75073c9a68aded676dc")
        self.assertEqual(rm.TEST_QUESTION_SETS["v2.1"].name, "questions_v2_1_test.jsonl")

    def test_other_test_sets_are_refused(self):
        for qs in ("v1", "v2", "v2.2"):
            with self.subTest(qs), self.assertRaisesRegex(ValueError, "refused"):
                rm.load_test_questions(qs, self.path, self.sha)

    def test_a_record_that_is_not_test_is_refused(self):
        path = self.dir / "mixed_test.jsonl"
        sha = write_jsonl(path, [question("test-001", split="test"), question("dev-x", split="dev")])
        with self.assertRaisesRegex(ValueError, "dev-x"):
            rm.load_test_questions("v2.1", path, sha)

    def test_a_file_not_named_test_is_refused(self):
        path = self.dir / "questions_v2_dev.jsonl"
        sha = write_jsonl(path, [question("test-001", split="test")])
        with self.assertRaisesRegex(ValueError, "not a test file"):
            rm.load_test_questions("v2.1", path, sha)


class NamesTests(unittest.TestCase):
    def test_suffix_and_split_of(self):
        self.assertEqual(rm.test_set_suffix("v2.1"), "_qv2_1")
        for name in ("2026-12-01_graphrag_test_qv2_1.csv", "2026-12-01_graphrag_test_qv2_1.json",
                     "2026-12-01_graphrag_test_qv2_1_judged_v2.csv"):
            self.assertEqual(rm.split_of(name), "test", name)
            self.assertEqual(rm.test_set_of(name), "v2.1", name)
        for name in ("2026-12-01_graphrag_dev_qv2.csv", "2026-12-01_graphrag_dev.csv",
                     "2026-12-01_graphrag_dev_qv2_judged_v2.csv"):
            self.assertEqual(rm.split_of(name), "dev", name)
            self.assertEqual(rm.question_set_of(name), "v2" if "qv2" in name else "v1", name)
        with self.assertRaises(ValueError):
            rm.test_set_of("2026-12-01_graphrag_dev_qv2.csv")

    def test_existing_test_results_any_date_and_effort_only_this_system(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("2026-12-01_graphrag_fill_test_qv2_1.csv",          # another system
                         "2026-12-01_graphrag_dev_qv2.csv",                  # dev
                         "2026-12-01_graphrag_test_qv2_1_judged_v2.csv",     # judged file, not a run
                         "2026-12-01_graphrag_test.csv"):                   # old test name, not v2.1
                (Path(tmp) / name).write_text("x", encoding="utf-8")
            self.assertEqual(run_eval.existing_test_results("graphrag", "v2.1", Path(tmp)), [])
            for name in ("2026-11-30_graphrag_test_qv2_1.json", "2026-12-24_graphrag_low_test_qv2_1.csv"):
                (Path(tmp) / name).write_text("x", encoding="utf-8")
            self.assertEqual(run_eval.existing_test_results("graphrag", "v2.1", Path(tmp)),
                             ["2026-11-30_graphrag_test_qv2_1.json", "2026-12-24_graphrag_low_test_qv2_1.csv"])
            self.assertEqual(run_eval.existing_test_results("graphrag_fill", "v2.1", Path(tmp)),
                             ["2026-12-01_graphrag_fill_test_qv2_1.csv"])


class RunEvalMainTests(unittest.TestCase):
    """main() argument checks; each refusal happens before the test file is read and before any LLM call."""

    def run_main(self, argv, results_dir: Path) -> tuple[int, str]:
        err = io.StringIO()
        with mock.patch.object(run_eval, "RESULTS_DIR", results_dir), \
                mock.patch.object(rm, "load_test_questions", side_effect=no_real_test_read), \
                redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = run_eval.main(argv)
        return code, err.getvalue()

    def test_test_v1_and_v2_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for qs in ("v1", "v2"):
                with self.subTest(qs):
                    code, err = self.run_main(["--system", "llm_only", "--split", "test", "--question-set", qs],
                                              Path(tmp))
                    self.assertEqual(code, 2)
                    self.assertIn("test chỉ chạy bộ ['v2.1']", err)

    def test_v2_1_is_refused_on_dev(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, err = self.run_main(["--system", "llm_only", "--question-set", "v2.1"], Path(tmp))
        self.assertEqual(code, 2)
        self.assertIn("chỉ dùng với --split test", err)

    def test_ids_limit_and_unknown_split_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for extra in (["--ids", "test-001"], ["--limit", "1"]):
                with self.subTest(extra):
                    self.assertEqual(self.run_main(["--system", "llm_only", *TEST_ARGS, *extra], Path(tmp))[0], 2)
            self.assertEqual(self.run_main(["--system", "llm_only", "--split", "train"], Path(tmp))[0], 2)

    def test_existing_results_refused_even_with_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "2026-11-30_llm_only_test_qv2_1.csv"
            old.write_text("keep", encoding="utf-8")
            for extra in ([], ["--overwrite"], ["--estimate"]):
                with self.subTest(extra):
                    code, err = self.run_main(["--system", "llm_only", *TEST_ARGS, *extra], Path(tmp))
                    self.assertEqual(code, 2)
                    self.assertIn("đã chạy test", err)
            self.assertEqual(old.read_text(encoding="utf-8"), "keep")
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), [old.name])

    def test_retry_errors_needs_a_test_result_file_of_this_system(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "2026-12-01_rag_baseline_test_qv2_1.csv").write_text("x", encoding="utf-8")
            (Path(tmp) / "2026-12-01_llm_only_dev_qv2.csv").write_text("x", encoding="utf-8")
            cases = [["--system", "llm_only", "--question-set", "v2", "--retry-errors",
                      str(Path(tmp) / "2026-12-01_llm_only_dev_qv2.csv")],                       # dev
                     ["--system", "llm_only", *TEST_ARGS, "--retry-errors",
                      str(Path(tmp) / "2026-12-01_rag_baseline_test_qv2_1.csv")],               # other system
                     ["--system", "llm_only", *TEST_ARGS, "--retry-errors",
                      str(Path(tmp) / "2026-12-01_llm_only_test_qv2_1.csv")]]                   # no such file
            for argv in cases:
                with self.subTest(argv):
                    self.assertEqual(self.run_main(argv, Path(tmp))[0], 2)

    def test_wrong_sha_refused_by_main(self):
        """The real loader with v2.1 pointed at a fake file: its sha256 is not the locked one."""
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "questions_v2_1_test.jsonl"
            write_jsonl(fake, [question("test-001", split="test")])
            err = io.StringIO()
            with mock.patch.object(run_eval, "RESULTS_DIR", Path(tmp)), \
                    mock.patch.dict(rm.TEST_QUESTION_SETS, {"v2.1": fake}), \
                    redirect_stderr(err), redirect_stdout(io.StringIO()):
                code = run_eval.main(["--system", "llm_only", *TEST_ARGS])
            self.assertEqual(code, 2)
            self.assertIn("differs from the locked", err.getvalue())
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), [fake.name])  # no result file


class EvaluateSplitTests(unittest.TestCase):
    def test_dev_default_refuses_test_and_test_refuses_dev(self):
        with self.assertRaises(ValueError):
            run_eval.evaluate("llm_only", [question(split="test")], 1, None, UNITS, ARTICLES, complete_fn=fake_complete)
        with self.assertRaises(ValueError):
            run_eval.evaluate("llm_only", [question(split="dev")], 1, None, UNITS, ARTICLES, complete_fn=fake_complete,
                              split="test")
        rows = run_eval.evaluate("llm_only", [question("test-001", split="test")], 2, None, UNITS, ARTICLES,
                                 complete_fn=fake_complete, split="test")
        self.assertEqual([(r["id"], r["run"]) for r in rows], [("test-001", 0), ("test-001", 1)])

    def test_only_answers_the_listed_pairs(self):
        calls = []

        def counting(role, system, messages, **kwargs):
            calls.append(kwargs["run"])
            return fake_complete(role, system, messages, **kwargs)

        qs = [question("test-001", split="test"), question("test-002", split="test")]
        rows = run_eval.evaluate("llm_only", qs, 3, None, UNITS, ARTICLES, complete_fn=counting, split="test",
                                 only={("test-002", 1)})
        self.assertEqual([(r["id"], r["run"]) for r in rows], [("test-002", 1)])
        self.assertEqual(calls, [1])


class RetryErrorsTests(unittest.TestCase):
    PRICING = {"input_per_mtok": 0.1, "output_per_mtok": 0.5}

    def test_only_error_rows_are_answered_again_and_the_retry_is_logged(self):
        from datetime import datetime

        qs = [question("test-001", split="test"), question("test-002", split="test")]

        first_calls = []

        def flaky(role, system, messages, **kwargs):  # calls in order: test-001 run 0, 1; test-002 run 0, 1
            first_calls.append(kwargs["run"])
            if len(first_calls) == 4:
                raise LLMError("boom", "answer", "fake", 529, 7)
            return fake_complete(role, system, messages, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "2026-12-01_llm_only_test_qv2_1.csv"
            with redirect_stdout(io.StringIO()):
                rows = run_eval.evaluate("llm_only", qs, 2, None, UNITS, ARTICLES, complete_fn=flaky, split="test")
            self.assertEqual([r["id"] for r in rows if r["error"]], ["test-002"])
            run_eval.write_csv(path, rows)
            path.with_suffix(".json").write_text(json.dumps({
                "split": "test", "cost_usd": 0.0, "errors": [{"id": "test-002", "run": 1, "error": "HTTP 529"}]}),
                encoding="utf-8")
            before = path.read_text(encoding="utf-8").splitlines()

            calls = []

            def counting(role, system, messages, **kwargs):
                calls.append(kwargs["run"])
                return fake_complete(role, system, messages, **kwargs)

            now = datetime(2026, 12, 1, 10, 0, tzinfo=run_eval.VN_TZ)
            with mock.patch.object(run_eval, "git_commit", return_value="abc123"), \
                    mock.patch.object(run_eval, "git_state", return_value={"git_dirty": False,
                                                                           "git_untracked_files": 0}), \
                    redirect_stdout(io.StringIO()):
                code = run_eval.retry_errors(path, "llm_only", qs, 2, None, UNITS, ARTICLES,
                                             {"complete_fn": counting}, self.PRICING, 1.0, now)
            self.assertEqual(code, 0)
            self.assertEqual(calls, [1])  # one call: test-002 run 1
            after = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(after), len(before))
            changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
            self.assertEqual(changed, [4])  # header, test-001 run 0, run 1, test-002 run 0, test-002 run 1
            with path.open(encoding="utf-8") as f:
                merged = list(csv.DictReader(f))
            self.assertEqual([(r["id"], r["run"], r["error"]) for r in merged],
                             [("test-001", "0", ""), ("test-001", "1", ""), ("test-002", "0", ""),
                              ("test-002", "1", "")])
            meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(meta["errors"], [])
            self.assertEqual(meta["tokens"], {"input": 40, "output": 20})
            self.assertEqual(meta["cost_usd"], round((40 * 0.1 + 20 * 0.5) / 1e6, 6))
            retry = meta["retries"][0]
            self.assertEqual((retry["rows"], retry["answered"], retry["still_failed"], retry["git_commit"]),
                             (["test-002#run1"], 1, 0, "abc123"))
            self.assertEqual(retry["at"], "2026-12-01T10:00:00+07:00")

    def test_no_error_rows_no_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "2026-12-01_llm_only_test_qv2_1.csv"
            run_eval.write_csv(path, run_eval.evaluate("llm_only", [question("test-001", split="test")], 1, None,
                                                       UNITS, ARTICLES, complete_fn=fake_complete, split="test"))
            before = path.read_bytes()
            with redirect_stdout(io.StringIO()):
                code = run_eval.retry_errors(path, "llm_only", [question("test-001", split="test")], 1, None, UNITS,
                                             ARTICLES, {"complete_fn": no_real_test_read}, self.PRICING, 1.0, None)
            self.assertEqual(code, 0)
            self.assertEqual(path.read_bytes(), before)


class JudgeNamesTests(unittest.TestCase):
    def test_test_v2_1_file_loads_the_locked_test_set(self):
        with mock.patch.object(rm, "load_test_questions", side_effect=ValueError("stop here")) as loader, \
                redirect_stderr(io.StringIO()):
            self.assertEqual(judge_answers.main(["2026-12-01_llm_only_test_qv2_1.csv", "--judge-prompt", "v2"]), 2)
        loader.assert_called_once_with("v2.1")

    def test_other_test_names_are_refused(self):
        with mock.patch.object(rm, "load_test_questions", side_effect=no_real_test_read), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            # old test name: read as dev, then refused by the file-name check
            self.assertEqual(judge_answers.main(["2026-12-01_llm_only_test.csv", "--judge-prompt", "v2"]), 2)
        with redirect_stderr(io.StringIO()):
            # test v2: refused by the loader (only v2.1)
            self.assertEqual(judge_answers.main(["2026-12-01_llm_only_test_qv2.csv", "--judge-prompt", "v2"]), 2)


class SummarizeTestSplitTests(unittest.TestCase):
    DATE = "2026-12-01"

    def make_fixture(self, tmp: Path) -> None:
        """Dev v2 results of llm_only and rag_baseline renamed as test v2.1 results (their content does not matter)."""
        for system in sm.SYSTEMS:
            for src_suffix, dst_suffix in (("_dev_qv2.json", "_test_qv2_1.json"),
                                           ("_dev_qv2_judged_v2.csv", "_test_qv2_1_judged_v2.csv"),
                                           ("_dev_qv2_judged_v2.json", "_test_qv2_1_judged_v2.json")):
                (tmp / f"{self.DATE}_{system}{dst_suffix}").write_bytes(
                    (sm.RESULTS_DIR / f"{self.DATE}_{system}{src_suffix}").read_bytes())

    def test_test_summary_groups_and_file_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_fixture(Path(tmp))
            with mock.patch.object(sm, "RESULTS_DIR", Path(tmp)), redirect_stdout(io.StringIO()):
                self.assertEqual(sm.main(["--date", self.DATE, "--judge-prompt", "v2", "--split", "test",
                                          "--question-set", "v2.1"]), 0)
            out = Path(tmp) / f"{self.DATE}_summary_test_qv2_1_judge_v2.json"
            summary = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((summary["split"], summary["question_set"]), ("test", "v2.1"))
        self.assertEqual(summary["questions_file"], "data/eval/questions_v2_1_test.jsonl")
        self.assertEqual(summary["questions_sha256"], rm.TEST_SHA256["v2.1"])
        for system in sm.SYSTEMS:
            groups = summary["systems"][system]["groups"]
            self.assertIn("origin", groups)
            self.assertIn("type", groups)
            self.assertIn("delegated", groups)
            self.assertNotIn("nhom", groups)

    def test_test_needs_v2_judge_and_v2_1(self):
        for version, qs in (("v1", "v2.1"), ("v2", "v2"), ("v2", "v1")):
            with self.subTest((version, qs)), self.assertRaises(sm.MissingInput):
                sm.build_summary(self.DATE, version, sm.RESULTS_DIR, question_set=qs, split="test")
        with self.assertRaises(sm.MissingInput):
            sm.build_summary(self.DATE, "v2", sm.RESULTS_DIR, question_set="v2.1")  # v2.1 on dev

    def test_dev_v2_summary_unchanged(self):
        """The committed 7-system dev v2 summary is rebuilt identically."""
        committed = json.loads((sm.RESULTS_DIR / f"{self.DATE}_summary_dev_qv2_judge_v2.json")
                               .read_text(encoding="utf-8"))
        system_dates = committed["system_dates"]
        rebuilt = json.loads(json.dumps(sm.build_summary(self.DATE, "v2", sm.RESULTS_DIR, sm.AGREEMENT_V2,
                                                         system_dates, "v2")))
        self.assertEqual(rebuilt, committed)


if __name__ == "__main__":
    unittest.main()
