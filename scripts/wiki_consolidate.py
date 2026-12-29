#!/usr/bin/env python3
"""Safe Background Consolidation & Proposal Queue for llm-project-wiki (v3.2).

Implements the Extract -> Conflict Check -> Proposal -> Human/Agent Apply pipeline:
- Never mutates evergreen Markdown SSOT silently in the background.
- Aggregates pending signals (Stop-hook `pending_distill.jsonl`, newer cross-agent
  sessions, and optional git diff stats) into compact consolidation packets or
  structured proposals stored in `.cache/proposals/`.
- Validates every `ADD / UPDATE / CONFLICT / SKIP` item against live target files:
  verifies `old_text` exact presence, detects numeric/clause conflicts, and checks
  `hot.md` line/char budget before application.
- Optional `--llm` mode calls a user-configured OpenAI-compatible local/HTTP model
  using stdlib `urllib.request` (zero hard dependencies).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

VALID_ACTIONS = {"ADD", "UPDATE", "CONFLICT", "SKIP"}
VALID_STATUSES = {"pending", "applied", "rejected"}
GLOBAL_CONFIG_PATH = Path("~/.config/llm-wiki/config.json")

_METRIC_KV_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9_@.-]{1,24})\s*[:=]\s*([0-9]+(?:\.[0-9]+)?%?)\b"
)
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


def resolve_proposals_dir(cache_base: Path) -> Path:
    pdir = cache_base / "proposals"
    pdir.mkdir(parents=True, exist_ok=True)
    return pdir


def resolve_pending_distill_path(hub_root: Optional[Path]) -> Path:
    base = hub_root if hub_root else (Path.home() / ".wiki-hub")
    return base / ".cache" / "pending_distill.jsonl"


def load_pending_distill(pending_file: Path, project_root: Optional[Path] = None) -> List[Dict[str, Any]]:
    if not pending_file.is_file():
        return []
    target_str = str(project_root.resolve()) if project_root else None
    out: List[Dict[str, Any]] = []
    try:
        for line in pending_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            if target_str and rec.get("root") != target_str:
                continue
            out.append(rec)
    except OSError:
        return []
    return out


def clear_pending_distill(pending_file: Path, project_root: Path) -> int:
    if not pending_file.is_file():
        return 0
    target_str = str(project_root.resolve())
    kept: List[str] = []
    removed = 0
    try:
        for line in pending_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict) and rec.get("root") == target_str:
                    removed += 1
                    continue
            except json.JSONDecodeError:
                pass
            kept.append(line)
        pending_file.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    except OSError:
        return 0
    return removed


def collect_git_diff_summary(project_root: Path, max_lines: int = 20) -> List[str]:
    """Quick (<1s) read-only git status & diff stat summary if inside a git repo."""
    if not (project_root / ".git").exists():
        return []
    try:
        res = subprocess.run(
            ["git", "-C", str(project_root), "status", "--short"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode != 0:
            return []
        lines = [ln.rstrip() for ln in res.stdout.splitlines() if ln.strip()]
        return lines[:max_lines]
    except Exception:
        return []


def extract_page_outline(content: str, max_headings: int = 12) -> List[str]:
    headings: List[str] = []
    for line in content.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            headings.append(f"{m.group(1)} {m.group(2).strip()}")
            if len(headings) >= max_headings:
                break
    return headings


def detect_metric_conflicts(existing_text: str, candidate_text: str) -> List[str]:
    """Detect numeric metric value contradictions (e.g. mAP=0.72 vs mAP=0.75)."""
    existing_kv: Dict[str, Set[str]] = {}
    for k, v in _METRIC_KV_RE.findall(existing_text):
        existing_kv.setdefault(k.lower(), set()).add(v)

    conflicts: List[str] = []
    for k, v in _METRIC_KV_RE.findall(candidate_text):
        prev_vals = existing_kv.get(k.lower())
        if prev_vals and v not in prev_vals:
            conflicts.append(f"{k}: existing={sorted(prev_vals)} vs proposed={v}")
    return conflicts


def _resolve_target_file(
    item: Dict[str, Any],
    scope_to_wiki_dir: Dict[str, Path],
    default_scope: str,
) -> Optional[Path]:
    scope = str(item.get("target_scope") or default_scope).strip()
    proj = str(item.get("target_project") or "").strip()
    page = str(item.get("target_page") or "").strip()
    if not page:
        return None
    if page.endswith(".md"):
        page = page[:-3]

    wdir: Optional[Path] = None
    if scope == "hub":
        wdir = scope_to_wiki_dir.get("hub")
    elif proj and f"proj:{proj}" in scope_to_wiki_dir:
        wdir = scope_to_wiki_dir[f"proj:{proj}"]
    elif scope in scope_to_wiki_dir:
        wdir = scope_to_wiki_dir[scope]
    else:
        wdir = scope_to_wiki_dir.get(default_scope)

    if wdir is None:
        return None
    return (wdir / f"{page}.md").resolve()


def validate_proposal_items(
    items: Sequence[Dict[str, Any]],
    scope_to_wiki_dir: Dict[str, Path],
    default_scope: str,
    max_hot_lines: int = 150,
    max_hot_chars: int = 4500,
) -> List[Dict[str, Any]]:
    """Normalize and validate proposal items against live target Markdown files."""
    validated: List[Dict[str, Any]] = []
    for idx, raw in enumerate(items, 1):
        action = str(raw.get("action", "ADD")).upper().strip()
        if action not in VALID_ACTIONS:
            action = "ADD"
        item_id = str(raw.get("item_id") or f"item-{idx}")
        target_scope = str(raw.get("target_scope") or default_scope).strip()
        target_project = str(raw.get("target_project") or "").strip()
        target_page = str(raw.get("target_page") or "hot").strip()
        if target_page.endswith(".md"):
            target_page = target_page[:-3]
        target_section = str(raw.get("target_section") or "").strip()
        old_text = str(raw.get("old_text") or "").strip()
        new_text = str(raw.get("new_text") or "").strip()
        evidence = str(raw.get("evidence") or "").strip()
        reason = str(raw.get("reason") or "").strip()
        confidence = float(raw.get("confidence", 0.75) or 0.75)
        status = str(raw.get("status") or "pending").strip().lower()
        if status not in VALID_STATUSES:
            status = "pending"

        target_path = _resolve_target_file(
            {"target_scope": target_scope, "target_project": target_project, "target_page": target_page},
            scope_to_wiki_dir,
            default_scope,
        )
        warnings: List[str] = []
        existing_content = ""
        if target_path and target_path.is_file():
            existing_content = target_path.read_text(encoding="utf-8", errors="replace")
        else:
            warnings.append(f"Target file does not exist yet: {target_page}.md")

        # Validate UPDATE anchor and auto-escalate drifted/conflicting clauses to CONFLICT
        if action == "UPDATE":
            if not old_text:
                action = "CONFLICT"
                warnings.append("UPDATE missing `old_text`; escalated to CONFLICT for safe review.")
            elif existing_content and old_text not in existing_content:
                action = "CONFLICT"
                warnings.append("`old_text` not found in live target file (file drifted); escalated to CONFLICT.")

        # Detect metric contradictions on ADD
        if action == "ADD" and existing_content and new_text:
            m_conflicts = detect_metric_conflicts(existing_content, new_text)
            if m_conflicts:
                action = "CONFLICT"
                warnings.append("Metric contradiction detected: " + "; ".join(m_conflicts))

        # Budget guard for hot.md
        if target_page == "hot" and existing_content and new_text and action in ("ADD", "UPDATE"):
            projected = existing_content
            if action == "UPDATE" and old_text and old_text in projected:
                projected = projected.replace(old_text, new_text, 1)
            else:
                projected = projected + "\n" + new_text
            proj_lines = len(projected.splitlines())
            proj_chars = len(projected)
            if max_hot_lines > 0 and proj_lines > max_hot_lines:
                warnings.append(f"hot.md projected lines={proj_lines} exceeds limit ({max_hot_lines})")
            if max_hot_chars > 0 and proj_chars > max_hot_chars:
                warnings.append(f"hot.md projected chars={proj_chars} exceeds limit ({max_hot_chars})")

        validated.append({
            "item_id": item_id,
            "action": action,
            "target_scope": target_scope,
            "target_project": target_project,
            "target_page": target_page,
            "target_path": str(target_path) if target_path else "",
            "target_section": target_section,
            "old_text": old_text,
            "new_text": new_text,
            "evidence": evidence,
            "reason": reason,
            "confidence": round(max(0.0, min(1.0, confidence)), 2),
            "warnings": warnings,
            "status": status,
        })
    return validated


def render_proposal_markdown(proposal: Dict[str, Any]) -> str:
    """Render human-auditable Markdown preview of a consolidation proposal."""
    lines = [
        f"# Consolidation Proposal: `{proposal['proposal_id']}`",
        "",
        f"- **Created**: {proposal['created_at']}",
        f"- **Project**: `{proposal.get('project_id', 'hub')}`",
        f"- **Mode**: `{proposal.get('mode', 'draft')}`",
        f"- **Status**: `{proposal.get('status', 'pending')}`",
        f"- **Summary**: {proposal.get('summary', '')}",
        "",
    ]
    counts: Dict[str, int] = {}
    for it in proposal.get("items", []):
        counts[it["action"]] = counts.get(it["action"], 0) + 1
    lines.append(
        "**Actions**: "
        + ", ".join(f"`{k}`={v}" for k, v in sorted(counts.items()))
        if counts
        else "**Actions**: none"
    )
    lines.append("")

    for it in proposal.get("items", []):
        badge = {
            "ADD": "🟢 ADD",
            "UPDATE": "🔵 UPDATE",
            "CONFLICT": "🔴 CONFLICT",
            "SKIP": "⚪ SKIP",
        }.get(it["action"], it["action"])
        lines.append(f"## [{badge}] `{it['item_id']}` → `{it['target_page']}.md` ({it['status']})")
        if it.get("target_section"):
            lines.append(f"- **Section**: `{it['target_section']}`")
        if it.get("evidence"):
            lines.append(f"- **Evidence**: {it['evidence']}")
        if it.get("reason"):
            lines.append(f"- **Reason**: {it['reason']}")
        if it.get("warnings"):
            for w in it["warnings"]:
                lines.append(f"> [!warning] {w}")
        if it.get("old_text"):
            lines.append("\n**Old Clause**:\n```markdown\n" + it["old_text"] + "\n```")
        if it.get("new_text"):
            lines.append("\n**Proposed Clause**:\n```markdown\n" + it["new_text"] + "\n```")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def save_proposal(proposals_dir: Path, proposal: Dict[str, Any]) -> Tuple[Path, Path]:
    proposals_dir.mkdir(parents=True, exist_ok=True)
    pid = proposal["proposal_id"]
    json_path = proposals_dir / f"{pid}.json"
    md_path = proposals_dir / f"{pid}.md"
    json_path.write_text(json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_proposal_markdown(proposal), encoding="utf-8")
    return json_path, md_path


def load_proposal(proposals_dir: Path, proposal_id: str) -> Optional[Dict[str, Any]]:
    pid = proposal_id[:-5] if proposal_id.endswith(".json") else proposal_id
    p = proposals_dir / f"{pid}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def list_proposals(proposals_dir: Path, status_filter: str = "pending") -> List[Dict[str, Any]]:
    if not proposals_dir.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for p in sorted(proposals_dir.glob("*.json"), reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        st = str(data.get("status", "pending")).lower()
        if status_filter != "all" and st != status_filter:
            continue
        out.append(data)
    return out


def compute_signal_fingerprint(project_id: str, signals: Dict[str, Any]) -> str:
    payload = json.dumps(
        {
            "project_id": project_id,
            "sessions": [(s.get("agent"), s.get("session_id"), s.get("updated_str")) for s in signals.get("sessions", [])],
            "pending_files": sorted({f for r in signals.get("pending_distill", []) for f in r.get("changed_files", [])}),
            "git_status": signals.get("git_status", [])[:10],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def find_existing_by_fingerprint(proposals_dir: Path, fingerprint: str) -> Optional[Dict[str, Any]]:
    for prop in list_proposals(proposals_dir, status_filter="pending"):
        if prop.get("fingerprint") == fingerprint:
            return prop
    return None


def build_draft_items_from_signals(
    project_id: str,
    target_scope: str,
    signals: Dict[str, Any],
    hot_content: str,
) -> List[Dict[str, Any]]:
    """Build deterministic, zero-API draft consolidation items from captured signals."""
    items: List[Dict[str, Any]] = []
    sessions = signals.get("sessions", [])
    pending_recs = signals.get("pending_distill", [])
    git_lines = signals.get("git_status", [])

    if sessions:
        bullet_lines = []
        for s in sessions[:5]:
            bullet_lines.append(f"- [{s.get('agent', 'agent')} {s.get('updated_str', '')}] {s.get('title', '').strip()}")
        items.append({
            "item_id": "item-sessions",
            "action": "ADD",
            "target_scope": target_scope,
            "target_project": project_id,
            "target_page": "hot",
            "target_section": "## 最近进展",
            "old_text": "",
            "new_text": "\n".join(bullet_lines),
            "evidence": f"{len(sessions)} newer cross-agent session(s) since hot.md",
            "reason": "Distill recent agent sessions into evergreen hot.md (replace/merge with superseded bullets during review).",
            "confidence": 0.65,
        })

    changed_files: List[str] = []
    for rec in pending_recs:
        for f in rec.get("changed_files", []):
            if f not in changed_files:
                changed_files.append(f)
    if changed_files or git_lines:
        ev_parts = []
        if changed_files:
            ev_parts.append("Hook-tracked files: " + ", ".join(changed_files[:6]))
        if git_lines:
            ev_parts.append("Git status: " + "; ".join(git_lines[:6]))
        summary_line = f"- 待整理改动文件：{', '.join(changed_files[:6] or [g.split()[-1] for g in git_lines[:6]])}"
        # If hot.md already mentions every file, mark as SKIP to avoid noisy duplication
        if changed_files and all(Path(f).name in hot_content for f in changed_files[:4]):
            action = "SKIP"
            reason = "Changed filenames already referenced in hot.md."
        else:
            action = "ADD"
            reason = "Code/artifact changes detected without corresponding wiki update."
        items.append({
            "item_id": "item-files",
            "action": action,
            "target_scope": target_scope,
            "target_project": project_id,
            "target_page": "hot",
            "target_section": "## 最近进展",
            "old_text": "",
            "new_text": summary_line,
            "evidence": " | ".join(ev_parts),
            "reason": reason,
            "confidence": 0.6,
        })

    return items


# ── Optional OpenAI-Compatible Local/HTTP LLM Extraction ──────────────────────

def _load_llm_config() -> Dict[str, str]:
    cfg: Dict[str, Any] = {}
    cfg_path = GLOBAL_CONFIG_PATH.expanduser()
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "url": os.environ.get("LLM_WIKI_LLM_URL", str(cfg.get("llm_url", "") or "")).strip(),
        "model": os.environ.get("LLM_WIKI_LLM_MODEL", str(cfg.get("llm_model", "") or "")).strip(),
        "api_key": os.environ.get("LLM_WIKI_LLM_API_KEY", str(cfg.get("llm_api_key", "") or "")).strip(),
    }


def extract_items_via_llm(packet: Dict[str, Any]) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """Optional zero-dependency HTTP call to a local Ollama or OpenAI-compatible endpoint."""
    cfg = _load_llm_config()
    if not cfg["url"] or not cfg["model"]:
        return None, "LLM endpoint not configured (set LLM_WIKI_LLM_URL and LLM_WIKI_LLM_MODEL)"

    endpoint = cfg["url"].rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = endpoint + "/chat/completions"

    system_prompt = (
        "You are a Memory Consolidation Engine for an evergreen Markdown Wiki. "
        "Given pending project signals and existing evergreen page excerpts, output ONLY valid JSON: "
        "{\"summary\": \"...\", \"items\": [{\"action\": \"ADD|UPDATE|CONFLICT|SKIP\", "
        "\"target_page\": \"hot|topics/...\", \"target_section\": \"## ...\", "
        "\"old_text\": \"exact substring from target page if UPDATE/CONFLICT else empty\", "
        "\"new_text\": \"concise evergreen markdown bullet\", \"evidence\": \"...\", "
        "\"reason\": \"...\", \"confidence\": 0.0-1.0}]}. "
        "Merge in place rather than stacking dated patches; flag contradictions as CONFLICT."
    )
    body = json.dumps({
        "model": cfg["model"],
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(packet, ensure_ascii=False)[:10000]},
        ],
    }).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"

    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = raw["choices"][0]["message"]["content"]
        # Strip optional markdown code fences
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", content, re.DOTALL)
        parsed = json.loads(m.group(1) if m else content)
        items = parsed.get("items")
        if isinstance(items, list):
            return items, ""
        return None, "LLM response JSON missing 'items' list"
    except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError, OSError) as exc:
        return None, f"LLM extraction failed: {exc}"


# ── Safe Proposal Application ─────────────────────────────────────────────────

def _insert_into_section(content: str, section_heading: str, new_text: str) -> str:
    """Insert `new_text` at the end of matching Markdown section, or append a new section."""
    if not section_heading:
        return content.rstrip() + "\n\n" + new_text.strip() + "\n"

    norm_target = re.sub(r"^#+\s*", "", section_heading).strip().lower()
    lines = content.splitlines()
    sec_start = -1
    sec_level = 0
    for idx, line in enumerate(lines):
        m = _HEADING_RE.match(line)
        if m:
            lvl = len(m.group(1))
            title = m.group(2).strip().lower()
            if sec_start < 0 and title == norm_target:
                sec_start = idx
                sec_level = lvl
            elif sec_start >= 0 and lvl <= sec_level:
                # Insert just before the next sibling/parent heading
                insert_at = idx
                while insert_at > sec_start + 1 and not lines[insert_at - 1].strip():
                    insert_at -= 1
                new_lines = lines[:insert_at] + [new_text.strip()] + lines[insert_at:]
                return "\n".join(new_lines).rstrip() + "\n"

    if sec_start >= 0:
        return content.rstrip() + "\n" + new_text.strip() + "\n"

    heading_line = section_heading if section_heading.startswith("#") else f"## {section_heading}"
    return content.rstrip() + f"\n\n{heading_line}\n\n{new_text.strip()}\n"


def apply_proposal(
    proposals_dir: Path,
    proposal_id: str,
    item_ids: Optional[Sequence[str]] = None,
    dry_run: bool = False,
    force_conflict: bool = False,
) -> Dict[str, Any]:
    """Safely apply pending items of a proposal to their target Markdown files."""
    proposal = load_proposal(proposals_dir, proposal_id)
    if proposal is None:
        return {"ok": False, "error": f"Proposal '{proposal_id}' not found."}

    selected = set(item_ids) if item_ids else None
    applied: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    blocked_conflicts: List[Dict[str, Any]] = []
    modified_files: List[str] = []

    for it in proposal.get("items", []):
        if selected is not None and it["item_id"] not in selected:
            continue
        if it.get("status") != "pending":
            skipped.append({"item_id": it["item_id"], "reason": f"already {it.get('status')}"})
            continue
        action = it.get("action", "SKIP")
        if action == "SKIP":
            if not dry_run:
                it["status"] = "applied"
            skipped.append({"item_id": it["item_id"], "reason": "action is SKIP"})
            continue
        if action == "CONFLICT" and not force_conflict:
            blocked_conflicts.append({
                "item_id": it["item_id"],
                "target_page": it.get("target_page"),
                "warnings": it.get("warnings", []),
            })
            continue

        tpath_str = it.get("target_path", "")
        if not tpath_str:
            skipped.append({"item_id": it["item_id"], "reason": "unresolved target_path"})
            continue
        tpath = Path(tpath_str)
        existing = tpath.read_text(encoding="utf-8", errors="replace") if tpath.is_file() else ""
        old_text = it.get("old_text", "")
        new_text = it.get("new_text", "")
        if not new_text:
            skipped.append({"item_id": it["item_id"], "reason": "empty new_text"})
            continue

        if action == "UPDATE" or (action == "CONFLICT" and old_text and old_text in existing):
            if old_text not in existing:
                blocked_conflicts.append({
                    "item_id": it["item_id"],
                    "target_page": it.get("target_page"),
                    "warnings": ["old_text no longer matches live file; refusing blind overwrite"],
                })
                continue
            updated = existing.replace(old_text, new_text, 1)
        else:
            if not existing:
                tpath.parent.mkdir(parents=True, exist_ok=True)
                heading = f"# {it.get('target_page', 'Notes')}\n\n"
                updated = _insert_into_section(heading, it.get("target_section", ""), new_text)
            else:
                updated = _insert_into_section(existing, it.get("target_section", ""), new_text)

        if not dry_run:
            tpath.write_text(updated, encoding="utf-8")
            it["status"] = "applied"
            it["applied_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")

        applied.append({
            "item_id": it["item_id"],
            "action": action,
            "target_page": it.get("target_page"),
            "target_path": str(tpath),
        })
        if str(tpath) not in modified_files:
            modified_files.append(str(tpath))

    if not dry_run:
        remaining_pending = any(i.get("status") == "pending" for i in proposal.get("items", []))
        if not remaining_pending:
            proposal["status"] = "applied"
            proposal["applied_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_proposal(proposals_dir, proposal)

    return {
        "ok": True,
        "proposal_id": proposal["proposal_id"],
        "dry_run": dry_run,
        "applied": applied,
        "skipped": skipped,
        "blocked_conflicts": blocked_conflicts,
        "modified_files": modified_files,
        "proposal_status": proposal.get("status", "pending"),
        "project_id": proposal.get("project_id", ""),
        "project_root": proposal.get("project_root", ""),
    }


def reject_proposal(
    proposals_dir: Path,
    proposal_id: str,
    item_ids: Optional[Sequence[str]] = None,
    reason: str = "",
) -> Dict[str, Any]:
    proposal = load_proposal(proposals_dir, proposal_id)
    if proposal is None:
        return {"ok": False, "error": f"Proposal '{proposal_id}' not found."}
    selected = set(item_ids) if item_ids else None
    rejected_count = 0
    for it in proposal.get("items", []):
        if selected is not None and it["item_id"] not in selected:
            continue
        if it.get("status") == "pending":
            it["status"] = "rejected"
            if reason:
                it["reject_reason"] = reason
            rejected_count += 1
    if not any(i.get("status") == "pending" for i in proposal.get("items", [])):
        proposal["status"] = "rejected"
        if reason:
            proposal["reject_reason"] = reason
    save_proposal(proposals_dir, proposal)
    return {
        "ok": True,
        "proposal_id": proposal["proposal_id"],
        "rejected_count": rejected_count,
        "proposal_status": proposal["status"],
    }
