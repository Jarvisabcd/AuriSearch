"""
OpenAlex（找 OA PDF）+ MinerU / magic-pdf（抠图）组合拳。
提取的图片统一命名为：{论文名}_Figure_{编号}.{ext}
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
OPENALEX_MAILTO = os.environ.get("OPENALEX_MAILTO", "aurisearch@example.com")
# MinerU 安装在 conda 环境 mineru_env；可用环境变量覆盖
MINERU_CONDA_ENV = os.environ.get("MINERU_CONDA_ENV", "mineru_env")
MINERU_PYTHON = os.environ.get("MINERU_PYTHON", "").strip()
MINERU_CLI = os.environ.get("MINERU_CLI", "").strip()
FIGURE_FILTER_MODEL = os.environ.get("FIGURE_FILTER_MODEL", "openai/gpt-4o-mini")
FIGURE_FILTER_MAX_TOKENS = int(os.environ.get("FIGURE_FILTER_MAX_TOKENS", "256"))
FIGURE_BATCH_SIZE = int(os.environ.get("FIGURE_BATCH_SIZE", "10"))
FIGURE_NUM_RE = re.compile(r"(?:Figure|Fig\.?|图)\s*(\d+[a-zA-Z]?)", re.IGNORECASE)
MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}


def sanitize_paper_slug(title: str, max_len: int = 80) -> str:
    if not title:
        return "unknown_paper"
    slug = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title.strip())
    slug = re.sub(r"\s+", "_", slug)
    slug = slug.strip("._") or "unknown_paper"
    return slug[:max_len]


def _openalex_headers() -> Dict[str, str]:
    return {"User-Agent": f"AuriSearch/1.0 (mailto:{OPENALEX_MAILTO})"}


def _normalize_openalex_query(query: str) -> str:
    """OpenAlex 对过长检索词排序较差，保留核心词并去重。"""
    stop = {
        "the", "and", "for", "with", "using", "from", "that", "this", "into",
        "via", "about", "based", "through",
    }
    tokens: List[str] = []
    seen: set = set()
    for raw in re.findall(r"[A-Za-z0-9\-]+", query):
        term = raw.strip("-")
        if len(term) < 2:
            continue
        key = term.lower()
        if key in stop or key in seen:
            continue
        seen.add(key)
        tokens.append(term)
        if len(tokens) >= 8:
            break
    return " ".join(tokens) if tokens else query.strip()


def _looks_like_pdf_url(url: str) -> bool:
    u = url.strip().lower()
    if not u or not u.startswith(("http://", "https://")):
        return False
    if u.endswith(".pdf"):
        return True
    pdf_markers = (
        "pdfdirect",
        "articlepdf",
        "/pdf",
        "bitstream",
        "servlets/purl",
        "download/pdf",
        "pdf?",
    )
    if any(marker in u for marker in pdf_markers):
        return True
    if "doi.org/" in u:
        return False
    return "pdf" in u


def _pdf_host_score(url: str) -> float:
    """估算 PDF 链接的程序化可下载性（越高越优先）。"""
    u = url.lower()
    blocked = (
        "onlinelibrary.wiley.com",
        "cell.com/article",
        "sciencedirect.com",
        "link.springer.com/article",
        "tandfonline.com/doi/pdf",
        "acs.org/doi/pdf",
    )
    if any(marker in u for marker in blocked):
        return 0.1
    easy = (
        ("arxiv.org", 1.0),
        ("osti.gov", 0.95),
        ("nature.com", 0.92),
        ("pnas.org", 0.9),
        ("mdpi.com", 0.85),
        ("frontiersin.org", 0.85),
        ("plos.org", 0.85),
        ("ncbi.nlm.nih.gov/pmc", 0.88),
        ("europepmc.org", 0.88),
        ("bitstream", 0.82),
        ("/servlets/purl/", 0.82),
        ("pure.", 0.78),
    )
    for marker, score in easy:
        if marker in u:
            return score
    if u.endswith(".pdf"):
        return 0.65
    return 0.4


def _sort_pdf_urls(urls: List[str]) -> List[str]:
    return sorted(urls, key=_pdf_host_score, reverse=True)


def _collect_pdf_url_candidates(work: Dict[str, Any]) -> List[str]:
    """从 OpenAlex work 记录中收集可能的 PDF 链接（去重后按可下载性排序）。"""
    urls: List[str] = []
    seen: set = set()

    def add(raw: Any) -> None:
        if not raw:
            return
        url = str(raw).strip()
        if not url or url in seen:
            return
        seen.add(url)
        if _looks_like_pdf_url(url):
            urls.append(url)

    oa = work.get("open_access") or {}
    add(oa.get("oa_url"))

    for loc_key in ("best_oa_location", "primary_location"):
        loc = work.get(loc_key) or {}
        add(loc.get("pdf_url"))

    for loc in work.get("locations") or []:
        if not isinstance(loc, dict):
            continue
        add(loc.get("pdf_url"))

    return _sort_pdf_urls(urls)


def _title_relevance_score(title: str, query: str) -> float:
    title_lower = re.sub(r"<[^>]+>", " ", title or "").lower()
    query_terms = [
        t for t in re.findall(r"[A-Za-z0-9\-]+", query.lower()) if len(t) > 2
    ]
    if not query_terms:
        return 0.0
    hits = sum(1 for term in query_terms if term in title_lower)
    score = hits / len(query_terms)
    if any(
        marker in title_lower
        for marker in ("mof", "metal-organic", "metal–organic", "metal‐organic")
    ):
        score += 0.35
    if any(marker in title_lower for marker in ("conduct", "four-point", "probe", "thin film")):
        score += 0.15
    return score


def search_openalex_oa_papers(query: str, limit: int = 3) -> List[Dict[str, Any]]:
    """通过 OpenAlex 检索带开放获取 PDF 链接的论文。"""
    search_text = _normalize_openalex_query(query)
    fetch_n = max(limit * 6, 12)
    params = {
        "search": search_text,
        "per-page": min(fetch_n, 25),
        "filter": "is_oa:true",
        "sort": "relevance_score:desc",
        "select": "id,title,doi,open_access,primary_location,best_oa_location,locations",
    }
    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            resp = requests.get(
                OPENALEX_WORKS_URL,
                params=params,
                headers=_openalex_headers(),
                timeout=30,
            )
            resp.raise_for_status()
            candidates: List[Dict[str, Any]] = []
            for work in resp.json().get("results", []):
                pdf_urls = _collect_pdf_url_candidates(work)
                if not pdf_urls:
                    continue
                title = (work.get("title") or "Untitled").strip()
                doi = work.get("doi") or ""
                if isinstance(doi, str):
                    doi = doi.replace("https://doi.org/", "")
                host_score = _pdf_host_score(pdf_urls[0])
                candidates.append(
                    {
                        "work_id": work.get("id", ""),
                        "title": title,
                        "doi": doi,
                        "oa_url": pdf_urls[0],
                        "pdf_urls": pdf_urls,
                        "relevance": _title_relevance_score(title, query)
                        + host_score * 0.3,
                    }
                )
            candidates.sort(key=lambda p: p["relevance"], reverse=True)
            papers = candidates[:limit]
            for paper in papers:
                paper.pop("relevance", None)
            return papers
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"OpenAlex 请求失败: {last_err}")


def _format_download_error(exc: Exception, url: str = "") -> str:
    msg = str(exc)
    probe = f"{url} {msg}".lower()
    if "403" in msg or "forbidden" in msg.lower():
        publisher = "出版社"
        if "wiley" in probe:
            publisher = "Wiley"
        elif "cell.com" in probe or "cell press" in probe:
            publisher = "Cell Press"
        elif "elsevier" in probe or "sciencedirect" in probe:
            publisher = "Elsevier"
        elif "springer" in probe:
            publisher = "Springer"
        return (
            f"403 Forbidden（{publisher} 禁止程序直接下载；OpenAlex 虽标记 OA，"
            f"通常需在浏览器中打开，非论文本身不可获取）"
        )
    return msg


def _download_pdf_once(url: str, dest_path: Path, timeout: int = 120) -> None:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/pdf,*/*",
    }
    if "wiley.com" in url.lower():
        headers["Referer"] = url.replace("/pdfdirect/", "/").split("?")[0]
    with requests.get(url, headers=headers, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "html" in ctype and "pdf" not in ctype:
            raise ValueError(f"链接返回 HTML 而非 PDF: {url}")
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
    if dest_path.stat().st_size < 1024:
        raise ValueError("下载的 PDF 文件过小，可能无效")


def download_pdf(
    url: str,
    dest_path: Path,
    timeout: int = 120,
    *,
    fallback_urls: Optional[List[str]] = None,
    retries: int = 2,
) -> str:
    """下载 PDF；支持备用链接与 5xx 重试。返回实际成功的 URL。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    candidates: List[str] = []
    for raw in [url, *(fallback_urls or [])]:
        u = (raw or "").strip()
        if u and u not in candidates:
            candidates.append(u)
    if not candidates:
        raise ValueError("未提供有效的 PDF 链接")

    last_err: Optional[Exception] = None
    for candidate in candidates:
        for attempt in range(retries + 1):
            try:
                if dest_path.exists():
                    dest_path.unlink()
                _download_pdf_once(candidate, dest_path, timeout=timeout)
                return candidate
            except requests.HTTPError as exc:
                last_err = exc
                status = exc.response.status_code if exc.response is not None else 0
                if status in (502, 503, 504, 429) and attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except Exception as exc:
                last_err = exc
                break
    raise RuntimeError(f"所有 PDF 链接均下载失败: {last_err}")


def _figure_num_from_text(text: str) -> Optional[str]:
    if not text:
        return None
    m = FIGURE_NUM_RE.search(text)
    return m.group(1) if m else None


def _collect_markdown_image_refs(md_text: str, work_dir: Path) -> List[Tuple[str, str, Optional[str]]]:
    """返回 [(相对或绝对图片路径, caption, figure_num), ...] 按 Markdown 出现顺序。"""
    refs: List[Tuple[str, str, Optional[str]]] = []
    for alt, rel_path in MD_IMAGE_RE.findall(md_text):
        caption = (alt or "").strip()
        fig_num = _figure_num_from_text(caption)
        refs.append((rel_path.strip(), caption, fig_num))
    return refs


def _resolve_image_path(work_dir: Path, ref_path: str) -> Optional[Path]:
    p = Path(ref_path)
    if p.is_absolute() and p.is_file():
        return p
    candidates = [
        work_dir / ref_path,
        work_dir / ref_path.lstrip("./"),
    ]
    for c in candidates:
        if c.is_file():
            return c
    name = Path(ref_path).name
    for found in work_dir.rglob(name):
        if found.is_file() and found.suffix.lower() in IMAGE_EXTS:
            return found
    return None


def _assign_figure_numbers(
    refs: List[Tuple[str, str, Optional[str]]],
) -> List[Tuple[str, str, str]]:
    """为每条图片引用确定最终编号（优先图注，否则按顺序递增）。"""
    out: List[Tuple[str, str, str]] = []
    used: set = set()
    seq = 1
    for rel_path, caption, fig_num in refs:
        num = fig_num
        if not num:
            while str(seq) in used:
                seq += 1
            num = str(seq)
            seq += 1
        base = num
        suffix = 0
        while num in used:
            suffix += 1
            num = f"{base}_{suffix}"
        used.add(num)
        out.append((rel_path, caption, num))
    return out


def rename_figures_with_paper_metadata(
    paper_title: str,
    work_dir: Path,
    final_dir: Path,
) -> List[Dict[str, Any]]:
    """
    将 MinerU 工作目录中的图片重命名并复制到 final_dir。
    命名格式：{论文名}_Figure_{编号}.ext
    """
    paper_slug = sanitize_paper_slug(paper_title)
    final_dir.mkdir(parents=True, exist_ok=True)

    md_files = sorted(work_dir.rglob("*.md"), key=lambda p: len(str(p)))
    md_text = ""
    for md in md_files:
        try:
            md_text += md.read_text(encoding="utf-8", errors="ignore") + "\n"
        except OSError:
            pass

    saved: List[Dict[str, Any]] = []
    if md_text.strip():
        refs = _collect_markdown_image_refs(md_text, work_dir)
        numbered = _assign_figure_numbers(refs)
        for rel_path, caption, fig_num in numbered:
            src = _resolve_image_path(work_dir, rel_path)
            if not src or not src.is_file():
                continue
            ext = src.suffix.lower() or ".png"
            dest_name = f"{paper_slug}_Figure_{fig_num}{ext}"
            dest = final_dir / dest_name
            shutil.copy2(src, dest)
            saved.append(
                {
                    "paper_title": paper_title,
                    "paper_slug": paper_slug,
                    "figure_number": fig_num,
                    "caption": caption,
                    "saved_path": str(dest),
                    "source_image": str(src),
                }
            )
        if saved:
            return saved

    # 无 Markdown 时：按文件名排序兜底
    images = sorted(
        [
            p
            for p in work_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS
        ],
        key=lambda p: (p.stat().st_mtime, str(p)),
    )
    for idx, src in enumerate(images, start=1):
        ext = src.suffix.lower() or ".png"
        dest_name = f"{paper_slug}_Figure_{idx}{ext}"
        dest = final_dir / dest_name
        shutil.copy2(src, dest)
        saved.append(
            {
                "paper_title": paper_title,
                "paper_slug": paper_slug,
                "figure_number": str(idx),
                "caption": "",
                "saved_path": str(dest),
                "source_image": str(src),
            }
        )
    return saved


def _conda_env_dirs() -> List[Path]:
    """收集可能存放 conda env 的根目录。"""
    roots: List[Path] = []
    for key in ("CONDA_PREFIX", "MAMBA_ROOT_PREFIX"):
        val = os.environ.get(key, "").strip()
        if val:
            p = Path(val)
            roots.append(p.parent if p.name in ("mineru_env", MINERU_CONDA_ENV) else p)
    exe = shutil.which("conda") or os.environ.get("CONDA_EXE", "")
    if exe:
        roots.append(Path(exe).resolve().parent.parent)
    home = Path.home()
    for name in ("miniforge3", "miniconda3", "anaconda3", "mambaforge"):
        roots.append(home / name)
    seen: set = set()
    out: List[Path] = []
    for r in roots:
        try:
            key = str(r.resolve()).lower()
        except OSError:
            continue
        if key not in seen and r.is_dir():
            seen.add(key)
            out.append(r)
    return out


def resolve_mineru_runtime() -> Tuple[Optional[Path], Optional[Path], str]:
    """
    解析 MinerU 运行时可执行文件。
    优先使用 conda 环境 mineru_env（或 MINERU_CONDA_ENV / MINERU_CLI / MINERU_PYTHON）。
    返回 (python_exe, mineru_cli, 描述标签)。
    """
    if MINERU_CLI:
        cli = Path(MINERU_CLI)
        if cli.is_file():
            py = cli.parent.parent / "python.exe"
            if not py.is_file():
                py = cli.parent.parent / "bin" / "python"
            return (py if py.is_file() else None, cli, str(cli))

    if MINERU_PYTHON:
        py = Path(MINERU_PYTHON)
        if py.is_file():
            env_root = py.parent.parent
            cli = env_root / "Scripts" / "mineru.exe"
            if not cli.is_file():
                cli = env_root / "bin" / "mineru"
            return (py, cli if cli.is_file() else None, str(py))

    env_name = MINERU_CONDA_ENV
    for root in _conda_env_dirs():
        env_dir = root / "envs" / env_name
        if not env_dir.is_dir():
            continue
        py = env_dir / "python.exe"
        if not py.is_file():
            py = env_dir / "bin" / "python"
        cli = env_dir / "Scripts" / "mineru.exe"
        if not cli.is_file():
            cli = env_dir / "bin" / "mineru"
        if cli.is_file() or py.is_file():
            return (
                py if py.is_file() else None,
                cli if cli.is_file() else None,
                str(env_dir),
            )

    # 当前解释器已在 mineru_env
    cur = Path(sys.executable)
    if env_name.replace("_", "").lower() in str(cur).lower().replace("_", ""):
        cli = cur.parent / "mineru.exe"
        if not cli.is_file():
            cli = cur.parent / "mineru"
        return (cur, cli if cli.is_file() else None, str(cur))

    cli_path = shutil.which("mineru")
    if cli_path:
        return None, Path(cli_path), cli_path

    return None, None, ""


def _mineru_available() -> Tuple[bool, str]:
    _py, cli, label = resolve_mineru_runtime()
    if cli and cli.is_file():
        return True, f"mineru-cli ({label})"
    if _py and _py.is_file():
        try:
            proc = subprocess.run(
                [str(_py), "-c", "import mineru"],
                capture_output=True,
                timeout=60,
            )
            if proc.returncode == 0:
                return True, f"mineru-python ({label})"
        except Exception:
            pass
    try:
        import magic_pdf  # noqa: F401

        return True, "magic-pdf (current env)"
    except ImportError:
        pass
    return False, "none"


def _parse_with_magic_pdf_subprocess(python_exe: Path, pdf_path: Path, work_dir: Path) -> None:
    """在指定 conda 环境的 Python 中运行 magic-pdf（若已安装）。"""
    script = r"""
import sys
from pathlib import Path
pdf_path = Path(sys.argv[1])
work_dir = Path(sys.argv[2])
work_dir.mkdir(parents=True, exist_ok=True)
from magic_pdf.pipe.UNIPipe import UNIPipe
from magic_pdf.rw.DiskReaderWriter import DiskReaderWriter
image_dir = work_dir / "images"
image_dir.mkdir(parents=True, exist_ok=True)
image_writer = DiskReaderWriter(str(image_dir))
pdf_bytes = pdf_path.read_bytes()
pipe = UNIPipe(pdf_bytes, {"_pdf_type": "", "model_list": []}, image_writer)
pipe.pipe_classify()
pipe.pipe_parse()
md = pipe.pipe_mk_markdown(image_dir.name, drop_mode="none")
(work_dir / "output.md").write_text(md or "", encoding="utf-8")
"""
    proc = subprocess.run(
        [str(python_exe), "-c", script, str(pdf_path), str(work_dir)],
        capture_output=True,
        text=True,
        timeout=3600,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()
        detail = stderr or stdout or "无输出"
        raise RuntimeError(
            f"magic-pdf 子进程失败: code={proc.returncode}; pdf={pdf_path}; work_dir={work_dir}; 输出={detail[:1200]}"
        )


def _parse_with_mineru_cli(pdf_path: Path, work_dir: Path, mineru_exe: Path) -> None:
    cmd = [
        str(mineru_exe),
        "-p",
        str(pdf_path),
        "-o",
        str(work_dir),
        "-b",
        "pipeline",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=3600,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()
        detail = stderr or stdout or "无输出"
        raise RuntimeError(
            f"mineru CLI 失败 ({mineru_exe}, code={proc.returncode}): pdf={pdf_path}; work_dir={work_dir}; 输出={detail[:1200]}"
        )


def _parse_with_conda_run(pdf_path: Path, work_dir: Path) -> None:
    conda = shutil.which("conda") or os.environ.get("CONDA_EXE", "")
    if not conda:
        raise RuntimeError("未找到 conda，无法调用 mineru_env")
    cmd = [
        conda,
        "run",
        "-n",
        MINERU_CONDA_ENV,
        "--no-capture-output",
        "mineru",
        "-p",
        str(pdf_path),
        "-o",
        str(work_dir),
        "-b",
        "pipeline",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=3600,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()
        detail = stderr or stdout or "无输出"
        raise RuntimeError(
            f"conda run -n {MINERU_CONDA_ENV} mineru 失败: code={proc.returncode}; pdf={pdf_path}; work_dir={work_dir}; 输出={detail[:1200]}"
        )


def parse_pdf_with_mineru(pdf_path: Path, work_dir: Path) -> str:
    """调用 mineru_env 中的 MinerU CLI 解析 PDF，图片写入 work_dir。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    ok, backend = _mineru_available()
    if not ok:
        raise ImportError(
            f"未检测到 MinerU。请在 conda 环境「{MINERU_CONDA_ENV}」中安装 mineru，"
            f"或设置环境变量 MINERU_CLI / MINERU_PYTHON 指向该环境的可执行文件。"
        )
    py, cli, label = resolve_mineru_runtime()
    try:
        if cli and cli.is_file():
            _parse_with_mineru_cli(pdf_path, work_dir, cli)
            return backend
        if py and py.is_file():
            try:
                _parse_with_magic_pdf_subprocess(py, pdf_path, work_dir)
                return backend
            except Exception as exc:
                try:
                    _parse_with_conda_run(pdf_path, work_dir)
                    return f"conda:{MINERU_CONDA_ENV}"
                except Exception as conda_exc:
                    raise RuntimeError(
                        f"magic-pdf 与 conda 回退均失败: runtime={label}; pdf={pdf_path}; work_dir={work_dir}; magic_error={exc}; conda_error={conda_exc}"
                    ) from conda_exc
        _parse_with_conda_run(pdf_path, work_dir)
        return f"conda:{MINERU_CONDA_ENV}"
    except Exception as exc:
        raise RuntimeError(
            f"MinerU 解析失败: runtime={label}; pdf={pdf_path}; work_dir={work_dir}; error={exc}"
        ) from exc


def extract_text_from_mineru_work(work_dir: Path, max_chars: int = 120000) -> str:
    """从 MinerU 工作目录合并 Markdown 正文。"""
    parts: List[str] = []
    for md in sorted(work_dir.rglob("*.md"), key=lambda p: len(str(p))):
        try:
            parts.append(md.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    text = "\n\n".join(p for p in parts if p.strip())
    if len(text) > max_chars:
        return text[:max_chars] + "\n\n[... 文本已截断 ...]"
    return text


def extract_figures_from_pdf(
    pdf_path: Path,
    paper_title: str,
    output_dir: Path,
) -> Tuple[List[Dict[str, Any]], str]:
    """单篇 PDF：MinerU 解析 + 按论文名与图编号落盘 + 保存正文 Markdown。"""
    slug = sanitize_paper_slug(paper_title)
    work_dir = output_dir / "_mineru_work" / slug
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    parse_pdf_with_mineru(pdf_path, work_dir)
    figures_dir = output_dir / "figures" / slug
    figures = rename_figures_with_paper_metadata(paper_title, work_dir, figures_dir)

    text = extract_text_from_mineru_work(work_dir)
    text_path = output_dir / "texts" / f"{slug}.md"
    text_path.parent.mkdir(parents=True, exist_ok=True)
    text_path.write_text(text, encoding="utf-8")
    return figures, str(text_path)


def _image_to_data_url(image_path: Path) -> str:
    ext = image_path.suffix.lower()
    mime_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
    }
    mime = mime_map.get(ext, "image/png")
    encoded = base64.standard_b64encode(image_path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _judge_single_figure_relevance(
    client: Any,
    model: str,
    query: str,
    task_context: str,
    figure: Dict[str, Any],
    *,
    max_tokens: int = FIGURE_FILTER_MAX_TOKENS,
) -> Tuple[bool, str]:
    path = Path(str(figure.get("saved_path", "")))
    if not path.is_file():
        return False, f"文件不存在: {path}"

    prompt_text = f"""你是科学论文插图相关性裁判。用户检索目标如下：
【检索词】{query}
【整体任务】{task_context or query}

【本图信息】
论文标题：{figure.get("paper_title", "")}
图注：{figure.get("caption", "") or "（无）"}
Figure 编号：{figure.get("figure_number", "")}

请观察图片内容，判断该图是否与检索词/任务**直接相关**（如：目标材料/体系结构、指定性质或指标的实验装置、测量曲线、形貌表征、与任务相关的机理示意图）。
以下情况判为不相关：作者照片、期刊或机构 logo、与任务无关的其他材料/催化/生物内容、纯参考文献页、装饰性 TOC、与用户关注性质完全无关的通用示意图。
若不确定但在同一论文语境下可能支持检索主题，判 relevant=true。

仅返回 JSON：{{"relevant": true或false, "reason": "一句话中文理由"}}"""

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": _image_to_data_url(path),
                                "detail": "low",
                            },
                        },
                    ],
                }
            ],
            temperature=0,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        raw = (response.choices[0].message.content or "").strip()
        data = json.loads(raw)
        relevant = bool(data.get("relevant", True))
        reason = str(data.get("reason", "")).strip() or ("相关" if relevant else "不相关")
        return relevant, reason
    except Exception as exc:
        raise RuntimeError(
            f"图像相关性裁判失败: model={model}; query={query}; figure={path}; error={exc}"
        ) from exc


def filter_figures_by_relevance(
    figures: List[Dict[str, Any]],
    query: str,
    task_context: str = "",
    *,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    enabled: bool = True,
    max_tokens: int = FIGURE_FILTER_MAX_TOKENS,
) -> Tuple[List[Dict[str, Any]], str]:
    """用大模型视觉能力识别图片内容，删除与检索词/任务无关的图片。"""
    if not enabled or not figures:
        return figures, ""

    api_key = (api_key or os.environ.get("OPENAI_API_KEY", "")).strip()
    if not api_key:
        return figures, "[FigureFilter] 未配置 LLM API Key，跳过图片相关性筛选。"

    model = (model or os.environ.get("FIGURE_FILTER_MODEL") or FIGURE_FILTER_MODEL).strip()
    base_url = (
        base_url
        or os.environ.get("OPENAI_BASE_URL", "")
        or "https://openrouter.ai/api/v1"
    ).strip()

    try:
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=base_url)
    except ImportError:
        return figures, "[FigureFilter] 未安装 openai 包，跳过筛选。"

    kept: List[Dict[str, Any]] = []
    log_lines = [f"[FigureFilter] 使用 {model} 识别 {len(figures)} 张图片…"]
    removed = 0

    for fig in figures:
        path = Path(str(fig.get("saved_path", "")))
        fname = path.name if path.name else "unknown"
        try:
            relevant, reason = _judge_single_figure_relevance(
                client,
                model,
                query,
                task_context,
                fig,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            kept.append(fig)
            log_lines.append(f"  ? 保留 {fname}（识别失败）: {exc}")
            continue

        if relevant:
            kept.append(fig)
            log_lines.append(f"  ✓ 保留 {fname}: {reason[:80]}")
            continue

        removed += 1
        if path.is_file():
            try:
                path.unlink()
            except OSError as exc:
                kept.append(fig)
                log_lines.append(f"  ✗ 删除失败 {fname}，已保留: {exc}")
                continue
        log_lines.append(f"  ✗ 删除 {fname}: {reason[:80]}")

    log_lines.append(f"[FigureFilter] 保留 {len(kept)} 张，删除 {removed} 张无关图片。")
    return kept, "\n".join(log_lines)


def extract_figures_for_query(
    query: str,
    output_root: Path,
    max_papers: int = 0,
    task_context: str = "",
    figure_filter: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """
    对一条检索词：OpenAlex 找 OA PDF → 逐篇尝试下载 → MinerU 抠图 + 保存正文。
    max_papers<=0 表示对 OpenAlex 返回的每一篇候选都尝试（无法下载则跳过）。
    返回 (图片记录列表, 论文记录列表, 日志文本)。
    """
    output_root = Path(output_root)
    query_dir = output_root / sanitize_paper_slug(query, max_len=60)
    query_dir.mkdir(parents=True, exist_ok=True)

    logs: List[str] = []
    all_figures: List[Dict[str, Any]] = []
    paper_records: List[Dict[str, Any]] = []

    _ok, mineru_label = _mineru_available()
    if _ok:
        logs.append(f"[MinerU] 使用运行时: {mineru_label}")
    else:
        logs.append(
            f"[MinerU] 未找到 conda 环境「{MINERU_CONDA_ENV}」中的 mineru，"
            "请确认已安装或设置 MINERU_CLI。"
        )
        return [], [], "\n".join(logs)

    try_all = max_papers <= 0
    candidate_limit = 25 if try_all else max(max_papers * 4, 8)
    try:
        papers = search_openalex_oa_papers(query, limit=candidate_limit)
    except Exception as exc:
        return [], [], f"[OpenAlex] 检索失败: {exc}"

    if not papers:
        return [], [], "[OpenAlex] 未找到带 OA PDF 链接的论文。"

    if try_all:
        logs.append(f"[OpenAlex] 共 {len(papers)} 篇候选 OA 论文，将逐篇尝试下载与解析。")
    else:
        logs.append(
            f"[OpenAlex] 候选 {len(papers)} 篇 OA 论文（目标成功处理 {max_papers} 篇）。"
        )

    processed = 0
    for paper in papers:
        if not try_all and processed >= max_papers:
            break

        title = paper["title"]
        doi = paper.get("doi", "")
        pdf_urls = paper.get("pdf_urls") or [paper["oa_url"]]
        oa_url = pdf_urls[0]
        slug = sanitize_paper_slug(title)
        pdf_path = query_dir / "pdfs" / f"{slug}.pdf"
        logs.append(f"  · 处理: {title[:80]}…")

        try:
            used_url = download_pdf(oa_url, pdf_path, fallback_urls=pdf_urls[1:])
            if used_url != oa_url:
                logs.append("    备用 PDF 链接下载成功")
        except Exception as exc:
            logs.append(f"    PDF 下载失败: {_format_download_error(exc, oa_url)}")
            continue

        processed += 1
        record: Dict[str, Any] = {
            "paper_slug": slug,
            "title": title,
            "doi": doi,
            "pdf_path": str(pdf_path),
            "text_path": "",
            "query": query,
            "query_dir": str(query_dir),
            "figure_count": 0,
            "extracted_mofs": None,
            "inserted_count": 0,
            "status": "parsed",
        }
        try:
            figs, text_path = extract_figures_from_pdf(pdf_path, title, query_dir)
            all_figures.extend(figs)
            record["text_path"] = text_path
            record["figure_count"] = len(figs)
            record["figure_paths"] = [f.get("saved_path", "") for f in figs]
            text_len = 0
            if Path(text_path).is_file():
                text_len = len(
                    Path(text_path).read_text(encoding="utf-8", errors="ignore")
                )
            logs.append(
                f"    已保存 {len(figs)} 张图片、正文 {text_len} 字"
                f" → {query_dir / 'figures' / slug}"
            )
        except Exception as exc:
            record["status"] = "parse_failed"
            record["error"] = str(exc)
            logs.append(f"    MinerU 解析失败: {exc}")

        paper_records.append(record)

    filter_cfg = figure_filter or {}
    if all_figures and filter_cfg.get("enabled", False):
        all_figures, filter_log = filter_figures_by_relevance(
            all_figures,
            query,
            task_context,
            api_key=str(filter_cfg.get("api_key", "")),
            base_url=str(filter_cfg.get("base_url", "")),
            model=str(filter_cfg.get("model", "")),
            enabled=True,
            max_tokens=int(filter_cfg.get("max_tokens", FIGURE_FILTER_MAX_TOKENS)),
        )
        if filter_log:
            logs.append(filter_log)
        _rebuild_paper_figure_counts(paper_records, all_figures)

    _save_papers_index(query_dir, query, paper_records)

    manifest_path = query_dir / "figures_manifest.json"
    manifest_path.write_text(
        json.dumps(all_figures, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    logs.append(
        f"[OpenAlex] 完成：成功解析 {sum(1 for p in paper_records if p.get('status') == 'parsed')} 篇，"
        f"共 {len(all_figures)} 张图片。"
    )
    return all_figures, paper_records, "\n".join(logs)


def _rebuild_paper_figure_counts(
    paper_records: List[Dict[str, Any]], figures: List[Dict[str, Any]]
) -> None:
    by_slug: Dict[str, int] = {}
    paths_by_slug: Dict[str, List[str]] = {}
    for fig in figures:
        slug = sanitize_paper_slug(str(fig.get("paper_title", "")))
        by_slug[slug] = by_slug.get(slug, 0) + 1
        paths_by_slug.setdefault(slug, []).append(str(fig.get("saved_path", "")))
    for rec in paper_records:
        slug = rec.get("paper_slug", "")
        rec["figure_count"] = by_slug.get(slug, 0)
        rec["figure_paths"] = paths_by_slug.get(slug, [])


def _save_papers_index(
    query_dir: Path, query: str, paper_records: List[Dict[str, Any]]
) -> None:
    index_path = query_dir / "papers_index.json"
    payload = {
        "query": query,
        "query_dir": str(query_dir),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "papers": paper_records,
    }
    index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_papers_index(query_dir: Path | str) -> Dict[str, Any]:
    path = Path(query_dir) / "papers_index.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def update_paper_in_index(query_dir: Path | str, paper_slug: str, updates: Dict[str, Any]) -> None:
    qdir = Path(query_dir)
    data = load_papers_index(qdir)
    papers = data.get("papers") or []
    for rec in papers:
        if rec.get("paper_slug") == paper_slug:
            rec.update(updates)
            break
    data["papers"] = papers
    data["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_papers_index(qdir, str(data.get("query", "")), papers)


def list_all_paper_records(figures_root: Path | str) -> List[Dict[str, Any]]:
    """扫描所有检索词目录下的论文记录，按更新时间倒序。"""
    root = Path(figures_root)
    if not root.is_dir():
        return []
    records: List[Dict[str, Any]] = []
    for index_path in root.rglob("papers_index.json"):
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        qdir = str(index_path.parent)
        query = data.get("query", "")
        for paper in data.get("papers") or []:
            if not isinstance(paper, dict):
                continue
            item = dict(paper)
            item.setdefault("query", query)
            item.setdefault("query_dir", qdir)
            try:
                item["_sort_ts"] = index_path.stat().st_mtime
            except OSError:
                item["_sort_ts"] = 0
            records.append(item)
    records.sort(key=lambda r: r.get("_sort_ts", 0), reverse=True)
    for r in records:
        r.pop("_sort_ts", None)
    return records


def _build_paper_extraction_prompt(
    query: str,
    task_context: str,
    paper: Dict[str, Any],
    text_content: str,
    figures: List[Dict[str, Any]],
) -> str:
    fig_lines = []
    for fig in figures[:20]:
        fig_lines.append(
            f"- Figure {fig.get('figure_number', '?')}: {fig.get('caption', '') or '（无图注）'}"
        )
    fig_block = "\n".join(fig_lines) if fig_lines else "（无可用插图）"
    return f"""你是极度严谨的理工科文献信息抽取专家。请结合【论文正文】与【随附插图】（见消息中的图片），提取符合用户任务的结构化记录。

【检索词】{query}
【用户整体任务与关注点】
{task_context or query}

【论文标题】{paper.get('title', '')}
【DOI】{paper.get('doi', '') or '未知'}

【插图清单】
{fig_block}

【论文正文（MinerU 解析）】
{text_content[:90000]}

任务：提取符合用户关注点的材料/体系记录；每条须含**明确数值型性质**与原文证据。
字段约定（JSON 键名必须一致）：
- mof_name, metal_node, ligand, electronic_conductivity, conductivity_value,
  test_conditions, original_sentence, doi_url

若无符合任务的数据，返回空列表。仅返回 JSON：
{{"mofs":[{{...}}]}}"""


def agent_extract_from_paper(
    paper: Dict[str, Any],
    query: str,
    task_context: str,
    *,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    max_tokens: int = 8192,
    max_images: int = 12,
) -> Tuple[List[Dict[str, Any]], str]:
    """对单篇已解析论文：视觉+正文 Agent 提取结构化信息。"""
    api_key = (api_key or os.environ.get("OPENAI_API_KEY", "")).strip()
    if not api_key:
        return [], "未配置 LLM API Key"

    model = (model or os.environ.get("FIGURE_FILTER_MODEL") or FIGURE_FILTER_MODEL).strip()
    base_url = (
        base_url
        or os.environ.get("OPENAI_BASE_URL", "")
        or "https://openrouter.ai/api/v1"
    ).strip()

    query_dir = Path(str(paper.get("query_dir", "")))
    text_path = Path(str(paper.get("text_path", "")))
    text_content = ""
    if text_path.is_file():
        text_content = text_path.read_text(encoding="utf-8", errors="ignore")

    figures: List[Dict[str, Any]] = []
    for fp in paper.get("figure_paths") or []:
        p = Path(str(fp))
        if p.is_file():
            figures.append(
                {
                    "saved_path": str(p),
                    "figure_number": "",
                    "caption": "",
                    "paper_title": paper.get("title", ""),
                }
            )

    manifest = query_dir / "figures_manifest.json"
    if manifest.is_file():
        try:
            all_figs = json.loads(manifest.read_text(encoding="utf-8"))
            slug = paper.get("paper_slug", "")
            manifest_figs = [
                fig
                for fig in all_figs
                if sanitize_paper_slug(str(fig.get("paper_title", ""))) == slug
            ]
            if manifest_figs:
                figures = manifest_figs
        except (OSError, json.JSONDecodeError):
            pass

    prompt = _build_paper_extraction_prompt(
        query, task_context, paper, text_content, figures
    )

    try:
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=base_url)
    except ImportError:
        return [], "未安装 openai 包"

    content_parts: List[Any] = [{"type": "text", "text": prompt}]
    sent = 0
    for fig in figures:
        if sent >= max_images:
            break
        path = Path(str(fig.get("saved_path", "")))
        if not path.is_file():
            continue
        content_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": _image_to_data_url(path), "detail": "low"},
            }
        )
        sent += 1

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": content_parts}],
            temperature=0.0,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        raw = (response.choices[0].message.content or "").strip()
        if not raw:
            raise ValueError("模型返回空内容")
        data = json.loads(raw)
        mofs = data.get("mofs", [])
        if not isinstance(mofs, list):
            mofs = []
        log = f"Agent 从《{paper.get('title', '')[:50]}》提取 {len(mofs)} 条记录（含 {sent} 张插图）。"
        return mofs, log
    except Exception as exc:
        return [], f"Agent 提取失败: paper={paper.get('title', '')}; query={query}; images={sent}; error={exc}"


def resolve_figure_location(fig_path: str) -> Tuple[Optional[Path], Optional[str]]:
    """从图片路径解析 (query_dir, paper_slug)。路径形如 …/query_slug/figures/paper_slug/file.ext"""
    try:
        parts = Path(fig_path).resolve().parts
        if "figures" not in parts:
            return None, None
        fi = parts.index("figures")
        if fi + 1 >= len(parts):
            return None, None
        query_dir = Path(*parts[:fi])
        paper_slug = parts[fi + 1]
        return query_dir, paper_slug
    except (ValueError, OSError):
        return None, None


def get_query_for_figure_path(fig_path: str) -> str:
    qdir, _ = resolve_figure_location(fig_path)
    if not qdir:
        return ""
    return str(load_papers_index(qdir).get("query", "") or "")


def delete_single_figure_and_update_index(fig_path: str) -> None:
    """删除单张图片并更新 manifest / papers_index。"""
    path = Path(fig_path)
    if path.is_file():
        path.unlink()

    qdir, paper_slug = resolve_figure_location(fig_path)
    if not qdir or not paper_slug:
        return

    manifest_path = qdir / "figures_manifest.json"
    if manifest_path.is_file():
        try:
            items = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                norm_target = os.path.normcase(os.path.abspath(str(path)))
                kept = [
                    x
                    for x in items
                    if os.path.normcase(os.path.abspath(str(x.get("saved_path", "")))) != norm_target
                ]
                manifest_path.write_text(
                    json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except (OSError, json.JSONDecodeError):
            pass

    data = load_papers_index(qdir)
    for rec in data.get("papers") or []:
        if rec.get("paper_slug") != paper_slug:
            continue
        paths = [p for p in (rec.get("figure_paths") or []) if p != str(fig_path)]
        rec["figure_paths"] = paths
        rec["figure_count"] = len(paths)
        break
    if data.get("papers"):
        _save_papers_index(qdir, str(data.get("query", "")), data["papers"])


def _build_figure_batch_prompt(
    figures: List[Dict[str, Any]],
    query: str,
    task_context: str,
) -> str:
    lines = []
    for i, fig in enumerate(figures, start=1):
        lines.append(
            f"图片{i}: 《{fig.get('paper_title', '')}》 Figure {fig.get('figure_number', '?')} "
            f"— {fig.get('caption', '') or '（无图注）'}"
        )
    fig_block = "\n".join(lines)
    return f"""你是极度严谨的理工科文献信息抽取专家。用户会按顺序提供 {len(figures)} 张论文插图（见消息中的图片）。
请**逐张**识别插图内容，提取与用户检索目标一致的结构化材料/性质记录。

【检索词 / 关键词】{query}
【用户整体任务与关注点】
{task_context or query}

【本批图片清单】
{fig_block}

要求：
1. 每张图单独判断；仅当图中出现与用户检索关键词/任务相关的**明确数值或可读性质**时才输出记录。
2. JSON 字段（键名必须一致，便于入库）：mof_name, metal_node, ligand, electronic_conductivity, conductivity_value, test_conditions, original_sentence, doi_url
3. original_sentence 写图中可见文字/图注/轴标签的关键证据；doi_url 无则留空。
4. conductivity_value 为浮点数，无法换算则填 0。

仅返回 JSON：
{{"results": [
  {{"figure_index": 1, "mofs": [{{...}}]}},
  ...
]}}
figure_index 从 1 开始，与「图片N」对应；某图无符合数据则 mofs 为 []。"""


def agent_extract_from_figures_batch(
    figures: List[Dict[str, Any]],
    query: str,
    task_context: str,
    *,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    max_tokens: int = 8192,
    batch_size: int = FIGURE_BATCH_SIZE,
) -> Tuple[List[Dict[str, Any]], str]:
    """对本批最多 batch_size 张插图做视觉 Agent 提取，返回带溯源字段的 mof 列表。"""
    batch = [f for f in figures if Path(str(f.get("saved_path", ""))).is_file()][:batch_size]
    if not batch:
        return [], "本批无有效图片文件"

    api_key = (api_key or os.environ.get("OPENAI_API_KEY", "")).strip()
    if not api_key:
        return [], "未配置 LLM API Key"

    model = (model or os.environ.get("FIGURE_FILTER_MODEL") or FIGURE_FILTER_MODEL).strip()
    base_url = (
        base_url
        or os.environ.get("OPENAI_BASE_URL", "")
        or "https://openrouter.ai/api/v1"
    ).strip()

    try:
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=base_url)
    except ImportError:
        return [], "未安装 openai 包"

    search_query = query or task_context or "请根据图片内容提取相关论文信息"
    prompt = _build_figure_batch_prompt(batch, search_query, task_context)
    content_parts: List[Any] = [{"type": "text", "text": prompt}]
    for fig in batch:
        path = Path(str(fig.get("saved_path", "")))
        content_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": _image_to_data_url(path), "detail": "high"},
            }
        )

    request_debug = (
        f"model={model}; base_url={base_url}; batch={len(batch)}; "
        f"prompt_chars={len(prompt)}; content_parts={len(content_parts)}; query={search_query}"
    )

    def _normalize_json_text(text: str) -> str:
        txt = (text or "").strip()
        if not txt:
            return txt
        if txt.startswith("```"):
            txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
            txt = re.sub(r"\s*```$", "", txt)
        start = txt.find("{")
        end = txt.rfind("}")
        if start != -1 and end != -1 and end > start:
            txt = txt[start : end + 1]
        return txt.strip()

    def _call_llm_without_json_mode() -> Tuple[str, List[Dict[str, Any]]]:
        fallback_prompt = (
            prompt
            + "\n\n请只输出 JSON，不要使用代码块，不要附加解释。"
        )
        fallback_parts: List[Any] = [{"type": "text", "text": fallback_prompt}]
        fallback_parts.extend(content_parts[1:])
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": fallback_parts}],
            temperature=0.0,
            max_tokens=max_tokens,
        )
        raw_local = (response.choices[0].message.content or "").strip()
        if not raw_local:
            raise ValueError("降级模式仍然返回空内容")
        normalized = _normalize_json_text(raw_local)
        data_local = json.loads(normalized)
        flat_local: List[Dict[str, Any]] = []
        for block in data_local.get("results") or []:
            if not isinstance(block, dict):
                continue
            idx = int(block.get("figure_index", 1)) - 1
            if idx < 0 or idx >= len(batch):
                continue
            fig = batch[idx]
            src_q = fig.get("query") or get_query_for_figure_path(str(fig.get("saved_path", "")))
            for m in block.get("mofs") or []:
                if not isinstance(m, dict):
                    continue
                item = dict(m)
                item["_source_figure_path"] = fig.get("saved_path", "")
                item["_source_paper_title"] = fig.get("paper_title", "")
                item["_source_figure_number"] = fig.get("figure_number", "")
                item["_source_query"] = src_q or search_query
                if not item.get("doi_url") and fig.get("paper_title"):
                    qdir, slug = resolve_figure_location(str(fig.get("saved_path", "")))
                    if qdir:
                        for rec in load_papers_index(qdir).get("papers") or []:
                            if rec.get("paper_slug") == slug and rec.get("doi"):
                                item["doi_url"] = f"https://doi.org/{rec['doi']}"
                                break
                flat_local.append(item)
        return raw_local, flat_local

    def _call_llm() -> Tuple[str, List[Dict[str, Any]]]:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": content_parts}],
            temperature=0.0,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        raw_local = (response.choices[0].message.content or "").strip()
        if not raw_local:
            raise ValueError("模型返回空内容")
        normalized = _normalize_json_text(raw_local)
        data_local = json.loads(normalized)
        flat_local: List[Dict[str, Any]] = []
        for block in data_local.get("results") or []:
            if not isinstance(block, dict):
                continue
            idx = int(block.get("figure_index", 1)) - 1
            if idx < 0 or idx >= len(batch):
                continue
            fig = batch[idx]
            src_q = fig.get("query") or get_query_for_figure_path(str(fig.get("saved_path", "")))
            for m in block.get("mofs") or []:
                if not isinstance(m, dict):
                    continue
                item = dict(m)
                item["_source_figure_path"] = fig.get("saved_path", "")
                item["_source_paper_title"] = fig.get("paper_title", "")
                item["_source_figure_number"] = fig.get("figure_number", "")
                item["_source_query"] = src_q or search_query
                if not item.get("doi_url") and fig.get("paper_title"):
                    qdir, slug = resolve_figure_location(str(fig.get("saved_path", "")))
                    if qdir:
                        for rec in load_papers_index(qdir).get("papers") or []:
                            if rec.get("paper_slug") == slug and rec.get("doi"):
                                item["doi_url"] = f"https://doi.org/{rec['doi']}"
                                break
                flat_local.append(item)
        return raw_local, flat_local

    raw = ""
    try:
        raw, flat = _call_llm()
        log = f"本批 {len(batch)} 张图片 → 提取 {len(flat)} 条可入库记录"
        return flat, log
    except Exception as first_exc:
        first_preview = (raw or "")[:500]
        try:
            raw, flat = _call_llm_without_json_mode()
            log = f"本批 {len(batch)} 张图片 → 提取 {len(flat)} 条可入库记录（首轮失败后降级重试成功）"
            return flat, log
        except Exception as second_exc:
            retry_preview = (raw or "")[:500]
            return [], (
                f"Agent 批量提取失败: {request_debug}; first_error={first_exc}; retry_error={second_exc}; "
                f"first_raw_preview={first_preview!r}; retry_raw_preview={retry_preview!r}"
            )


def finalize_imported_figures(mofs: List[Dict[str, Any]], delete_files: bool = True) -> str:
    """入库后删除来源图片；若论文已无插图则清理整篇论文目录。"""
    if not delete_files:
        return ""
    papers_checked: set = set()
    for m in mofs:
        fp = str(m.get("_source_figure_path", ""))
        if not fp:
            continue
        delete_single_figure_and_update_index(fp)
        qdir, slug = resolve_figure_location(fp)
        if qdir and slug:
            papers_checked.add((str(qdir), slug))

    cleanup_msgs: List[str] = []
    for qdir_s, slug in papers_checked:
        qdir = Path(qdir_s)
        fig_dir = qdir / "figures" / slug
        remaining = (
            list(fig_dir.glob("*")) if fig_dir.is_dir() else []
        )
        if not remaining:
            cleanup_msgs.append(cleanup_paper_artifacts(qdir, slug))
    return " ".join(cleanup_msgs) if cleanup_msgs else "已删除本批来源图片"


def cleanup_paper_artifacts(query_dir: Path | str, paper_slug: str) -> str:
    """删除单篇论文的 PDF、插图、MinerU 工作目录及相关条目。"""
    qdir = Path(query_dir)
    slug = sanitize_paper_slug(paper_slug)
    removed: List[str] = []

    pdf_path = qdir / "pdfs" / f"{slug}.pdf"
    if pdf_path.is_file():
        pdf_path.unlink()
        removed.append("PDF")

    fig_dir = qdir / "figures" / slug
    if fig_dir.is_dir():
        shutil.rmtree(fig_dir, ignore_errors=True)
        removed.append("插图")

    work_dir = qdir / "_mineru_work" / slug
    if work_dir.is_dir():
        shutil.rmtree(work_dir, ignore_errors=True)
        removed.append("MinerU 缓存")

    text_path = qdir / "texts" / f"{slug}.md"
    if text_path.is_file():
        text_path.unlink()
        removed.append("正文")

    manifest_path = qdir / "figures_manifest.json"
    if manifest_path.is_file():
        try:
            items = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                kept = [
                    x
                    for x in items
                    if sanitize_paper_slug(str(x.get("paper_title", ""))) != slug
                ]
                manifest_path.write_text(
                    json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except (OSError, json.JSONDecodeError):
            pass

    data = load_papers_index(qdir)
    papers = [
        p for p in (data.get("papers") or []) if p.get("paper_slug") != slug
    ]
    if papers:
        _save_papers_index(qdir, str(data.get("query", "")), papers)
    elif (qdir / "papers_index.json").is_file():
        (qdir / "papers_index.json").unlink()

    if not removed:
        return "未找到可清理的文件"
    return "已删除：" + "、".join(removed)


def get_default_figures_root(base_dir: Optional[Path] = None) -> Path:
    root = base_dir or Path(__file__).resolve().parent
    out = root / "paper_figures"
    out.mkdir(parents=True, exist_ok=True)
    return out


def list_saved_figure_entries(
    figures_root: Path | str,
    *,
    limit: int = 10,
) -> Tuple[List[Dict[str, Any]], int]:
    """扫描已保存的论文图片，按修改时间倒序，返回 (前 limit 条, 总数)。"""
    root = Path(figures_root)
    if not root.is_dir():
        return [], 0

    meta_by_path: Dict[str, Dict[str, Any]] = {}
    for manifest in root.rglob("figures_manifest.json"):
        try:
            items = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            sp = item.get("saved_path")
            if sp:
                meta_by_path[os.path.normcase(os.path.abspath(str(sp)))] = item

    all_files = [
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    ]
    all_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    total = len(all_files)

    entries: List[Dict[str, Any]] = []
    slice_files = all_files if limit <= 0 else all_files[:limit]
    for p in slice_files:
        key = os.path.normcase(os.path.abspath(str(p)))
        meta = meta_by_path.get(key, {})
        fname = p.name
        fig_num = meta.get("figure_number", "")
        paper = meta.get("paper_title", "")
        display_name = fname
        if paper and fig_num:
            display_name = f"{fname}  ·  {paper[:48]} (Figure {fig_num})"
        qdir, paper_slug = resolve_figure_location(str(p))
        query = ""
        if qdir:
            query = str(load_papers_index(qdir).get("query", "") or "")
        entries.append(
            {
                "saved_path": str(p),
                "filename": fname,
                "display_name": display_name,
                "paper_title": paper,
                "paper_slug": paper_slug or "",
                "figure_number": fig_num,
                "caption": meta.get("caption", ""),
                "query": query,
                "query_dir": str(qdir) if qdir else "",
            }
        )
    return entries, total


def open_folder_in_file_manager(folder_path: str) -> str:
    """在系统文件管理器中打开文件夹。返回提示信息。"""
    import platform
    import subprocess

    path = os.path.abspath(folder_path)
    os.makedirs(path, exist_ok=True)
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(path)  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return path
    except Exception as exc:
        raise RuntimeError(f"无法打开文件夹: {path} ({exc})") from exc
