"""Vector ranks of the source units that the graph (or Text2Cypher) put into the context, on dev v2 (w7 section 6).

    python eval/graph_source_ranks.py [--date 2026-12-01]

For graphrag and graphrag_t2c, every unit of the final context list with origin "graph" or "cypher" that is one of
the question's source_ids is looked up in the dense ranking of the question (DenseIndex, the frozen [dense] config,
local bge-m3; no LLM call). Prints the rank distribution and the sources beyond the top 12 (the rag_baseline_k12
context). Reads the run_eval traces only.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from eval import retrieval_metrics as rm  # noqa: E402

RESULTS_DIR = REPO_ROOT / "eval" / "results"
SYSTEMS = ("graphrag", "graphrag_t2c")
K12 = 12


def added_sources(question: dict, ranked: list[dict]) -> list[tuple[str, str]]:
    """(unit, origin) of the source units the graph or Text2Cypher added to the context."""
    return [(r["unit"], r["origin"]) for r in ranked
            if r["origin"] in ("graph", "cypher") and r["unit"] in question["source_ids"]]


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", default="2026-12-01")
    args = parser.parse_args(argv)

    from src.retrieval.dense import DenseIndex

    index = DenseIndex.from_config()
    questions = rm.load_dev_questions(rm.QUESTION_SETS["v2"])
    orders = {q["id"]: [u for u, _ in index.search(q["question"], len(index.unit_ids))] for q in questions}
    for system in SYSTEMS:
        traces = json.loads((RESULTS_DIR / f"{args.date}_{system}_dev_qv2.json").read_text(encoding="utf-8"))
        found = []
        for q in questions:
            trace = traces["graph_per_question"][q["id"]]
            ranked = ((trace.get("t2c") or {}).get("ranked") if system == "graphrag_t2c" else None) or trace["ranked"]
            for unit, origin in added_sources(q, ranked):
                found.append((q["id"], unit.removeprefix("qc3626."), origin, orders[q["id"]].index(unit) + 1))
        ranks = sorted(Counter(r for *_, r in found).items())
        print(f"{system}: {len(found)} nguồn do đồ thị/Text2Cypher đưa vào; hạng vector (hạng: số lần) {ranks}")
        print(f"  ngoài top-{K12} vector: {[f for f in found if f[3] > K12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
