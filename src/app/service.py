"""Demo service (T8): answers one question with one of the 7 frozen systems, exactly as eval/run_eval.py does.

    from src.app import service
    res = service.build_resources(device="cuda")        # once: dense index, Neo4j session, retrievers, Text2Cypher
    view = service.ask(res, "câu hỏi", "graphrag")      # -> AnswerView

The resources are built as in eval/run_eval.py main(): DenseIndex.from_config(), one Neo4j session, one
GraphRetriever per graph system with GraphConfig.from_config() plus systems.SYSTEM_OVERRIDES, and Text2CypherRoute
on the plain [graph] config for graphrag_t2c. ask() calls the same function of src/qa/systems.py with run = 0 and
effort None (the [roles.answer] default), so an answer already produced on dev comes from the LLM cache. Nothing
here changes a system: src/qa, configs and the retrieval logic are frozen (docs/weekly/w6.md section 13).

Every question is answered on its own; the chat history in the UI is for display only. Example questions come from
the dev split only; no test file is ever read here.
"""

import dataclasses
import json
import os
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from src.qa import citations as cit
from src.qa import systems

REPO_ROOT = Path(__file__).resolve().parents[2]
UNITS_PATH = REPO_ROOT / "data" / "processed" / "qc3626_content_units.jsonl"
KG_PATH = REPO_ROOT / "data" / "processed" / "semantic" / "combined_v1.json"
DEV_QUESTIONS = REPO_ROOT / "data" / "eval" / "questions_v2_dev.jsonl"
LLM_CONFIG = REPO_ROOT / "configs" / "llm.toml"

SYSTEMS = ("llm_only", "rag_baseline", "rag_baseline_k12", "graphrag", "graphrag_t2c", "graphrag_c12",
           "graphrag_fill")
DEFAULT_SYSTEM = "graphrag"
GRAPH_SYSTEMS = ("graphrag", "graphrag_t2c", "graphrag_c12", "graphrag_fill")
SYSTEM_LABELS = {
    "llm_only": "llm_only — chỉ LLM, không có tài liệu",
    "rag_baseline": "rag_baseline — 5 đơn vị gần nhất theo vector",
    "rag_baseline_k12": "rag_baseline_k12 — 12 đơn vị gần nhất theo vector",
    "graphrag": "graphrag — vector + mở rộng đồ thị (≤ 12 đơn vị, 6.000 ký tự)",
    "graphrag_t2c": "graphrag_t2c — graphrag + Text2Cypher cho câu đếm/liệt kê",
    "graphrag_c12": "graphrag_c12 — graphrag, 12 đơn vị, không trần ký tự",
    "graphrag_fill": "graphrag_fill — graphrag, chỗ trống lấp bằng vector hạng 6 trở đi",
}
ORIGIN_LABELS = {"entry": "vector hạng 1–5 (điểm vào)", "graph": "mở rộng đồ thị",
                 "vector": "lấp chỗ trống theo vector (graphrag_fill)", "cypher": "Text2Cypher",
                 "dense": "vector"}
# Example questions shown in the sidebar: dev split only (PLAN section 6: test is run once, at T9)
EXAMPLE_IDS = ("dev-s08", "dev-m001", "dev-s04", "dev-g019", "dev-g022", "dev-m025")

# Vietnamese reading of a walked edge: (from) <verb> (to)
EDGE_VERBS = {"GOM": "gồm", "DAN_DEN": "dẫn đến", "YEU_CAU": "đòi hỏi", "XET": "kiểm trên",
              "AP_DUNG_CHO": "áp dụng cho", "LA_MOT": "là một"}
CO_VERBS = {"TINH_VAO": ("được tính vào", "không được tính vào"), "DUNG_DE": ("được dùng để", "không được dùng để")}


class AppError(Exception):
    """An error the UI shows as is: a Vietnamese message saying what to do."""


@dataclass
class Resources:
    """What a question needs; built once per device (build_resources) or by hand in tests."""
    index: object | None
    retrievers: dict
    t2c: object | None
    units: dict[str, dict]
    unit_ids: set[str]
    article_ids: set[str]
    edge_co: dict[tuple[str, str, str], bool]
    pricing: dict
    model: str
    device: str = "cuda"
    session: object | None = None
    driver: object | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def close(self) -> None:
        if self.session is not None:
            self.session.close()
        if self.driver is not None:
            self.driver.close()


@dataclass
class CitedUnit:
    unit_id: str
    heading: str
    text: str
    pages: str
    in_context: bool


@dataclass
class ContextUnit:
    position: int
    unit_id: str
    heading: str
    origin: str
    origin_label: str
    text: str


@dataclass
class AnswerView:
    system: str
    question: str
    answer: str
    cited: list[CitedUnit]
    coarse: list[tuple[str, str]]      # (article id, "Điều N. title")
    invalid: list[str]                 # cited ids that do not exist
    context: list[ContextUnit]         # empty for llm_only
    triples: list[dict] = field(default_factory=list)   # graph systems: hop, via, sentence, units, in_context, from_id,
    #   to_id, type, from_label, to_label, from_name, to_name, verb
    t2c: dict | None = None            # graphrag_t2c: routed, signals, cypher, n_rows, cypher_units, fallback, error
    model: str = ""
    from_cache: bool = False
    seconds: float = 0.0
    llm_latency_s: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0              # what the calls would cost uncached (answer + Text2Cypher)
    cost_paid_usd: float = 0.0         # new calls only (0 when every call came from the cache)


# --- Static data ------------------------------------------------------------------------------------------------

def load_units(path: Path = UNITS_PATH) -> dict[str, dict]:
    with path.open(encoding="utf-8") as f:
        return {u["id"]: u for u in (json.loads(line) for line in f if line.strip())}


def load_edge_co(path: Path = KG_PATH) -> dict[tuple[str, str, str], bool]:
    """(from, type, to) -> co of the TINH_VAO / DUNG_DE edges (the walk trace does not carry edge properties)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {(e["from"], e["type"], e["to"]): bool(e["props"]["co"]) for e in data["edges"]
            if e["type"] in CO_VERBS and "co" in e["props"]}


def answer_role() -> tuple[str, dict]:
    cfg = tomllib.loads(LLM_CONFIG.read_text(encoding="utf-8"))
    model = cfg["roles"]["answer"]["model"]
    return model, cfg["pricing"][model]


def example_questions(path: Path = DEV_QUESTIONS, ids=EXAMPLE_IDS) -> list[dict]:
    """The sidebar examples: dev questions only (file name and every record must say dev)."""
    if not path.name.endswith("_dev.jsonl"):
        raise ValueError(f"refusing to read {path.name}: examples come from the dev split only")
    with path.open(encoding="utf-8") as f:
        records = {q["id"]: q for q in (json.loads(line) for line in f if line.strip())}
    out = []
    for qid in ids:
        q = records[qid]
        if q.get("split") != "dev":
            raise ValueError(f"{qid} is not a dev question")
        out.append({"id": qid, "type": q["type"], "question": q["question"]})
    return out


# --- Building the resources ----------------------------------------------------------------------------------------

def build_resources(device: str = "cuda") -> Resources:
    """As eval/run_eval.py main(): one index, one Neo4j session, the retrievers of SYSTEM_OVERRIDES, Text2Cypher.
    Raises AppError with a Vietnamese message for the usual setup problems."""
    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env")
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise AppError("Thiếu ANTHROPIC_API_KEY. Thêm dòng ANTHROPIC_API_KEY=<khóa của bạn> vào file .env ở thư mục "
                       "gốc repo (xem .env.example), rồi tải lại trang.")
    driver, session = _connect_neo4j()  # before the model load, so a stopped Neo4j is reported at once
    try:
        index = _build_index(device)
        from src.retrieval.graph import GraphConfig, GraphRetriever
        from src.retrieval.text2cypher import Text2CypherRoute

        base = GraphConfig.from_config()
        retrievers = {s: GraphRetriever(index, session,
                                        dataclasses.replace(base, **systems.SYSTEM_OVERRIDES.get(s, {})))
                      for s in GRAPH_SYSTEMS}
        t2c_retriever = retrievers["graphrag_t2c"]
        t2c = Text2CypherRoute(driver, t2c_retriever.unit_ids, t2c_retriever.lengths, t2c_retriever.config)
    except Exception:
        session.close()
        driver.close()
        raise
    units = load_units()
    model, pricing = answer_role()
    return Resources(index=index, retrievers=retrievers, t2c=t2c, units=units, unit_ids=set(units),
                     article_ids={u["dieu_id"] for u in units.values()}, edge_co=load_edge_co(), pricing=pricing,
                     model=model, device=device, session=session, driver=driver)


def _build_index(device: str):
    from src.retrieval.dense import DenseIndex

    try:
        return DenseIndex.from_config(device=device)
    except RuntimeError as e:
        if "CUDA is not available" in str(e):
            raise AppError("Máy này không có GPU CUDA dùng được. Chọn thiết bị CPU ở thanh bên (chậm hơn; lần đầu "
                           "phải mã hóa lại 192 đơn vị).") from e
        raise
    except OSError as e:
        raise AppError("Không tải được mô hình nhúng BAAI/bge-m3. Lần chạy đầu cần mạng để tải mô hình (khoảng "
                       f"2,3 GB) về thư mục HF_HOME trong .env. Chi tiết: {e}") from e


def _connect_neo4j():
    from neo4j.exceptions import AuthError, ServiceUnavailable

    from src.kg.load_neo4j import neo4j_driver

    try:
        driver = neo4j_driver()
    except RuntimeError as e:  # missing NEO4J_* variables
        raise AppError(f"{e}. Điền NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD trong .env (xem .env.example).") from e
    try:
        driver.verify_connectivity()
    except AuthError as e:
        driver.close()
        raise AppError("Neo4j từ chối đăng nhập: kiểm tra NEO4J_USER / NEO4J_PASSWORD trong .env (mật khẩu chỉ "
                       "được đặt khi tạo CSDL lần đầu, xem README).") from e
    except (ServiceUnavailable, OSError) as e:
        driver.close()
        raise AppError("Không kết nối được Neo4j tại " + os.getenv("NEO4J_URI", "?") + ". Bật Neo4j bằng "
                       "`docker compose up -d`, đợi log có dòng `Started.`, rồi tải lại trang.") from e
    return driver, driver.session()


# --- Answering -----------------------------------------------------------------------------------------------------

def ask(res: Resources, question: str, system: str, complete_fn=None) -> AnswerView:
    """Answer one question with one system (run 0, effort from [roles.answer]); complete_fn is for tests."""
    question = question.strip()
    if system not in SYSTEMS:
        raise ValueError(f"unknown system {system!r}")
    if not question:
        raise AppError("Câu hỏi đang trống.")
    kwargs = {"complete_fn": complete_fn} if complete_fn else {}
    t0 = time.perf_counter()
    with res.lock:  # one Neo4j session and one model per resource set
        try:
            result, items, trace, t2c_result = _run(res, question, system, kwargs)
        except Exception as e:
            from src.llm import LLMError

            if isinstance(e, LLMError):
                raise AppError(f"Gọi mô hình trả lời thất bại (HTTP {e.http_code}). Kiểm tra ANTHROPIC_API_KEY, "
                               "kết nối mạng và hạn mức tài khoản, rồi hỏi lại.") from e
            from neo4j.exceptions import ServiceUnavailable

            if isinstance(e, ServiceUnavailable):
                raise AppError("Mất kết nối Neo4j. Bật lại bằng `docker compose up -d` rồi tải lại trang.") from e
            raise
    seconds = time.perf_counter() - t0
    return _view(res, question, system, result, items, trace, t2c_result, seconds)


def _run(res: Resources, question: str, system: str, kwargs: dict):
    """The same calls as eval/run_eval.py evaluate(); returns (LLMResult, [(unit, origin)], trace, T2CResult)."""
    trace = t2c_result = None
    if system == "llm_only":
        result, _ = systems.llm_only(question, run=0, **kwargs)
        items = []
    elif system in ("rag_baseline", "rag_baseline_k12"):
        fn = systems.rag_baseline if system == "rag_baseline" else systems.rag_baseline_k12
        result, retrieved = fn(question, res.index, run=0, **kwargs)
        k = res.index.top_k if system == "rag_baseline" else systems.K12
        items = [(u, "dense") for u in retrieved[:k]]
    elif system == "graphrag_t2c":
        retriever = res.retrievers[system]
        retrieval = retriever.retrieve(question)
        t2c_result = res.t2c.run(question, retrieval)
        result, units, _ = systems.graphrag_t2c(question, retriever, res.t2c, run=0, t2c_result=t2c_result, **kwargs)
        items = [(r["unit"], r["origin"]) for r in t2c_result.ranked]
        trace = retrieval.record()
        if [u for u, _ in items] != units:
            raise AssertionError("context list differs from the Text2Cypher list")
    else:
        retriever = res.retrievers[system]
        retrieval = retriever.retrieve(question)
        result, units, _ = systems.graphrag(question, retriever, run=0, retrieval=retrieval, **kwargs)
        items = [(r["unit"], r["origin"]) for r in retrieval.ranked]
        trace = retrieval.record()
        if [u for u, _ in items] != units:
            raise AssertionError("context list differs from the retrieval list")
    return result, items, trace, t2c_result


def _pages(unit: dict) -> str:
    a, b = unit.get("page_start"), unit.get("page_end")
    if a is None:
        return ""
    return f"tr. {a}" if a == b or b is None else f"tr. {a}–{b}"


def node_name(node_id: str, names: dict[str, str]) -> str:
    if node_id in names:
        return names[node_id]
    parts = node_id.split(".")
    return ".".join(parts[2:]) if len(parts) > 2 else node_id


def node_label(node_id: str) -> str:
    """Semantic label of a node id ("sem.DieuKien.…" -> "DieuKien")."""
    parts = node_id.split(".")
    return parts[1] if len(parts) > 1 and parts[0] == "sem" else ""


def edge_verb(t: dict, edge_co: dict) -> str:
    """The Vietnamese verb of a walked edge, as used in triple_sentence (and as the graph's edge label)."""
    kind = t["type"]
    if kind == "GIAO_QUY_DINH":
        return "giao quy định cho"
    if kind in CO_VERBS:
        co = edge_co.get((t["from"], kind, t["to"]), True)
        return CO_VERBS[kind][0 if co else 1]
    return EDGE_VERBS.get(kind, kind)


def triple_sentence(t: dict, names: dict[str, str], edge_co: dict) -> str:
    a, b, kind = node_name(t["from"], names), node_name(t["to"], names), t["type"]
    if kind == "GIAO_QUY_DINH":
        return f"«{a}» giao cho «{b}» quy định"
    return f"«{a}» {edge_verb(t, edge_co)} «{b}»"


def _cost(tokens_in: int, tokens_out: int, pricing: dict) -> float:
    return (tokens_in * pricing["input_per_mtok"] + tokens_out * pricing["output_per_mtok"]) / 1e6


def _view(res, question, system, result, items, trace, t2c_result, seconds) -> AnswerView:
    cited, coarse, invalid = cit.citations(result.text, res.unit_ids, res.article_ids)
    in_context = {u for u, _ in items}
    view = AnswerView(
        system=system, question=question, answer=result.text,
        cited=[CitedUnit(u, res.units[u]["heading"], res.units[u]["text"], _pages(res.units[u]), u in in_context)
               for u in cited],
        coarse=[(a, _article_title(res, a)) for a in coarse], invalid=invalid,
        context=[ContextUnit(i, u, res.units[u]["heading"], o, ORIGIN_LABELS.get(o, o), res.units[u]["text"])
                 for i, (u, o) in enumerate(items, start=1)],
        model=result.model_served or result.model_requested, from_cache=result.from_cache, seconds=seconds,
        llm_latency_s=result.latency_s or 0.0, input_tokens=result.input_tokens or 0,
        output_tokens=result.output_tokens or 0)
    calls = [(result.input_tokens or 0, result.output_tokens or 0, result.from_cache)]
    if trace is not None:
        names = trace.get("names", {})
        # T10: the node ids, labels, names and edge verb are added for the graph drawing (display only)
        view.triples = [{"hop": t["hop"], "via": t["via"], "sentence": triple_sentence(t, names, res.edge_co),
                         "units": t["units"], "in_context": bool(set(t["units"]) & in_context),
                         "from_id": t["from"], "to_id": t["to"], "type": t["type"],
                         "from_label": node_label(t["from"]), "to_label": node_label(t["to"]),
                         "from_name": node_name(t["from"], names), "to_name": node_name(t["to"], names),
                         "verb": edge_verb(t, res.edge_co)}
                        for t in trace.get("triples", [])]
    if t2c_result is not None:
        rec = t2c_result.record()
        view.t2c = {k: rec[k] for k in ("routed", "signals", "cypher", "n_rows", "cypher_units", "fallback", "error")}
        calls += [(c["input_tokens"] or 0, c["output_tokens"] or 0, c["from_cache"]) for c in rec["llm_calls"]]
    view.cost_usd = round(sum(_cost(i, o, res.pricing) for i, o, _ in calls), 6)
    view.cost_paid_usd = round(sum(_cost(i, o, res.pricing) for i, o, cached in calls if not cached), 6)
    return view


def _article_title(res: Resources, article_id: str) -> str:
    for u in res.units.values():
        if u["dieu_id"] == article_id:
            return f"Điều {u['dieu_number']}. {u['dieu_title']}"
    return article_id
