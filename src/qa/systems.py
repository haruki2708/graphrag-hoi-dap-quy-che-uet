"""The answer systems (PLAN section 3): llm_only, rag_baseline, rag_baseline_k12 and graphrag.

All call complete("answer", SYSTEM_PROMPT, ...) with the same prompt and the same context_message; they differ only
in the units put into the context:
- rag_baseline: the top_k units of the dense index from configs/retrieval.toml (bge-m3, decision #4; top_k = 5);
- rag_baseline_k12: the same with 12 units, to separate "longer context" from "graph" (owner decision 1/12/2026);
- graphrag: the final list of src/retrieval/graph.py ([graph] table, up to 12 units; T5 PR 2).
"""

from src.llm import LLMResult, complete
from src.qa.answer import SYSTEM_PROMPT, context_message, question_message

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
