"""Keyword search for the test source_ids audit (docs/weekly/w7.md section 10). Text search only: no retrieval
system, no embedding, no LLM is run on the test questions.

    python eval/audit_test_sources.py

For each test question, KEYWORDS lists the main points of the reference answer, each with keyword regexes taken
from the answer. A unit (data/processed/qc3626_content_units.jsonl) that is not already in the question's
source_ids is printed when its text matches every regex of a point (case-insensitive), with a short snippet around
the first match. The printed candidates are then judged by hand against the audit rule (same fact as the point).
"""

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UNITS_PATH = REPO_ROOT / "data" / "processed" / "qc3626_content_units.jsonl"
TEST_PATH = REPO_ROOT / "data" / "eval" / "questions_v2_test.jsonl"
SNIPPET = 90

# question id -> [(main point, [regex, ...]), ...]; regexes from the wording of the reference answer
KEYWORDS = {
    "test-001": [("công nhận, chuyển đổi trước khi bắt đầu chương trình mới", [r"lập hồ sơ sinh viên"]),
                 ("", [r"chuyển đổi", r"trước khi bắt đầu"])],
    "test-002": [("kết quả học kỳ phụ tính vào học kỳ chính trước", [r"học kỳ phụ", r"học kỳ chính"])],
    "test-003": [("đơn vị được ban hành quy định chi tiết, không trái quy chế", [r"không (được )?trái"]),
                 ("", [r"quy định cụ thể", r"đặc thù"])],
    "test-004": [("thủ trưởng quy định phương thức tổ chức của cố vấn học tập", [r"cố vấn học tập"])],
    "test-005": [("trách nhiệm của cố vấn học tập", [r"cố vấn học tập"]), ("", [r"giảm sút"])],
    "test-006": [("điểm kết thúc bắt buộc, không dưới 60%", [r"60\s?%"]),
                 ("điều kiện dự thi: điểm bộ phận > 0, học phí", [r"học phí", r"dự thi"]),
                 ("", [r"lớn hơn (0|không)"])],
    "test-007": [("thủ trưởng quy định điều kiện đăng ký khóa luận", [r"đăng ký", r"(khóa|khoá) luận"]),
                 ("tóm tắt bằng ngoại ngữ ít nhất 2 trang", [r"tóm tắt", r"ngoại ngữ"]), ("", [r"nhận đề tài"])],
    "test-008": [("thông báo chương trình, chuẩn đầu ra đầu khóa", [r"đầu (khóa|khoá)"]),
                 ("công khai quy chế chậm nhất 45 ngày", [r"45 ngày"])],
    "test-009": [("học phần chung chỉ tích lũy một lần", [r"một lần", r"tích lũy"]),
                 ("hạng tốt nghiệp chương trình thứ hai", [r"hạng tốt nghiệp", r"thứ hai"])],
    "test-010": [("văn bằng thứ hai cho người đã có bằng đại học, vừa làm vừa học", [r"văn bằng thứ hai"]),
                 ("vừa làm vừa học áp dụng cho chương trình chuẩn", [r"vừa làm vừa học", r"chuẩn"])],
    "test-011": [("chỉ nghỉ lên lớp sau khi giảng viên nhận giấy báo", [r"giấy báo"]), ("", [r"rút"])],
    "test-012": [("khuyết tật: miễn thực hành hoặc nội dung đặc thù GDTC", [r"khuyết tật"]),
                 ("", [r"cấp huyện"])],
    "test-013": [("không là năm thứ nhất hoặc năm cuối", [r"năm thứ nhất hoặc năm cuối"]),
                 ("TBC các học phần từ 2,50", [r"2,50"])],
    "test-014": [("vắng thi không lý do chính đáng nhận điểm 0", [r"lý do chính đáng"]),
                 ("", [r"điểm (0|không)"]), ("", [r"vắng"])],
    "test-015": [("hội đồng cấp khoa đánh giá, quyết định thay học phần", [r"hội đồng", r"(cấp khoa|khoa)", r"thay"]),
                 ("", [r"nghiên cứu khoa học", r"thay"])],
    "test-016": [("khóa luận F: làm lại hoặc học phần thay thế", [r"thay thế", r"(khóa|khoá) luận"])],
    # out_of_scope: the topic words of the question, to confirm the regulation does not cover it
    "test-017": [("(out_of_scope) đồng phục", [r"đồng phục|trang phục"])],
    "test-018": [("(out_of_scope) bảo hiểm y tế", [r"bảo hiểm"])],
    "test-019": [("(out_of_scope) đoàn phí", [r"đoàn phí|đoàn viên|Đoàn"])],
    "test-020": [("(out_of_scope) hộ chiếu", [r"hộ chiếu|xuất cảnh"])],
    "test-021": [("tự chọn có điều kiện F: học lại hoặc thay thế", [r"tự chọn có điều kiện", r"thay thế"]),
                 ("học cải thiện, điểm cũ bị hủy", [r"cải thiện"]), ("", [r"(hủy|huỷ)"])],
    "test-022": [("ốm, được phép: mức I", [r"\bI\b", r"(ốm|chính đáng)"]),
                 ("kỳ thi phụ", [r"thi phụ"]),
                 ("bảo lưu điểm thành phần, thi học kỳ sau", [r"bảo lưu", r"học kỳ sau"]),
                 ("phải trả nợ trong học kỳ kế tiếp", [r"trả (xong )?(nợ|phần)"]), ("", [r"chuyển điểm"])],
    "test-023": [("bảo lưu, công nhận tương đương khi chuyển ngành", [r"bảo lưu", r"tương đương"]),
                 ("hội đồng chuyên môn quyết định công nhận", [r"hội đồng chuyên môn"]),
                 ("không vượt quá 50%", [r"50\s?%"])],
    "test-024": [("SV Việt Nam học ở nước ngoài được xét chuyển về", [r"nước ngoài", r"chuyển"]),
                 ("bậc 4, chứng chỉ thì miễn kiểm tra", [r"bậc 4", r"miễn"]),
                 ("miễn GDQP-AN, GDTC khi chuyển trường", [r"chuyển trường", r"miễn"])],
    "test-025": [("thủ trưởng quy định dùng đề giảng viên hay ngân hàng", [r"ngân hàng câu hỏi"]),
                 ("", [r"đáp án", r"thang điểm"])],
    "test-026": [("đơn vị giảng dạy học phần chung", [r"(Ngoại ngữ|Luật|Thể chất|Quốc phòng)", r"giảng dạy"]),
                 ("thi học phần chung theo quy định ĐHQGHN", [r"học phần chung"])],
    "test-027": [("thôi học phải hoàn trả kinh phí", [r"hoàn trả"]), ("", [r"kinh phí"]),
                 ("chuyển đi ngoài ĐHQGHN cần thủ trưởng đồng ý", [r"chuyển đi"]), ("", [r"thôi học", r"lý do"])],
    "test-028": [("liên kết chỉ vừa làm vừa học, loại trừ ngành sức khỏe", [r"liên kết", r"vừa làm vừa học"]),
                 ("", [r"chứng chỉ hành nghề"]),
                 ("yêu cầu đơn vị chủ trì", [r"70\s?%"]), ("", [r"03 khóa|3 khóa|ba khóa"])],
}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    units = [json.loads(line) for line in UNITS_PATH.open(encoding="utf-8") if line.strip()]
    with TEST_PATH.open(encoding="utf-8") as f:
        questions = [json.loads(line) for line in f if line.strip()]
    for q in questions:
        print(f"## {q['id']} sources {[s.removeprefix('qc3626.') for s in q['source_ids']]}")
        for point, patterns in KEYWORDS.get(q["id"], []):
            regs = [re.compile(p, re.IGNORECASE) for p in patterns]
            hits = [u for u in units if u["id"] not in q["source_ids"] and all(r.search(u["text"]) for r in regs)]
            print(f"   [{point or '+'}] {patterns}: {len(hits)} đơn vị khác")
            for u in hits:
                m = regs[0].search(u["text"])
                a, b = max(0, m.start() - SNIPPET), m.end() + SNIPPET
                print(f"      {u['id'].removeprefix('qc3626.')}: …{' '.join(u['text'][a:b].split())}…")
    return 0


if __name__ == "__main__":
    sys.exit(main())
