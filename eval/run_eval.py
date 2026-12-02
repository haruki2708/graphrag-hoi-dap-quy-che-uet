"""Run an answer system on the dev split and score retrieval and citations.

Run from the repo root:
    python eval/run_eval.py --system llm_only --ids dev-m001 dev-m002 --effort low
    python eval/run_eval.py --system rag_baseline --limit 5 --runs 1
    python eval/run_eval.py --system graphrag --runs 3 --estimate    # count prompt tokens, no answer call

Systems: llm_only, rag_baseline, rag_baseline_k12 (12 units), graphrag (src/retrieval/graph.py; needs Neo4j). For
graphrag the .json also holds the graph config, the Cypher templates and, per question, the final unit list, the
ranking and the Cypher calls. Every unit id put into a context must be one of the 192 content units (checked).
--estimate counts the input tokens of every prompt with the Anthropic count_tokens endpoint (free, no answer call,
nothing written) and estimates output tokens from the 2026-10-27 rag_baseline run.

Dev by default. --split test (T9, PLAN 5b exception) runs the one locked test set: --question-set v2.1 only
(data/eval/questions_v2_1_test.jsonl, sha256 checked, every record split == "test"), the whole set (no --ids /
--limit), and once per system: a test result file of the system on any date is refused even with --overwrite.
--retry-errors <csv> reruns only the rows of that test file whose answer call failed (HTTP / timeout) and logs it.
Test results: eval/results/<date>_<system>_test_qv2_1.csv/.json; no dev file is read on that path (the graph
reference check is dev only). Writes eval/results/<date>_<system>_dev.csv
(PLAN section 6; "_<effort>" is added only when --effort differs from the answer role's default) and a
.json with metadata (commit, configs, system prompt hash and text, library versions, tokens, cost).
Existing result files are never overwritten unless --overwrite is given.
cost_usd is computed from every row's tokens (cached rows keep the tokens of the call that produced them),
so a rerun served from cache reports the same cost; cost_usd_this_invocation counts only new calls.
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO_ROOT / ".env")  # HF_HOME before any HuggingFace import

import argparse  # noqa: E402
import dataclasses  # noqa: E402
import hashlib  # noqa: E402
import csv  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import tomllib  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402
from importlib.metadata import version  # noqa: E402

from eval import retrieval_metrics as rm  # noqa: E402
from src.llm import LLMError  # noqa: E402
from src.qa import citations as cit  # noqa: E402
from src.qa import systems  # noqa: E402
from src.qa.answer import SYSTEM_PROMPT, prompt_sha256  # noqa: E402

UNITS_PATH = REPO_ROOT / "data" / "processed" / "qc3626_content_units.jsonl"
LLM_CONFIG = REPO_ROOT / "configs" / "llm.toml"
RETRIEVAL_CONFIG = REPO_ROOT / "configs" / "retrieval.toml"
RESULTS_DIR = REPO_ROOT / "eval" / "results"
SYSTEMS = ("llm_only", "rag_baseline", "rag_baseline_k12", "graphrag", "graphrag_t2c", "graphrag_c12", "graphrag_fill")
RETRIEVAL_SYSTEMS = ("rag_baseline", "rag_baseline_k12", "graphrag", "graphrag_t2c", "graphrag_c12", "graphrag_fill")
GRAPH_SYSTEMS = ("graphrag", "graphrag_t2c", "graphrag_c12", "graphrag_fill")
OUTPUT_REFERENCE = RESULTS_DIR / "2026-10-27_rag_baseline_dev.csv"  # output tokens per call for --estimate
VN_TZ = timezone(timedelta(hours=7))

CSV_FIELDS = ["id", "origin", "type", "delegated", "source_ids", "retrieved_ids", "recall@5", "recall@10", "mrr",
              "answer", "cited_ids", "coarse_citations", "invalid_citations", "citation_recall", "citation_precision",
              "finish_reason",
              "truncated", "input_tokens", "output_tokens", "latency_s", "from_cache", "run", "effort",
              "model_served", "called_at", "error"]


def load_unit_ids() -> tuple[set[str], set[str]]:
    """(ids of the 192 content units, ids of all 51 articles)."""
    with UNITS_PATH.open(encoding="utf-8") as f:
        units = [json.loads(line) for line in f if line.strip()]
    return {u["id"] for u in units}, {u["dieu_id"] for u in units}


def select(questions: list[dict], ids: list[str] | None, limit: int | None) -> list[dict]:
    if ids:
        by_id = {q["id"]: q for q in questions}
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise ValueError(f"ids not in dev: {missing}")
        return [by_id[i] for i in ids]
    return questions[:limit] if limit else questions


def citation_scores(cited: list[str], sources: list[str]) -> tuple[float | None, float | None]:
    """(recall over source_ids, precision over cited ids); None when undefined (no sources / no citations)."""
    if not sources:
        return None, None
    hit = len(set(cited) & set(sources))
    recall = hit / len(set(sources))
    precision = hit / len(set(cited)) if cited else None
    return recall, precision


class CostCapExceeded(Exception):
    """Cumulative cost of new answer calls passed --max-cost."""


def evaluate(system: str, questions: list[dict], runs: int, effort: str | None, unit_ids: set[str],
             article_ids: set[str], complete_fn=None, index=None, pricing: dict | None = None,
             max_cost: float | None = None, retriever=None, graph_records: dict | None = None,
             t2c=None, split: str = "dev", only: set[tuple[str, int]] | None = None) -> list[dict]:
    """One row per question x run. complete_fn/index/retriever can be injected for tests.
    graphrag: retrieval runs once per question (it does not depend on the run); its trace goes into graph_records
    (question id -> GraphRetrieval.record() without the triples and node names) when a dict is given.
    graphrag_t2c: also the Text2Cypher step (t2c, a Text2CypherRoute) once per question; its record goes into
    graph_records[question id]["t2c"].

    A call that still fails after the LLM layer's retries gives a row with "error" set; the loop goes on.
    split: every question must have this split ("dev" unless the test path, T9). only: (id, run) pairs to answer
    (--retry-errors); other runs are skipped and a question with no listed run is not retrieved.
    With pricing and max_cost, raises CostCapExceeded once the new calls' cost passes max_cost.
    """
    kwargs = {"complete_fn": complete_fn} if complete_fn else {}
    rows, spent = [], 0.0
    for q in questions:
        if q.get("split") != split:
            raise ValueError(f"{q['id']}: only {split} questions may be evaluated here")
        if only is not None and not any((q["id"], run) in only for run in range(runs)):
            continue
        retrieval = retriever.retrieve(q["question"]) if system in GRAPH_SYSTEMS else None
        t2c_result = t2c.run(q["question"], retrieval) if system == "graphrag_t2c" else None
        if retrieval is not None and graph_records is not None:
            record = retrieval.record()
            record["n_triples"] = len(record.pop("triples"))
            record.pop("names")
            if t2c_result is not None:
                record["t2c"] = t2c_result.record()
            graph_records[q["id"]] = record
        for run in range(runs):
            if only is not None and (q["id"], run) not in only:
                continue
            try:
                if system == "llm_only":
                    result, retrieved = systems.llm_only(q["question"], run=run, effort=effort, **kwargs)
                elif system == "rag_baseline":
                    result, retrieved = systems.rag_baseline(q["question"], index, run=run, effort=effort, **kwargs)
                elif system == "rag_baseline_k12":
                    result, retrieved = systems.rag_baseline_k12(q["question"], index, run=run, effort=effort, **kwargs)
                elif system in ("graphrag", "graphrag_c12", "graphrag_fill"):  # same call; the variants differ in retriever config
                    result, retrieved, _ = systems.graphrag(q["question"], retriever, run=run, effort=effort,
                                                            retrieval=retrieval, **kwargs)
                elif system == "graphrag_t2c":
                    result, retrieved, _ = systems.graphrag_t2c(q["question"], retriever, t2c, run=run,
                                                                effort=effort, t2c_result=t2c_result, **kwargs)
                else:
                    raise ValueError(f"unknown system {system!r}")
                bad = [u for u in (retrieved or []) if u not in unit_ids]
                if bad:  # every unit in a context must be a real content unit (T5 "Xong khi")
                    raise ValueError(f"{q['id']}: context ids that are not content units: {bad}")
            except LLMError as e:
                print(f"  LỖI {q['id']} run {run}: HTTP {e.http_code} sau {e.attempts} lần")
                rows.append({**{k: None for k in CSV_FIELDS}, "id": q["id"], "origin": q["origin"], "type": q["type"],
                             "delegated": q["delegated"], "source_ids": q["source_ids"], "run": run,
                             "effort": effort, "from_cache": False, "truncated": False,
                             "error": f"HTTP {e.http_code}: {e}"[:300]})
                continue
            if pricing and not result.from_cache:
                spent += ((result.input_tokens or 0) * pricing["input_per_mtok"]
                          + (result.output_tokens or 0) * pricing["output_per_mtok"]) / 1e6
                if max_cost is not None and spent > max_cost:
                    raise CostCapExceeded(f"new answer calls cost ${spent:.4f} > cap ${max_cost} at {q['id']} run {run}")
            # Coarse (whole-article) citations count neither for nor against precision/recall
            cited, coarse, invalid = cit.citations(result.text, unit_ids, article_ids)
            c_recall, c_precision = citation_scores(cited, q["source_ids"])
            scores = rm.score_question(q, retrieved) if retrieved is not None else None
            rows.append({
                "id": q["id"], "origin": q["origin"], "type": q["type"], "delegated": q["delegated"],
                "source_ids": q["source_ids"], "retrieved_ids": retrieved,
                "recall@5": scores["recall@5"] if scores else None,
                "recall@10": scores["recall@10"] if scores else None,
                "mrr": scores["rr"] if scores else None,
                "answer": result.text, "cited_ids": cited, "coarse_citations": coarse, "invalid_citations": invalid,
                "citation_recall": c_recall, "citation_precision": c_precision,
                "finish_reason": result.finish_reason, "truncated": result.truncated,
                "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
                "latency_s": result.latency_s, "from_cache": result.from_cache, "run": run,
                "effort": (result.params or {}).get("effort", effort), "model_served": result.model_served,
                "called_at": result.called_at, "error": None,
            })
    return rows


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(value)
    if isinstance(value, float):
        return round(value, 4)
    return value


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_FIELDS)
        for r in rows:
            writer.writerow([_cell(r[k]) for k in CSV_FIELDS])


def cost_usd(rows: list[dict], pricing: dict, fresh_only: bool) -> float:
    picked = [r for r in rows if not (fresh_only and r["from_cache"])]
    tokens_in = sum(r["input_tokens"] or 0 for r in picked)
    tokens_out = sum(r["output_tokens"] or 0 for r in picked)
    return round(tokens_in / 1e6 * pricing["input_per_mtok"] + tokens_out / 1e6 * pricing["output_per_mtok"], 6)


def mean_output_tokens(path: Path = OUTPUT_REFERENCE) -> float:
    with path.open(encoding="utf-8") as f:
        values = [int(r["output_tokens"]) for r in csv.DictReader(f) if r.get("output_tokens")]
    return sum(values) / len(values)


def token_counter(model: str):
    """count_tokens(system, messages) -> input tokens, from the Anthropic count_tokens endpoint (no generation)."""
    import anthropic

    from src.llm.providers import api_key

    client = anthropic.Anthropic(api_key=api_key("anthropic"))

    def count(system: str, messages: list[dict]) -> int:
        return client.messages.count_tokens(model=model, system=system, messages=messages).input_tokens
    return count


def estimating_complete(count, output_tokens: float, model: str):
    """A complete_fn that does not answer: input tokens are counted (once per distinct prompt), output estimated."""
    from src.llm import LLMResult

    seen: dict[tuple[str, str], int] = {}

    def fake(role, system, messages, run=0, params_override=None, **kwargs):
        key = (system, messages[0]["content"])
        if key not in seen:
            seen[key] = count(system, messages)
        return LLMResult(text="", parsed=None, role=role, provider="estimate", model_requested=model,
                         model_served=None, run=run, finish_reason=None, input_tokens=seen[key],
                         output_tokens=round(output_tokens), latency_s=0.0, attempts=0, called_at="",
                         from_cache=False, structured_output=False)
    return fake


def graph_reference_check(records: dict, path: Path) -> dict:
    """Compare graphrag's final lists with a graph_retrieval_dev.py result (same code and config => same lists)."""
    if not path.exists():
        return {"file": path.name, "exists": False}
    ref = json.loads(path.read_text(encoding="utf-8"))["questions"]
    common = [qid for qid in records if qid in ref]  # questions added after the reference run are not compared
    same = sum(ref[qid]["units"] == records[qid]["units"] for qid in common)
    return {"file": path.name, "exists": True, "same_units": same, "questions": len(common),
            "not_in_reference": len(records) - len(common)}


def t2c_summary(records: dict) -> dict:
    """Routed questions and what Text2Cypher did for each (graphrag_t2c)."""
    t2c = {qid: r["t2c"] for qid, r in records.items() if r.get("t2c", {}).get("routed")}
    return {"routed": sorted(t2c), "with_cypher_units": sorted(q for q, r in t2c.items() if not r["fallback"]),
            "fallback": {q: r["fallback"] for q, r in t2c.items() if r["fallback"]}}


def git_commit() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()


def git_state() -> dict:
    """git_dirty: a tracked file differs from HEAD (line-ending-only differences ignored); untracked files counted
    apart (data/processed/semantic/ holds a few that are never committed)."""
    diff = subprocess.run(["git", "diff", "--ignore-cr-at-eol", "--quiet", "HEAD"], cwd=REPO_ROOT)
    untracked = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=REPO_ROOT,
                               capture_output=True, text=True).stdout.split()
    return {"git_dirty": diff.returncode != 0, "git_untracked_files": len(untracked)}


TEST_RESULT_RE = r"\d{{4}}-\d{{2}}-\d{{2}}_{system}(?:_(?:low|medium|high|xhigh|max))?_test{suffix}\.(?:csv|json)"


def existing_test_results(system: str, question_set: str, results_dir: Path = RESULTS_DIR) -> list[str]:
    """Test result files of this system for this test set, on any date and with any effort suffix."""
    pattern = re.compile(TEST_RESULT_RE.format(system=re.escape(system),
                                               suffix=re.escape(rm.test_set_suffix(question_set))))
    return sorted(p.name for p in results_dir.glob("*") if pattern.fullmatch(p.name))


def _number(value):
    if value in (None, ""):
        return None
    return float(value) if "." in str(value) else int(value)


def retry_errors(path: Path, system: str, questions: list[dict], runs: int, effort, unit_ids, article_ids,
                 kwargs: dict, pricing: dict, max_cost: float | None, now: datetime) -> int:
    """Answer again only the rows of a test result file whose answer call failed; every other row is kept as it is.
    The csv is rewritten with the new rows in place and the .json gets updated totals and a retries log entry."""
    with path.open(encoding="utf-8") as f:
        old = list(csv.DictReader(f))
    failed = {(r["id"], int(r["run"])) for r in old if r["error"]}
    if not failed:
        print(f"{path.name}: không có dòng lỗi, không chạy bù gì.")
        return 0
    print(f"Chạy bù {len(failed)} dòng lỗi của {path.name}: {sorted(failed)}")
    new_rows = evaluate(system, questions, runs, effort, unit_ids, article_ids, pricing=pricing, max_cost=max_cost,
                        split="test", only=failed, **kwargs)
    by_key = {(r["id"], r["run"]): r for r in new_rows}
    merged = [by_key.get((r["id"], int(r["run"])), r) for r in old]
    write_csv(path, merged)
    meta_path = path.with_suffix(".json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    tin = sum(_number(r["input_tokens"]) or 0 for r in merged)
    tout = sum(_number(r["output_tokens"]) or 0 for r in merged)
    fresh = [r for r in new_rows if not r["error"]]
    retry_cost = cost_usd(new_rows, pricing, fresh_only=True)
    meta["tokens"] = {"input": tin, "output": tout}
    meta["cost_usd"] = round(tin / 1e6 * pricing["input_per_mtok"] + tout / 1e6 * pricing["output_per_mtok"], 6)
    meta["errors"] = [{"id": r["id"], "run": int(r["run"]), "error": r["error"]} for r in merged if r["error"]]
    meta.setdefault("retries", []).append({
        "at": now.isoformat(timespec="seconds"), "git_commit": git_commit(), **git_state(),
        "rows": sorted(f"{i}#run{n}" for i, n in failed), "answered": len(fresh),
        "still_failed": len(new_rows) - len(fresh), "cost_usd": retry_cost})
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Chạy bù xong: {len(fresh)}/{len(failed)} dòng có câu trả lời, chi phí ${retry_cost} | lỗi còn lại: "
          f"{len(meta['errors'])}")
    return 1 if meta["errors"] else 0


def _utf8_console() -> None:
    """UTF-8 stdout/stderr on Windows consoles; skipped for streams that cannot be reconfigured (tests)."""
    for stream, kwargs in ((sys.stdout, {"encoding": "utf-8", "line_buffering": True}),
                           (sys.stderr, {"encoding": "utf-8"})):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(**kwargs)


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = argparse.ArgumentParser(description="Run a system on the dev split (or, at T9, on the locked test set).")
    parser.add_argument("--system", choices=SYSTEMS, required=True)
    parser.add_argument("--split", default="dev")
    pick = parser.add_mutually_exclusive_group()
    pick.add_argument("--ids", nargs="+")
    pick.add_argument("--limit", type=int)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument("--overwrite", action="store_true", help="replace existing result files")
    parser.add_argument("--max-cost", type=float, default=1.0,
                        help="stop when new answer calls in this invocation cost more than this (USD)")
    parser.add_argument("--question-set", choices=sorted(rm.QUESTION_SETS) + sorted(rm.TEST_QUESTION_SETS),
                        default="v1", help="dev: v1 / v2 (v2 files are <date>_<system>_dev_qv2.*); test: v2.1 only")
    parser.add_argument("--retry-errors", type=Path, metavar="CSV",
                        help="test only: answer again just the rows of this result file whose answer call failed")
    parser.add_argument("--estimate", action="store_true",
                        help="count prompt tokens (count_tokens endpoint) and estimate the cost; no answer call, no file")
    parser.add_argument("--graph-reference", type=Path,
                        default=RESULTS_DIR / "2026-12-01_graph_retrieval_dev.json",
                        help="graphrag: graph_retrieval_dev.py result whose final lists should be the same")
    args = parser.parse_args(argv)
    if args.split not in ("dev", "test"):
        print(f"LỖI: split {args.split!r} bị từ chối.", file=sys.stderr)
        return 2
    test = args.split == "test"
    if test and args.question_set not in rm.TEST_QUESTION_SETS:
        print(f"LỖI: test chỉ chạy bộ {sorted(rm.TEST_QUESTION_SETS)} (--question-set), không chạy "
              f"{args.question_set!r}.", file=sys.stderr)
        return 2
    if not test and args.question_set not in rm.QUESTION_SETS:
        print(f"LỖI: bộ câu hỏi {args.question_set!r} chỉ dùng với --split test.", file=sys.stderr)
        return 2
    if test and (args.ids or args.limit):
        print("LỖI: test chạy đúng một lần trên cả bộ câu; không dùng --ids / --limit.", file=sys.stderr)
        return 2
    if args.retry_errors and not test:
        print("LỖI: --retry-errors chỉ dùng cho test.", file=sys.stderr)
        return 2

    llm_cfg = tomllib.loads(LLM_CONFIG.read_text(encoding="utf-8"))
    answer_cfg = llm_cfg["roles"]["answer"]
    default_effort = answer_cfg.get("params", {}).get("effort")
    effort = args.effort or default_effort
    now = datetime.now(VN_TZ)
    suffix = f"_{effort}" if effort != default_effort else ""
    if test:
        stem = f"{now:%Y-%m-%d}_{args.system}{suffix}_test{rm.test_set_suffix(args.question_set)}"
        existing = existing_test_results(args.system, args.question_set, RESULTS_DIR)
        if args.retry_errors:
            if args.retry_errors.name not in existing or args.retry_errors.suffix != ".csv":
                print(f"LỖI: {args.retry_errors.name} không phải file kết quả test của {args.system} "
                      f"(có: {existing}).", file=sys.stderr)
                return 2
        elif existing:
            print(f"LỖI: {args.system} đã chạy test ({existing}). Test chỉ chạy một lần; --overwrite không áp dụng. "
                  "Chỉ được chạy bù dòng lỗi bằng --retry-errors <csv>.", file=sys.stderr)
            return 2
        questions_path = rm.TEST_QUESTION_SETS[args.question_set]
        try:
            questions = rm.load_test_questions(args.question_set)
        except ValueError as e:
            print(f"LỖI: {e}", file=sys.stderr)
            return 2
    else:
        stem = f"{now:%Y-%m-%d}_{args.system}{suffix}_dev{rm.question_set_suffix(args.question_set)}"
        existing = [p.name for p in (RESULTS_DIR / f"{stem}.csv", RESULTS_DIR / f"{stem}.json") if p.exists()]
        if existing and not args.overwrite and not args.estimate:
            print(f"LỖI: đã có {existing}; không ghi đè (dùng --overwrite nếu muốn thay).", file=sys.stderr)
            return 2
        questions_path = rm.QUESTION_SETS[args.question_set]
        questions = select(rm.load_dev_questions(questions_path), args.ids, args.limit)
    print(f"[{args.system}] effort={effort} | {len(questions)} câu × {args.runs} lượt = "
          f"tối đa {len(questions) * args.runs} lời gọi answer (lời gọi đã có trong cache không tính phí)")

    index = retriever = driver = session = None
    if args.system in RETRIEVAL_SYSTEMS:
        from src.retrieval.dense import DenseIndex

        index = DenseIndex.from_config()
    t2c = None
    if args.system in GRAPH_SYSTEMS:
        from src.kg.load_neo4j import neo4j_driver
        from src.retrieval.graph import GraphConfig, GraphRetriever

        driver = neo4j_driver()
        session = driver.session()
        graph_cfg = GraphConfig.from_config()
        if args.system in systems.SYSTEM_OVERRIDES:
            graph_cfg = dataclasses.replace(graph_cfg, **systems.SYSTEM_OVERRIDES[args.system])
        retriever = GraphRetriever(index, session, graph_cfg)
        if args.system == "graphrag_t2c":
            from src.retrieval.text2cypher import Text2CypherRoute

            # --estimate: the Cypher generation is only counted too (no Cypher, so every question falls back)
            t2c = Text2CypherRoute(driver, retriever.unit_ids, retriever.lengths, retriever.config,
                                   **({"complete_fn": estimating_complete(token_counter(answer_cfg["model"]),
                                                                          mean_output_tokens(), answer_cfg["model"])}
                                      if args.estimate else {}))
    unit_ids, article_ids = load_unit_ids()
    pricing = llm_cfg["pricing"][answer_cfg["model"]]
    graph_records: dict = {}
    complete_fn = None
    if args.estimate:
        out_mean = mean_output_tokens()
        complete_fn = estimating_complete(token_counter(answer_cfg["model"]), out_mean, answer_cfg["model"])
    if args.retry_errors:
        try:
            return retry_errors(RESULTS_DIR / args.retry_errors.name, args.system, questions, args.runs, args.effort, unit_ids,
                                article_ids, {"index": index, "retriever": retriever, "t2c": t2c}, pricing,
                                args.max_cost, now)
        except CostCapExceeded as e:
            print(f"DỪNG: {e}. File kết quả giữ nguyên.", file=sys.stderr)
            return 3
        finally:
            if session is not None:
                session.close()
                driver.close()
    try:
        rows = evaluate(args.system, questions, args.runs, args.effort, unit_ids, article_ids, index=index,
                        pricing=None if args.estimate else pricing, max_cost=args.max_cost, retriever=retriever,
                        graph_records=graph_records, complete_fn=complete_fn, t2c=t2c, split=args.split)
    except CostCapExceeded as e:
        print(f"DỪNG: {e}. Không ghi file kết quả; câu trả lời đã có vẫn nằm trong cache.", file=sys.stderr)
        return 3
    finally:
        if session is not None:
            session.close()
            driver.close()
    if args.estimate:
        tin = sum(r["input_tokens"] or 0 for r in rows)
        tout = sum(r["output_tokens"] or 0 for r in rows)
        cost = cost_usd(rows, pricing, fresh_only=False)
        print(f"ƯỚC TÍNH [{args.system}] {len(rows)} lời gọi | input {tin} token (đếm thật, trung bình "
              f"{tin / max(len(rows), 1):.0f}/lời gọi) | output ≈ {tout} token (trung bình {out_mean:.0f}/lời gọi "
              f"của rag_baseline 27/10) | chi phí ≈ ${cost:.4f} (chưa trừ cache; không ghi file)")
        if t2c is not None:
            calls = [c for r in graph_records.values() for c in r.get("t2c", {}).get("llm_calls", [])]
            t_in = sum(c["input_tokens"] or 0 for c in calls)
            t_out = sum(c["output_tokens"] or 0 for c in calls)
            t_cost = (t_in * pricing["input_per_mtok"] + t_out * pricing["output_per_mtok"]) / 1e6
            print(f"ƯỚC TÍNH text2cypher: {len(calls)} lời gọi sinh Cypher (câu được định tuyến: "
                  f"{t2c_summary(graph_records)['routed']}) | input {t_in} token | output ≈ {t_out} | ≈ ${t_cost:.4f}. "
                  "Ở chế độ ước tính không có Cypher thật nên mọi câu quay về ngữ cảnh graphrag; câu trả lời của "
                  "câu được định tuyến sẽ là lời gọi mới khi chạy thật.")
        return 0

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    write_csv(RESULTS_DIR / f"{stem}.csv", rows)
    meta = {
        "run_at": now.isoformat(timespec="seconds"), "git_commit": git_commit(),
        **(git_state() if test else {}), "system": args.system,
        "split": args.split, "question_set": args.question_set,
        "questions_file": questions_path.relative_to(REPO_ROOT).as_posix(),
        "questions_sha256": hashlib.sha256(questions_path.read_bytes()).hexdigest(),
        "question_ids": [q["id"] for q in questions], "runs": args.runs, "effort": effort,
        "answer_role": answer_cfg, "retrieval_config": (tomllib.loads(RETRIEVAL_CONFIG.read_text(encoding="utf-8"))
                                                       if args.system in RETRIEVAL_SYSTEMS else None),
        "context_units": {"rag_baseline": "top_k of [dense]", "rag_baseline_k12": systems.K12,
                          "graphrag": "final list of src/retrieval/graph.py",
                          "graphrag_c12": "final list of src/retrieval/graph.py with max_units 12, no character cap",
                          "graphrag_fill": "final list of src/retrieval/graph.py, free slots (12 units, 6,000 "
                                           "characters) filled with vector rank 6.. units in vector order, "
                                           "stopping at the first unit that does not fit",
                          "graphrag_t2c": "entry units -> Text2Cypher units (<= 5) -> graph expansion units, "
                                          "within [graph] max_units / max_chars"}.get(args.system),
        "retrieval_index": index.metadata() if index else None,
        "graph": retriever.metadata() if retriever else None,
        "text2cypher": t2c.metadata() if t2c else None,
        "text2cypher_summary": t2c_summary(graph_records) if t2c else None,
        "graph_reference_check": (graph_reference_check(graph_records, args.graph_reference)
                                  if retriever and not test else None),  # dev reference only
        "graph_per_question": graph_records or None,
        "context_ids_all_content_units": True if args.system in RETRIEVAL_SYSTEMS else None,
        "system_prompt_sha256": prompt_sha256(), "system_prompt": SYSTEM_PROMPT,
        "libraries": {p: version(p) for p in ("anthropic", "sentence-transformers", "torch", "numpy")},
        "tokens": {"input": sum(r["input_tokens"] or 0 for r in rows),
                   "output": sum(r["output_tokens"] or 0 for r in rows)},
        "pricing": pricing,
        "cost_usd": cost_usd(rows, pricing, fresh_only=False),
        "answers_first_called_at": min((r["called_at"] for r in rows if r["called_at"]), default=None),
        "cost_usd_this_invocation": cost_usd(rows, pricing, fresh_only=True),
        "fresh_calls_this_invocation": sum(not r["from_cache"] and not r["error"] for r in rows),
        "cached_calls_this_invocation": sum(bool(r["from_cache"]) for r in rows),
        "max_cost_usd": args.max_cost,
        "errors": [{"id": r["id"], "run": r["run"], "error": r["error"]} for r in rows if r["error"]],
        "truncated_rows": [f"{r['id']}#run{r['run']}" for r in rows if r["truncated"]],
        "n_coarse_citations": sum(len(r["coarse_citations"] or []) for r in rows),
        "rows_with_coarse_citations": {f"{r['id']}#run{r['run']}": r["coarse_citations"]
                                       for r in rows if r["coarse_citations"]},
        "rows_with_invalid_citations": {f"{r['id']}#run{r['run']}": r["invalid_citations"]
                                        for r in rows if r["invalid_citations"]},
    }
    (RESULTS_DIR / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Ghi eval/results/{stem}.csv (.json) | lời gọi mới {meta['fresh_calls_this_invocation']}, từ cache "
          f"{meta['cached_calls_this_invocation']} | chi phí kết quả ≈ ${meta['cost_usd']} (lần chạy này "
          f"${meta['cost_usd_this_invocation']}) | trích dẫn cả điều: {meta['n_coarse_citations']} "
          f"| lỗi: {len(meta['errors'])}")
    return 1 if meta["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
