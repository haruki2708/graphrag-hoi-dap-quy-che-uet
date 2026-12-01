"""Streamlit demo (T8, PLAN #6). UI only; the logic is in src/app/service.py.

    streamlit run src/app/streamlit_app.py

Each question is answered on its own with the system chosen in the sidebar (default graphrag); the history is for
display only. Example questions come from the dev split only.
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO_ROOT / ".env")  # HF_HOME before any HuggingFace import

import streamlit as st  # noqa: E402

from src.app import service  # noqa: E402

MAX_TRIPLES = 80

st.set_page_config(page_title="Hỏi đáp quy chế đào tạo UET", page_icon="📘", layout="wide")


@st.cache_resource(show_spinner="Đang nạp mô hình nhúng và kết nối Neo4j…")
def get_resources(device: str) -> service.Resources:
    return service.build_resources(device)  # an exception is not cached: fixing the cause and reloading retries


@st.cache_data
def get_examples() -> list[dict]:
    return service.example_questions()


def cuda_available() -> bool:
    try:
        import torch

        return torch.cuda.is_available()
    except Exception:
        return False


def sidebar() -> tuple[str, str]:
    with st.sidebar:
        st.header("Cấu hình")
        start = st.query_params.get("system", service.DEFAULT_SYSTEM)  # ?system=… preselects a system
        start = start if start in service.SYSTEMS else service.DEFAULT_SYSTEM
        system = st.selectbox("Hệ trả lời", service.SYSTEMS, index=service.SYSTEMS.index(start),
                              format_func=lambda s: service.SYSTEM_LABELS[s])
        devices = ["GPU (CUDA)", "CPU"]
        choice = st.radio("Thiết bị cho mô hình nhúng", devices, index=0 if cuda_available() else 1,
                          help="CPU chậm hơn; lần đầu phải mã hóa lại 192 đơn vị. Thứ tự đơn vị có thể lệch nhẹ "
                               "so với GPU ở vài câu.")
        device = "cuda" if choice.startswith("GPU") else "cpu"
        st.info("Mỗi câu hỏi được trả lời **độc lập**: hệ không nhớ các câu trước. Lịch sử bên phải chỉ để xem lại.")
        if st.button("Xóa lịch sử"):
            st.session_state.history = []
        st.subheader("Câu hỏi ví dụ (tập dev)")
        for ex in get_examples():
            if st.button(ex["question"], key=f"ex-{ex['id']}", help=f"{ex['id']} · {ex['type']}"):
                st.session_state.pending = ex["question"]
    return system, device


def show_answer(view: service.AnswerView) -> None:
    st.markdown(view.answer)
    cache = "từ cache, không tốn phí" if view.cost_paid_usd == 0 else f"chi phí lần này ≈ ${view.cost_paid_usd:.4f}"
    st.caption(f"Hệ `{view.system}` · mô hình `{view.model}` · {view.seconds:.1f} s · {view.input_tokens} token vào, "
               f"{view.output_tokens} token ra · ≈ ${view.cost_usd:.4f} nếu gọi mới ({cache})")

    with st.expander("Căn cứ", expanded=True):
        if not (view.cited or view.coarse or view.invalid):
            st.write("Câu trả lời không trích dẫn điều khoản nào.")
        for c in view.cited:
            flag = "" if c.in_context or view.system == "llm_only" else " · ⚠️ không có trong ngữ cảnh"
            st.markdown(f"**{c.heading}** · `{c.unit_id}` · {c.pages}{flag}")
            st.markdown(f"> {c.text}".replace("\n", "\n> "))
        for article_id, title in view.coarse:
            st.markdown(f"**{title}** · `{article_id}` · trích cả điều (không chỉ rõ khoản)")
        for bad in view.invalid:
            st.warning(f"Trích dẫn không tồn tại trong quy chế: `{bad}`")

    if view.context:
        with st.expander(f"Ngữ cảnh đưa cho mô hình ({len(view.context)} đơn vị)"):
            for c in view.context:
                st.markdown(f"**{c.position}. {c.heading}** · `{c.unit_id}` · nguồn: {c.origin_label}")
                st.text(c.text)
    else:
        st.caption("Hệ llm_only không nhận ngữ cảnh nào từ quy chế.")

    if view.t2c is not None or view.triples:
        with st.expander("Đường đi trên đồ thị"):
            if view.t2c is not None:
                t = view.t2c
                if t["routed"]:
                    st.markdown(f"Text2Cypher: câu **được định tuyến** (dấu hiệu: {', '.join(t['signals'])}).")
                    if t["cypher"]:
                        st.code(t["cypher"], language="cypher")
                    st.write(f"Số dòng kết quả: {t['n_rows']}; đơn vị thêm: {', '.join(t['cypher_units']) or '—'}"
                             + (f"; quay về danh sách graphrag ({t['fallback']})" if t["fallback"] else ""))
                    if t["error"]:
                        st.caption(f"Lỗi: {t['error']}")
                else:
                    st.markdown("Text2Cypher: câu **không được định tuyến**; dùng nguyên ngữ cảnh của graphrag.")
            shown = [t for t in view.triples if t["in_context"]]
            st.write(f"{len(view.triples)} bộ ba đã đi; {len(shown)} bộ ba mang đơn vị có trong ngữ cảnh"
                     + (f" (hiện {MAX_TRIPLES} đầu)" if len(shown) > MAX_TRIPLES else "") + ":")
            for t in shown[:MAX_TRIPLES]:
                units = ", ".join(u.removeprefix("qc3626.") for u in t["units"])
                st.markdown(f"- bước {t['hop']}{' (kế thừa)' if t['via'] == 'inherited' else ''}: "
                            f"{t['sentence']} — `{units}`")


def main() -> None:
    st.title("Hỏi đáp Quy chế đào tạo đại học ĐHQGHN (QĐ 3626)")
    st.caption("Đồ án GraphRAG, Trường ĐH Công nghệ. Câu trả lời do mô hình sinh ra từ các điều khoản trích ở mục "
               "Căn cứ; hãy đối chiếu nguyên văn trước khi dùng.")
    system, device = sidebar()
    st.session_state.setdefault("history", [])
    if "q" in st.query_params and not st.session_state.get("url_question_done"):  # ?q=… asks once on load
        st.session_state.pending = st.query_params["q"]
        st.session_state.url_question_done = True

    try:
        res = get_resources(device)
    except service.AppError as e:
        st.error(str(e))
        st.stop()
    except Exception as e:  # unexpected: a short message, no stack trace
        st.error(f"Không khởi tạo được ứng dụng ({type(e).__name__}: {e}). Xem mục Sự cố thường gặp trong README.")
        st.stop()

    for item in st.session_state.history:
        with st.chat_message("user"):
            st.markdown(item["question"])
        with st.chat_message("assistant"):
            show_answer(item["view"])

    question = st.chat_input("Nhập câu hỏi về quy chế đào tạo…") or st.session_state.pop("pending", None)
    if question:
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"):
            try:
                with st.spinner(f"Đang trả lời bằng {system}…"):
                    view = service.ask(res, question, system)
            except service.AppError as e:
                st.error(str(e))
                return
            except Exception as e:
                st.error(f"Lỗi khi trả lời ({type(e).__name__}: {e}).")
                return
            show_answer(view)
        st.session_state.history.append({"question": question, "view": view})


main()
