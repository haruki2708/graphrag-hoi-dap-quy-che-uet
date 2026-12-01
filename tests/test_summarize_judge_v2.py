"""Tests for eval/summarize.py --judge-prompt v1|v2 (no API; v2 inputs are small fixtures built in a temp dir).
Run from the repo root:  python -m unittest discover -s tests -t .
"""

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from eval import summarize as sm

DATE = "2026-10-27"
RESULTS = sm.REPO_ROOT / "eval" / "results"
HASH = "4e4d7b55a6b0ee15e5fdb043413cdc87696b69137ff953a3f1c82e82aeba2912"


def read_rows(path):
    with Path(path).open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def make_v2_fixture(tmp: Path, label="sai", hashes=None, prompt_version="v2", with_agreement=True) -> Path:
    """judged_v2 csv/json for both systems: the first 3 questions of the real v1 files, every label set to `label`."""
    hashes = hashes or {}
    for system in sm.SYSTEMS:
        rows = [r for r in read_rows(RESULTS / f"{DATE}_{system}_dev_judged.csv") if r["id"] in ("dev-m001", "dev-m017", "dev-m025")]
        for r in rows:
            r["judge_label"], r["judge_prompt"] = label, "v2"
        with (tmp / f"{DATE}_{system}_dev_judged_v2.csv").open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        (tmp / f"{DATE}_{system}_dev_judged_v2.json").write_text(json.dumps({
            "judge_prompt_version": prompt_version, "judge_prompt_sha256": hashes.get(system, HASH)}), encoding="utf-8")
        (tmp / f"{DATE}_{system}_dev.json").write_text(json.dumps({"cost_usd": 0.01}), encoding="utf-8")
    agreement = tmp / "agreement_v2.json"
    if with_agreement:
        agreement.write_text((RESULTS / "2026-11-01_judge_agreement_v2.json").read_text(encoding="utf-8"), encoding="utf-8")
    return agreement


class V1UnchangedTests(unittest.TestCase):
    def test_v1_summary_equals_the_committed_one(self):
        committed = json.loads((RESULTS / f"{DATE}_summary_dev.json").read_text(encoding="utf-8"))
        rebuilt = json.loads(json.dumps(sm.build_summary(DATE)))  # the same round trip the file went through
        self.assertEqual(rebuilt, committed)
        self.assertFalse(rebuilt["judge_calibrated"])
        for key in ("judge_prompt_version", "judge_prompt_sha256", "calibration"):
            self.assertNotIn(key, rebuilt)

    def test_v1_is_the_default_and_writes_the_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            for system in sm.SYSTEMS:
                for suffix in (".json", "_judged.csv"):
                    (Path(tmp) / f"{DATE}_{system}_dev{suffix}").write_bytes((RESULTS / f"{DATE}_{system}_dev{suffix}").read_bytes())
            with mock.patch.object(sm, "RESULTS_DIR", Path(tmp)), redirect_stdout(io.StringIO()):
                self.assertEqual(sm.main(["--date", DATE]), 0)
            written = json.loads((Path(tmp) / f"{DATE}_summary_dev.json").read_text(encoding="utf-8"))
            self.assertEqual(written, json.loads((RESULTS / f"{DATE}_summary_dev.json").read_text(encoding="utf-8")))
            self.assertFalse((Path(tmp) / f"{DATE}_summary_dev_judge_v2.json").exists())


class V2Tests(unittest.TestCase):
    def test_v2_reads_the_judged_v2_files_and_records_the_judge(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp), label="sai")
            summary = sm.build_summary(DATE, "v2", Path(tmp), agreement)
        self.assertEqual(summary["judge_prompt_version"], "v2")
        self.assertEqual(summary["judge_prompt_sha256"], HASH)
        self.assertTrue(summary["judge_calibrated"])
        cal = summary["calibration"]
        self.assertEqual((cal["n"], cal["agree"], cal["agreement"], cal["kappa"]), (30, 28, 0.9333, 0.8983))
        self.assertEqual(cal["agreement_file"], str(agreement))  # outside the repo: shown as given
        self.assertIn("lạc quan", cal["note"])
        self.assertIn("kiểm thêm khoảng 10 mẫu mới ở T5", cal["note"])
        # all labels were set to "sai" in the v2 fixture, so the scores prove the v2 file was read (v1 has "dung")
        for system in sm.SYSTEMS:
            self.assertEqual(summary["systems"][system]["groups"]["total"]["judge_score"]["mean"], 0.0)

    def test_agreement_path_inside_the_repo_is_recorded_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_v2_fixture(Path(tmp))
            summary = sm.build_summary(DATE, "v2", Path(tmp), sm.AGREEMENT_V2)
        self.assertEqual(summary["calibration"]["agreement_file"], "eval/results/2026-11-01_judge_agreement_v2.json")

    def test_main_writes_the_v2_file_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp))
            out = io.StringIO()
            with mock.patch.object(sm, "RESULTS_DIR", Path(tmp)), redirect_stdout(out):
                self.assertEqual(sm.main(["--date", DATE, "--judge-prompt", "v2", "--agreement", str(agreement)]), 0)
            self.assertTrue((Path(tmp) / f"{DATE}_summary_dev_judge_v2.json").exists())
            self.assertFalse((Path(tmp) / f"{DATE}_summary_dev.json").exists())
            self.assertIn("prompt v2", out.getvalue())

    def test_missing_v2_csv_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp))
            (Path(tmp) / f"{DATE}_rag_baseline_dev_judged_v2.csv").unlink()
            with self.assertRaises(sm.MissingInput) as ctx:
                sm.build_summary(DATE, "v2", Path(tmp), agreement)
            self.assertIn(f"{DATE}_rag_baseline_dev_judged_v2.csv", str(ctx.exception))
            self.assertIn("--judge-prompt v2", str(ctx.exception))
            err = io.StringIO()
            with mock.patch.object(sm, "RESULTS_DIR", Path(tmp)), redirect_stderr(err):
                self.assertEqual(sm.main(["--date", DATE, "--judge-prompt", "v2", "--agreement", str(agreement)]), 2)
            self.assertIn("LỖI: thiếu file", err.getvalue())
            self.assertFalse((Path(tmp) / f"{DATE}_summary_dev_judge_v2.json").exists())

    def test_v2_never_falls_back_to_the_v1_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp))
            (Path(tmp) / f"{DATE}_llm_only_dev_judged_v2.csv").unlink()
            (Path(tmp) / f"{DATE}_llm_only_dev_judged.csv").write_bytes((RESULTS / f"{DATE}_llm_only_dev_judged.csv").read_bytes())
            with self.assertRaises(sm.MissingInput):
                sm.build_summary(DATE, "v2", Path(tmp), agreement)

    def test_other_inconsistencies_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp), hashes={"rag_baseline": "0" * 64})
            with self.assertRaisesRegex(sm.MissingInput, "hash prompt"):
                sm.build_summary(DATE, "v2", Path(tmp), agreement)
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp), prompt_version="v1")
            with self.assertRaisesRegex(sm.MissingInput, "không phải kết quả chấm prompt v2"):
                sm.build_summary(DATE, "v2", Path(tmp), agreement)
        with tempfile.TemporaryDirectory() as tmp:
            make_v2_fixture(Path(tmp), with_agreement=False)
            with self.assertRaisesRegex(sm.MissingInput, "thiếu file hiệu chỉnh"):
                sm.build_summary(DATE, "v2", Path(tmp), Path(tmp) / "agreement_v2.json")
        with tempfile.TemporaryDirectory() as tmp:  # an agreement file of the v1 prompt cannot back a v2 summary
            make_v2_fixture(Path(tmp))
            v1_agreement = RESULTS / "2026-10-27_judge_agreement_v1.json"
            with self.assertRaisesRegex(sm.MissingInput, "không phải hiệu chỉnh của prompt v2"):
                sm.build_summary(DATE, "v2", Path(tmp), v1_agreement)


def add_system(tmp: Path, name: str, date: str, source: str = "rag_baseline") -> None:
    """Copy a system's v2 fixture files under another system name and date."""
    for suffix in ("_dev_judged_v2.csv", "_dev_judged_v2.json", "_dev.json"):
        (tmp / f"{date}_{name}{suffix}").write_text((tmp / f"{DATE}_{source}{suffix}").read_text(encoding="utf-8"),
                                                    encoding="utf-8")


class MoreSystemsTests(unittest.TestCase):
    def test_extra_systems_at_their_own_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp))
            add_system(Path(tmp), "graphrag", "2026-12-01")
            add_system(Path(tmp), "rag_baseline_k12", "2026-12-01")
            dates = sm.parse_system_dates(["graphrag=2026-12-01", "rag_baseline_k12=2026-12-01"], DATE)
            summary = sm.build_summary(DATE, "v2", Path(tmp), agreement, dates)
        self.assertEqual(list(summary["systems"]), ["llm_only", "rag_baseline", "graphrag", "rag_baseline_k12"])
        self.assertEqual(summary["system_dates"]["graphrag"], "2026-12-01")
        self.assertIn("retrieval", summary["systems"]["graphrag"]["groups"]["total"])
        self.assertNotIn("retrieval", summary["systems"]["llm_only"]["groups"]["total"])
        cv = summary["systems"]["graphrag"]["citation_validity"]
        self.assertEqual(cv["total"], cv["valid"] + cv["coarse"] + cv["invalid"])

    def test_main_writes_under_the_latest_date_and_keeps_the_old_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp))
            add_system(Path(tmp), "graphrag", "2026-12-01")
            out = io.StringIO()
            with mock.patch.object(sm, "RESULTS_DIR", Path(tmp)), redirect_stdout(out):
                self.assertEqual(sm.main(["--date", DATE, "--judge-prompt", "v2", "--agreement", str(agreement),
                                          "--system", "graphrag=2026-12-01"]), 0)
            self.assertTrue((Path(tmp) / "2026-12-01_summary_dev_judge_v2.json").exists())
            self.assertFalse((Path(tmp) / f"{DATE}_summary_dev_judge_v2.json").exists())
            self.assertIn("So sánh các hệ", out.getvalue())

    def test_system_option_refused_for_v1_and_bad_form(self):
        with self.assertRaises(sm.MissingInput):
            sm.build_summary(DATE, "v1", system_dates={"graphrag": "2026-12-01"})
        with self.assertRaises(sm.MissingInput):
            sm.parse_system_dates(["graphrag"], DATE)

    def test_different_judge_hash_in_an_extra_system_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            agreement = make_v2_fixture(Path(tmp))
            add_system(Path(tmp), "graphrag", "2026-12-01")
            (Path(tmp) / "2026-12-01_graphrag_dev_judged_v2.json").write_text(
                json.dumps({"judge_prompt_version": "v2", "judge_prompt_sha256": "other"}), encoding="utf-8")
            with self.assertRaises(sm.MissingInput):
                sm.build_summary(DATE, "v2", Path(tmp), agreement, {"llm_only": DATE, "graphrag": "2026-12-01"})



class QuestionSetTests(unittest.TestCase):
    def test_set_names(self):
        from eval import retrieval_metrics as rm

        self.assertEqual(rm.question_set_suffix("v1"), "")
        self.assertEqual(rm.question_set_suffix("v2"), "_qv2")
        self.assertEqual(rm.question_set_of("2026-12-01_graphrag_dev_qv2_judged_v2.csv"), "v2")
        self.assertEqual(rm.question_set_of("2026-10-27_rag_baseline_dev.csv"), "v1")
        v1 = {q["id"] for q in rm.load_dev_questions(rm.QUESTION_SETS["v1"])}
        self.assertEqual((rm.question_group("dev-s04", v1), rm.question_group("dev-g001", v1)), ("v1", "v2_moi"))

    def test_v2_set_reads_qv2_files_and_groups_by_nhom(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            agreement = make_v2_fixture(tmp)
            for system in sm.SYSTEMS:  # rename the fixture to the _qv2 names and add one new v2 question
                rows = read_rows(tmp / f"{DATE}_{system}_dev_judged_v2.csv")
                new = dict(rows[0], id="dev-g001", origin="generated")
                with (tmp / f"{DATE}_{system}_dev_qv2_judged_v2.csv").open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows + [new])
                for suffix in ("_judged_v2.json", ".json"):
                    (tmp / f"{DATE}_{system}_dev_qv2{suffix}").write_text(
                        (tmp / f"{DATE}_{system}_dev{suffix}").read_text(encoding="utf-8"), encoding="utf-8")
            summary = sm.build_summary(DATE, "v2", tmp, agreement, question_set="v2")
        groups = summary["systems"]["rag_baseline"]["groups"]
        self.assertEqual(sorted(groups["nhom"]), ["v1", "v2_moi"])
        self.assertEqual(groups["nhom"]["v2_moi"]["n_questions"], 1)
        self.assertEqual(summary["question_set"], "v2")

    def test_question_set_needs_v2_judge(self):
        with self.assertRaises(sm.MissingInput):
            sm.build_summary(DATE, "v1", question_set="v2")


if __name__ == "__main__":
    unittest.main()
