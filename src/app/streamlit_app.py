"""Streamlit demo (T8, PLAN #6; UI polish T10). UI only; the logic is in src/app/service.py and the display helpers
in src/app/ui_helpers.py.

    streamlit run src/app/streamlit_app.py

Each question is answered on its own with the system chosen in the sidebar (default graphrag); the history is for
display only. Example questions come from the dev split only. Layout (T10, owner-approved design 6/12/2026): a welcome
screen while the history is empty; then one row per question, the answer on the left and the tabs Căn cứ / Ngữ cảnh /
Đồ thị on the right.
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
from src.app import ui_helpers as ui  # noqa: E402

LOGO = Path(__file__).resolve().parent / "assets" / "uet_logo.png"
WELCOME_EXAMPLES = 3
DOC_BADGE = ":blue-background[QĐ\u00a03626/QĐ\u2011ĐHQGHN\u00a0·\u00a02022]"  # no-break: keep the badge on one line

st.set_page_config(page_title="Hỏi đáp Quy chế đào tạo · UET", page_icon=str(LOGO), layout="wide")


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


def ask_later(question: str) -> None:
    st.session_state.pending = question


# --- Page parts ------------------------------------------------------------------------------------------------------

def header() -> None:
    logo, title, badge = st.columns([1, 11, 5], vertical_alignment="center")
    logo.image(str(LOGO), width=52)
    title.markdown("#### Hỏi đáp Quy chế đào tạo")
    title.caption("Đại học Quốc gia Hà Nội · Đồ án GraphRAG, Trường ĐH Công nghệ")
    badge.markdown(DOC_BADGE)


def sidebar() -> tuple[str, str]:
    codes = [code for code, _, _ in ui.SYSTEM_CHOICES]
    with st.sidebar:
        start = st.query_params.get("system", service.DEFAULT_SYSTEM)  # ?system=… preselects a system
        start = start if start in codes else service.DEFAULT_SYSTEM
        system = st.radio("**Hệ trả lời**", codes, index=codes.index(start), format_func=ui.SYSTEM_NAMES.get,
                          captions=[caption for _, _, caption in ui.SYSTEM_CHOICES])
        st.markdown("**Câu hỏi ví dụ** (tập dev)")
        for ex in get_examples():
            st.button(ex["question"], key=f"ex-{ex['id']}", help=f"{ex['id']} · {ui.TYPE_LABELS.get(ex['type'])}",
                      on_click=ask_later, args=(ex["question"],), width="stretch")
        with st.expander("Nâng cao"):
            choice = st.radio("Thiết bị cho mô hình nhúng", ["GPU (CUDA)", "CPU"],
                              index=0 if cuda_available() else 1,
                              help="CPU chậm hơn; lần đầu phải mã hóa lại 192 đơn vị. Thứ tự đơn vị có thể lệch nhẹ "
                                   "so với GPU ở vài câu.")
        if st.button("Xóa lịch sử", key="clear"):
            st.session_state.history = []
        st.caption("Mỗi câu hỏi được trả lời độc lập: hệ không nhớ các câu trước.")
    return system, ("cuda" if choice.startswith("GPU") else "cpu")


def welcome() -> None:
    st.write("")
    st.markdown("## Hỏi về quy chế đào tạo, nhận câu trả lời kèm đúng điều khoản")
    st.markdown("Hệ thống tìm các khoản liên quan trong Quy chế đào tạo đại học của ĐHQGHN (Quyết định 3626/2022), "
                "đi theo quan hệ trong đồ thị tri thức để gom đủ căn cứ, rồi trả lời kèm nguyên văn.")
    st.markdown("**Thử một câu ví dụ**")
    examples = get_examples()[:WELCOME_EXAMPLES]
    for col, ex in zip(st.columns(len(examples)), examples):
        with col.container(border=True):
            st.markdown(f":blue-background[{ui.TYPE_LABELS.get(ex['type'], ex['type'])}]")
            st.button(ex["question"], key=f"welcome-{ex['id']}", on_click=ask_later, args=(ex["question"],),
                      width="stretch", type="tertiary")
    st.caption("Câu trả lời do mô hình sinh ra; hãy đối chiếu nguyên văn ở thẻ Căn cứ trước khi dùng. Đổi hệ trả lời "
               "và tùy chọn nâng cao ở thanh bên.")


def answer_column(view: service.AnswerView) -> None:
    with st.chat_message("assistant", avatar=str(LOGO)):
        st.markdown(ui.mark_citations(view.answer))
        st.markdown(ui.origin_summary(view.context))
        with st.expander("Chi tiết kỹ thuật"):
            cache = "lấy từ cache, không tốn phí" if view.cost_paid_usd == 0 else f"chi phí lần này ≈ ${view.cost_paid_usd:.4f}"
            st.caption(f"Hệ {ui.SYSTEM_NAMES.get(view.system, view.system)} (`{view.system}`) · mô hình `{view.model}` · "
                       f"{view.seconds:.1f} giây · {view.input_tokens:,} token vào, {view.output_tokens:,} token ra · "
                       f"≈ ${view.cost_usd:.4f} nếu gọi mới ({cache})".replace(",", "."))


def tab_can_cu(view: service.AnswerView) -> None:
    if view.system == "llm_only":
        st.caption("Hệ này không nhận ngữ cảnh từ quy chế: các điều khoản dưới đây là do mô hình tự nêu, cần đối chiếu.")
    if not (view.cited or view.coarse or view.invalid):
        st.info("Câu trả lời không trích dẫn điều khoản nào.")
    for c in view.cited:
        with st.container(border=True):
            st.markdown(f"**:blue[{c.heading}]**")
            flag = "" if c.in_context or view.system == "llm_only" else " · :orange[không có trong ngữ cảnh]"
            st.caption(f"{c.pages} · `{c.unit_id}`{flag}")
            short, cut = ui.shorten(c.text)
            st.markdown(ui.quote(short))
            if cut:
                with st.expander("Xem toàn bộ khoản"):
                    st.markdown(ui.quote(c.text))
    for article_id, title in view.coarse:
        with st.container(border=True):
            st.markdown(f"**:blue[{title}]**")
            st.caption(f"`{article_id}` · trích cả điều, không chỉ rõ khoản")
    for bad in view.invalid:
        st.warning(f"Trích dẫn không có trong quy chế: `{bad}`")


def tab_ngu_canh(view: service.AnswerView) -> None:
    summary = ui.graph_summary(view.context)
    st.markdown(summary or f"{len(view.context)} đoạn, theo thứ tự đưa cho mô hình.")
    cited = {c.unit_id for c in view.cited}
    for c in view.context:
        mark = " · :green[✓ được dẫn]" if c.unit_id in cited else ""
        with st.expander(f"{c.position}. {c.heading} · {ui.origin_badge(c.origin)}{mark}"):
            st.caption(f"`{c.unit_id}` · nguồn: {c.origin_label}")
            st.markdown(ui.quote(c.text))


def tab_do_thi(view: service.AnswerView) -> None:
    if view.t2c is not None:
        t = view.t2c
        if t["routed"]:
            st.markdown(f"**Text2Cypher:** câu được định tuyến (dấu hiệu: {', '.join(t['signals'])}).")
            if t["cypher"]:
                st.code(t["cypher"], language="cypher")
            added = ", ".join(u.removeprefix("qc3626.") for u in t["cypher_units"]) or "không có"
            st.caption(f"{t['n_rows']} dòng kết quả; đơn vị thêm: {added}"
                       + (f"; quay về ngữ cảnh GraphRAG ({t['fallback']})" if t["fallback"] else ""))
            if t["error"]:
                st.caption(f"Lỗi: {t['error']}")
        else:
            st.caption("Text2Cypher: câu không được định tuyến; dùng nguyên ngữ cảnh của GraphRAG.")
    cited = {c.unit_id for c in view.cited}
    dot, shown, total = ui.graph_dot(view.triples, cited)
    if not total:
        st.info("Không có quan hệ nào trên đồ thị mang đoạn có trong ngữ cảnh.")
        return
    st.caption("Các quan hệ hệ đã đi qua trên đồ thị tri thức và có nguồn nằm trong ngữ cảnh; nét đứt là quan hệ kế "
               "thừa qua nhóm điều kiện “hoặc”." + (f" Sơ đồ vẽ {shown}/{total} quan hệ, ưu tiên quan hệ có nguồn là khoản được dẫn và "
                  "quan hệ ở bước gần; đủ danh sách ở dưới." if shown < total else ""))
    st.graphviz_chart(dot, width="stretch")
    st.markdown(ui.graph_legend(view.triples, cited))
    with st.expander(f"Danh sách {total} quan hệ"):
        for t in [t for t in view.triples if t["in_context"]]:
            units = ", ".join(u.removeprefix("qc3626.") for u in t["units"])
            st.markdown(f"- bước {t['hop']}{' (kế thừa)' if t['via'] == 'inherited' else ''}: {t['sentence']} — `{units}`")


def detail_column(view: service.AnswerView) -> None:
    names = [f"Căn cứ · {len(view.cited) + len(view.coarse)}"]
    if view.context:
        names.append(f"Ngữ cảnh · {len(view.context)}")
    if view.system in service.GRAPH_SYSTEMS:
        names.append("Đồ thị")
    tabs = st.tabs(names)
    with tabs[0]:
        tab_can_cu(view)
    if view.context:
        with tabs[1]:
            tab_ngu_canh(view)
    if view.system in service.GRAPH_SYSTEMS:
        with tabs[-1]:
            tab_do_thi(view)


def turn(question: str, view: service.AnswerView | None = None, error: str | None = None) -> None:
    left, right = st.columns([11, 9], gap="large")
    with left:
        with st.chat_message("user", avatar=":material/person:"):
            st.markdown(question)
        if error:
            st.error(error)
        elif view is not None:
            answer_column(view)
    if view is not None:
        with right:
            detail_column(view)
    st.divider()


# --- Page ------------------------------------------------------------------------------------------------------------

def main() -> None:
    header()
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

    question = st.chat_input("Nhập câu hỏi về quy chế đào tạo…") or st.session_state.pop("pending", None)
    if not st.session_state.history and not question:
        welcome()
        return

    for item in st.session_state.history:
        turn(item["question"], item.get("view"), item.get("error"))

    if question:
        try:
            with st.spinner(f"Đang trả lời bằng {ui.SYSTEM_NAMES.get(system, system)}…"):
                view = service.ask(res, question, system)
            item = {"question": question, "view": view}
        except service.AppError as e:
            item = {"question": question, "error": str(e)}
        except Exception as e:
            item = {"question": question, "error": f"Lỗi khi trả lời ({type(e).__name__}: {e})."}
        st.session_state.history.append(item)
        turn(item["question"], item.get("view"), item.get("error"))


main()
