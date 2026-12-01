#!/usr/bin/env python3
"""LLM Project Wiki CLI Helper (v2.0).

Zero-dependency standard-library utility supporting both:
- Explicit Karpathy-style layout: <project>/wiki/ + <project>/raw/
- Legacy hidden layout:           <project>/.ai_wiki/wiki/
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple


SPECIAL_PAGES = {"index", "log", "hot", "overview", "purpose"}
ASSET_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv",
    ".mp3", ".mp4", ".wav", ".m4a", ".mov", ".zip", ".tar", ".gz",
}
IGNORED_RAW_NAMES = {".DS_Store", "Thumbs.db", "Desktop.ini", "desktop.ini"}
IGNORED_WIKI_DIRS = {"archive", ".obsidian", ".trash", ".git", "__pycache__"}

AUTO_INDEX_START = "<!-- AUTO-INDEX:START -->"
AUTO_INDEX_END = "<!-- AUTO-INDEX:END -->"
RULES_BLOCK_START = "<!-- llm-project-wiki:start -->"
RULES_BLOCK_END = "<!-- llm-project-wiki:end -->"


@dataclass
class WikiPaths:
    project_root: Path
    wiki_dir: Path
    layout: str  # "visible" | "hidden" | "direct"
    purpose_path: Path
    raw_dir: Path


# ── Path Resolution ───────────────────────────────────────────────────────────

def _has_wiki_markers(candidate: Path) -> bool:
    if not candidate.is_dir():
        return False
    for marker in ("index.md", "hot.md", "log.md", "overview.md", "purpose.md"):
        if (candidate / marker).is_file():
            return True
    for sub in ("sources", "topics", "entities", "decisions"):
        if (candidate / sub).is_dir():
            return True
    return False


def resolve_wiki_paths(root: Optional[str] = None) -> WikiPaths:
    """Locate wiki directory by searching upward from root (or cwd)."""
    start = Path(root).expanduser().resolve() if root else Path.cwd().resolve()
    if start.is_file():
        start = start.parent

    # If user explicitly pointed directly at a wiki directory
    if root and _has_wiki_markers(start) and start.name == "wiki":
        if start.parent.name == ".ai_wiki":
            project_root = start.parent.parent
            raw_dir = project_root / "raw"
            if not raw_dir.exists() and (start.parent / "raw").exists():
                raw_dir = start.parent / "raw"
            return WikiPaths(
                project_root=project_root,
                wiki_dir=start,
                layout="hidden",
                purpose_path=start.parent / "purpose.md",
                raw_dir=raw_dir,
            )
        project_root = start.parent
        purpose = start / "purpose.md"
        if not purpose.exists() and (project_root / ".ai_wiki" / "purpose.md").exists():
            purpose = project_root / ".ai_wiki" / "purpose.md"
        return WikiPaths(
            project_root=project_root,
            wiki_dir=start,
            layout="visible",
            purpose_path=purpose,
            raw_dir=project_root / "raw",
        )

    # Walk upward from start to filesystem root (stop at .git after checking it)
    current = start
    while True:
        visible_wiki = current / "wiki"
        hidden_wiki = current / ".ai_wiki" / "wiki"

        if _has_wiki_markers(visible_wiki):
            purpose = visible_wiki / "purpose.md"
            if not purpose.exists() and (current / ".ai_wiki" / "purpose.md").exists():
                purpose = current / ".ai_wiki" / "purpose.md"
            return WikiPaths(
                project_root=current,
                wiki_dir=visible_wiki,
                layout="visible",
                purpose_path=purpose,
                raw_dir=current / "raw",
            )

        if hidden_wiki.is_dir():
            raw_dir = current / "raw"
            if not raw_dir.exists() and (current / ".ai_wiki" / "raw").exists():
                raw_dir = current / ".ai_wiki" / "raw"
            return WikiPaths(
                project_root=current,
                wiki_dir=hidden_wiki,
                layout="hidden",
                purpose_path=current / ".ai_wiki" / "purpose.md",
                raw_dir=raw_dir,
            )

        # If root was explicitly passed and didn't match, don't climb above it
        if root or (current / ".git").exists() or current.parent == current:
            break
        current = current.parent

    print(
        f"Error: Neither 'wiki/' nor '.ai_wiki/wiki/' found from {start}. "
        "Run 'init' or pass --root <project_dir>.",
        file=sys.stderr,
    )
    sys.exit(1)


# ── Markdown & Frontmatter Parsing ────────────────────────────────────────────

_FM_RE = re.compile(r"^\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.DOTALL)
_FENCED_CODE_RE = re.compile(r"(^|\n)[ \t]*(```|~~~)[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|$)", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]\n]+)\]\]")


def _strip_quotes(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1].strip()
    return val


def _split_inline_list(inner: str) -> List[str]:
    """Split YAML inline list items respecting quotes."""
    items: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
    for ch in inner:
        if quote:
            if ch == quote:
                quote = None
            buf.append(ch)
        else:
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == ",":
                item = _strip_quotes("".join(buf))
                if item:
                    items.append(item)
                buf = []
            else:
                buf.append(ch)
    tail = _strip_quotes("".join(buf))
    if tail:
        items.append(tail)
    return items


def parse_frontmatter(content: str) -> Dict[str, object]:
    """Parse lightweight YAML frontmatter supporting scalars, inline lists, and block lists."""
    match = _FM_RE.match(content)
    if not match:
        return {}

    fm: Dict[str, object] = {}
    lines = match.group(1).splitlines()
    current_list_key: Optional[str] = None

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # Block list item: "  - value"
        if stripped.startswith("- ") or stripped == "-":
            if current_list_key is not None:
                item = _strip_quotes(stripped[1:].strip())
                if item:
                    existing = fm.get(current_list_key)
                    if isinstance(existing, list):
                        existing.append(item)
                    else:
                        fm[current_list_key] = [item]
            continue

        if ":" in raw_line and not raw_line.startswith((" ", "\t")):
            key, val = raw_line.split(":", 1)
            key = key.strip()
            val = val.strip()
            current_list_key = None

            if not val:
                fm[key] = []
                current_list_key = key
            elif val.startswith("[") and val.endswith("]"):
                fm[key] = _split_inline_list(val[1:-1])
            else:
                fm[key] = _strip_quotes(val)

    return fm


def get_body_without_frontmatter(content: str) -> str:
    """Return markdown body after removing frontmatter block."""
    match = _FM_RE.match(content)
    if match:
        return content[match.end():].strip()
    return content.lstrip("\ufeff").strip()


def _as_list(val: object) -> List[str]:
    if isinstance(val, list):
        return [str(v).strip() for v in val if str(v).strip()]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []


def strip_code_blocks(content: str) -> str:
    """Remove fenced and inline code so example syntax is not treated as live wikilinks."""
    cleaned = _FENCED_CODE_RE.sub(lambda m: m.group(1), content)
    cleaned = _INLINE_CODE_RE.sub("", cleaned)
    return cleaned


def extract_wikilinks(content: str) -> List[str]:
    """Extract normalized target page names from wikilinks, excluding code blocks and assets."""
    cleaned = strip_code_blocks(content)
    targets: List[str] = []
    for is_embed, raw in _WIKILINK_RE.findall(cleaned):
        # Split display text ("target|alias") and anchor ("target#heading")
        target = raw.split("|", 1)[0].split("#", 1)[0].strip()
        if not target:
            continue
        lower = target.lower()
        # Skip embedded or linked non-markdown binary assets
        ext = Path(lower).suffix
        if ext and ext != ".md" and (ext in ASSET_EXTENSIONS or is_embed == "!"):
            continue
        if lower.endswith(".md"):
            target = target[:-3]
        target = target.replace("\\", "/").strip("/")
        if target:
            targets.append(target)
    return targets


def extract_summary(fm: Dict[str, object], body: str, fallback_title: str) -> str:
    """Extract concise one-line page summary from frontmatter or first meaningful paragraph."""
    for key in ("summary", "description"):
        val = fm.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith(("#", ">", "---", "|", "```", "<!--", "- [", "* ")):
            continue
        if s.startswith("- "):
            s = s[2:].strip()
        # Clean markdown emphasis & inline links for readable summary
        s = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", s)
        s = re.sub(r"\[\[([^\]]+)\]\]", r"\1", s)
        s = re.sub(r"[*_`]", "", s).strip()
        if (s.endswith(":") or s.endswith("：")) and len(s) < 28:
            continue
        if len(s) >= 8 and s != fallback_title:
            return s[:90] + ("…" if len(s) > 90 else "")
    return ""


def _parse_date_str(val: object) -> Optional[datetime]:
    if not isinstance(val, str):
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})", val)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d")
    except ValueError:
        return None


def _get_git_last_modified(path: Path, project_root: Path) -> Optional[datetime]:
    try:
        res = subprocess.run(
            ["git", "-C", str(project_root), "log", "-1", "--format=%ct", "--", str(path)],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        ts = res.stdout.strip()
        if res.returncode == 0 and ts.isdigit():
            return datetime.fromtimestamp(int(ts))
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def scan_wiki_files(
    wiki_dir: Path,
    include_archive: bool = False,
) -> Dict[str, dict]:
    """Scan markdown files under wiki_dir keyed by normalized POSIX relpath without .md."""
    files: Dict[str, dict] = {}
    for root, dirs, filenames in os.walk(wiki_dir):
        if not include_archive:
            dirs[:] = sorted(d for d in dirs if d not in IGNORED_WIKI_DIRS and not d.startswith("."))
        else:
            dirs[:] = sorted(d for d in dirs if d not in (IGNORED_WIKI_DIRS - {"archive"}) and not d.startswith("."))

        for name in sorted(filenames):
            if not name.endswith(".md") or name.startswith("."):
                continue
            full_path = Path(root) / name
            rel_posix = full_path.relative_to(wiki_dir).as_posix()
            rel_key = rel_posix[:-3]
            basename = name[:-3]
            category = rel_key.split("/", 1)[0] if "/" in rel_key else ""

            content = full_path.read_text(encoding="utf-8", errors="replace")
            fm = parse_frontmatter(content)
            body = get_body_without_frontmatter(content)
            links = extract_wikilinks(content)

            title = basename
            title_match = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
            if title_match:
                title = title_match.group(1).strip()

            summary = extract_summary(fm, body, title)

            files[rel_key] = {
                "relpath": rel_key,
                "basename": basename,
                "category": category,
                "path": full_path,
                "title": title,
                "summary": summary,
                "tags": _as_list(fm.get("tags")),
                "aliases": _as_list(fm.get("aliases")),
                "sources": _as_list(fm.get("sources")),
                "raw_files": _as_list(fm.get("raw_files")),
                "type": str(fm.get("type", "")).strip(),
                "fm": fm,
                "links": links,
                "content": content,
                "body": body,
                "mtime": full_path.stat().st_mtime,
            }
    return files


def _build_target_resolver(files: Dict[str, dict]) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    by_basename: Dict[str, List[str]] = {}
    by_alias: Dict[str, List[str]] = {}
    for rel_key, data in files.items():
        by_basename.setdefault(data["basename"], []).append(rel_key)
        for alias in data["aliases"]:
            by_alias.setdefault(alias, []).append(rel_key)
    return by_basename, by_alias


def _resolve_link_targets(
    target: str,
    files: Dict[str, dict],
    by_basename: Dict[str, List[str]],
    by_alias: Dict[str, List[str]],
) -> List[str]:
    if target in files:
        return [target]
    if target in by_basename:
        return by_basename[target]
    if target in by_alias:
        return by_alias[target]
    return []


# ── Raw Manifest & Incremental Tracking ───────────────────────────────────────

def compute_file_hashes(path: Path) -> Tuple[str, str]:
    sha = hashlib.sha256()
    md5 = hashlib.md5()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            sha.update(chunk)
            md5.update(chunk)
    return sha.hexdigest(), md5.hexdigest()


def _normalize_raw_relpath(raw_str: str) -> str:
    s = raw_str.strip().strip("`").strip("\"'").replace("\\", "/")
    if s.startswith("./"):
        s = s[2:]
    return s


def collect_ingested_manifest(paths: WikiPaths, files: Dict[str, dict]) -> Dict[str, Dict[str, Optional[str]]]:
    """Collect ingested raw paths (and optional stored hashes) from index.md and sources/*.md."""
    ingested: Dict[str, Dict[str, Optional[str]]] = {}

    # 1. From frontmatter raw_files in any wiki page (primarily sources/)
    for rel_key, data in files.items():
        for raw_item in data["raw_files"]:
            norm = _normalize_raw_relpath(raw_item)
            if norm:
                ingested.setdefault(norm, {"source": rel_key, "sha256": None, "md5": None})

    # 2. From index.md table / inline code entries referencing specific raw/... files
    index_data = files.get("index")
    if index_data:
        for line in index_data["content"].splitlines():
            # Match backtick paths like `raw/foo/bar.jpg` (skip directory names like `raw/` or globs)
            for match in re.finditer(r"`([^`\n]+)`", line):
                cand = _normalize_raw_relpath(match.group(1))
                if not cand or cand.endswith("/") or "*" in cand:
                    continue
                if cand.startswith("raw/") or cand.startswith(".ai_wiki/raw/"):
                    rec = ingested.setdefault(cand, {"source": "index.md", "sha256": None, "md5": None})
                    # Detect optional hashes on the same line (SHA256 12-64 hex or MD5 32 hex)
                    sha_m = re.search(r"sha256[:\s`]+([0-9a-fA-F]{12,64})", line, re.IGNORECASE)
                    if sha_m:
                        rec["sha256"] = sha_m.group(1).lower()
                    md5_m = re.search(r"md5[:\s`]+([0-9a-fA-F]{32})", line, re.IGNORECASE)
                    if md5_m:
                        rec["md5"] = md5_m.group(1).lower()

    # 3. Optional machine-readable .manifest.json under wiki/
    manifest_json = paths.wiki_dir / ".manifest.json"
    if manifest_json.is_file():
        try:
            raw_map = json.loads(manifest_json.read_text(encoding="utf-8"))
            if isinstance(raw_map, dict):
                for k, v in raw_map.items():
                    norm = _normalize_raw_relpath(k)
                    rec = ingested.setdefault(norm, {"source": ".manifest.json", "sha256": None, "md5": None})
                    if isinstance(v, dict):
                        if v.get("sha256"):
                            rec["sha256"] = str(v["sha256"]).lower()
                        if v.get("md5"):
                            rec["md5"] = str(v["md5"]).lower()
        except (OSError, json.JSONDecodeError):
            pass

    return ingested


def scan_raw_files(paths: WikiPaths) -> List[Tuple[str, Path]]:
    """Return list of (project-relative posix path, absolute Path) under raw_dir."""
    if not paths.raw_dir.is_dir():
        return []
    result: List[Tuple[str, Path]] = []
    for root, dirs, filenames in os.walk(paths.raw_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(filenames):
            if name in IGNORED_RAW_NAMES or name.startswith(".") or name.startswith("~$"):
                continue
            full = Path(root) / name
            try:
                rel = full.relative_to(paths.project_root).as_posix()
            except ValueError:
                rel = full.name
            result.append((rel, full))
    return result


def inspect_raw_status(paths: WikiPaths, files: Dict[str, dict]) -> dict:
    """Compare files on disk under raw/ against ingested manifest."""
    ingested = collect_ingested_manifest(paths, files)
    on_disk = scan_raw_files(paths)
    on_disk_map = {rel: full for rel, full in on_disk}

    new_files: List[dict] = []
    modified_files: List[dict] = []
    missing_files: List[str] = []
    synced_count = 0

    for rel, full in on_disk:
        if rel not in ingested:
            sha256, _ = compute_file_hashes(full)
            new_files.append({
                "path": rel,
                "size": full.stat().st_size,
                "sha256": sha256[:12],
            })
            continue

        rec = ingested[rel]
        changed = False
        if rec.get("sha256") or rec.get("md5"):
            sha256, md5 = compute_file_hashes(full)
            if rec.get("sha256") and not sha256.startswith(rec["sha256"]):
                changed = True
                modified_files.append({
                    "path": rel,
                    "expected": f"sha256:{rec['sha256']}",
                    "actual": f"sha256:{sha256[:12]}",
                })
            elif rec.get("md5") and md5 != rec["md5"]:
                changed = True
                modified_files.append({
                    "path": rel,
                    "expected": f"md5:{rec['md5']}",
                    "actual": f"md5:{md5}",
                })
        if not changed:
            synced_count += 1

    # Only flag missing entries that live under raw/ (not external manuscript paths)
    raw_prefix = paths.raw_dir.relative_to(paths.project_root).as_posix() + "/"
    for rel in sorted(ingested.keys()):
        if rel.startswith(raw_prefix) and rel not in on_disk_map:
            missing_files.append(rel)

    return {
        "raw_dir_exists": paths.raw_dir.is_dir(),
        "total_raw": len(on_disk),
        "synced": synced_count,
        "new": new_files,
        "modified": modified_files,
        "missing": missing_files,
    }


# ── Command: check-raw ────────────────────────────────────────────────────────

def cmd_check_raw(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root)
    files = scan_wiki_files(paths.wiki_dir)
    status = inspect_raw_status(paths, files)

    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 1 if (args.strict and (status["new"] or status["modified"] or status["missing"])) else 0

    if not status["raw_dir_exists"]:
        print(f"No raw/ directory found at {paths.raw_dir}. Nothing to ingest.")
        return 0

    print("=== Raw Source Sync Status ===")
    print(f"Raw dir : {paths.raw_dir}")
    print(f"Tracked : {status['synced']}/{status['total_raw']} synced")

    if status["new"]:
        print(f"\n🆕 New (un-ingested) files ({len(status['new'])}):")
        for item in status["new"]:
            kb = item["size"] / 1024.0
            print(f"  - {item['path']} ({kb:.1f} KB, sha256:{item['sha256']})")
    else:
        print("\n✅ No un-ingested files in raw/.")

    if status["modified"]:
        print(f"\n⚠️  Modified raw files (hash mismatch, raw/ should be immutable) ({len(status['modified'])}):")
        for item in status["modified"]:
            print(f"  - {item['path']} (expected {item['expected']}, actual {item['actual']})")

    if status["missing"]:
        print(f"\n🔴 Missing raw files referenced in manifest ({len(status['missing'])}):")
        for rel in status["missing"]:
            print(f"  - {rel}")

    if args.strict and (status["new"] or status["modified"] or status["missing"]):
        return 1
    return 0


# ── Command: lint ─────────────────────────────────────────────────────────────

def cmd_lint(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root)
    files = scan_wiki_files(paths.wiki_dir, include_archive=False)
    by_basename, by_alias = _build_target_resolver(files)

    # 1. Duplicate basenames across subdirectories
    dup_basenames = {b: rels for b, rels in by_basename.items() if len(rels) > 1}

    # 2. Dead links & true semantic incoming links (excluding index, log, and self-links)
    dead_links: List[Tuple[str, str]] = []
    incoming_links: Dict[str, int] = {k: 0 for k in files}
    non_semantic_sources = {"index", "log"}

    for rel_key, data in files.items():
        src_basename = data["basename"]
        for target in data["links"]:
            resolved = _resolve_link_targets(target, files, by_basename, by_alias)
            if not resolved:
                if target not in SPECIAL_PAGES:
                    dead_links.append((rel_key, target))
                continue

            if src_basename in non_semantic_sources:
                continue

            for dst in resolved:
                if dst != rel_key:
                    incoming_links[dst] += 1

    # 3. Orphan pages (content pages with zero semantic incoming links)
    orphans = [
        rel_key
        for rel_key, count in sorted(incoming_links.items())
        if count == 0 and files[rel_key]["basename"] not in SPECIAL_PAGES
    ]

    # 4. Unindexed content pages (when index.md exists)
    unindexed: List[str] = []
    if "index" in files:
        indexed_targets: Set[str] = set()
        for target in files["index"]["links"]:
            for dst in _resolve_link_targets(target, files, by_basename, by_alias):
                indexed_targets.add(dst)
        for rel_key, data in sorted(files.items()):
            if data["basename"] in SPECIAL_PAGES:
                continue
            if rel_key not in indexed_targets:
                unindexed.append(rel_key)

    # 5. Duplicate H1 headers in log.md
    duplicate_log_headers = False
    if "log" in files:
        h1_matches = re.findall(r"^#\s+.+$", files["log"]["body"], re.MULTILINE)
        if len(h1_matches) > 1:
            duplicate_log_headers = True

    # 6. Stale stubs (< 100 chars body, > 30 days old using frontmatter -> git -> mtime)
    stale_stubs: List[Tuple[str, int, str]] = []
    now = datetime.now()
    for rel_key, data in sorted(files.items()):
        if data["basename"] in SPECIAL_PAGES:
            continue
        if len(data["body"]) >= 100:
            continue

        fm = data["fm"]
        ts = (
            _parse_date_str(fm.get("updated"))
            or _parse_date_str(fm.get("date"))
            or _parse_date_str(fm.get("created"))
        )
        source_label = "frontmatter"
        if ts is None:
            ts = _get_git_last_modified(data["path"], paths.project_root)
            source_label = "git"
        if ts is None:
            ts = datetime.fromtimestamp(data["mtime"])
            source_label = "mtime"

        age_days = (now - ts).days
        if age_days > 30:
            stale_stubs.append((rel_key, age_days, source_label))

    # 7. overview.md snapshot table SSOT violation (strict: never allowed in overview.md)
    overview_has_snapshot = False
    if "overview" in files:
        ov_body = strip_code_blocks(files["overview"]["body"])
        if re.search(r"^\|\s*(Fact|事实)\s*\|", ov_body, re.MULTILINE | re.IGNORECASE):
            overview_has_snapshot = True

    # 8. Raw sync summary
    raw_status = inspect_raw_status(paths, files)

    # ── Print Report ──────────────────────────────────────────────────────────
    print("=== Wiki Health Report ===")
    print(f"Wiki Dir    : {paths.wiki_dir} (layout: {paths.layout})")
    print(f"Total Pages : {len(files)} (archive excluded)")

    print("\n🔴 Broken Links:")
    if not dead_links:
        print("  None! Perfect.")
    else:
        for src, target in dead_links:
            print(f"  - [{src}.md] -> [[{target}]]")

    if dup_basenames:
        print("\n🔴 Duplicate Page Names (ambiguous short [[wikilinks]]):")
        for base, rels in sorted(dup_basenames.items()):
            print(f"  - '{base}': {', '.join(r + '.md' for r in rels)}")

    if duplicate_log_headers:
        print("\n🔴 log.md has duplicate H1 headers.")
        print("  Fix: keep only the top H1 header block.")

    if overview_has_snapshot:
        print("\n🔴 overview.md contains its own Fact Snapshot table (violates hot.md SSOT).")
        print("  Fix: remove the table and replace with '> For live metrics, see [[hot]]'.")

    print("\n🟡 Orphan Pages (0 semantic incoming links, excluding index/log/self):")
    if not orphans:
        print("  None! Perfect.")
    else:
        for o in orphans:
            print(f"  - {o}.md")

    if unindexed:
        print(f"\n🟡 Unindexed Pages (missing from index.md) ({len(unindexed)}):")
        for u in unindexed:
            print(f"  - {u}.md")

    if stale_stubs:
        print(f"\n🟡 Stale Stubs (< 100 chars body, > 30 days old):")
        for rel_key, age, src_lbl in stale_stubs:
            print(f"  - {rel_key}.md ({age} days old via {src_lbl})")

    if raw_status["raw_dir_exists"]:
        n_new = len(raw_status["new"])
        n_mod = len(raw_status["modified"])
        n_mis = len(raw_status["missing"])
        if n_new or n_mod or n_mis:
            print(f"\n🟡 Raw Sync Drift: {n_new} new, {n_mod} modified, {n_mis} missing (run 'check-raw' for details).")
        else:
            print(f"\n🟢 Raw Sources: {raw_status['synced']}/{raw_status['total_raw']} synced.")

    errors = (
        len(dead_links)
        + len(dup_basenames)
        + (1 if duplicate_log_headers else 0)
        + (1 if overview_has_snapshot else 0)
    )
    warnings = (
        len(orphans)
        + len(unindexed)
        + len(stale_stubs)
        + len(raw_status["new"])
        + len(raw_status["modified"])
        + len(raw_status["missing"])
    )

    if errors == 0 and warnings == 0:
        print("\n✅ All clear!")
        return 0

    print(f"\nSummary: {errors} error(s), {warnings} warning(s).")
    if errors > 0 or (args.strict and warnings > 0):
        return 1
    return 0


# ── Command: build-index ──────────────────────────────────────────────────────

def _format_section_title(key: str) -> str:
    pretty = {
        "entities": "Entities",
        "topics": "Topics",
        "decisions": "Decisions",
        "sources": "Sources",
        "general": "General",
        "untagged": "Untagged",
    }
    return pretty.get(key.lower(), key)


def _render_index_block(content_pages: Dict[str, dict], mode: str) -> str:
    has_subdirs = any(bool(v["category"]) for v in content_pages.values())
    use_dir = mode == "dir" or (mode == "auto" and has_subdirs)

    groups: Dict[str, List[str]] = {}
    if use_dir:
        for rel_key, data in content_pages.items():
            cat = data["category"] or "general"
            groups.setdefault(cat, []).append(rel_key)
        order = ["entities", "decisions", "topics", "sources", "general"]
        sorted_keys = [k for k in order if k in groups] + sorted(k for k in groups if k not in order)
    else:
        for rel_key, data in content_pages.items():
            tags = data["tags"] or ["untagged"]
            for tag in tags:
                groups.setdefault(tag, []).append(rel_key)
        sorted_keys = sorted(groups.keys(), key=lambda s: s.lower())

    # Detect basename collisions to decide whether to use basename or relpath in link
    base_counts: Dict[str, int] = {}
    for data in content_pages.values():
        base_counts[data["basename"]] = base_counts.get(data["basename"], 0) + 1

    lines: List[str] = []
    for grp in sorted_keys:
        lines.append(f"## {_format_section_title(grp)}\n")
        for rel_key in sorted(groups[grp]):
            data = content_pages[rel_key]
            link_name = rel_key if base_counts[data["basename"]] > 1 else data["basename"]
            title = data["title"]
            summary = data["summary"]
            if summary:
                lines.append(f"- [[{link_name}]] — {summary}")
            elif title and title != data["basename"]:
                lines.append(f"- [[{link_name}]] — {title}")
            else:
                lines.append(f"- [[{link_name}]]")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def cmd_build_index(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root)
    files = scan_wiki_files(paths.wiki_dir, include_archive=False)
    content_pages = {k: v for k, v in files.items() if v["basename"] not in SPECIAL_PAGES}

    generated = _render_index_block(content_pages, args.by)
    wrapped = f"{AUTO_INDEX_START}\n{generated}{AUTO_INDEX_END}"

    if args.stdout:
        print(wrapped)
        return 0

    index_path = paths.wiki_dir / "index.md"
    if index_path.exists():
        existing = index_path.read_text(encoding="utf-8")
        if AUTO_INDEX_START in existing and AUTO_INDEX_END in existing:
            pattern = re.compile(
                re.escape(AUTO_INDEX_START) + r".*?" + re.escape(AUTO_INDEX_END),
                re.DOTALL,
            )
            updated = pattern.sub(lambda _: wrapped, existing, count=1)
            index_path.write_text(updated, encoding="utf-8")
            print(f"Updated auto-index block in {index_path} ({len(content_pages)} pages).")
            return 0

        if not args.force:
            print(
                f"Refusing to overwrite hand-edited {index_path} without "
                f"{AUTO_INDEX_START}/{AUTO_INDEX_END} markers.\n"
                "Hint: add those markers around the auto-managed section, "
                "use --stdout to preview, or pass --force to replace the file.",
                file=sys.stderr,
            )
            return 1

    fresh = (
        "---\n"
        "tags: [index, system]\n"
        "---\n"
        "# Wiki Index\n\n"
        "> Managed by `wiki_helper.py build-index`. Content outside the AUTO-INDEX markers is preserved.\n\n"
        f"{wrapped}\n"
    )
    index_path.write_text(fresh, encoding="utf-8")
    print(f"Built {index_path} with {len(content_pages)} content pages.")
    return 0


# ── Command: search ───────────────────────────────────────────────────────────

def cmd_search(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root)
    files = scan_wiki_files(paths.wiki_dir, include_archive=args.include_archive)

    flags = 0 if args.case_sensitive else re.IGNORECASE
    if args.regex:
        try:
            patterns = [re.compile(args.query, flags)]
        except re.error as exc:
            print(f"Invalid regex: {exc}", file=sys.stderr)
            return 1
    else:
        terms = [t for t in args.query.split() if t]
        if not terms:
            print("Empty search query.", file=sys.stderr)
            return 1
        patterns = [re.compile(re.escape(t), flags) for t in terms]

    results: List[Tuple[int, str, List[Tuple[int, str]]]] = []
    for rel_key, data in files.items():
        haystack = f"{rel_key}\n{data['title']}\n{' '.join(data['tags'])}\n{' '.join(data['aliases'])}\n{data['content']}"
        if not all(p.search(haystack) for p in patterns):
            continue

        # Collect matching lines with line numbers
        line_hits: List[Tuple[int, str]] = []
        for idx, line in enumerate(data["content"].splitlines(), 1):
            if any(p.search(line) for p in patterns):
                snippet = line.strip()
                if len(snippet) > 120:
                    snippet = snippet[:117] + "..."
                line_hits.append((idx, snippet))

        # Rank title/tag hits higher
        score = len(line_hits)
        meta_text = f"{rel_key} {data['title']} {' '.join(data['tags'])} {' '.join(data['aliases'])}"
        if any(p.search(meta_text) for p in patterns):
            score += 10
        results.append((score, rel_key, line_hits))

    results.sort(key=lambda r: (-r[0], r[1]))

    print(f"=== Search Results for '{args.query}' ({len(results)} page(s)) ===")
    for _, rel_key, hits in results:
        print(f"- [[{rel_key}]] ({len(hits)} line match(es))")
        for lineno, snippet in hits[: args.max_snippets]:
            print(f"    L{lineno}: {snippet}")
        if len(hits) > args.max_snippets:
            print(f"    ... (+{len(hits) - args.max_snippets} more)")
    return 0


# ── Command: archive ──────────────────────────────────────────────────────────

_LOG_ENTRY_RE = re.compile(r"^##\s+\[?(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?\]?")


def _parse_log_sections(content: str) -> Tuple[List[str], List[str]]:
    """Split log markdown into header lines and list of entry blocks."""
    header_lines: List[str] = []
    entries: List[str] = []
    current: List[str] = []
    in_entries = False

    for line in content.splitlines():
        if _LOG_ENTRY_RE.match(line):
            in_entries = True
            if current:
                entries.append("\n".join(current).rstrip())
            current = [line]
        elif in_entries:
            current.append(line)
        else:
            header_lines.append(line)

    if current:
        entries.append("\n".join(current).rstrip())

    return header_lines, entries


def _entry_sort_key(entry: str) -> Tuple[str, str]:
    first_line = entry.splitlines()[0] if entry else ""
    m = _LOG_ENTRY_RE.match(first_line)
    if m:
        date_part = m.group(1)
        time_part = m.group(2) or "00:00"
        return (f"{date_part} {time_part}", first_line)
    return ("0000-00-00 00:00", first_line)


def cmd_archive(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root)
    log_path = paths.wiki_dir / "log.md"
    if not log_path.is_file():
        print(f"No log.md found at {log_path}, nothing to archive.")
        return 0

    content = log_path.read_text(encoding="utf-8")
    header_lines, entries = _parse_log_sections(content)

    total = len(entries)
    threshold = args.threshold
    keep = args.keep

    if total <= threshold:
        print(f"log.md has {total} entries (threshold: {threshold}). No archiving needed.")
        return 0

    if keep >= total:
        print(f"keep ({keep}) >= total entries ({total}). Nothing to archive.")
        return 0

    recent = entries[:keep]
    to_archive = entries[keep:]

    by_month: Dict[str, List[str]] = {}
    for entry in to_archive:
        m = _LOG_ENTRY_RE.match(entry.splitlines()[0])
        month_key = m.group(1)[:7] if m else "unknown"
        by_month.setdefault(month_key, []).append(entry)

    archive_dir = paths.wiki_dir / "archive"
    if args.dry_run:
        print(f"[DRY RUN] Would archive {len(to_archive)} entries (keeping {len(recent)}):")
        for mk, items in sorted(by_month.items(), reverse=True):
            print(f"  -> archive/archive-{mk}.md (+{len(items)} entries)")
        return 0

    archive_dir.mkdir(parents=True, exist_ok=True)
    for month_key, new_items in sorted(by_month.items(), reverse=True):
        archive_path = archive_dir / f"archive-{month_key}.md"
        existing_header: List[str] = [f"# Log Archive — {month_key}", "", "> Entries sorted newest-first."]
        existing_entries: List[str] = []

        if archive_path.is_file():
            ex_header, ex_entries = _parse_log_sections(archive_path.read_text(encoding="utf-8"))
            if ex_header:
                existing_header = ex_header
            existing_entries = ex_entries

        # Deduplicate by first line and sort newest-first to prevent chronological inversion
        merged_map: Dict[str, str] = {}
        for item in existing_entries + new_items:
            key = item.splitlines()[0].strip()
            merged_map[key] = item
        merged = sorted(merged_map.values(), key=_entry_sort_key, reverse=True)

        header_text = "\n".join(existing_header).rstrip()
        body_text = "\n\n".join(merged)
        archive_path.write_text(f"{header_text}\n\n{body_text}\n", encoding="utf-8")
        print(f"  -> archive/archive-{month_key}.md ({len(merged)} total entries)")

    header_text = "\n".join(header_lines).rstrip()
    recent_text = "\n\n".join(recent)
    log_path.write_text(f"{header_text}\n\n{recent_text}\n", encoding="utf-8")
    print(f"\n📦 Archived {len(to_archive)} old log entries. {len(recent)} entries kept in log.md.")
    return 0


# ── Command: init ─────────────────────────────────────────────────────────────

def _build_rules_snippet(layout: str, lang: str) -> str:
    wiki_prefix = "wiki" if layout == "visible" else ".ai_wiki/wiki"
    purpose_path = f"{wiki_prefix}/purpose.md" if layout == "visible" else ".ai_wiki/purpose.md"
    if lang == "zh":
        return (
            f"{RULES_BLOCK_START}\n"
            "## 项目知识库（LLM Project Wiki）\n\n"
            f"- **新会话必读**：开始任务前先读 `{purpose_path}`、`{wiki_prefix}/hot.md` 与 `{wiki_prefix}/index.md`，按索引按需查阅相关页，不盲目重读 `raw/` 原件。\n"
            f"- **双引擎沉淀**：关键架构变更、消融/实验结论或重要决策及时写入 `{wiki_prefix}/`（实时数据只维护在 `hot.md`），冲突用 `> [!warning]` 显式标注。\n"
            f"- **原始资料层**：`raw/` 严格只读不可变；放入新素材后按 `llm-project-wiki` 技能执行增量 `ingest` 并更新 Manifest。\n"
            f"{RULES_BLOCK_END}"
        )
    return (
        f"{RULES_BLOCK_START}\n"
        "## Project Memory (LLM Project Wiki)\n\n"
        f"- **Session Start**: Before coding or analysis, read `{purpose_path}`, `{wiki_prefix}/hot.md`, and `{wiki_prefix}/index.md`; open topic pages on demand instead of re-reading `raw/`.\n"
        f"- **Distillation**: Record key architecture decisions, experiment results, and pitfalls into `{wiki_prefix}/` (keep live metrics exclusively in `hot.md`); mark superseded claims with `> [!warning]`.\n"
        f"- **Immutable Raw Layer**: Treat `raw/` as strictly read-only; run incremental `ingest` via the `llm-project-wiki` skill when new files arrive.\n"
        f"{RULES_BLOCK_END}"
    )


def _inject_rules_file(project_root: Path, target_name: str, layout: str, lang: str) -> Path:
    if target_name == "auto":
        for candidate in ("AGENTS.md", "CLAUDE.md"):
            if (project_root / candidate).is_file():
                target_name = candidate
                break
        else:
            target_name = "AGENTS.md"

    target_path = project_root / target_name
    snippet = _build_rules_snippet(layout, lang)

    if target_path.is_file():
        existing = target_path.read_text(encoding="utf-8")
        if RULES_BLOCK_START in existing and RULES_BLOCK_END in existing:
            pattern = re.compile(
                re.escape(RULES_BLOCK_START) + r".*?" + re.escape(RULES_BLOCK_END),
                re.DOTALL,
            )
            updated = pattern.sub(lambda _: snippet, existing, count=1)
        else:
            sep = "\n\n" if existing.strip() else ""
            updated = existing.rstrip() + sep + snippet + "\n"
        target_path.write_text(updated, encoding="utf-8")
    else:
        target_path.write_text(f"# Project Agent Guide\n\n{snippet}\n", encoding="utf-8")
    return target_path


def _load_template(template_root: Path, lang: str, name: str) -> Optional[Path]:
    cand = template_root / lang / name
    if cand.is_file():
        return cand
    fallback = template_root / "en" / name
    if fallback.is_file():
        return fallback
    legacy = template_root / name
    if legacy.is_file():
        return legacy
    return None


def cmd_init(args: argparse.Namespace) -> int:
    project_root = Path(args.root).expanduser().resolve() if args.root else Path.cwd().resolve()
    layout = args.layout
    preset = args.preset
    lang = args.lang

    if layout == "visible":
        wiki_dir = project_root / "wiki"
        purpose_dest = wiki_dir / "purpose.md"
        raw_dir = project_root / "raw"
    else:
        wiki_dir = project_root / ".ai_wiki" / "wiki"
        purpose_dest = project_root / ".ai_wiki" / "purpose.md"
        raw_dir = project_root / "raw"

    if wiki_dir.exists() and not args.force:
        print(
            f"Error: {wiki_dir} already exists. Pass --force to add missing files without overwriting existing ones.",
            file=sys.stderr,
        )
        return 1

    # Subdirectories by preset
    subdirs = ["archive", "decisions", "topics"]
    if preset in ("research", "general"):
        subdirs.extend(["sources", "entities"])
    elif preset == "ml":
        subdirs.extend(["sources", "experiments"])

    for sub in subdirs:
        (wiki_dir / sub).mkdir(parents=True, exist_ok=True)
    if preset in ("research", "general") or args.with_raw:
        raw_dir.mkdir(parents=True, exist_ok=True)

    script_dir = Path(__file__).resolve().parent
    template_root = (script_dir / ".." / "templates").resolve()

    hot_tpl_name = f"hot.{preset}.md" if preset in ("ml", "research") else "hot.md"
    if _load_template(template_root, lang, hot_tpl_name) is None:
        hot_tpl_name = "hot.md"

    template_map = {
        "purpose.md": purpose_dest,
        hot_tpl_name: wiki_dir / "hot.md",
        "overview.md": wiki_dir / "overview.md",
        "index.md": wiki_dir / "index.md",
        "log.md": wiki_dir / "log.md",
    }

    today = datetime.now().strftime("%Y-%m-%d")
    for tpl_name, dest in template_map.items():
        if dest.exists():
            print(f"  = {dest.relative_to(project_root)} (kept existing)")
            continue
        src = _load_template(template_root, lang, tpl_name)
        if src is None:
            print(f"  ⚠ Template not found: {lang}/{tpl_name}", file=sys.stderr)
            continue
        rendered = src.read_text(encoding="utf-8").replace("YYYY-MM-DD", today)
        dest.write_text(rendered, encoding="utf-8")
        print(f"  ✓ {dest.relative_to(project_root)}")

    if args.inject_rules:
        injected = _inject_rules_file(project_root, args.inject_rules, layout, lang)
        print(f"  ✓ {injected.relative_to(project_root)} (session-start rules injected)")

    print(f"\n✅ Initialized LLM Project Wiki ({layout} / preset={preset} / lang={lang}) in {project_root}")
    return 0


# ── CLI Entrypoint ────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wiki_helper.py",
        description="LLM Project Wiki v2.0 CLI — lint, index, search, archive, raw-sync, and init.",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="Project root (or wiki directory). Defaults to upward auto-detection from cwd.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_lint = sub.add_parser("lint", help="Check broken links, orphans, unindexed pages, log headers, stubs, and raw drift")
    p_lint.add_argument("--strict", action="store_true", help="Exit with code 1 on warnings as well as errors")

    p_raw = sub.add_parser("check-raw", help="Compare raw/ files against ingested manifest & sources/*.md")
    p_raw.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_raw.add_argument("--strict", action="store_true", help="Exit with code 1 if any unsynced/modified/missing raw file exists")

    p_idx = sub.add_parser("build-index", help="Safely update index.md (preserves content outside AUTO-INDEX markers)")
    p_idx.add_argument("--by", choices=["auto", "dir", "tag"], default="auto", help="Grouping strategy (default: auto)")
    p_idx.add_argument("--stdout", action="store_true", help="Print generated index block without writing")
    p_idx.add_argument("--force", action="store_true", help="Overwrite existing index.md even without markers")

    p_search = sub.add_parser("search", help="Search pages with multi-term AND / regex and line snippets")
    p_search.add_argument("query", help="Search query (space-separated terms for AND, or regex with --regex)")
    p_search.add_argument("-r", "--regex", action="store_true", help="Treat query as a regular expression")
    p_search.add_argument("-s", "--case-sensitive", action="store_true", help="Case-sensitive match")
    p_search.add_argument("--include-archive", action="store_true", help="Also search archive/")
    p_search.add_argument("--max-snippets", type=int, default=5, help="Max matching lines shown per page (default: 5)")

    p_arch = sub.add_parser("archive", help="Archive old log.md entries by month (newest-first, deduplicated)")
    p_arch.add_argument("--threshold", type=int, default=50, help="Trigger archiving when entries exceed N (default: 50)")
    p_arch.add_argument("--keep", type=int, default=15, help="Keep N most recent entries in log.md (default: 15)")
    p_arch.add_argument("--dry-run", action="store_true", help="Preview archiving without writing files")

    p_init = sub.add_parser("init", help="Initialize project wiki structure and optional cold-start rules")
    p_init.add_argument("--layout", choices=["visible", "hidden"], default="visible", help="wiki/ (default) or .ai_wiki/wiki/")
    p_init.add_argument("--preset", choices=["general", "ml", "research"], default="general", help="Domain template preset")
    p_init.add_argument("--lang", choices=["zh", "en"], default="zh", help="Template language (default: zh)")
    p_init.add_argument("--with-raw", action="store_true", help="Create raw/ directory even for ml preset")
    p_init.add_argument("--inject-rules", nargs="?", const="auto", default=None, help="Inject session-start block into AGENTS.md/CLAUDE.md (default target: auto)")
    p_init.add_argument("--force", action="store_true", help="Initialize missing files in an existing wiki without overwriting")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    dispatch = {
        "lint": cmd_lint,
        "check-raw": cmd_check_raw,
        "build-index": cmd_build_index,
        "search": cmd_search,
        "archive": cmd_archive,
        "init": cmd_init,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
