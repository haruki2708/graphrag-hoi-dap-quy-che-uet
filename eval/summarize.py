"""Summarise the judged dev results of both baselines (T2 "Xong khi").

Run from the repo root:  python eval/summarize.py [--date 2026-10-27] [--judge-prompt v1|v2] [--agreement <json>]

v1 (default): reads eval/results/<date>_<system>_dev_judged.csv (+ the run_eval .json for cost) for llm_only and
rag_baseline; writes eval/results/<date>_summary_dev.json and prints the tables. Unchanged since T2.
v2: reads <date>_<system>_dev_judged_v2.csv (made by judge_answers.py --judge-prompt v2) and writes
<date>_summary_dev_judge_v2.json, never the v1 summary. The metadata holds the prompt version, the sha256 of the
judge system prompt (from the <stem>_judged_v2.json files, which must agree) and the calibration result read from
the agreement file (eval/judge_agreement.py --label v2).
v2 with --system NAME=DATE (repeatable, T5): adds systems such as rag_baseline_k12 and graphrag whose files carry
another date, e.g. --system rag_baseline_k12=2026-12-01 --system graphrag=2026-12-01; the summary is written as
<latest date>_summary_dev_judge_v2.json, adds per-system citation validity and prints a comparison table.
Judge score: dung = 1, mot_phan = 0.5, sai = 0. Per-run metrics are averaged over the runs, with min-max.
--split test --question-set v2.1 (T9, PLAN 5b): reads <date>_<system>_test_qv2_1_judged_v2.csv (v2 judge only),
groups by origin, type and delegated (no v1 / v2 group), writes <date>_summary_test_qv2_1_judge_v2.json.
"""

import argparse
import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from eval import retrieval_metrics as rm  # noqa: E402

RESULTS_DIR = REPO_ROOT / "eval" / "results"
AGREEMENT_V2 = RESULTS_DIR / "2026-11-01_judge_agreement_v2.json"  # calibration of GLM + prompt v2 (owner labels, 30 answers)
SYSTEMS = ("llm_only", "rag_baseline")  # the default pair (T2); more systems via --system NAME=DATE (v2 only)
RETRIEVAL_SYSTEMS = ("rag_baseline", "rag_baseline_k12", "graphrag", "graphrag_t2c", "graphrag_c12", "graphrag_fill")
LABELS = ("dung", "mot_phan", "sai")
LABEL_SCORE = {"dung": 1.0, "mot_phan": 0.5, "sai": 0.0}
GROUP_KEYS = ("origin", "type", "delegated")
GROUP_KEYS_V2 = GROUP_KEYS + ("nhom",)  # --question-set v2: also v1 questions vs questions new in v2
FLOAT_FIELDS = ("recall@5", "recall@10", "mrr", "citation_recall", "citation_precision", "latency_s")
INT_FIELDS = ("input_tokens", "output_tokens", "run")
LIST_FIELDS = ("source_ids", "retrieved_ids", "cited_ids", "coarse_citations", "invalid_citations")


def parse_row(raw: dict) -> dict:
    row = dict(raw)
    for key in FLOAT_FIELDS:
        row[key] = float(raw[key]) if raw.get(key) not in (None, "") else None
    for key in INT_FIELDS:
        row[key] = int(raw[key]) if raw.get(key) not in (None, "") else None
    for key in LIST_FIELDS:
        row[key] = raw.get(key, "").split() if raw.get(key) else []
    row["delegated"] = str(raw.get("delegated")).lower() == "true"
    row["from_cache"] = str(raw.get("from_cache")).lower() == "true"
    row["failed"] = bool(raw.get("error")) or bool(raw.get("judge_error"))
    return row


def mean(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 4) if values else None


def spread(per_run: list[float | None]) -> dict:
    """Mean over runs and min-max between runs."""
    values = [v for v in per_run if v is not None]
    if not values:
        return {"mean": None, "min": None, "max": None}
    return {"mean": round(sum(values) / len(values), 4), "min": round(min(values), 4), "max": round(max(values), 4)}


def by_run(rows: list[dict]) -> dict[int, list[dict]]:
    runs = defaultdict(list)
    for r in rows:
        runs[r["run"]].append(r)
    return dict(sorted(runs.items()))


def label_distribution(rows: list[dict]) -> dict:
    """Per label: count per run averaged over runs, with min-max."""
    runs = by_run(rows)
    return {label: spread([sum(r["judge_label"] == label for r in rs) for rs in runs.values()]) for label in LABELS}


def judge_score(rows: list[dict]) -> dict:
    runs = by_run(rows)
    return spread([mean([LABEL_SCORE[r["judge_label"]] for r in rs if r["judge_label"] in LABEL_SCORE])
                   for rs in runs.values()])


def unstable_questions(rows: list[dict]) -> list[str]:
    """Questions whose judge label is not the same in every run."""
    labels = defaultdict(set)
    for r in rows:
        labels[r["id"]].add(r["judge_label"])
    return sorted(qid for qid, seen in labels.items() if len(seen) > 1)


def check_retrieval_consistent(rows: list[dict]) -> None:
    """Retrieval does not depend on the run: same retrieved ids and scores for a question in every run."""
    seen = {}
    for r in rows:
        key = (tuple(r["retrieved_ids"]), r["recall@5"], r["recall@10"], r["mrr"])
        if r["id"] in seen and seen[r["id"]] != key:
            raise AssertionError(f"{r['id']}: retrieval differs between runs")
        seen[r["id"]] = key


def group_summary(rows: list[dict], with_retrieval: bool) -> dict:
    scored = [r for r in rows if r["type"] != "out_of_scope"]
    first_run = [r for r in scored if r["run"] == min(x["run"] for x in rows)]
    out = {
        "n_questions": len({r["id"] for r in rows}),
        "judge_score": judge_score(rows),
        "labels": label_distribution(rows),
        "citation_recall": spread([mean([r["citation_recall"] for r in rs]) for rs in by_run(scored).values()]),
        "citation_precision": spread([mean([r["citation_precision"] for r in rs]) for rs in by_run(scored).values()]),
    }
    if with_retrieval:
        out["retrieval"] = {k: mean([r[k] for r in first_run]) for k in ("recall@5", "recall@10", "mrr")}
        out["retrieval"]["n"] = len(first_run)
    return out


def summarise_system(rows: list[dict], with_retrieval: bool, cost_usd: float | None,
                     group_keys: tuple[str, ...] = GROUP_KEYS) -> dict:
    ok = [r for r in rows if not r["failed"]]
    if with_retrieval:
        check_retrieval_consistent(ok)
    out_of_scope = [r for r in ok if r["type"] == "out_of_scope"]
    groups = {"total": group_summary(ok, with_retrieval)}
    for key in group_keys:
        values = sorted({str(r[key]).lower() for r in ok})
        groups[key] = {v: group_summary([r for r in ok if str(r[key]).lower() == v], with_retrieval) for v in values}
    return {
        "rows": len(rows), "failed_rows": len(rows) - len(ok), "runs": sorted(by_run(rows)),
        "groups": groups,
        "out_of_scope_dung_rate": spread([mean([1.0 if r["judge_label"] == "dung" else 0.0 for r in rs])
                                          for rs in by_run(out_of_scope).values()]),
        "n_coarse_citations": sum(len(r["coarse_citations"]) for r in ok),
        "n_invalid_citations": sum(len(r["invalid_citations"]) for r in ok),
        "unstable_questions": unstable_questions(ok),
        "tokens": {"input": sum(r["input_tokens"] or 0 for r in ok), "output": sum(r["output_tokens"] or 0 for r in ok)},
        "cost_usd": cost_usd,
        "latency_median_s": round(statistics.median([r["latency_s"] for r in ok if r["latency_s"] is not None]), 3)
        if ok else None,
    }


def lowest(rows: list[dict], n: int = 5) -> list[dict]:
    """Questions with the lowest mean judge score over runs (ties: lower citation recall first)."""
    per_q = defaultdict(list)
    for r in rows:
        if not r["failed"]:
            per_q[r["id"]].append(r)
    ranked = sorted(per_q.items(), key=lambda item: (
        mean([LABEL_SCORE.get(r["judge_label"], 0.0) for r in item[1]]),
        mean([r["citation_recall"] for r in item[1]]) or 0.0, item[0]))
    return [{"id": qid, "type": rs[0]["type"], "judge_score": mean([LABEL_SCORE.get(r["judge_label"], 0.0) for r in rs]),
             "labels": [r["judge_label"] for r in sorted(rs, key=lambda r: r["run"])], "source_ids": rs[0]["source_ids"],
             "retrieved_ids": rs[0]["retrieved_ids"], "answer_run0": rs[0]["answer"]} for qid, rs in ranked[:n]]


def fmt(s: dict) -> str:
    return "–" if s["mean"] is None else f"{s['mean']:.3f} ({s['min']:.3f}–{s['max']:.3f})"


class MissingInput(Exception):
    """A file the summary needs is not there; the message says which one and how to make it."""


def judged_suffix(version: str) -> str:
    return "_judged" if version == "v1" else "_judged_v2"


def read_judged_rows(path: Path, version: str) -> list[dict]:
    if not path.exists():
        hint = ("" if version == "v1" else
                f" Tạo bằng: python eval/judge_answers.py eval/results/{path.name.replace('_judged_v2.csv', '.csv')} --judge-prompt v2")
        raise MissingInput(f"thiếu file {path.name} (prompt {version}).{hint}")
    with path.open(encoding="utf-8") as f:
        rows = [parse_row(r) for r in csv.DictReader(f)]
    wrong = {r.get("judge_prompt") for r in rows if r.get("judge_prompt") and r["judge_prompt"] != version}
    if wrong:
        raise MissingInput(f"{path.name}: cột judge_prompt có {sorted(wrong)}, không phải {version}")
    return rows


def judge_v2_metadata(results_dir: Path, date: str, agreement_path: Path,
                      system_dates: dict[str, str] | None = None, set_suffix: str = "", split: str = "dev") -> dict:
    """Prompt version + hash (identical in every system's judged_v2.json) and the calibration read from the agreement file."""
    hashes = {}
    for system, date in (system_dates or {s: date for s in SYSTEMS}).items():
        meta_path = results_dir / f"{date}_{system}_{split}{set_suffix}{judged_suffix('v2')}.json"
        if not meta_path.exists():
            raise MissingInput(f"thiếu file {meta_path.name} (metadata của lượt chấm v2). Tạo bằng: python eval/judge_answers.py "
                               f"eval/results/{date}_{system}_dev.csv --judge-prompt v2")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("judge_prompt_version") != "v2" or not meta.get("judge_prompt_sha256"):
            raise MissingInput(f"{meta_path.name}: không phải kết quả chấm prompt v2 (thiếu judge_prompt_version/sha256)")
        hashes[system] = meta["judge_prompt_sha256"]
    if len(set(hashes.values())) != 1:
        raise MissingInput(f"hash prompt giám khảo khác nhau giữa các hệ: {hashes}")
    if not agreement_path.exists():
        raise MissingInput(f"thiếu file hiệu chỉnh {agreement_path.name} (python eval/judge_agreement.py ... --label v2)")
    agreement = json.loads(agreement_path.read_text(encoding="utf-8"))
    if agreement.get("judge_prompt_versions") != ["v2"]:
        raise MissingInput(f"{agreement_path.name}: không phải hiệu chỉnh của prompt v2 ({agreement.get('judge_prompt_versions')})")
    overall = agreement["overall"]
    return {
        "judge_prompt_version": "v2", "judge_prompt_sha256": next(iter(hashes.values())),
        "judge_models": agreement.get("judge_models"),
        "calibration": {
            "agreement_file": agreement_path.relative_to(REPO_ROOT).as_posix() if agreement_path.is_relative_to(REPO_ROOT)
            else str(agreement_path),
            "computed_at": agreement.get("computed_at"), "n": overall["n"], "agree": overall["agree"],
            "agreement": round(overall["agreement"], 4), "kappa": round(overall["kappa"], 4),
            "kappa_linear_weighted": round(overall["kappa_linear_weighted"], 4),
            "note": "Chỉnh prompt trên chính 30 mẫu hiệu chỉnh nên số này có phần lạc quan; kiểm thêm khoảng 10 mẫu mới ở T5.",
        },
    }


def citation_validity(rows: list[dict]) -> dict:
    """Citations in the answers by group (src/qa/citations.py): content unit, whole article (coarse), not existing."""
    valid = sum(len(r["cited_ids"]) for r in rows)
    coarse = sum(len(r["coarse_citations"]) for r in rows)
    invalid = sum(len(r["invalid_citations"]) for r in rows)
    total = valid + coarse + invalid
    return {"valid": valid, "coarse": coarse, "invalid": invalid, "total": total,
            "valid_rate": round(valid / total, 4) if total else None,
            "existing_rate": round((valid + coarse) / total, 4) if total else None}


def build_summary(date: str, version: str = "v1", results_dir: Path = RESULTS_DIR,
                  agreement_path: Path = AGREEMENT_V2, system_dates: dict[str, str] | None = None,
                  question_set: str = "v1", split: str = "dev") -> dict:
    """system_dates: system -> date of its result files (v2 only); default: SYSTEMS, all at `date`.
    question_set (v2 judge only): "v2" reads <date>_<system>_dev_qv2* files and adds the group "nhom"
    (v1 = question of the v1 dev set, v2_moi = new in v2)."""
    test = split == "test"
    if test and (version != "v2" or question_set not in rm.TEST_QUESTION_SETS):
        raise MissingInput(f"test chỉ tổng hợp với --judge-prompt v2 và --question-set {sorted(rm.TEST_QUESTION_SETS)}")
    if not test and question_set not in rm.QUESTION_SETS:
        raise MissingInput(f"bộ câu hỏi {question_set!r} chỉ dùng với --split test")
    if question_set != "v1" and version != "v2":
        raise MissingInput("--question-set chỉ dùng với --judge-prompt v2")
    set_suffix = rm.test_set_suffix(question_set) if test else rm.question_set_suffix(question_set)
    group_keys = GROUP_KEYS if question_set == "v1" or test else GROUP_KEYS_V2
    v1_ids = set() if test else {q["id"] for q in rm.load_dev_questions(rm.QUESTION_SETS["v1"])}
    if system_dates and version != "v2":
        raise MissingInput("--system chỉ dùng với --judge-prompt v2 (bản tổng hợp v1 giữ nguyên như T2)")
    if version == "v1":
        summary = {"date": date, "split": "dev", "judge_calibrated": False,
                   "judge_score_mapping": LABEL_SCORE,
                   "note": "Giám khảo CHƯA được hiệu chỉnh; nhãn và điểm chỉ để tham khảo.",
                   "systems": {}, "lowest": {}}
    else:
        meta = judge_v2_metadata(results_dir, date, agreement_path, system_dates, set_suffix, split)
        cal = meta["calibration"]
        summary = {"date": date, "split": split, "judge_calibrated": True, **meta,
                   "judge_score_mapping": LABEL_SCORE,
                   "note": (f"Giám khảo chính thức: GLM-5.3-Flash + prompt v2 (xác nhận 01/11/2026); hiệu chỉnh "
                            f"{cal['agree']}/{cal['n']}, kappa {cal['kappa']}. {cal['note']}"),
                   "systems": {}, "lowest": {}}
    if system_dates:
        summary["system_dates"] = dict(system_dates)
    if question_set != "v1":
        path = rm.TEST_QUESTION_SETS[question_set] if test else rm.QUESTION_SETS[question_set]
        summary["question_set"] = question_set
        summary["questions_file"] = path.relative_to(REPO_ROOT).as_posix()
        if test:
            summary["questions_sha256"] = rm.TEST_SHA256[question_set]
    for system, sys_date in (system_dates or {s: date for s in SYSTEMS}).items():
        stem = results_dir / f"{sys_date}_{system}_{split}{set_suffix}"
        rows = read_judged_rows(Path(f"{stem}{judged_suffix(version)}.csv"), version)
        run_json = Path(f"{stem}.json")
        if not run_json.exists():
            raise MissingInput(f"thiếu file {run_json.name} (kết quả run_eval, dùng cho chi phí)")
        cost = json.loads(run_json.read_text(encoding="utf-8")).get("cost_usd")
        if question_set != "v1" and not test:
            for r in rows:
                r["nhom"] = rm.question_group(r["id"], v1_ids)
        summary["systems"][system] = summarise_system(rows, system in RETRIEVAL_SYSTEMS, cost, group_keys)
        if version == "v2":
            summary["systems"][system]["citation_validity"] = citation_validity([r for r in rows if not r["failed"]])
        summary["lowest"][system] = lowest(rows)
    return summary


def parse_system_dates(values: list[str] | None, date: str) -> dict[str, str] | None:
    """--system NAME=DATE (repeatable) on top of the default SYSTEMS at --date; None when not given."""
    if not values:
        return None
    out = {s: date for s in SYSTEMS}
    for value in values:
        name, sep, sys_date = value.partition("=")
        if not sep or not name or not sys_date:
            raise MissingInput(f"--system {value!r}: cần dạng tên=ngày, ví dụ graphrag=2026-12-01")
        out[name] = sys_date
    return out


def print_comparison(summary: dict) -> None:
    """One line per system: overall, then judge score per type and per origin."""
    print("\nSo sánh các hệ (điểm judge trung bình 3 lượt; trích dẫn hợp lệ = mã đơn vị có thật / mọi trích dẫn):")
    for name, s in summary["systems"].items():
        g = s["groups"]["total"]
        ret = g.get("retrieval")
        cv = s.get("citation_validity") or {}
        ret_txt = f"R@5 {ret['recall@5']} R@10 {ret['recall@10']} MRR {ret['mrr']}" if ret else "R@5 – R@10 – MRR –"
        print(f"  {name:<17} điểm {fmt(g['judge_score'])} | cit R {fmt(g['citation_recall'])} P "
              f"{fmt(g['citation_precision'])} | hợp lệ {cv.get('valid_rate')} (cả điều {cv.get('coarse')}, không có "
              f"{cv.get('invalid')}) | {ret_txt} | ${s['cost_usd']}")
    for key in [k for k in ("type", "origin", "nhom") if k in next(iter(summary["systems"].values()))["groups"]]:
        values = sorted({v for s in summary["systems"].values() for v in s["groups"][key]})
        for v in values:
            cells = [f"{name} {s['groups'][key][v]['judge_score']['mean']}" for name, s in summary["systems"].items()
                     if v in s["groups"][key]]
            print(f"  {key}={v:<13} " + " | ".join(cells))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Summarise judged dev results.")
    parser.add_argument("--date", default="2026-10-27")
    parser.add_argument("--judge-prompt", choices=("v1", "v2"), default="v1")
    parser.add_argument("--agreement", type=Path, default=AGREEMENT_V2,
                        help="judge_agreement.py result for prompt v2 (only used with --judge-prompt v2)")
    parser.add_argument("--question-set", choices=sorted(rm.QUESTION_SETS) + sorted(rm.TEST_QUESTION_SETS),
                        default="v1", help="v2 judge only: read <date>_<system>_dev_qv2* and add the group nhom "
                                           "(v1 / v2_moi); with --split test: v2.1")
    parser.add_argument("--split", choices=("dev", "test"), default="dev",
                        help="test (T9): read <date>_<system>_test_qv2_1_judged_v2.csv")
    parser.add_argument("--system", action="append", metavar="NAME=DATE",
                        help="v2 only: add or move a system, e.g. graphrag=2026-12-01 (repeatable); the summary is "
                             "written under the latest date")
    args = parser.parse_args(argv)

    try:
        system_dates = parse_system_dates(args.system, args.date)
        summary = build_summary(args.date, args.judge_prompt, RESULTS_DIR, args.agreement, system_dates,
                                args.question_set, args.split)
    except MissingInput as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 2

    out_date = max(system_dates.values()) if system_dates else args.date
    if args.split == "test":
        out = RESULTS_DIR / f"{out_date}_summary_test{rm.test_set_suffix(args.question_set)}_judge_v2.json"
    else:
        set_suffix = rm.question_set_suffix(args.question_set)
        out = RESULTS_DIR / (f"{out_date}_summary_dev.json" if args.judge_prompt == "v1"
                             else f"{out_date}_summary_dev{set_suffix}_judge_v2.json")
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.judge_prompt == "v2":
        print(f"Giám khảo: prompt v2, sha256 {summary['judge_prompt_sha256'][:12]}…, hiệu chỉnh "
              f"{summary['calibration']['agree']}/{summary['calibration']['n']} "
              f"({summary['calibration']['agreement']:.3f}), kappa {summary['calibration']['kappa']} "
              f"[{summary['calibration']['agreement_file']}]")
    for system, s in summary["systems"].items():
        print(f"== {system} | dòng {s['rows']} (lỗi {s['failed_rows']}) | lượt {s['runs']} | token {s['tokens']} | "
              f"chi phí ${s['cost_usd']} | latency trung vị {s['latency_median_s']} s")
        for name, g in [("tổng", s["groups"]["total"])] + [(f"{k}={v}", g) for k in GROUP_KEYS_V2 if k in s["groups"]
                                                           for v, g in s["groups"][k].items()]:
            ret = g.get("retrieval")
            ret_txt = f" | R@5 {ret['recall@5']} R@10 {ret['recall@10']} MRR {ret['mrr']}" if ret else ""
            labels = " / ".join(f"{g['labels'][lb]['mean']}" for lb in LABELS)
            print(f"   {name:<24} n={g['n_questions']:>2} | điểm judge {fmt(g['judge_score'])} | nhãn d/mp/s {labels} | "
                  f"cit R {fmt(g['citation_recall'])} P {fmt(g['citation_precision'])}{ret_txt}")
        print(f"   out_of_scope: tỷ lệ 'dung' {fmt(s['out_of_scope_dung_rate'])} | coarse {s['n_coarse_citations']} | "
              f"invalid {s['n_invalid_citations']} | câu đổi nhãn giữa các lượt {len(s['unstable_questions'])}: "
              f"{s['unstable_questions']}")
    if args.judge_prompt == "v2":
        print_comparison(summary)
    print(f"\nĐã ghi {out.relative_to(REPO_ROOT).as_posix() if out.is_relative_to(REPO_ROOT) else out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
