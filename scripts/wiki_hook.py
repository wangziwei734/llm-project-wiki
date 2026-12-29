#!/usr/bin/env python3
"""Unified ultra-lightweight lifecycle hook for llm-project-wiki (v3.2).

Supports Antigravity, Codex, and Claude Code with fail-open, <30ms fast paths:
  - SessionStart: Injects a single-line (~65 tokens) radar hint ONLY when cwd
    belongs to a project with wiki/hot.md (or ~/.wiki-hub), including pending
    distill count and pending consolidation proposal count. Never auto-inits.
  - PostToolUse: Silently refreshes the derived SQLite FTS5 (+ incremental offline
    semantic chunks if enabled) in background (debounced) when a wiki Markdown
    file is edited. 0 token output.
  - Stop: Silently logs a lightweight pending-distill marker to
    ~/.wiki-hub/.cache/pending_distill.jsonl and triggers a debounced background
    draft consolidation proposal when project files changed without touching wiki/.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

HELPER_PATH = Path.home() / ".agents/skills/llm-project-wiki/scripts/wiki_helper.py"
HUB_CACHE_DIR = Path.home() / ".wiki-hub/.cache"
PENDING_FILE = HUB_CACHE_DIR / "pending_distill.jsonl"
PROPOSALS_DIR = HUB_CACHE_DIR / "proposals"
INDEX_STAMP_FILE = HUB_CACHE_DIR / ".last_hook_index_ts"
CONSOLIDATE_STAMP_FILE = HUB_CACHE_DIR / ".last_hook_consolidate_ts"
INDEX_DEBOUNCE_SEC = 2.0
CONSOLIDATE_DEBOUNCE_SEC = 30.0

TRACKED_EXTS = {".py", ".tex", ".md", ".yaml", ".yml", ".json", ".docx", ".pptx", ".sh", ".ts", ".js"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "runs", "weights", "datasets", ".cache", ".wiki_cache", "wiki", ".ai_wiki", "raw"}


def _read_payload() -> Dict[str, Any]:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _extract_cwd(payload: Dict[str, Any]) -> Optional[Path]:
    candidates: List[str] = []
    for k in ("cwd", "workspaceDir", "workspace_dir", "workingDirectory", "projectDir"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            candidates.append(v.strip())
    for k in ("workspaceRoots", "workspace_roots", "workspace_uris"):
        v = payload.get(k)
        if isinstance(v, list) and v and isinstance(v[0], str):
            candidates.append(v[0].strip())
    for env_k in ("ANTIGRAVITY_WORKSPACE_DIR", "PWD"):
        ev = os.environ.get(env_k, "").strip()
        if ev:
            candidates.append(ev)
    try:
        candidates.append(os.getcwd())
    except OSError:
        pass

    for raw in candidates:
        p_str = raw
        if p_str.startswith("file://"):
            p_str = urllib.parse.unquote(urllib.parse.urlparse(p_str).path)
        p = Path(p_str).expanduser()
        if p.is_dir():
            return p.resolve()
    return None


def _find_wiki_context(cwd: Path) -> Optional[Dict[str, Any]]:
    """Walk upward from cwd to see if a project wiki or ~/.wiki-hub exists."""
    hub_root = (Path.home() / ".wiki-hub").resolve()
    cur = cwd
    for _ in range(8):
        if cur == hub_root:
            hot = cur / "01_brain" / "hot.md"
            return {"project": "wiki-hub", "root": cur, "wiki_dir": cur / "01_brain", "hot": hot, "is_hub": True}
        if (cur / ".wiki.json").is_file():
            try:
                cfg = json.loads((cur / ".wiki.json").read_text(encoding="utf-8"))
                wdir = (cur / str(cfg.get("wiki_dir", "wiki"))).resolve()
                hot = wdir / "hot.md"
                if wdir.is_dir():
                    return {"project": cur.name, "root": cur, "wiki_dir": wdir, "hot": hot, "is_hub": bool(cfg.get("hub_mode", False))}
            except Exception:
                pass
        for rel in ("wiki", ".ai_wiki/wiki"):
            wdir = cur / rel
            if (wdir / "hot.md").is_file() or (wdir / "index.md").is_file():
                return {"project": cur.name, "root": cur, "wiki_dir": wdir, "hot": wdir / "hot.md", "is_hub": False}
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _count_pending_for_project(project_root: Path) -> int:
    if not PENDING_FILE.is_file():
        return 0
    target = str(project_root.resolve())
    cnt = 0
    try:
        for line in PENDING_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                if rec.get("root") == target:
                    cnt += 1
            except Exception:
                continue
    except OSError:
        return 0
    return cnt


def _prune_pending_for_project(project_root: Path) -> None:
    if not PENDING_FILE.is_file():
        return
    target = str(project_root.resolve())
    try:
        kept = []
        for line in PENDING_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                if rec.get("root") != target:
                    kept.append(line)
            except Exception:
                continue
        PENDING_FILE.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    except OSError:
        pass


def _append_pending(record: Dict[str, Any]) -> None:
    HUB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    lines: List[str] = []
    if PENDING_FILE.is_file():
        try:
            for line in PENDING_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line.strip():
                    continue
                try:
                    old = json.loads(line)
                    # Deduplicate by (root, session_id)
                    if old.get("root") == record.get("root") and old.get("session_id") == record.get("session_id"):
                        continue
                    lines.append(line)
                except Exception:
                    continue
        except OSError:
            pass
    lines.append(json.dumps(record, ensure_ascii=False))
    # Keep only latest 50 markers
    PENDING_FILE.write_text("\n".join(lines[-50:]) + "\n", encoding="utf-8")


def _recent_modified_files(root: Path, since_ts: float, limit: int = 3) -> List[str]:
    """Shallowly scan up to depth 2 for recently modified project files (fast <10ms)."""
    found: List[tuple[float, str]] = []
    try:
        for entry in root.iterdir():
            name = entry.name
            if name.startswith(".") or name in SKIP_DIRS:
                continue
            if entry.is_file() and entry.suffix.lower() in TRACKED_EXTS:
                mt = entry.stat().st_mtime
                if mt >= since_ts:
                    found.append((mt, name))
            elif entry.is_dir():
                try:
                    for sub in entry.iterdir():
                        if sub.name.startswith(".") or sub.name in SKIP_DIRS:
                            continue
                        if sub.is_file() and sub.suffix.lower() in TRACKED_EXTS:
                            mt = sub.stat().st_mtime
                            if mt >= since_ts:
                                found.append((mt, f"{name}/{sub.name}"))
                except OSError:
                    continue
    except OSError:
        return []
    found.sort(reverse=True)
    return [f for _, f in found[:limit]]


def _wiki_touched_since(wiki_dir: Path, since_ts: float) -> bool:
    try:
        for p in wiki_dir.rglob("*.md"):
            if p.stat().st_mtime >= since_ts:
                return True
    except OSError:
        pass
    return False


def _count_pending_proposals(project_root: Path, is_hub: bool) -> int:
    if not PROPOSALS_DIR.is_dir():
        return 0
    target = str(project_root.resolve())
    cnt = 0
    try:
        for p in PROPOSALS_DIR.glob("*.json"):
            try:
                rec = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if not isinstance(rec, dict) or rec.get("status") != "pending":
                    continue
                if is_hub or rec.get("project_root") == target:
                    cnt += 1
            except Exception:
                continue
    except OSError:
        return 0
    return cnt


def _handle_session_start(agent: str, payload: Dict[str, Any]) -> str:
    cwd = _extract_cwd(payload)
    if cwd is None:
        return "{}\n"
    ctx = _find_wiki_context(cwd)
    if ctx is None:
        return "{}\n"

    hot_p: Path = ctx["hot"]
    hot_date = datetime.fromtimestamp(hot_p.stat().st_mtime).strftime("%Y-%m-%d") if hot_p.is_file() else "missing"
    pending = _count_pending_for_project(ctx["root"])
    proposals = _count_pending_proposals(ctx["root"], ctx["is_hub"])
    pending_note = f" | pending_distill={pending}" if pending else ""
    prop_note = f" | proposals={proposals}" if proposals else ""
    cmd_hint = "brief --hub --compact" if ctx["is_hub"] else "brief --with-hub --compact"
    prop_hint = "；待审提案用 `proposals list`" if proposals else ""
    msg = (
        f"[llm-wiki] {ctx['project']} (hot.md={hot_date}{pending_note}{prop_note}) — "
        f"需要项目背景时跑 `wiki_helper.py {cmd_hint}`；跨库检索用 `search <词> --all-projects --exclude-log --max-results 5`{prop_hint}；"
        f"收尾有可沉淀结论就跑 `consolidate --pack` 提单（别等用户提醒）；纯无关问答跳过读取。"
    )

    is_claude_protocol = (
        agent in ("codex", "claude")
        or payload.get("hook_event_name") == "SessionStart"
    )
    if is_claude_protocol:
        return json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": msg,
            }
        }, ensure_ascii=False) + "\n"

    return json.dumps({
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": msg,
                }
            }
        ]
    }, ensure_ascii=False) + "\n"


def _handle_post_tool(payload: Dict[str, Any]) -> str:
    raw_dump = json.dumps(payload, ensure_ascii=False)
    # Fast filter: only trigger when a wiki Markdown file was touched
    if ".md" not in raw_dump or ("wiki" not in raw_dump and ".wiki-hub" not in raw_dump):
        return "{}\n"

    # Debounce to avoid spawning repeatedly during burst edits
    now = time.time()
    try:
        if INDEX_STAMP_FILE.is_file():
            last_ts = float(INDEX_STAMP_FILE.read_text(encoding="utf-8").strip() or "0")
            if now - last_ts < INDEX_DEBOUNCE_SEC:
                return "{}\n"
        HUB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        INDEX_STAMP_FILE.write_text(f"{now:.3f}", encoding="utf-8")
    except OSError:
        pass

    if HELPER_PATH.is_file():
        try:
            subprocess.Popen(
                [sys.executable, str(HELPER_PATH), "index", "--all-projects"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass
    return "{}\n"


def _handle_stop(agent: str, payload: Dict[str, Any]) -> str:
    default_resp = '{"decision":"allow"}\n' if agent == "agy" else "{}\n"
    if agent == "agy" and payload.get("fullyIdle") is False:
        return default_resp

    cwd = _extract_cwd(payload)
    if cwd is None:
        return default_resp
    ctx = _find_wiki_context(cwd)
    if ctx is None or ctx["is_hub"]:
        return default_resp

    now = time.time()
    # If wiki was updated in the last 10 minutes, clear pending markers for this project
    if _wiki_touched_since(ctx["wiki_dir"], now - 600):
        _prune_pending_for_project(ctx["root"])
        return default_resp

    # Otherwise check if non-wiki project files were modified in the last 20 minutes
    changed = _recent_modified_files(ctx["root"], now - 1200, limit=3)
    if changed:
        sess_id = str(
            payload.get("conversationId")
            or payload.get("conversation_id")
            or payload.get("session_id")
            or payload.get("thread_id")
            or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
            or datetime.now().strftime("%Y%m%d%H%M")
        )[:64]
        _append_pending({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "agent": agent,
            "project": ctx["project"],
            "root": str(ctx["root"].resolve()),
            "session_id": sess_id,
            "changed_files": changed,
        })
        # Debounced background draft consolidation (safe: writes only to .cache/proposals/)
        should_spawn = True
        try:
            if CONSOLIDATE_STAMP_FILE.is_file():
                last_ts = float(CONSOLIDATE_STAMP_FILE.read_text(encoding="utf-8").strip() or "0")
                if now - last_ts < CONSOLIDATE_DEBOUNCE_SEC:
                    should_spawn = False
            if should_spawn:
                HUB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                CONSOLIDATE_STAMP_FILE.write_text(f"{now:.3f}", encoding="utf-8")
        except OSError:
            should_spawn = False

        if should_spawn and HELPER_PATH.is_file():
            try:
                subprocess.Popen(
                    [
                        sys.executable,
                        str(HELPER_PATH),
                        "--root",
                        str(ctx["root"].resolve()),
                        "consolidate",
                        "--draft",
                        "--background",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                pass
    return default_resp


def main() -> int:
    agent = sys.argv[1] if len(sys.argv) > 1 else "agy"
    event = sys.argv[2] if len(sys.argv) > 2 else "SessionStart"
    try:
        payload = _read_payload()
        if event == "SessionStart":
            out = _handle_session_start(agent, payload)
        elif event == "PostToolUse":
            out = _handle_post_tool(payload)
        elif event == "Stop":
            out = _handle_stop(agent, payload)
        else:
            out = "{}\n"
    except Exception:
        out = '{"decision":"allow"}\n' if (agent == "agy" and event == "Stop") else "{}\n"
    sys.stdout.write(out)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
