"""Checks for the T8 demo (docs/weekly/w8.md). Dev v2 only; no test file is read.

    python scripts/check_demo.py frozen   # (i)  GPU retrieval after the dense.py change == dev v2 result files
    python scripts/check_demo.py demo     # (ii) service.ask on 5 dev questions == result files (context + run-0 answer)
    python scripts/check_demo.py cpu      # (iii) CPU mode on the same 5 questions with graphrag: lists vs GPU, timing

(i) needs Neo4j and CUDA, no LLM call. (ii) calls the answer role through the LLM cache: an answer that is not cached
costs money, so the cost of new calls is printed. (iii) builds the CPU index (encodes the 192 units the first time).
"""

import argparse
import csv
import dataclasses
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO_ROOT / ".env")

RESULTS = REPO_ROOT / "eval" / "results"
DATE = "2026-12-01"
# (question, system): test question 7 (dev-s08), dev-g022 with graphrag_fill, dev-g019 with graphrag_t2c, two more
DEMO_CASES = [("dev-s08", "graphrag"), ("dev-g022", "graphrag_fill"), ("dev-g019", "graphrag_t2c"),
              ("dev-g004", "rag_baseline_k12"), ("dev-m025", "graphrag_c12")]


def dev_questions() -> dict[str, dict]:
    from eval import retrieval_metrics as rm

    return {q["id"]: q for q in rm.load_dev_questions(rm.QUESTION_SETS["v2"])}


def trace(system: str) -> dict:
    return json.loads((RESULTS / f"{DATE}_{system}_dev_qv2.json").read_text(encoding="utf-8"))["graph_per_question"]


def run0(system: str) -> dict[str, dict]:
    with (RESULTS / f"{DATE}_{system}_dev_qv2.csv").open(encoding="utf-8") as f:
        return {r["id"]: r for r in csv.DictReader(f) if r["run"] == "0"}


def frozen() -> int:
    from src.kg.load_neo4j import neo4j_driver
    from src.qa import systems
    from src.retrieval.dense import DenseIndex
    from src.retrieval.graph import GraphConfig, GraphRetriever

    qs = dev_questions()
    index = DenseIndex.from_config()  # default device: cuda
    driver = neo4j_driver()
    session = driver.session()
    base = GraphConfig.from_config()
    ok = True
    ref_graphrag = trace("graphrag")
    entry_same = sum([u for u, _ in index.search(q["question"], 5)] ==
                     [e["unit"] for e in ref_graphrag[qid]["entry"]] for qid, q in qs.items())
    print(f"đơn vị vào (top-5) trùng graphrag_dev_qv2.json: {entry_same}/{len(qs)}")
    ok &= entry_same == len(qs)
    for system in ("graphrag", "graphrag_fill"):
        cfg = dataclasses.replace(base, **systems.SYSTEM_OVERRIDES.get(system, {}))
        retriever, ref = GraphRetriever(index, session, cfg), trace(system)
        same = sum(retriever.retrieve(q["question"]).units == ref[qid]["units"] for qid, q in qs.items())
        print(f"danh sách cuối {system} trùng file kết quả: {same}/{len(qs)}")
        ok &= same == len(qs)
    session.close()
    driver.close()
    print(f"khóa cache GPU: {index.cache_key} (từ cache: {index.from_cache})")
    print("ĐẠT" if ok else "KHÔNG ĐẠT")
    return 0 if ok else 1


def expected_context(system: str, qid: str) -> list[str]:
    row = run0(system)[qid]
    retrieved = row["retrieved_ids"].split()
    if system == "rag_baseline":
        return retrieved[:5]
    if system == "rag_baseline_k12":
        return retrieved[:12]
    return retrieved


def demo() -> int:
    from src.app import service

    qs = dev_questions()
    res = service.build_resources("cuda")
    ok, paid = True, 0.0
    print("| Câu | Hệ | Ngữ cảnh trùng | Câu trả lời trùng lượt 0 | Từ cache | Chi phí mới |")
    print("|---|---|---|---|---|---|")
    try:
        for qid, system in DEMO_CASES:
            view = service.ask(res, qs[qid]["question"], system)
            ctx_same = [c.unit_id for c in view.context] == expected_context(system, qid)
            ans_same = view.answer == run0(system)[qid]["answer"]
            ok &= ctx_same and ans_same
            paid += view.cost_paid_usd
            print(f"| {qid} | {system} | {'khớp' if ctx_same else 'KHÔNG'} | {'khớp' if ans_same else 'KHÔNG'} | "
                  f"{'có' if view.from_cache else 'không'} | ${view.cost_paid_usd:.4f} |")
    finally:
        res.close()
    print(f"Tổng chi phí lời gọi mới: ${paid:.4f}")
    print("ĐẠT" if ok else "KHÔNG ĐẠT")
    return 0 if ok else 1


def cpu() -> int:
    from src.kg.load_neo4j import neo4j_driver
    from src.retrieval.dense import DenseIndex
    from src.retrieval.graph import GraphConfig, GraphRetriever

    qs = dev_questions()
    t0 = time.perf_counter()
    index = DenseIndex.from_config(device="cpu")
    load_s = time.perf_counter() - t0
    print(f"CPU: nạp index {load_s:.1f} s (mã hóa 192 đơn vị: {index.encode_seconds:.1f} s; từ cache: "
          f"{index.from_cache}); khóa cache {index.cache_key}")
    driver = neo4j_driver()
    session = driver.session()
    retriever = GraphRetriever(index, session, GraphConfig.from_config())
    ref = trace("graphrag")
    differ = []
    for qid, _ in DEMO_CASES:
        t1 = time.perf_counter()
        units = retriever.retrieve(qs[qid]["question"]).units
        dt = time.perf_counter() - t1
        same = units == ref[qid]["units"]
        if not same:
            differ.append(qid)
        print(f"  {qid}: truy vấn graphrag {dt:.2f} s; danh sách {'trùng' if same else 'KHÁC'} GPU"
              + ("" if same else f" (GPU {[u[7:] for u in ref[qid]['units']]} / CPU {[u[7:] for u in units]})"))
    session.close()
    driver.close()
    print(f"Số câu có danh sách khác GPU: {len(differ)}/{len(DEMO_CASES)} {differ}")
    return 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("part", choices=("frozen", "demo", "cpu"))
    args = parser.parse_args()
    return {"frozen": frozen, "demo": demo, "cpu": cpu}[args.part]()


if __name__ == "__main__":
    sys.exit(main())
