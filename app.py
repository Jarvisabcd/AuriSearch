import os
import json
import time
import sqlite3
import re
import asyncio
import aiohttp
from functools import partial
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
import pandas as pd
import streamlit as st
import plotly.express as px
from collections import Counter
import random
import chromadb
from chromadb.utils import embedding_functions
from openai import OpenAI, AsyncOpenAI

from auri_chat import inject_chat_prominence_styles, render_main_chat_launcher
from auri_search_suggest import (
    get_aggregated_suggestions,
    render_search_suggestions,
    should_show_suggestions,
)
from auri_reports import (
    append_search_round,
    build_query_entry,
    load_task_report,
    recompute_summary,
    render_report_section,
    render_safe_delete_section,
    save_task_report,
)
from paper_figure_extract import (
    FIGURE_BATCH_SIZE,
    agent_extract_from_figures_batch,
    extract_figures_for_query,
    finalize_imported_figures,
    list_saved_figure_entries,
    open_folder_in_file_manager,
)

# 项目目录（与 cwd 无关）；deploy_mof 登录后会写入 mof_auth_user_id，此时每人独立库与向量目录
_APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _mof_storage_key() -> str:
    uid = st.session_state.get("mof_auth_user_id")
    if uid is None:
        return "standalone"
    try:
        return str(int(uid))
    except (TypeError, ValueError):
        return "standalone"


def _mof_user_root(storage_key: str) -> str:
    if storage_key == "standalone":
        return _APP_DIR
    root = os.path.join(_APP_DIR, "user_data", storage_key)
    os.makedirs(root, exist_ok=True)
    return root


def get_db_path() -> str:
    return os.path.join(_mof_user_root(_mof_storage_key()), "mof_materials_async.db")


def get_paper_figures_dir() -> str:
    """OpenAlex + MinerU 提取的论文图片根目录（按用户隔离）。"""
    root = os.path.join(_mof_user_root(_mof_storage_key()), "paper_figures")
    os.makedirs(root, exist_ok=True)
    return root


FIGURE_GALLERY_HEIGHT = 280
FIGURE_THUMB_WIDTH = 140

DB_MOFS_DISPLAY_COLS = [
    "mof_name",
    "metal_node",
    "ligand",
    "electronic_conductivity",
    "conductivity_value",
    "test_conditions",
    "original_sentence",
    "doi_url",
]


def _open_figures_folder_callback() -> None:
    try:
        opened = open_folder_in_file_manager(get_paper_figures_dir())
        st.session_state["auri_figures_folder_msg"] = f"Opened in file manager: {opened}"
    except Exception as exc:
        st.session_state["auri_figures_folder_msg"] = f"Failed to open folder: {exc}"


def _mof_for_display(m: dict) -> dict:
    return {k: m.get(k, "") for k in DB_MOFS_DISPLAY_COLS}


def render_home_paper_figures_panel() -> None:
    """Paper image library: fixed-height scrollable thumbnails + 10-image batch Agent extraction and confirmation."""
    figures_dir = get_paper_figures_dir()
    _, total = list_saved_figure_entries(figures_dir, limit=1)
    all_entries, total = list_saved_figure_entries(
        figures_dir, limit=0 if total else 1
    )
    if total and not all_entries:
        all_entries, total = list_saved_figure_entries(figures_dir, limit=total)

    try:
        fig_box = st.container(border=True)  # type: ignore[call-arg]
    except TypeError:
        fig_box = st.container()
    with fig_box:
        st.markdown("##### 🖼️ Paper Image Library")
        head_l, head_r = st.columns([3, 1])
        with head_l:
            if total == 0:
                st.caption(
                    "No downloaded images yet. After you start a search, OpenAlex + MinerU will try to download and parse papers one by one."
                )
            else:
                st.caption(
                    f"**{total}** images in total; the gallery below is fixed at **{FIGURE_GALLERY_HEIGHT}px** height and scrollable."
                )
        with head_r:
            st.button(
                "📂 Open in Folder",
                key="auri_open_figures_folder",
                use_container_width=True,
                on_click=_open_figures_folder_callback,
                help="Open the image save directory in the system file manager",
            )

        msg = st.session_state.pop("auri_figures_folder_msg", None)
        if msg:
            if msg.startswith("Opened in"):
                st.success(msg)
            else:
                st.warning(msg)

        st.caption(f"Directory: `{figures_dir}`")

        if total == 0:
            return

        st.markdown(
            """
<style>
.auri-fig-scroll [data-testid="stImage"] img {
  max-height: 100px !important;
  object-fit: contain !important;
}
.auri-fig-scroll [data-testid="stImage"] { margin-bottom: 0.15rem; }
.auri-fig-scroll p { font-size: 0.72rem !important; margin: 0 !important; }
</style>
""",
            unsafe_allow_html=True,
        )

        try:
            gallery = st.container(height=FIGURE_GALLERY_HEIGHT)  # type: ignore[call-arg]
        except TypeError:
            gallery = st.container()
        with gallery:
            st.markdown('<div class="auri-fig-scroll">', unsafe_allow_html=True)
            row_size = 4
            for row_start in range(0, len(all_entries), row_size):
                cols = st.columns(row_size)
                for col, item in zip(cols, all_entries[row_start : row_start + row_size]):
                    path = item.get("saved_path", "")
                    with col:
                        if path and os.path.isfile(path):
                            st.image(path, width=FIGURE_THUMB_WIDTH)
                        else:
                            st.caption("(Missing)")
                        st.caption(str(item.get("filename", ""))[:28])

        st.markdown("---")
        st.markdown("##### 🔍 Figure information extraction (10 images per batch)")
        task_spec = st.session_state.get("auri_composed_task", "").strip()
        search_kw = st.session_state.get("mof_ui__user_intent", "").strip()
        if not task_spec and not search_kw:
            _prefs = st.session_state.get("mof_ui_prefs_blob") or {}
            task_spec = str(_prefs.get("last_task_spec") or "").strip()
        st.caption(
            f"Use Agent 3 to extract database fields by query keywords; each run processes **{FIGURE_BATCH_SIZE}** images, "
            "and confirmed imports can delete the corresponding images and the entire paper folder."
        )
        if search_kw:
            st.caption(f"Current search keyword: `{search_kw[:120]}`")

        st.session_state.setdefault("auri_fig_batch_offset", 0)
        st.session_state.setdefault("auri_fig_batch_pending", [])

        offset = int(st.session_state["auri_fig_batch_offset"])
        if offset > total:
            st.session_state["auri_fig_batch_offset"] = 0
            offset = 0
        remaining = max(0, total - offset)
        st.progress(
            min(1.0, offset / total) if total else 0.0,
            text=f"Processed {min(offset, total)} / {total} images, {remaining} remaining",
        )

        btn_col, _ = st.columns([2, 3])
        with btn_col:
            extract_btn = st.button(
                f"🤖 Extract next batch of {FIGURE_BATCH_SIZE} images",
                type="primary",
                key="auri_extract_fig_batch_btn",
                disabled=remaining <= 0 or not (API_KEY or "").strip(),
            )

        if extract_btn:
            if not (API_KEY or "").strip():
                st.error("Please fill in the LLM API Key in the sidebar first.")
            else:
                batch_entries = all_entries[offset : offset + FIGURE_BATCH_SIZE]
                query_for_agent = search_kw or task_spec
                with st.spinner(
                    f"Agent ({MODEL_EXTRACTOR}) is reading {len(batch_entries)} images…"
                ):
                    mofs, batch_log = agent_extract_from_figures_batch(
                        batch_entries,
                        query_for_agent,
                        task_spec,
                        api_key=(API_KEY or "").strip(),
                        base_url=BASE_URL,
                        model=MODEL_EXTRACTOR,
                        max_tokens=AGENT_MAX_TOKENS["extractor"],
                    )
                st.session_state["auri_fig_batch_pending"] = mofs
                st.session_state["auri_fig_batch_offset"] = offset + len(batch_entries)
                if mofs:
                    st.success(batch_log)
                else:
                    st.warning(batch_log or "No keyword-matching data was extracted in this batch.")

        pending = st.session_state.get("auri_fig_batch_pending") or []
        if pending:
            st.markdown("**Batch extraction results (database preview)**")
            display_rows = [_mof_for_display(m) for m in pending]
            st.dataframe(
                pd.DataFrame(display_rows),
                use_container_width=True,
                hide_index=True,
                column_config={
                    "mof_name": st.column_config.TextColumn("Material / system"),
                    "electronic_conductivity": st.column_config.TextColumn("Property and value"),
                    "conductivity_value": st.column_config.NumberColumn("Value", format="%.4g"),
                    "original_sentence": st.column_config.TextColumn("Evidence", width="medium"),
                    "doi_url": st.column_config.LinkColumn("Paper"),
                },
            )

            pick_options = [
                f"{i + 1}. {m.get('mof_name', '?')} — {m.get('electronic_conductivity', '')}"
                for i, m in enumerate(pending)
            ]
            picked = st.multiselect(
                "Select items to import",
                options=pick_options,
                default=pick_options,
                key="auri_fig_batch_multiselect",
            )
            picked_indices = [pick_options.index(x) for x in picked]

            delete_after = st.checkbox(
                "Delete source images after import; if a paper has no images left, delete its PDF/cache folder",
                value=True,
                key="auri_fig_batch_delete_after",
            )

            if st.button("✅ Confirm import selected items", key="auri_fig_batch_confirm", type="primary"):
                source_q = search_kw or task_spec or "figure_batch"
                inserted = 0
                skipped = []
                to_finalize = []
                for i in picked_indices:
                    row = dict(pending[i])
                    src_q = row.pop("_source_query", None) or source_q
                    row.pop("_source_figure_path", None)
                    row.pop("_source_paper_title", None)
                    row.pop("_source_figure_number", None)
                    ok, reason = check_and_insert_mof_sync(row, src_q)
                    if ok:
                        inserted += 1
                        to_finalize.append(pending[i])
                    else:
                        skipped.append(reason)
                cleanup_msg = ""
                if delete_after and to_finalize:
                    cleanup_msg = finalize_imported_figures(to_finalize, delete_files=True)
                st.session_state["auri_fig_batch_pending"] = []
                msg = f"Imported **{inserted}** items."
                if skipped:
                    msg += " Skipped: " + "; ".join(sorted(set(skipped))[:3])
                if cleanup_msg:
                    msg += f" {cleanup_msg}"
                st.session_state["auri_figures_batch_msg"] = msg
                st.rerun()

        batch_msg = st.session_state.pop("auri_figures_batch_msg", None)
        if batch_msg:
            st.success(batch_msg)


DEFAULT_AGENT_MODELS = {
    "extractor": "anthropic/claude-sonnet-4.6",
    "generator": "deepseek/deepseek-v4-pro",
    "judge": "openai/gpt-4o-mini",
    "chat": "openai/gpt-4o-mini",
}

# OpenRouter 未传 max_tokens 时部分模型默认 65536，会按上限预扣额度导致 402
AGENT_MAX_TOKENS = {
    "generator": 2048,
    "judge": 256,
    "extractor": 8192,
    "chat": 2048,
}


def _format_llm_error(exc: Exception) -> str:
    msg = str(exc)
    if "402" in msg or "requires more credits" in msg.lower():
        return (
            f"{msg}\n\n"
            "💡 OpenRouter pre-deducts balance based on the requested **max_tokens (output limit)**. "
            f"Current Agent 1/2/3 limits are "
            f"{AGENT_MAX_TOKENS['generator']} / {AGENT_MAX_TOKENS['judge']} / {AGENT_MAX_TOKENS['extractor']}. "
            "If still insufficient, please top up your OpenRouter balance, increase your key quota, or switch to a cheaper model."
        )
    return msg


def _log_agent_error(log_container, agent_name: str, exc: Exception, *, context: str = "") -> None:
    detail = _format_llm_error(exc)
    prefix = f"[{agent_name}]"
    if context:
        prefix += f" {context}"
    log_container.error(f"{prefix} {detail}")

FALLBACK_MODEL_OPTIONS = [
    DEFAULT_AGENT_MODELS["extractor"],
    DEFAULT_AGENT_MODELS["generator"],
    DEFAULT_AGENT_MODELS["judge"],
    "anthropic/claude-3.5-sonnet",
    "openai/gpt-4o",
    "google/gemini-2.0-flash-001",
    "deepseek/deepseek-chat",
]


@st.cache_data(ttl=600, show_spinner=False)
def fetch_provider_model_ids(api_key: str, base_url: str) -> tuple:
    """从 OpenRouter 兼容的 /v1/models 拉取模型 id 列表。返回 (ids, error_message)。"""
    if not (api_key or "").strip():
        return [], "Please fill in the LLM API Key first"
    base = (base_url or "https://openrouter.ai/api/v1").strip().rstrip("/")
    if base.endswith("/v1"):
        url = f"{base}/models"
    else:
        url = f"{base}/v1/models"
    try:
        req = Request(
            url,
            headers={
                "Authorization": f"Bearer {api_key.strip()}",
                "HTTP-Referer": "https://github.com/aurisearch",
                "X-Title": "AuriSearch",
            },
        )
        with urlopen(req, timeout=25) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        data = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(data, list):
            return [], "Model list format is invalid"
        ids = sorted(
            {
                str(m.get("id", "")).strip()
                for m in data
                if isinstance(m, dict) and m.get("id")
            }
        )
        return ids, ""
    except HTTPError as e:
        return [], f"HTTP {e.code}: {e.reason}"
    except URLError as e:
        return [], str(e.reason or e)
    except Exception as e:
        return [], str(e)


def _model_options_for_select(saved: str, catalog: list, role_default: str) -> list:
    opts = list(catalog) if catalog else list(FALLBACK_MODEL_OPTIONS)
    for mid in (saved, role_default):
        mid = (mid or "").strip()
        if mid and mid not in opts:
            opts.insert(0, mid)
    rd = (role_default or "").strip()
    if rd and rd in opts:
        opts.remove(rd)
        opts.insert(0, rd)
    return opts


def _ensure_model_session_defaults(prefs: dict) -> None:
    mapping = {
        "mof_ui__model_extractor": ("model_extractor", DEFAULT_AGENT_MODELS["extractor"]),
        "mof_ui__model_generator": ("model_generator", DEFAULT_AGENT_MODELS["generator"]),
        "mof_ui__model_judge": ("model_judge", DEFAULT_AGENT_MODELS["judge"]),
        "mof_ui__model_chat": ("model_chat", DEFAULT_AGENT_MODELS["chat"]),
    }
    for wkey, (pk, default) in mapping.items():
        if wkey not in st.session_state:
            st.session_state[wkey] = (prefs.get(pk) or default)


def _prop_rows_snapshot() -> list:
    """读取当前各性质输入框的值（回调在控件实例化之后执行，可安全读取）。"""
    n = len(st.session_state.get("auri_prop_values", [""]))
    return [
        str(st.session_state.get(f"auri_prop_input_{i}", ""))
        for i in range(n)
    ]


def _prop_clear_input_keys(old_count: int) -> None:
    for j in range(old_count):
        st.session_state.pop(f"auri_prop_input_{j}", None)


def _prop_add_after(idx: int) -> None:
    rows = _prop_rows_snapshot()
    rows.insert(idx + 1, "")
    old_n = len(st.session_state.get("auri_prop_values", rows))
    st.session_state["auri_prop_values"] = rows
    _prop_clear_input_keys(old_n)


def _prop_remove_at(idx: int) -> None:
    rows = _prop_rows_snapshot()
    if len(rows) <= 1:
        return
    rows.pop(idx)
    old_n = len(st.session_state.get("auri_prop_values", rows))
    st.session_state["auri_prop_values"] = rows
    _prop_clear_input_keys(old_n)


def _seed_dynamic_property_fields() -> None:
    """从 deploy 注入的偏好初始化可增减的性质行（仅首次，不写 widget 专用 key）。"""
    if st.session_state.get("auri_prop_fields_seeded"):
        return
    st.session_state["auri_prop_fields_seeded"] = True
    prefs = st.session_state.get("mof_ui_prefs_blob") or {}
    props = prefs.get("optional_props_list")
    if not isinstance(props, list):
        props = []
    props = [str(p).strip() for p in props if p and str(p).strip()]
    if not props:
        props = [""]
    st.session_state["auri_prop_values"] = props


def render_dynamic_property_fields() -> list:
    """渲染可 +/- 增减的性质输入行，返回非空性质列表供 composed_task 使用。"""
    _seed_dynamic_property_fields()
    rows = st.session_state.get("auri_prop_values", [""])
    n = len(rows)

    st.caption("✨ You can add multiple properties / metrics; the values will be written into the search task and passed to each Agent.")

    for i in range(n):
        c1, c2, c3 = st.columns([12, 1, 1])
        with c1:
            inp_kwargs = {
                "label": f"📐 Property / metric {i + 1} (optional)",
                "key": f"auri_prop_input_{i}",
                "placeholder": "For example: band gap eV, capacity mAh/g, mobility ..." if i == 0 else "",
            }
            wkey = f"auri_prop_input_{i}"
            if wkey not in st.session_state:
                inp_kwargs["value"] = rows[i] if i < len(rows) else ""
            st.text_input(**inp_kwargs)
        with c2:
            st.button(
                "➕",
                key=f"auri_prop_add_{i}",
                help="Add a new row below",
                on_click=_prop_add_after,
                args=(i,),
            )
        with c3:
            if n > 1:
                st.button(
                    "➖",
                    key=f"auri_prop_del_{i}",
                    help="Delete this row",
                    on_click=_prop_remove_at,
                    args=(i,),
                )

    return [
        str(st.session_state.get(f"auri_prop_input_{i}", "")).strip()
        for i in range(len(st.session_state.get("auri_prop_values", [""])))
        if str(st.session_state.get(f"auri_prop_input_{i}", "")).strip()
    ]


# ==========================================
# 页面基础配置
# ==========================================
st.set_page_config(page_title="AuriSearch", page_icon="🔍", layout="wide")

st.markdown(
    """
<style>
  :root {
    --mof-accent: #4f46e5;
    --mof-accent2: #0d9488;
    --mof-radius: 12px;
  }
  .block-container {
    padding-left: max(1.25rem, env(safe-area-inset-left, 0px)) !important;
    padding-right: max(1.25rem, env(safe-area-inset-right, 0px)) !important;
    max-width: min(1600px, 100%) !important;
  }
  @keyframes mofHeroIn {
    from { opacity: 0; transform: translateY(16px); }
    to { opacity: 1; transform: translateY(0); }
  }
  @keyframes mofGlowLine {
    0% { background-position: 0% 50%; }
    100% { background-position: 200% 50%; }
  }
  .mof-hero {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 1rem 1.25rem;
    padding: 1.1rem 1.25rem;
    margin-bottom: 0.75rem;
    border-radius: var(--mof-radius);
    background: linear-gradient(135deg, rgba(99, 102, 241, 0.08), rgba(13, 148, 136, 0.06));
    border: 1px solid rgba(99, 102, 241, 0.18);
    box-shadow: 0 8px 28px rgba(15, 23, 42, 0.06);
    animation: mofHeroIn 0.6s cubic-bezier(0.22, 1, 0.36, 1) both;
  }
  .mof-hero-icon {
    font-size: clamp(2.75rem, 7.5vw, 3.6rem);
    line-height: 1;
    filter: drop-shadow(0 4px 14px rgba(79, 70, 229, 0.35));
    animation: mofHeroIn 0.75s cubic-bezier(0.22, 1, 0.36, 1) 0.08s both;
  }
  .mof-hero-title {
    margin: 0;
    font-size: clamp(2.15rem, 6vw, 3.5rem);
    font-weight: 900;
    letter-spacing: -0.045em;
    line-height: 1.05;
    color: #0f172a;
    text-shadow:
      0 1px 0 rgba(255, 255, 255, 0.95),
      0 4px 3px rgba(15, 23, 42, 0.12),
      0 8px 32px rgba(67, 56, 202, 0.38),
      0 0 48px rgba(99, 102, 241, 0.22);
  }
  .mof-hero-sub {
    margin: 0.35rem 0 0 0;
    font-size: 0.95rem;
    color: #475569;
    line-height: 1.55;
    max-width: 52rem;
  }
  .mof-hero-tags {
    margin-top: 0.5rem;
    font-size: 0.82rem;
    color: #64748b;
  }
  .mof-divider {
    height: 2px;
    border: none;
    border-radius: 2px;
    margin: 1rem 0 1.25rem 0;
    background: linear-gradient(90deg, transparent, var(--mof-accent), var(--mof-accent2), transparent);
    background-size: 200% auto;
    animation: mofGlowLine 6s linear infinite;
    opacity: 0.85;
  }
  section[data-testid="stSidebar"] > div {
    background: linear-gradient(180deg, #f8fafc 0%, #ffffff 55%, #f1f5f9 100%) !important;
  }
  section[data-testid="stSidebar"] .auri-sidebar-brand {
    font-size: clamp(1.45rem, 3.4vw, 2rem);
    font-weight: 900;
    letter-spacing: -0.035em;
    line-height: 1.15;
    margin: 0.1rem 0 0.35rem 0;
    color: #1e1b4b;
    text-shadow: 0 2px 14px rgba(99, 102, 241, 0.35);
  }
  section[data-testid="stSidebar"] .block-container {
    border-right: 1px solid #e2e8f0;
    padding-top: 0.5rem !important;
  }
  section[data-testid="stSidebar"] h2 {
    font-size: 1.05rem !important;
    margin-top: 0.35rem !important;
    margin-bottom: 0.65rem !important;
    padding-bottom: 0.35rem !important;
    border-bottom: 2px solid #e2e8f0 !important;
    color: #0f172a !important;
  }
  section[data-testid="stSidebar"] [data-testid="stMarkdown"] p {
    margin-bottom: 0.5rem !important;
  }
  section[data-testid="stSidebar"] [data-testid="stTextInput"] > div > div {
    border: 1px solid #94a3b8 !important;
    border-radius: 8px !important;
    background-color: #ffffff !important;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06) !important;
  }
  section[data-testid="stSidebar"] [data-testid="stTextInput"] input {
    color: #0f172a !important;
  }
  section[data-testid="stSidebar"] [data-testid="stNumberInput"] > div > div {
    border: 1px solid #94a3b8 !important;
    border-radius: 8px !important;
    background-color: #ffffff !important;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06) !important;
  }
  section[data-testid="stSidebar"] [data-testid="stSlider"] {
    padding: 0.5rem 0.35rem 0.75rem 0.35rem !important;
    margin-bottom: 0.25rem !important;
    border: 1px solid #cbd5e1 !important;
    border-radius: 8px !important;
    background: #ffffff !important;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05) !important;
  }
  section[data-testid="stSidebar"] [data-testid="stSelectbox"] > div > div {
    border: 1px solid #94a3b8 !important;
    border-radius: 8px !important;
    background-color: #ffffff !important;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06) !important;
  }
  section[data-testid="stSidebar"] input:focus,
  section[data-testid="stSidebar"] [data-baseweb="select"]:focus-within {
    outline: none !important;
  }
  section[data-testid="stSidebar"] [data-testid="stTextInput"] > div > div:focus-within,
  section[data-testid="stSidebar"] [data-testid="stNumberInput"] > div > div:focus-within,
  section[data-testid="stSidebar"] [data-testid="stSelectbox"] > div > div:focus-within {
    border-color: #4f46e5 !important;
    box-shadow: 0 0 0 2px rgba(79, 70, 229, 0.22) !important;
  }
  .main button[kind="primary"] {
    border-radius: 10px !important;
    transition: transform 0.18s ease, box-shadow 0.22s ease, filter 0.15s ease !important;
  }
  .main button[kind="primary"]:hover {
    transform: translateY(-2px);
    box-shadow: 0 8px 24px rgba(79, 70, 229, 0.35) !important;
    filter: brightness(1.03);
  }
  .main h3 { animation: mofHeroIn 0.5s ease both; }
  .main [data-testid="stVerticalBlockBorderWrapper"] {
    animation: mofHeroIn 0.52s cubic-bezier(0.22, 1, 0.36, 1) 0.06s both;
  }
  @media (max-width: 768px) {
    .block-container { padding-left: 1rem !important; padding-right: 1rem !important; }
  }
</style>
""",
    unsafe_allow_html=True,
)

# ==========================================
# 1. 侧边栏：API 与 异构模型配置区
# ==========================================
with st.sidebar:
    st.markdown(
        '<p class="auri-sidebar-brand">🔍 AuriSearch</p>',
        unsafe_allow_html=True,
    )
    st.caption("General materials · Dual-source retrieval · Multi-agent pipeline")
    st.markdown("---")
    st.header("⚙️ Engines and API")
    API_KEY = st.text_input("LLM API Key", type="password", value="")
    BASE_URL = st.text_input("LLM Base URL", value="https://openrouter.ai/api/v1")
    TAVILY_KEY = st.text_input("Tavily API Key", type="password", value="")
    
    st.markdown("---")
    st.markdown("🤖 **Heterogeneous model matrix (OpenRouter)**")

    _prefs_blob = st.session_state.get("mof_ui_prefs_blob") or {}
    _ensure_model_session_defaults(_prefs_blob)
    _catalog, _model_err = fetch_provider_model_ids(API_KEY, BASE_URL)
    if _model_err and API_KEY:
        st.caption(f"⚠️ Model list: {_model_err} (fallback list in use)")
    elif not API_KEY:
        st.caption("Fill in the LLM API Key to fetch available model IDs from the API.")
    if st.button("🔄 Refresh Model List", key="auri_refresh_models"):
        fetch_provider_model_ids.clear()
        st.rerun()

    MODEL_EXTRACTOR = st.selectbox(
        "Agent 3: Extractor (core role, strongest model)",
        options=_model_options_for_select(
            _prefs_blob.get("model_extractor"),
            _catalog,
            DEFAULT_AGENT_MODELS["extractor"],
        ),
        key="mof_ui__model_extractor",
    )
    MODEL_GENERATOR = st.selectbox(
        "Agent 1: Strategy generation (needs logical exploration)",
        options=_model_options_for_select(
            _prefs_blob.get("model_generator"),
            _catalog,
            DEFAULT_AGENT_MODELS["generator"],
        ),
        key="mof_ui__model_generator",
    )
    MODEL_JUDGE = st.selectbox(
        "Agent 2: Deduplication judge (fast and inexpensive)",
        options=_model_options_for_select(
            _prefs_blob.get("model_judge"),
            _catalog,
            DEFAULT_AGENT_MODELS["judge"],
        ),
        key="mof_ui__model_judge",
    )
    st.caption(
        f"Output token limits (to avoid OpenRouter 402): strategy {AGENT_MAX_TOKENS['generator']} · "
        f"judge {AGENT_MAX_TOKENS['judge']} · extractor {AGENT_MAX_TOKENS['extractor']} · "
        f"chat {AGENT_MAX_TOKENS['chat']}"
    )

    st.markdown("---")
    st.markdown("🎯 **Concurrency and storage**")
    target_queries_ui = st.slider("How many new queries per run? (concurrent)", min_value=1, max_value=5, value=2)
    CACHE_EXPIRATION_DAYS = st.number_input("Vector cache expiration time (days)", min_value=1, max_value=365, value=7)

    st.markdown("---")
    MODEL_CHAT = st.selectbox(
        "Chat assistant model",
        options=_model_options_for_select(
            _prefs_blob.get("model_chat"),
            _catalog,
            DEFAULT_AGENT_MODELS["chat"],
        ),
        key="mof_ui__model_chat",
    )
    st.caption("Click **🤖 Open Smart Assistant** below the main title to open the chat dialog; preferences can sync to the search form.")

# ==========================================
# 2. 数据库与客户端初始化
# ==========================================
def init_sqlite_db():
    conn = sqlite3.connect(get_db_path(), check_same_thread=False)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS mof_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mof_name TEXT NOT NULL,
            normalized_name TEXT NOT NULL UNIQUE, 
            metal_node TEXT,
            ligand TEXT,
            electronic_conductivity TEXT,
            conductivity_value REAL, 
            test_conditions TEXT,
            original_sentence TEXT,
            doi_url TEXT,
            source_query TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

init_sqlite_db()

def normalize_mof_name(name: str) -> str:
    if not name: return ""
    return re.sub(r'[^a-z0-9]', '', name.lower())

def get_already_found_mofs():
    """Read imported material names so Agent 1 can avoid redundant search regions."""
    try:
        conn = sqlite3.connect(get_db_path())
        df = pd.read_sql_query("SELECT mof_name FROM mof_data ORDER BY timestamp DESC LIMIT 30", conn)
        conn.close()
        return [str(name) for name in df['mof_name'].tolist()]
    except: return[]

collection = None
chroma_client = None
sync_client = None
async_client = None

if (API_KEY or "").strip() and (TAVILY_KEY or "").strip():
    sync_client = OpenAI(api_key=API_KEY.strip(), base_url=BASE_URL)
    async_client = AsyncOpenAI(api_key=API_KEY.strip(), base_url=BASE_URL)

    @st.cache_resource
    def get_chromadb(storage_key: str, _api_key: str, _base_url: str):
        chroma_dir = os.path.join(_mof_user_root(storage_key), "mof_async_cache")
        os.makedirs(chroma_dir, exist_ok=True)
        client = chromadb.PersistentClient(path=chroma_dir)
        ef = embedding_functions.OpenAIEmbeddingFunction(
            api_key=_api_key, api_base=_base_url, model_name="text-embedding-3-small"
        )
        coll = client.get_or_create_collection(
            name="mof_evolution_memory", embedding_function=ef, metadata={"hnsw:space": "cosine"}
        )
        return client, coll

    chroma_client, collection = get_chromadb(
        _mof_storage_key(), API_KEY.strip(), BASE_URL.strip()
    )
elif not (API_KEY or "").strip() or not (TAVILY_KEY or "").strip():
    st.warning("👈 Please configure the LLM API Key and Tavily API Key in the sidebar to enable search and the assistant.")

def cleanup_expired_vector_cache(log_container):
    if collection is None or collection.count() == 0:
        return
    threshold_time = int(time.time()) - (CACHE_EXPIRATION_DAYS * 24 * 3600)
    try:
        expired_data = collection.get(where={"timestamp": {"$lt": threshold_time}})
        expired_ids = expired_data.get("ids",[])
        if expired_ids:
            collection.delete(ids=expired_ids)
            log_container.info(f"🧹 **[TTL]** Automatically removed **{len(expired_ids)}** cached search terms older than {CACHE_EXPIRATION_DAYS} days to free up space for new literature mining!")
    except: pass

# ==========================================
# 3. 异步并发工具包 (Tavily + S2)
# ==========================================
async def async_search_tavily(query: str, session: aiohttp.ClientSession):
    url = "https://api.tavily.com/search"
    payload = {"api_key": TAVILY_KEY, "query": query, "search_depth": "advanced", "max_results": 10}
    try:
        async with session.post(url, json=payload) as resp:
            if resp.status == 200:
                data = await resp.json()
                return "\n".join([f"[Tavily]\nTitle: {r.get('title')}\nURL: {r.get('url')}\nContent: {r.get('content')}\n" for r in data.get("results",[])])
    except Exception as e: return f"[Tavily Error] {e}"
    return ""

async def async_search_s2(query: str, session: aiohttp.ClientSession):
    url = f"https://api.semanticscholar.org/graph/v1/paper/search?query={query}&limit=10&fields=title,abstract,externalIds,url"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status == 200:
                data = await resp.json()
                result_str = ""
                for p in data.get('data',[]):
                    doi = p.get('externalIds', {}).get('DOI', 'N/A')
                    result_str += f"[S2]\nTitle: {p.get('title')}\nDOI: {doi}\nURL: {p.get('url')}\nAbstract: {p.get('abstract')}\n\n"
                return result_str
    except Exception as e: return f"[S2 Error] {e}"
    return ""

# ==========================================
# 4. 异构多智能体架构核心 (Agents)
# ==========================================

def build_composed_search_task(
    material_focus: str,
    search_requirements: str,
    optional_props: list,
    extra_notes: str = "",
) -> str:
    """将材料范围、搜索要求、选填性质与备注拼成一条任务说明，供各 Agent 使用（不改变下游流水线）。"""
    lines = []
    mf = (material_focus or "").strip()
    sr = (search_requirements or "").strip()
    if mf:
        lines.append(f"[Target material / system] {mf}")
    lines.append(f"[Search requirements and focus] {sr if sr else '(Please perform a broad search using materials / chemistry / physics / biology literature)'}")
    extras = [str(p).strip() for p in (optional_props or []) if p and str(p).strip()]
    if extras:
        lines.append("[User-added properties / metrics (use these explicitly in search-term design and literature extraction)]")
        for idx, item in enumerate(extras, 1):
            lines.append(f"  {idx}. {item}")
    note = (extra_notes or "").strip()
    if note:
        lines.append(f"[User notes / remarks (consider these during search and extraction)]\n{note}")
    return "\n".join(lines)


def agent_generator(user_intent: str, avoid_list: list, num_queries: int, log_container) -> list:
    log_container.info(f"🧠 **Agent 1 ({MODEL_GENERATOR})** is formulating a deep exploration strategy...")
    
    already_found = get_already_found_mofs()
    
    strategies = [
        "Search for the latest authoritative reviews / perspectives on this topic, summarize common English search expressions, and cover the last five years",
        "Search for papers or preprints containing structured experimental numbers, such as data tables, supplementary materials, or database entries",
        "Approach the topic through alternative names, abbreviations, brand names, and synonyms to avoid literal repetition with existing search terms",
        "Add professional qualifiers such as experimental methods, test geometry, instruments, or operating conditions to increase the chance of hitting papers with numeric results",
        "Combine theory / computation / simulation with experiment-comparison papers to uncover paragraphs with explicit comparative numbers",
    ]
    random_strategy = random.choice(strategies)
    
    system_prompt = f"""You are a high-throughput literature search expert for materials and interdisciplinary science. The user may define search goals across the broad categories of chemistry, materials science, physics, and biology.
Your task is to generate several search terms that can be handed to search engines and academic databases; each term should target papers likely to contain explicit experimental or characterization numbers.
Even when the overall requirement is the same, you must explore the search space from different angles and avoid repeating existing ideas.
If the user task includes a list of added properties or metrics, the search terms and the `entities` field must explicitly cover them (do not ignore them).
[Suggested exploration strategy]: {random_strategy}
[Imported material names already in the database (avoid this range if possible)]: {already_found if already_found else 'none'}
[Strict blacklist of search terms (must not be used)]: {avoid_list if avoid_list else 'none'}

Return JSON only: {{"queries":[{{"query": "search term 1", "entities": "material/system, key component or structure, target property or phenomenon"}}]}}"""

    try:
        response = sync_client.chat.completions.create(
            model=MODEL_GENERATOR,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"User task description:\n{user_intent}\n\n"
                        f"Please avoid old terms and blacklisted terms, and provide about {num_queries} distinct new search terms (a few extra are fine for filtering)."
                    ),
                },
            ],
            response_format={"type": "json_object"},
            max_tokens=AGENT_MAX_TOKENS["generator"],
        )
        data = json.loads(response.choices[0].message.content).get("queries",[])
        valid_data =[d for d in data if d.get('query') and str(d.get('query')).strip() != ""]
        if valid_data: log_container.write(f"✨ Generated strategies: {[d['query'] for d in valid_data]}")
        return valid_data
    except Exception as e:
        _log_agent_error(log_container, "Agent 1", e, context=f"model={MODEL_GENERATOR}")
        return[]

def check_semantic_duplicate(query: str, entities: str, log_container) -> bool:
    """Agent 2 (deduplication judge): uses ChromaDB and MODEL_JUDGE"""
    if not query or not query.strip():
        return True
    if collection is None or collection.count() == 0:
        return False
    
    try:
        results = collection.query(query_texts=[query], n_results=1, include=["distances", "documents", "metadatas"])
    except Exception as e:
        log_container.warning(f"[Agent 2] Vector query error: query={query}; entities={entities}; error={e}")
        return False

    if not results['distances'] or len(results['distances'][0]) == 0: return False
    
    dist = results['distances'][0][0]
    old_query = results['documents'][0][0]
    old_metadata = results['metadatas'][0][0] if results['metadatas'] else {}
    old_entities = old_metadata.get("entities", "")
    
    if dist <= 0.05:
        set_new = set([e.strip().lower() for e in entities.split(",") if e.strip()])
        set_old = set([e.strip().lower() for e in old_entities.split(",") if e.strip()])
        if set_new == set_old and len(set_new) > 0:
            log_container.error(f"🚫 **[Vector funnel]** blocked: '{query}' is highly redundant in both vector and entity space.")
            return True
        else: dist = 0.10 

    if 0.05 < dist <= 0.25:
        prompt = f"Judge whether '{query}' and '{old_query}' are highly overlapping for literature search. Output <REDUNDANT> if overlapping, and <PROCEED> if they are meaningfully different."
        try:
            res = sync_client.chat.completions.create(
                model=MODEL_JUDGE,
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
                max_tokens=AGENT_MAX_TOKENS["judge"],
            )
            if "<REDUNDANT>" in res.choices[0].message.content.strip():
                log_container.warning(f"⚖️ **[Agent 2 judge ({MODEL_JUDGE})]** blocked: '{query}' is a redundant search.")
                return True
            else:
                log_container.success(f"⚖️ **[Agent 2 judge ({MODEL_JUDGE})]** passed: '{query}' looks novel.")
        except Exception as e:
            log_container.warning(f"[Agent 2] Judge call failed: query={query}; old_query={old_query}; error={e}")
            pass 
    return False

async def agent_extractor_async(
    raw_text: str, query_name: str, log_container, task_spec: str
) -> list:
    """Agent 3: aggressive extraction mode (field names match the database schema and are semantically suitable for general material records)."""
    if not raw_text.strip(): return[]
    
    prompt = f"""You are an extremely rigorous scientific literature information extraction expert (crossing chemistry / materials / physics / biology). Read the following large literature excerpt:
{raw_text[:100000]}

[User overall task and focus]
{task_spec}

Task: Scan the literature globally and extract material or system records that match the user's focus; each record must include a clearly located numeric property in the text (e.g. conductivity, band gap, capacity, mobility, elastic modulus, catalytic activity, quantum yield, Kd, IC50, etc. — according to the user's task), together with the material/system identifier and the original evidence sentence.
⚠️ [Extreme high-throughput requirements]:
1. Prefer over-extraction to missing data: if multiple materials and corresponding numbers appear in reviews, comparative experiments, tables, or supplementary materials, split them into multiple JSON objects; do not keep only the first one.
2. Field semantics (JSON keys must match exactly so the program can import them):
   - `mof_name`: the main name or most specific identifier of the material/system/sample (do not only write MOF just because the key contains mof; fill this field for any material).
   - `metal_node`: optional structural/compositional dimension 1 (e.g. element, dopant, phase, support); use "" if none.
   - `ligand`: optional structural/compositional dimension 2 (e.g. second component, ligand, solvent, substrate, brief biological target description); use "" if none.
   - `electronic_conductivity`: a human-readable string summarizing the property name plus the original value and units.
   - `conductivity_value`: convert this property into a single float; if the user specified a unified unit, convert to that unit; if conversion is not reliable, use 0 and keep the original wording in electronic_conductivity.
   - `test_conditions`: brief test conditions, temperature, frequency, atmosphere, etc.; use "" if none.
   - `original_sentence`: copy the evidence sentence verbatim from the literature.
   - `doi_url`: paper link or DOI text; use "" if none.
3. Do not output items that are clearly unrelated to the user's task.

You must return a strictly valid JSON object. Do not output Markdown; start directly with {{!
Format:
{{
  "mofs":[ 
    {{"mof_name": "...", "metal_node": "...", "ligand": "...", "electronic_conductivity": "...", "conductivity_value": 0.0015, "test_conditions": "...", "original_sentence": "...", "doi_url": "..."}} 
  ]
}}"""

    raw_content = ""
    try:
        response = await async_client.chat.completions.create(
            model=MODEL_EXTRACTOR,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=AGENT_MAX_TOKENS["extractor"],
        )
        raw_content = response.choices[0].message.content.strip()
        
        import re
        json_str = re.sub(r"^```(?:json)?\s*", "", raw_content, flags=re.IGNORECASE)
        json_str = re.sub(r"\s*```$", "", json_str)
        json_str = json_str.strip()

        data = json.loads(json_str).get("mofs",[])
        return data
        
    except Exception as e: 
        safe_preview = raw_content[:300].replace('\n', ' ') if raw_content else "empty string or API rejection"
        log_container.error(
            f"Agent 3 extraction error: model={MODEL_EXTRACTOR}; query={query_name}; task_len={len(task_spec or '')}; "
            f"raw_preview={safe_preview}; error={_format_llm_error(e)}"
        )
        return[]

# ==========================================
# 5. 异步并发执行流水线
# ==========================================
async def process_single_query(
    item: dict, session: aiohttp.ClientSession, log_container, task_spec: str
):
    query = item["query"]
    tavily_raw, s2_raw = await asyncio.gather(async_search_tavily(query, session), async_search_s2(query, session))
    combined_raw = tavily_raw + "\n" + s2_raw
    extracted_mofs = await agent_extractor_async(combined_raw, query, log_container, task_spec)

    figures: list = []
    paper_records: list = []
    figure_log = ""
    try:
        loop = asyncio.get_running_loop()
        _figure_filter = {"enabled": False}
        figures, paper_records, figure_log = await loop.run_in_executor(
            None,
            partial(
                extract_figures_for_query,
                query,
                get_paper_figures_dir(),
                0,
                task_spec,
                _figure_filter,
            ),
        )
        if figure_log:
            log_container.info(f"🖼️ **OpenAlex + MinerU** `{query}`\n{figure_log}")
        if paper_records:
            ok_n = sum(1 for p in paper_records if p.get("status") == "parsed")
            log_container.success(
                f"🖼️ Parsed **{ok_n}** papers (total {len(figures)} images)"
                f" → Please review them in the 'Paper Agent extraction and import confirmation' section below"
            )
        elif figures:
            log_container.success(
                f"🖼️ Saved **{len(figures)}** paper images → `{get_paper_figures_dir()}`"
            )
    except Exception as exc:
        figure_log = f"[Figure Pipeline Error] {exc}"
        log_container.warning(
            f"🖼️ Paper image extraction skipped: query={query}; task_spec_len={len(task_spec or '')}; error={exc}"
        )

    return {
        "query": query,
        "entities": item.get("entities", ""),
        "mofs": extracted_mofs,
        "raw_text": combined_raw,
        "figures": figures,
        "paper_records": paper_records,
        "figure_log": figure_log,
    }

async def run_parallel_pipeline(valid_queries: list, log_container, task_spec: str):
    async with aiohttp.ClientSession() as session:
        tasks = [
            process_single_query(item, session, log_container, task_spec)
            for item in valid_queries
        ]
        return await asyncio.gather(*tasks)

def check_and_insert_mof_sync(mof_data: dict, source_query: str):
    conn = sqlite3.connect(get_db_path())
    cursor = conn.cursor()
    mof_name = mof_data.get("mof_name", "Unknown")
    norm_name = normalize_mof_name(mof_name)
    if not norm_name or norm_name == "unknown": return False, f"Invalid material name"

    cursor.execute("SELECT mof_name FROM mof_data WHERE normalized_name = ?", (norm_name,))
    if cursor.fetchone():
        conn.close()
        return False, "This material already exists in the database"
        
    try: c_val = float(mof_data.get("conductivity_value", 0))
    except: c_val = 0.0

    try:
        cursor.execute('''INSERT INTO mof_data (mof_name, normalized_name, metal_node, ligand, electronic_conductivity, conductivity_value, test_conditions, original_sentence, doi_url, source_query) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', 
            (mof_name, norm_name, mof_data.get("metal_node", ""), mof_data.get("ligand", ""), mof_data.get("electronic_conductivity", ""), c_val, mof_data.get("test_conditions", ""), mof_data.get("original_sentence", ""), mof_data.get("doi_url", ""), source_query))
        conn.commit()
        return True, "New material imported successfully"
    except sqlite3.IntegrityError: return False, "Concurrent write conflict"
    finally: conn.close()

# ==========================================
# 6. 前端 UI 主入口
# ==========================================
st.markdown(
    """
<div class="mof-hero">
  <div class="mof-hero-icon" aria-hidden="true">🔍</div>
  <div>
    <p class="mof-hero-title">AuriSearch</p>
    <p class="mof-hero-sub">
      <strong>AuriSearch</strong> — intelligent mining of materials and interdisciplinary literature:
      <strong>Tavily + Semantic Scholar + OpenAlex(OA PDF)</strong> search,
      <strong>MinerU</strong> parses OA papers one by one and extracts figures,
      below you can <strong>run an Agent to recognize text + images in one click</strong> and confirm import;
      <strong>DeepSeek + GPT + Claude</strong> collaborate as a three-Agent system;
      specify the material scope, search requirements, and optional property keywords to automatically expand search terms, deduplicate with vectors, and import structured results.
    </p>
    <p class="mof-hero-tags">🔍 AuriSearch · 📚 dual-source literature · 🧬 materials · 🔢 numerical evidence · 💾 SQLite</p>
  </div>
</div>
<hr class="mof-divider" />
""",
    unsafe_allow_html=True,
)

render_home_paper_figures_panel()
st.markdown('<hr class="mof-divider" />', unsafe_allow_html=True)

# Before render_main_chat_launcher: if 'Start search' was clicked in this run, close the assistant first (otherwise the popup opens first)
if st.session_state.get("auri_start_search_btn"):
    st.session_state["auri_chat_session_active"] = False
    st.session_state.pop("auri_chat_dialog_open", None)
    st.session_state.pop("auri_chat_awaiting_reply", None)

render_main_chat_launcher(
    st,
    api_key=(API_KEY or "").strip(),
    base_url=BASE_URL,
    model=st.session_state.get("mof_ui__model_chat", DEFAULT_AGENT_MODELS["chat"]),
    username=st.session_state.get("mof_auth_email") or st.session_state.get("mof_auth_username", ""),
)

try:
    _task_container = st.container(border=True)  # type: ignore[call-arg]
except TypeError:
    _task_container = st.container()
with _task_container:
    st.markdown("##### 🎯 Search task configuration")
    st.caption("📌 Please fill in at least the 'Search requirements' field; the material name and property fields below are optional.")

    material_focus = st.text_input(
        "🧱 Target material or material class (optional)",
        placeholder="For example: a MOF / perovskite / silicon anode / protein complex / quantum dot ... You may leave this blank and describe the search intent below.",
        value="",
    )
    search_requirements = st.text_input(
        "📋 Search requirements and focus (required)",
        placeholder="For example: collect the band gap and synthesis methods of a material class from the last five years, and preserve the original sentences containing numeric values...",
        key="mof_ui__user_intent",
    )

    # ── 搜索推荐面板 ──────────────────────────────────────────────────────────
    _current_input = st.session_state.get("mof_ui__user_intent", "").strip()
    _suggest_key = "auri_suggest_container"

    # LLM 补全开关（右侧小 toggle）
    _sug_col_main, _sug_col_toggle = st.columns([5, 2])
    with _sug_col_toggle:
        _use_llm_sug = st.toggle(
            "✨ AI autocomplete",
            value=False,
            key="auri_suggest_use_llm",
            help="When enabled, AI will generate smarter autocomplete suggestions (each input change triggers an API call and may be slightly slower)",
        )

    if should_show_suggestions(_current_input, _suggest_key):
        # 收集推荐（轻量本地优先，LLM 可选）
        _chat_memory = st.session_state.get("auri_chat_memory") or {}
        _suggestions = get_aggregated_suggestions(
            partial_input=_current_input,
            db_path=get_db_path(),
            collection=collection,
            chat_memory=_chat_memory,
            api_key=(API_KEY or "").strip(),
            base_url=BASE_URL,
            model=st.session_state.get("mof_ui__model_chat", DEFAULT_AGENT_MODELS["chat"]),
            use_llm=_use_llm_sug and bool((API_KEY or "").strip()),
            total_limit=8,
        )
        if _suggestions:
            with _sug_col_main:
                render_search_suggestions(
                    st,
                    _suggestions,
                    input_key="mof_ui__user_intent",
                    container_key=_suggest_key,
                )
    # ─────────────────────────────────────────────────────────────────────────

    property_values = render_dynamic_property_fields()

    task_remark = st.text_area(
        "📝 Additional notes or remarks (optional)",
        value="",
        height=120,
        placeholder="Write any other instructions you want the LLM to follow, such as preferred literature type, exclusion criteria, unit conventions, language scope, or time range; leave blank to add nothing.",
    )

_search_req = st.session_state.get("mof_ui__user_intent", search_requirements or "")
composed_task = build_composed_search_task(
    material_focus,
    _search_req,
    property_values,
    task_remark,
)

start_btn = st.button(
    "🚀 Start AuriSearch web-scale search",
    type="primary",
    key="auri_start_search_btn",
)
st.markdown('<hr class="mof-divider" />', unsafe_allow_html=True)

if start_btn:
    # 启动检索时不要弹出聊天助手（避免与检索进度抢焦点）
    st.session_state["auri_chat_session_active"] = False
    st.session_state.pop("auri_chat_dialog_open", None)
    st.session_state.pop("auri_chat_awaiting_reply", None)

    _sr = (
        st.session_state.get("mof_ui__user_intent") or search_requirements or ""
    ).strip()
    _ak = (API_KEY or "").strip()
    _tk = (TAVILY_KEY or "").strip()
    if not _sr:
        st.error("Please fill in 'Search requirements and focus (required)' first.")
    elif not _ak or not _tk:
        st.error("Please fill in the LLM API Key and Tavily API Key in the sidebar first.")
    elif sync_client is None:
        st.error("The API client is not ready. Please verify the keys and refresh the page to try again.")
    else:
        composed_task = build_composed_search_task(
            material_focus,
            _sr,
            property_values,
            task_remark,
        )
        st.session_state["auri_composed_task"] = composed_task
        try:
            with st.status(f"Running deep exploration:\n{composed_task}", expanded=True) as status:
                cleanup_expired_vector_cache(st)

                st.markdown(f"### 🤖 1️⃣ Strategy generation engine ({MODEL_GENERATOR})")
                step1_container = st.container()
                valid_queries, avoid_list, attempts = [], [], 0

                while len(valid_queries) < target_queries_ui and attempts < 6:
                    needed = target_queries_ui - len(valid_queries)
                    generated = agent_generator(
                        composed_task, avoid_list, needed, step1_container
                    )
                    for item in generated:
                        q, ent = item.get("query"), item.get("entities", "")
                        if check_semantic_duplicate(q, ent, step1_container):
                            avoid_list.append(q)
                        else:
                            valid_queries.append(item)
                            avoid_list.append(q)
                    attempts += 1

                if not valid_queries:
                    status.update(
                        label="It is now hard to generate non-duplicate new search terms in the current search space. Please adjust the task description and try again.",
                        state="error",
                    )
                else:
                    st.markdown(f"### 🌐 2️⃣ Async concurrent parsing network ({MODEL_EXTRACTOR})")
                    step2_container = st.container()
                    step2_container.info("⚡ Using the top-tier model for concurrent literature reading and data cleaning...")
                    parallel_results = asyncio.run(
                        run_parallel_pipeline(valid_queries, step2_container, composed_task)
                    )

                    st.markdown("### 💾 3️⃣ Import result settlement")
                    total_found = 0
                    per_query_stats = []

                    for res in parallel_results:
                        query, mofs, raw_text = res["query"], res["mofs"], res["raw_text"]
                        figs = res.get("figures") or []
                        if figs:
                            with st.expander(
                                f"🖼️ `{query}` paper images ({len(figs)} images)"
                            ):
                                try:
                                    scroll_f = st.container(height=220)  # type: ignore[call-arg]
                                except TypeError:
                                    scroll_f = st.container()
                                with scroll_f:
                                    for fig in figs[:24]:
                                        path = fig.get("saved_path")
                                        if path and os.path.isfile(path):
                                            st.image(
                                                path,
                                                width=160,
                                                caption=(
                                                    f"{fig.get('paper_title', '')[:40]} — "
                                                    f"Fig.{fig.get('figure_number', '?')}"
                                                ),
                                            )
                                if len(figs) > 24:
                                    st.caption(f"{len(figs) - 24} more images are in `{get_paper_figures_dir()}`")
                        if res.get("figure_log"):
                            st.caption(res["figure_log"][:2000])
                        with st.expander(f"🌐 View raw dual-source literature snippets for `{query}`"):
                            st.text(raw_text[:8000])

                        inserted_count = 0
                        failed_reasons = []
                        for m in mofs:
                            success, reason = check_and_insert_mof_sync(m, query)
                            if success:
                                inserted_count += 1
                            else:
                                failed_reasons.append(reason)
                        total_found += inserted_count
                        per_query_stats.append(
                            build_query_entry(
                                query,
                                res.get("entities", ""),
                                mofs,
                                raw_text,
                                inserted_count,
                                failed_reasons,
                            )
                        )

                        if len(mofs) > 0:
                            reason_str = ", ".join(
                                [f"{r} ({c})" for r, c in Counter(failed_reasons).items()]
                            ) if failed_reasons else "none"
                            st.success(
                                f"🎯 Query: `{query}`\n- 🧬 Extracted records: **{len(mofs)}**\n"
                                f"- 💾 Successfully imported: **{inserted_count}**\n- 🛑 Not imported: {reason_str}"
                            )
                            with st.expander("⚙️ View the LLM-structured extraction JSON"):
                                st.json(mofs)
                        else:
                            st.warning(f"⚠️ Query: `{query}` -> literature was read, but no valid data was extracted.")

                        if query.strip() and collection is not None:
                            collection.add(
                                documents=[query],
                                metadatas=[
                                    {
                                        "entities": res["entities"],
                                        "score": 5 if len(mofs) > 0 else 1,
                                        "timestamp": int(time.time()),
                                    }
                                ],
                                ids=[f"q_{int(time.time() * 1000)}"],
                            )

                    _user_root = _mof_user_root(_mof_storage_key())
                    _report = load_task_report(_user_root)
                    _report = append_search_round(
                        _report,
                        composed_task,
                        parallel_results,
                        per_query_stats,
                        {
                            "generator": MODEL_GENERATOR,
                            "extractor": MODEL_EXTRACTOR,
                            "judge": MODEL_JUDGE,
                        },
                        len(valid_queries),
                    )
                    _conn_r = sqlite3.connect(get_db_path())
                    _df_r = pd.read_sql_query("SELECT * FROM mof_data", _conn_r)
                    _conn_r.close()
                    _report = recompute_summary(_report, _df_r)
                    save_task_report(_user_root, _report)

                    status.update(
                        label=f"✅ AuriSearch: successfully imported **{total_found}** items this run; the technical report has been updated (see below).",
                        state="complete",
                        expanded=True,
                    )
        except Exception as _run_err:
            st.error(f"Search pipeline execution failed: {_run_err}")
            st.exception(_run_err)
            try:
                with open(os.path.join(_mof_user_root(_mof_storage_key()), "pipeline_errors.log"), "a", encoding="utf-8") as _f:
                    _f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {type(_run_err).__name__}: {_run_err}\n")
            except Exception:
                pass

# ==========================================
# 7. 底部数据展示与图表
# ==========================================
st.markdown('<hr class="mof-divider" />', unsafe_allow_html=True)
conn = sqlite3.connect(get_db_path())
df = pd.read_sql_query("SELECT * FROM mof_data", conn)
conn.close()

if not df.empty:
    st.subheader("📊 Distribution of numeric metrics (log scale, only columns > 0)")
    plot_df = df[df['conductivity_value'] > 0]
    if not plot_df.empty:
        fig = px.bar(
            plot_df.sort_values(by="conductivity_value", ascending=False),
            x="mof_name",
            y="conductivity_value",
            log_y=True,
            color="conductivity_value",
            color_continuous_scale="Viridis",
            hover_data=["electronic_conductivity", "metal_node", "ligand", "original_sentence"],
        )
        fig.update_layout(xaxis_tickangle=-45, showlegend=False)
        fig.update_xaxes(title_text="Material / system")
        fig.update_yaxes(title_text="Numeric metric (internal field `conductivity_value`)" )
        st.plotly_chart(fig, use_container_width=True)

    st.subheader("💾 Database overview")
    col1, col2 = st.columns([1, 3])
    with col1:
        sort_option = st.selectbox(
            "Table sorting",
            ["By numeric metric (high to low)", "By import time (newest first)"],
        )
    
    display_df = (
        df.sort_values(by="conductivity_value", ascending=False)
        if sort_option == "By numeric metric (high to low)"
        else df.sort_values(by="id", ascending=False)
    )
    display_df = display_df.reset_index(drop=True)
    display_df.index = range(1, len(display_df) + 1)
    
    show_cols = [
        "mof_name",
        "metal_node",
        "ligand",
        "electronic_conductivity",
        "conductivity_value",
        "original_sentence",
        "doi_url",
    ]
    st.dataframe(
        display_df[show_cols],
        use_container_width=True,
        column_config={
            "mof_name": st.column_config.TextColumn("Material / system name"),
            "metal_node": st.column_config.TextColumn("Dimension 1 (component/phase)"),
            "ligand": st.column_config.TextColumn("Dimension 2 (optional)"),
            "electronic_conductivity": st.column_config.TextColumn("Property and value (original excerpt)"),
            "conductivity_value": st.column_config.NumberColumn("Value (normalized float)", format="%.4g"),
            "doi_url": st.column_config.LinkColumn("Paper link"),
        },
    )
    
    st.download_button(
        "📥 Export AuriSearch Dataset (CSV)",
        data=df.to_csv(index=False).encode("utf-8-sig"),
        file_name="aurisearch_export.csv",
        mime="text/csv",
    )

_user_root_bottom = _mof_user_root(_mof_storage_key())
render_report_section(st, _user_root_bottom, df)
render_safe_delete_section(
    st,
    _user_root_bottom,
    get_db_path(),
    collection,
)