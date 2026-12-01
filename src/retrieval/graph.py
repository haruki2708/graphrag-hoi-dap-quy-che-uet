"""Graph-expanded retrieval for the graphrag system (PLAN section 3, flow B steps 1-2; T5 PR 1).

    from src.retrieval.dense import DenseIndex
    from src.retrieval.graph import GraphConfig, GraphRetriever
    retriever = GraphRetriever(DenseIndex.from_config(), session, GraphConfig.from_config())
    result = retriever.retrieve("câu hỏi")   # result.units: ordered unit ids, result.record(): JSON-ready trace

Steps (parameters in the [graph] table of configs/retrieval.toml, approved by the owner on 1/12/2026):
1. Entry: DenseIndex.search(question, k_entry), the same list rag_baseline starts from.
2. Start nodes: semantic nodes with a NGUON to an entry unit (or to a point under it) and at most local_cap
   source units, so shared nodes such as "sinh viên" do not flood the context.
3. Expansion, `depth` hops. GOM, XET, YEU_CAU, AP_DUNG_CHO, LA_MOT, TINH_VAO, DUNG_DE are walked both ways;
   DAN_DEN and GIAO_QUY_DINH are walked backwards (consequence -> what leads to it), and forwards only from a node
   that is not a group. A reached node with more than hub_cap semantic edges is collected but not walked through.
4. Inheritance rule (schema 2.3 pattern B, 2.4; QUERY7): every group reached gets the DAN_DEN / GIAO_QUY_DINH of
   itself or of an ancestor through GOM when all groups on that path except itself are OR. This is a separate rule:
   it does not use up a hop and hub_cap does not stop it. An AND ancestor blocks it.
5. Units are collected from the `nguon` of the edges walked (not from NGUON of every node touched), mapped to
   :DonViNoiDung level (a point goes to its clause). hits[u] = number of distinct edges walked whose nguon is u.
6. Ranking: the entry units first, in vector order; then the other units by cosine + touch_weight * ln(1 + hits).
   Cut at max_units units and max_chars characters of unit text (the entry units are always kept).
   With fill_vector (graphrag_fill only, off in [graph]) the slots left free are filled with vector rank 6.. units,
   in vector order, stopping at the first unit that does not fit in max_chars.
A group with no DAN_DEN at any level (53 groups, docs/weekly/w4.md 7.4) still gives its source unit: the entry
units are always in the result, and a group reached by the walk adds its unit through the edges walked around it
(GOM to its conditions, YEU_CAU from its procedure).
"""

import math
import tomllib
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from src.kg import queries as q
from src.kg import semantic_schema as ss

REPO_ROOT = Path(__file__).resolve().parents[2]
RETRIEVAL_CONFIG = REPO_ROOT / "configs" / "retrieval.toml"

PLAIN_TYPES = ("GOM", "XET", "YEU_CAU", "AP_DUNG_CHO", "LA_MOT", "TINH_VAO", "DUNG_DE")
CONSEQUENCE_TYPES = ("DAN_DEN", "GIAO_QUY_DINH")
SEMANTIC_TYPES = ss.EDGE_TYPES
SEMANTIC_LABELS = ss.NODE_LABELS
assert set(PLAIN_TYPES) | set(CONSEQUENCE_TYPES) == set(SEMANTIC_TYPES)

# Named Cypher statements; a result records the name and the variable parameters of each call
CYPHER = {"anchors": q.GRAPH_ANCHORS, "neighbours": q.GRAPH_NEIGHBOURS, "inherited": q.GRAPH_INHERITED}
_FIXED_PARAMS = {"labels": list(SEMANTIC_LABELS), "plain": list(PLAIN_TYPES),
                 "consequence": list(CONSEQUENCE_TYPES), "semantic": list(SEMANTIC_TYPES)}


@dataclass(frozen=True)
class GraphConfig:
    k_entry: int = 5
    depth: int = 2
    local_cap: int = 5
    hub_cap: int = 20
    max_units: int = 12
    max_chars: int | None = 6000  # None: no character cap (graphrag_c12)
    touch_weight: float = 0.02
    triples_in_context: bool = False
    fill_vector: bool = False  # True: free slots filled with vector-ranked units (graphrag_fill); not in [graph]

    @classmethod
    def from_config(cls, path: Path = RETRIEVAL_CONFIG) -> "GraphConfig":
        with open(path, "rb") as f:
            table = tomllib.load(f)["graph"]
        unknown = set(table) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown keys in [graph]: {sorted(unknown)}")
        return cls(**table)


def to_unit(source_id: str, unit_ids: set[str]) -> str | None:
    """The :DonViNoiDung a source id belongs to: itself, or the nearest ancestor id that is a unit (point -> clause).
    None for an article that has clauses but no lead text (not a content unit)."""
    parts = source_id.split(".")
    while len(parts) >= 2:
        candidate = ".".join(parts)
        if candidate in unit_ids:
            return candidate
        parts.pop()
    return None


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


@dataclass
class Expansion:
    """What the graph walk reached, before ranking."""
    start_nodes: list[str] = field(default_factory=list)
    hits: Counter = field(default_factory=Counter)
    triples: list[dict] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    cypher: list[dict] = field(default_factory=list)
    n_visited: int = 0


class _Walk:
    def __init__(self, session, unit_ids: set[str], cfg: GraphConfig):
        self.session, self.unit_ids, self.cfg = session, unit_ids, cfg
        self.out = Expansion()
        self.seen_edges: set[tuple[str, str, str]] = set()
        self.visited: dict[str, int] = {}     # node id -> hop at which it was first reached
        self.degree: dict[str, int] = {}
        self.label: dict[str, str] = {}
        self.inherited_done: set[str] = set()

    def run(self, name: str, **params) -> list[dict]:
        self.out.cypher.append({"name": name, "params": params})
        result = self.session.run(CYPHER[name], {**_FIXED_PARAMS, **params})
        return [r if isinstance(r, dict) else r.data() for r in result]

    def take_edge(self, from_id: str, type_: str, to_id: str, nguon, via: str, hop: int, levels: int | None = None):
        key = (from_id, type_, to_id)
        if key in self.seen_edges:
            return
        self.seen_edges.add(key)
        units = sorted({u for s in _as_list(nguon) if (u := to_unit(s, self.unit_ids))})
        for u in units:
            self.out.hits[u] += 1
        triple = {"from": from_id, "type": type_, "to": to_id, "units": units, "via": via, "hop": hop}
        if levels is not None:
            triple["levels"] = levels
        self.out.triples.append(triple)

    def reach(self, node_id: str, label: str, ten, degree: int, hop: int) -> bool:
        """Record a node; True if it is new."""
        self.label.setdefault(node_id, label)
        self.degree.setdefault(node_id, degree)
        if ten is not None:
            self.out.names.setdefault(node_id, ten)
        if node_id in self.visited:
            return False
        self.visited[node_id] = hop
        return True

    def inherit(self, nodes: set[str], hop: int) -> set[str]:
        """Apply the inheritance rule to the groups among nodes; returns the consequence nodes newly reached."""
        groups = sorted(n for n in nodes if self.label.get(n) == "NhomDieuKien" and n not in self.inherited_done)
        if not groups:
            return set()
        self.inherited_done.update(groups)
        new = set()
        for r in self.run("inherited", ids=groups):
            self.take_edge(r["from_id"], r["type"], r["to_id"], r["nguon"], "inherited", hop, r["levels"])
            if self.reach(r["to_id"], r["to_label"], r.get("to_ten"), r["to_degree"], hop):
                new.add(r["to_id"])
        return new

    def expand(self, entry_ids: list[str]) -> Expansion:
        entry = set(entry_ids)
        start = set()
        for r in self.run("anchors", unit_ids=list(entry_ids)):
            units = {u for s in _as_list(r["sources"]) if (u := to_unit(s, self.unit_ids))}
            if units & entry and len(units) <= self.cfg.local_cap:
                start.add(r["id"])
                self.reach(r["id"], r["label"], r.get("ten"), 0, 0)
        self.out.start_nodes = sorted(start)
        frontier = start | self.inherit(start, 0)
        for hop in range(1, self.cfg.depth + 1):
            walkable = sorted(n for n in frontier if n in start or self.degree.get(n, 0) <= self.cfg.hub_cap)
            if not walkable:
                break
            reached = set()
            for r in self.run("neighbours", ids=walkable):
                self.take_edge(r["from_id"], r["type"], r["to_id"], r["nguon"], "hop", hop)
                if self.reach(r["dst"], r["dst_label"], r.get("dst_ten"), r["dst_degree"], hop):
                    reached.add(r["dst"])
            frontier = reached | self.inherit(reached, hop)
        self.out.n_visited = len(self.visited)
        return self.out


def expand(session, entry_ids: list[str], unit_ids: set[str], cfg: GraphConfig) -> Expansion:
    return _Walk(session, unit_ids, cfg).expand(entry_ids)


def rank_units(entry_ids: list[str], hits: Counter, cosine: dict[str, float], lengths: dict[str, int],
               cfg: GraphConfig, vector_order: list[str] | None = None) -> list[dict]:
    """Final ordered list: entry units first (vector order, always kept), then the expansion units by
    cosine + touch_weight * ln(1 + hits), within max_units and max_chars. Each item: unit, origin, score, hits.
    cfg.fill_vector (graphrag_fill): the slots still free are then filled with the units of vector_order (all units,
    dense ranking) not yet in the list, in that order, under the same max_units and max_chars. A unit already in the
    list is passed over; the fill stops at the first unit that does not fit in max_chars (unlike the expansion loop,
    which skips it: skipping over all 192 units would pick short, unrelated units from the bottom of the ranking).
    origin = "vector"."""
    final = [{"unit": u, "origin": "entry", "score": round(cosine.get(u, 0.0), 6), "hits": hits.get(u, 0)}
             for u in entry_ids]
    chars = sum(lengths[u] for u in entry_ids)
    entry = set(entry_ids)

    def fused(u: str) -> float:
        return cosine.get(u, 0.0) + cfg.touch_weight * math.log1p(hits[u])

    for u in sorted((u for u in hits if u not in entry and u in lengths), key=lambda u: (-fused(u), u)):
        if len(final) >= cfg.max_units:
            break
        if cfg.max_chars is not None and chars + lengths[u] > cfg.max_chars:
            continue
        final.append({"unit": u, "origin": "graph", "score": round(fused(u), 6), "hits": hits[u]})
        chars += lengths[u]
    if cfg.fill_vector:
        if vector_order is None:
            raise ValueError("fill_vector needs vector_order")
        present = {item["unit"] for item in final}
        for u in vector_order:
            if len(final) >= cfg.max_units:
                break
            if u in present:
                continue
            if cfg.max_chars is not None and chars + lengths[u] > cfg.max_chars:
                break  # the fill is a contiguous run of the dense list, not a search for short units
            final.append({"unit": u, "origin": "vector", "score": round(cosine.get(u, 0.0), 6), "hits": hits.get(u, 0)})
            present.add(u)
            chars += lengths[u]
    return final


@dataclass
class GraphRetrieval:
    question: str
    entry: list[tuple[str, float]]
    ranked: list[dict]
    expansion: Expansion
    config: GraphConfig

    @property
    def units(self) -> list[str]:
        return [item["unit"] for item in self.ranked]

    def record(self) -> dict:
        """JSON-ready trace: final list, triples walked, Cypher calls (name + variable parameters)."""
        e = self.expansion
        return {
            "units": self.units, "ranked": self.ranked,
            "entry": [{"unit": u, "cosine": round(s, 6)} for u, s in self.entry],
            "start_nodes": e.start_nodes, "n_visited": e.n_visited, "n_candidate_units": len(e.hits),
            "triples": e.triples, "names": e.names, "cypher": e.cypher,
        }


class GraphRetriever:
    def __init__(self, index, session, config: GraphConfig | None = None):
        """index: a DenseIndex (search, encode_query, matrix, units, unit_ids); session: a Neo4j session or
        transaction (anything with run(query, parameters))."""
        self.index, self.session = index, session
        self.config = config or GraphConfig.from_config()
        self.unit_ids = set(index.unit_ids)
        self.by_id = {u["id"]: u for u in index.units}
        self.lengths = {u["id"]: len(u["text"]) for u in index.units}

    def retrieve(self, question: str) -> GraphRetrieval:
        cfg = self.config
        entry = self.index.search(question, cfg.k_entry)
        scores = self.index.matrix @ self.index.encode_query(question)
        cosine = {uid: float(s) for uid, s in zip(self.index.unit_ids, scores)}
        entry_ids = [u for u, _ in entry]
        expansion = expand(self.session, entry_ids, self.unit_ids, cfg)
        # Same ordering as DenseIndex.search (stable argsort), so vector rank 6.. continues the entry list
        vector_order = [self.index.unit_ids[i] for i in np.argsort(-scores, kind="stable")] if cfg.fill_vector else None
        ranked = rank_units(entry_ids, expansion.hits, cosine, self.lengths, cfg, vector_order)
        return GraphRetrieval(question, entry, ranked, expansion, cfg)

    def context_units(self, result: GraphRetrieval) -> list[dict]:
        return [self.by_id[u] for u in result.units]

    def metadata(self) -> dict:
        return {"config": asdict(self.config), "cypher": CYPHER, "fixed_params": _FIXED_PARAMS,
                "plain_types": PLAIN_TYPES, "consequence_types": CONSEQUENCE_TYPES}
