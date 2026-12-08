# PLAN — GraphRAG hỏi đáp quy chế đào tạo UET

> Bản kế hoạch dành cho Claude Code. Tiến độ và quyết định được theo dõi chính trên Notion của chủ dự án.
> Cập nhật lần cuối: 06/12/2026 (T10: bỏ slide, ngoại lệ giao diện demo — mục 5, 5a, 5b; `docs/weekly/w10.md`); trước đó 02/12/2026 (T9: chạy `test` v2.1 sớm 1–2/12, mục 5a, `docs/weekly/w9.md`); trước đó 01/12/2026 (T8: demo Streamlit, README, **đóng băng code** — mục 5a, 5b; trước đó cùng ngày: T7: `test` v2.1, #10 và 5a; trước đó cùng ngày: hệ `graphrag_fill`, **đóng băng cấu hình truy xuất và 7 hệ**, T9 chạy `test` cho cả 7 hệ — mục 3, 5a, 6). Trước đó cùng ngày: mục 5a lịch thực tế theo phương án A — dự án trễ, bỏ thêm văn bản và LightRAG; mục 2, 3 sửa theo. Trước đó: 10/11/2026 (#2: chốt trích xuất KG bằng Haiku 5.5); 03/11/2026 (T4: tiêu chí "Xong khi" và định nghĩa bộ ba đúng ở mục 5). Trước đó: 27/10/2026 (chốt #10 bộ câu hỏi; schema S1, S2, Q11 = B: vector index trên `:DonViNoiDung`, trường câu hỏi mới; #2: quy tắc căn cứ cho giám khảo, 2 phiên bản prompt; 1/11: giám khảo chính thức = GLM + prompt v2). Khi chủ dự án chốt một quyết định ở mục 4, sửa file này trước rồi mới code theo.

## 1. Mục tiêu

Chatbot trả lời câu hỏi tiếng Việt về quy chế đào tạo của Trường ĐH Công nghệ (UET – ĐHQGHN).
Ngữ cảnh cho LLM được lấy từ **đồ thị tri thức** dựng từ văn bản quy chế (GraphRAG), không chỉ từ đoạn văn giống câu hỏi.
Phải **chứng minh bằng số liệu** đồ thị giúp trả lời tốt hơn RAG thường.

Mỗi câu trả lời gồm: (1) câu trả lời ngắn; (2) căn cứ "Điều X, khoản Y, [tên văn bản]"; (3) đoạn trích nguyên văn.
Không tìm thấy căn cứ → nói rõ là không tìm thấy, không đoán.

## 2. Phạm vi dữ liệu

| Văn bản | Trạng thái |
| --- | --- |
| Quy chế đào tạo đại học ĐHQGHN, QĐ 3626/QĐ-ĐHQGHN ngày 21/10/2022 — 9 chương, 51 điều | Văn bản lõi, làm trước. Chưa kiểm tra văn bản sửa đổi sau 2022 |
| Quy định, hướng dẫn riêng của UET (học bổng, tốt nghiệp, POHE…) | **Bỏ khỏi phạm vi v1** (phương án A, 23/11/2026). Ghi vào hướng phát triển của báo cáo |
| Thông tư 08/2021/TT-BGDĐT (quy chế đào tạo đại học của Bộ) | **Bỏ** (phương án A, 23/11/2026) |

**Không dùng dữ liệu sinh viên thật** (điểm, họ tên, mã SV). Cần demo cá nhân hóa → dữ liệu giả lập.

## 3. Kiến trúc

Luồng A — dựng chỉ mục (chạy một lần):
1. `src/ingest/`: đọc PDF/DOCX → chuẩn hóa Unicode (NFC) → tách chương / điều / khoản / điểm bằng regex → `data/processed/*.json`, mỗi nút có mã ổn định (ví dụ `qc3626.d12.k2`).
2. `src/kg/` lớp cấu trúc (quy tắc, không dùng LLM): nút `VanBan`, `Chuong`, `Dieu`, `Khoan`; cạnh `THUOC`, `DAN_CHIEU` (bắt "theo quy định tại Điều X" bằng regex), `SUA_DOI`.
3. `src/kg/` lớp ngữ nghĩa (LLM, theo schema đã duyệt): khái niệm, đối tượng, điều kiện, ngưỡng, hệ quả; mỗi thực thể/quan hệ giữ liên kết về `Khoan` nguồn. Có bước gộp thực thể trùng.
4. Vector index trên các đơn vị nội dung `:DonViNoiDung` (192 đơn vị = 179 `Khoan` + phần dẫn của 12 `Dieu` + `d35`; `docs/schema_v1.md` S2), không chỉ `Khoan` (và mô tả thực thể nếu cần).

Luồng B — hỏi đáp (mỗi câu hỏi):
1. `src/retrieval/`: tìm điểm vào bằng vector (+ từ khóa) trên khoản/thực thể.
2. Mở rộng 1–2 bước theo cạnh trên đồ thị; Text2Cypher cho câu hỏi đếm/liệt kê.
3. `src/qa/`: LLM sinh câu trả lời từ ngữ cảnh đã gom, kèm trích dẫn mã khoản.

Các hệ để so sánh (cùng LLM, cùng prompt sinh câu trả lời; danh sách chốt và **đóng băng 1/12/2026**, `docs/weekly/w6.md` mục 13):
- `llm_only`: LLM không có tài liệu.
- `rag_baseline`: chỉ vector index trên `:DonViNoiDung` (top 5) → sinh câu trả lời.
- `rag_baseline_k12`: như trên với 12 đơn vị, để tách "ngữ cảnh dài hơn" khỏi "đồ thị" (T5).
- `graphrag`: luồng B đầy đủ (5 đơn vị vào từ vector + mở rộng đồ thị; trần 12 đơn vị, 6.000 ký tự).
- `graphrag_t2c`: `graphrag` + Text2Cypher cho câu đếm/liệt kê (T5 PR 3).
- `graphrag_c12`: `graphrag` với 12 đơn vị, không trần ký tự (đối chứng cỡ ngữ cảnh với `rag_baseline_k12`, T6).
- `graphrag_fill`: `graphrag`, chỗ trống (dưới 12 đơn vị, trong trần 6.000 ký tự) lấp bằng đơn vị vector hạng 6 trở đi theo thứ tự vector, dừng ở đơn vị đầu tiên không vừa (T7).
- ~~(tùy chọn) `lightrag`: LightRAG đóng gói sẵn.~~ Bỏ (phương án A, 23/11/2026): không chạy LightRAG.

## 4. Quyết định kỹ thuật

**Claude Code không tự chọn các mục chưa chốt.** Nếu việc đang làm phụ thuộc vào mục chưa chốt: dừng, nêu các phương án + khuyến nghị, hỏi chủ dự án.

| # | Quyết định | Khuyến nghị / lựa chọn | Trạng thái |
| --- | --- | --- | --- |
| 1 | Khung GraphRAG | Tự xây trên Neo4j: lớp cấu trúc bằng quy tắc; lớp ngữ nghĩa bằng prompt riêng theo `docs/schema_v1.md` (JSON ép schema, mỗi bộ ba gắn mã khoản nguồn), không dùng `SimpleKGPipeline`. ~~Truy xuất và sinh câu trả lời dùng gói `neo4j-graphrag` (`VectorCypherRetriever`/`HybridCypherRetriever`, `Text2CypherRetriever`, lớp `GraphRAG`).~~ **Sửa 1/12/2026 (chủ dự án, đầu T5):** điểm vào vector tự viết trên `DenseIndex` (`src/retrieval/dense.py`, đúng danh sách điểm vào của `rag_baseline`), mở rộng đồ thị bằng Cypher tự viết (`src/retrieval/graph.py`). Không dùng lớp `GraphRAG` của gói (mang prompt riêng, trái quy tắc 3 hệ dùng chung `SYSTEM_PROMPT`) và không dùng `AnthropicLLM` (extra `[anthropic]` đòi `anthropic<2.0.0`, repo dùng 2.2.0). ~~Có dùng `Text2CypherRetriever` (và cài `neo4j-graphrag==1.24.0`) hay không: quyết ở PR 3 của T5.~~ **Sửa 1/12/2026 (chủ dự án, PR 3 của T5):** Text2Cypher cho câu đếm/liệt kê dùng `Text2CypherRetriever` của `neo4j-graphrag==1.24.0` (gói gốc, không extra), với adapter `LLMInterface` riêng bọc `src/llm.complete` (vai `text2cypher`, giữ cache) và lớp kiểm chuỗi chặn Cypher ghi, ngoài `EXPLAIN`/`query_type` và phiên READ của gói (`src/retrieval/text2cypher.py`). Vẫn không dùng lớp `GraphRAG` và `AnthropicLLM`. LightRAG làm hệ so sánh nếu kịp (T7; đã bỏ theo phương án A). Microsoft GraphRAG chỉ đọc paper | **Đã chốt** (18/10/2026, thầy đồng ý; sửa phần truy xuất và Text2Cypher 1/12/2026) |
| 2 | Nguồn LLM | Sinh câu trả lời (cả 3 hệ): Claude Haiku 5.5 (`claude-haiku-5-5`), effort `medium` cho lượt chính thức (chốt 27/10/2026, sau lượt thử 5 câu dev; mặc định của vai `answer` trong `configs/llm.toml`). Trích xuất KG: Claude Haiku 5.5 (chốt 10/11/2026 sau chạy thử 5 điều d26, d28, d43, d44, d46: Haiku 18/18 đơn vị hợp lệ, Sonnet 5.5 16/18; kiểm mù 30 bộ ba mỗi model: cả hai 26/30; Haiku rẻ hơn khoảng 12 lần). Giám khảo: GLM-5.3-Flash (`z-ai/glm-5.3-flash`) qua NVIDIA NIM free, structured output; xác nhận chính thức sau hiệu chỉnh 30 câu (độ trùng với chấm tay ≥ ~85–90%). Hiệu chỉnh v1 (chủ dự án chấm mù 27/10): trùng 25/30 = 83,3%, chưa đạt 85%; 3/5 mẫu lệch do câu trả lời có kết luận đúng nhưng viện dẫn sai căn cứ. **Quy tắc căn cứ** (chủ dự án chốt 27/10/2026): câu trả lời viện dẫn cho ý chính một điều/khoản khác với căn cứ đúng → "sai", kể cả khi kết luận đúng; không nêu căn cứ cho ý chính → tối đa "mot_phan"; trích thêm điều khác ngoài căn cứ đúng không bị trừ nếu ý chính đã có căn cứ đúng; câu out_of_scope không áp dụng. Nhãn của chủ dự án là chuẩn, không sửa. Giám khảo có **2 phiên bản prompt**: v1 (mặc định, dùng cho mọi kết quả đến nay) và v2 (= v1 + quy tắc căn cứ, tin nhắn thêm dòng "Căn cứ đúng:"), chọn bằng `eval/judge_answers.py --judge-prompt v1|v2`; phiên bản và hash prompt ghi trong metadata. **Giám khảo chính thức: GLM-5.3-Flash + prompt v2** (xác nhận 1/11/2026, hiệu chỉnh 28/30 = 93,3%, kappa 0,898; chỉnh trên chính 30 mẫu hiệu chỉnh nên số này có phần lạc quan; kiểm thêm ~10 mẫu mới ở T5). Kết quả hiệu chỉnh: `eval/results/2026-11-01_judge_agreement_v2.json`; tổng hợp theo v2: `eval/summarize.py --judge-prompt v2`. Dự phòng: cùng GLM-5.3-Flash trả phí qua Z.ai; sau đó Gemini 3.8/3.6 Flash. Mỗi lượt đánh giá chỉ dùng một giám khảo. Gọi LLM qua `src/llm/`, provider/model đọc từ cấu hình; ghi model ID + nhà cung cấp + ngày vào mọi file kết quả. Haiku 5.5 không nhận temperature/top_p/top_k → mỗi cấu hình đánh giá chạy 3 lần, báo trung bình | **Đã chốt** (18/10/2026; đổi giám khảo 24/10/2026; quy tắc căn cứ 27/10/2026; giám khảo chính thức v2 1/11/2026) |
| 3 | CSDL đồ thị | Neo4j 5.26 Community (LTS) + APOC qua Docker; NetworkX chỉ là dự phòng | **Đã chốt** (17/10/2026) |
| 4 | Embedding | `BAAI/bge-m3`, revision `5617a9f61b028005a4858fdac845db406aefb181`; nhúng nguyên văn `text` của đơn vị, **không** ghép heading; không tiền tố truy vấn; cấu hình ở `configs/retrieval.toml`. Căn cứ: so 4 cấu hình trên dev v1, `eval/results/2026-10-27_embedding_compare_dev.json` | **Đã chốt** (27/10/2026) |
| 5 | Phạm vi văn bản | Linh hoạt theo tiến độ: làm QĐ 3626 trước, thêm văn bản khi pipeline đã ổn | **Đã chốt** |
| 6 | Giao diện | Streamlit (`streamlit==1.67.0`, `src/app/streamlit_app.py`; logic ở `src/app/service.py`). Chọn 1 trong 7 hệ ở thanh bên, mặc định `graphrag`; mỗi câu hỏi trả lời độc lập; bắt buộc `ANTHROPIC_API_KEY`; chế độ CPU chỉ cho demo (w6 mục 13) | **Đã chốt** (1/12/2026, chủ dự án) |
| 7 | Thời lượng | 10 tuần, 17/10–25/12/2026 | **Đã chốt** |
| 8 | Ngôn ngữ code, comment, commit | Comment, docstring, commit message tiếng Anh. Tên biến/hàm/file tiếng Anh, trừ thuật ngữ quy chế giữ tiếng Việt không dấu theo `docs/schema_v1.md`. `docs/`, README, báo cáo và trao đổi bằng tiếng Việt. Comment tiếng Việt cũ chỉ dịch khi sửa file đó | **Đã chốt** (18/10/2026) |
| 9 | Nơi ghi nhật ký | Notion cho theo dõi; trong repo dùng `docs/weekly/wN.md` | Chưa chốt |
| 10 | Quy mô bộ câu hỏi | Khoảng 100 câu, đủ 4 loại. Tách dev/test ngay từ v1. Không dùng LLM (Claude, GPT) sinh câu hỏi hay gợi ý chủ đề. v1: `test` 20 câu `manual` do chủ dự án tự soạn, khóa ở commit `d9f9ddf`, chỉ chạy ở T9; `dev` = 30 câu `manual` + 11 câu thử ở `docs/schema_v1.md` mục 3 (`origin: generated`). ~~T6 bổ sung đến ~100; câu `test` mới vẫn do chủ dự án tự soạn. Nếu sau này có câu LLM sinh thì chỉ vào `dev`.~~ **Sửa 1/12/2026 (chủ dự án, bộ v2):** v2 = toàn bộ v1 (giữ nguyên byte) + **30 câu mới (8 `test`: test-021…028; 22 `dev`: dev-g001…g022)** do Claude (Project) soạn theo quyết định của chủ dự án, `origin: generated`; câu `generated` được phép nằm trong `test` từ v2 (v1 giữ luật cũ). Quy trình giảm thiên lệch: lập 30 ý kèm nguồn trước khi viết câu; ý trùng v1 xử lý theo luật mục 9 của hướng dẫn soạn câu; cụm tự do chia test/dev bằng `random.Random(20261201)`; chưa cho hệ nào trả lời thử trước khi khóa. Chi tiết ở `data/eval/drafts/v2_build/` (gitignored). Chủ dự án chấp nhận toàn bộ 30 câu, không duyệt từng dòng. File: `data/eval/questions_v2_{test,dev}.jsonl` (`eval/convert_questions_v2.py`); `test` v2 khóa bằng sha256 (`docs/weekly/w6.md`), chỉ chạy ở T9. Kết quả trên `dev` báo tách theo `origin` **và theo nhóm câu (v1 / v2 mới)**. **`test` v2.1 (1/12/2026, chủ dự án duyệt):** rà `source_ids` tập `test` trước T9, vì dev-g012 cho thấy `source_ids` thiếu một căn cứ hợp lệ làm giám khảo v2 chấm `sai` câu trả lời đúng. Luật: chỉ thêm đơn vị nêu cùng sự kiện với một ý chính của đáp án, tìm bằng từ khóa trên nguyên văn, không chạy hệ nào trên câu test (`docs/weekly/w7.md` mục 10). **1 câu đổi:** test-024 thêm `qc3626.d22`; 27 câu và mọi trường khác giữ nguyên. File `data/eval/questions_v2_1_test.jsonl`, sha256 `f5ced542b061c91612d90ae7b7b2caa4553b3c847bafd75073c9a68aded676dc`; `questions_v2_test.jsonl` giữ nguyên byte; kiểm bằng `eval/check_test_v2_1.py`. **T9 chạy `test` v2.1; `dev` giữ v2** (không sửa, w7 mục 7) | **Đã chốt** (27/10/2026; sửa cho v2 1/12/2026; `test` v2.1 1/12/2026) |

## 5. Kế hoạch 10 tuần

Đã chốt: T1 bắt đầu thứ Bảy 17/10/2026, T10 kết thúc 25/12/2026. Mỗi tuần từ thứ Bảy đến thứ Sáu.
"Xong khi" là tiêu chí kiểm chứng được — chỉ báo xong khi đã chạy và thấy kết quả.

| Tuần | Mục tiêu | Việc chính | Xong khi |
| --- | --- | --- | --- |
| T1 · 17–23/10 | Dữ liệu sạch, môi trường | Repo, `CLAUDE.md`, `docker-compose.yml` cho Neo4j; script đọc văn bản và tách chương/điều/khoản; schema v1 bản nháp (chủ dự án làm) | Script đếm đúng 51 điều, khớp mục lục; Neo4j Browser mở được; repo có commit; có bản nháp schema v1 |
| T2 · 24–30/10 | Baseline | `rag_baseline` (chunk theo `:DonViNoiDung`, top-k, trích dẫn); `llm_only`; so 2 embedding; bộ câu hỏi v1 (~70 câu, 4 loại: ~50 dev, ~20 test); script đánh giá | Script đánh giá chạy hết phần dev của bộ câu hỏi v1 cho 2 baseline, xuất CSV; có Recall@5 |
| T3 · 31/10–6/11 | Lớp cấu trúc | Schema (LLM gợi ý, chủ dự án duyệt); nạp VanBan–Chuong–Dieu–Khoan; cạnh DAN_CHIEU; vector index | Cypher đếm ra 51 điều; truy vấn "khoản nào dẫn chiếu Điều X" đúng trên 5 ví dụ kiểm tay |
| T4 · 7–13/11 | Lớp ngữ nghĩa | Trích thực thể–quan hệ theo schema, chạy thử 5 điều trước; gộp thực thể trùng; xuất mẫu 30 bộ ba để kiểm tay | Kiểm tay 30 bộ ba ngẫu nhiên, ghi lại tỷ lệ đúng (`docs/weekly/w4.md`); có ảnh đồ thị con cho một chủ đề |
| T5 · 14–20/11 | Pipeline GraphRAG | Điểm vào bằng vector; mở rộng 1–2 bước; Text2Cypher; hybrid | Trả lời hết tập dev không lỗi; mọi trích dẫn trỏ tới mã khoản có thật |
| T6 · 21–27/11 | Số liệu so sánh | Bộ câu hỏi v2 (~100 câu), tách dev/test; chạy các hệ trên dev; phân tích lỗi theo loại câu | Bảng kết quả theo 4 loại câu; ~~10 lỗi tiêu biểu có nguyên nhân~~ **phân tích toàn bộ 12 câu có lỗi trên dev v2 (3 câu sai mọi hệ + 9 câu còn lại, 35 dòng lỗi)** (chủ dự án quyết 1/12/2026 20:02, giao Claude (Project) chọn theo khuyến nghị; `docs/weekly/w7.md`) |
| T7 · 28/11–4/12 | Phân tích lỗi, cải tiến | Sửa theo 10 lỗi tiêu biểu (prompt, schema, truy xuất); chạy lại trên dev; ~~nếu còn thời gian: thêm văn bản hoặc chạy LightRAG~~ (bỏ, phương án A) | Bảng trước/sau trên dev; mỗi thay đổi có lý do và kết quả |
| T8 · 5–11/12 | Demo | UI Streamlit (chat, trích dẫn, đoạn gốc); README cài và chạy; đóng băng code cuối tuần | Người khác clone repo, làm theo README và chạy được demo |
| T9 · 12–18/12 | Kết quả cuối | Chạy tập test **đúng một lần**; hỗ trợ viết báo cáo | Kết quả test lưu kèm mã commit |
| T10 · 19–25/12 | Nộp | Báo cáo, video demo (slide bỏ, 6/12/2026: không thuyết trình); **không thêm tính năng** | Tag `v1.0` |

### 5a. Lịch thực tế (phương án A, chốt 23/11/2026, giữ nguyên 30/11/2026)

Bảng trên là lịch gốc, giữ để đối chiếu. Thực tế T4 trễ ~2,5 tuần (hạn gốc 13/11; PR #9, #10 ngày 23–24/11; bước 7 ngày 1/12). Chủ dự án chốt **giữ phạm vi, không cắt T5, tăng tốc**:

| Việc | Lịch gốc | Thực tế / mốc mới | Ghi chú |
| --- | --- | --- | --- |
| T4 Lớp ngữ nghĩa | 7–13/11 | Khép **1/12**; còn chủ dự án chấm 30 bộ ba + chụp ảnh đồ thị con | `docs/weekly/w4.md` |
| T5 Pipeline GraphRAG | 14–20/11 | Bắt đầu **1/12**, xong càng sớm càng tốt | Giữ nguyên nội dung: điểm vào vector, mở rộng 1–2 bước (dùng quy tắc kế thừa hệ quả qua nhóm cha OR, schema 2.3/2.4), Text2Cypher, hybrid |
| T6 Số liệu so sánh | 21–27/11 | Bộ câu hỏi v2 trước **~10/12** (câu `test` mới do chủ dự án tự soạn); chạy các hệ trên dev **dời vào T7** | |
| T7 Phân tích lỗi | 28/11–4/12 | Gộp với số liệu T6; vòng sửa lỗi **rút gọn**; không thêm văn bản, không LightRAG. **1/12/2026: sau `graphrag_fill`, đóng băng toàn bộ cấu hình truy xuất và các hệ** (`docs/weekly/w6.md` mục 13) | Nếu T5 trễ tiếp: cắt vòng sửa lỗi, không cắt T8 |
| T8 Demo, đóng băng code | 5–11/12 | Bắt đầu sớm **1/12**. PR #19 (`t8/demo-app`): demo Streamlit trên 7 hệ, ngoại lệ `device` (CPU cho demo); PR `t8/readme-freeze`: README viết lại, **thử cài sạch theo README đạt** (bản clone mới, Neo4j rỗng, demo GPU và CPU), mục 5b | `docs/weekly/w8.md` |
| T9 Chạy `test` một lần | 12–18/12 | **Chạy sớm 1–2/12/2026** (chủ dự án quyết 1/12/2026): trả lời 1/12 (commit `79ae734`, ngoại lệ chọn split ở 5b), chấm GLM + prompt v2 xong 2/12 (NIM chặn 429 qua đêm). Chạy `test` **v2.1** (#10) cho **tất cả 7 hệ** (`llm_only`, `rag_baseline`, `rag_baseline_k12`, `graphrag`, `graphrag_t2c`, `graphrag_c12`, `graphrag_fill`), **mỗi hệ đúng một lần**, báo kết quả của **cả 7 hệ**, **không chọn hệ trước** | Cấu hình đóng băng 1/12/2026; "một lần" = một lượt đánh giá với `--runs 3` như trên dev (#2; chủ dự án xác nhận 1/12/2026). Kết quả: `docs/weekly/w9.md` |
| T10 Nộp | 19–25/12 | **Giữ nguyên 25/12**. Bắt đầu sớm 6/12: báo cáo (bản Word, chủ dự án chỉnh tay), làm đẹp giao diện demo (ngoại lệ 5b), video demo; **không làm slide** (chủ dự án quyết 6/12/2026: không thuyết trình) | `docs/weekly/w10.md` |

Ngày bắt đầu/kết thúc cụ thể của T6–T7 theo lịch mới chưa chốt; chủ dự án cập nhật khi T5 xong. Claude Code: báo ngay khi một việc T5 có nguy cơ kéo quá 3 ngày.

**Định nghĩa bộ ba đúng** (tiêu chí T4; schema `docs/schema_v1.md` mục 2). Mỗi cạnh ngữ nghĩa (nút – cạnh – nút) là một bộ ba. Bộ ba **đúng** khi: cả hai nút đúng loại và đúng tên; cạnh đúng loại; các thuộc tính quan trọng đúng (`min`/`max`/`min_incl`/`max_incl`, `co`, `boi_canh`, `phu_dinh`, và `ket_hop` của nhóm cha); và `nguon` đúng. Sai một thuộc tính số thì cả bộ ba tính là sai.

### 5b. Đóng băng code (T8, từ commit merge PR `t8/readme-freeze`)

- Từ commit merge PR `t8/readme-freeze` vào `main` (commit đóng băng), **chỉ sửa lỗi chặn chạy được** (demo, README, cài đặt không chạy). Mỗi lần sửa cần chủ dự án duyệt trước và ghi vào `docs/weekly/w8.md` hoặc `w9.md` (lỗi, cách sửa, commit).
- **Ngoại lệ đã biết duy nhất:** thay đổi chọn split / tên file để chạy `test` ở T9 (`docs/weekly/w6.md` mục 13), trỏ `data/eval/questions_v2_1_test.jsonl`; chỉ đụng phần chọn split và tên file của `eval/`, có test, làm trong commit riêng trước khi chạy.
- Cấu hình truy xuất và 7 hệ đã đóng băng từ `f99b7b6` (w6 mục 13) và giữ nguyên.
- **T9 chạy `test` trên đúng commit đóng băng** (cộng commit ngoại lệ ở trên nếu có); mã commit ghi trong mọi file kết quả.
- **Ngoại lệ T10 — giao diện demo** (chủ dự án duyệt 6/12/2026): chỉ sửa phần hiển thị — `src/app/streamlit_app.py`, `src/app/ui_helpers.py` (mới), `src/app/service.py` (chỉ **thêm** trường hiển thị cho bộ ba, không đổi câu trả lời, ngữ cảnh hay câu bộ ba), `.streamlit/config.toml` (`[theme]`), test của app. Không đụng `src/retrieval/`, `src/kg/`, `configs/`, `eval/`, dữ liệu. Điều kiện nhận: toàn bộ unit test qua và `scripts/check_demo.py` vẫn 5/5 câu, 63/63 kiểm như ở T8. Ghi ở `docs/weekly/w10.md`.
- **Tag** do chủ dự án tự tạo trên commit đóng băng (Claude Code không tạo tag). Đề xuất tên: `code-freeze-t8`. Tag `v1.0` ở T10 như mục 5.

## 6. Đánh giá

- Bộ câu hỏi: `data/eval/questions_v*.jsonl`, mỗi dòng: `id`, `question`, `answer`, `source_ids`, `type` ∈ {`single`, `multi`, `conditional`, `out_of_scope`}, `split` ∈ {`dev`, `test`}, `delegated` (bool: nội dung quy chế giao cho đơn vị đào tạo quy định; `docs/schema_v1.md` Q11), `origin` ∈ {`manual`, `generated`}, `ref_points` (mã điểm cụ thể để tra cứu, không dùng để chấm).
- Quy tắc chấm (`docs/schema_v1.md` mục 3): `source_ids` ghi ở mức `:DonViNoiDung` (điểm quy về khoản cha; điều không có khoản, hoặc nội dung ở phần dẫn / `doan_khong_so` mức điều, thì tính là điều); chỉ ghi nguồn bắt buộc, tối đa 5. Mã do hệ thống trả về cũng quy về mức này trước khi chấm.
- Retrieval: Recall@5, Recall@10, MRR trên `source_ids`.
- Nguồn gốc câu và tách dev/test (quyết định #10): `test` do chủ dự án tự soạn (`origin: manual`), khóa từ lúc tách, chỉ chạy ở T9; không dùng LLM sinh câu hỏi; câu `generated` là 11 câu thử ở `docs/schema_v1.md` mục 3, chỉ vào `dev` (nếu sau này có câu LLM sinh cũng chỉ vào `dev`). Kết quả trên `dev` báo tách theo `origin`.
- Câu trả lời: độ chính xác (so đáp án, có thể LLM-as-judge), faithfulness, trích dẫn đúng, từ chối đúng với `out_of_scope`.
- Chỉ chỉnh prompt/tham số trên `dev`. `test` chỉ chạy ở T9.
- **Đóng băng (1/12/2026, sau `graphrag_fill`):** cấu hình truy xuất (`configs/retrieval.toml`, `src/retrieval/`), các hệ (`src/qa/`: `systems.py`, `SYSTEM_PROMPT`, trích dẫn), vai `answer` và `judge` trong `configs/llm.toml`, prompt giám khảo v2 không đổi nữa. Ở T9 chạy `test` cho cả 7 hệ ở mục 3, mỗi hệ đúng một lần, báo hết, không chọn hệ trước. Chi tiết và mã commit tham chiếu: `docs/weekly/w6.md` mục 13.
- Mọi kết quả lưu `eval/results/<ngày>_<hệ>_<split>.csv` kèm commit hash và cấu hình.

## 7. Cấu trúc thư mục

```text
README.md, CLAUDE.md, .gitignore, .env.example, requirements.txt, docker-compose.yml
data/raw/          # văn bản gốc
data/processed/    # JSON đã tách điều khoản
data/eval/         # bộ câu hỏi
src/ingest/  src/kg/  src/retrieval/  src/qa/  src/app/  src/llm/
eval/              # script + results/
notebooks/
scripts/           # script tiện ích (kiểm tra kết nối, ...)
configs/           # cấu hình (llm.toml: provider/model cho từng vai)
tests/             # unit test (unittest; chạy: python -m unittest discover -s tests -t .)
docs/PLAN.md       # file này
docs/weekly/       # w1.md … w10.md
```
