#!/usr/bin/env python3
"""Optional local offline semantic retrieval engine for llm-project-wiki (v3.2).

Design principles:
- Pure-Markdown SSOT remains untouched; all chunks, embeddings, and access stats live
  inside the rebuildable derived SQLite cache (`.cache/wiki_index.db`).
- Zero hard runtime dependencies: gracefully degrades to FTS5 lexical search when
  `fastembed` is not installed. Automatically discovers a skill-local `.venv` matching
  the current Python major.minor version so users never need to pollute global Python.
- Heading-aware chunking + L2-normalized float32 BLOB storage + RRF hybrid fusion
  (FTS5 BM25 + dense cosine) + exponential recency decay + access frequency tracking.
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

DEFAULT_EMBED_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_MIN_SEMANTIC_SIM = 0.45
DEFAULT_RECENCY_HALF_LIFE_DAYS = 60.0
DEFAULT_RRF_K = 25.0
GLOBAL_CONFIG_PATH = Path("~/.config/llm-wiki/config.json")

_VENV_BOOTSTRAPPED = False
_EMBEDDER_CACHE: Dict[str, Any] = {}
_EMBEDDER_OVERRIDE: Optional[Tuple[str, Callable[[List[str]], List[List[float]]]]] = None

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def set_embedder_override(
    fn: Optional[Callable[[List[str]], List[List[float]]]],
    model_name: str = "mock-embedder",
) -> None:
    """Test hook: inject a deterministic embedding callable without loading ONNX."""
    global _EMBEDDER_OVERRIDE
    if fn is None:
        _EMBEDDER_OVERRIDE = None
    else:
        _EMBEDDER_OVERRIDE = (model_name, fn)


def reset_embedder_cache() -> None:
    global _EMBEDDER_OVERRIDE
    _EMBEDDER_OVERRIDE = None
    _EMBEDDER_CACHE.clear()


def _bootstrap_local_venv() -> None:
    """Attach skill-local `.venv` site-packages (same Python major.minor) if present."""
    global _VENV_BOOTSTRAPPED
    if _VENV_BOOTSTRAPPED:
        return
    _VENV_BOOTSTRAPPED = True
    skill_root = Path(__file__).resolve().parent.parent
    ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    candidates = [
        skill_root / ".venv" / "lib" / ver / "site-packages",
        skill_root / ".venv" / "Lib" / "site-packages",
        Path("~/.local/share/llm-wiki/.venv").expanduser() / "lib" / ver / "site-packages",
    ]
    for sp in candidates:
        if sp.is_dir():
            sp_str = str(sp)
            if sp_str not in sys.path:
                sys.path.append(sp_str)


def _load_global_config() -> dict:
    cfg_path = GLOBAL_CONFIG_PATH.expanduser()
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def resolve_embed_model(explicit: Optional[str] = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    if _EMBEDDER_OVERRIDE is not None:
        return _EMBEDDER_OVERRIDE[0]
    env_model = os.environ.get("LLM_WIKI_EMBED_MODEL", "").strip()
    if env_model:
        return env_model
    cfg = _load_global_config()
    cfg_model = str(cfg.get("embed_model", "") or "").strip()
    return cfg_model or DEFAULT_EMBED_MODEL


def is_semantic_available() -> bool:
    if _EMBEDDER_OVERRIDE is not None:
        return True
    _bootstrap_local_venv()
    try:
        import fastembed  # noqa: F401
        return True
    except Exception:
        return False


def _get_fastembed_model(model_name: str) -> Any:
    if model_name in _EMBEDDER_CACHE:
        return _EMBEDDER_CACHE[model_name]
    _bootstrap_local_venv()
    from fastembed import TextEmbedding

    # Support local cache first; respect HF_ENDPOINT if set by user.
    cache_dir = os.environ.get("LLM_WIKI_EMBED_CACHE", "").strip() or None
    kwargs: Dict[str, Any] = {"model_name": model_name}
    if cache_dir:
        kwargs["cache_dir"] = cache_dir
    model = TextEmbedding(**kwargs)
    _EMBEDDER_CACHE[model_name] = model
    return model


def _l2_normalize(vec: Sequence[float]) -> List[float]:
    norm_sq = sum(float(x) * float(x) for x in vec)
    if norm_sq <= 1e-12:
        return [0.0 for _ in vec]
    inv = 1.0 / math.sqrt(norm_sq)
    return [float(x) * inv for x in vec]


def embed_texts(texts: Sequence[str], model_name: Optional[str] = None) -> Tuple[str, List[List[float]]]:
    """Return (resolved_model_name, L2-normalized float vectors)."""
    resolved = resolve_embed_model(model_name)
    if not texts:
        return resolved, []
    if _EMBEDDER_OVERRIDE is not None:
        override_name, fn = _EMBEDDER_OVERRIDE
        raw_vecs = fn(list(texts))
        return override_name, [_l2_normalize(v) for v in raw_vecs]

    model = _get_fastembed_model(resolved)
    raw_vecs = [v.tolist() if hasattr(v, "tolist") else list(v) for v in model.embed(list(texts))]
    return resolved, [_l2_normalize(v) for v in raw_vecs]


def pack_vector(vec: Sequence[float]) -> bytes:
    arr = array.array("f", (float(x) for x in vec))
    if sys.byteorder != "little":
        arr.byteswap()
    return arr.tobytes()


def unpack_vector(blob: bytes) -> array.array:
    arr = array.array("f")
    arr.frombytes(blob)
    if sys.byteorder != "little":
        arr.byteswap()
    return arr


# ── Heading-Aware Markdown Chunking ───────────────────────────────────────────

def chunk_markdown(
    content: str,
    title: str,
    max_chars: int = 1100,
    overlap_chars: int = 120,
) -> List[Dict[str, Any]]:
    """Split Markdown by H1-H4 headings while preserving accurate 1-based line numbers."""
    lines = content.splitlines()
    start_idx = 0

    # Skip YAML frontmatter while keeping original line numbers intact
    if lines and lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                start_idx = idx + 1
                break

    sections: List[Tuple[str, int, List[str]]] = []
    cur_heading = title or "Document"
    cur_start = start_idx + 1
    cur_lines: List[str] = []
    in_fence = False

    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            cur_lines.append(line)
            continue
        if not in_fence:
            m = _HEADING_RE.match(line)
            if m:
                if any(s.strip() for s in cur_lines):
                    sections.append((cur_heading, cur_start, cur_lines))
                cur_heading = m.group(2).strip()
                cur_start = idx + 1
                cur_lines = [line]
                continue
        cur_lines.append(line)

    if any(s.strip() for s in cur_lines):
        sections.append((cur_heading, cur_start, cur_lines))

    if not sections and content.strip():
        sections.append((title or "Document", 1, lines))

    chunks: List[Dict[str, Any]] = []
    chunk_idx = 0
    for heading, sec_start, sec_lines in sections:
        sec_text = "\n".join(sec_lines).strip()
        if not sec_text:
            continue
        if len(sec_text) <= max_chars:
            embed_input = f"{title} | {heading}\n{sec_text}"
            ch_hash = hashlib.sha256(embed_input.encode("utf-8")).hexdigest()[:16]
            chunks.append({
                "chunk_index": chunk_idx,
                "heading": heading,
                "start_line": sec_start,
                "text": sec_text,
                "embed_input": embed_input,
                "content_hash": ch_hash,
            })
            chunk_idx += 1
            continue

        # Sliding line-aware split for long sections
        buf: List[str] = []
        buf_chars = 0
        buf_start = sec_start
        for offset, line in enumerate(sec_lines):
            line_len = len(line) + 1
            if buf and buf_chars + line_len > max_chars:
                part_text = "\n".join(buf).strip()
                if part_text:
                    embed_input = f"{title} | {heading}\n{part_text}"
                    ch_hash = hashlib.sha256(embed_input.encode("utf-8")).hexdigest()[:16]
                    chunks.append({
                        "chunk_index": chunk_idx,
                        "heading": heading,
                        "start_line": buf_start,
                        "text": part_text,
                        "embed_input": embed_input,
                        "content_hash": ch_hash,
                    })
                    chunk_idx += 1
                # Retain small trailing overlap lines
                keep: List[str] = []
                keep_chars = 0
                for prev in reversed(buf):
                    if keep_chars + len(prev) + 1 > overlap_chars and keep:
                        break
                    keep.insert(0, prev)
                    keep_chars += len(prev) + 1
                buf = keep
                buf_chars = keep_chars
                buf_start = max(sec_start, sec_start + offset - len(keep))
            buf.append(line)
            buf_chars += line_len

        tail_text = "\n".join(buf).strip()
        if tail_text:
            embed_input = f"{title} | {heading}\n{tail_text}"
            ch_hash = hashlib.sha256(embed_input.encode("utf-8")).hexdigest()[:16]
            chunks.append({
                "chunk_index": chunk_idx,
                "heading": heading,
                "start_line": buf_start,
                "text": tail_text,
                "embed_input": embed_input,
                "content_hash": ch_hash,
            })
            chunk_idx += 1

    return chunks


# ── SQLite Semantic Tables & Incremental Sync ─────────────────────────────────

def ensure_semantic_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS page_chunks (
            chunk_id TEXT PRIMARY KEY,
            page_id TEXT NOT NULL,
            scope TEXT NOT NULL,
            project_id TEXT NOT NULL,
            rel_key TEXT NOT NULL,
            kind TEXT NOT NULL,
            heading TEXT NOT NULL,
            start_line INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            text TEXT NOT NULL,
            model TEXT NOT NULL,
            dim INTEGER NOT NULL,
            embedding BLOB NOT NULL,
            mtime REAL NOT NULL,
            is_archive INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_scope ON page_chunks(scope)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_page ON page_chunks(page_id)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS page_access (
            page_id TEXT PRIMARY KEY,
            hit_count INTEGER NOT NULL DEFAULT 0,
            last_accessed REAL NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()


def sync_semantic_chunks(
    db_path: Path,
    scopes: Sequence[str],
    model_name: Optional[str] = None,
    rebuild: bool = False,
) -> Dict[str, Any]:
    """Incrementally embed changed Markdown heading chunks into `page_chunks`."""
    t0 = time.perf_counter()
    resolved_model = resolve_embed_model(model_name)
    if not is_semantic_available():
        return {
            "enabled": False,
            "reason": "fastembed not installed (install optional semantic extra or run in skill .venv)",
            "model": resolved_model,
            "embedded_chunks": 0,
            "reused_chunks": 0,
            "deleted_chunks": 0,
            "total_chunks": 0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    conn = sqlite3.connect(str(db_path))
    try:
        ensure_semantic_schema(conn)
        if rebuild and scopes:
            ph = ",".join("?" for _ in scopes)
            conn.execute(f"DELETE FROM page_chunks WHERE scope IN ({ph})", tuple(scopes))
            conn.commit()

        if not scopes:
            return {
                "enabled": True,
                "model": resolved_model,
                "embedded_chunks": 0,
                "reused_chunks": 0,
                "deleted_chunks": 0,
                "total_chunks": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        ph = ",".join("?" for _ in scopes)
        pages = conn.execute(
            f"SELECT page_id, scope, project_id, rel_key, kind, title, mtime, is_archive, content "
            f"FROM pages WHERE scope IN ({ph})",
            tuple(scopes),
        ).fetchall()

        existing: Dict[str, Tuple[str, str]] = {}
        for cid, chash, cmodel in conn.execute(
            f"SELECT chunk_id, content_hash, model FROM page_chunks WHERE scope IN ({ph})",
            tuple(scopes),
        ).fetchall():
            existing[cid] = (chash, cmodel)

        desired_ids: Set[str] = set()
        to_embed: List[Dict[str, Any]] = []
        reused = 0

        for page_id, scope, project_id, rel_key, kind, title, mtime, is_archive, content in pages:
            # Skip verbose log/archive noise for dense vectors unless needed; keep archive flagged
            if kind == "log":
                continue
            chunks = chunk_markdown(content, title)
            for ch in chunks:
                cid = f"{page_id}#c{ch['chunk_index']}"
                desired_ids.add(cid)
                prev = existing.get(cid)
                if prev and prev[0] == ch["content_hash"] and prev[1] == resolved_model:
                    reused += 1
                    continue
                to_embed.append({
                    "chunk_id": cid,
                    "page_id": page_id,
                    "scope": scope,
                    "project_id": project_id,
                    "rel_key": rel_key,
                    "kind": kind,
                    "heading": ch["heading"],
                    "start_line": ch["start_line"],
                    "content_hash": ch["content_hash"],
                    "text": ch["text"],
                    "embed_input": ch["embed_input"],
                    "mtime": mtime,
                    "is_archive": is_archive,
                })

        to_delete = [cid for cid in existing if cid not in desired_ids]
        if to_delete:
            conn.executemany("DELETE FROM page_chunks WHERE chunk_id = ?", [(cid,) for cid in to_delete])

        embedded_count = 0
        dim = 0
        if to_embed:
            batch_size = 32
            for i in range(0, len(to_embed), batch_size):
                batch = to_embed[i : i + batch_size]
                used_model, vecs = embed_texts([b["embed_input"] for b in batch], model_name=resolved_model)
                resolved_model = used_model
                rows_to_insert = []
                for item, vec in zip(batch, vecs):
                    dim = len(vec)
                    rows_to_insert.append((
                        item["chunk_id"],
                        item["page_id"],
                        item["scope"],
                        item["project_id"],
                        item["rel_key"],
                        item["kind"],
                        item["heading"],
                        item["start_line"],
                        item["content_hash"],
                        item["text"],
                        resolved_model,
                        dim,
                        pack_vector(vec),
                        item["mtime"],
                        item["is_archive"],
                    ))
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO page_chunks(
                        chunk_id, page_id, scope, project_id, rel_key, kind,
                        heading, start_line, content_hash, text, model, dim,
                        embedding, mtime, is_archive
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_to_insert,
                )
                embedded_count += len(rows_to_insert)

        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('semantic_model', ?)", (resolved_model,))
        conn.commit()
        total_chunks = conn.execute("SELECT COUNT(*) FROM page_chunks").fetchone()[0]
    finally:
        conn.close()

    return {
        "enabled": True,
        "model": resolved_model,
        "dim": dim,
        "embedded_chunks": embedded_count,
        "reused_chunks": reused,
        "deleted_chunks": len(to_delete),
        "total_chunks": total_chunks,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def has_semantic_chunks(db_path: Path, scopes: Sequence[str]) -> bool:
    if not db_path.is_file() or not scopes:
        return False
    conn = sqlite3.connect(str(db_path))
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='page_chunks'"
        ).fetchone()
        if not tbl:
            return False
        ph = ",".join("?" for _ in scopes)
        row = conn.execute(
            f"SELECT COUNT(*) FROM page_chunks WHERE scope IN ({ph})",
            tuple(scopes),
        ).fetchone()
        return bool(row and row[0] > 0)
    finally:
        conn.close()


# ── Dense Vector Query, Recency Decay, Access Stats & Hybrid RRF ──────────────

def _cosine_scores(query_vec: Sequence[float], blobs: Sequence[bytes], dim: int) -> List[float]:
    if not blobs:
        return []
    _bootstrap_local_venv()
    try:
        import numpy as np  # type: ignore

        mat = np.frombuffer(b"".join(blobs), dtype="<f4").reshape(len(blobs), dim)
        q = np.asarray(query_vec, dtype=np.float32)
        return (mat @ q).tolist()
    except Exception:
        scores: List[float] = []
        q_list = [float(x) for x in query_vec]
        for blob in blobs:
            vec = unpack_vector(blob)
            scores.append(sum(a * b for a, b in zip(q_list, vec)))
        return scores


def recency_factor(mtime: float, now_ts: Optional[float] = None, half_life_days: float = DEFAULT_RECENCY_HALF_LIFE_DAYS) -> float:
    """Gentle exponential recency multiplier in [1.0, 1.10] with configurable half-life."""
    if mtime <= 0 or half_life_days <= 0:
        return 1.0
    now = now_ts if now_ts is not None else time.time()
    age_days = max(0.0, (now - mtime) / 86400.0)
    decay = math.exp(-math.log(2.0) * age_days / half_life_days)
    return round(1.0 + 0.10 * decay, 4)


def access_factor(hit_count: int) -> float:
    if hit_count <= 0:
        return 1.0
    return round(1.0 + 0.05 * min(math.log1p(hit_count), 3.0), 4)


def _best_chunk_preview(text: str, query: str, max_chars: int = 110) -> str:
    """Pick a query-overlapping, non-heading line from a chunk for compact display."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    candidates = [
        ln for ln in lines
        if not ln.lstrip().startswith("#")
        and not re.match(r"^\|?[\s:\-|]+\|?$", ln)
    ] or lines
    if not candidates:
        return ""
    tokens = [t.lower() for t in re.split(r"[\s,，。；;:：?？!！()（）\[\]【】'\"`]+", query) if len(t) >= 2]
    best = candidates[0]
    best_score = -1
    for ln in candidates:
        low = ln.lower()
        score = sum(1 for t in tokens if t in low)
        if score > best_score:
            best_score = score
            best = ln
    if len(best) > max_chars:
        best = best[: max_chars - 3] + "..."
    return best


def query_semantic_db(
    db_path: Path,
    scopes: Sequence[str],
    query: str,
    allowed_types: Optional[Set[str]],
    exclude_log: bool,
    include_archive: bool,
    min_sim: float = DEFAULT_MIN_SEMANTIC_SIM,
    model_name: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """Run dense cosine similarity over `page_chunks` and aggregate top chunks per page."""
    if not scopes or not is_semantic_available() or not has_semantic_chunks(db_path, scopes):
        return [], ""

    conn = sqlite3.connect(str(db_path))
    try:
        ensure_semantic_schema(conn)
        stored_model_row = conn.execute("SELECT value FROM meta WHERE key='semantic_model'").fetchone()
        active_model = model_name or (stored_model_row[0] if stored_model_row else resolve_embed_model())

        where_parts = [f"scope IN ({','.join('?' for _ in scopes)})", "model = ?"]
        params: List[Any] = list(scopes) + [active_model]
        if not include_archive:
            where_parts.append("is_archive = 0")
        if exclude_log:
            where_parts.append("kind NOT IN ('log', 'archive')")
        if allowed_types:
            where_parts.append(f"kind IN ({','.join('?' for _ in allowed_types)})")
            params.extend(sorted(allowed_types))

        rows = conn.execute(
            f"SELECT page_id, scope, rel_key, kind, heading, start_line, text, dim, embedding, mtime "
            f"FROM page_chunks WHERE {' AND '.join(where_parts)}",
            params,
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return [], active_model

    used_model, q_vecs = embed_texts([query], model_name=active_model)
    if not q_vecs:
        return [], used_model
    q_vec = q_vecs[0]
    dim = rows[0][7]
    if len(q_vec) != dim:
        return [], used_model

    sims = _cosine_scores(q_vec, [r[8] for r in rows], dim)

    by_page: Dict[str, Dict[str, Any]] = {}
    for row, sim in zip(rows, sims):
        if sim < min_sim:
            continue
        page_id, scope, rel_key, kind, heading, start_line, text, _, _, mtime = row
        preview = _best_chunk_preview(text, query)
        snippet = f"[§{heading} · sim={sim:.2f}] {preview}"
        entry = by_page.get(page_id)
        if entry is None:
            by_page[page_id] = {
                "page_id": page_id,
                "scope": scope,
                "rel_key": rel_key,
                "kind": kind,
                "mtime": mtime,
                "max_sim": float(sim),
                "hits": [(float(sim), int(start_line), snippet)],
            }
        else:
            if sim > entry["max_sim"]:
                entry["max_sim"] = float(sim)
            entry["hits"].append((float(sim), int(start_line), snippet))

    ranked = sorted(by_page.values(), key=lambda x: (-x["max_sim"], x["scope"], x["rel_key"]))
    for item in ranked:
        item["hits"].sort(key=lambda h: -h[0])
        item["line_hits"] = [(ln, sn) for _, ln, sn in item["hits"]]
    return ranked, used_model


def load_page_metadata_map(db_path: Path, scopes: Sequence[str]) -> Tuple[Dict[str, float], Dict[str, int]]:
    """Return (mtime_by_page_id, hit_count_by_page_id) for recency & access weighting."""
    mtimes: Dict[str, float] = {}
    hits: Dict[str, int] = {}
    if not db_path.is_file() or not scopes:
        return mtimes, hits
    conn = sqlite3.connect(str(db_path))
    try:
        ensure_semantic_schema(conn)
        ph = ",".join("?" for _ in scopes)
        for pid, mt in conn.execute(
            f"SELECT page_id, mtime FROM pages WHERE scope IN ({ph})",
            tuple(scopes),
        ).fetchall():
            mtimes[pid] = float(mt or 0.0)
        for pid, hc in conn.execute("SELECT page_id, hit_count FROM page_access").fetchall():
            hits[pid] = int(hc or 0)
    finally:
        conn.close()
    return mtimes, hits


def record_page_access(db_path: Path, page_ids: Sequence[str]) -> None:
    """Increment lightweight access counters for returned search hits."""
    if not db_path.is_file() or not page_ids:
        return
    now_ts = time.time()
    conn = sqlite3.connect(str(db_path))
    try:
        ensure_semantic_schema(conn)
        conn.executemany(
            """
            INSERT INTO page_access(page_id, hit_count, last_accessed)
            VALUES (?, 1, ?)
            ON CONFLICT(page_id) DO UPDATE SET
                hit_count = hit_count + 1,
                last_accessed = excluded.last_accessed
            """,
            [(pid, now_ts) for pid in page_ids],
        )
        conn.commit()
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()


def fuse_hybrid_results(
    lex_results: Sequence[Tuple[float, str, str, str, List[Tuple[int, str]]]],
    sem_results: Sequence[Dict[str, Any]],
    mtimes: Dict[str, float],
    access_counts: Dict[str, int],
    kind_weights: Dict[str, float],
    now_ts: Optional[float] = None,
    rrf_k: float = DEFAULT_RRF_K,
) -> Tuple[List[Tuple[float, str, str, str, List[Tuple[int, str]]]], Dict[str, Dict[str, Any]]]:
    """Combine FTS5 lexical results + dense semantic results via weighted RRF + recency decay."""
    lex_sorted = sorted(lex_results, key=lambda r: (-r[0], r[1], r[2]))
    lex_rank: Dict[str, int] = {}
    lex_map: Dict[str, Tuple[float, str, str, str, List[Tuple[int, str]]]] = {}
    for rank, item in enumerate(lex_sorted, 1):
        pid = f"{item[1]}::{item[2]}"
        lex_rank[pid] = rank
        lex_map[pid] = item

    sem_rank: Dict[str, int] = {}
    sem_map: Dict[str, Dict[str, Any]] = {}
    for rank, item in enumerate(sem_results, 1):
        pid = item["page_id"]
        sem_rank[pid] = rank
        sem_map[pid] = item

    all_pids = set(lex_map.keys()) | set(sem_map.keys())
    fused: List[Tuple[float, str, str, str, List[Tuple[int, str]]]] = []
    meta_out: Dict[str, Dict[str, Any]] = {}

    for pid in all_pids:
        l_item = lex_map.get(pid)
        s_item = sem_map.get(pid)

        if l_item is not None:
            _, scope, rel_key, kind, lex_hits = l_item
        else:
            assert s_item is not None
            scope = s_item["scope"]
            rel_key = s_item["rel_key"]
            kind = s_item["kind"]
            lex_hits = []

        r_lex = lex_rank.get(pid)
        r_sem = sem_rank.get(pid)

        # RRF fusion: k=25 gives sharper Top-K separation on personal/project wikis
        rrf_lex = (1.0 / (rrf_k + r_lex)) if r_lex is not None else 0.0
        rrf_sem = (1.15 / (rrf_k + r_sem)) if r_sem is not None else 0.0
        raw_rrf = (rrf_lex + rrf_sem) * 1000.0

        # Strong cosine margin bonus so high-precision semantic hits beat weak matches
        sim_val = s_item["max_sim"] if s_item is not None else 0.0
        sim_bonus = max(0.0, sim_val - 0.35) * 45.0 if s_item is not None else 0.0

        # Mild tie-breaking multipliers (never let hot.md override high-relevance topic/playbook hits)
        k_mult = 1.0 + (kind_weights.get(kind, 12.0) - 12.0) * 0.008
        mt = mtimes.get(pid, s_item["mtime"] if s_item else 0.0)
        rec_mult = recency_factor(mt, now_ts=now_ts)
        acc_mult = access_factor(access_counts.get(pid, 0))

        final_score = round((raw_rrf + sim_bonus) * k_mult * rec_mult * acc_mult, 2)

        merged_hits: List[Tuple[int, str]] = []
        seen_lines: Set[int] = set()
        # Lexical hits already carry matched lines; only pure-semantic pages get one preview.
        for ln, sn in lex_hits:
            merged_hits.append((ln, sn))
            seen_lines.add(ln)
        if s_item is not None and not lex_hits:
            for ln, sn in s_item["line_hits"][:1]:
                if ln not in seen_lines:
                    merged_hits.append((ln, sn))
                    seen_lines.add(ln)

        fused.append((final_score, scope, rel_key, kind, merged_hits))
        meta_out[pid] = {
            "fts_rank": r_lex,
            "sem_rank": r_sem,
            "sem_sim": round(sim_val, 4) if s_item is not None else None,
            "recency_factor": rec_mult,
            "access_factor": acc_mult,
            "rrf_score": round(raw_rrf, 2),
        }

    fused.sort(key=lambda r: (-r[0], r[1], r[2]))
    return fused, meta_out
