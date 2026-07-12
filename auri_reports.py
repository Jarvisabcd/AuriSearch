"""
AuriSearch task report: statistics, persistence, PDF export, and safe workspace cleanup.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import textwrap
import time
import urllib.request
from collections import Counter
from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

# 与 deploy_mof.py 同路径
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUTH_DB_PATH = os.path.join(_BASE_DIR, "mof_auth.db")


def get_report_path(user_root: str) -> str:
    return os.path.join(user_root, "aurisearch_task_report.json")


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_empty_report(task_spec: str) -> Dict[str, Any]:
    tid = datetime.now().strftime("%Y%m%d_%H%M%S")
    return {
        "master_task": {
            "task_id": tid,
            "task_spec": task_spec,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        },
        "rounds": [],
        "summary": {},
    }


def load_task_report(user_root: str) -> Dict[str, Any]:
    path = get_report_path(user_root)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def save_task_report(user_root: str, report: Dict[str, Any]) -> None:
    path = get_report_path(user_root)
    os.makedirs(user_root, exist_ok=True)
    if report.get("master_task"):
        report["master_task"]["updated_at"] = _now_iso()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)


def ensure_master_task(report: Dict[str, Any], task_spec: str) -> Dict[str, Any]:
    if not report.get("master_task"):
        report = new_empty_report(task_spec)
    else:
        report["master_task"]["task_spec"] = task_spec
        report["master_task"]["updated_at"] = _now_iso()
    return report


def build_query_entry(
    query: str,
    entities: str,
    mofs: list,
    raw_text: str,
    inserted_count: int,
    failed_reasons: List[str],
) -> Dict[str, Any]:
    fb = dict(Counter(failed_reasons)) if failed_reasons else {}
    return {
        "query": query,
        "entities": entities,
        "literature_chars": len(raw_text or ""),
        "extracted_count": len(mofs),
        "inserted_count": inserted_count,
        "not_inserted_count": len(mofs) - inserted_count,
        "failure_breakdown": fb,
    }


def append_search_round(
    report: Dict[str, Any],
    task_spec: str,
    parallel_results: List[dict],
    per_query_stats: List[Dict[str, Any]],
    models: Dict[str, str],
    valid_queries_count: int,
) -> Dict[str, Any]:
    report = ensure_master_task(report, task_spec)
    round_id = len(report.get("rounds", [])) + 1
    extracted = sum(s.get("extracted_count", 0) for s in per_query_stats)
    inserted = sum(s.get("inserted_count", 0) for s in per_query_stats)
    report["rounds"].append(
        {
            "round_id": round_id,
            "started_at": _now_iso(),
            "completed_at": _now_iso(),
            "models": models,
            "planned_queries": valid_queries_count,
            "executed_queries": len(per_query_stats),
            "queries": per_query_stats,
            "round_totals": {
                "extracted": extracted,
                "inserted": inserted,
                "literature_chars": sum(s.get("literature_chars", 0) for s in per_query_stats),
            },
        }
    )
    return report


def recompute_summary(report: Dict[str, Any], df: pd.DataFrame) -> Dict[str, Any]:
    rounds = report.get("rounds", [])
    all_queries: List[Dict[str, Any]] = []
    for r in rounds:
        all_queries.extend(r.get("queries", []))

    total_extracted = sum(q.get("extracted_count", 0) for q in all_queries)
    total_inserted = sum(q.get("inserted_count", 0) for q in all_queries)
    unique_sources = set()
    property_types: List[str] = []

    if df is not None and not df.empty:
        unique_sources = set(df["source_query"].dropna().astype(str).tolist())
        for col in ("electronic_conductivity", "mof_name", "metal_node"):
            if col in df.columns:
                property_types.extend(
                    [str(x).strip() for x in df[col].dropna().tolist() if str(x).strip()]
                )

    report["summary"] = {
        "total_rounds": len(rounds),
        "total_search_executions": len(all_queries),
        "total_unique_keywords": len({q.get("query") for q in all_queries if q.get("query")}),
        "total_extracted_records": total_extracted,
        "total_inserted_records": total_inserted,
        "records_in_database": int(len(df)) if df is not None else 0,
        "unique_source_queries_in_db": len(unique_sources),
        "extraction_rate": (
            round(total_inserted / total_extracted * 100, 1) if total_extracted else 0.0
        ),
        "sample_property_labels": list(dict.fromkeys(property_types))[:20],
    }
    return report


def report_to_markdown(report: Dict[str, Any], df: Optional[pd.DataFrame] = None) -> str:
    if not report.get("master_task"):
        return "# AuriSearch Technical Report\n\n(No search task records yet)\n"

    mt = report["master_task"]
    sm = report.get("summary", {})
    lines = [
        "# AuriSearch Data Collection Technical Report",
        "",
        f"**Task ID**: {mt.get('task_id', '—')}",
        f"**Report generated at**: {_now_iso()}",
        f"**Task created at**: {mt.get('created_at', '—')}",
        "",
        "## 1. Task description",
        "",
        "```",
        (mt.get("task_spec") or "").strip(),
        "```",
        "",
        "## 2. Overall statistics",
        "",
        f"| Metric | Value |",
        f"|------|------|",
        f"| Search rounds (clicks on 'Start search') | {sm.get('total_rounds', 0)} |",
        f"| Search-term executions | {sm.get('total_search_executions', 0)} |",
        f"| Unique search terms | {sm.get('total_unique_keywords', 0)} |",
        f"| Total extracted records | {sm.get('total_extracted_records', 0)} |",
        f"| Total successfully imported records | {sm.get('total_inserted_records', 0)} |",
        f"| Current database records | {sm.get('records_in_database', 0)} |",
        f"| Import success rate (import/extract) | {sm.get('extraction_rate', 0)}% |",
        "",
        "## 3. Data types and samples",
        "",
    ]
    samples = sm.get("sample_property_labels") or []
    if samples:
        lines.append("Property/material field samples (from imported records):")
        for s in samples[:15]:
            lines.append(f"- {s}")
    else:
        lines.append("- (No imported records yet)")

    if df is not None and not df.empty and "source_query" in df.columns:
        lines.extend(["", "### Import distribution by search term", ""])
        vc = df["source_query"].value_counts()
        for q, c in vc.head(15).items():
            lines.append(f"- `{q}`: {c} records")

    lines.extend(["", "## 4. Round-by-round search details", ""])
    for rnd in report.get("rounds", []):
        rt = rnd.get("round_totals", {})
        lines.extend(
            [
                f"### Round {rnd.get('round_id')}",
                "",
                f"- Completed at: {rnd.get('completed_at', '—')}",
                f"- Planned/executed search terms: {rnd.get('planned_queries', '—')} / {rnd.get('executed_queries', '—')}",
                f"- Generator model: {rnd.get('models', {}).get('generator', '—')}",
                f"- Extractor model: {rnd.get('models', {}).get('extractor', '—')}",
                f"- Round total: extracted {rt.get('extracted', 0)}, inserted {rt.get('inserted', 0)}, literature chars {rt.get('literature_chars', 0)}",
                "",
                "| Search term | Extracted | Inserted | Literature size (chars) | Unimported reason |",
                "|--------|----------|----------|----------------|------------|",
            ]
        )
        for q in rnd.get("queries", []):
            fb = q.get("failure_breakdown") or {}
            fb_str = "; ".join(f"{k}({v})" for k, v in fb.items()) if fb else "—"
            lines.append(
                f"| {q.get('query', '')[:40]} | {q.get('extracted_count', 0)} | "
                f"{q.get('inserted_count', 0)} | {q.get('literature_chars', 0)} | {fb_str} |"
            )
        lines.append("")

    lines.extend(["", "## 5. Notes", "", "This report is automatically appended by AuriSearch after each search pipeline completes."])
    return "\n".join(lines)


_NOTO_SC_URL = (
    "https://cdn.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/OTF/SimplifiedChinese/"
    "NotoSansSC-Regular.otf"
)


def _ensure_project_cjk_font() -> Optional[str]:
    """Download Noto Sans SC into fonts/ if the system has no usable font (one-time only)."""
    fonts_dir = os.path.join(_BASE_DIR, "fonts")
    os.makedirs(fonts_dir, exist_ok=True)
    dest = os.path.join(fonts_dir, "NotoSansSC-Regular.otf")
    if os.path.isfile(dest) and os.path.getsize(dest) > 100_000:
        return dest
    try:
        req = urllib.request.Request(
            _NOTO_SC_URL,
            headers={"User-Agent": "AuriSearch/1.0"},
        )
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = resp.read()
        if len(data) > 100_000:
            with open(dest, "wb") as f:
                f.write(data)
            return dest
    except Exception:
        pass
    return None


def _pick_cjk_font() -> Optional[str]:
    """Prefer .ttf/.otf (better compatibility with fpdf2); use .ttc as a fallback."""
    ttf_candidates = [
        os.path.join(_BASE_DIR, "fonts", "NotoSansSC-Regular.otf"),
        os.path.join(_BASE_DIR, "fonts", "NotoSansSC-Regular.ttf"),
        os.path.join(_BASE_DIR, "fonts", "SimHei.ttf"),
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\msyh.ttf",
        r"C:\Windows\Fonts\simsun.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ]
    ttc_candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simsun.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    ]
    for p in ttf_candidates + ttc_candidates:
        if os.path.isfile(p):
            return p
    return _ensure_project_cjk_font()


def _init_pdf_font(pdf: Any) -> Tuple[str, int, bool]:
    """Return (font_name, max_chars_per_line, supports_cjk)."""
    path = _pick_cjk_font()
    if path:
        try:
            pdf.add_font("auri_zh", "", path)
            pdf.set_font("auri_zh", size=11)
            return "auri_zh", 38, True
        except Exception:
            pass
    pdf.set_font("Helvetica", size=11)
    return "Helvetica", 72, False


def _pdf_body_lines(report: Dict[str, Any], cjk: bool) -> List[Tuple[str, int]]:
    """Return [(line, font_size), ...]; use English when no CJK font is available to avoid rendering errors."""
    mt = report.get("master_task", {})
    sm = report.get("summary", {})
    lines: List[Tuple[str, int]] = []

    if cjk:
        lines.append(("AuriSearch Data Collection Technical Report", 16))
        lines.append((f"Task ID: {mt.get('task_id', '-')}", 11))
        lines.append((f"Generated at: {_now_iso()}", 11))
        lines.append((f"Created at: {mt.get('created_at', '-')}", 11))
        lines.append(("", 11))
        lines.append(("1. Task description", 12))
        lines.append(((mt.get("task_spec") or "")[:2000], 10))
        lines.append(("", 10))
        lines.append(("2. Overall statistics", 12))
        lines.append((f"Search rounds: {sm.get('total_rounds', 0)}", 10))
        lines.append((f"Search-term executions: {sm.get('total_search_executions', 0)}", 10))
        lines.append((f"Unique search terms: {sm.get('total_unique_keywords', 0)}", 10))
        lines.append((f"Total extracted records: {sm.get('total_extracted_records', 0)}", 10))
        lines.append((f"Total imported records: {sm.get('total_inserted_records', 0)}", 10))
        lines.append((f"Current database records: {sm.get('records_in_database', 0)}", 10))
        lines.append((f"Import success rate: {sm.get('extraction_rate', 0)}%", 10))
        lines.append(("", 10))
        lines.append(("4. Round-by-round search details", 12))
        for rnd in report.get("rounds", []):
            rt = rnd.get("round_totals", {})
            lines.append((f"Round {rnd.get('round_id')} ({rnd.get('completed_at', '')})", 11))
            lines.append(
                (
                    f"  Planned/executed: {rnd.get('planned_queries', 0)}/{rnd.get('executed_queries', 0)}  "
                    f"Extracted: {rt.get('extracted', 0)} Imported: {rt.get('inserted', 0)}",
                    10,
                )
            )
            for qi, q in enumerate(rnd.get("queries", []), 1):
                fb = q.get("failure_breakdown") or {}
                fb_str = "; ".join(f"{k}({v})" for k, v in fb.items()) if fb else "none"
                lines.append((f"  [{qi}]", 9))
                qtext = (q.get("query") or "").strip()
                if qtext:
                    lines.append((qtext, 9))
                lines.append(
                    (
                        f"      Extracted {q.get('extracted_count', 0)} / Imported {q.get('inserted_count', 0)} / "
                        f"Literature {q.get('literature_chars', 0)} chars",
                        9,
                    )
                )
                lines.append((f"      Unimported: {fb_str[:180]}", 9))
        lines.append(("", 9))
        lines.append(("This report is generated automatically by AuriSearch.", 9))
        return lines

    lines.append(("AuriSearch Technical Report", 16))
    lines.append((f"Task ID: {mt.get('task_id', '-')}", 11))
    lines.append((f"Generated: {_now_iso()}", 11))
    lines.append(("", 11))
    lines.append(("Summary", 12))
    lines.append((f"Rounds: {sm.get('total_rounds', 0)}", 10))
    lines.append((f"Search runs: {sm.get('total_search_executions', 0)}", 10))
    lines.append((f"Extracted: {sm.get('total_extracted_records', 0)}", 10))
    lines.append((f"Inserted: {sm.get('total_inserted_records', 0)}", 10))
    lines.append((f"DB records: {sm.get('records_in_database', 0)}", 10))
    lines.append((f"Insert rate: {sm.get('extraction_rate', 0)}%", 10))
    lines.append(("", 10))
    lines.append(("See the Markdown report in the UI for the full task text.", 9))
    return lines


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff\u3400-\u4dbf]", text or ""))


def _needs_unicode_font(text: str) -> bool:
    """含中文、上标/特殊符号等非纯 Latin-1 字符时须用 Unicode 字体。"""
    for c in text or "":
        if ord(c) > 126:
            return True
    return False


def _is_mostly_ascii(text: str) -> bool:
    """仅用于折行策略，不用于字体选择。"""
    if not text:
        return True
    if _has_cjk(text) or _needs_unicode_font(text):
        return False
    n = len(text)
    ascii_n = sum(1 for c in text if ord(c) < 128)
    return (ascii_n / n) >= 0.72


def _wrap_line_smart(text: str, max_chars: int) -> List[str]:
    """英文按词折行；中文为主的行按字符折行（避免 framework → fr+amework）。"""
    text = (text or "").replace("\r", "").strip()
    if not text:
        return []
    if _is_mostly_ascii(text):
        wrapped = textwrap.wrap(
            text,
            width=max_chars,
            break_long_words=False,
            break_on_hyphens=True,
            replace_whitespace=False,
        )
        return wrapped if wrapped else [text]
    if re.search(r"[\u4e00-\u9fff]", text) and " " in text:
        wrapped = textwrap.wrap(
            text,
            width=max_chars,
            break_long_words=False,
            replace_whitespace=False,
        )
        return wrapped if wrapped else [text]
    if re.search(r"[\u4e00-\u9fff]", text):
        return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]
    wrapped = textwrap.wrap(
        text,
        width=max_chars,
        break_long_words=False,
        break_on_hyphens=True,
    )
    return wrapped if wrapped else [text]


def _pdf_write_lines(
    pdf: Any,
    font_name: str,
    lines: List[str],
    size: int = 10,
    line_h: float = 6.0,
    max_chars: int = 42,
) -> None:
    """在可打印宽度内写入多行文本；英文检索词用 Helvetica 按词自动换行。"""
    w = float(getattr(pdf, "epw", 0) or 0)
    if w < 20:
        w = pdf.w - pdf.l_margin - pdf.r_margin
    if w < 20:
        w = 170.0

    latin_width = max(55, int(max_chars * 1.85))

    for raw in lines:
        if not raw:
            pdf.ln(3)
            continue
        pdf.set_x(pdf.l_margin)

        if not _needs_unicode_font(raw):
            pdf.set_font("Helvetica", size=size)
            try:
                pdf.multi_cell(w, line_h, raw)
            except Exception:
                for part in _wrap_line_smart(raw, latin_width):
                    pdf.set_x(pdf.l_margin)
                    pdf.multi_cell(w, line_h, part)
            continue

        pdf.set_font(font_name, size=size)
        try:
            pdf.multi_cell(w, line_h, raw)
        except Exception:
            for chunk in _wrap_line_smart(raw, max_chars):
                pdf.set_x(pdf.l_margin)
                try:
                    pdf.multi_cell(w, line_h, chunk)
                except Exception:
                    pdf.set_font("Helvetica", size=size)
                    pdf.set_x(pdf.l_margin)
                    safe = chunk.encode("ascii", errors="replace").decode("ascii") or "-"
                    pdf.multi_cell(w, line_h, safe)
                    pdf.set_font(font_name, size=size)


def generate_pdf_bytes(report: Dict[str, Any], df: Optional[pd.DataFrame] = None) -> Tuple[bytes, str]:
    """生成 PDF；返回 (bytes, 错误信息)。按结构化内容写入，避免 Markdown 表格撑破版心。"""
    try:
        from fpdf import FPDF
    except ImportError:
        return b"", "fpdf2 is not installed, please run: pip install fpdf2"

    if not report.get("master_task"):
        return b"", "No report content"

    try:
        pdf = FPDF(format="A4")
        pdf.set_margins(18, 18, 18)
        pdf.set_auto_page_break(auto=True, margin=18)
        pdf.add_page()

        font_name, max_chars, cjk = _init_pdf_font(pdf)
        if not cjk:
            _pdf_write_lines(
                pdf,
                font_name,
                [
                    "Note: Chinese font not loaded; this PDF uses English labels.",
                    "Full Chinese report: use Markdown download on the page.",
                ],
                size=9,
                max_chars=max_chars,
            )

        for line, fsize in _pdf_body_lines(report, cjk):
            _pdf_write_lines(pdf, font_name, [line], size=fsize, max_chars=max_chars)

        out = BytesIO()
        pdf.output(out)
        return out.getvalue(), ""
    except Exception as e:
        return b"", f"PDF generation failed: {e}"


def verify_user_password(email: str, password: str) -> bool:
    from auri_auth import verify_user_password_by_email

    return verify_user_password_by_email(email, password)


def render_report_section(
    st_module: Any,
    user_root: str,
    df: pd.DataFrame,
) -> None:
    """在数据库预览下方展示技术报告与 PDF 下载。"""
    report = load_task_report(user_root)
    if not report.get("rounds"):
        st_module.subheader("📋 Data Collection Technical Report")
        if df is not None and not df.empty:
            st_module.metric("Current database records", len(df))
            st_module.info(
                "Historical data exists in the database, but no per-round technical report has been generated yet. "
                "Please run one more 'Start AuriSearch web-scale search' round to generate a full report."
            )
        else:
            st_module.info("Run at least one 'Start AuriSearch web-scale search' round to generate a cumulative technical report here.")
        return

    if report.get("rounds"):
        report = recompute_summary(report, df)
        save_task_report(user_root, report)

    st_module.subheader("📋 Data Collection Technical Report")
    sm = report.get("summary", {})
    c1, c2, c3, c4 = st_module.columns(4)
    c1.metric("Database records", sm.get("records_in_database", len(df) if df is not None else 0))
    c2.metric("Search rounds", sm.get("total_rounds", 0))
    c3.metric("Search-term executions", sm.get("total_search_executions", 0))
    c4.metric("Total imported", sm.get("total_inserted_records", 0))

    c5, c6, c7 = st_module.columns(3)
    c5.metric("Total extracted", sm.get("total_extracted_records", 0))
    c6.metric("Import success rate", f"{sm.get('extraction_rate', 0)}%")
    c7.metric("Unique search terms", sm.get("total_unique_keywords", 0))

    md_text = report_to_markdown(report, df)
    with st_module.expander("📄 View full technical report (Markdown)", expanded=True):
        st_module.markdown(md_text)

    for rnd in report.get("rounds", []):
        rt = rnd.get("round_totals", {})
        with st_module.expander(
            f"🔍 Round {rnd.get('round_id')} · Extracted {rt.get('extracted', 0)} · Imported {rt.get('inserted', 0)}",
            expanded=False,
        ):
            st_module.caption(
                f"Completed at {rnd.get('completed_at')} · Strategy: {rnd.get('models', {}).get('generator', '—')} · "
                f"Extractor: {rnd.get('models', {}).get('extractor', '—')}"
            )
            qdf = pd.DataFrame(rnd.get("queries", []))
            if not qdf.empty:
                show = qdf[
                    [
                        c
                        for c in (
                            "query",
                            "extracted_count",
                            "inserted_count",
                            "literature_chars",
                            "not_inserted_count",
                        )
                        if c in qdf.columns
                    ]
                ]
                st_module.dataframe(show, use_container_width=True)

    tid = report.get("master_task", {}).get("task_id", "task")
    try:
        pdf_bytes, pdf_err = generate_pdf_bytes(report, df)
    except Exception as e:
        pdf_bytes, pdf_err = b"", f"PDF generation failed: {e}"

    if pdf_bytes:
        st_module.download_button(
            "📥 Download Technical Report (PDF)",
            data=pdf_bytes,
            file_name=f"aurisearch_report_{tid}.pdf",
            mime="application/pdf",
            type="primary",
            key="auri_download_pdf",
        )
    else:
        st_module.error(
            pdf_err or "PDF generation failed. Please confirm that fpdf2 is installed: `pip install -r requirements-reports.txt`"
        )
        st_module.caption(
            "If this is your first time and no system CJK font is available, please keep your network connection active so the Noto font can be automatically downloaded to the fonts/ directory."
        )

    with st_module.expander("Alternative: Download Markdown version", expanded=False):
        st_module.download_button(
            "📥 Download Technical Report (Markdown)",
            data=md_text.encode("utf-8-sig"),
            file_name=f"aurisearch_report_{tid}.md",
            mime="text/markdown",
            key="auri_download_md",
        )


def render_safe_delete_section(
    st_module: Any,
    user_root: str,
    db_path: str,
    collection: Any = None,
) -> None:
    """清空当前用户任务数据与报告（二次确认 + 登录密码）。"""
    st_module.markdown('<hr class="mof-divider" />', unsafe_allow_html=True)
    st_module.subheader("🗑️ Start a New Task: Clear Data and Report")
    st_module.warning(
        "This will **permanently delete** the following for the current account: "
        "① Imported material data; ② Technical report below; ③ Search-term vector cache. "
        "This action cannot be undone — it is designed to let you start a fresh search task."
    )

    if "auri_delete_step" not in st_module.session_state:
        st_module.session_state["auri_delete_step"] = 0

    if st_module.session_state["auri_delete_step"] == 0:
        if st_module.button("I want to clear the current task data…", type="secondary", key="auri_delete_start"):
            st_module.session_state["auri_delete_step"] = 1
            st_module.rerun()

    if st_module.session_state["auri_delete_step"] >= 1:
        st_module.checkbox(
            "I understand that all data and reports will be permanently deleted and cannot be recovered",
            key="auri_delete_ack",
        )
        confirm_text = st_module.text_input(
            'Please type **DELETE** (uppercase) to confirm',
            key="auri_delete_confirm_text",
            placeholder="DELETE",
        )
        pwd = st_module.text_input(
            "Please enter your login password",
            type="password",
            key="auri_delete_password",
        )
        col_a, col_b = st_module.columns(2)
        with col_a:
            if st_module.button("✅ Confirm deletion", type="primary", key="auri_delete_final"):
                un = st_module.session_state.get("mof_auth_email") or st_module.session_state.get(
                    "mof_auth_username", ""
                )
                if not st_module.session_state.get("auri_delete_ack"):
                    st_module.error("Please check the confirmation box first.")
                elif (confirm_text or "").strip() != "DELETE":
                    st_module.error('Please type DELETE (uppercase) exactly in the confirmation field.')
                elif not verify_user_password(un, pwd):
                    st_module.error("Incorrect login password. Deletion cancelled.")
                else:
                    wipe_user_task_data(db_path, user_root, collection)
                    st_module.session_state["auri_delete_step"] = 0
                    for k in (
                        "auri_delete_ack",
                        "auri_delete_confirm_text",
                        "auri_delete_password",
                    ):
                        st_module.session_state.pop(k, None)
                    st_module.success("Database, technical report, and vector cache cleared. You may start a new task.")
                    st_module.rerun()
        with col_b:
            if st_module.button("Cancel", key="auri_delete_cancel"):
                st_module.session_state["auri_delete_step"] = 0
                st_module.rerun()


def wipe_user_task_data(
    db_path: str,
    user_root: str,
    collection: Any = None,
) -> None:
    if os.path.isfile(db_path):
        conn = sqlite3.connect(db_path, check_same_thread=False)
        cur = conn.cursor()
        cur.execute("DELETE FROM mof_data")
        conn.commit()
        conn.close()

    report_path = get_report_path(user_root)
    if os.path.isfile(report_path):
        os.remove(report_path)

    if collection is not None:
        try:
            if collection.count() > 0:
                all_ids = collection.get().get("ids") or []
                if all_ids:
                    collection.delete(ids=all_ids)
        except Exception:
            pass