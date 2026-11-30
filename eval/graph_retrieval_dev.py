"""Graph retrieval on the dev split, without the LLM (T5 PR 1 "Xong khi").

Run from the repo root, with Neo4j up and CUDA available:
    python eval/graph_retrieval_dev.py [--overwrite]

For every dev question: DenseIndex top-k_entry -> graph expansion (src/retrieval/graph.py) -> final list (<= 12
units). Recall@5, Recall@10, MRR (eval/retrieval_metrics.py) are computed on that final list and on rag_baseline's
top-10 from the same DenseIndex, overall and per origin / type. The rag_baseline list is also checked against the
2026-10-27 result file. Two probes for test question 7 (schema 2.4: tc 50 / TBC 1,35 and tc 130 / TBC 1,75) check
that the final list holds d17.k2 and d44.k1 and that d44.k1.g1's consequence and delegation were inherited.
Writes eval/results/<date>_graph_retrieval_dev.json (metadata, metrics, per question: final list, ranking and the
Cypher calls), _trace.json (per question: triples walked and node names) and .csv (one row per question).
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO_ROOT / ".env")  # HF_HOME before any HuggingFace import

import argparse  # noqa: E402
import csv  # noqa: E402
import json  # noqa: E402
import subprocess  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402
from importlib.metadata import version  # noqa: E402

from eval import retrieval_metrics as rm  # noqa: E402
from src.qa.systems import RETRIEVE_FOR_METRICS  # noqa: E402
from src.retrieval.graph import GraphConfig, GraphRetriever  # noqa: E402

RESULTS_DIR = REPO_ROOT / "eval" / "results"
BASELINE_CSV = RESULTS_DIR / "2026-10-27_rag_baseline_dev.csv"
VN_TZ = timezone(timedelta(hours=7))
G1 = "sem.NhomDieuKien.qc3626.d44.k1.g1"
PROBES = [
    {"id": "probe-q7-tc50", "question": "SV CLC tích lũy 50 tín chỉ, TBC tích lũy 1,35 thì có bị cảnh báo học vụ không?"},
    {"id": "probe-q7-tc130",
     "question": "SV CLC tích lũy 130 tín chỉ, TBC tích lũy 1,75 thì có bị cảnh báo học vụ không?"},
]
PROBE_UNITS = ("qc3626.d17.k2", "qc3626.d44.k1")
CSV_FIELDS = ["id", "origin", "type", "delegated", "source_ids", "graph_ids", "graph_origin", "recall@5", "recall@10",
              "mrr", "baseline_ids", "baseline_recall@5", "baseline_recall@10", "baseline_mrr", "n_units", "n_chars",
              "n_start_nodes", "n_triples", "n_candidate_units", "n_cypher_calls"]


def git_state() -> tuple[str, list[str]]:
    """(HEAD hash, "-dirty" appended when tracked files differ; the list of those files)."""
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "diff", "--name-only", "--ignore-cr-at-eol", "HEAD"], cwd=REPO_ROOT,
                           capture_output=True, text=True).stdout.split()
    return head + ("-dirty" if dirty else ""), dirty


def baseline_file_lists() -> dict[str, list[str]]:
    with BASELINE_CSV.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out: dict[str, list[str]] = {}
    for r in rows:  # three runs per question, same retrieval
        out.setdefault(r["id"], r["retrieved_ids"].split())
    return out


def probe(retriever: GraphRetriever, p: dict) -> dict:
    result = retriever.retrieve(p["question"])
    units = result.units
    inherited = sorted({(t["type"], t["to"]) for t in result.expansion.triples
                        if t["via"] == "inherited" and t["from"] == G1})
    ranks = {u: (units.index(u) + 1 if u in units else None) for u in PROBE_UNITS}
    ok = all(ranks.values()) and any(t == "DAN_DEN" for t, _ in inherited) and \
        any(t == "GIAO_QUY_DINH" for t, _ in inherited)
    return {**p, "ok": ok, "ranks": ranks, "inherited_from_g1": inherited, "units": units,
            "origin": [r["origin"] for r in result.ranked]}


def print_table(graph: dict, base: dict) -> None:
    def line(name: str, g: dict, b: dict) -> None:
        print(f"  {name:<22} n={g['n']:>2} | graph R@5 {g['recall@5']:.3f} R@10 {g['recall@10']:.3f} "
              f"MRR {g['mrr']:.3f} | rag_baseline R@5 {b['recall@5']:.3f} R@10 {b['recall@10']:.3f} "
              f"MRR {b['mrr']:.3f}")
    line("tổng", graph["total"], base["total"])
    for key in ("origin", "type"):
        for value, g in graph[key].items():
            if g["n"]:  # out_of_scope has no source_ids
                line(f"{key}={value}", g, base[key][value])


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)

    now = datetime.now(VN_TZ)
    stem = RESULTS_DIR / f"{now:%Y-%m-%d}_graph_retrieval_dev"
    if not args.overwrite and stem.with_suffix(".json").exists():
        print(f"{stem}.json đã có; thêm --overwrite để ghi đè", file=sys.stderr)
        return 1

    from src.kg.load_neo4j import neo4j_driver
    from src.retrieval.dense import DenseIndex

    questions = rm.load_dev_questions()
    index = DenseIndex.from_config()
    cfg = GraphConfig.from_config()
    file_lists = baseline_file_lists()

    rows, graph_scores, base_scores, records, errors = [], [], [], {}, []
    with neo4j_driver() as driver, driver.session() as session:
        retriever = GraphRetriever(index, session, cfg)
        for q in questions:
            try:
                result = retriever.retrieve(q["question"])
            except Exception as e:  # report every failing question, then fail the run
                errors.append({"id": q["id"], "error": repr(e)})
                continue
            baseline = [u for u, _ in index.search(q["question"], RETRIEVE_FOR_METRICS)]
            g = {**rm.score_question(q, result.units), "question_id": q["id"]}
            b = {**rm.score_question(q, baseline), "question_id": q["id"]}
            for key in rm.GROUP_KEYS:
                g[key] = b[key] = q[key]
            graph_scores.append(g)
            base_scores.append(b)
            rec = result.record()
            records[q["id"]] = {**rec, "baseline_ids": baseline,
                                "baseline_matches_2026_10_27": baseline == file_lists.get(q["id"])}
            rows.append({
                "id": q["id"], "origin": q["origin"], "type": q["type"], "delegated": q["delegated"],
                "source_ids": " ".join(q["source_ids"]), "graph_ids": " ".join(result.units),
                "graph_origin": " ".join(r["origin"] for r in result.ranked),
                "recall@5": g["recall@5"], "recall@10": g["recall@10"], "mrr": g["rr"],
                "baseline_ids": " ".join(baseline), "baseline_recall@5": b["recall@5"],
                "baseline_recall@10": b["recall@10"], "baseline_mrr": b["rr"],
                "n_units": len(result.units), "n_chars": sum(retriever.lengths[u] for u in result.units),
                "n_start_nodes": len(rec["start_nodes"]), "n_triples": len(rec["triples"]),
                "n_candidate_units": rec["n_candidate_units"], "n_cypher_calls": len(rec["cypher"]),
            })
        probes = [probe(retriever, p) for p in PROBES]

    graph_metrics, base_metrics = rm.breakdown(graph_scores), rm.breakdown(base_scores)
    same_as_file = sum(r["baseline_matches_2026_10_27"] for r in records.values())
    print(f"Câu dev: {len(questions)}, truy xuất xong {len(rows)}, lỗi {len(errors)}")
    print(f"Danh sách rag_baseline tính lại trùng file 2026-10-27: {same_as_file}/{len(records)}")
    print("Recall/MRR trên danh sách cuối của graph (<= 12 đơn vị) và top-10 của rag_baseline:")
    print_table(graph_metrics, base_metrics)
    print("So hạng của đơn vị đúng đầu tiên (graph vs rag_baseline):", rm.compare_ranks(graph_scores, base_scores))
    n_units = sorted(r["n_units"] for r in rows)
    n_chars = sorted(r["n_chars"] for r in rows)
    print(f"Số đơn vị/câu: trung vị {n_units[len(n_units) // 2]}, min {n_units[0]}, max {n_units[-1]}; "
          f"ký tự: trung vị {n_chars[len(n_chars) // 2]}, max {n_chars[-1]}")
    for p in probes:
        print(f"{'ĐẠT' if p['ok'] else 'KHÔNG ĐẠT'}  {p['id']}: hạng {p['ranks']} trong danh sách cuối "
              f"({len(p['units'])} đơn vị); kế thừa từ d44.k1.g1: {p['inherited_from_g1']}")
    for e in errors:
        print(f"LỖI {e['id']}: {e['error']}")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    commit, dirty_files = git_state()
    # The triples and node names (about 80 % of the size) go to a separate, compact trace file
    trace = {qid: {"triples": rec.pop("triples"), "names": rec.pop("names")} for qid, rec in records.items()}
    for qid, rec in records.items():
        rec["n_triples"] = len(trace[qid]["triples"])
    meta = {
        "run_at": now.isoformat(timespec="seconds"), "git_commit": commit, "git_dirty_files": dirty_files,
        "split": "dev", "trace_file": stem.with_name(stem.name + "_trace.json").name,
        "questions": str(rm.DEV_PATH.relative_to(REPO_ROOT)), "n_questions": len(questions),
        "retriever": retriever.metadata(), "dense": index.metadata(),
        "baseline_reference": str(BASELINE_CSV.relative_to(REPO_ROOT)), "baseline_same_as_file": same_as_file,
        "library_versions": {p: version(p) for p in ("neo4j", "sentence-transformers", "torch", "numpy")},
        "note": "Recall/MRR on the final graph list (<= max_units, top-10 used for Recall@10/MRR) and on "
                "rag_baseline's top-10 from the same DenseIndex; no LLM call.",
    }
    out = {"metadata": meta, "metrics": {"graph": graph_metrics, "rag_baseline": base_metrics,
                                         "rank_comparison": rm.compare_ranks(graph_scores, base_scores)},
           "probes": probes, "errors": errors, "questions": records}
    stem.with_suffix(".json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    stem.with_name(stem.name + "_trace.json").write_text(
        json.dumps({"git_commit": commit, "questions": trace}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    with stem.with_suffix(".csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Đã ghi {stem.with_suffix('.json').relative_to(REPO_ROOT)}, .csv và _trace.json "
          f"(commit {commit}{'; file bẩn: ' + ', '.join(dirty_files) if dirty_files else ''})")
    return 0 if not errors and all(p["ok"] for p in probes) else 1


if __name__ == "__main__":
    sys.exit(main())
