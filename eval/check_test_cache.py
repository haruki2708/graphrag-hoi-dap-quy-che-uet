"""T9 cache check (docs/weekly/w9.md section 3): every answer row of the test run that was served from the answer
cache must be explained by an earlier system (in run order) of the same test run with the same context list for
the same question and run. llm_only and rag_baseline must have no cached row.

Added after the code freeze as an extra check; it only reads result files and changes no answer.
Reads only the columns id, run, retrieved_ids, from_cache, called_at, error of each
<date>_<system>_test_qv2_1.csv (no answer text).

Context list per system (as built in src/qa/systems.py): rag_baseline = first 5 retrieved ids, rag_baseline_k12 =
first 12, graph systems = the whole final list, llm_only = no context.

  python eval/check_test_cache.py --date 2026-12-01
Exit code 0 when no cached row is unexplained, 1 otherwise.
"""

import argparse
import csv
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_ROOT / "eval" / "results"
RUN_ORDER = ("llm_only", "rag_baseline", "rag_baseline_k12", "graphrag", "graphrag_t2c", "graphrag_c12",
             "graphrag_fill")
NO_CACHE_ALLOWED = ("llm_only", "rag_baseline")
CONTEXT = {"llm_only": lambda ids: ("<no context>",), "rag_baseline": lambda ids: tuple(ids[:5]),
           "rag_baseline_k12": lambda ids: tuple(ids[:12])}  # other systems: the whole list (tuple)
COLUMNS = ("id", "run", "retrieved_ids", "from_cache", "called_at", "error")


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [{k: r[k] for k in COLUMNS} for r in csv.DictReader(f)]


def check(rows_by_system: dict[str, list[dict]]) -> dict[str, dict]:
    """Per system (in RUN_ORDER): cached rows, which earlier system explains them, how many share the original
    called_at, and the unexplained (id#run) rows."""
    seen: dict[tuple, tuple[str, str]] = {}  # (id, run, context) -> (first system, called_at)
    report = {}
    for system in RUN_ORDER:
        context_of = CONTEXT.get(system, tuple)
        cached, explained, same_call, unexplained = 0, {}, 0, []
        for r in rows_by_system[system]:
            key = (r["id"], r["run"], context_of(r["retrieved_ids"].split()))
            if r["from_cache"] == "True":
                cached += 1
                if system in NO_CACHE_ALLOWED or key not in seen:
                    unexplained.append(f"{r['id']}#run{r['run']}")
                else:
                    source, called_at = seen[key]
                    explained[source] = explained.get(source, 0) + 1
                    same_call += called_at == r["called_at"]
            if not r["error"] and key not in seen:
                seen[key] = (system, r["called_at"])
        report[system] = {"rows": len(rows_by_system[system]), "cached": cached, "explained_by": explained,
                          "same_called_at": same_call, "unexplained": unexplained}
    return report


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Check that cached answers of the T9 test run are explained.")
    parser.add_argument("--date", required=True, help="date of the test result files, e.g. 2026-12-01")
    args = parser.parse_args(argv)
    rows = {s: read_rows(RESULTS_DIR / f"{args.date}_{s}_test_qv2_1.csv") for s in RUN_ORDER}
    report = check(rows)
    total = 0
    for system, r in report.items():
        total += len(r["unexplained"])
        print(f"{system}: {r['rows']} dòng | từ cache {r['cached']} | trùng ngữ cảnh hệ trước: {r['explained_by']} | "
              f"cùng called_at với dòng gốc: {r['same_called_at']}/{r['cached']} | không giải thích được: "
              f"{len(r['unexplained'])} {r['unexplained']}")
    print(f"TỔNG: {total} dòng không giải thích được")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
