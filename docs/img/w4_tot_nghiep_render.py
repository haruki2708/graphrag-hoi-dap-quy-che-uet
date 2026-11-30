"""Render the T4 graduation subgraph (same pattern as w4.md 7.3 'Ảnh 1') from combined_v1.json with Graphviz."""
import json, sys, textwrap, collections, subprocess
from pathlib import Path
REPO = Path(sys.argv[1]); OUT = Path(sys.argv[2])
d = json.load(open(REPO / "data/processed/semantic/combined_v1.json", encoding="utf-8"))
nodes = {n["id"]: n for n in d["nodes"]}
out = collections.defaultdict(list)
for e in d["edges"]: out[e["from"]].append(e)
lab = lambda i: nodes[i]["labels"][0]
H = "sem.HoatDong.xet_cong_nhan_tot_nghiep"
E = {}  # (from,type,to) -> edge
def add(e): E[(e["from"], e["type"], e["to"])] = e
# p1
for e in out[H]:
    if e["type"] in ("YEU_CAU", "AP_DUNG_CHO"): add(e)
roots = [e["to"] for e in out[H] if e["type"] == "YEU_CAU" and lab(e["to"]) == "NhomDieuKien"]
# p2: root -GOM*0..3-> x -[GOM|DAN_DEN|AP_DUNG_CHO|GIAO_QUY_DINH]-> y ; p3: root -GOM*1..3-> (DieuKien) -XET-> z
for r in roots:
    frontier = [(r, [])]
    for depth in range(0, 4):
        nxt = []
        for x, path in frontier:
            for e in out[x]:
                if e["type"] in ("GOM", "DAN_DEN", "AP_DUNG_CHO", "GIAO_QUY_DINH"):
                    for pe in path: add(pe)
                    add(e)
                if e["type"] == "GOM":
                    np_ = path + [e]
                    if lab(e["to"]) == "DieuKien":
                        for e2 in out[e["to"]]:
                            if e2["type"] == "XET":
                                for pe in np_: add(pe)
                                add(e2)
                    nxt.append((e["to"], np_))
        frontier = nxt
    # root edges of p2/p3 include the YEU_CAU edge, already in p1
N = {H} | {a for a, _, _ in E} | {b for _, _, b in E}
cnt_n = collections.Counter(lab(i) for i in N); cnt_e = collections.Counter(t for _, t, _ in E)
print(len(N), "nodes", dict(cnt_n)); print(len(E), "edges", dict(cnt_e))
assert len(N) == 38 and len(E) == 41, "subgraph differs from Neo4j screenshot (38/41)"

COL = {"HoatDong": "#8FA86B", "NhomDieuKien": "#8BE07A", "DieuKien": "#E3A6AF", "HeQua": "#F5A9F0",
       "KhaiNiem": "#F7C27A", "DoiTuong": "#D9BE45"}
def fmt_num(v): return ("%g" % v).replace(".", ",")
def label(i):
    n = nodes[i]; p = n["props"]; L = lab(i)
    lines = textwrap.wrap(p["ten"], 30)
    extra = []
    if L == "NhomDieuKien": extra.append(p.get("ket_hop", ""))
    if L == "DieuKien":
        lo, hi = p.get("min"), p.get("max")
        if lo is not None or hi is not None:
            s = ""
            if lo is not None: s += ("[" if p.get("min_incl") else "(") + fmt_num(lo)
            else: s += "(−∞"
            s += "; "
            if hi is not None: s += fmt_num(hi) + ("]" if p.get("max_incl") else ")")
            else: s += "+∞)"
            if p.get("thang"): s += " " + p["thang"]
            extra.append(s)
        if p.get("phu_dinh"): extra.append("phu_dinh")
    if L in ("NhomDieuKien", "HoatDong"):
        src = sorted({s.replace("qc3626.", "") for s in p.get("nguon", [])})
        extra.append(", ".join(src[:4]))
    body = "<BR/>".join(x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") for x in lines)
    ex = "".join(f'<BR/><FONT POINT-SIZE="9" COLOR="#333333">{x}</FONT>' for x in extra if x)
    return f'<<FONT POINT-SIZE="8" COLOR="#555555">{L}</FONT><BR/>{body}{ex}>'
dot = ['digraph G {', 'graph [rankdir=LR, splines=true, nodesep=0.18, ranksep=0.55, fontname="DejaVu Sans", dpi=160, pad=0.2,',
       'label=<<B>Đồ thị con: thủ tục "xét công nhận tốt nghiệp" (QĐ 3626, Điều 46–47)</B><BR/><FONT POINT-SIZE="10">Lớp ngữ nghĩa sau gộp (combined_v1.json), 38 nút / 41 cạnh — khớp truy vấn trên Neo4j ngày 1/12/2026</FONT>>, labelloc=t, fontsize=14];',
       'node [shape=box, style="rounded,filled", fontname="DejaVu Sans", fontsize=10, color="#666666", penwidth=0.8, margin="0.08,0.04"];',
       'edge [fontname="DejaVu Sans", fontsize=8, color="#888888", fontcolor="#444444", arrowsize=0.6];']
ids = {i: f"n{k}" for k, i in enumerate(sorted(N))}
for i in sorted(N):
    shape = ', shape=ellipse' if lab(i) == "HoatDong" else ''
    pen = ', penwidth=2' if lab(i) in ("HoatDong",) else ''
    dot.append(f'{ids[i]} [label={label(i)}, fillcolor="{COL[lab(i)]}"{shape}{pen}];')
for (a, t, b), e in sorted(E.items()):
    lb = t
    if t in ("TINH_VAO", "DUNG_DE") and "co" in e["props"]: lb += f" co={e['props']['co']}"
    style = ', style=dashed' if t in ("AP_DUNG_CHO", "GIAO_QUY_DINH") else ''
    dot.append(f'{ids[a]} -> {ids[b]} [label="{lb}"{style}];')
dot.append("}")
src = OUT.with_suffix(".dot"); src.write_text("\n".join(dot), encoding="utf-8")
subprocess.run(["dot", "-Tpng", str(src), "-o", str(OUT)], check=True)
subprocess.run(["dot", "-Tsvg", str(src), "-o", str(OUT.with_suffix(".svg"))], check=True)
print("wrote", OUT)
