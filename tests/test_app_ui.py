"""Tests for the display helpers of the demo (src/app/ui_helpers.py, T10 UI polish).
Run: python -m unittest discover -s tests -t ."""

import unittest
from types import SimpleNamespace

from src.app import service
from src.app import ui_helpers as ui


def unit(origin):
    return SimpleNamespace(origin=origin)


def triple(a, la, b, lb, verb="gồm", via="hop", in_context=True, kind="GOM"):
    return {"from_id": a, "to_id": b, "type": kind, "from_label": la, "to_label": lb, "from_name": a.split(".")[-1],
            "to_name": b.split(".")[-1], "verb": verb, "via": via, "in_context": in_context}


class SystemChoiceTests(unittest.TestCase):
    def test_same_systems_as_the_service(self):
        self.assertEqual([code for code, _, _ in ui.SYSTEM_CHOICES], list(service.SYSTEMS))
        self.assertTrue(all(label and caption for _, label, caption in ui.SYSTEM_CHOICES))


class OriginTests(unittest.TestCase):
    def test_counts_and_summary(self):
        context = [unit("entry")] * 5 + [unit("graph")] * 4
        self.assertEqual(ui.origin_counts(context), {"vector": 5, "graph": 4})
        self.assertEqual(ui.origin_summary(context),
                         "Ngữ cảnh 9 đoạn: :blue-background[5 từ tìm kiếm vector] :orange-background[4 do đồ thị thêm vào]")
        self.assertEqual(ui.graph_summary(context), "Đồ thị thêm **4 đoạn** vào 5 đoạn tìm bằng vector.")

    def test_rag_and_llm_only(self):
        self.assertEqual(ui.origin_summary([unit("dense")] * 12), "Ngữ cảnh 12 đoạn: :blue-background[12 từ tìm kiếm vector]")
        self.assertIsNone(ui.graph_summary([unit("dense")] * 5))
        self.assertEqual(ui.origin_summary([]), "Không dùng ngữ cảnh từ quy chế.")

    def test_cypher_and_fill_badges(self):
        self.assertEqual(ui.origin_badge("cypher"), ":violet-background[Text2Cypher]")
        self.assertEqual(ui.origin_badge("vector"), ":gray-background[Lấp chỗ trống]")  # graphrag_fill's fill
        self.assertEqual(ui.origin_badge("entry"), ":blue-background[Vector]")


class CitationTests(unittest.TestCase):
    def test_badges_follow_the_citation_extractor(self):
        text = "Theo Điều 44 khoản 1 điểm a, và khoản 2 Điều 17; xem Điều 46."
        self.assertEqual(ui.mark_citations(text),
                         "Theo :blue-background[Điều 44 khoản 1 điểm a], và :blue-background[khoản 2 Điều 17]; "
                         "xem :blue-background[Điều 46].")

    def test_text_without_citation_is_unchanged(self):
        self.assertEqual(ui.mark_citations("Quy chế không quy định nội dung này."), "Quy chế không quy định nội dung này.")

    def test_bold_markup_is_kept(self):
        self.assertEqual(ui.mark_citations("**Điều 16** quy định"), "**:blue-background[Điều 16]** quy định")


class TextTests(unittest.TestCase):
    def test_shorten(self):
        self.assertEqual(ui.shorten("ngắn"), ("ngắn", False))
        short, cut = ui.shorten("từ " * 200, limit=50)
        self.assertTrue(cut and short.endswith(" …") and len(short) <= 52)

    def test_shorten_stops_before_a_table(self):
        short, cut = ui.shorten("2. Năm đào tạo\n| a | b |\n| --- | --- |")
        self.assertEqual((short, cut), ("2. Năm đào tạo …", True))

    def test_quote_keeps_numbering_and_tables(self):
        self.assertEqual(ui.quote("1. Cảnh báo\n| a | b |\n| --- | --- |"),
                         "> 1\\. Cảnh báo  \n>\n> | a | b |\n> | --- | --- |")


class GraphTests(unittest.TestCase):
    def test_dot_nodes_edges_and_styles(self):
        triples = [triple("sem.NhomDieuKien.g", "NhomDieuKien", "sem.HeQua.h", "HeQua", verb="dẫn đến", kind="DAN_DEN"),
                   triple("sem.NhomDieuKien.g", "NhomDieuKien", "sem.HeQua.h", "HeQua", verb="dẫn đến", kind="DAN_DEN"),
                   triple("sem.DieuKien.c", "DieuKien", "sem.KhaiNiem.k", "KhaiNiem", verb="kiểm trên", via="inherited",
                          kind="XET"),
                   triple("sem.KhaiNiem.x", "KhaiNiem", "sem.KhaiNiem.y", "KhaiNiem", in_context=False)]
        dot, shown, total = ui.graph_dot(triples)
        self.assertEqual((shown, total), (2, 2))  # duplicate dropped, out-of-context edge left out
        self.assertEqual(dot.count(" -> "), 2)
        self.assertIn("<B>Nhóm điều kiện</B>", dot)
        self.assertIn('fillcolor="#FFF1C2"', dot)  # HeQua
        self.assertIn('label="kiểm trên", style=dashed', dot)
        self.assertNotIn("sem.KhaiNiem.x", dot)

    def test_cap_and_escaping(self):
        triples = [triple(f"sem.KhaiNiem.a{i}", "KhaiNiem", f"sem.KhaiNiem.b{i}", "KhaiNiem") for i in range(40)]
        triples[0]["from_name"] = "a < b & c"
        dot, shown, total = ui.graph_dot(triples, max_edges=30)
        self.assertEqual((shown, total), (30, 40))
        self.assertIn("a &lt; b &amp; c", dot)

    def test_cited_and_near_edges_come_first(self):
        far = triple("sem.KhaiNiem.a", "KhaiNiem", "sem.KhaiNiem.b", "KhaiNiem")
        near = triple("sem.KhaiNiem.c", "KhaiNiem", "sem.KhaiNiem.d", "KhaiNiem")
        cited = triple("sem.HeQua.e", "HeQua", "sem.KhaiNiem.f", "KhaiNiem")
        far.update(hop=2, units=["qc3626.d40.k2"])
        near.update(hop=1, units=["qc3626.d21.k1"])
        cited.update(hop=2, units=["qc3626.d44.k1"])
        shown, total = ui.select_edges([far, near, cited], cited={"qc3626.d44.k1"}, max_edges=2)
        self.assertEqual(([t["from_id"] for t in shown], total), (["sem.HeQua.e", "sem.KhaiNiem.c"], 3))
        self.assertEqual(ui.graph_legend([far, near, cited], {"qc3626.d44.k1"}, max_edges=1),
                         ":orange-background[Hệ quả] :blue-background[Khái niệm]")
        self.assertEqual(ui.MAX_EDGES, 12)

    def test_edges_are_taken_in_turn_from_each_cited_unit(self):
        many = [triple(f"sem.NhomDieuKien.y{i}", "NhomDieuKien", f"sem.KhaiNiem.y{i}", "KhaiNiem") for i in range(5)]
        for t in many:
            t.update(hop=1, units=["qc3626.d17.k2"])
        other = triple("sem.DieuKien.c", "DieuKien", "sem.HeQua.h", "HeQua")
        other.update(hop=1, units=["qc3626.d44.k1"])
        shown, _ = ui.select_edges(many + [other], cited={"qc3626.d17.k2", "qc3626.d44.k1"}, max_edges=2)
        self.assertEqual([t["from_id"] for t in shown], ["sem.NhomDieuKien.y0", "sem.DieuKien.c"])

    def test_legend_lists_drawn_kinds_once(self):
        triples = [triple("sem.DoiTuong.a", "DoiTuong", "sem.HoatDong.b", "HoatDong"),
                   triple("sem.HeQua.c", "HeQua", "sem.KhaiNiem.d", "KhaiNiem", in_context=False)]
        self.assertEqual(ui.graph_legend(triples), ":gray-background[Đối tượng] :gray-background[Hoạt động]")


if __name__ == "__main__":
    unittest.main()
