"""Error table for the T7 error analysis on dev v2 (docs/weekly/w7.md). Reads result files; no LLM call.

    python eval/error_table.py [--date 2026-12-01] [--dense] [--walk] [--causes <cause csv>]
    # the committed table: python eval/error_table.py --dense --walk --causes eval/results/2026-12-01_error_causes_dev_qv2.csv

One row per (question, system) whose mean judge score over the 3 runs is below 1, for the main systems rag_baseline,
rag_baseline_k12, graphrag and graphrag_fill, plus graphrag_t2c on the questions Text2Cypher routed. Inputs:
eval/results/<date>_<system>_dev_qv2_judged_v2.csv (answers, labels, retrieved and cited ids), the run_eval
<date>_<system>_dev_qv2.json (metadata, graph traces with the origin of each unit), data/eval/questions_v2_dev.jsonl
and data/processed/semantic/combined_v1.json (the semantic layer, read as a file).

Context = the units actually put into the prompt: rag_baseline the first [dense] top_k of retrieved_ids and
rag_baseline_k12 the first K12 (both read from the run's metadata), the graph systems their whole final list (origin
entry / graph / vector / cypher from the trace). For each source unit missing from the context:
- kg_edges: number of semantic edges whose nguon maps to the unit (0 = the unit has no semantic layer);
- kg_hops (graph systems): fewest hops from the walk's recorded start nodes to an edge carrying the unit, walking
  every semantic edge both ways; a node with more than hub_cap edges is reached but not walked through, as in the
  walk. Direction rules, inheritance and local_cap are not modelled, so this is only a file-based indication
  ("inf" = not connected that way); the walk column is the real check;
- vector_rank (--dense): rank of the unit in the dense ranking of the question (bge-m3, local model, no LLM);
- walk (--walk, graph systems): the frozen GraphRetriever is run again (local Neo4j, read only) and must give the
  same final list as the trace; each missing source is "not reached", or "cut:max_units|max_chars" with its rank
  among the expansion candidates (fused score), its hits and its length.
--causes: the hand-written cause file (id, system, cause, ...) is checked against the table (every error row has
exactly one main cause in R1 K G C J Q) and the cause x system and cause x type counts are printed.
"""

import argparse
import csv
import json
import sys
import tomllib
from collections import Counter, defaultdict, deque
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from eval import retrieval_metrics as rm  # noqa: E402
from src.retrieval.graph import to_unit  # noqa: E402  (pure function; the frozen retrieval code is not changed)

RESULTS_DIR = REPO_ROOT / "eval" / "results"
UNITS_PATH = REPO_ROOT / "data" / "processed" / "qc3626_content_units.jsonl"
RETRIEVAL_CONFIG = REPO_ROOT / "configs" / "retrieval.toml"
KG_PATH = REPO_ROOT / "data" / "processed" / "semantic" / "combined_v1.json"
MAIN_SYSTEMS = ("rag_baseline", "rag_baseline_k12", "graphrag", "graphrag_fill")
T2C = "graphrag_t2c"
SYSTEMS = MAIN_SYSTEMS + (T2C,)
GRAPH_SYSTEMS = ("graphrag", "graphrag_fill", T2C)
LABEL_SCORE = {"dung": 1.0, "mot_phan": 0.5, "sai": 0.0}
LABEL_CHAR = {"dung": "đ", "mot_phan": "m", "sai": "s"}
CAUSES = ("R1", "K", "G", "C", "J", "Q")
REASON_CHARS = 300
FIELDS = ["id", "system", "type", "origin", "labels", "score", "source_ids", "context_size", "sources_in_context",
          "sources_missing", "missing_vector_rank", "missing_kg_edges", "missing_kg_hops", "missing_walk",
          "sources_cited", "cited_not_source", "invalid_citations", "coarse_citations", "judge_reason_run0"]


def short(unit_id: str) -> str:
    return unit_id.removeprefix("qc3626.")


def context_size(meta: dict) -> int | None:
    """Units in the prompt of a dense-only system, from its run_eval metadata; None for the graph systems."""
    if meta["system"] == "rag_baseline":
        return meta["retrieval_config"]["dense"]["top_k"]
    if meta["system"] == "rag_baseline_k12":
        return int(meta["context_units"])
    return None


def context_items(system: str, retrieved: list[str], trace: dict | None,
                  size: int | None = None) -> list[tuple[str, str]]:
    """(unit, origin) of the units in the prompt, in prompt order. size: prompt units of a dense-only system."""
    if system not in GRAPH_SYSTEMS:
        if size is None:
            raise ValueError(f"{system}: context size unknown")
        return [(u, "vector") for u in retrieved[:size]]
    ranked = (trace.get("t2c") or {}).get("ranked") if system == T2C else None
    ranked = ranked or trace["ranked"]
    items = [(r["unit"], r["origin"]) for r in ranked]
    if [u for u, _ in items] != retrieved:
        raise ValueError(f"trace and retrieved_ids differ for {system}")
    return items


def source_presence(sources: list[str], items: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """(present as "unit@position:origin", missing units). Positions are 1-based prompt positions."""
    where = {u: (i, o) for i, (u, o) in enumerate(items, start=1)}
    present = [f"{short(s)}@{where[s][0]}:{where[s][1]}" for s in sources if s in where]
    missing = [s for s in sources if s not in where]
    return present, missing


class KG:
    """The semantic layer as an undirected graph, with the units each edge carries (nguon mapped to unit level)."""

    def __init__(self, data: dict, unit_ids: set[str], hub_cap: int):
        self.hub_cap = hub_cap
        self.degree: Counter = Counter()
        self.adj: dict[str, set[str]] = defaultdict(set)
        self.edges_of_unit: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for e in data["edges"]:
            self.degree[e["from"]] += 1
            self.degree[e["to"]] += 1
            self.adj[e["from"]].add(e["to"])
            self.adj[e["to"]].add(e["from"])
            for s in e["props"].get("nguon") or []:
                if (u := to_unit(s, unit_ids)):
                    self.edges_of_unit[u].append((e["from"], e["to"]))

    def hops(self, start_nodes: list[str], target: str) -> float:
        """Fewest edges walked from start_nodes to an edge carrying target; inf if not connected. A node with more
        than hub_cap edges is reached but not walked through (start nodes always are)."""
        targets = self.edges_of_unit.get(target)
        if not targets:
            return float("inf")
        dist = {n: 0 for n in start_nodes}

        def walkable(n: str) -> bool:
            return n in dist and (dist[n] == 0 or self.degree[n] <= self.hub_cap)
        queue = deque(dist)
        while queue:
            n = queue.popleft()
            if not walkable(n):
                continue
            for m in self.adj[n]:
                if m not in dist:
                    dist[m] = dist[n] + 1
                    queue.append(m)
        # an edge is walked from a node the walk may leave (a hub's own edges are not walked)
        inf = float("inf")
        return min((dist[n] for a, b in targets for n in (a, b) if walkable(n)), default=inf) + 1


def tally(per_run: list[list[str]], n_runs: int) -> str:
    counts = Counter(u for ids in per_run for u in set(ids))
    return "; ".join(f"{short(u)}:{c}/{n_runs}" for u, c in sorted(counts.items()))


def load_rows(path: Path) -> dict[str, list[dict]]:
    by_q: dict[str, list[dict]] = defaultdict(list)
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            by_q[r["id"]].append(r)
    for rows in by_q.values():
        rows.sort(key=lambda r: int(r["run"]))
    return by_q


def build(date: str, dense_rank=None, walker=None) -> list[dict]:
    """dense_rank(question, unit) -> int and walker(system, question, trace, missing) -> list[str] are optional."""
    questions = {q["id"]: q for q in rm.load_dev_questions(rm.QUESTION_SETS["v2"])}
    with UNITS_PATH.open(encoding="utf-8") as f:
        unit_ids = {json.loads(line)["id"] for line in f if line.strip()}
    with RETRIEVAL_CONFIG.open("rb") as f:
        hub_cap = tomllib.load(f)["graph"]["hub_cap"]
    kg = KG(json.loads(KG_PATH.read_text(encoding="utf-8")), unit_ids, hub_cap)
    out = []
    t2c_meta = json.loads((RESULTS_DIR / f"{date}_{T2C}_dev_qv2.json").read_text(encoding="utf-8"))
    routed = {q for q, r in t2c_meta["graph_per_question"].items() if r.get("t2c", {}).get("routed")}
    for system in SYSTEMS:
        judged = load_rows(RESULTS_DIR / f"{date}_{system}_dev_qv2_judged_v2.csv")
        meta = json.loads((RESULTS_DIR / f"{date}_{system}_dev_qv2.json").read_text(encoding="utf-8"))
        traces = meta["graph_per_question"] if system in GRAPH_SYSTEMS else {}
        size = context_size(meta)
        for qid, q in questions.items():
            if system == T2C and qid not in routed:
                continue
            rows = judged[qid]
            if any(r["judge_label"] not in LABEL_SCORE for r in rows):
                raise ValueError(f"{system} {qid}: unjudged row")
            score = sum(LABEL_SCORE[r["judge_label"]] for r in rows) / len(rows)
            if score >= 1:
                continue
            retrieved = rows[0]["retrieved_ids"].split()
            if any(r["retrieved_ids"].split() != retrieved for r in rows):
                raise ValueError(f"{system} {qid}: retrieval differs between runs")
            trace = traces.get(qid)
            items = context_items(system, retrieved, trace, size)
            sources = q["source_ids"]
            present, missing = source_presence(sources, items)
            cited = [r["cited_ids"].split() for r in rows]
            n = len(rows)
            graph = system in GRAPH_SYSTEMS
            out.append({
                "id": qid, "system": system, "type": q["type"], "origin": q["origin"],
                "labels": "".join(LABEL_CHAR[r["judge_label"]] for r in rows), "score": round(score, 2),
                "source_ids": " ".join(short(s) for s in sources), "context_size": len(items),
                "sources_in_context": "; ".join(present), "sources_missing": " ".join(short(s) for s in missing),
                "missing_vector_rank": "; ".join(f"{short(s)}:{dense_rank(q['question'], s)}" for s in missing)
                if dense_rank else "",
                "missing_kg_edges": "; ".join(f"{short(s)}:{len(kg.edges_of_unit.get(s, []))}" for s in missing),
                "missing_kg_hops": "; ".join(f"{short(s)}:{kg.hops(trace['start_nodes'], s)}" for s in missing)
                if graph else "",
                "missing_walk": "; ".join(walker(system, q["question"], trace, missing))
                if walker and graph and missing else "",
                "sources_cited": "; ".join(f"{short(s)}:{sum(s in c for c in cited)}/{n}" for s in sources),
                "cited_not_source": tally([[u for u in c if u not in sources] for c in cited], n),
                "invalid_citations": tally([r["invalid_citations"].split() for r in rows], n),
                "coarse_citations": tally([r["coarse_citations"].split() for r in rows], n),
                "judge_reason_run0": " ".join(rows[0]["judge_reason"].split())[:REASON_CHARS],
            })
    return out


def dense_ranker():
    """rank(question, unit) -> 1-based rank in the dense ranking (DenseIndex, the frozen [dense] config)."""
    from src.retrieval.dense import DenseIndex

    index = DenseIndex.from_config()
    cache: dict[str, list[str]] = {}

    def rank(question: str, unit: str) -> int:
        if question not in cache:
            cache[question] = [u for u, _ in index.search(question, len(index.unit_ids))]
        return cache[question].index(unit) + 1
    return rank


def graph_walker():
    """walk(system, question, trace, missing) -> one note per missing source, from the frozen GraphRetriever run again
    on the local Neo4j (read only). The final list must equal the trace's. graphrag_t2c: its graphrag walk."""
    import dataclasses
    import math

    from src.kg.load_neo4j import neo4j_driver
    from src.qa import systems
    from src.retrieval.dense import DenseIndex
    from src.retrieval.graph import GraphConfig, GraphRetriever

    index = DenseIndex.from_config()
    session = neo4j_driver().session()
    base = GraphConfig.from_config()
    retrievers = {s: GraphRetriever(index, session, dataclasses.replace(base, **systems.SYSTEM_OVERRIDES.get(s, {})))
                  for s in GRAPH_SYSTEMS}

    def walk(system: str, question: str, trace: dict, missing: list[str]) -> list[str]:
        retriever = retrievers[system]
        res = retriever.retrieve(question)
        if res.units != trace["units"]:
            raise ValueError(f"{system}: the walk run again gives another list than the trace for {question!r}")
        cfg, hits = retriever.config, res.expansion.hits
        cosine = dict(zip(index.unit_ids, map(float, index.matrix @ index.encode_query(question))))
        entry = {u for u, _ in res.entry}
        candidates = sorted((u for u in hits if u not in entry),
                            key=lambda u: (-(cosine[u] + cfg.touch_weight * math.log1p(hits[u])), u))
        notes = []
        for s in missing:
            if s not in hits:
                notes.append(f"{short(s)}:not reached")
                continue
            cap = "max_units" if len(res.units) >= cfg.max_units else "max_chars"
            notes.append(f"{short(s)}:cut:{cap} rank {candidates.index(s) + 1}/{len(candidates)} hits {hits[s]} "
                         f"len {retriever.lengths[s]}")
        return notes
    return walk


def check_causes(rows: list[dict], path: Path) -> None:
    with path.open(encoding="utf-8") as f:
        causes = {(r["id"], r["system"]): r for r in csv.DictReader(f)}
    keys = {(r["id"], r["system"]) for r in rows}
    if set(causes) != keys:
        raise ValueError(f"cause file and error table differ: missing {sorted(keys - set(causes))}, "
                         f"extra {sorted(set(causes) - keys)}")
    bad = [k for k, c in causes.items() if c["cause"] not in CAUSES]
    if bad:
        raise ValueError(f"unknown cause codes: {bad}")
    print("cause  " + " ".join(f"{s:>16}" for s in SYSTEMS) + "   rows  questions")
    for cause in CAUSES:
        counts = [sum(1 for (_, s), c in causes.items() if s == system and c["cause"] == cause) for system in SYSTEMS]
        n_q = len({q for (q, _), c in causes.items() if c["cause"] == cause})
        print(f"{cause:<6} " + " ".join(f"{n:>16}" for n in counts) + f"   {sum(counts):>4}  {n_q:>9}")
    types = {r["id"]: r["type"] for r in rows}
    by_type = Counter((types[q], c["cause"]) for (q, _), c in causes.items())
    for t in sorted({t for t, _ in by_type}):
        print(f"type={t}: {sum(by_type[(t, c)] for c in CAUSES)} dòng ("
              + ", ".join(f"{c} {by_type[(t, c)]}" for c in CAUSES if by_type[(t, c)]) + ")")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", default="2026-12-01")
    parser.add_argument("--dense", action="store_true", help="add exact vector ranks of the missing sources")
    parser.add_argument("--walk", action="store_true", help="run the frozen graph walk again (Neo4j, read only)")
    parser.add_argument("--causes", type=Path, help="check a cause file against the table and print the counts")
    args = parser.parse_args(argv)
    rows = build(args.date, dense_ranker() if args.dense else None, graph_walker() if args.walk else None)
    out = RESULTS_DIR / f"{args.date}_error_table_dev_qv2.csv"
    with out.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    by_system = Counter(r["system"] for r in rows)
    print(f"Ghi {out.relative_to(REPO_ROOT).as_posix()}: {len(rows)} dòng lỗi trên "
          f"{len({r['id'] for r in rows})} câu | " + ", ".join(f"{s} {by_system[s]}" for s in SYSTEMS))
    if args.causes:
        check_causes(rows, args.causes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
