# GraphRAG hỏi đáp quy chế đào tạo UET

Chatbot trả lời câu hỏi tiếng Việt về **Quy chế đào tạo đại học ĐHQGHN** (QĐ 3626/QĐ-ĐHQGHN, 21/10/2022), áp dụng tại Trường ĐH Công nghệ (UET). Ngữ cảnh cho mô hình được lấy từ **đồ thị tri thức** dựng từ văn bản quy chế (GraphRAG), kèm căn cứ "Điều X khoản Y" và nguyên văn. Kế hoạch, quyết định kỹ thuật và kết quả: [docs/PLAN.md](docs/PLAN.md), [docs/weekly/](docs/weekly/).

Demo gồm 7 hệ trả lời (mặc định `graphrag`), đúng cấu hình đã đánh giá và đóng băng (docs/weekly/w6.md mục 13).

## Yêu cầu

| Thành phần | Ghi chú |
|---|---|
| Windows 10/11 (đã thử), Python **3.12** | Lệnh dưới đây viết cho PowerShell và Git Bash |
| Docker Desktop (có Docker Compose) | Chạy Neo4j 5.26 Community + APOC |
| GPU NVIDIA, driver hỗ trợ CUDA ≥ 12.6 | Khuyến nghị. **Không có GPU** thì dùng chế độ CPU của demo (mục 9), chậm hơn |
| `ANTHROPIC_API_KEY` | Bắt buộc: mô hình trả lời là Claude Haiku 5.5 (`claude-haiku-5-5`) |
| Đĩa trống khoảng **10 GB** | venv (torch CUDA) ≈ 4,8 GB; mô hình `BAAI/bge-m3` ≈ 2,3 GB; image Neo4j ≈ 1 GB; dữ liệu Neo4j ≈ 0,5 GB |

**Chi phí mỗi câu hỏi** (giá Haiku 5.5 ở `configs/llm.toml`: $0,10 / 1M token vào, $0,50 / 1M token ra; tính từ 189 câu trả lời mỗi hệ trên tập dev v2, `eval/results/2026-12-01_*_dev_qv2.json`):

| Hệ | Trung bình / câu | Lớn nhất |
|---|---|---|
| llm_only | $0,0008 | $0,0013 |
| rag_baseline | $0,0007 | $0,0015 |
| rag_baseline_k12 | $0,0009 | $0,0020 |
| graphrag (mặc định) | $0,0009 | $0,0016 |
| graphrag_t2c | $0,0009, cộng ≈ $0,002 cho lời gọi sinh Cypher ở câu đếm/liệt kê | |
| graphrag_c12 | $0,0010 | $0,0020 |
| graphrag_fill | $0,0009 | $0,0016 |

Nghĩa là khoảng **1.000 câu hỏi ≈ $1**. Câu hỏi đã hỏi rồi (cùng hệ, cùng câu chữ) lấy từ cache `data/cache/`, không tốn phí.

Mọi lệnh dưới đây chạy từ **thư mục gốc của repo**. Lệnh nào khác nhau giữa PowerShell và Git Bash thì có ghi riêng.

**Thời gian** đo khi thử cài sạch theo đúng README này (1/12/2026, máy có GPU NVIDIA RTX 3050 Laptop 4 GB; mô hình bge-m3 đã có sẵn trong `HF_HOME` nên không tải lại):

| Bước | Thời gian |
|---|---|
| `git clone` | 4 s |
| `pip install -r requirements.txt` (tải torch CUDA 2,6 GB) | 7,4 phút |
| Neo4j lần đầu (`docker compose up -d` đến `Started.`, gồm tải plugin APOC; image đã có sẵn) | 85 s |
| Nạp lớp cấu trúc + mã hóa 192 đơn vị trên GPU (mục 5) | 34 s |
| Nạp lớp ngữ nghĩa (mục 6) | 7 s |
| Mở demo và trả lời câu đầu (GPU, gọi API mới) | 35 s |
| Chuyển sang CPU lần đầu (mã hóa lại 192 đơn vị) | 144 s |

Nếu chưa có mô hình bge-m3 thì cộng thêm thời gian tải ≈ 2,3 GB; nếu chưa có image Neo4j thì cộng thời gian tải ≈ 1 GB.

## 1. Lấy mã nguồn

```
git clone https://github.com/haruki2708/graphrag-hoi-dap-quy-che-uet.git
cd graphrag-hoi-dap-quy-che-uet
```

Repo đã có sẵn dữ liệu đã xử lý (`data/processed/`: văn bản tách điều khoản, đồ thị cấu trúc, lớp ngữ nghĩa `combined_v1.json`), nên **không cần** PDF gốc và **không gọi LLM** khi dựng đồ thị.

## 2. Môi trường Python

```
py -3.12 -m venv .venv
```

Kích hoạt venv:

```powershell
# PowerShell
.venv\Scripts\Activate.ps1
```

```bash
# Git Bash
source .venv/Scripts/activate
```

> PowerShell báo "running scripts is disabled": chạy một lần `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` rồi kích hoạt lại.

Cài thư viện rồi kiểm:

```
pip install -r requirements.txt
pip check
```

`requirements.txt` khai báo sẵn index PyTorch bản CUDA 12.6 (`--extra-index-url`), nên một lệnh là đủ; `torch==2.14.1+cu126` cài được cả trên máy không có GPU (khi đó demo dùng chế độ CPU). `pip check` phải in `No broken requirements found.` Gói `neo4j-graphrag` cài bản gốc, không kèm extra `[anthropic]` (xung đột với `anthropic==2.2.0`).

## 3. Tạo file .env

```powershell
# PowerShell
Copy-Item .env.example .env
```

```bash
# Git Bash
cp .env.example .env
```

Mở `.env` và điền tối thiểu:

```
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=<mật khẩu tối thiểu 8 ký tự>
ANTHROPIC_API_KEY=<khóa API Anthropic>
HF_HOME=D:\hf_cache
```

- `NEO4J_USER` phải là `neo4j` (Neo4j Community không cho đổi tên người dùng ban đầu).
- `HF_HOME`: thư mục chứa mô hình nhúng tải từ HuggingFace (≈ 2,3 GB), nên đặt ngoài ổ C và ngoài repo.
- `GEMINI_API_KEY`, `NVIDIA_API_KEY` chỉ cần khi chạy lại phần chấm điểm (mục 10); demo không dùng.
- `.env` đã nằm trong `.gitignore`, không commit.

## 4. Chạy Neo4j

```
docker compose up -d
docker compose logs -f neo4j
```

Lần đầu Docker tải image `neo4j:5.26-community` và plugin APOC, mất vài phút. Đợi đến khi log có dòng `Started.` rồi bấm Ctrl+C (Neo4j vẫn chạy nền). Neo4j Browser: <http://localhost:7474>, đăng nhập bằng `NEO4J_USER` / `NEO4J_PASSWORD`.

Dữ liệu lưu ở `./neo4j/` (đã gitignore). Dừng: `docker compose down` (dữ liệu vẫn giữ). Kiểm kết nối:

```
python scripts/check_neo4j.py
```

Mong đợi: `Kết nối bolt://localhost:7687 thành công. RETURN 1 -> 1`.

> Mật khẩu chỉ được áp dụng khi tạo CSDL lần đầu. Muốn đổi mật khẩu trong `.env` thì phải `docker compose down`, xóa thư mục `neo4j/data`, rồi `docker compose up -d` lại (mất dữ liệu, phải nạp lại mục 5–6).

## 5. Nạp lớp cấu trúc (văn bản → điều → khoản → điểm)

```
python src/kg/load_neo4j.py
```

Nạp `data/processed/qc3626_graph.json` (MERGE theo mã, chạy lại không nhân đôi), rồi mã hóa 192 đơn vị nội dung bằng `BAAI/bge-m3` và tạo vector index. **Lần đầu** lệnh này tải mô hình bge-m3 (≈ 2,3 GB) về `HF_HOME` và mã hóa 192 đơn vị trên GPU; ma trận được lưu ở `data/cache/embeddings/` để demo dùng lại.

**Máy không có GPU:** thêm `--skip-embeddings` (bỏ phần embedding và vector index trong Neo4j; 7 hệ không dùng vector index của Neo4j, demo tự mã hóa trên CPU ở mục 9):

```
python src/kg/load_neo4j.py --skip-embeddings
```

## 6. Nạp lớp ngữ nghĩa (khái niệm, điều kiện, hệ quả…)

```
python src/kg/load_semantic.py
```

Nạp `data/processed/semantic/combined_v1.json` (đã trích xuất sẵn, **không gọi LLM**). Script kiểm file và lớp cấu trúc trước khi ghi; chạy lại không nhân đôi.

## 7. Kiểm đồ thị

```
python scripts/check_structure.py
python scripts/check_semantic.py
```

Cả hai phải kết thúc bằng `KẾT QUẢ: ĐẠT`. Nếu đã dùng `--skip-embeddings` ở mục 5, `check_structure.py` báo 2 dòng KHÔNG ĐẠT ("DonViNoiDung có embedding", "vector index") — đó là điều đã biết, demo vẫn chạy.

## 8. Chạy demo

```
streamlit run src/app/streamlit_app.py
```

Trình duyệt mở <http://localhost:8501>. Lần mở đầu mất khoảng 30–40 giây để kết nối Neo4j và nạp mô hình nhúng; các câu sau nhanh (vài giây cho câu gọi API mới, dưới 2 giây cho câu đã có trong cache).

- **Thanh bên:** chọn hệ trả lời (7 hệ, tên dễ hiểu kèm một dòng mô tả; mặc định GraphRAG), 6 câu hỏi ví dụ lấy từ tập dev, nút xóa lịch sử; thiết bị (GPU/CPU) nằm trong mục "Nâng cao".
- **Màn hình chào:** khi chưa có câu hỏi, hiện 3 thẻ câu hỏi mẫu; bấm để hỏi.
- **Mỗi câu hỏi được trả lời độc lập:** hệ không nhớ câu trước; lịch sử chỉ để xem lại.
- **Mỗi lượt chia hai cột.** Trái: câu trả lời, các trích dẫn điều khoản trong câu trả lời được tô nền xanh; một dòng tóm tắt nguồn ngữ cảnh (bao nhiêu đoạn từ tìm kiếm vector, bao nhiêu do đồ thị thêm vào); mục "Chi tiết kỹ thuật" (mô hình, thời gian, token, chi phí; "từ cache, không tốn phí" khi câu trả lời đã có). Phải, ba thẻ:
  - **Căn cứ:** mỗi điều khoản được trích là một khung, có số trang, trích ngắn và nút "Xem toàn bộ khoản"; trích dẫn không có trong ngữ cảnh được đánh dấu.
  - **Ngữ cảnh:** từng đơn vị đưa cho mô hình, nhãn màu theo nguồn (Vector, Đồ thị, Text2Cypher, Lấp chỗ trống), đánh dấu đơn vị được dẫn.
  - **Đồ thị** (chỉ các hệ GraphRAG): các bộ ba đã đi vẽ thành sơ đồ (tối đa 12 quan hệ, ưu tiên quan hệ có nguồn là khoản được trích; nút tô màu theo loại, cạnh kế thừa nét đứt), chú giải màu, danh sách bộ ba đọc thành câu; Cypher của `graphrag_t2c`.
- **Tham số URL:** `http://localhost:8501/?system=graphrag_fill&q=<câu hỏi>` chọn sẵn hệ và **gửi câu hỏi ngay khi mở trang**. Câu chưa có trong cache sẽ gọi API Anthropic, **tốn phí theo khóa của người chạy** (bảng chi phí ở đầu README). Câu hỏi trong URL phải được mã hóa (dấu cách thành `%20`…); trình duyệt thường tự làm việc này.
- Giao diện (màu xanh UET, phông Be Vietnam Pro) và việc ẩn nút "Deploy" cùng menu nhà phát triển nằm trong `.streamlit/config.toml` (`[theme]`, `[client] toolbarMode = "viewer"`); chỉ có hiệu lực khi chạy `streamlit run` từ thư mục gốc repo. Phông tải từ Google Fonts; máy không có mạng sẽ dùng phông mặc định.
- Sơ đồ đồ thị vẽ bằng `st.graphviz_chart` (thư viện JavaScript đi kèm Streamlit), không cần cài Graphviz.

Dừng demo: Ctrl+C trong cửa sổ đã chạy lệnh.

## 9. Chế độ CPU (máy không có GPU)

Chọn **CPU** ở thanh bên (mặc định đã là CPU nếu máy không có CUDA).

- Lần đầu ở chế độ CPU, demo phải **mã hóa lại 192 đơn vị** (khoảng 2 phút trên máy thử), lưu ở file cache riêng `data/cache/embeddings/<khóa>-cpu.npy`; các lần sau đọc lại file này.
- Mỗi câu hỏi chậm hơn GPU khoảng 1 giây ở bước truy xuất.
- Mô hình chạy fp32 trên CPU (fp16 trên GPU), nên **thứ tự đơn vị có thể lệch nhẹ so với GPU ở vài câu**; trên 5 câu dev đã thử thì không câu nào lệch. Kết quả đánh giá trong `docs/` đều chạy trên GPU; phần đánh giá (`eval/`) từ chối chạy trên CPU.

## 10. (Tùy chọn) Chạy lại đánh giá trên tập dev

Cần GPU. Ước tính chi phí trước (không gọi mô hình trả lời, chỉ đếm token):

```
python eval/run_eval.py --system graphrag --question-set v2 --runs 3 --estimate
```

Chạy thật (lời gọi đã có trong cache không tính phí; dừng khi chi phí mới vượt `--max-cost`):

```
python eval/run_eval.py --system graphrag --question-set v2 --runs 3 --max-cost 0.50
```

Chấm điểm bằng giám khảo GLM-5.3-Flash (cần `NVIDIA_API_KEY`) và tổng hợp:

```
python eval/judge_answers.py eval/results/<ngày>_graphrag_dev_qv2.csv --judge-prompt v2
python eval/summarize.py --judge-prompt v2 --question-set v2 --date <ngày> --system graphrag=<ngày>
```

Tập `test` chỉ chạy một lần ở T9 (docs/PLAN.md mục 6); `run_eval.py` từ chối mọi split khác `dev`.

## 11. Sự cố thường gặp

| Hiện tượng | Cách xử lý |
|---|---|
| Demo báo "Không kết nối được Neo4j" | `docker compose up -d`, đợi log có `Started.`, tải lại trang |
| `docker compose up` báo `required variable NEO4J_USER is missing a value` | `.env` chưa điền `NEO4J_USER` / `NEO4J_PASSWORD` (mục 3), hoặc chạy lệnh ngoài thư mục gốc repo |
| "Neo4j từ chối đăng nhập" | Mật khẩu trong `.env` khác mật khẩu lúc tạo CSDL lần đầu: xem ghi chú cuối mục 4 |
| "Thiếu ANTHROPIC_API_KEY" | Thêm khóa vào `.env`, tải lại trang |
| "Máy này không có GPU CUDA dùng được" | Chọn CPU ở thanh bên, hoặc kiểm driver NVIDIA (`nvidia-smi`) |
| `pip install` cài torch bản CPU / báo không tìm thấy `torch==2.14.1+cu126` | Cài lại đúng lệnh `pip install -r requirements.txt` (dòng `--extra-index-url` nằm trong file) |
| `docker compose up` báo trùng cổng 7474 / 7687 | Một Neo4j khác đang chạy: `docker ps`, dừng container đó trước |
| `load_neo4j.py` báo "CUDA is not available" | Máy không có GPU: dùng `--skip-embeddings` (mục 5) |
| Lần đầu chạy rất lâu | Đang tải bge-m3 (≈ 2,3 GB) hoặc mã hóa 192 đơn vị; các lần sau dùng cache |
| "Gọi mô hình trả lời thất bại (HTTP …)" | Kiểm khóa API, mạng và hạn mức tài khoản Anthropic |

## Tách lại văn bản từ PDF (không cần cho demo)

Đặt PDF (có lớp chữ) vào `data/raw/core/`, rồi:

```
python src/ingest/parse_regulation.py
```

Kết quả: `data/processed/<mã văn bản>.json` (ví dụ `qc3626.json`) gồm các đơn vị chương / điều / khoản / điểm, mỗi đơn vị có mã ổn định (`qc3626.d12.k2`), số trang và nguyên văn. Script báo `ĐẠT` khi đủ 9 chương, Điều 1→51 liên tiếp. Công thức và bảng bị vỡ khi trích chữ được sửa tay trong `data/raw/core/<mã văn bản>.overrides.json`.

## Cấu trúc thư mục

Xem [docs/PLAN.md](docs/PLAN.md) mục 7. Demo: `src/app/` (`service.py` logic, `streamlit_app.py` giao diện).
