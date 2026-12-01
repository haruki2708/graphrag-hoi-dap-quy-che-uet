"""The answer systems (PLAN section 3): llm_only, rag_baseline, rag_baseline_k12 and graphrag.

All call complete("answer", SYSTEM_PROMPT, ...) with the same prompt and the same context_message; they differ only
in the units put into the context:
- rag_baseline: the top_k units of the dense index from configs/retrieval.toml (bge-m3, decision #4; top_k = 5);
- rag_baseline_k12: the same with 12 units, to separate "longer context" from "graph" (owner decision 1/12/2026);
- graphrag: the final list of src/retrieval/graph.py ([graph] table, up to 12 units; T5 PR 2);
- graphrag_t2c: graphrag plus up to 5 units found by Text2Cypher for counting/listing questions (T5 PR 3);
- graphrag_c12: graphrag with C12_OVERRIDES (12 units, no character cap), the fair counterpart of rag_baseline_k12;
- graphrag_fill: graphrag with FILL_OVERRIDES: the slots left under 12 units / 6,000 characters are filled with
  vector rank 6.. units, in vector order, up to the first one that does not fit.
"""

from src.llm import LLMResult, complete
from src.qa.answer import SYSTEM_PROMPT, context_message, question_message

# graphrag_c12 (T6, owner decision 1/12/2026): graphrag with the [graph] settings except these, i.e. 12 units and
# no character cap, like rag_baseline_k12; the [graph] table itself is not changed.
C12_OVERRIDES = {"max_units": 12, "max_chars": None}
# graphrag_fill (T7, owner decision 1/12/2026): graphrag with the [graph] settings (12 units, 6,000 characters) whose
# free slots are filled with dense units from rank 6 on, in vector order (units already in the list passed over),
# stopping at the first unit that does not fit in 6,000 characters. A context with room left is not left empty
# (design gap seen at dev-g022); the rule was fixed offline, before any answer or score.
FILL_OVERRIDES = {"fill_vector": True}
SYSTEM_OVERRIDES = {"graphrag_c12": C12_OVERRIDES, "graphrag_fill": FILL_OVERRIDES}

RETRIEVE_FOR_METRICS = 10  # Recall@10 / MRR are computed on the top-10; the prompt gets top_k of them
K12 = 12  # units in the context of rag_baseline_k12 (the [graph] max_units)


def _params(effort: str | None) -> dict | None:
    return {"effort": effort} if effort else None


def _answer(question: str, units: list[dict], run: int, effort: str | None, complete_fn) -> LLMResult:
    return complete_fn("answer", SYSTEM_PROMPT, [{"role": "user", "content": context_message(question, units)}],
                       run=run, params_override=_params(effort))


def llm_only(question: str, run: int = 0, effort: str | None = None, complete_fn=complete) -> tuple[LLMResult, None]:
    result = complete_fn("answer", SYSTEM_PROMPT, [{"role": "user", "content": question_message(question)}],
                         run=run, params_override=_params(effort))
    return result, None


def rag_baseline(question: str, index, run: int = 0, effort: str | None = None, complete_fn=complete,
                 top_k: int | None = None) -> tuple[LLMResult, list[str]]:
    """index: a DenseIndex (from DenseIndex.from_config()) exposing search(), units and top_k.
    top_k: units in the prompt (default index.top_k); the returned list has max(10, top_k) ids for the metrics."""
    k = index.top_k if top_k is None else top_k
    hits = index.search(question, max(RETRIEVE_FOR_METRICS, k))
    retrieved = [uid for uid, _ in hits]
    by_id = {u["id"]: u for u in index.units}
    result = _answer(question, [by_id[uid] for uid in retrieved[:k]], run, effort, complete_fn)
    return result, retrieved


def rag_baseline_k12(question: str, index, run: int = 0, effort: str | None = None,
                     complete_fn=complete) -> tuple[LLMResult, list[str]]:
    return rag_baseline(question, index, run=run, effort=effort, complete_fn=complete_fn, top_k=K12)


def graphrag(question: str, retriever, run: int = 0, effort: str | None = None, complete_fn=complete,
             retrieval=None) -> tuple[LLMResult, list[str], object]:
    """retriever: a src.retrieval.graph.GraphRetriever. The context is its final list (the same list the metrics
    use). retrieval: a GraphRetrieval already computed for this question (retrieval does not depend on the run).
    Returns (answer, unit ids, GraphRetrieval). triples_in_context = true is not implemented yet."""
    if retriever.config.triples_in_context:
        raise NotImplementedError("triples_in_context = true is not implemented (T5 PR 2 uses unit text only)")
    retrieval = retrieval if retrieval is not None else retriever.retrieve(question)
    result = _answer(question, retriever.context_units(retrieval), run, effort, complete_fn)
    return result, retrieval.units, retrieval


def graphrag_t2c(question: str, retriever, t2c, run: int = 0, effort: str | None = None, complete_fn=complete,
                 retrieval=None, t2c_result=None) -> tuple[LLMResult, list[str], object]:
    """graphrag + Text2Cypher for counting/listing questions (T5 PR 3; src/retrieval/text2cypher.py).
    t2c: a Text2CypherRoute. A question that is not routed, or whose Cypher fails or finds no new unit, gets the
    graphrag context unchanged (same prompt, so the graphrag answer cache applies). Returns (answer, units, T2CResult)."""
    if retriever.config.triples_in_context:
        raise NotImplementedError("triples_in_context = true is not implemented")
    if t2c_result is None:
        retrieval = retrieval if retrieval is not None else retriever.retrieve(question)
        t2c_result = t2c.run(question, retrieval)
    units = [retriever.by_id[u] for u in t2c_result.units]
    result = _answer(question, units, run, effort, complete_fn)
    return result, t2c_result.units, t2c_result
