"""
AuriSearch — 部署入口（登录 / 注册 + SQLite + 每用户界面记忆）

须在 Conda 虚拟环境 **research_env** 中运行（与 app.py 相同依赖）。
进入项目目录后：

    conda activate research_env
    streamlit run deploy_mof.py

也可一行调用（无需先 activate）：

    conda run -n research_env streamlit run deploy_mof.py

请使用本文件启动，而不是直接运行 app.py（否则无登录与界面记忆）。

技术报告 PDF 导出需安装：`pip install fpdf2`（见 requirements-reports.txt）。

说明：
- 用户以邮箱为账号，密码哈希、机构、界面偏好保存在 mof_auth.db；注册/找回密码需 SMTP（见 mail_config.json.example）。
- 不修改 app.py：通过在本脚本中先调用 st.set_page_config，并在加载 app 前
  将 app 内的第二次 set_page_config 置为 no-op，避免 Streamlit 报错。
- 界面记忆：对 app.py 中出现的输入控件按「标签 → 内部 key」映射，读写
  st.session_state 并同步到数据库（下次登录自动恢复）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import time
import sqlite3
from typing import Any, Callable, Dict, Optional

import streamlit as st

from auri_auth import (
    AUTH_DB_PATH,
    CODE_RESEND_SECONDS,
    PURPOSE_REGISTER,
    PURPOSE_RESET,
    create_user_with_email,
    init_auth_db,
    load_mail_config,
    mail_config_help_text,
    normalize_email,
    reset_password_with_code,
    send_verification_code,
    validate_email,
    validate_institution,
    validate_password_strength,
    verify_login,
)

# ---------------------------------------------------------------------------
# 路径与常量
# ---------------------------------------------------------------------------
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_PATH = os.path.join(_BASE_DIR, "app.py")

# 与 app.py 中控件 label 完全一致，用于映射到持久化 key。
# 说明：新用户无偏好记录时 LLM/Tavily 为空；老用户已保存的密钥会从偏好恢复。
# 「搜索要求」仍不入库（每次默认空），见 load_ui_prefs / seed 中对 user_intent 的处理。
LABEL_TO_PREF: Dict[str, str] = {
    "LLM API Key": "llm_api_key",
    "LLM Base URL": "llm_base_url",
    "Tavily API Key": "tavily_api_key",
    "Agent 3: Extractor (core role, strongest model)": "model_extractor",
    "Agent 1: Strategy generation (needs logical exploration)": "model_generator",
    "Agent 2: Deduplication judge (fast and inexpensive)": "model_judge",
    "Chat assistant model": "model_chat",
    "How many new queries per run? (concurrent)": "target_queries_ui",
    "Vector cache expiration time (days)": "cache_expiration_days",
    "🧱 Target material or material class (optional)": "material_focus",
    "📝 Additional notes or remarks (optional)": "task_remark",
    "Table sorting": "sort_option",
}

PREF_KEYS = list(LABEL_TO_PREF.values())

# 每次脚本重跑时由 main() 更新，供 monkey-patch 内的控件读取最新库内偏好
_WIDGET_PREFS_SNAPSHOT: Dict[str, Any] = {}


def _pref_widget_key(pref_key: str) -> str:
    return f"mof_ui__{pref_key}"


# ---------------------------------------------------------------------------
# SQLite：界面偏好（用户表见 auri_auth.py）
# ---------------------------------------------------------------------------
def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(AUTH_DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _code_send_allowed(email: str, purpose: str) -> tuple[bool, int]:
    """检查是否可再次发送验证码；返回 (允许, 剩余秒数)。"""
    em = normalize_email(email)
    if not em:
        return False, CODE_RESEND_SECONDS
    bucket = st.session_state.setdefault("auri_code_sent_at", {})
    key = f"{em}:{purpose}"
    last = bucket.get(key, 0)
    elapsed = time.time() - last
    if elapsed < CODE_RESEND_SECONDS:
        return False, int(CODE_RESEND_SECONDS - elapsed)
    return True, 0


def _mark_code_sent(email: str, purpose: str) -> None:
    bucket = st.session_state.setdefault("auri_code_sent_at", {})
    bucket[f"{normalize_email(email)}:{purpose}"] = time.time()


def load_ui_prefs(user_id: int) -> Dict[str, Any]:
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT prefs_json FROM user_ui_prefs WHERE user_id = ?", (user_id,)
    )
    r = cur.fetchone()
    conn.close()
    if not r or not r[0]:
        return {}
    try:
        raw = json.loads(r[0])
    except json.JSONDecodeError:
        return {}
    # 与 app.py 中控件类型对齐，避免 JSON 反序列化后类型漂移
    if "target_queries_ui" in raw:
        try:
            raw["target_queries_ui"] = int(raw["target_queries_ui"])
        except (TypeError, ValueError):
            pass
    if "cache_expiration_days" in raw:
        try:
            raw["cache_expiration_days"] = int(float(raw["cache_expiration_days"]))
        except (TypeError, ValueError):
            pass
    # 「搜索要求」不随偏好恢复（新用户与老用户侧栏均不自动带出旧文案）
    raw.pop("user_intent", None)
    # 动态性质列表：合并旧版 prop_opt_1..5
    if not raw.get("optional_props_list"):
        legacy = []
        for i in range(1, 6):
            v = raw.pop(f"prop_opt_{i}", None)
            if v and str(v).strip():
                legacy.append(str(v).strip())
        if legacy:
            raw["optional_props_list"] = legacy
    else:
        for i in range(1, 6):
            raw.pop(f"prop_opt_{i}", None)
    return raw


def save_ui_prefs(user_id: int, prefs: Dict[str, Any]) -> None:
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO user_ui_prefs (user_id, prefs_json, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(user_id) DO UPDATE SET
            prefs_json = excluded.prefs_json,
            updated_at = excluded.updated_at
        """,
        (user_id, json.dumps(prefs, ensure_ascii=False)),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# 将偏好写入 session_state（供带 key 的控件使用）
# ---------------------------------------------------------------------------
def seed_session_state_from_prefs(prefs: Dict[str, Any]) -> None:
    # 「搜索要求」不入库（见 load_ui_prefs 中 pop user_intent），勿在每次 rerun 时删除
    # mof_ui__user_intent，否则点击「启动检索」会先清空再校验，导致已填写仍报未填。
    for pk in PREF_KEYS:
        wkey = _pref_widget_key(pk)
        if wkey in st.session_state:
            continue
        if pk not in prefs:
            continue
        st.session_state[wkey] = prefs[pk]
    mem = prefs.get("auri_chat_memory")
    if isinstance(mem, dict):
        st.session_state["auri_chat_memory"] = mem


def collect_prefs_from_session_state() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for pk in PREF_KEYS:
        wkey = _pref_widget_key(pk)
        if wkey in st.session_state:
            out[pk] = st.session_state[wkey]
    n = len(st.session_state.get("auri_prop_values", []))
    props = []
    for i in range(n):
        v = st.session_state.get(f"auri_prop_input_{i}", "")
        if isinstance(v, str) and v.strip():
            props.append(v.strip())
    out["optional_props_list"] = props
    mem = st.session_state.get("auri_chat_memory")
    if isinstance(mem, dict):
        out["auri_chat_memory"] = mem
    return out


# ---------------------------------------------------------------------------
# Monkey-patch Streamlit 控件：为 app.py 中的控件绑定稳定 key 并支持记忆
# ---------------------------------------------------------------------------
def _install_streamlit_monkeypatch() -> None:
    if getattr(st, "_mof_monkeypatch_installed", False):
        return

    st._mof_monkeypatch_installed = True  # type: ignore[attr-defined]

    _orig_set_page_config: Callable = st.set_page_config
    _orig_text_input: Callable = st.text_input
    _orig_text_area: Callable = st.text_area
    _orig_slider: Callable = st.slider
    _orig_number_input: Callable = st.number_input
    _orig_selectbox: Callable = st.selectbox

    def noop_set_page_config(*_a: Any, **_k: Any) -> None:
        return

    def _strip_value_if_state(wkey: str, kwargs: dict) -> None:
        """避免「默认值 + Session State 同时赋值」触发 Streamlit 黄色警告。"""
        if wkey in st.session_state and "value" in kwargs:
            del kwargs["value"]

    def _strip_index_if_state(wkey: str, kwargs: dict) -> None:
        if wkey in st.session_state and "index" in kwargs:
            del kwargs["index"]

    def patched_text_input(label: str, *args: Any, **kwargs: Any) -> Any:
        prefs = _WIDGET_PREFS_SNAPSHOT
        pk = LABEL_TO_PREF.get(label)
        if pk:
            wkey = _pref_widget_key(pk)
            kwargs["key"] = wkey
            if wkey not in st.session_state and pk in prefs:
                kwargs["value"] = prefs[pk]
            _strip_value_if_state(wkey, kwargs)
        return _orig_text_input(label, *args, **kwargs)

    def patched_text_area(label: str, *args: Any, **kwargs: Any) -> Any:
        prefs = _WIDGET_PREFS_SNAPSHOT
        pk = LABEL_TO_PREF.get(label)
        if pk:
            wkey = _pref_widget_key(pk)
            kwargs["key"] = wkey
            if wkey not in st.session_state and pk in prefs:
                kwargs["value"] = prefs[pk]
            _strip_value_if_state(wkey, kwargs)
        return _orig_text_area(label, *args, **kwargs)

    def patched_slider(label: str, *args: Any, **kwargs: Any) -> Any:
        prefs = _WIDGET_PREFS_SNAPSHOT
        pk = LABEL_TO_PREF.get(label)
        if pk:
            wkey = _pref_widget_key(pk)
            kwargs["key"] = wkey
            if wkey not in st.session_state and pk in prefs:
                kwargs["value"] = prefs[pk]
            _strip_value_if_state(wkey, kwargs)
        return _orig_slider(label, *args, **kwargs)

    def patched_number_input(label: str, *args: Any, **kwargs: Any) -> Any:
        prefs = _WIDGET_PREFS_SNAPSHOT
        pk = LABEL_TO_PREF.get(label)
        if pk:
            wkey = _pref_widget_key(pk)
            kwargs["key"] = wkey
            if wkey not in st.session_state and pk in prefs:
                kwargs["value"] = prefs[pk]
            _strip_value_if_state(wkey, kwargs)
        return _orig_number_input(label, *args, **kwargs)

    def patched_selectbox(label: str, options: Any, *args: Any, **kwargs: Any) -> Any:
        prefs = _WIDGET_PREFS_SNAPSHOT
        pk = LABEL_TO_PREF.get(label)
        if pk:
            wkey = _pref_widget_key(pk)
            kwargs["key"] = wkey
            if wkey not in st.session_state and pk in prefs:
                val = prefs[pk]
                opts = list(options)
                if val in opts:
                    kwargs["index"] = opts.index(val)
            _strip_index_if_state(wkey, kwargs)
        return _orig_selectbox(label, options, *args, **kwargs)

    st.set_page_config = noop_set_page_config  # type: ignore[assignment]
    st.text_input = patched_text_input  # type: ignore[assignment]
    st.text_area = patched_text_area  # type: ignore[assignment]
    st.slider = patched_slider  # type: ignore[assignment]
    st.number_input = patched_number_input  # type: ignore[assignment]
    st.selectbox = patched_selectbox  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 认证 UI
# ---------------------------------------------------------------------------
def _inject_auth_page_styles() -> None:
    """仅登录页注入：浅色氛围背景、卡片层次、入场与微动效（不改变表单逻辑）。"""
    st.markdown(
        """
<style>
@keyframes mofAuthCardEnter {
  from {
    opacity: 0;
    transform: scale(0.94) translateY(18px);
  }
  to {
    opacity: 1;
    transform: scale(1) translateY(0);
  }
}
@keyframes mofAuthBgFloat {
  0% { opacity: 0.55; transform: scale(1) translate(0, 0); }
  100% { opacity: 0.85; transform: scale(1.05) translate(2%, -1%); }
}
@keyframes mofAuthIconFloat {
  0%, 100% { transform: translateY(0); }
  50% { transform: translateY(-5px); }
}
@keyframes mofAuthShine {
  0% { background-position: 0% 50%; }
  100% { background-position: 100% 50%; }
}
[data-testid="stAppViewContainer"] {
  background: linear-gradient(165deg, #f1f5f9 0%, #ffffff 42%, #f8fafc 100%) !important;
  position: relative !important;
}
[data-testid="stAppViewContainer"]::before {
  content: "";
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 0;
  background:
    radial-gradient(ellipse 55% 42% at 12% 18%, rgba(99, 102, 241, 0.11), transparent 55%),
    radial-gradient(ellipse 45% 38% at 88% 78%, rgba(16, 185, 129, 0.09), transparent 50%),
    radial-gradient(ellipse 35% 30% at 50% 95%, rgba(59, 130, 246, 0.06), transparent 45%);
  animation: mofAuthBgFloat 14s ease-in-out infinite alternate;
}
[data-testid="stAppViewContainer"] .main {
  background: transparent !important;
  position: relative;
  z-index: 1;
}
section[data-testid="stSidebar"] {
  display: none !important;
}
section[data-testid="stSidebar"] + section.main {
  margin-left: 0 !important;
  width: 100% !important;
}
[data-testid="stAppViewContainer"] .main .block-container {
  padding-top: 0.75rem !important;
  padding-bottom: 2rem !important;
  max-width: 100% !important;
  padding-left: max(0.75rem, env(safe-area-inset-left, 0px)) !important;
  padding-right: max(0.75rem, env(safe-area-inset-right, 0px)) !important;
  box-sizing: border-box !important;
}
div[data-testid="stHorizontalBlock"]:has(#mof-auth-marker) {
  min-height: calc(100vh - 5.5rem);
  min-height: calc(100dvh - 5.5rem);
  align-items: center !important;
  justify-content: center !important;
  gap: 0 !important;
  width: 100% !important;
  box-sizing: border-box !important;
}
div[data-testid="stHorizontalBlock"]:has(#mof-auth-marker)
  > div[data-testid="column"]:not(:has(#mof-auth-marker)) {
  visibility: hidden;
  pointer-events: none;
  min-width: 0 !important;
}
div[data-testid="column"]:has(#mof-auth-marker) {
  position: relative !important;
  flex: 0 1 min(360px, 92vw) !important;
  max-width: min(380px, 94vw) !important;
  width: 100% !important;
  margin-left: auto !important;
  margin-right: auto !important;
  padding: 1.75rem 1.85rem 2rem !important;
  background: transparent !important;
  border-radius: 20px !important;
  animation: mofAuthCardEnter 0.58s cubic-bezier(0.16, 1, 0.3, 1) both !important;
  isolation: isolate !important;
}
div[data-testid="column"]:has(#mof-auth-marker)::before {
  content: "";
  position: absolute;
  left: 10px;
  right: 10px;
  top: 22px;
  bottom: -14px;
  background: #d1d5db;
  border-radius: 18px;
  box-shadow: 0 14px 36px rgba(15, 23, 42, 0.14);
  z-index: 0;
  pointer-events: none;
}
div[data-testid="column"]:has(#mof-auth-marker)::after {
  content: "";
  position: absolute;
  left: 0;
  right: 0;
  top: 0;
  bottom: 0;
  background: #ffffff;
  border-radius: 20px;
  border: 1px solid #e5e7eb;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 10px 28px rgba(15, 23, 42, 0.1),
    0 22px 48px rgba(15, 23, 42, 0.12);
  z-index: 1;
  pointer-events: none;
}
div[data-testid="column"]:has(#mof-auth-marker) > * {
  position: relative;
  z-index: 2;
}
.mof-auth-brand {
  display: flex;
  align-items: flex-start;
  gap: 0.85rem;
  margin-bottom: 0.5rem;
  animation: mofAuthCardEnter 0.55s cubic-bezier(0.16, 1, 0.3, 1) both;
}
.mof-auth-brand-icon {
  font-size: clamp(2.35rem, 7vw, 3.1rem);
  line-height: 1;
  filter: drop-shadow(0 2px 8px rgba(99, 102, 241, 0.25));
  animation: mofAuthIconFloat 3.2s ease-in-out infinite;
}
.mof-auth-brand-title {
  margin: 0;
  font-size: clamp(1.75rem, 5.8vw, 2.65rem);
  font-weight: 900;
  letter-spacing: -0.035em;
  line-height: 1.1;
  color: #0f172a;
  background: linear-gradient(90deg, #312e81, #6366f1, #0d9488, #6366f1, #312e81);
  background-size: 220% auto;
  -webkit-background-clip: text;
  background-clip: text;
  -webkit-text-fill-color: transparent;
  animation: mofAuthShine 8s linear infinite;
}
.mof-auth-brand-sub {
  margin: 0.25rem 0 0 0;
  font-size: 0.88rem;
  color: #64748b;
  line-height: 1.45;
}
div[data-testid="column"]:has(#mof-auth-marker) [data-testid="stTextInput"] {
  max-width: min(240px, 100%) !important;
}
@media (max-width: 480px) {
  div[data-testid="stHorizontalBlock"]:has(#mof-auth-marker) {
    min-height: calc(100dvh - 3.5rem);
    padding-left: 0.35rem !important;
    padding-right: 0.35rem !important;
  }
  div[data-testid="column"]:has(#mof-auth-marker) {
    flex: 1 1 100% !important;
    max-width: 100% !important;
    padding: 1.25rem 1rem 1.5rem !important;
  }
  div[data-testid="column"]:has(#mof-auth-marker) [data-testid="stTextInput"] {
    max-width: 100% !important;
  }
}
div[data-testid="column"]:has(#mof-auth-marker) [data-testid="stTextInput"] input {
  width: 100% !important;
  box-sizing: border-box !important;
}
div[data-testid="column"]:has(#mof-auth-marker) input[type="text"],
div[data-testid="column"]:has(#mof-auth-marker) input[type="password"] {
  border-radius: 10px !important;
}
div[data-testid="column"]:has(#mof-auth-marker) input:focus {
  border-color: #6366f1 !important;
  box-shadow: 0 0 0 1px #6366f1 !important;
}
div[data-testid="column"]:has(#mof-auth-marker) button {
  border-radius: 10px !important;
  transition: transform 0.18s ease, box-shadow 0.22s ease, filter 0.15s ease !important;
}
div[data-testid="column"]:has(#mof-auth-marker) button:hover {
  transform: translateY(-2px);
  box-shadow: 0 6px 16px rgba(15, 23, 42, 0.12) !important;
}
div[data-testid="column"]:has(#mof-auth-marker) button[kind="primary"] {
  border-radius: 10px !important;
  font-weight: 600 !important;
  transition: filter 0.15s ease, transform 0.12s ease !important;
}
div[data-testid="column"]:has(#mof-auth-marker) button[kind="primary"]:hover {
  filter: brightness(1.06) !important;
}
div[data-testid="column"]:has(#mof-auth-marker):hover {
  transform: translateY(-2px);
  transition: transform 0.35s cubic-bezier(0.22, 1, 0.36, 1);
}
</style>
""",
        unsafe_allow_html=True,
    )


def render_auth_ui() -> None:
    _inject_auth_page_styles()
    if "mof_auth_panel" not in st.session_state:
        st.session_state["mof_auth_panel"] = "login"

    _spacer_l, mid, _spacer_r = st.columns([1, 2.2, 1])
    with mid:
        st.markdown(
            '<span id="mof-auth-marker" aria-hidden="true"></span>',
            unsafe_allow_html=True,
        )
        flash = st.session_state.pop("mof_auth_flash", None)
        if flash:
            st.success(flash)

        st.markdown(
            """
<div class="mof-auth-brand">
  <div class="mof-auth-brand-icon" aria-hidden="true">🧪</div>
  <div>
    <p class="mof-auth-brand-title">AuriSearch</p>
    <p class="mof-auth-brand-sub">📧 Email login · Verification code registration · Forgot password</p>
  </div>
</div>
""",
            unsafe_allow_html=True,
        )

        if not load_mail_config().get("configured"):
            st.info(mail_config_help_text())

        panel = st.session_state.get("mof_auth_panel", "login")

        n1, n2, n3 = st.columns(3)
        with n1:
            if st.button(
                "🔓 Login",
                key="auth_nav_login",
                use_container_width=True,
                type="primary" if panel == "login" else "secondary",
            ):
                st.session_state["mof_auth_panel"] = "login"
                st.rerun()
        with n2:
            if st.button(
                "📝 Register",
                key="auth_nav_register",
                use_container_width=True,
                type="primary" if panel == "register" else "secondary",
            ):
                st.session_state["mof_auth_panel"] = "register"
                st.rerun()
        with n3:
            if st.button(
                "🔑 Forgot Password",
                key="auth_nav_forgot",
                use_container_width=True,
                type="primary" if panel == "forgot" else "secondary",
            ):
                st.session_state["mof_auth_panel"] = "forgot"
                st.rerun()

        if panel == "login":
            with st.form("login_form"):
                le = st.text_input("📧 Email", key="auth_login_email", placeholder="name@example.com")
                lp = st.text_input("🔑 Password", type="password", key="auth_login_pass")
                submitted = st.form_submit_button("✅ Login")
            if submitted:
                uid, msg, em = verify_login(le, lp)
                if uid is None:
                    st.error(msg)
                    return
                st.session_state["mof_auth_user_id"] = uid
                st.session_state["mof_auth_email"] = em
                st.session_state.pop("mof_auth_username", None)
                st.success("Login successful, welcome to **AuriSearch**")
                st.rerun()

        elif panel == "register":
            re = st.text_input("📧 Email (used as login account)", key="auth_reg_email")
            inst = st.text_input("🏛️ Institution (required)", key="auth_reg_inst")
            rp = st.text_input("🔑 Password (≥8 chars, must contain letters and numbers)", type="password", key="auth_reg_pass")
            rp2 = st.text_input("🔁 Confirm password", type="password", key="auth_reg_pass2")
            rc = st.text_input("🔢 Email verification code", key="auth_reg_code", placeholder="6-digit code")

            c_send, _ = st.columns([1, 1])
            with c_send:
                if st.button("📨 Send registration code", key="auth_reg_send_code", use_container_width=True):
                    err = validate_email(re)
                    if err:
                        st.error(err)
                    else:
                        allowed, wait_s = _code_send_allowed(re, PURPOSE_REGISTER)
                        if not allowed:
                            st.warning(f"Please wait {wait_s} seconds before trying again.")
                        else:
                            ok, msg, _dev = send_verification_code(re, PURPOSE_REGISTER)
                            if ok:
                                _mark_code_sent(re, PURPOSE_REGISTER)
                                st.success(msg)
                            else:
                                st.error(msg)

            if st.button("✨ Complete registration", key="auth_reg_submit", type="primary", use_container_width=True):
                err = validate_email(re)
                if err:
                    st.error(err)
                    return
                if rp != rp2:
                    st.error("The two passwords you entered do not match.")
                    return
                err_i = validate_institution(inst)
                if err_i:
                    st.error(err_i)
                    return
                ok, msg = create_user_with_email(re, rp, inst, rc)
                if ok:
                    st.session_state["mof_auth_panel"] = "login"
                    st.session_state["mof_auth_flash"] = msg
                    st.rerun()
                else:
                    st.error(msg)

        else:
            fe = st.text_input("📧 Registered email", key="auth_forgot_email")
            fc = st.text_input("🔢 Email verification code", key="auth_forgot_code")
            np1 = st.text_input("🔑 New password", type="password", key="auth_forgot_pass")
            np2 = st.text_input("🔁 Confirm new password", type="password", key="auth_forgot_pass2")

            if st.button("📨 Send reset code", key="auth_forgot_send_code", use_container_width=True):
                err = validate_email(fe)
                if err:
                    st.error(err)
                else:
                    allowed, wait_s = _code_send_allowed(fe, PURPOSE_RESET)
                    if not allowed:
                        st.warning(f"Please wait {wait_s} seconds before trying again.")
                    else:
                        ok, msg, _dev = send_verification_code(fe, PURPOSE_RESET)
                        if ok:
                            _mark_code_sent(fe, PURPOSE_RESET)
                            st.success(msg)
                        else:
                            st.error(msg)

            if st.button("✅ Reset password", key="auth_forgot_submit", type="primary", use_container_width=True):
                if np1 != np2:
                    st.error("The two new passwords you entered do not match.")
                    return
                ok, msg = reset_password_with_code(fe, fc, np1)
                if ok:
                    st.session_state["mof_auth_panel"] = "login"
                    st.session_state["mof_auth_flash"] = msg
                    st.rerun()
                else:
                    st.error(msg)


def _inject_logged_in_chrome() -> None:
    """登录后主界面顶部与全局轻量动效（与 app 内容叠加）。"""
    try:
        from auri_chat import inject_chat_prominence_styles

        inject_chat_prominence_styles(st)
    except Exception:
        pass
    st.markdown(
        """
<style>
@keyframes mofToolbarIn {
  from { opacity: 0; transform: translateY(-8px); }
  to { opacity: 1; transform: translateY(0); }
}
[data-testid="stAppViewContainer"] .main .block-container > div[data-testid="stVerticalBlock"] > div:nth-child(1) {
  animation: mofToolbarIn 0.5s ease both;
}
/* Hide any lingering login card DOM after successful login */
div[data-testid="column"]:has(#mof-auth-marker) {
  display: none !important;
}
</style>
""",
        unsafe_allow_html=True,
    )


def logout_bar() -> None:
    c1, c2, c3 = st.columns([4, 2, 1])
    with c1:
        em = st.session_state.get("mof_auth_email") or st.session_state.get("mof_auth_username", "")
        st.caption(f"👤 AuriSearch · Current user: **{em}**")
    with c3:
        if st.button("🚪 Log out", key="mof_logout_btn"):
            for k in list(st.session_state.keys()):
                del st.session_state[k]
            st.rerun()


def load_main_app_module() -> None:
    spec = importlib.util.spec_from_file_location("mof_streamlit_app", APP_PATH)
    if spec is None or spec.loader is None:
        st.error(f"Cannot load application script: {APP_PATH}")
        st.stop()
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(
        page_title="AuriSearch",
        page_icon="🔍",
        layout="wide",
    )

    init_auth_db()

    if "mof_auth_user_id" not in st.session_state:
        render_auth_ui()
        st.stop()

    user_id = int(st.session_state["mof_auth_user_id"])
    prefs = load_ui_prefs(user_id)
    st.session_state["mof_ui_prefs_blob"] = prefs
    _WIDGET_PREFS_SNAPSHOT.clear()
    _WIDGET_PREFS_SNAPSHOT.update(prefs)
    seed_session_state_from_prefs(prefs)
    _install_streamlit_monkeypatch()

    _inject_logged_in_chrome()
    logout_bar()
    load_main_app_module()

    save_ui_prefs(user_id, collect_prefs_from_session_state())


main()