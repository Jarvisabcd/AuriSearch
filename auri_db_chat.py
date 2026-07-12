"""
聊天助手用的 SQLite 只读快照与安全写操作（须 UI 确认后执行）。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st

_APP_DIR = os.path.dirname(os.path.abspath(__file__))

ALLOWED_UPDATE_FIELDS = frozenset(
    {
        "mof_name",
        "metal_node",
        "ligand",
        "electronic_conductivity",
        "conductivity_value",
        "test_conditions",
        "original_sentence",
        "doi_url",
        "source_query",
    }
)

MAX_ACTIONS_PER_BATCH = 25


def _storage_key() -> str:
    uid = st.session_state.get("mof_auth_user_id")
    if uid is None:
        return "standalone"
    try:
        return str(int(uid))
    except (TypeError, ValueError):
        return "standalone"


def get_db_path() -> str:
    sk = _storage_key()
    if sk == "standalone":
        root = _APP_DIR
    else:
        root = os.path.join(_APP_DIR, "user_data", sk)
        os.makedirs(root, exist_ok=True)
    return os.path.join(root, "mof_materials_async.db")


def normalize_mof_name(name: str) -> str:
    if not name:
        return ""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def fetch_mof_rows(limit: int = 40) -> List[Dict[str, Any]]:
    path = get_db_path()
    if not os.path.isfile(path):
        return []
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, mof_name, metal_node, ligand, electronic_conductivity,
               conductivity_value, test_conditions, original_sentence, doi_url,
               source_query, timestamp
        FROM mof_data
        ORDER BY timestamp DESC
        LIMIT ?
        """,
        (int(limit),),
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def format_rows_for_llm(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "（当前数据库暂无记录。）"
    lines = []
    for r in rows:
        lines.append(
            f"id={r['id']}; 名称={r.get('mof_name')}; "
            f"电导率文本={r.get('electronic_conductivity')}; "
            f"数值={r.get('conductivity_value')}; "
            f"金属节点={r.get('metal_node')}; 配体={r.get('ligand')}"
        )
    return "\n".join(lines)


def _record_exists(record_id: int) -> bool:
    conn = sqlite3.connect(get_db_path())
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM mof_data WHERE id = ?", (record_id,))
    ok = cur.fetchone() is not None
    conn.close()
    return ok


def validate_actions(actions: Any) -> Tuple[List[Dict[str, Any]], List[str]]:
    errors: List[str] = []
    if not actions:
        return [], errors
    if not isinstance(actions, list):
        return [], ["操作列表格式无效"]
    if len(actions) > MAX_ACTIONS_PER_BATCH:
        return [], [f"单次最多 {MAX_ACTIONS_PER_BATCH} 条操作"]

    clean: List[Dict[str, Any]] = []
    for i, raw in enumerate(actions):
        if not isinstance(raw, dict):
            errors.append(f"第 {i + 1} 条：非对象")
            continue
        op = str(raw.get("op", "")).strip().lower()
        rid = raw.get("id")
        try:
            record_id = int(rid)
        except (TypeError, ValueError):
            errors.append(f"第 {i + 1} 条：缺少有效 id")
            continue
        if not _record_exists(record_id):
            errors.append(f"第 {i + 1} 条：id={record_id} 不存在")
            continue
        if op == "delete":
            clean.append({"op": "delete", "id": record_id, "reason": str(raw.get("reason", ""))})
            continue
        if op == "update":
            fields = raw.get("set") or raw.get("fields") or {}
            if not isinstance(fields, dict) or not fields:
                errors.append(f"第 {i + 1} 条：update 缺少 set 字段")
                continue
            safe: Dict[str, Any] = {}
            for k, v in fields.items():
                if k not in ALLOWED_UPDATE_FIELDS:
                    errors.append(f"第 {i + 1} 条：不允许修改列 {k}")
                    continue
                safe[k] = v
            if not safe:
                errors.append(f"第 {i + 1} 条：无有效可改字段")
                continue
            clean.append(
                {
                    "op": "update",
                    "id": record_id,
                    "set": safe,
                    "reason": str(raw.get("reason", "")),
                }
            )
            continue
        errors.append(f"第 {i + 1} 条：未知 op {op}")
    return clean, errors


def format_actions_preview(actions: List[Dict[str, Any]]) -> str:
    if not actions:
        return ""
    lines = []
    for a in actions:
        if a["op"] == "delete":
            lines.append(f"- **删除** 记录 `id={a['id']}`" + (f"（{a.get('reason')}）" if a.get("reason") else ""))
        else:
            fields = ", ".join(f"`{k}` → {v!r}" for k, v in a["set"].items())
            lines.append(f"- **更新** 记录 `id={a['id']}`：{fields}")
    return "\n".join(lines)


def execute_actions(actions: List[Dict[str, Any]]) -> Tuple[int, List[str]]:
    """执行已校验操作，返回 (影响行数, 日志行)。"""
    path = get_db_path()
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    affected = 0
    logs: List[str] = []
    try:
        for a in actions:
            if a["op"] == "delete":
                cur.execute("DELETE FROM mof_data WHERE id = ?", (a["id"],))
                affected += cur.rowcount
                logs.append(f"已删除 id={a['id']}")
            elif a["op"] == "update":
                fields = dict(a["set"])
                if "mof_name" in fields:
                    nm = str(fields["mof_name"])
                    fields["normalized_name"] = normalize_mof_name(nm)
                if "conductivity_value" in fields:
                    try:
                        fields["conductivity_value"] = float(fields["conductivity_value"])
                    except (TypeError, ValueError):
                        fields["conductivity_value"] = 0.0
                cols = ", ".join(f"{k} = ?" for k in fields)
                vals = list(fields.values()) + [a["id"]]
                cur.execute(f"UPDATE mof_data SET {cols} WHERE id = ?", vals)
                affected += cur.rowcount
                logs.append(f"已更新 id={a['id']}: {', '.join(fields.keys())}")
        conn.commit()
    except Exception as e:
        conn.rollback()
        raise RuntimeError(f"数据库写入失败：{e}") from e
    finally:
        conn.close()
    return affected, logs


def infer_actions_from_reply(reply: str, user_text: str = "") -> List[Dict[str, Any]]:
    """从助手自然语言回复中推断删除操作（JSON 解析失败时的备用）。"""
    blob = f"{reply}\n{user_text}"
    if not re.search(r"删除|移除|清除|删掉|去掉", blob):
        return []

    actions: List[Dict[str, Any]] = []
    seen: set[int] = set()

    def _add_delete(rid: int) -> None:
        if rid in seen:
            return
        seen.add(rid)
        actions.append({"op": "delete", "id": rid, "reason": "按助手文字方案"})

    for m in re.finditer(r"(?:\bid\b|ID|记录)\s*[=：:#]?\s*(\d+)", reply, re.IGNORECASE):
        _add_delete(int(m.group(1)))

    for m in re.finditer(
        r"(?:以下|这些)?\s*(?:记录|条目|id[s]?)\s*[=：:]\s*([\d\s,、，;；]+)",
        reply,
        re.IGNORECASE,
    ):
        for num in re.findall(r"\d+", m.group(1)):
            _add_delete(int(num))

    for m in re.finditer(r"\b(?:id|ID)\s*(?:为|是)?\s*(\d+)\b", reply):
        _add_delete(int(m.group(1)))

    # 「删除 … 7、8、9」或句末枚举 id
    if re.search(r"删除", reply):
        for m in re.finditer(r"(?:^|[、，,\s])(\d{1,6})(?=[、，,\s]|$)", reply):
            _add_delete(int(m.group(1)))

    return actions[:MAX_ACTIONS_PER_BATCH]


def parse_actions_json(text: str) -> Optional[List[Dict[str, Any]]]:
    text = (text or "").strip()
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\[[\s\S]*\]", text)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    if isinstance(data, dict) and "actions" in data:
        data = data["actions"]
    if not isinstance(data, list):
        return None
    return data
