"""
AuriSearch 搜索推荐引擎：基于用户历史检索词、数据库记录与聊天偏好记忆，
为用户在「搜索要求」输入框中提供实时智能补全与推荐。

推荐来源（按优先级）：
1. source_query  — 历史执行过的检索词（SQLite mof_data 表）
2. ChromaDB      — 向量缓存中的检索词历史（含 score 排序）
3. chat_memory   — 聊天助手记忆（material_focus / search_focus / focus_properties 等）
4. LLM 补全     — 有 API Key 时调用轻量模型，根据输入片段给出补全（可选，异步）
"""

from __future__ import annotations

import re
import sqlite3
import json
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st

# ─────────────────────────────────────────────
# 1. 本地历史挖掘（不依赖 API）
# ─────────────────────────────────────────────

def _tokenize(text: str) -> List[str]:
    """简单分词：按非字母数字汉字切割，返回小写 token 列表。"""
    tokens = re.findall(r"[\w\u4e00-\u9fff]+", text.lower())
    return [t for t in tokens if len(t) > 1]


def _score_candidate(candidate: str, query_tokens: List[str]) -> float:
    """对候选推荐词打分（0~1）：token 覆盖率 + 前缀加权。"""
    if not candidate or not query_tokens:
        return 0.0
    c_lower = candidate.lower()
    c_tokens = _tokenize(candidate)
    hit = sum(1 for t in query_tokens if t in c_lower)
    prefix_bonus = 0.35 if any(c_lower.startswith(t) for t in query_tokens) else 0.0
    token_bonus = 0.25 if any(t in c_tokens for t in query_tokens) else 0.0
    base = hit / max(len(query_tokens), 1)
    return min(1.0, base + prefix_bonus + token_bonus)


def get_history_suggestions(
    db_path: str,
    partial_input: str,
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """
    从 mof_data.source_query 中挖掘历史检索词，按相关度排序返回。

    返回格式：[{"text": str, "score": float, "source": "history", "count": int}, ...]
    """
    if not partial_input or not partial_input.strip():
        return _get_recent_history(db_path, limit)

    tokens = _tokenize(partial_input)
    if not tokens:
        return _get_recent_history(db_path, limit)

    try:
        conn = sqlite3.connect(db_path, check_same_thread=False)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT source_query, COUNT(*) as cnt
            FROM mof_data
            WHERE source_query IS NOT NULL AND source_query != ''
            GROUP BY source_query
            ORDER BY cnt DESC
            LIMIT 200
            """,
        )
        rows = cur.fetchall()
        conn.close()
    except Exception:
        return []

    scored: List[Tuple[float, int, str]] = []
    for (q, cnt) in rows:
        q = (q or "").strip()
        if not q:
            continue
        s = _score_candidate(q, tokens)
        if s > 0.01:
            scored.append((s, cnt, q))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    seen = set()
    results = []
    for score, cnt, text in scored[:limit]:
        if text in seen:
            continue
        seen.add(text)
        results.append({"text": text, "score": round(score, 3), "source": "history", "count": cnt})
    return results


def _get_recent_history(db_path: str, limit: int) -> List[Dict[str, Any]]:
    """无输入时返回最近最频繁的历史检索词。"""
    try:
        conn = sqlite3.connect(db_path, check_same_thread=False)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT source_query, COUNT(*) as cnt
            FROM mof_data
            WHERE source_query IS NOT NULL AND source_query != ''
            GROUP BY source_query
            ORDER BY MAX(timestamp) DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = cur.fetchall()
        conn.close()
    except Exception:
        return []
    return [
        {"text": q, "score": 0.5, "source": "history", "count": cnt}
        for (q, cnt) in rows
        if (q or "").strip()
    ]


# ─────────────────────────────────────────────
# 2. ChromaDB 向量历史挖掘
# ─────────────────────────────────────────────

def get_vector_suggestions(
    collection: Any,
    partial_input: str,
    limit: int = 5,
) -> List[Dict[str, Any]]:
    """
    从 ChromaDB 向量缓存中找语义相近的历史检索词。
    ChromaDB 的 query_texts 需要 embedding，会消耗 API，所以只在有输入时调用。
    """
    if collection is None or not (partial_input or "").strip():
        return []
    try:
        n = min(limit, collection.count())
        if n <= 0:
            return []
        results = collection.query(
            query_texts=[partial_input.strip()],
            n_results=n,
            include=["documents", "distances", "metadatas"],
        )
        docs = (results.get("documents") or [[]])[0]
        dists = (results.get("distances") or [[]])[0]
        metas = (results.get("metadatas") or [[]])[0]
        out = []
        for doc, dist, meta in zip(docs, dists, metas):
            doc = (doc or "").strip()
            if not doc:
                continue
            # cosine distance → similarity
            sim = max(0.0, 1.0 - float(dist))
            if sim < 0.25:
                continue
            out.append({
                "text": doc,
                "score": round(sim, 3),
                "source": "vector",
                "count": int((meta or {}).get("score", 1)),
            })
        return out
    except Exception:
        return []


# ─────────────────────────────────────────────
# 3. 聊天记忆偏好挖掘
# ─────────────────────────────────────────────

def get_memory_suggestions(
    chat_memory: Dict[str, str],
    partial_input: str,
    limit: int = 4,
) -> List[Dict[str, Any]]:
    """
    从聊天助手长期记忆中提取与当前输入相关的推荐片段。
    """
    if not chat_memory:
        return []

    # 提取记忆中的候选短语
    candidates: List[str] = []
    for field in ("search_focus", "material_focus", "focus_properties", "extra_notes", "focus_domains"):
        val = (chat_memory.get(field) or "").strip()
        if not val:
            continue
        # 按分号/换行拆分
        parts = [p.strip() for p in re.split(r"[;；\n]", val) if p.strip()]
        candidates.extend(parts)
    # 去重
    candidates = list(dict.fromkeys(candidates))

    if not (partial_input or "").strip():
        # 无输入时直接返回前 N 条记忆偏好
        return [
            {"text": c, "score": 0.6, "source": "memory", "count": 0}
            for c in candidates[:limit]
        ]

    tokens = _tokenize(partial_input)
    scored = []
    for c in candidates:
        s = _score_candidate(c, tokens)
        if s > 0.0:
            scored.append((s, c))
    scored.sort(key=lambda x: -x[0])
    return [
        {"text": c, "score": round(s, 3), "source": "memory", "count": 0}
        for s, c in scored[:limit]
    ]


# ─────────────────────────────────────────────
# 4. LLM 补全推荐（轻量，快速）
# ─────────────────────────────────────────────

def get_llm_completions(
    partial_input: str,
    api_key: str,
    base_url: str,
    model: str,
    history_context: List[str],
    memory_context: Dict[str, str],
    limit: int = 4,
) -> List[Dict[str, Any]]:
    """
    调用 LLM，根据用户输入片段和历史偏好，生成高质量搜索补全建议。
    返回格式与其他来源一致。
    """
    if not (api_key or "").strip() or not (partial_input or "").strip():
        return []

    # 构建上下文
    history_str = "\n".join(f"- {q}" for q in (history_context or [])[:10]) or "(none)"
    mem_str = ""
    if memory_context:
        parts = []
        for k in ("material_focus", "search_focus", "focus_properties", "focus_domains"):
            v = (memory_context.get(k) or "").strip()
            if v:
                parts.append(f"{k}: {v}")
        mem_str = "\n".join(parts) if parts else "(No preference memory yet)"

    prompt = f"""You are a literature search assistant for materials science, chemistry, physics, and biology.
The user is typing a "search requirement and focus" field. The fragment entered so far is:
"{partial_input}"

User's past search terms (for reference, do not repeat):
{history_str}

User's long-term preference memory:
{mem_str}

Based on the above, complete or suggest {limit} full "search requirement" descriptions. Each should be a clear, complete search intent (15–80 words) covering different angles.
Requirements:
- Prioritize completing what the user has already typed into a sensible full search task
- Each suggestion should differ meaningfully from the existing history terms
- Use English, professional and concise
- Output a JSON array only, no Markdown. Format: ["suggestion1", "suggestion2", ...]"""

    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key.strip(), base_url=base_url)
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
            max_tokens=512,
        )
        raw = (resp.choices[0].message.content or "").strip()
        # 去除可能的 markdown 包裹
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw).strip()
        suggestions = json.loads(raw)
        if isinstance(suggestions, list):
            return [
                {"text": str(s).strip(), "score": 0.9, "source": "llm", "count": 0}
                for s in suggestions
                if str(s).strip()
            ][:limit]
    except Exception:
        pass
    return []


# ─────────────────────────────────────────────
# 5. 聚合推荐（主入口）
# ─────────────────────────────────────────────

def get_aggregated_suggestions(
    partial_input: str,
    db_path: str,
    collection: Any = None,
    chat_memory: Optional[Dict[str, str]] = None,
    api_key: str = "",
    base_url: str = "https://openrouter.ai/api/v1",
    model: str = "",
    use_llm: bool = False,
    total_limit: int = 8,
) -> List[Dict[str, Any]]:
    """
    聚合所有来源的推荐，去重后按 score 排序，返回最终推荐列表。

    各来源 score 区间说明：
    - history: 0.0~1.0（基于 token 匹配）
    - vector:  0.25~1.0（基于语义相似度）
    - memory:  0.0~1.0（基于 token 匹配）
    - llm:     0.9（固定高分，质量最好但最慢）
    """
    results: List[Dict[str, Any]] = []

    # --- 历史检索词 ---
    hist = get_history_suggestions(db_path, partial_input, limit=10)
    results.extend(hist)

    # --- 聊天记忆 ---
    mem = get_memory_suggestions(chat_memory or {}, partial_input, limit=5)
    results.extend(mem)

    # --- ChromaDB 向量（有输入才查，避免无意义开销）---
    if (partial_input or "").strip() and collection is not None:
        vec = get_vector_suggestions(collection, partial_input, limit=5)
        results.extend(vec)

    # --- LLM 补全（可选，速度较慢）---
    if use_llm and (api_key or "").strip() and (partial_input or "").strip():
        history_ctx = [r["text"] for r in hist[:8]]
        llm_sug = get_llm_completions(
            partial_input,
            api_key,
            base_url,
            model,
            history_ctx,
            chat_memory or {},
            limit=4,
        )
        results.extend(llm_sug)

    # --- 去重（保留得分最高的同文本条目）---
    seen: Dict[str, Dict[str, Any]] = {}
    for item in results:
        t = (item.get("text") or "").strip()
        if not t:
            continue
        # 标准化：忽略大小写与多余空格
        key = re.sub(r"\s+", " ", t.lower())
        if key not in seen or item["score"] > seen[key]["score"]:
            seen[key] = dict(item)
            seen[key]["text"] = t  # 保留原始文本大小写

    # 过滤掉与当前输入完全相同的项
    inp_key = re.sub(r"\s+", " ", (partial_input or "").lower().strip())
    deduped = [v for k, v in seen.items() if k != inp_key]

    # 排序：先 score 降序，同 score 时 history > vector > memory > llm
    source_order = {"history": 0, "vector": 1, "memory": 2, "llm": 3}
    deduped.sort(key=lambda x: (-x["score"], source_order.get(x["source"], 9)))

    return deduped[:total_limit]


# ─────────────────────────────────────────────
# 6. Streamlit UI 渲染
# ─────────────────────────────────────────────

_SUGGEST_SOURCE_LABELS = {
    "history": ("🕘", "History", "#6366f1"),
    "vector":  ("🔗", "Similar", "#0d9488"),
    "memory":  ("🧠", "Prefs", "#f59e0b"),
    "llm":     ("✨", "AI", "#8b5cf6"),
}

_SUGGEST_CSS = """
<style>
.auri-suggest-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 0.42rem 0.5rem;
  margin: 0.45rem 0 0.2rem 0;
  padding: 0.55rem 0.7rem 0.6rem;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  background: linear-gradient(135deg, #f8fafc 0%, #faf5ff 100%);
  animation: auriSugIn 0.28s cubic-bezier(0.22,1,0.36,1) both;
}
@keyframes auriSugIn {
  from { opacity: 0; transform: translateY(6px); }
  to   { opacity: 1; transform: translateY(0); }
}
.auri-suggest-label {
  width: 100%;
  font-size: 0.78rem;
  color: #64748b;
  margin-bottom: 0.25rem;
  font-weight: 500;
}
.auri-suggest-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0.28rem 0.72rem;
  border-radius: 99px;
  border: 1px solid #c7d2fe;
  background: #ffffff;
  color: #1e1b4b;
  font-size: 0.82rem;
  line-height: 1.35;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s, transform 0.12s, box-shadow 0.15s;
  max-width: 36ch;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  box-shadow: 0 1px 3px rgba(15,23,42,0.06);
}
.auri-suggest-pill:hover {
  background: #eef2ff;
  border-color: #6366f1;
  transform: translateY(-1px);
  box-shadow: 0 3px 10px rgba(99,102,241,0.18);
}
.auri-suggest-pill .sug-badge {
  font-size: 0.7rem;
  padding: 0.05rem 0.38rem;
  border-radius: 99px;
  font-weight: 600;
  flex-shrink: 0;
}
.auri-suggest-pill .sug-count {
  font-size: 0.7rem;
  color: #94a3b8;
  flex-shrink: 0;
}
</style>
"""


def render_search_suggestions(
    st_module: Any,
    suggestions: List[Dict[str, Any]],
    input_key: str = "mof_ui__user_intent",
    container_key: str = "auri_suggest_container",
) -> None:
    """
    在 Streamlit 中渲染搜索推荐卡片。
    用户点击某条推荐时，将其文本写入 session_state[input_key] 并触发 rerun。

    注意：Streamlit 不支持在 text_input 下方用 JS 注入点击事件，
    因此推荐以「小按钮卡片」形式渲染。点击按钮即写入 session_state。
    """
    if not suggestions:
        return

    st_module.markdown(_SUGGEST_CSS, unsafe_allow_html=True)

    # 标题行
    col_l, col_r = st_module.columns([5, 1])
    with col_l:
        st_module.caption("💡 **Search suggestions** — click any tag to fill in quickly")
    with col_r:
        if st_module.button("✕ Close", key=f"{container_key}_close", use_container_width=True):
            st.session_state[f"{container_key}_dismissed"] = True
            st_module.rerun()

    # 推荐标签（每行最多 4 个）
    row_size = 4
    for row_start in range(0, len(suggestions), row_size):
        cols = st_module.columns(row_size)
        for col, item in zip(cols, suggestions[row_start:row_start + row_size]):
            text = item.get("text", "")
            source = item.get("source", "history")
            count = item.get("count", 0)
            icon, label, color = _SUGGEST_SOURCE_LABELS.get(
                source, ("🔍", source, "#6366f1")
            )
            display = text if len(text) <= 30 else text[:28] + "…"
            btn_label = f"{icon} {display}"
            btn_key = f"{container_key}_btn_{abs(hash(text)) % 10_000_000}"
            with col:
                if st_module.button(
                    btn_label,
                    key=btn_key,
                    use_container_width=True,
                    help=f"[{label}] {text}" + (f" (seen {count} times in history)" if count > 0 else ""),
                ):
                    st.session_state[input_key] = text
                    st.session_state[f"{container_key}_dismissed"] = True
                    st_module.rerun()


def should_show_suggestions(
    partial_input: str,
    container_key: str = "auri_suggest_container",
) -> bool:
    """判断当前是否应展示推荐面板（未被用户关闭，且有输入或有历史）。"""
    if st.session_state.get(f"{container_key}_dismissed"):
        # 输入内容变化后重置关闭状态
        last = st.session_state.get(f"{container_key}_last_input", "")
        current = (partial_input or "").strip()
        if current != last:
            st.session_state.pop(f"{container_key}_dismissed", None)
            st.session_state[f"{container_key}_last_input"] = current
        else:
            return False
    st.session_state[f"{container_key}_last_input"] = (partial_input or "").strip()
    return True