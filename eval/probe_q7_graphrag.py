"""Test question 7 (schema 2.4) through the graphrag system: does the answer give the threshold and the delegation?

Run from the repo root, with Neo4j up and CUDA available:
    python eval/probe_q7_graphrag.py [--runs 3] [--overwrite]

Two probes (eval/graph_retrieval_dev.py PROBES): tc 50 / TBC 1,35 (the text of dev-s08, so its answer calls share
the LLM cache with the dev run) and tc 130 / TBC 1,75 (not in dev). Checks per answer: the threshold of the year
(1,40 for year 2, 1,80 for year 4 and later) and the delegation to "thủ trưởng đơn vị đào tạo"; the context must
hold d17.k2 and d44.k1. Writes eval/results/<date>_graphrag_probe_q7.json.
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO_ROOT / ".env")

import argparse  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
from datetime import datetime  # noqa: E402

from eval.graph_retrieval_dev import PROBE_UNITS, PROBES  # noqa: E402
from eval.run_eval import VN_TZ, git_commit  # noqa: E402
from src.qa import systems  # noqa: E402

RESULTS_DIR = REPO_ROOT / "eval" / "results"
THRESHOLD = {"probe-q7-tc50": "1,40", "probe-q7-tc130": "1,80"}
DELEGATE = re.compile(r"thủ\s+trưởng\s+(?:các\s+)?đơn\s+vị\s+đào\s+tạo", re.IGNORECASE)


def has_threshold(answer: str, value: str) -> bool:
    """1,40 also matches 1.40 / 1,4 / 1.4 (a trailing zero may be dropped)."""
    whole, frac = value.split(",")
    pattern = rf"(?<![\d,.]){whole}[,.]{frac.rstrip('0') or '0'}0?(?!\d)"
    return re.search(pattern, answer) is not None


def check(probe_id: str, answer: str, units: list[str]) -> dict:
    return {"threshold": has_threshold(answer, THRESHOLD[probe_id]), "delegation": bool(DELEGATE.search(answer)),
            "context_has_units": all(u in units for u in PROBE_UNITS)}


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    now = datetime.now(VN_TZ)
    out_path = RESULTS_DIR / f"{now:%Y-%m-%d}_graphrag_probe_q7.json"
    if out_path.exists() and not args.overwrite:
        print(f"{out_path.name} đã có; thêm --overwrite để ghi đè", file=sys.stderr)
        return 1

    from src.kg.load_neo4j import neo4j_driver
    from src.retrieval.dense import DenseIndex
    from src.retrieval.graph import GraphRetriever

    index = DenseIndex.from_config()
    results = []
    with neo4j_driver() as driver, driver.session() as session:
        retriever = GraphRetriever(index, session)
        for p in PROBES:
            retrieval = retriever.retrieve(p["question"])
            for run in range(args.runs):
                answer, units, _ = systems.graphrag(p["question"], retriever, run=run, retrieval=retrieval)
                checks = check(p["id"], answer.text, units)
                results.append({"id": p["id"], "question": p["question"], "run": run, "units": units,
                                "answer": answer.text, "from_cache": answer.from_cache,
                                "input_tokens": answer.input_tokens, "output_tokens": answer.output_tokens,
                                "checks": checks, "ok": all(checks.values())})
                print(f"{'ĐẠT' if results[-1]['ok'] else 'KHÔNG ĐẠT'}  {p['id']} run {run}: {checks}"
                      f"{' (cache)' if answer.from_cache else ''}")
    out_path.write_text(json.dumps({"run_at": now.isoformat(timespec="seconds"), "git_commit": git_commit(),
                                    "graph": retriever.metadata(), "results": results}, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print(f"Đã ghi {out_path.relative_to(REPO_ROOT)}")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
