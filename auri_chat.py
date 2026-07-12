"""
AuriSearch chat assistant: sidebar model selection, API binding, long-term preference memory, and search-task sync.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import streamlit as st

CHAT_MAX_TOKENS = 2048
CHAT_MEMORY_MAX_TOKENS = 1024
CHAT_HISTORY_LIMIT = 40

CHAT_PROMINENCE_CSS = """
<style>
@keyframes auriChatBtnGlow {
  0%, 100% { box-shadow: 0 4px 18px rgba(79, 70, 229, 0.45); }
  50% { box-shadow: 0 6px 26px rgba(124, 58, 237, 0.55); }
}
.auri-chat-hint-banner {
  margin: 0;
  padding: 0.7rem 1rem;
  border-radius: 12px;
  border: 1px solid #c7d2fe;
  background: linear-gradient(90deg, #eef2ff 0%, #faf5ff 100%);
  color: #312e81;
  font-size: 0.9rem;
  line-height: 1.45;
}
.auri-chat-hint-banner strong { color: #4338ca; }
.auri-sidebar-chat-banner {
  margin: 0.35rem 0 0.65rem 0;
  padding: 0.65rem 0.75rem;
  border-radius: 10px;
  border: 2px solid #a5b4fc;
  background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%);
  color: #fff;
  font-weight: 700;
  font-size: 0.95rem;
  text-align: center;
  box-shadow: 0 4px 14px rgba(79, 70, 229, 0.35);
}
section[data-testid="stSidebar"] [data-testid="stExpander"] {
  border: 1px solid #c7d2fe !important;
  border-radius: 10px !important;
  background: #f8fafc !important;
}
/* Main-area 'Open Smart Assistant' button: large robot SVG badge on the left */
.st-key-auri_chat_open_btn button {
  position: relative !important;
  min-height: 3.75rem !important;
  padding: 0.7rem 1.1rem 0.7rem 3.55rem !important;
  border-radius: 16px !important;
  font-size: 1.08rem !important;
  font-weight: 700 !important;
  letter-spacing: 0.03em !important;
  background: linear-gradient(135deg, #4338ca 0%, #7c3aed 52%, #a855f7 100%) !important;
  border: 2px solid rgba(255, 255, 255, 0.92) !important;
  animation: auriChatBtnGlow 2.4s ease-in-out infinite !important;
  transition: transform 0.15s ease, filter 0.15s ease, box-shadow 0.15s ease !important;
}
.st-key-auri_chat_open_btn button::before {
  content: "";
  position: absolute;
  left: 0.72rem;
  top: 50%;
  transform: translateY(-50%);
  width: 2.35rem;
  height: 2.35rem;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.22);
  box-shadow:
    0 0 0 2px rgba(255, 255, 255, 0.35),
    0 4px 14px rgba(15, 23, 42, 0.18);
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Cdefs%3E%3ClinearGradient id='b' x1='0%25' y1='0%25' x2='100%25' y2='100%25'%3E%3Cstop offset='0%25' stop-color='%23ffffff'/%3E%3Cstop offset='100%25' stop-color='%23e0e7ff'/%3E%3C/linearGradient%3E%3ClinearGradient id='f' x1='0%25' y1='0%25' x2='0%25' y2='100%25'%3E%3Cstop offset='0%25' stop-color='%236366f1'/%3E%3Cstop offset='100%25' stop-color='%234338ca'/%3E%3C/linearGradient%3E%3C/defs%3E%3Ccircle cx='32' cy='34' r='26' fill='url(%23b)'/%3E%3Crect x='17' y='24' width='30' height='24' rx='8' fill='url(%23f)'/%3E%3Ccircle cx='26' cy='34' r='4.5' fill='%23fff'/%3E%3Ccircle cx='38' cy='34' r='4.5' fill='%23fff'/%3E%3Ccircle cx='26' cy='34' r='2' fill='%23312e81'/%3E%3Ccircle cx='38' cy='34' r='2' fill='%23312e81'/%3E%3Cpath d='M24 44 Q32 49 40 44' stroke='%23c7d2fe' stroke-width='2.5' fill='none' stroke-linecap='round'/%3E%3Crect x='29' y='14' width='6' height='8' rx='2' fill='%23a5b4fc'/%3E%3Ccircle cx='32' cy='11' r='5' fill='%23fbbf24' stroke='%23fff' stroke-width='1.5'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: center;
  background-size: 1.85rem 1.85rem;
  pointer-events: none;
}
.st-key-auri_chat_open_btn button:hover {
  filter: brightness(1.07) !important;
  transform: translateY(-2px) !important;
}
.st-key-auri_chat_open_btn button:hover::before {
  box-shadow:
    0 0 0 2px rgba(255, 255, 255, 0.5),
    0 6px 18px rgba(15, 23, 42, 0.22);
  transform: translateY(-50%) scale(1.06);
}
/* Slightly enlarge the assistant avatar inside the dialog */
[data-testid="stDialog"] [data-testid="chatAvatarIcon-assistant"],
[data-testid="stDialog"] [data-testid="chatAvatarIcon-Assistant"] {
  font-size: 1.65rem !important;
  width: 2.25rem !important;
  height: 2.25rem !important;
  line-height: 2.25rem !important;
  background: linear-gradient(145deg, #eef2ff, #faf5ff) !important;
  border: 1px solid #c7d2fe !important;
  border-radius: 50% !important;
  box-shadow: 0 2px 8px rgba(79, 70, 229, 0.2) !important;
}
[data-testid="stDialog"] [data-testid="stStatus"] {
  border: 1px solid #c7d2fe !important;
  border-radius: 12px !important;
  background: linear-gradient(180deg, #faf5ff 0%, #ffffff 100%) !important;
}
[data-testid="stDialog"] [data-testid="stVerticalBlockBorderWrapper"] {
  border-color: #f59e0b !important;
  background: #fffbeb !important;
}
/* Chat dialog: fixed-height message area + bubble styling */
[data-testid="stDialog"] [data-testid="stModal"] > div {
  max-height: min(92vh, 920px) !important;
}
[data-testid="stDialog"] .auri-chat-toolbar {
  margin-bottom: 0.35rem;
}
[data-testid="stDialog"] [data-testid="stVerticalBlockBorderWrapper"]:has(.auri-chat-scroll-host) {
  max-height: min(52vh, 480px) !important;
  overflow-y: auto !important;
  overflow-x: hidden !important;
  padding: 0.65rem 0.75rem !important;
  border: 1px solid #e2e8f0 !important;
  border-radius: 14px !important;
  background: linear-gradient(180deg, #f8fafc 0%, #ffffff 100%) !important;
  scroll-behavior: smooth;
}
[data-testid="stDialog"] [data-testid="stChatMessage"] {
  padding: 0.25rem 0 !important;
  align-items: flex-end !important;
}
[data-testid="stDialog"] [data-testid="stChatMessageContent"] {
  border-radius: 16px !important;
  padding: 0.65rem 0.95rem !important;
  line-height: 1.5 !important;
  font-size: 0.92rem !important;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06) !important;
}
[data-testid="stDialog"] [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) {
  flex-direction: row-reverse !important;
}
[data-testid="stDialog"] [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) [data-testid="stChatMessageContent"] {
  background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%) !important;
  color: #ffffff !important;
  border: none !important;
}
[data-testid="stDialog"] [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) p,
[data-testid="stDialog"] [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) li {
  color: #ffffff !important;
}
[data-testid="stDialog"] [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-assistant"]) [data-testid="stChatMessageContent"],
[data-testid="stDialog"] [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-Assistant"]) [data-testid="stChatMessageContent"] {
  background: #ffffff !important;
  border: 1px solid #e2e8f0 !important;
  color: #1e293b !important;
}
[data-testid="stDialog"] [data-testid="stChatInput"] {
  border-top: 1px solid #e2e8f0 !important;
  padding-top: 0.65rem !important;
}
</style>
"""

CHAT_SCROLL_ANCHOR_PREFIX = "auri-chat-end-"

_DEFAULT_WELCOME = (
    "Hello, I am the AuriSearch assistant. You can tell me:\n"
    "- Which materials / domains to focus on\n"
    "- Which properties or metrics to pay attention to\n"
    "- The preferred data format or unit conventions for imported records\n"
    "- Any request to modify or delete **already imported database records** (a confirmation dialog will appear first, and nothing is written until you agree)\n"
    "- Other search preferences\n\n"
    "I will **remember your search preferences long-term** (saved with your account). You can click 'Apply to search task form' to sync them to the configuration area below."
)

_DB_INTENT_RE = re.compile(
    r"database|data table|record|entry|modify|update|delete|clear|conductivity|import|mof_data",
    re.IGNORECASE,
)

MEMORY_FIELDS = (
    "summary",
    "material_focus",
    "search_focus",
    "data_format_notes",
    "focus_domains",
    "focus_properties",
    "extra_notes",
)

_DEFAULT_MEMORY: Dict[str, str] = {k: "" for k in MEMORY_FIELDS}


def _empty_memory() -> Dict[str, str]:
    return dict(_DEFAULT_MEMORY)


def _init_chat_state() -> None:
    if "auri_chat_messages" not in st.session_state:
        st.session_state["auri_chat_messages"] = [
            {"role": "assistant", "content": _DEFAULT_WELCOME}
        ]
    _init_chat_memory()


def _init_chat_memory() -> None:
    if "auri_chat_memory" in st.session_state:
        return
    prefs = st.session_state.get("mof_ui_prefs_blob") or {}
    raw = prefs.get("auri_chat_memory")
    if isinstance(raw, dict):
        merged = _empty_memory()
        for k in MEMORY_FIELDS:
            merged[k] = str(raw.get(k, "") or "").strip()
        st.session_state["auri_chat_memory"] = merged
    else:
        st.session_state["auri_chat_memory"] = _empty_memory()


def get_chat_memory() -> Dict[str, str]:
    _init_chat_memory()
    return st.session_state["auri_chat_memory"]


def _memory_has_content(memory: Dict[str, str]) -> bool:
    return any((memory.get(k) or "").strip() for k in MEMORY_FIELDS)


def _format_memory_for_display(memory: Dict[str, str]) -> str:
    labels = {
        "summary": "Overall preference",
        "material_focus": "Material/system",
        "search_focus": "Search requirements",
        "data_format_notes": "Data format",
        "focus_domains": "Focus domains",
        "focus_properties": "Focus properties",
        "extra_notes": "Other notes",
    }
    lines = []
    for k in MEMORY_FIELDS:
        v = (memory.get(k) or "").strip()
        if v:
            lines.append(f"**{labels[k]}**：{v}")
    return "\n\n".join(lines) if lines else "(No long-term memory yet; please describe your search preferences in the conversation.)"


def _get_current_task_context() -> str:
    parts: List[str] = []
    mf = str(st.session_state.get("mof_ui__material_focus", "") or "").strip()
    sr = str(st.session_state.get("mof_ui__user_intent", "") or "").strip()
    tr = str(st.session_state.get("mof_ui__task_remark", "") or "").strip()
    if mf:
        parts.append(f"Current form · material/system: {mf}")
    if sr:
        parts.append(f"Current form · search requirements: {sr}")
    if tr:
        parts.append(f"Current form · notes: {tr}")
    n = len(st.session_state.get("auri_prop_values", []))
    props = []
    for i in range(n):
        v = str(st.session_state.get(f"auri_prop_input_{i}", "") or "").strip()
        if v:
            props.append(v)
    if props:
        parts.append("Current form · property metrics: " + "; ".join(props))
    return "\n".join(parts) if parts else "(The search task form has not been filled in yet, or this run has not rendered it.)"


def _build_system_prompt(
    username: str, memory: Dict[str, str], task_ctx: str, db_ctx: str
) -> str:
    system = (
        "You are the embedded assistant for the AuriSearch platform, helping users configure materials / interdisciplinary literature search tasks and data import workflows.\n"
        "Capabilities: answer platform usage questions; **update and remember** the user's search preferences from the conversation (material scope, search focus, data format, domains, property metrics, etc.); "
        "guide the user to sync preferences to the search form and then start the pipeline; "
        "and, when requested, **propose** modify/delete plans for the current user's SQLite material database (the `mof_data` table). "
        "After you reply, the system will automatically parse your suggestion and show a **confirmation box**; only after the user clicks 'Confirm execution' will anything actually be written, so nothing changes before confirmation.\n"
        "Answer in English, in concise bullet points. Do not invent ids or values that do not exist in the database; when proposing edits, reference the ids from the snapshot below.\n"
        "When the user provides new search preferences, format requirements, or focus areas, explicitly confirm that you understood and will store them in long-term memory.\n"
        "If the user wants to modify the database, say you will generate a pending plan for confirmation (do not claim you cannot modify the database at all).\n"
        "If the user says 'apply to form' or 'sync search', remind them to click the 'Apply to search task form' button.\n"
    )
    if username:
        system += f"\nCurrent user: {username}\n"
    mem_block = _format_memory_for_display(memory)
    system += f"\n[Stored long-term preferences]\n{mem_block}\n"
    system += f"\n[Current search form (read-only reference)]\n{task_ctx}\n"
    system += f"\n[Current database snapshot (use ids from here when editing)]\n{db_ctx}\n"
    return system


def _format_llm_error(exc: Exception) -> str:
    msg = str(exc)
    if "402" in msg or "requires more credits" in msg.lower():
        return (
            f"{msg}\n\n(OpenRouter credit is insufficient: please top up, increase the key quota, or switch to a cheaper chat model.)"
        )
    return msg


def _parse_memory_json(text: str) -> Optional[Dict[str, str]]:
    text = (text or "").strip()
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict):
        return None
    out = _empty_memory()
    for k in MEMORY_FIELDS:
        out[k] = str(data.get(k, "") or "").strip()
    return out


def _merge_memory(old: Dict[str, str], new: Dict[str, str]) -> Dict[str, str]:
    merged = dict(old)
    for k in MEMORY_FIELDS:
        v = (new.get(k) or "").strip()
        if v:
            merged[k] = v
    return merged


def _update_chat_memory_from_turn(
    api_key: str,
    base_url: str,
    model: str,
    user_text: str,
    assistant_reply: str,
    memory: Dict[str, str],
) -> Dict[str, str]:
    from openai import OpenAI

    prompt = f"""Update the user's long-term search preferences based on this turn. Output one JSON object only; do not use Markdown.
Fields (all strings; if no information is available, keep the original value or use an empty string):
- summary: one or two sentences summarizing the user's overall preference
- material_focus: target material/system
- search_focus: search requirements and focus (may merge the user's latest wording)
- data_format_notes: data format, units, and field conventions for imports/extraction
- focus_domains: main disciplines or domains
- focus_properties: property metrics of interest (semicolon-separated if needed)
- extra_notes: other notes

Current memory:
{json.dumps(memory, ensure_ascii=False)}

User: {user_text}

Assistant: {assistant_reply}
"""
    client = OpenAI(api_key=api_key, base_url=base_url)
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "system",
                "content": "Output only a valid JSON object for updating user preference memory.",
            },
            {"role": "user", "content": prompt},
        ],
        temperature=0.1,
        max_tokens=CHAT_MEMORY_MAX_TOKENS,
    )
    raw = (resp.choices[0].message.content or "").strip()
    parsed = _parse_memory_json(raw)
    if parsed:
        return _merge_memory(memory, parsed)
    return memory


def _call_chat_llm(
    api_key: str,
    base_url: str,
    model: str,
    messages: List[Dict[str, str]],
    username: str = "",
    memory: Optional[Dict[str, str]] = None,
    db_ctx: str = "",
) -> str:
    from openai import OpenAI

    mem = memory or get_chat_memory()
    if not db_ctx:
        from auri_db_chat import fetch_mof_rows, format_rows_for_llm

        db_ctx = format_rows_for_llm(fetch_mof_rows())
    system = _build_system_prompt(username, mem, _get_current_task_context(), db_ctx)
    client = OpenAI(api_key=api_key, base_url=base_url)
    api_messages = [{"role": "system", "content": system}]
    for m in messages[-CHAT_HISTORY_LIMIT:]:
        if m["role"] in ("user", "assistant"):
            api_messages.append({"role": m["role"], "content": m["content"]})

    resp = client.chat.completions.create(
        model=model,
        messages=api_messages,
        temperature=0.4,
        max_tokens=CHAT_MAX_TOKENS,
    )
    return (resp.choices[0].message.content or "").strip() or "(Model returned no content)"


def apply_memory_to_search_form(memory: Dict[str, str]) -> bool:
    """将长期记忆写入检索任务相关 session_state（下次渲染表单时生效）。"""
    applied = False
    mf = (memory.get("material_focus") or "").strip()
    sf = (memory.get("search_focus") or "").strip()
    tr = (memory.get("extra_notes") or "").strip()
    fmt = (memory.get("data_format_notes") or "").strip()
    domains = (memory.get("focus_domains") or "").strip()
    props_raw = (memory.get("focus_properties") or "").strip()

    if mf:
        st.session_state["mof_ui__material_focus"] = mf
        applied = True
    if sf:
        st.session_state["mof_ui__user_intent"] = sf
        applied = True

    remark_parts = [p for p in [tr, fmt, domains and f"Focus domains: {domains}"] if p]
    if remark_parts:
        existing = str(st.session_state.get("mof_ui__task_remark", "") or "").strip()
        block = "\n".join(remark_parts)
        st.session_state["mof_ui__task_remark"] = (
            f"{existing}\n\n{block}".strip() if existing else block
        )
        applied = True

    if props_raw:
        props = [p.strip() for p in re.split(r"[;；\n]", props_raw) if p.strip()]
        if props:
            old_n = len(st.session_state.get("auri_prop_values", []))
            for j in range(old_n):
                st.session_state.pop(f"auri_prop_input_{j}", None)
            st.session_state["auri_prop_values"] = props
            for i, p in enumerate(props):
                st.session_state[f"auri_prop_input_{i}"] = p
            applied = True

    return applied


def _pending_chat_key(widget_prefix: str) -> str:
    return f"{widget_prefix}_chat_pending_text"


def _user_wants_db_change(user_text: str) -> bool:
    return bool(_DB_INTENT_RE.search(user_text or ""))


def _should_probe_db_actions(user_text: str, assistant_reply: str) -> bool:
    if _user_wants_db_change(user_text):
        return True
    return bool(_DB_INTENT_RE.search(assistant_reply or ""))


def _extract_db_actions_from_turn(
    api_key: str,
    base_url: str,
    model: str,
    user_text: str,
    assistant_reply: str,
) -> List[Dict[str, Any]]:
    from openai import OpenAI
    from auri_db_chat import fetch_mof_rows, format_rows_for_llm, parse_actions_json

    rows = fetch_mof_rows(50)
    if not rows:
        return []
    snapshot = format_rows_for_llm(rows)
    prompt = f"""Based on the user request and assistant reply, if update or delete operations are needed on the mof_data table, output a JSON array; if no database changes are needed, output [].
Output JSON only, no Markdown.

Operation format:
- Delete: {{"op":"delete","id":<integer>,"reason":"brief explanation"}}
- Update: {{"op":"update","id":<integer>,"set":{{"<column>": <value>}},"reason":"brief explanation"}}
Allowed update columns: mof_name, metal_node, ligand, electronic_conductivity, conductivity_value, test_conditions, original_sentence, doi_url, source_query
Do not fabricate non-existent ids; maximum 10 operations per batch.

[Database records]
{snapshot}

[User] {user_text}
[Assistant] {assistant_reply}
"""
    client = OpenAI(api_key=api_key, base_url=base_url)
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "Output only a JSON array representing pending database operations."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.05,
        max_tokens=1024,
    )
    raw = (resp.choices[0].message.content or "").strip()
    parsed = parse_actions_json(raw)
    return parsed if isinstance(parsed, list) else []


def _queue_db_pending(actions: List[Dict[str, Any]], widget_prefix: str) -> None:
    from auri_db_chat import validate_actions

    clean, errors = validate_actions(actions)
    if errors:
        st.session_state["auri_chat_messages"].append(
            {
                "role": "assistant",
                "content": "⚠️ Unable to generate a valid database modification plan:\n- " + "\n- ".join(errors),
            }
        )
        return
    if not clean:
        return
    st.session_state["auri_chat_db_pending"] = {
        "actions": clean,
        "widget_prefix": widget_prefix,
    }
    _keep_chat_session_open()


def _keep_chat_session_open() -> None:
    """仅在用户主动打开助手或发送消息时保持弹窗，勿在无关 rerun 时误开。"""
    st.session_state["auri_chat_session_active"] = True


def _close_chat_session() -> None:
    st.session_state["auri_chat_session_active"] = False


def _scroll_chat_to_bottom(st_module: Any, widget_prefix: str) -> None:
    anchor = f"{CHAT_SCROLL_ANCHOR_PREFIX}{widget_prefix}"
    st_module.markdown(
        f'<div id="{anchor}" class="auri-chat-scroll-anchor" aria-hidden="true"></div>',
        unsafe_allow_html=True,
    )
    st_module.markdown(
        f"""
<script>
(function() {{
  const doc = window.parent.document;
  const anchor = doc.getElementById("{anchor}");
  if (!anchor) return;
  let el = anchor.parentElement;
  for (let i = 0; i < 14 && el; i++) {{
    const sh = el.scrollHeight, ch = el.clientHeight;
    if (sh > ch + 8) {{
      el.scrollTop = sh;
      break;
    }}
    el = el.parentElement;
  }}
  anchor.scrollIntoView({{ block: "end", behavior: "instant" }});
}})();
</script>
""",
        unsafe_allow_html=True,
    )


def _render_chat_messages_pane(
    st_module: Any,
    widget_prefix: str,
    *,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    username: str = "",
) -> None:
    """可滚动的聊天气泡区域，打开时自动滚到最新消息。"""
    st_module.markdown('<div class="auri-chat-scroll-host"></div>', unsafe_allow_html=True)
    try:
        chat_scroll = st_module.container(height=460, border=True)
    except TypeError:
        chat_scroll = st_module.container()
    with chat_scroll:
        for msg in st.session_state["auri_chat_messages"]:
            role = "user" if msg.get("role") == "user" else "assistant"
            avatar = "🧑" if role == "user" else "🤖"
            with st_module.chat_message(role, avatar=avatar):
                st_module.markdown(msg.get("content", ""))
        if st.session_state.get("auri_chat_awaiting_reply"):
            _run_awaiting_reply(st_module, api_key, base_url, model, username)
        _scroll_chat_to_bottom(st_module, widget_prefix)


def _run_awaiting_reply(
    st_module: Any,
    api_key: str,
    base_url: str,
    model: str,
    username: str,
) -> None:
    """在用户消息已显示后，展示思考过程并生成回复（含改库方案）。"""
    user_text = st.session_state.pop("auri_chat_awaiting_reply", None)
    if not user_text:
        return

    text = str(user_text).strip()
    wp = st.session_state.get("auri_chat_widget_prefix", "auri_dialog")
    ak = (api_key or "").strip()
    bu = (base_url or "https://openrouter.ai/api/v1").strip()

    reply = ""
    db_followup = ""

    with st_module.chat_message("assistant", avatar="🤖"):
        with st_module.status("💭 Assistant is thinking…", expanded=True) as status:
            status.markdown("**① Understanding your question**")
            status.caption("Generating a reply based on long-term preferences and database snapshot…")

            memory = get_chat_memory()
            try:
                reply = _call_chat_llm(
                    ak,
                    bu,
                    model,
                    st.session_state["auri_chat_messages"],
                    username=username,
                    memory=memory,
                )
            except Exception as e:
                reply = f"Sorry, the request failed: {_format_llm_error(e)}"
                status.update(label="❌ Request failed", state="error")
                st.session_state["auri_chat_messages"].append(
                    {"role": "assistant", "content": reply}
                )
                st_module.rerun()
                return

            status.markdown("**② Updating long-term search preferences**")
            try:
                st.session_state["auri_chat_memory"] = _update_chat_memory_from_turn(
                    ak, bu, model, text, reply, memory
                )
                status.caption("Preferences saved to memory (persisted with account).")
            except Exception as mem_err:
                status.caption(f"Preference memory update skipped: {mem_err}")

            if _should_probe_db_actions(text, reply):
                status.markdown("**③ Analyzing database modification plan**")
                from auri_db_chat import fetch_mof_rows

                if not fetch_mof_rows(1):
                    db_followup = (
                        "⚠️ The database currently has **no records**, modifications cannot be performed. "
                        "Please run a search to populate the database first, or specify the data source to import."
                    )
                    status.caption("Database is empty, skipped DB modification.")
                else:
                    status.caption("Drafting executable operations based on conversation and existing records…")
                    try:
                        from auri_db_chat import infer_actions_from_reply

                        proposed = _extract_db_actions_from_turn(
                            ak, bu, model, text, reply
                        )
                        if not proposed:
                            proposed = infer_actions_from_reply(reply, text)
                        if proposed:
                            _queue_db_pending(proposed, wp)
                            db_followup = (
                                "📋 A **pending database modification plan** has been generated. "
                                "Please review it in the **yellow confirmation area below** and click '✅ Confirm execution'."
                            )
                            status.caption("Please confirm in the panel at the bottom of this dialog.")
                        else:
                            db_followup = (
                                "ℹ️ Could not automatically match any executable database operations. "
                                "If you need to modify records, please specify the record **id** or material name and the field to change."
                            )
                            status.caption("No executable operation list was generated.")
                    except Exception as db_err:
                        db_followup = f"⚠️ Error while drafting database modification plan: {db_err}"
                        status.caption(str(db_err))
            else:
                status.markdown("**③ Database**")
                status.caption("No database changes needed in this turn.")

            status.update(label="✅ Thinking complete", state="complete")

    st.session_state["auri_chat_messages"].append({"role": "assistant", "content": reply})
    if db_followup:
        st.session_state["auri_chat_messages"].append(
            {"role": "assistant", "content": db_followup}
        )

    _keep_chat_session_open()
    st_module.rerun()


def _render_db_confirm_panel_inline(st_module: Any, widget_prefix: str) -> None:
    """在聊天窗口内展示改库确认区（Streamlit 同时只能可靠展示一个 dialog）。"""
    from auri_db_chat import execute_actions, format_actions_preview, fetch_mof_rows

    pending = st.session_state.get("auri_chat_db_pending")
    if not pending:
        return

    actions = pending.get("actions") or []
    if not actions:
        return

    id_to_name = {int(r["id"]): r.get("mof_name", "") for r in fetch_mof_rows(200)}
    preview = format_actions_preview(actions)
    extra_lines = []
    for a in actions:
        nm = id_to_name.get(a["id"], "")
        if nm:
            extra_lines.append(f"  - `id={a['id']}` → {nm}")
    extra = "\n".join(extra_lines)

    st_module.markdown("---")
    with st_module.container(border=True):
        st_module.markdown("### ⚠️ Database Modification Confirmation")
        st_module.warning(
            f"About to execute **{len(actions)}** operation(s). Nothing will be written to SQLite until you click 'Confirm execution' below."
        )
        st_module.markdown(preview)
        if extra:
            st_module.caption("Materials involved:\n" + extra)
        c1, c2 = st_module.columns(2)
        with c1:
            if st_module.button(
                "✅ Confirm execution",
                type="primary",
                use_container_width=True,
                key=f"{widget_prefix}_db_confirm_ok",
            ):
                try:
                    n, logs = execute_actions(actions)
                    st.session_state.pop("auri_chat_db_pending", None)
                    st.session_state["auri_chat_messages"].append(
                        {
                            "role": "assistant",
                            "content": "✅ Database updated:\n- "
                            + "\n- ".join(logs)
                            + f"\n\n(Total **{n}** row(s) affected; close the assistant to see the updated table on the main page.)",
                        }
                    )
                    _keep_chat_session_open()
                    st_module.rerun()
                except Exception as ex:
                    st_module.error(str(ex))
        with c2:
            if st_module.button(
                "❌ Cancel",
                use_container_width=True,
                key=f"{widget_prefix}_db_confirm_cancel",
            ):
                st.session_state.pop("auri_chat_db_pending", None)
                st.session_state["auri_chat_messages"].append(
                    {
                        "role": "assistant",
                        "content": "Database modification cancelled. No changes were written.",
                    }
                )
                _keep_chat_session_open()
                st_module.rerun()


def _drain_pending_chat_input(
    st_module: Any,
    api_key: str,
    base_url: str,
    model: str,
    username: str,
    widget_prefix: str,
) -> None:
    """仅入队用户消息并立即刷新界面；LLM 在下一轮 _run_awaiting_reply 中执行。"""
    pkey = _pending_chat_key(widget_prefix)
    text = st.session_state.pop(pkey, None)
    if not text:
        return
    text = str(text).strip()
    if not text:
        return

    st.session_state["auri_chat_widget_prefix"] = widget_prefix
    st.session_state["auri_chat_messages"].append({"role": "user", "content": text})
    _keep_chat_session_open()

    if not (api_key or "").strip():
        st.session_state["auri_chat_messages"].append(
            {
                "role": "assistant",
                "content": "Please fill in the LLM API Key and Base URL in the left sidebar before chatting with me.",
            }
        )
        st_module.rerun()
        return

    st.session_state["auri_chat_awaiting_reply"] = text
    st_module.rerun()


def _render_memory_panel(st_module: Any, *, widget_prefix: str = "auri") -> None:
    memory = get_chat_memory()
    with st_module.expander(
        "📌 Long-term Memory (Search Preferences)",
        expanded=_memory_has_content(memory),
        key=f"{widget_prefix}_memory_exp",
    ):
        st_module.markdown(_format_memory_for_display(memory))
        c1, c2 = st_module.columns(2)
        with c1:
            if st_module.button(
                "Apply to search task form",
                key=f"{widget_prefix}_chat_apply_memory",
                use_container_width=True,
            ):
                if apply_memory_to_search_form(memory):
                    st_module.success("Written to the search task form. Please check the configuration area on the main page.")
                else:
                    st_module.info("Nothing in memory to write to the form yet. Please describe your preferences in the conversation first.")
        with c2:
            if st_module.button(
                "Clear long-term memory",
                key=f"{widget_prefix}_chat_clear_memory",
                use_container_width=True,
            ):
                st.session_state["auri_chat_memory"] = _empty_memory()
                st_module.rerun()


def _render_chat_body(
    st_module: Any,
    api_key: str,
    base_url: str,
    model: str,
    username: str,
    *,
    widget_prefix: str = "auri",
) -> None:
    st.session_state["auri_chat_widget_prefix"] = widget_prefix

    _drain_pending_chat_input(
        st_module, api_key, base_url, model, username, widget_prefix
    )

    hdr_l, hdr_r = st_module.columns([4, 1])
    with hdr_l:
        st_module.caption(f"Model: `{model}` · LLM API Key from sidebar")
    with hdr_r:
        if st_module.button("Clear conversation", key=f"{widget_prefix}_chat_clear"):
            st.session_state["auri_chat_messages"] = [
                {"role": "assistant", "content": _DEFAULT_WELCOME}
            ]
            st.session_state.pop("auri_chat_db_pending", None)
            st_module.rerun()

    _render_memory_panel(st_module, widget_prefix=widget_prefix)

    _render_chat_messages_pane(
        st_module,
        widget_prefix,
        api_key=api_key,
        base_url=base_url,
        model=model,
        username=username,
    )

    _render_db_confirm_panel_inline(st_module, widget_prefix)

    input_key = f"{widget_prefix}_chat_input"
    pending_key = _pending_chat_key(widget_prefix)

    def _on_chat_submit() -> None:
        text = (st.session_state.get(input_key) or "").strip()
        if text:
            st.session_state[pending_key] = text
            _keep_chat_session_open()

    try:
        st_module.chat_input(
            "Type your search preferences or questions, press Enter to send",
            key=input_key,
            on_submit=_on_chat_submit,
        )
    except TypeError:
        prompt = st_module.chat_input(
            "Type your search preferences or questions, press Enter to send",
            key=input_key,
        )
        if prompt:
            st.session_state[pending_key] = prompt.strip()
            st_module.rerun()


def inject_chat_prominence_styles(st_module: Any) -> None:
    st_module.markdown(CHAT_PROMINENCE_CSS, unsafe_allow_html=True)


def render_chat_hint_banner(st_module: Any) -> None:
    st_module.markdown(
        '<div class="auri-chat-hint-banner">'
        "💡 <strong>Smart Assistant</strong> can remember your search preferences (material scope, properties, data format, etc.) "
        "and sync them to the search form below with one click; it can also modify imported database records after confirmation."
        "</div>",
        unsafe_allow_html=True,
    )


def _open_chat_dialog(
    api_key: str,
    base_url: str,
    model: str,
    username: str,
) -> None:
    @st.dialog("🤖 AuriSearch Smart Assistant", width="large")
    def _dialog() -> None:
        _render_chat_body(st, api_key, base_url, model, username, widget_prefix="auri_dialog")

    _dialog()


def render_main_chat_launcher(
    st_module: Any,
    api_key: str,
    base_url: str,
    model: str,
    username: str = "",
) -> None:
    """Beside the main title: a prominent button + dialog (does not affect the page layout)."""
    _init_chat_state()
    st.session_state.pop("auri_chat_dialog_open", None)  # backward compatibility

    # In app.py, the 'Start search' button is rendered after this function, but when clicked in the same run its session_state is already True
    if st_module.session_state.get("auri_start_search_btn"):
        _close_chat_session()
        st_module.session_state.pop("auri_chat_awaiting_reply", None)

    hint_col, btn_col = st_module.columns([4, 1])
    with hint_col:
        render_chat_hint_banner(st_module)
    with btn_col:
        if st_module.button(
            "Open Smart Assistant",
            type="primary",
            use_container_width=True,
            key="auri_chat_open_btn",
            help="Set search preferences, data format, and focus properties, then sync to the search form",
        ):
            _keep_chat_session_open()

    if (
        st.session_state.get("auri_chat_session_active")
        and not st.session_state.get("auri_start_search_btn")
    ):
        _open_chat_dialog(api_key, base_url, model, username)


def render_sidebar_chat_assistant(
    st_module: Any,
    api_key: str,
    base_url: str,
    model: str,
    username: str = "",
) -> None:
    """左侧栏：聊天助手入口。"""
    _init_chat_state()
    sb = st_module.sidebar
    sb.markdown(
        '<div class="auri-sidebar-chat-banner">🤖 Smart Assistant · Expand below to chat</div>',
        unsafe_allow_html=True,
    )
    with sb.expander("💬 Open AuriSearch Smart Assistant", expanded=False):
        sb.caption("Set search domains, property metrics, and data format; preferences are saved long-term")
        _render_chat_body(
            sb, api_key, base_url, model, username, widget_prefix="auri_side"
        )


def render_prominent_chat_fab(
    st_module: Any,
    api_key: str,
    base_url: str,
    model: str,
    username: str = "",
) -> None:
    """兼容旧调用。"""
    render_main_chat_launcher(st_module, api_key, base_url, model, username)


def render_floating_chat_assistant(
    st_module: Any,
    api_key: str,
    base_url: str,
    model: str,
    username: str = "",
) -> None:
    """兼容旧调用。"""
    render_main_chat_launcher(st_module, api_key, base_url, model, username)