"""Display helpers for the Streamlit demo (T10 UI polish). Pure functions, no Streamlit import, unit-tested.

Nothing here changes what a system retrieves or answers: these functions only format an AnswerView for the page
(citation badges, context origin counts, the walked-triples graph as Graphviz DOT).
"""

import re

from src.qa import citations as cit

# Sidebar: (system code, friendly label, one-line caption); the code is what service.ask() receives
SYSTEM_CHOICES = (
    ("llm_only", "Chỉ mô hình", "Không dùng quy chế, để đối chiếu"),
    ("rag_baseline", "RAG 5 đoạn", "Tìm 5 đoạn gần câu hỏi nhất"),
    ("rag_baseline_k12", "RAG 12 đoạn", "Tìm 12 đoạn gần câu hỏi nhất"),
    ("graphrag", "GraphRAG", "5 đoạn + mở rộng theo đồ thị tri thức"),
    ("graphrag_t2c", "GraphRAG + Text2Cypher", "Thêm truy vấn đồ thị cho câu đếm, liệt kê"),
    ("graphrag_c12", "GraphRAG 12 đoạn", "Không giới hạn độ dài ngữ cảnh"),
    ("graphrag_fill", "GraphRAG lấp chỗ trống", "Chỗ còn trống lấp bằng đoạn vector"),
)
SYSTEM_NAMES = {code: label for code, label, _ in SYSTEM_CHOICES}
TYPE_LABELS = {"single": "Một bước", "multi": "Nhiều bước", "conditional": "Có điều kiện",
               "out_of_scope": "Ngoài phạm vi"}

# Context origin -> (category, Streamlit background colour, label)
ORIGIN_CATEGORY = {"entry": "vector", "dense": "vector", "graph": "graph", "cypher": "cypher", "vector": "fill"}
CATEGORY_STYLE = {
    "vector": ("blue", "Vector", "từ tìm kiếm vector"),
    "graph": ("orange", "Đồ thị", "do đồ thị thêm vào"),
    "cypher": ("violet", "Text2Cypher", "từ Text2Cypher"),
    "fill": ("gray", "Lấp chỗ trống", "lấp chỗ trống bằng vector"),
}
CATEGORY_ORDER = ("vector", "graph", "cypher", "fill")

# Graph nodes: semantic label -> (Vietnamese name, fill, border); legend colours are Streamlit's nearest palette
NODE_STYLE = {
    "NhomDieuKien": ("Nhóm điều kiện", "#E3F4E6", "#6FB583", "green"),
    "DieuKien": ("Điều kiện", "#FBE6EA", "#D98A9A", "red"),
    "HeQua": ("Hệ quả", "#FFF1C2", "#D4B04A", "orange"),
    "KhaiNiem": ("Khái niệm", "#E8EFFA", "#8FAEE0", "blue"),
    "DoiTuong": ("Đối tượng", "#EEF0F3", "#A3ABB8", "gray"),
    "HoatDong": ("Hoạt động", "#EEF0F3", "#A3ABB8", "gray"),
}
OTHER_NODE = ("Khác", "#FFFFFF", "#A3ABB8", "gray")
MAX_EDGES = 12  # a denser drawing is unreadable in the right column (156 walked edges on dev-s08)
NAME_CHARS = 40
LINE_CHARS = 18


def origin_category(origin: str) -> str:
    return ORIGIN_CATEGORY.get(origin, "vector")


def origin_badge(origin: str) -> str:
    color, label, _ = CATEGORY_STYLE[origin_category(origin)]
    return f":{color}-background[{label}]"


def origin_counts(context) -> dict[str, int]:
    """Number of context units per category, in CATEGORY_ORDER, zero counts left out."""
    counts = {c: 0 for c in CATEGORY_ORDER}
    for unit in context:
        counts[origin_category(unit.origin)] += 1
    return {c: n for c, n in counts.items() if n}


def origin_summary(context) -> str:
    """One markdown line under the answer, e.g. 'Ngữ cảnh 9 đoạn: :blue-background[5 từ tìm kiếm vector] …'."""
    if not context:
        return "Không dùng ngữ cảnh từ quy chế."
    parts = [f":{CATEGORY_STYLE[c][0]}-background[{n} {CATEGORY_STYLE[c][2]}]" for c, n in origin_counts(context).items()]
    return f"Ngữ cảnh {len(context)} đoạn: " + " ".join(parts)


def graph_summary(context) -> str | None:
    """'Đồ thị thêm b đoạn vào a đoạn tìm bằng vector' when the graph added units, else None."""
    counts = origin_counts(context)
    if not counts.get("graph"):
        return None
    return f"Đồ thị thêm **{counts['graph']} đoạn** vào {counts.get('vector', 0)} đoạn tìm bằng vector."


def _citation_spans(text: str) -> list[tuple[int, int]]:
    """Spans of 'Điều X khoản Y[ điểm z]' phrases, found with the citation extractor's own patterns."""
    spans, taken = [], [False] * len(text)
    for m in cit.RE_REVERSE.finditer(text):
        spans.append((m.start(), m.end()))
        for i in range(m.start(), m.end()):
            taken[i] = True
    for m in cit.RE_FORWARD.finditer(text):
        if not taken[m.start()]:
            spans.append((m.start(), m.end()))
    return sorted(s for s in spans if "\n" not in text[s[0]:s[1]] and "[" not in text[s[0]:s[1]])


def mark_citations(answer: str) -> str:
    """The answer with each legal citation wrapped in a blue badge (Streamlit markdown, no HTML)."""
    out, last = [], 0
    for start, end in _citation_spans(answer):
        phrase = answer[start:end].rstrip(" ,")
        end = start + len(phrase)
        out += [answer[last:start], f":blue-background[{phrase}]"]
        last = end
    out.append(answer[last:])
    return "".join(out)


def shorten(text: str, limit: int = 300) -> tuple[str, bool]:
    """(text cut at a word boundary near limit + '…', whether it was cut). A table is never cut in the middle: the
    short text stops before its first row."""
    lines = text.splitlines()
    table_at = next((i for i, line in enumerate(lines) if line.lstrip().startswith("|")), None)
    head = "\n".join(lines[:table_at]) if table_at is not None else text
    if len(head) <= limit and table_at is None:
        return text, False
    if len(head) > limit:
        head = head[:limit].rsplit(" ", 1)[0]
    return head.rstrip(" ,;:\n") + " …", True


_LIST_START = re.compile(r"^(\s*)(\d+)\.(\s)")


def quote(text: str) -> str:
    """Markdown blockquote keeping the unit's line breaks; "1. …" at a line start is not turned into a list, and
    table rows stay a table."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            out.append(">")
            continue
        line = _LIST_START.sub(r"\1\2\\.\3", line)
        is_row = line.lstrip().startswith("|")
        if is_row and out and not out[-1].startswith("> |") and out[-1] != ">":
            out.append(">")  # a table needs an empty line before it
        out.append("> " + line + ("" if is_row else "  "))
    return "\n".join(out)


def _short_name(name: str) -> str:
    name = re.sub(r"\s+", " ", name).strip()
    return name if len(name) <= NAME_CHARS else name[:NAME_CHARS - 1].rstrip() + "…"


def _wrapped(name: str) -> str:
    """Node name as HTML-like label lines of at most LINE_CHARS characters (narrow nodes fit the right column)."""
    lines, line = [], ""
    for word in _short_name(name).split(" "):
        if line and len(line) + 1 + len(word) > LINE_CHARS:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    lines.append(line)
    return "<BR/>".join(_html(x) for x in lines)


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def node_kind(label: str) -> str:
    return NODE_STYLE.get(label, OTHER_NODE)[0]


def select_edges(triples: list[dict], cited: frozenset[str] | set[str] = frozenset(),
                 max_edges: int = MAX_EDGES) -> tuple[list[dict], int]:
    """The walked triples to draw and how many there are: only triples that carry a context unit, deduplicated on
    (from, type, to); triples whose source units are cited in the answer come first, taken in turn from each source
    unit, then by hop, then walk order."""
    edges, seen = [], set()
    for t in triples:
        if not t.get("in_context"):
            continue
        key = (t["from_id"], t["type"], t["to_id"])
        if key not in seen:
            seen.add(key)
            edges.append(t)
    # Round-robin over source units, so one clause with many edges (e.g. the six study years of Điều 17 khoản 2)
    # does not fill the whole drawing.
    rank, per_unit = [], {}
    for t in edges:
        units = list(t.get("units", ()))
        unit = next((u for u in units if u in cited), units[0] if units else "")
        rank.append(per_unit.get(unit, 0))
        per_unit[unit] = rank[-1] + 1
    order = sorted(range(len(edges)), key=lambda i: (not set(edges[i].get("units", ())) & set(cited), rank[i],
                                                     edges[i].get("hop", 0), i))
    return [edges[i] for i in order[:max_edges]], len(edges)


def graph_dot(triples: list[dict], cited: frozenset[str] | set[str] = frozenset(),
              max_edges: int = MAX_EDGES) -> tuple[str, int, int]:
    """Graphviz DOT of the selected walked triples (select_edges): (dot, edges shown, edges in context).
    An inherited edge is dashed."""
    shown, total = select_edges(triples, cited, max_edges)
    nodes: dict[str, tuple[str, str]] = {}
    for t in shown:
        nodes.setdefault(t["from_id"], (t["from_label"], t["from_name"]))
        nodes.setdefault(t["to_id"], (t["to_label"], t["to_name"]))
    ids = {node: f"n{i}" for i, node in enumerate(nodes)}
    lines = ["digraph G {", "  rankdir=LR; bgcolor=\"transparent\"; nodesep=0.2; ranksep=0.35;",
             "  node [shape=box, style=\"rounded,filled\", fontname=\"Helvetica\", fontsize=11, margin=\"0.15,0.08\"];",
             "  edge [fontname=\"Helvetica\", fontsize=9, color=\"#5A6880\", fontcolor=\"#3F4A5C\", arrowsize=0.7];"]
    for node, (label, name) in nodes.items():
        kind, fill, border, _ = NODE_STYLE.get(label, OTHER_NODE)
        lines.append(f"  {ids[node]} [label=<<B>{_html(kind)}</B><BR/>{_wrapped(name)}>, "
                     f"fillcolor=\"{fill}\", color=\"{border}\"];")
    for t in shown:
        style = ", style=dashed" if t.get("via") == "inherited" else ""
        lines.append(f"  {ids[t['from_id']]} -> {ids[t['to_id']]} [label=\"{_html(t['verb'])}\"{style}];")
    lines.append("}")
    return "\n".join(lines), len(shown), total


def graph_legend(triples: list[dict], cited: frozenset[str] | set[str] = frozenset(),
                 max_edges: int = MAX_EDGES) -> str:
    """Markdown badges for the node kinds that appear in the drawn graph."""
    shown, _ = select_edges(triples, cited, max_edges)
    labels = []
    for t in shown:
        for label in (t["from_label"], t["to_label"]):
            if label not in labels:
                labels.append(label)
    kinds = []
    for label in NODE_STYLE:
        if label in labels:
            kind, _, _, color = NODE_STYLE[label]
            if (kind, color) not in kinds:
                kinds.append((kind, color))
    return " ".join(f":{color}-background[{kind}]" for kind, color in kinds)
