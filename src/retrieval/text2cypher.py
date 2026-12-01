"""Text2Cypher for counting/listing questions (T5 PR 3; owner decisions of 1/12/2026).

    from src.retrieval.text2cypher import Text2CypherRoute
    t2c = Text2CypherRoute(driver)                     # [text2cypher] of configs/retrieval.toml, role "text2cypher"
    result = t2c.run(question, graph_retrieval)        # graph_retrieval: GraphRetriever.retrieve(question)
    result.units                                       # final context units

Flow:
1. Router: a question goes to Text2Cypher when one of the [text2cypher] routes (regex) matches; otherwise the final
   list of the graph retrieval is used unchanged.
2. Cypher generation: neo4j-graphrag's Text2CypherRetriever (1.24.0) with a fixed schema summary and three examples
   (one of them QUERY7), through CompleteLLM, an LLMInterface adapter around src.llm.complete (role "text2cypher",
   disk cache). Not used from the package: the GraphRAG class and AnthropicLLM (PLAN #1).
3. Write protection, three layers: (a) CompleteLLM refuses a reply whose Cypher contains a write clause or CALL,
   before anything is sent to Neo4j; (b) the package runs EXPLAIN and refuses a query whose type is not read-only;
   (c) the package runs the query with READ routing.
4. Unit ids found in the rows (any value that is a qc3626 source id, or a list of them) are mapped to :DonViNoiDung
   (point -> clause), deduplicated, the entry units are removed, at most max_units are kept.
5. Final list: the 5 entry units -> the Cypher units -> the graph expansion units, within the [graph] caps
   (max_units units, max_chars characters). The Cypher rows themselves are not given to the LLM.
6. Fallback: any error (LLM, refusal, Cypher error) or no unit in the rows -> the graph retrieval list unchanged; the
   reason is logged and recorded.
"""

import logging
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from neo4j_graphrag.llm import LLMInterface
from neo4j_graphrag.llm.types import LLMResponse
from neo4j_graphrag.retrievers import Text2CypherRetriever
from neo4j_graphrag.retrievers.text2cypher import extract_cypher

from src.llm import complete
from src.retrieval.graph import to_unit

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
RETRIEVAL_CONFIG = REPO_ROOT / "configs" / "retrieval.toml"
ROLE = "text2cypher"
SOURCE_ID = re.compile(r"^qc3626\.d\d+")

# --- Write guard (layer a) --------------------------------------------------------------------------------------
WRITE_CLAUSES = re.compile(r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|FOREACH|LOAD\s+CSV|CALL|USE|ALTER|"
                           r"GRANT|DENY|REVOKE|START|STOP|TERMINATE)\b", re.IGNORECASE)
_STRINGS = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`[^`]*`")
_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)


class WriteQueryRefused(Exception):
    """The generated Cypher contains a write clause, a procedure call or several statements."""


def assert_read_only(cypher: str) -> None:
    """Refuse write clauses and CALL outside string literals and comments, and more than one statement."""
    code = _COMMENTS.sub(" ", _STRINGS.sub("''", cypher))
    found = WRITE_CLAUSES.search(code)
    if found:
        raise WriteQueryRefused(f"write or procedure clause {found.group(0).upper()!r} in generated Cypher")
    if ";" in code.strip().rstrip(";"):
        raise WriteQueryRefused("more than one statement in generated Cypher")


# --- Prompt -----------------------------------------------------------------------------------------------------
SYSTEM = ("You translate questions about a Vietnamese university regulation into one read-only Cypher query for "
          "Neo4j 5. Reply with the Cypher query only.")

PROMPT = """Task: write ONE read-only Cypher query (Neo4j 5) that answers the question from the graph below.

Schema:
{schema}

Rules:
- Read only: MATCH, OPTIONAL MATCH, WHERE, WITH, UNWIND, RETURN, ORDER BY, LIMIT. Never CREATE, MERGE, SET, DELETE,
  REMOVE, DROP, CALL or LOAD CSV. No parameters ($x): write values as literals.
- Every row MUST have a column named nguon: the list of source ids (qc3626.dX, qc3626.dX.kY or qc3626.dX.kY.z) the
  row comes from, taken from the nguon property of the edges used or from (node)-[:NGUON]->(s) as s.id.
- Node names (ten) are Vietnamese, lower case, as in the name lists. Use the exact name when it is in a list;
  otherwise match with toLower(n.ten) CONTAINS "<key word>".
- Consequence inheritance: a group r has the DAN_DEN / GIAO_QUY_DINH of itself or of an ancestor h reached through
  GOM when every group on the path except r has ket_hop = "OR": MATCH p = (h:NhomDieuKien)-[:GOM*0..]->(r) ...
  WHERE all(x IN nodes(p)[..-1] WHERE x.ket_hop = "OR"). An AND ancestor blocks it.
- Add LIMIT 50.

Examples:
{examples}

Question: {query_text}
Cypher query:"""

SCHEMA_SUMMARY = """Node labels (all have id, ten, nguon = list of source ids):
- KhaiNiem: concept or quantity; loai in [dai_luong, loai_hoc_phan, muc_phan_loai, khac]; dinh_nghia; gia_tri;
  thang and thu_tu for ordered levels (e.g. "năm thứ hai" thang "nam_dao_tao" thu_tu 2).
- DoiTuong: person, unit or programme; loai in [nguoi, chuc_danh, don_vi, chuong_trinh, hinh_thuc, van_bang].
- HoatDong: a procedure; mo_ta.
- NhomDieuKien: an "if ... then" group; ket_hop in [AND, OR]; mo_ta.
- DieuKien: an atomic condition; mo_ta; numeric range min, max, min_incl, max_incl; thang in [thang_10, thang_4,
  tin_chi, ty_le, nam_dao_tao, diem_chu, hoc_luc, hang_tot_nghiep, bac_ngoai_ngu]; phu_dinh (negated).
- HeQua: consequence; loai in [trang_thai, quyen_loi, nghia_vu, che_tai, gioi_han]; mo_ta.
- Dieu, Khoan, Diem: regulation units (article, clause, point); id like qc3626.d44, qc3626.d44.k1, qc3626.d44.k1.a.
Edges (every semantic edge has nguon = list of source ids):
- (NhomDieuKien)-[:GOM]->(DieuKien|NhomDieuKien): members of a group.
- (NhomDieuKien)-[:DAN_DEN]->(HeQua|KhaiNiem): the group leads to a consequence or a level.
- (HoatDong)-[:YEU_CAU]->(NhomDieuKien): the procedure requires the group.
- (DieuKien)-[:XET]->(KhaiNiem|HeQua): what the condition checks.
- (NhomDieuKien|HeQua|HoatDong)-[:AP_DUNG_CHO]->(DoiTuong): scope.
- (KhaiNiem)-[:LA_MOT]->(KhaiNiem), (DoiTuong)-[:LA_MOT]->(DoiTuong): subtype or level -> parent.
- (KhaiNiem)-[:TINH_VAO {{co: true|false, boi_canh: null or a HoatDong id}}]->(KhaiNiem): counted (co) or not in a
  quantity; boi_canh null = general rule.
- (KhaiNiem)-[:DUNG_DE {{co}}]->(HoatDong): the quantity is (not) used for the procedure.
- (HoatDong|NhomDieuKien|KhaiNiem|DieuKien)-[:GIAO_QUY_DINH {{noi_dung}}]->(DoiTuong): delegated to.
- (any semantic node)-[:NGUON]->(Dieu|Khoan|Diem): where it is stated.
HoatDong names: {hoat_dong}
HeQua names: {he_qua}
KhaiNiem names (dai_luong, loai_hoc_phan): {khai_niem}
DoiTuong names: {doi_tuong}"""

NAME_LISTS = {
    "hoat_dong": "MATCH (n:HoatDong) RETURN n.ten AS ten ORDER BY ten",
    "he_qua": "MATCH (n:HeQua) RETURN n.ten AS ten ORDER BY ten",
    "khai_niem": "MATCH (n:KhaiNiem) WHERE n.loai IN ['dai_luong', 'loai_hoc_phan'] RETURN n.ten AS ten ORDER BY ten",
    "doi_tuong": "MATCH (n:DoiTuong) RETURN n.ten AS ten ORDER BY ten",
}

# Example 1 is QUERY7 (schema 2.4) with literals: it is the solution of dev-s08 (noted in docs/weekly/w5.md).
EXAMPLES = [
    """Question: SV chương trình chất lượng cao tích lũy 50 tín chỉ, TBC tích lũy 1,35 có bị cảnh báo học vụ không?
Cypher query:
MATCH (r1:NhomDieuKien)-[:AP_DUNG_CHO]->(:DoiTuong {ten: "chương trình đào tạo chất lượng cao"}),
      (r1)-[:GOM]->(c1:DieuKien)-[:XET]->(:KhaiNiem {ten: "số tín chỉ tích lũy"}),
      (r1)-[:DAN_DEN]->(nam:KhaiNiem {loai: "muc_phan_loai", thang: "nam_dao_tao"})
WHERE (c1.min IS NULL OR 50 > c1.min OR (c1.min_incl AND 50 = c1.min))
  AND (c1.max IS NULL OR 50 < c1.max OR (c1.max_incl AND 50 = c1.max))
MATCH (r2:NhomDieuKien)-[:GOM]->(cn:DieuKien {thang: "nam_dao_tao"}),
      (r2)-[:GOM]->(c2:DieuKien)-[:XET]->(:KhaiNiem {ten: "điểm trung bình chung tích lũy"})
WHERE (cn.min IS NULL OR nam.thu_tu > cn.min OR (cn.min_incl AND nam.thu_tu = cn.min))
  AND (cn.max IS NULL OR nam.thu_tu < cn.max OR (cn.max_incl AND nam.thu_tu = cn.max))
  AND c2.max IS NOT NULL AND (1.35 < c2.max OR (c2.max_incl AND 1.35 = c2.max))
MATCH inh = (h:NhomDieuKien)-[:GOM*0..]->(r2), (h)-[:DAN_DEN]->(hq:HeQua)
WHERE all(x IN nodes(inh)[..-1] WHERE x.ket_hop = "OR")
OPTIONAL MATCH dq = (p:NhomDieuKien)-[:GOM*0..]->(r2), (p)-[g:GIAO_QUY_DINH]->(ai:DoiTuong)
  WHERE all(x IN nodes(dq)[..-1] WHERE x.ket_hop = "OR")
MATCH (r1)-[:NGUON]->(s1), (r2)-[:NGUON]->(s2)
RETURN nam.ten AS nam, c2.max AS nguong, hq.ten AS he_qua, g.noi_dung AS giao_quyen, ai.ten AS giao_cho,
       [s1.id, s2.id] AS nguon
LIMIT 50""",
    """Question: Để chuyển sang học ngành khác, sinh viên cần những điều kiện gì?
Cypher query:
MATCH (:HoatDong {ten: "chuyển sang học ngành khác"})-[:YEU_CAU]->(g:NhomDieuKien)
MATCH (g)-[:GOM*0..]->(n:NhomDieuKien)-[:GOM]->(dk:DieuKien)
OPTIONAL MATCH (dk)-[:NGUON]->(s)
RETURN n.id AS nhom, n.ket_hop AS ket_hop, dk.mo_ta AS dieu_kien, collect(DISTINCT s.id) AS nguon
LIMIT 50""",
    """Question: Có bao nhiêu loại học phần không được tính vào số tín chỉ tích lũy khi xếp năm đào tạo?
Cypher query:
MATCH (hp:KhaiNiem)-[t:TINH_VAO {co: false}]->(:KhaiNiem {ten: "số tín chỉ tích lũy"})
WHERE t.boi_canh = "sem.HoatDong.xep_nam_dao_tao"
RETURN hp.ten AS hoc_phan, t.nguon AS nguon
LIMIT 50""",
]


def build_schema(driver) -> str:
    """The schema summary with the name lists read from the graph (one read query per list)."""
    names = {}
    for key, query in NAME_LISTS.items():
        records, _, _ = driver.execute_query(query)
        names[key] = "; ".join(r["ten"] for r in records)
    return SCHEMA_SUMMARY.format(**names)


# --- LLM adapter --------------------------------------------------------------------------------------------------
class CompleteLLM(LLMInterface):
    """LLMInterface for Text2CypherRetriever on top of src.llm.complete (role text2cypher, cached).
    Refuses (WriteQueryRefused) a reply whose Cypher is not read-only, so it never reaches Neo4j."""

    def __init__(self, complete_fn=complete, role: str = ROLE, run: int = 0):
        super().__init__(model_name=role)
        self.complete_fn, self.role, self.run = complete_fn, role, run
        self.calls: list[dict] = []

    def invoke(self, input: str, message_history=None, system_instruction: str | None = None) -> LLMResponse:
        result = self.complete_fn(self.role, system_instruction or SYSTEM, [{"role": "user", "content": input}],
                                  run=self.run)
        self.calls.append({"from_cache": result.from_cache, "input_tokens": result.input_tokens,
                           "output_tokens": result.output_tokens, "model_served": result.model_served,
                           "truncated": result.truncated})
        assert_read_only(extract_cypher(result.text))
        return LLMResponse(content=result.text)

    async def ainvoke(self, input: str, message_history=None, system_instruction: str | None = None) -> LLMResponse:
        raise NotImplementedError("CompleteLLM is synchronous")


# --- Router, units, merge -------------------------------------------------------------------------------------
@dataclass(frozen=True)
class T2CConfig:
    max_units: int
    max_sample_rows: int
    routes: tuple[tuple[str, str], ...]

    @classmethod
    def from_config(cls, path: Path = RETRIEVAL_CONFIG) -> "T2CConfig":
        with open(path, "rb") as f:
            table = tomllib.load(f)["text2cypher"]
        return cls(int(table["max_units"]), int(table["max_sample_rows"]),
                   tuple((r["name"], r["pattern"]) for r in table["routes"]))


def route(question: str, cfg: T2CConfig) -> list[str]:
    """Names of the routes whose pattern matches the question (empty: not routed)."""
    return [name for name, pattern in cfg.routes if re.search(pattern, question, re.IGNORECASE)]


def _source_ids(value) -> list[str]:
    if isinstance(value, str):
        return [value] if SOURCE_ID.match(value) else []
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _source_ids(v)]
    return []


def units_from_rows(rows: list[dict], unit_ids: set[str], exclude: set[str], limit: int) -> list[str]:
    """Unit ids found in the rows (first appearance order), mapped to :DonViNoiDung, minus exclude, at most limit."""
    out: list[str] = []
    for row in rows:
        for value in row.values():
            for sid in _source_ids(value):
                unit = to_unit(sid, unit_ids)
                if unit and unit not in exclude and unit not in out:
                    out.append(unit)
    return out[:limit]


def merge_units(ranked: list[dict], cypher_units: list[str], lengths: dict[str, int], max_units: int,
                max_chars: int | None) -> list[dict]:
    """Entry units of the graph list -> Cypher units -> graph expansion units, within max_units and max_chars
    (entry units always kept, as in rank_units)."""
    final = [dict(r) for r in ranked if r["origin"] == "entry"]
    chars = sum(lengths[r["unit"]] for r in final)
    present = {r["unit"] for r in final}
    candidates = [{"unit": u, "origin": "cypher"} for u in cypher_units] + \
                 [dict(r) for r in ranked if r["origin"] != "entry"]
    for item in candidates:
        if len(final) >= max_units:
            break
        if item["unit"] in present or (max_chars is not None and chars + lengths[item["unit"]] > max_chars):
            continue
        final.append(item)
        present.add(item["unit"])
        chars += lengths[item["unit"]]
    return final


@dataclass
class T2CResult:
    question: str
    signals: list[str]
    units: list[str]
    ranked: list[dict]
    cypher: str | None = None
    n_rows: int | None = None
    sample_rows: list[dict] = field(default_factory=list)
    cypher_units: list[str] = field(default_factory=list)
    error: str | None = None
    fallback: str | None = None      # why the graph list was used unchanged (None: Cypher units were added)
    llm_calls: list[dict] = field(default_factory=list)

    @property
    def routed(self) -> bool:
        return bool(self.signals)

    def record(self) -> dict:
        return {"routed": self.routed, "signals": self.signals, "cypher": self.cypher, "n_rows": self.n_rows,
                "sample_rows": self.sample_rows, "cypher_units": self.cypher_units, "error": self.error,
                "fallback": self.fallback, "units": self.units, "ranked": self.ranked, "llm_calls": self.llm_calls}


def _plain(value):
    """Row values made JSON-safe (nodes and relationships become dicts, other objects strings)."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if hasattr(value, "items"):
        return {k: _plain(v) for k, v in dict(value.items()).items()}
    return str(value)


class Text2CypherRoute:
    def __init__(self, driver, unit_ids: set[str], lengths: dict[str, int], graph_cfg, cfg: T2CConfig | None = None,
                 complete_fn=complete, schema: str | None = None):
        """driver: neo4j.Driver; unit_ids/lengths: the 192 content units and their text lengths; graph_cfg: the
        GraphConfig whose max_units/max_chars cap the final list. schema: given in tests, else read from the graph."""
        self.cfg = cfg or T2CConfig.from_config()
        self.graph_cfg, self.unit_ids, self.lengths = graph_cfg, unit_ids, lengths
        self.llm = CompleteLLM(complete_fn)
        self.schema = schema if schema is not None else build_schema(driver)
        self.retriever = Text2CypherRetriever(driver=driver, llm=self.llm, neo4j_schema=self.schema,
                                              examples=EXAMPLES, custom_prompt=PROMPT)

    def run(self, question: str, retrieval) -> T2CResult:
        """retrieval: the GraphRetrieval of the question (src/retrieval/graph.py)."""
        signals = route(question, self.cfg)
        out = T2CResult(question, signals, list(retrieval.units), [dict(r) for r in retrieval.ranked])
        if not signals:
            out.fallback = "not routed"
            return out
        n_calls = len(self.llm.calls)
        try:
            raw = self.retriever.get_search_results(question)
            out.cypher = (raw.metadata.get("cypher") or "").strip() if raw.metadata else None
            rows = [_plain(r.data() if hasattr(r, "data") else dict(r)) for r in raw.records]
        except Exception as e:  # LLM error, refused write, Cypher error: fall back to the graph list
            out.error = f"{type(e).__name__}: {e}"[:500]
            out.fallback = "error"
            log.warning("text2cypher fallback (error) for %r: %s", question, out.error)
            return out
        finally:
            out.llm_calls = self.llm.calls[n_calls:]
        out.n_rows = len(rows)
        out.sample_rows = rows[: self.cfg.max_sample_rows]
        entry = {r["unit"] for r in retrieval.ranked if r["origin"] == "entry"}
        out.cypher_units = units_from_rows(rows, self.unit_ids, entry, self.cfg.max_units)
        if not out.cypher_units:
            out.fallback = "empty result" if not rows else "no new unit in result"
            log.warning("text2cypher fallback (%s) for %r", out.fallback, question)
            return out
        out.ranked = merge_units(retrieval.ranked, out.cypher_units, self.lengths, self.graph_cfg.max_units,
                                 self.graph_cfg.max_chars)
        out.units = [r["unit"] for r in out.ranked]
        return out

    def metadata(self) -> dict:
        return {"config": {"max_units": self.cfg.max_units, "max_sample_rows": self.cfg.max_sample_rows,
                           "routes": [{"name": n, "pattern": p} for n, p in self.cfg.routes]},
                "role": ROLE, "system": SYSTEM, "prompt_template": PROMPT, "schema": self.schema,
                "examples": EXAMPLES, "package": "neo4j-graphrag Text2CypherRetriever (1.24.0)"}
