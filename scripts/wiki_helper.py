#!/usr/bin/env python3
"""LLM Project Wiki CLI Helper (v3.2).

Zero-dependency standard-library utility supporting dual-layer memory:
- Project Wiki layouts:
  - Custom config via `.wiki.json` (custom `wiki_dir`, `raw_dir`, `done_suffix`)
  - Explicit Karpathy-style layout: `<project>/wiki/` + `<project>/raw/`
  - Legacy hidden layout:           `<project>/.ai_wiki/wiki/`
- Global Hub (`LLM_WIKI_HUB` > `~/.config/llm-wiki/config.json` > `~/.wiki-hub`)
  with cross-layer `brief --with-hub`, `search --hub/--with-hub/--all-projects`,
  `index` (derived SQLite FTS5 trigram + optional offline semantic embeddings),
  `catchup` (cross-agent session radar), `consolidate` / `proposals` (safe
  background consolidation with ADD/UPDATE/CONFLICT review), and `today`.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple


def _import_sibling(module_name: str):
    """Import sibling helper module whether invoked via script path or installed package."""
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    return __import__(module_name)


SPECIAL_PAGES = {"index", "log", "hot", "overview", "purpose"}
ASSET_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv",
    ".mp3", ".mp4", ".wav", ".m4a", ".mov", ".zip", ".tar", ".gz",
}
IGNORED_RAW_NAMES = {".DS_Store", "Thumbs.db", "Desktop.ini", "desktop.ini", ".wikiignore", ".inboxignore", ".gitkeep"}
IGNORED_RAW_DIRS = {"__MACOSX", ".ipynb_checkpoints", ".git", ".svn", "__pycache__"}
IGNORED_WIKI_DIRS = {"archive", ".obsidian", ".trash", ".git", "__pycache__"}
DEFAULT_MAX_HOT_LINES = 150
DEFAULT_MAX_HOT_CHARS = 4500

AUTO_INDEX_START = "<!-- AUTO-INDEX:START -->"
AUTO_INDEX_END = "<!-- AUTO-INDEX:END -->"
MANIFEST_START = "<!-- MANIFEST:START -->"
MANIFEST_END = "<!-- MANIFEST:END -->"
RULES_BLOCK_START = "<!-- llm-project-wiki:start -->"
RULES_BLOCK_END = "<!-- llm-project-wiki:end -->"
WIKI_CONFIG_NAME = ".wiki.json"
GLOBAL_CONFIG_PATH = Path("~/.config/llm-wiki/config.json")
DEFAULT_HUB_PATH = Path("~/.wiki-hub")

# Ensure UTF-8 stdout/stderr on Windows consoles
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


@dataclass
class WikiPaths:
    project_root: Path
    wiki_dir: Path
    layout: str  # "visible" | "hidden" | "custom"
    purpose_path: Path
    raw_dir: Path
    done_suffix: str = ""
    projects_dir: Optional[Path] = None
    is_hub: bool = False


# ── Path & Global Hub Resolution ──────────────────────────────────────────────

def _load_wiki_config(directory: Path) -> Optional[dict]:
    cfg_path = directory / WIKI_CONFIG_NAME
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _build_paths_from_config(project_root: Path, cfg: dict) -> WikiPaths:
    wiki_rel = str(cfg.get("wiki_dir", "wiki")).strip() or "wiki"
    raw_rel = str(cfg.get("raw_dir", "raw")).strip() or "raw"
    done_suffix = str(cfg.get("done_suffix", "")).strip()
    purpose_rel = str(cfg.get("purpose", "")).strip()
    projects_rel = str(cfg.get("projects_dir", "02_projects")).strip()
    wiki_dir = (project_root / wiki_rel).resolve()
    raw_dir = (project_root / raw_rel).resolve()
    purpose_path = (project_root / purpose_rel).resolve() if purpose_rel else (wiki_dir / "purpose.md")
    proj_cand = (project_root / projects_rel).resolve() if projects_rel else None
    projects_dir = proj_cand if (proj_cand and proj_cand.is_dir()) else None
    return WikiPaths(
        project_root=project_root.resolve(),
        wiki_dir=wiki_dir,
        layout="custom",
        purpose_path=purpose_path,
        raw_dir=raw_dir,
        done_suffix=done_suffix,
        projects_dir=projects_dir,
        is_hub=bool(cfg.get("hub_mode", False)),
    )


def resolve_hub_root() -> Optional[Path]:
    """Locate Global Hub via LLM_WIKI_HUB > ~/.config/llm-wiki/config.json > ~/.wiki-hub."""
    env_hub = os.environ.get("LLM_WIKI_HUB", "").strip()
    if env_hub:
        cand = Path(env_hub).expanduser().resolve()
        if cand.is_dir():
            return cand

    cfg_file = GLOBAL_CONFIG_PATH.expanduser()
    if cfg_file.is_file():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_hub = str(data.get("hub_path", "") or data.get("hub", "")).strip()
                if raw_hub:
                    cand = Path(raw_hub).expanduser().resolve()
                    if cand.is_dir():
                        return cand
        except (OSError, json.JSONDecodeError):
            pass

    default_hub = DEFAULT_HUB_PATH.expanduser().resolve()
    if default_hub.is_dir():
        return default_hub
    return None


def resolve_hub_paths() -> Optional[WikiPaths]:
    hub_root = resolve_hub_root()
    if hub_root is None:
        return None
    paths = resolve_wiki_paths(str(hub_root), exit_on_error=False)
    if paths is not None:
        paths.is_hub = True
    return paths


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


def resolve_wiki_paths(
    root: Optional[str] = None,
    *,
    use_hub: bool = False,
    exit_on_error: bool = True,
) -> Optional[WikiPaths]:
    """Locate wiki directory by searching upward from root (or cwd), or resolve Global Hub."""
    if use_hub:
        hub_paths = resolve_hub_paths()
        if hub_paths is not None:
            return hub_paths
        if exit_on_error:
            print(
                "Error: Global Hub not found. Set LLM_WIKI_HUB, ~/.config/llm-wiki/config.json, or create ~/.wiki-hub.",
                file=sys.stderr,
            )
            sys.exit(1)
        return None

    start = Path(root).expanduser().resolve() if root else Path.cwd().resolve()
    if start.is_file():
        start = start.parent

    # If root points directly to a directory containing .wiki.json
    direct_cfg = _load_wiki_config(start)
    if direct_cfg is not None:
        built = _build_paths_from_config(start, direct_cfg)
        if built.wiki_dir.is_dir():
            return built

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
        cfg = _load_wiki_config(current)
        if cfg is not None:
            built = _build_paths_from_config(current, cfg)
            if built.wiki_dir.is_dir():
                return built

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

    if exit_on_error:
        print(
            f"Error: Neither '.wiki.json', 'wiki/', nor '.ai_wiki/wiki/' found from {start}. "
            "Run 'init', pass --root <project_dir>, or use --hub.",
            file=sys.stderr,
        )
        sys.exit(1)
    return None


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
    raw_prefixes = {"raw/", ".ai_wiki/raw/"}
    try:
        cur_raw_rel = paths.raw_dir.resolve().relative_to(paths.project_root.resolve()).as_posix().rstrip("/")
        if cur_raw_rel:
            raw_prefixes.add(cur_raw_rel + "/")
    except ValueError:
        pass

    index_data = files.get("index")
    if index_data:
        for line in index_data["content"].splitlines():
            # Match backtick paths like `raw/foo/bar.jpg` or `00_inbox/foo.md`
            raw_matches: List[Tuple[str, int, int]] = []
            for match in re.finditer(r"`([^`\n]+)`", line):
                cand = _normalize_raw_relpath(match.group(1))
                if not cand or cand.endswith("/") or "*" in cand:
                    continue
                if any(cand.startswith(pref) for pref in raw_prefixes):
                    raw_matches.append((cand, match.start(), match.end()))

            for idx_m, (cand, _, end_pos) in enumerate(raw_matches):
                rec = ingested.setdefault(cand, {"source": "index.md", "sha256": None, "md5": None})
                # Scope hash search to text following this path up to the next path on the same line
                next_start = raw_matches[idx_m + 1][1] if idx_m + 1 < len(raw_matches) else len(line)
                seg = line[end_pos:next_start] if len(raw_matches) > 1 else line
                sha_m = re.search(r"sha256[:\s`]+([0-9a-fA-F]{12,64})", seg, re.IGNORECASE)
                if sha_m:
                    rec["sha256"] = sha_m.group(1).lower()
                md5_m = re.search(r"md5[:\s`]+([0-9a-fA-F]{32})", seg, re.IGNORECASE)
                if md5_m:
                    rec["md5"] = md5_m.group(1).lower()

    # 3. Optional machine-readable .manifest.json under wiki/
    manifest_json = paths.wiki_dir / ".manifest.json"
    if manifest_json.is_file():
        try:
            raw_map = json.loads(manifest_json.read_text(encoding="utf-8"))
            if isinstance(raw_map, dict):
                entries = raw_map.get("files") if isinstance(raw_map.get("files"), dict) else raw_map
                for k, v in entries.items():
                    if not isinstance(v, dict):
                        continue
                    norm = _normalize_raw_relpath(k)
                    rec = ingested.setdefault(norm, {"source": ".manifest.json", "sha256": None, "md5": None})
                    if v.get("sha256"):
                        rec["sha256"] = str(v["sha256"]).lower()
                    if v.get("md5"):
                        rec["md5"] = str(v["md5"]).lower()
                    if v.get("source"):
                        rec["source"] = str(v["source"])
        except (OSError, json.JSONDecodeError):
            pass

    return ingested


def _load_wikiignore_patterns(raw_dir: Path) -> List[str]:
    patterns: List[str] = []
    for fname in (".wikiignore", ".inboxignore"):
        ignore_file = raw_dir / fname
        if not ignore_file.is_file():
            continue
        for raw_line in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            patterns.append(line.replace("\\", "/"))
    return patterns


def _is_raw_ignored(rel_from_raw: str, name: str, patterns: Sequence[str]) -> bool:
    for pat in patterns:
        norm = pat.rstrip("/")
        if fnmatch.fnmatch(name, norm) or fnmatch.fnmatch(rel_from_raw, norm):
            return True
        # Directory prefix pattern like "tmp/" or "scratch"
        if pat.endswith("/") and (rel_from_raw == norm or rel_from_raw.startswith(norm + "/")):
            return True
        if "/" not in norm and any(fnmatch.fnmatch(part, norm) for part in rel_from_raw.split("/")):
            return True
    return False


def scan_raw_files(paths: WikiPaths) -> List[Tuple[str, Path]]:
    """Return list of (project-relative posix path, absolute Path) under raw_dir."""
    if not paths.raw_dir.is_dir():
        return []
    ignore_patterns = _load_wikiignore_patterns(paths.raw_dir)
    result: List[Tuple[str, Path]] = []
    for root, dirs, filenames in os.walk(paths.raw_dir):
        root_path = Path(root)
        kept_dirs: List[str] = []
        for d in sorted(dirs):
            if d.startswith(".") or d in IGNORED_RAW_DIRS:
                continue
            rel_dir = (root_path / d).relative_to(paths.raw_dir).as_posix()
            if ignore_patterns and _is_raw_ignored(rel_dir, d, ignore_patterns):
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for name in sorted(filenames):
            if name in IGNORED_RAW_NAMES or name.startswith(".") or name.startswith("~$"):
                continue
            full = root_path / name
            rel_from_raw = full.relative_to(paths.raw_dir).as_posix()
            if ignore_patterns and _is_raw_ignored(rel_from_raw, name, ignore_patterns):
                continue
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
    paths = resolve_wiki_paths(args.root, use_hub=getattr(args, "hub", False))
    files = scan_wiki_files(paths.wiki_dir)
    status = inspect_raw_status(paths, files)

    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 1 if (args.strict and (status["new"] or status["modified"] or status["missing"])) else 0

    if not status["raw_dir_exists"]:
        print(f"No raw directory found at {paths.raw_dir}. Nothing to ingest.")
        return 0

    print("=== Raw Source Sync Status ===")
    print(f"Raw dir : {paths.raw_dir}" + (f" (done_suffix={paths.done_suffix})" if paths.done_suffix else ""))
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
    paths = resolve_wiki_paths(args.root, use_hub=getattr(args, "hub", False))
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

    # 8. hot.md bloat check (guard cold-start token budget: lines & chars)
    max_hot_lines = getattr(args, "max_hot_lines", DEFAULT_MAX_HOT_LINES)
    max_hot_chars = getattr(args, "max_hot_chars", DEFAULT_MAX_HOT_CHARS)
    hot_content = files["hot"]["content"] if "hot" in files else ""
    hot_lines = len(hot_content.splitlines()) if hot_content else 0
    hot_chars = len(hot_content)
    hot_lines_bloat = max_hot_lines > 0 and hot_lines > max_hot_lines
    hot_chars_bloat = max_hot_chars > 0 and hot_chars > max_hot_chars
    hot_bloat = hot_lines_bloat or hot_chars_bloat

    # 9. Knowledge debt summary (Deprecated callouts & TODO placeholders, info-only)
    deprecated_hits: List[Tuple[str, int]] = []
    todo_hits: List[Tuple[str, int]] = []
    for rel_key, data in sorted(files.items()):
        if data["basename"] in ("log", "index"):
            continue
        cleaned = strip_code_blocks(data["body"])
        dep_cnt = len(re.findall(r"^\s*>\s*\[!warning\]", cleaned, re.MULTILINE | re.IGNORECASE))
        if dep_cnt:
            deprecated_hits.append((rel_key, dep_cnt))
        todo_cnt = len(re.findall(r"(\[待补充[^\]]*\]|\bTODO\b|\bFIXME\b)", cleaned))
        if todo_cnt:
            todo_hits.append((rel_key, todo_cnt))

    # 10. Raw sync summary
    raw_status = inspect_raw_status(paths, files)
    fail_on_new_raw = getattr(args, "fail_on_new_raw", False)
    n_new = len(raw_status["new"])
    n_mod = len(raw_status["modified"])
    n_mis = len(raw_status["missing"])

    # 11. Stale / Cold Memory decay audit (old + 0 incoming links + 0 search hits)
    stale_days = getattr(args, "stale_days", 90)
    fail_on_stale = getattr(args, "fail_on_stale", False)
    cold_memories: List[Tuple[str, int, int]] = []
    if stale_days > 0:
        access_map: Dict[str, int] = {}
        try:
            db_cand = _resolve_index_db_path(paths, use_hub_cache=paths.is_hub)
            if db_cand.is_file():
                sem_mod = _import_sibling("wiki_semantic")
                scope_label = "hub" if paths.is_hub else f"proj:{paths.project_root.name}"
                _, access_map = sem_mod.load_page_metadata_map(db_cand, [scope_label, "project"])
        except Exception:
            access_map = {}

        for rel_key, data in sorted(files.items()):
            if data["basename"] in SPECIAL_PAGES:
                continue
            if _page_kind(data) in ("source", "archive", "log"):
                continue
            if incoming_links.get(rel_key, 0) > 0:
                continue
            fm = data["fm"]
            ts = (
                _parse_date_str(fm.get("updated"))
                or _parse_date_str(fm.get("date"))
                or _parse_date_str(fm.get("created"))
                or datetime.fromtimestamp(data["mtime"])
            )
            age_days = (now - ts).days
            if age_days < stale_days:
                continue
            scope_prefix = "hub" if paths.is_hub else f"proj:{paths.project_root.name}"
            hits = access_map.get(f"{scope_prefix}::{rel_key}", 0) + access_map.get(f"project::{rel_key}", 0)
            if hits == 0:
                cold_memories.append((rel_key, age_days, hits))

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
        + (1 if hot_bloat else 0)
        + n_mod
        + n_mis
        + (n_new if fail_on_new_raw else 0)
        + (len(cold_memories) if fail_on_stale else 0)
    )

    if getattr(args, "json", False):
        payload = {
            "wiki_dir": str(paths.wiki_dir),
            "layout": paths.layout,
            "total_pages": len(files),
            "errors": errors,
            "warnings": warnings,
            "broken_links": [{"source": f"{s}.md", "target": t} for s, t in dead_links],
            "duplicate_pages": {b: [f"{r}.md" for r in rels] for b, rels in sorted(dup_basenames.items())},
            "duplicate_log_headers": duplicate_log_headers,
            "overview_has_snapshot": overview_has_snapshot,
            "orphans": [f"{o}.md" for o in orphans],
            "unindexed": [f"{u}.md" for u in unindexed],
            "stale_stubs": [{"page": f"{r}.md", "age_days": a, "source": s} for r, a, s in stale_stubs],
            "cold_memories": [{"page": f"{r}.md", "age_days": a, "search_hits": h} for r, a, h in cold_memories],
            "hot_lines": hot_lines,
            "max_hot_lines": max_hot_lines,
            "hot_chars": hot_chars,
            "max_hot_chars": max_hot_chars,
            "hot_bloat": hot_bloat,
            "raw_status": raw_status,
            "debt": {
                "warning_callouts": [{"page": f"{r}.md", "count": c} for r, c in deprecated_hits],
                "todos": [{"page": f"{r}.md", "count": c} for r, c in todo_hits],
            },
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if errors > 0 or (args.strict and warnings > 0):
            return 1
        return 0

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

    if hot_bloat:
        reasons = []
        if hot_lines_bloat:
            reasons.append(f"{hot_lines} lines (limit: {max_hot_lines})")
        if hot_chars_bloat:
            reasons.append(f"{hot_chars} chars (limit: {max_hot_chars})")
        print(f"\n🟡 hot.md Bloat: {', '.join(reasons)}.")
        print("  Fix: move durable details to topics/ or decisions/ and keep hot.md concise.")

    if raw_status["raw_dir_exists"]:
        if n_mod or n_mis:
            print(f"\n🟡 Raw Integrity Drift: {n_mod} modified, {n_mis} missing (run 'check-raw' for details).")
        if n_new:
            icon = "🟡" if fail_on_new_raw else "ℹ️ "
            print(f"\n{icon} Pending Raw Ingest: {n_new} new file(s) (run 'check-raw' for details).")
        if not (n_new or n_mod or n_mis):
            print(f"\n🟢 Raw Sources: {raw_status['synced']}/{raw_status['total_raw']} synced.")

    if cold_memories:
        icon = "🟡" if fail_on_stale else "ℹ️ "
        print(f"\n{icon} Cold / Stale Memory Candidates (>{stale_days}d untouched, 0 incoming links, 0 search hits):")
        for rel_key, age, hits in cold_memories[:10]:
            print(f"  - {rel_key}.md ({age}d old, hits={hits}) — consider archiving or merging")
        if len(cold_memories) > 10:
            print(f"  ... (+{len(cold_memories) - 10} more)")

    if deprecated_hits or todo_hits:
        dep_total = sum(c for _, c in deprecated_hits)
        todo_total = sum(c for _, c in todo_hits)
        parts = []
        if dep_total:
            parts.append(f"{dep_total} warning/deprecated callout(s)")
        if todo_total:
            parts.append(f"{todo_total} TODO/placeholder(s)")
        print(f"\nℹ️  Knowledge Debt: {', '.join(parts)}.")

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
        "lab": "Lab",
        "lab/sources": "Lab Sources",
        "rules": "Rules",
        "learning": "Learning",
        "career": "Career",
        "general": "General",
        "untagged": "Untagged",
    }
    return pretty.get(key.lower(), key)


def _render_index_block(content_pages: Dict[str, dict], mode: str, paths: Optional[WikiPaths] = None) -> str:
    has_subdirs = any(bool(v["category"]) for v in content_pages.values())
    use_dir = mode == "dir" or (mode == "auto" and has_subdirs)

    groups: Dict[str, List[str]] = {}
    if use_dir:
        for rel_key, data in content_pages.items():
            # Preserve nested subdirs (e.g., lab/sources) while keeping top-level dirs intact
            cat = rel_key.rsplit("/", 1)[0] if "/" in rel_key else "general"
            groups.setdefault(cat, []).append(rel_key)
        order = ["entities", "decisions", "topics", "sources", "lab", "lab/sources", "rules", "learning", "career", "general"]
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

    # Optional Hub project cards section
    if paths and paths.projects_dir and paths.projects_dir.is_dir():
        proj_cards = sorted(paths.projects_dir.glob("*/project.md"))
        if proj_cards:
            proj_rel = paths.projects_dir.relative_to(paths.project_root).as_posix()
            lines.append(f"## Projects (`{proj_rel}/*/project.md`)\n")
            for pc in proj_cards:
                fm = parse_frontmatter(pc.read_text(encoding="utf-8", errors="replace"))
                summary = str(fm.get("summary", "")).strip() or "(project card)"
                pname = pc.parent.name
                lines.append(f"- `{pname}` (`{proj_rel}/{pname}/project.md`) — {summary}")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def cmd_build_index(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root, use_hub=getattr(args, "hub", False))
    files = scan_wiki_files(paths.wiki_dir, include_archive=False)
    content_pages = {k: v for k, v in files.items() if v["basename"] not in SPECIAL_PAGES}

    generated = _render_index_block(content_pages, args.by, paths=paths)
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

_CATEGORY_TO_KIND = {
    "topics": "topic",
    "decisions": "decision",
    "entities": "entity",
    "sources": "source",
    "experiments": "experiment",
    "archive": "archive",
}

_KIND_WEIGHT = {
    "hot": 25,
    "purpose": 20,
    "overview": 18,
    "decision": 15,
    "topic": 15,
    "entity": 15,
    "experiment": 12,
    "source": 5,
    "index": 3,
    "log": 0,
    "archive": 0,
}


def _page_kind(data: dict) -> str:
    base = data["basename"]
    if base in SPECIAL_PAGES:
        return base
    cat = data["category"].lower()
    if cat in _CATEGORY_TO_KIND:
        return _CATEGORY_TO_KIND[cat]
    fm_type = data.get("type", "").lower()
    if fm_type:
        return fm_type
    return "general"


def _search_single_wiki(
    paths: WikiPaths,
    scope: str,
    patterns: Sequence[re.Pattern],
    allowed_types: Optional[Set[str]],
    exclude_log: bool,
    include_archive: bool,
) -> List[Tuple[int, str, str, str, List[Tuple[int, str]]]]:
    files = scan_wiki_files(paths.wiki_dir, include_archive=include_archive)
    results: List[Tuple[int, str, str, str, List[Tuple[int, str]]]] = []
    for rel_key, data in files.items():
        kind = _page_kind(data)
        if exclude_log and kind in ("log", "archive"):
            continue
        if allowed_types and kind not in allowed_types:
            continue

        haystack = f"{rel_key}\n{data['title']}\n{' '.join(data['tags'])}\n{' '.join(data['aliases'])}\n{data['content']}"
        if not all(p.search(haystack) for p in patterns):
            continue

        line_hits = _rank_snippet_lines(data["content"].splitlines(), patterns)

        score = min(len(line_hits), 15) + _KIND_WEIGHT.get(kind, 8)
        meta_text = f"{rel_key} {data['title']} {' '.join(data['tags'])} {' '.join(data['aliases'])}"
        if any(p.search(meta_text) for p in patterns):
            score += 10
        results.append((score, scope, rel_key, kind, line_hits))

    # Also search hub project cards if present and allowed
    if paths.projects_dir and paths.projects_dir.is_dir() and (not allowed_types or "project" in allowed_types):
        for pc in sorted(paths.projects_dir.glob("*/project.md")):
            content = pc.read_text(encoding="utf-8", errors="replace")
            rel_key = pc.relative_to(paths.project_root).as_posix()[:-3]
            if not all(p.search(f"{rel_key}\n{content}") for p in patterns):
                continue
            line_hits = _rank_snippet_lines(content.splitlines(), patterns)
            score = min(len(line_hits), 15) + 16
            results.append((score, scope, rel_key, "project", line_hits))
    return results


_INDEX_SCHEMA_VERSION = "1"
_QUERY_STOPWORDS = {
    "怎么", "怎么写", "如何", "什么", "哪些", "哪里", "为什么", "一下", "可以", "请问",
    "关于", "这个", "那个", "有没有", "需要", "应该", "的", "了", "吗", "呢", "啊", "吧",
    "how", "what", "why", "when", "where", "which", "the", "and", "for", "with", "from", "about",
}


def _discover_registered_projects(hub_paths: Optional[WikiPaths]) -> List[dict]:
    """Discover local project wikis linked via Hub 02_projects/*/project.md frontmatter source_path."""
    if not hub_paths or not hub_paths.projects_dir or not hub_paths.projects_dir.is_dir():
        return []
    discovered: List[dict] = []
    seen_roots: Set[Path] = set()
    hub_wiki_resolved = hub_paths.wiki_dir.resolve()

    for pc in sorted(hub_paths.projects_dir.glob("*/project.md")):
        project_id = pc.parent.name
        try:
            content = pc.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        fm = parse_frontmatter(content)
        raw_src = str(fm.get("source_path", "") or fm.get("path", "")).strip()
        src_path: Optional[Path] = None
        proj_paths: Optional[WikiPaths] = None
        if raw_src:
            cand = Path(raw_src).expanduser()
            if cand.is_dir():
                src_path = cand.resolve()
                if src_path not in seen_roots:
                    resolved = resolve_wiki_paths(str(src_path), exit_on_error=False)
                    if resolved and resolved.wiki_dir.resolve() != hub_wiki_resolved:
                        proj_paths = resolved
                        seen_roots.add(src_path)
        discovered.append({
            "project_id": str(fm.get("project_id", "") or project_id).strip() or project_id,
            "card_path": pc,
            "card_mtime": pc.stat().st_mtime if pc.is_file() else 0.0,
            "source_path": src_path,
            "wiki_paths": proj_paths,
            "frontmatter": fm,
        })
    return discovered


def _resolve_index_db_path(primary_paths: WikiPaths, use_hub_cache: bool = False) -> Path:
    """Return derived SQLite index path (always gitignored/cache, never inside wiki/)."""
    if use_hub_cache or primary_paths.is_hub:
        hub = resolve_hub_paths() if not primary_paths.is_hub else primary_paths
        base = hub.project_root if hub else primary_paths.project_root
        cache_dir = base / ".cache"
    else:
        cache_dir = primary_paths.project_root / ".wiki_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / "wiki_index.db"


def _init_index_db(conn: sqlite3.Connection) -> str:
    """Initialize derived SQLite schema and return active FTS5 tokenizer ('trigram' or 'unicode61')."""
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    ver_row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    tok_row = conn.execute("SELECT value FROM meta WHERE key='fts_tokenizer'").fetchone()

    if ver_row and ver_row[0] == _INDEX_SCHEMA_VERSION and tok_row:
        return tok_row[0]

    conn.execute("DROP TABLE IF EXISTS pages")
    conn.execute("DROP TABLE IF EXISTS pages_fts")
    conn.execute(
        """
        CREATE TABLE pages (
            page_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            project_id TEXT NOT NULL,
            rel_key TEXT NOT NULL,
            abs_path TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            tags TEXT NOT NULL,
            aliases TEXT NOT NULL,
            updated TEXT NOT NULL,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            is_archive INTEGER NOT NULL DEFAULT 0,
            content TEXT NOT NULL
        )
        """
    )
    tokenizer = "trigram"
    try:
        conn.execute(
            """
            CREATE VIRTUAL TABLE pages_fts USING fts5(
                page_id UNINDEXED,
                title,
                summary,
                tags,
                aliases,
                content,
                tokenize='trigram'
            )
            """
        )
    except sqlite3.OperationalError:
        tokenizer = "unicode61"
        conn.execute(
            """
            CREATE VIRTUAL TABLE pages_fts USING fts5(
                page_id UNINDEXED,
                title,
                summary,
                tags,
                aliases,
                content,
                tokenize='unicode61'
            )
            """
        )
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (_INDEX_SCHEMA_VERSION,))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('fts_tokenizer', ?)", (tokenizer,))
    conn.commit()
    return tokenizer


def _collect_index_records(targets: Sequence[Tuple[str, str, WikiPaths]], include_archive: bool = True) -> Dict[str, dict]:
    """Scan target wiki scopes into normalized page records keyed by stable page_id."""
    records: Dict[str, dict] = {}
    for scope, project_id, wpaths in targets:
        files = scan_wiki_files(wpaths.wiki_dir, include_archive=include_archive)
        for rel_key, data in files.items():
            p: Path = data["path"]
            try:
                st = p.stat()
            except OSError:
                continue
            page_id = f"{scope}::{rel_key}"
            kind = _page_kind(data)
            fm = data.get("fm", {}) or {}
            summary = data.get("summary") or extract_summary(fm, data["body"], data["title"])
            updated = str(fm.get("updated", "") or "")
            is_arch = 1 if (data.get("category", "").lower() == "archive" or kind == "archive") else 0
            records[page_id] = {
                "page_id": page_id,
                "scope": scope,
                "project_id": project_id,
                "rel_key": rel_key,
                "abs_path": str(p.resolve()),
                "kind": kind,
                "title": data["title"],
                "summary": summary,
                "tags": " ".join(data["tags"]),
                "aliases": " ".join(data["aliases"]),
                "updated": updated,
                "mtime": st.st_mtime,
                "size": st.st_size,
                "is_archive": is_arch,
                "content": data["content"],
            }
        # Include hub project cards
        if wpaths.projects_dir and wpaths.projects_dir.is_dir():
            for pc in sorted(wpaths.projects_dir.glob("*/project.md")):
                try:
                    st = pc.stat()
                    content = pc.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                rel_key = pc.relative_to(wpaths.project_root).as_posix()[:-3]
                page_id = f"{scope}::{rel_key}"
                fm = parse_frontmatter(content)
                body = get_body_without_frontmatter(content)
                h1 = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
                title = h1.group(1).strip() if h1 else pc.parent.name
                records[page_id] = {
                    "page_id": page_id,
                    "scope": scope,
                    "project_id": pc.parent.name,
                    "rel_key": rel_key,
                    "abs_path": str(pc.resolve()),
                    "kind": "project",
                    "title": title,
                    "summary": extract_summary(fm, body, title),
                    "tags": " ".join(_as_list(fm.get("tags"))),
                    "aliases": " ".join(_as_list(fm.get("aliases"))),
                    "updated": str(fm.get("updated", "") or ""),
                    "mtime": st.st_mtime,
                    "size": st.st_size,
                    "is_archive": 0,
                    "content": content,
                }
    return records


def _sync_index_db(
    db_path: Path,
    targets: Sequence[Tuple[str, str, WikiPaths]],
    rebuild: bool = False,
) -> dict:
    """Incrementally sync Markdown source files into derived SQLite FTS5 index."""
    t0 = time.perf_counter()
    if rebuild and db_path.is_file():
        try:
            db_path.unlink()
        except OSError:
            pass

    conn = sqlite3.connect(str(db_path))
    try:
        tokenizer = _init_index_db(conn)
        scopes = {s for s, _, _ in targets}
        existing: Dict[str, Tuple[float, int]] = {}
        if scopes:
            placeholders = ",".join("?" for _ in scopes)
            for pid, mt, sz in conn.execute(
                f"SELECT page_id, mtime, size FROM pages WHERE scope IN ({placeholders})",
                tuple(scopes),
            ).fetchall():
                existing[pid] = (mt, sz)

        records = _collect_index_records(targets, include_archive=True)
        to_delete = [pid for pid in existing if pid not in records]
        to_upsert = [
            rec for pid, rec in records.items()
            if pid not in existing or abs(existing[pid][0] - rec["mtime"]) > 1e-6 or existing[pid][1] != rec["size"]
        ]

        if to_delete:
            conn.executemany("DELETE FROM pages WHERE page_id = ?", [(pid,) for pid in to_delete])
            conn.executemany("DELETE FROM pages_fts WHERE page_id = ?", [(pid,) for pid in to_delete])

        if to_upsert:
            conn.executemany("DELETE FROM pages_fts WHERE page_id = ?", [(r["page_id"],) for r in to_upsert])
            conn.executemany(
                """
                INSERT OR REPLACE INTO pages(
                    page_id, scope, project_id, rel_key, abs_path, kind,
                    title, summary, tags, aliases, updated, mtime, size, is_archive, content
                ) VALUES (
                    :page_id, :scope, :project_id, :rel_key, :abs_path, :kind,
                    :title, :summary, :tags, :aliases, :updated, :mtime, :size, :is_archive, :content
                )
                """,
                to_upsert,
            )
            conn.executemany(
                """
                INSERT INTO pages_fts(page_id, title, summary, tags, aliases, content)
                VALUES (:page_id, :title, :summary, :tags, :aliases, :content)
                """,
                to_upsert,
            )

        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('last_synced', ?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),),
        )
        conn.commit()
        total_rows = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    finally:
        conn.close()

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "db_path": str(db_path),
        "tokenizer": tokenizer,
        "scopes": sorted(scopes),
        "scanned": len(records),
        "upserted": len(to_upsert),
        "deleted": len(to_delete),
        "total_indexed": total_rows,
        "elapsed_ms": elapsed_ms,
    }


def _extract_fuzzy_terms(query: str) -> List[str]:
    """Normalize query into meaningful search tokens for fuzzy fallback (CN/EN friendly)."""
    raw = [t.strip() for t in re.split(r"[\s,，。、；;：:？?！!（）()\[\]【】/]+", query) if t.strip()]
    terms: List[str] = []
    for tok in raw:
        low = tok.lower()
        if low in _QUERY_STOPWORDS:
            continue
        # Strip trailing/leading Chinese question particles (e.g. "怎么写" inside "引言怎么写")
        cleaned = re.sub(r"(怎么写|怎么做|怎么|如何|什么|哪些|一下|吗|呢|的)$", "", tok)
        cleaned = re.sub(r"^(怎么|如何|关于|请问)", "", cleaned)
        cand = cleaned.strip() if len(cleaned.strip()) >= 2 else tok
        if cand.lower() not in _QUERY_STOPWORDS and cand not in terms:
            terms.append(cand)
    return terms or [t for t in query.split() if t]


def _fts_quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def _frontmatter_line_count(lines: Sequence[str]) -> int:
    """Return 1-based line count of a leading YAML frontmatter block (0 if none)."""
    if not lines or lines[0].strip() != "---":
        return 0
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return idx + 1
    return 0


def _rank_snippet_lines(lines: Sequence[str], pats: Sequence[re.Pattern]) -> List[Tuple[int, str]]:
    """Order matching lines by query-term coverage; prefer body lines over metadata/headings."""
    fm_end = _frontmatter_line_count(lines)
    body: List[Tuple[int, int, int]] = []
    meta: List[Tuple[int, int, int]] = []
    for idx, line in enumerate(lines, 1):
        n_terms = sum(1 for pat in pats if pat.search(line))
        if not n_terms:
            continue
        heading = 1 if line.lstrip().startswith("#") else 0
        (meta if idx <= fm_end else body).append((n_terms, heading, idx))
    ranked = sorted(body, key=lambda x: (-x[0], x[1], x[2]))
    if not ranked:
        ranked = sorted(meta, key=lambda x: (-x[0], x[2]))
    out: List[Tuple[int, str]] = []
    for _, _, idx in ranked:
        snippet = lines[idx - 1].strip()
        if len(snippet) > 120:
            snippet = snippet[:117] + "..."
        out.append((idx, snippet))
    return out


def _load_index_page_lines(db_path: Path, page_id: str) -> Optional[List[str]]:
    """Load stored page content lines for snippet context windows."""
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("SELECT content FROM pages WHERE page_id = ?", (page_id,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return row[0].splitlines() if row else None


_STATUS_QUERY_RE = re.compile(
    r"(现在|今天|当前|最新|最近|本周|这周|状态|进展|进度|下一步|待办|安排|计划|"
    r"\b(now|today|current|status|latest|recent|next|progress)\b)",
    re.IGNORECASE,
)


def _is_status_query(query: str) -> bool:
    return bool(_STATUS_QUERY_RE.search(query))


def _compact_markdown_for_brief(raw: str) -> str:
    """Strip YAML frontmatter and pure quick-link sections for compact brief context."""
    lines = raw.splitlines()
    start = _frontmatter_line_count(lines)
    out: List[str] = []
    skip_level: Optional[int] = None
    for line in lines[start:]:
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            level = len(m.group(1))
            if skip_level is not None and level <= skip_level:
                skip_level = None
            if re.search(r"(快捷跳转|快速跳转|快捷链接|quick links|quick navigation)", m.group(2), re.I):
                skip_level = level
                continue
        if skip_level is not None:
            continue
        out.append(line)
    return "\n".join(out).strip()


def _query_index_db(
    db_path: Path,
    scopes: Sequence[str],
    query: str,
    allowed_types: Optional[Set[str]],
    exclude_log: bool,
    include_archive: bool,
    strict_and: bool = False,
    fuzzy: bool = False,
    kind_weights: Optional[Dict[str, float]] = None,
) -> Tuple[List[Tuple[float, str, str, str, List[Tuple[int, str]]]], bool]:
    """Query derived SQLite FTS5 index. Returns (results, used_fuzzy_fallback)."""
    if not scopes:
        return [], False
    kw = kind_weights if kind_weights is not None else _KIND_WEIGHT
    conn = sqlite3.connect(str(db_path))
    try:
        tok_row = conn.execute("SELECT value FROM meta WHERE key='fts_tokenizer'").fetchone()
        tokenizer = tok_row[0] if tok_row else "unicode61"

        def _run_pass(terms: List[str], require_all: bool) -> List[Tuple[float, str, str, str, List[Tuple[int, str]]]]:
            if not terms:
                return []
            scope_ph = ",".join("?" for _ in scopes)
            where_parts = [f"p.scope IN ({scope_ph})"]
            params: List[object] = list(scopes)

            if not include_archive:
                where_parts.append("p.is_archive = 0")
            if exclude_log:
                where_parts.append("p.kind NOT IN ('log', 'archive')")
            if allowed_types:
                t_ph = ",".join("?" for _ in allowed_types)
                where_parts.append(f"p.kind IN ({t_ph})")
                params.extend(sorted(allowed_types))

            fts_terms = [t for t in terms if len(t) >= 3] if tokenizer == "trigram" else [
                t for t in terms if re.match(r"^[A-Za-z0-9_-]{2,}$", t)
            ]
            use_fts = bool(fts_terms) and (require_all or len(fts_terms) == len(terms))

            bm25_map: Dict[str, float] = {}
            candidate_ids: Optional[Set[str]] = None
            if use_fts:
                join_op = " AND " if require_all else " OR "
                match_expr = join_op.join(_fts_quote(t) for t in fts_terms)
                try:
                    fts_rows = conn.execute(
                        "SELECT page_id, bm25(pages_fts, 0.0, 5.0, 3.0, 4.0, 3.0, 1.0) "
                        "FROM pages_fts WHERE pages_fts MATCH ?",
                        (match_expr,),
                    ).fetchall()
                    candidate_ids = set()
                    for pid, score in fts_rows:
                        candidate_ids.add(pid)
                        # bm25 in SQLite is more negative for better matches
                        bm25_map[pid] = max(0.0, min(25.0, -float(score) * 2.0))
                except sqlite3.OperationalError:
                    candidate_ids = None

            if candidate_ids is not None:
                if not candidate_ids:
                    return []
                id_ph = ",".join("?" for _ in candidate_ids)
                where_parts.append(f"p.page_id IN ({id_ph})")
                params.extend(sorted(candidate_ids))

            rows = conn.execute(
                f"SELECT p.page_id, p.scope, p.rel_key, p.kind, p.title, p.tags, p.aliases, p.content "
                f"FROM pages p WHERE {' AND '.join(where_parts)}",
                params,
            ).fetchall()

            pats = [re.compile(re.escape(t), re.IGNORECASE) for t in terms]
            out: List[Tuple[float, str, str, str, List[Tuple[int, str]]]] = []
            for pid, scope, rel_key, kind, title, tags, aliases, content in rows:
                haystack = f"{rel_key}\n{title}\n{tags}\n{aliases}\n{content}"
                matched_count = sum(1 for pat in pats if pat.search(haystack))
                if require_all and matched_count < len(pats):
                    continue
                if not require_all and matched_count == 0:
                    continue

                lines = content.splitlines()
                n_hit_lines = sum(1 for line in lines if any(pat.search(line) for pat in pats))
                line_hits = _rank_snippet_lines(lines, pats)

                coverage_bonus = (matched_count / len(pats)) * 30.0 if not require_all else 0.0
                bm25_bonus = bm25_map.get(pid, 0.0)
                score = round(min(n_hit_lines, 15) + kw.get(kind, 8) + coverage_bonus + bm25_bonus, 2)
                meta_text = f"{rel_key} {title} {tags} {aliases}"
                if any(pat.search(meta_text) for pat in pats):
                    score += 10.0
                out.append((score, scope, rel_key, kind, line_hits))
            return out

        raw_terms = [t for t in query.split() if t]
        if not fuzzy:
            exact = _run_pass(raw_terms, require_all=True)
            if exact or strict_and:
                return exact, False

        fuzzy_terms = _extract_fuzzy_terms(query)
        soft = _run_pass(fuzzy_terms, require_all=False)
        return soft, True
    finally:
        conn.close()


# ── Cross-Agent Session Radar (Read-Only: Antigravity / Codex / Claude Code) ─

def _parse_iso_to_ts(val: object) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        v = float(val)
        return v / 1000.0 if v > 1e12 else v
    s = str(val).strip()
    if not s:
        return 0.0
    try:
        # Handle trailing Z or +00:00
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.timestamp()
    except ValueError:
        return 0.0


def _decode_workspace_uris(raw: object) -> List[str]:
    if not raw:
        return []
    items: List[str] = []
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    items = [str(x) for x in parsed]
            except json.JSONDecodeError:
                items = [s]
        else:
            items = [s]
    paths: List[str] = []
    for item in items:
        if item.startswith("file://"):
            p = urllib.parse.unquote(urllib.parse.urlparse(item).path)
            paths.append(p.rstrip("/"))
        elif item.startswith("/"):
            paths.append(item.rstrip("/"))
    return paths


def _collect_agent_sessions(days: int = 14) -> List[dict]:
    """Read recent top-level sessions from Antigravity, Codex, and Claude Code (strictly read-only)."""
    cutoff_ts = (datetime.now() - timedelta(days=days)).timestamp()
    sessions: List[dict] = []

    # 1. Antigravity
    agy_db = Path(os.environ.get("LLM_WIKI_AGY_DB", "~/.gemini/antigravity/conversation_summaries.db")).expanduser()
    if agy_db.is_file():
        try:
            conn = sqlite3.connect(f"file:{agy_db}?mode=ro", uri=True)
            rows = conn.execute(
                """
                SELECT conversation_id, title, preview, workspace_uris, step_count, last_modified_time
                FROM conversation_summaries
                WHERE parent_conversation_id IS NULL OR parent_conversation_id = ''
                ORDER BY last_modified_time DESC
                LIMIT 300
                """
            ).fetchall()
            conn.close()
            for cid, title, preview, ws_uris, step_count, lmt in rows:
                ts = _parse_iso_to_ts(lmt)
                if ts < cutoff_ts:
                    continue
                ws_list = _decode_workspace_uris(ws_uris)
                sessions.append({
                    "agent": "antigravity",
                    "session_id": str(cid),
                    "title": (title or preview or "(untitled)").strip().replace("\n", " ")[:90],
                    "preview": (preview or "").strip().replace("\n", " ")[:140],
                    "cwds": ws_list,
                    "updated_ts": ts,
                    "updated_str": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"),
                    "metric": f"{step_count or 0} steps",
                })
        except sqlite3.Error:
            pass

    # 2. Codex
    codex_db = Path(os.environ.get("LLM_WIKI_CODEX_DB", "~/.codex/state_5.sqlite")).expanduser()
    if codex_db.is_file():
        try:
            conn = sqlite3.connect(f"file:{codex_db}?mode=ro", uri=True)
            rows = conn.execute(
                """
                SELECT id, cwd, title, first_user_message, updated_at, tokens_used
                FROM threads
                WHERE updated_at >= ? AND (attached_thread_parent_id IS NULL OR attached_thread_parent_id = '')
                ORDER BY updated_at DESC
                LIMIT 300
                """,
                (int(cutoff_ts),),
            ).fetchall()
            conn.close()
            for tid, cwd, title, fum, ua, tok in rows:
                ts = _parse_iso_to_ts(ua)
                if ts < cutoff_ts:
                    continue
                title_clean = (title or fum or "(untitled)").strip().replace("\n", " ")[:90]
                tok_m = f"{(tok or 0)/1_000_000:.1f}M tok" if (tok or 0) >= 1_000_000 else f"{(tok or 0)//1000}k tok"
                sessions.append({
                    "agent": "codex",
                    "session_id": str(tid),
                    "title": title_clean,
                    "preview": (fum or "").strip().replace("\n", " ")[:140],
                    "cwds": [str(cwd).rstrip("/")] if cwd else [],
                    "updated_ts": ts,
                    "updated_str": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"),
                    "metric": tok_m,
                })
        except sqlite3.Error:
            pass

    # 3. Claude Code
    claude_dir = Path(os.environ.get("LLM_WIKI_CLAUDE_DIR", "~/.claude/projects")).expanduser()
    if claude_dir.is_dir():
        for jp in claude_dir.rglob("*.jsonl"):
            if "subagents" in jp.parts:
                continue
            try:
                st = jp.stat()
            except OSError:
                continue
            if st.st_mtime < cutoff_ts:
                continue
            cwd_val = ""
            first_msg = ""
            try:
                with jp.open("r", encoding="utf-8", errors="ignore") as f:
                    for _ in range(40):
                        line = f.readline()
                        if not line:
                            break
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not cwd_val and isinstance(obj.get("cwd"), str):
                            cwd_val = obj["cwd"].rstrip("/")
                        if not first_msg and obj.get("type") == "user":
                            msg = obj.get("message")
                            if isinstance(msg, dict):
                                c = msg.get("content")
                                if isinstance(c, str) and c.strip():
                                    first_msg = c.strip().replace("\n", " ")[:90]
                                elif isinstance(c, list):
                                    for blk in c:
                                        if isinstance(blk, dict) and isinstance(blk.get("text"), str) and blk["text"].strip():
                                            first_msg = blk["text"].strip().replace("\n", " ")[:90]
                                            break
                        if cwd_val and first_msg:
                            break
            except OSError:
                continue
            sessions.append({
                "agent": "claude",
                "session_id": jp.stem,
                "title": first_msg or jp.stem[:40],
                "preview": first_msg,
                "cwds": [cwd_val] if cwd_val else [],
                "updated_ts": st.st_mtime,
                "updated_str": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "metric": f"{st.st_size // 1024} KB",
            })

    sessions.sort(key=lambda s: -s["updated_ts"])
    return sessions


def _path_matches_root(cand_cwd: str, project_root: Path) -> bool:
    if not cand_cwd:
        return False
    try:
        c = Path(cand_cwd).resolve()
        r = project_root.resolve()
        return c == r or r in c.parents
    except OSError:
        return cand_cwd.rstrip("/") == str(project_root).rstrip("/")


def _search_agent_sessions(query: str, days: int = 30, limit: int = 6) -> List[dict]:
    terms = _extract_fuzzy_terms(query)
    if not terms:
        return []
    pats = [re.compile(re.escape(t), re.IGNORECASE) for t in terms]
    hits: List[Tuple[int, float, dict]] = []
    for sess in _collect_agent_sessions(days=days):
        hay = f"{sess['title']}\n{sess['preview']}\n{' '.join(sess['cwds'])}"
        cnt = sum(1 for p in pats if p.search(hay))
        if cnt > 0:
            hits.append((cnt, sess["updated_ts"], sess))
    hits.sort(key=lambda x: (-x[0], -x[1]))
    return [h[2] for h in hits[:limit]]


def _resolve_search_targets(args: argparse.Namespace) -> Tuple[List[Tuple[str, str, WikiPaths]], bool]:
    """Build (scope, project_id, WikiPaths) target list for index/search."""
    use_hub = getattr(args, "hub", False)
    with_hub = getattr(args, "with_hub", False)
    all_projects = getattr(args, "all_projects", False)
    project_filter = getattr(args, "project", None)

    targets: List[Tuple[str, str, WikiPaths]] = []
    seen_wikis: Set[Path] = set()
    use_hub_cache = False

    def _add(scope: str, project_id: str, wpaths: WikiPaths) -> None:
        key = wpaths.wiki_dir.resolve()
        if key not in seen_wikis:
            seen_wikis.add(key)
            targets.append((scope, project_id, wpaths))

    if all_projects or project_filter:
        hub_paths = resolve_wiki_paths(args.root, use_hub=True) if use_hub else resolve_hub_paths()
        if hub_paths is None:
            hub_paths = resolve_wiki_paths(args.root)
        use_hub_cache = hub_paths.is_hub
        _add("hub", "hub", hub_paths)
        for proj in _discover_registered_projects(hub_paths):
            if project_filter and proj["project_id"] != project_filter:
                continue
            if proj["wiki_paths"]:
                _add(f"proj:{proj['project_id']}", proj["project_id"], proj["wiki_paths"])
        if project_filter and len(targets) == 1:
            # Also try if cwd is that project
            local = resolve_wiki_paths(args.root, exit_on_error=False)
            if local and local.wiki_dir.resolve() not in seen_wikis:
                _add(f"proj:{project_filter}", project_filter, local)
        return targets, use_hub_cache

    if use_hub:
        hub_paths = resolve_wiki_paths(args.root, use_hub=True)
        _add("hub", "hub", hub_paths)
        return targets, True

    proj_paths = resolve_wiki_paths(args.root)
    _add("project", proj_paths.project_root.name, proj_paths)
    if with_hub:
        hub_paths = resolve_hub_paths()
        if hub_paths and hub_paths.wiki_dir.resolve() != proj_paths.wiki_dir.resolve():
            _add("hub", "hub", hub_paths)
            use_hub_cache = True
    return targets, use_hub_cache


def cmd_index(args: argparse.Namespace) -> int:
    targets, use_hub_cache = _resolve_search_targets(args)
    if not targets:
        print("Error: No wiki targets found to index.", file=sys.stderr)
        return 1
    db_path = _resolve_index_db_path(targets[0][2], use_hub_cache=use_hub_cache or getattr(args, "all_projects", False))
    rebuild = getattr(args, "rebuild", False)
    stats = _sync_index_db(db_path, targets, rebuild=rebuild)

    want_semantic = getattr(args, "semantic", False)
    no_semantic = getattr(args, "no_semantic", False)
    embed_model = getattr(args, "embed_model", None)
    scopes = [s for s, _, _ in targets]

    sem_stats: Optional[dict] = None
    if not no_semantic:
        sem_mod = _import_sibling("wiki_semantic")
        should_sync_sem = want_semantic or (
            sem_mod.is_semantic_available() and sem_mod.has_semantic_chunks(db_path, scopes)
        )
        if should_sync_sem:
            sem_stats = sem_mod.sync_semantic_chunks(
                db_path, scopes, model_name=embed_model, rebuild=rebuild
            )
            stats["semantic"] = sem_stats
            if want_semantic and not sem_stats.get("enabled"):
                if getattr(args, "json", False):
                    print(json.dumps(stats, ensure_ascii=False, indent=2))
                else:
                    print(f"Warning: {sem_stats.get('reason')}", file=sys.stderr)
                return 1

    if getattr(args, "json", False):
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    print("=== Derived SQLite FTS5 Index Synced ===")
    print(f"DB Path   : {stats['db_path']}")
    print(f"Tokenizer : {stats['tokenizer']}")
    print(f"Scopes    : {', '.join(stats['scopes'])}")
    print(
        f"Pages     : {stats['scanned']} scanned "
        f"(upserted={stats['upserted']}, deleted={stats['deleted']}, total_in_db={stats['total_indexed']})"
    )
    if sem_stats and sem_stats.get("enabled"):
        print(
            f"Semantic  : model={sem_stats['model']} | embedded={sem_stats['embedded_chunks']}, "
            f"reused={sem_stats['reused_chunks']}, deleted={sem_stats['deleted_chunks']}, "
            f"total_chunks={sem_stats['total_chunks']} ({sem_stats['elapsed_ms']} ms)"
        )
    print(f"Elapsed   : {stats['elapsed_ms']} ms")
    return 0


def cmd_catchup(args: argparse.Namespace) -> int:
    use_hub = getattr(args, "hub", False)
    project_filter = getattr(args, "project", None)
    days = getattr(args, "days", 14)
    max_items = getattr(args, "max_items", 5)

    monitored: List[dict] = []
    if use_hub or project_filter:
        hub_paths = resolve_wiki_paths(args.root, use_hub=True)
        for proj in _discover_registered_projects(hub_paths):
            if project_filter and proj["project_id"] != project_filter:
                continue
            if proj["source_path"] is None:
                continue
            hot_p = proj["wiki_paths"].wiki_dir / "hot.md" if proj["wiki_paths"] else None
            hot_mtime = hot_p.stat().st_mtime if (hot_p and hot_p.is_file()) else 0.0
            monitored.append({
                "project_id": proj["project_id"],
                "root": proj["source_path"],
                "hot_path": str(hot_p) if hot_p else "",
                "hot_mtime": hot_mtime,
                "card_mtime": proj["card_mtime"],
            })
    else:
        local = resolve_wiki_paths(args.root, exit_on_error=False)
        if local and not local.is_hub:
            hot_p = local.wiki_dir / "hot.md"
            monitored.append({
                "project_id": local.project_root.name,
                "root": local.project_root,
                "hot_path": str(hot_p) if hot_p.is_file() else "",
                "hot_mtime": hot_p.stat().st_mtime if hot_p.is_file() else 0.0,
                "card_mtime": 0.0,
            })
        else:
            hub_paths = resolve_wiki_paths(args.root, use_hub=True)
            for proj in _discover_registered_projects(hub_paths):
                if proj["source_path"] is None:
                    continue
                hot_p = proj["wiki_paths"].wiki_dir / "hot.md" if proj["wiki_paths"] else None
                monitored.append({
                    "project_id": proj["project_id"],
                    "root": proj["source_path"],
                    "hot_path": str(hot_p) if hot_p else "",
                    "hot_mtime": hot_p.stat().st_mtime if (hot_p and hot_p.is_file()) else 0.0,
                    "card_mtime": proj["card_mtime"],
                })

    sessions = _collect_agent_sessions(days=days)
    project_reports: List[dict] = []
    claimed_ids: Set[str] = set()

    for m in monitored:
        newer: List[dict] = []
        for s in sessions:
            if any(_path_matches_root(c, m["root"]) for c in s["cwds"]):
                claimed_ids.add(f"{s['agent']}:{s['session_id']}")
                if s["updated_ts"] > m["hot_mtime"] + 60:
                    newer.append(s)
        drift_hours = round((m["card_mtime"] - m["hot_mtime"]) / 3600.0, 1) if (m["card_mtime"] and m["hot_mtime"]) else 0.0
        project_reports.append({
            "project_id": m["project_id"],
            "root": str(m["root"]),
            "hot_updated": datetime.fromtimestamp(m["hot_mtime"]).strftime("%Y-%m-%d %H:%M") if m["hot_mtime"] else "none",
            "card_updated": datetime.fromtimestamp(m["card_mtime"]).strftime("%Y-%m-%d %H:%M") if m["card_mtime"] else "none",
            "drift_hours": drift_hours,
            "pending_sessions_count": len(newer),
            "pending_sessions": newer[:max_items],
        })

    # Group unclaimed high-activity cwds
    unclaimed_by_cwd: Dict[str, List[dict]] = {}
    if not project_filter:
        for s in sessions:
            key_id = f"{s['agent']}:{s['session_id']}"
            if key_id in claimed_ids:
                continue
            cwd_label = s["cwds"][0] if s["cwds"] else "(no-workspace)"
            unclaimed_by_cwd.setdefault(cwd_label, []).append(s)
    unclaimed_summary = [
        {"cwd": k, "count": len(v), "latest": v[0]["updated_str"], "sample_title": v[0]["title"]}
        for k, v in sorted(unclaimed_by_cwd.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:6]
        if len(v) >= 2
    ]

    if getattr(args, "json", False):
        print(json.dumps({
            "days": days,
            "total_sessions_scanned": len(sessions),
            "projects": project_reports,
            "unclaimed_hot_workspaces": unclaimed_summary,
        }, ensure_ascii=False, indent=2))
        return 0

    lines: List[str] = [
        f"=== Cross-Agent Session Catchup Radar (last {days}d, scanned={len(sessions)} sessions) ==="
    ]
    any_pending = False
    for rep in project_reports:
        drift_tag = ""
        if abs(rep["drift_hours"]) >= 12.0:
            drift_tag = f" | ⚠️ Hub card vs hot.md drift: {rep['drift_hours']:+.0f}h (card={rep['card_updated']})"
        lines.append(
            f"\n[{rep['project_id']}] hot.md={rep['hot_updated']} | newer_sessions={rep['pending_sessions_count']}{drift_tag}"
        )
        if rep["pending_sessions"]:
            any_pending = True
            for s in rep["pending_sessions"]:
                lines.append(f"  - [{s['agent']:11s}] {s['updated_str']} ({s['metric']}) {s['title']}")
            if rep["pending_sessions_count"] > len(rep["pending_sessions"]):
                lines.append(f"  ... (+{rep['pending_sessions_count'] - len(rep['pending_sessions'])} more)")
        else:
            lines.append("  (synced — no newer agent sessions since hot.md)")

    if unclaimed_summary:
        lines.append("\n[Unregistered active workspaces (>=2 sessions)]")
        for u in unclaimed_summary:
            lines.append(f"  - {u['cwd']} ({u['count']} sessions, latest={u['latest']}): {u['sample_title']}")

    if not any_pending and not project_reports:
        lines.append("No registered projects found. Check 02_projects/*/project.md source_path.")

    out = "\n".join(lines)
    max_chars = getattr(args, "max_chars", 3500)
    if max_chars > 0 and len(out) > max_chars:
        out = out[:max_chars].rstrip() + "\n... [truncated; pass --project <id> or --max-chars 0]"
    print(out)
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    allowed_types: Optional[Set[str]] = None
    type_arg = getattr(args, "type", None)
    if type_arg:
        allowed_types = {t.strip().lower() for t in type_arg.split(",") if t.strip()}
    exclude_log = getattr(args, "exclude_log", False)
    include_archive = getattr(args, "include_archive", False)
    strict_and = getattr(args, "strict_and", False)
    fuzzy = getattr(args, "fuzzy", False)
    max_results = getattr(args, "max_results", 5)
    search_mode = getattr(args, "mode", "auto")
    min_sim = getattr(args, "min_sim", 0.45)
    exclude_hot = getattr(args, "exclude_hot", False)
    include_hot = getattr(args, "include_hot", False)
    context_radius = max(0, int(getattr(args, "context", 1)))
    max_chars = int(getattr(args, "max_chars", 6000) or 0)

    # hot.md is live state already delivered by brief/today; keep its strong boost only
    # for status-style questions, otherwise let durable entities/topics outrank it.
    kind_weights = dict(_KIND_WEIGHT)
    if not (include_hot or _is_status_query(args.query)):
        kind_weights["hot"] = 8

    if not args.query.strip():
        print("Empty search query.", file=sys.stderr)
        return 1

    targets, use_hub_cache = _resolve_search_targets(args)
    results: List[Tuple[float, str, str, str, List[Tuple[int, str]]]] = []
    score_details: Dict[str, dict] = {}
    used_fuzzy = False
    semantic_model = ""
    engine = "regex"
    db_path: Optional[Path] = None

    if args.regex or args.case_sensitive:
        flags = 0 if args.case_sensitive else re.IGNORECASE
        if args.regex:
            try:
                patterns = [re.compile(args.query, flags)]
            except re.error as exc:
                print(f"Invalid regex: {exc}", file=sys.stderr)
                return 1
        else:
            terms = [t for t in args.query.split() if t]
            patterns = [re.compile(re.escape(t), flags) for t in terms]
        for scope, _, wpaths in targets:
            results.extend(
                _search_single_wiki(
                    wpaths, scope, patterns, allowed_types, exclude_log, include_archive
                )
            )
    else:
        scopes = [s for s, _, _ in targets]
        db_path = _resolve_index_db_path(
            targets[0][2], use_hub_cache=use_hub_cache or getattr(args, "all_projects", False)
        )
        _sync_index_db(db_path, targets, rebuild=False)
        sem_mod = _import_sibling("wiki_semantic")

        lex_results: List[Tuple[float, str, str, str, List[Tuple[int, str]]]] = []
        if search_mode != "semantic":
            lex_results, used_fuzzy = _query_index_db(
                db_path,
                scopes,
                args.query,
                allowed_types,
                exclude_log,
                include_archive,
                strict_and=strict_and,
                fuzzy=fuzzy,
                kind_weights=kind_weights,
            )

        sem_results: List[dict] = []
        can_use_sem = (
            search_mode in ("auto", "hybrid", "semantic")
            and sem_mod.is_semantic_available()
        )
        if can_use_sem:
            if search_mode in ("hybrid", "semantic") and not sem_mod.has_semantic_chunks(db_path, scopes):
                sem_mod.sync_semantic_chunks(db_path, scopes)
            if sem_mod.has_semantic_chunks(db_path, scopes):
                sem_results, semantic_model = sem_mod.query_semantic_db(
                    db_path,
                    scopes,
                    args.query,
                    allowed_types,
                    exclude_log,
                    include_archive,
                    min_sim=min_sim,
                )

        mtimes, access_counts = sem_mod.load_page_metadata_map(db_path, scopes)
        if search_mode == "semantic":
            engine = "semantic-only"
            results, score_details = sem_mod.fuse_hybrid_results(
                [], sem_results, mtimes, access_counts, kind_weights
            )
        elif sem_results and search_mode != "fts":
            engine = "hybrid-fts5+semantic"
            results, score_details = sem_mod.fuse_hybrid_results(
                lex_results, sem_results, mtimes, access_counts, kind_weights
            )
        else:
            engine = "sqlite-fts5"
            # Apply gentle recency & access boost to lexical results as well
            boosted: List[Tuple[float, str, str, str, List[Tuple[int, str]]]] = []
            for sc, scope, rel_key, kind, hits in lex_results:
                pid = f"{scope}::{rel_key}"
                rec = sem_mod.recency_factor(mtimes.get(pid, 0.0))
                acc = sem_mod.access_factor(access_counts.get(pid, 0))
                boosted.append((round(sc * rec * acc, 2), scope, rel_key, kind, hits))
                score_details[pid] = {
                    "recency_factor": rec,
                    "access_factor": acc,
                }
            results = boosted

    results.sort(key=lambda r: (-r[0], r[1], r[2]))
    if exclude_hot:
        results = [r for r in results if r[3] != "hot"]
    total_found = len(results)
    if max_results > 0:
        results = results[:max_results]
    multi_scope = len(targets) > 1

    # Record lightweight access counters for returned pages (powers stale memory audit)
    if db_path is not None and results:
        try:
            sem_mod = _import_sibling("wiki_semantic")
            sem_mod.record_page_access(db_path, [f"{sc}::{rk}" for _, sc, rk, _, _ in results[:10]])
        except Exception:
            pass

    session_hits: List[dict] = []
    if getattr(args, "include_sessions", False):
        session_hits = _search_agent_sessions(args.query, days=30, limit=6)

    if getattr(args, "json", False):
        payload: dict = {
            "query": args.query,
            "engine": engine,
            "semantic_model": semantic_model or None,
            "fuzzy_fallback": used_fuzzy,
            "count": len(results),
            "total_count": total_found,
            "results": [
                {
                    "scope": scope,
                    "page": rel_key,
                    "kind": kind,
                    "score": score,
                    "score_detail": score_details.get(f"{scope}::{rel_key}"),
                    "matches": [{"line": ln, "snippet": sn} for ln, sn in hits[: args.max_snippets]],
                    "total_matches": len(hits),
                }
                for score, scope, rel_key, kind, hits in results
            ],
        }
        if getattr(args, "include_sessions", False):
            payload["sessions"] = session_hits
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    mode_note = " [fuzzy fallback]" if used_fuzzy else ""
    sem_note = f", model={semantic_model}" if semantic_model else ""
    out_lines: List[str] = [
        f"=== Search Results for '{args.query}' ({len(results)}/{total_found} page(s), engine={engine}{sem_note}){mode_note} ==="
    ]
    page_lines_cache: Dict[str, Optional[List[str]]] = {}

    def _get_page_lines(scope_name: str, rel_key_name: str) -> Optional[List[str]]:
        if db_path is None or context_radius <= 0:
            return None
        pid = f"{scope_name}::{rel_key_name}"
        if pid not in page_lines_cache:
            page_lines_cache[pid] = _load_index_page_lines(db_path, pid)
        return page_lines_cache[pid]

    for _, scope, rel_key, _, hits in results:
        prefix = f"[{scope}] " if multi_scope else ""
        detail = score_details.get(f"{scope}::{rel_key}", {})
        sim_tag = f" [sim={detail['sem_sim']:.2f}]" if detail.get("sem_sim") is not None else ""
        out_lines.append(f"- {prefix}[[{rel_key}]]{sim_tag} ({len(hits)} match(es))")
        content_lines = _get_page_lines(scope, rel_key)
        printed_lines: Set[int] = set()
        for lineno, snippet in hits[: args.max_snippets]:
            printed_any = False
            if content_lines is not None:
                fm_end = _frontmatter_line_count(content_lines)
                start = max(fm_end + 1, lineno - context_radius)
                end = min(len(content_lines), lineno + context_radius)
                for ln in range(start, end + 1):
                    if ln in printed_lines:
                        continue
                    raw_line = content_lines[ln - 1].strip()
                    if not raw_line:
                        continue
                    text = raw_line if len(raw_line) <= 120 else raw_line[:117] + "..."
                    out_lines.append(f"    L{ln}: {text}")
                    printed_lines.add(ln)
                    printed_any = True
            if not printed_any and lineno not in printed_lines:
                out_lines.append(f"    L{lineno}: {snippet}")
                printed_lines.add(lineno)
        if len(hits) > args.max_snippets:
            out_lines.append(f"    ... (+{len(hits) - args.max_snippets} more)")
    if session_hits:
        out_lines.append(f"\n--- Matching Agent Sessions ({len(session_hits)}, last 30d) ---")
        for s in session_hits:
            cwd_tag = Path(s["cwds"][0]).name if s["cwds"] else "-"
            out_lines.append(f"- [{s['agent']:11s}] {s['updated_str']} [{cwd_tag}] {s['title']}")
    text_out = "\n".join(out_lines)
    if max_chars > 0 and len(text_out) > max_chars:
        text_out = text_out[:max_chars].rstrip() + f"\n... [truncated at {max_chars} chars; pass --max-chars 0 for full output]"
    print(text_out)
    return 0


# ── Commands: consolidate & proposals (v3.2 Safe Background Consolidation) ───

def _resolve_consolidation_context(args: argparse.Namespace) -> Tuple[Path, Dict[str, Path], str, str, Path, Optional[Path]]:
    """Return (proposals_dir, scope_to_wiki_dir, default_scope, project_id, project_root, hub_root)."""
    hub_paths = resolve_hub_paths()
    hub_root = hub_paths.project_root if hub_paths else None
    scope_map: Dict[str, Path] = {}
    if hub_paths:
        scope_map["hub"] = hub_paths.wiki_dir
        for proj in _discover_registered_projects(hub_paths):
            if proj["wiki_paths"]:
                scope_map[f"proj:{proj['project_id']}"] = proj["wiki_paths"].wiki_dir

    use_hub = getattr(args, "hub", False)
    proj_filter = getattr(args, "project", None)
    if proj_filter and hub_paths:
        for proj in _discover_registered_projects(hub_paths):
            if proj["project_id"] == proj_filter and proj["source_path"]:
                wpaths = proj["wiki_paths"] or resolve_wiki_paths(str(proj["source_path"]), exit_on_error=False)
                if wpaths:
                    scope_map[f"proj:{proj_filter}"] = wpaths.wiki_dir
                cache_base = hub_paths.project_root / ".cache"
                return cache_base / "proposals", scope_map, f"proj:{proj_filter}", proj_filter, proj["source_path"], hub_root

    if use_hub and hub_paths:
        return hub_paths.project_root / ".cache" / "proposals", scope_map, "hub", "hub", hub_paths.project_root, hub_root

    local = resolve_wiki_paths(args.root, exit_on_error=False)
    if local and not local.is_hub:
        pid = local.project_root.name
        scope_map["project"] = local.wiki_dir
        scope_map[f"proj:{pid}"] = local.wiki_dir
        cache_base = (hub_paths.project_root / ".cache") if hub_paths else (local.project_root / ".wiki_cache")
        return cache_base / "proposals", scope_map, f"proj:{pid}", pid, local.project_root, hub_root

    if hub_paths:
        return hub_paths.project_root / ".cache" / "proposals", scope_map, "hub", "hub", hub_paths.project_root, hub_root

    fallback = resolve_wiki_paths(args.root)
    scope_map["project"] = fallback.wiki_dir
    return fallback.project_root / ".wiki_cache" / "proposals", scope_map, "project", fallback.project_root.name, fallback.project_root, hub_root


def cmd_consolidate(args: argparse.Namespace) -> int:
    cons = _import_sibling("wiki_consolidate")
    proposals_dir, scope_map, default_scope, project_id, project_root, hub_root = _resolve_consolidation_context(args)
    proposals_dir.mkdir(parents=True, exist_ok=True)
    pending_file = cons.resolve_pending_distill_path(hub_root)

    # Mode 1: Submit a structured ADD/UPDATE/CONFLICT proposal from JSON file or stdin ('-')
    submit_src = getattr(args, "submit", None)
    if submit_src:
        raw_text = sys.stdin.read() if submit_src == "-" else Path(submit_src).read_text(encoding="utf-8")
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            print(f"Error: Invalid proposal JSON: {exc}", file=sys.stderr)
            return 1
        raw_items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(raw_items, list):
            print("Error: Proposal JSON must contain an 'items' list.", file=sys.stderr)
            return 1
        validated = cons.validate_proposal_items(
            raw_items,
            scope_map,
            default_scope=default_scope,
            max_hot_lines=DEFAULT_MAX_HOT_LINES,
            max_hot_chars=DEFAULT_MAX_HOT_CHARS,
        )
        now_tag = datetime.now().strftime("%Y%m%d-%H%M%S")
        pid = (data.get("proposal_id") if isinstance(data, dict) else None) or f"{now_tag}_{project_id}"
        summary = (data.get("summary") if isinstance(data, dict) else "") or f"Submitted consolidation proposal for {project_id}"
        proposal = {
            "proposal_id": pid,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "project_id": project_id,
            "project_root": str(project_root.resolve()),
            "mode": "submitted",
            "status": "pending",
            "summary": summary,
            "items": validated,
        }
        jpath, mpath = cons.save_proposal(proposals_dir, proposal)
        if getattr(args, "json", False):
            print(json.dumps({"proposal": proposal, "json_path": str(jpath), "md_path": str(mpath)}, ensure_ascii=False, indent=2))
        else:
            conflicts = sum(1 for i in validated if i["action"] == "CONFLICT")
            print(f"📥 Saved consolidation proposal `{pid}` ({len(validated)} item(s), conflicts={conflicts})")
            print(f"   Preview: {mpath}")
            print(f"   Review : wiki_helper.py proposals show {pid}")
        return 0

    # Gather live pending signals (Stop-hook queue + cross-agent sessions + git status)
    days = getattr(args, "days", 14)
    target_wdir = scope_map.get(default_scope) or scope_map.get("hub")
    hot_path = (target_wdir / "hot.md") if target_wdir else None
    hot_content = hot_path.read_text(encoding="utf-8", errors="replace") if (hot_path and hot_path.is_file()) else ""
    hot_mtime = hot_path.stat().st_mtime if (hot_path and hot_path.is_file()) else 0.0

    sessions = _collect_agent_sessions(days=days)
    newer_sessions = [
        s for s in sessions
        if any(_path_matches_root(c, project_root) for c in s["cwds"])
        and s["updated_ts"] > hot_mtime + 60
    ]
    pending_distill = cons.load_pending_distill(pending_file, project_root=project_root if project_id != "hub" else None)
    git_status = cons.collect_git_diff_summary(project_root) if project_id != "hub" else []

    signals = {
        "sessions": newer_sessions[:8],
        "pending_distill": pending_distill[-10:],
        "git_status": git_status,
    }

    # Build compact evergreen target snapshots for LLM/Agent extraction
    evergreen_targets: List[dict] = []
    if target_wdir and target_wdir.is_dir():
        if hot_content:
            evergreen_targets.append({
                "page": "hot",
                "outline": cons.extract_page_outline(hot_content),
                "excerpt": hot_content[:2500],
            })
        for sub in ("topics", "decisions"):
            sdir = target_wdir / sub
            if sdir.is_dir():
                for md in sorted(sdir.glob("*.md"))[:6]:
                    txt = md.read_text(encoding="utf-8", errors="replace")
                    evergreen_targets.append({
                        "page": f"{sub}/{md.stem}",
                        "outline": cons.extract_page_outline(txt),
                    })

    packet = {
        "project_id": project_id,
        "project_root": str(project_root.resolve()),
        "target_scope": default_scope,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "signals": signals,
        "evergreen_targets": evergreen_targets,
    }

    # Mode 2: Output compact Consolidation Packet for main Agent / Subagent (zero extra API cost)
    if getattr(args, "pack", False):
        if getattr(args, "json", False):
            print(json.dumps(packet, ensure_ascii=False, indent=2))
        else:
            print(f"=== Consolidation Packet: {project_id} ===")
            print(f"Newer Sessions  : {len(signals['sessions'])}")
            for s in signals["sessions"][:5]:
                prev = str(s.get("preview") or "").strip().replace("\n", " ")
                prev_note = f" — {prev[:110]}" if prev and prev != str(s.get("title") or "").strip() else ""
                sid = str(s.get("session_id") or "")[:12]
                print(f"  - [{s['agent']}] {s['updated_str']} {s['title']}{prev_note} (id={sid})")
            print(f"Pending Distill : {len(signals['pending_distill'])} record(s)")
            for r in signals["pending_distill"][-3:]:
                print(f"  - {r.get('time')} files={r.get('changed_files')}")
            if git_status:
                print(f"Git Status      : {len(git_status)} changed path(s)")
            print(f"Target Pages    : {', '.join(t['page'] for t in evergreen_targets)}")
            print("\nNext: use `--pack --json` for full evidence; submit JSON via `wiki_helper.py consolidate --submit -`")
        return 0

    # Mode 3: Draft or optional --llm background proposal creation
    if not (signals["sessions"] or signals["pending_distill"] or signals["git_status"]):
        if getattr(args, "json", False):
            print(json.dumps({"created": False, "reason": "No pending signals detected.", "project_id": project_id}, ensure_ascii=False, indent=2))
        elif not getattr(args, "background", False):
            print(f"✅ No pending signals to consolidate for `{project_id}`.")
        return 0

    fp = cons.compute_signal_fingerprint(project_id, signals)
    existing_prop = cons.find_existing_by_fingerprint(proposals_dir, fp)
    if existing_prop:
        if getattr(args, "json", False):
            print(json.dumps({"created": False, "deduplicated": True, "proposal_id": existing_prop["proposal_id"]}, ensure_ascii=False, indent=2))
        elif not getattr(args, "background", False):
            print(f"ℹ️  Matching pending proposal already exists: `{existing_prop['proposal_id']}`")
        return 0

    mode_used = "draft"
    raw_items: Optional[List[dict]] = None
    llm_note = ""
    if getattr(args, "llm", False):
        raw_items, llm_note = cons.extract_items_via_llm(packet)
        if raw_items is not None:
            mode_used = "llm-background"
    if raw_items is None:
        raw_items = cons.build_draft_items_from_signals(project_id, default_scope, signals, hot_content)

    validated = cons.validate_proposal_items(
        raw_items,
        scope_map,
        default_scope=default_scope,
        max_hot_lines=DEFAULT_MAX_HOT_LINES,
        max_hot_chars=DEFAULT_MAX_HOT_CHARS,
    )
    now_tag = datetime.now().strftime("%Y%m%d-%H%M%S")
    pid = f"{now_tag}_{project_id}"
    proposal = {
        "proposal_id": pid,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "project_id": project_id,
        "project_root": str(project_root.resolve()),
        "fingerprint": fp,
        "mode": mode_used,
        "status": "pending",
        "summary": f"Auto-captured {len(signals['sessions'])} session(s) & {len(signals['pending_distill'])} hook event(s) for {project_id}",
        "llm_note": llm_note,
        "items": validated,
    }
    jpath, mpath = cons.save_proposal(proposals_dir, proposal)
    if getattr(args, "json", False):
        print(json.dumps({"created": True, "proposal": proposal, "json_path": str(jpath), "md_path": str(mpath)}, ensure_ascii=False, indent=2))
    elif not getattr(args, "background", False):
        print(f"📝 Created consolidation proposal `{pid}` (mode={mode_used}, items={len(validated)})")
        if llm_note:
            print(f"   Note   : {llm_note} (fell back to deterministic draft)")
        print(f"   Preview: {mpath}")
        print(f"   Apply  : wiki_helper.py proposals apply {pid} --dry-run")
    return 0


def cmd_proposals(args: argparse.Namespace) -> int:
    cons = _import_sibling("wiki_consolidate")
    proposals_dir, _, _, _, _, hub_root = _resolve_consolidation_context(args)
    action = args.proposal_action

    if action == "list":
        items = cons.list_proposals(proposals_dir, status_filter=getattr(args, "status", "pending"))
        if getattr(args, "json", False):
            print(json.dumps({"proposals_dir": str(proposals_dir), "count": len(items), "proposals": items}, ensure_ascii=False, indent=2))
            return 0
        print(f"=== Consolidation Proposals ({len(items)}, status={getattr(args, 'status', 'pending')}) ===")
        if not items:
            print("  None.")
            return 0
        for p in items:
            counts: Dict[str, int] = {}
            for it in p.get("items", []):
                counts[it["action"]] = counts.get(it["action"], 0) + 1
            stat_str = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "empty"
            print(f"- `{p['proposal_id']}` [{p['status']}] ({p.get('project_id', '-')}, {p['created_at']}): {stat_str}")
            if p.get("summary"):
                print(f"    {p['summary']}")
        return 0

    pid = getattr(args, "proposal_id", None)
    if not pid:
        print(f"Error: proposal_id is required for `proposals {action}`.", file=sys.stderr)
        return 1

    if action == "show":
        prop = cons.load_proposal(proposals_dir, pid)
        if prop is None:
            print(f"Error: Proposal '{pid}' not found in {proposals_dir}", file=sys.stderr)
            return 1
        if getattr(args, "json", False):
            print(json.dumps(prop, ensure_ascii=False, indent=2))
        else:
            print(cons.render_proposal_markdown(prop))
        return 0

    if action == "reject":
        res = cons.reject_proposal(
            proposals_dir,
            pid,
            item_ids=getattr(args, "item", None) or None,
            reason=getattr(args, "reason", ""),
        )
        if getattr(args, "json", False):
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if not res.get("ok"):
                print(f"Error: {res.get('error')}", file=sys.stderr)
                return 1
            print(f"🗑️  Rejected {res['rejected_count']} item(s) in `{pid}` (status={res['proposal_status']})")
        return 0 if res.get("ok") else 1

    if action == "apply":
        res = cons.apply_proposal(
            proposals_dir,
            pid,
            item_ids=getattr(args, "item", None) or None,
            dry_run=getattr(args, "dry_run", False),
            force_conflict=getattr(args, "force_conflict", False),
        )
        if not res.get("ok"):
            if getattr(args, "json", False):
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(f"Error: {res.get('error')}", file=sys.stderr)
            return 1

        # Post-apply hygiene: append log distill + clear pending_distill markers
        if not getattr(args, "dry_run", False) and res["applied"]:
            proj_root_str = res.get("project_root", "")
            if proj_root_str:
                pending_file = cons.resolve_pending_distill_path(hub_root)
                cons.clear_pending_distill(pending_file, Path(proj_root_str))
            try:
                log_root = proj_root_str if (proj_root_str and res.get("project_id") != "hub") else None
                log_args = argparse.Namespace(
                    root=log_root,
                    hub=(res.get("project_id") == "hub"),
                    op="distill",
                    title=f"Apply consolidation proposal {pid}",
                    files=[Path(f).name for f in res["modified_files"]],
                    source=f"proposal:{pid}",
                    summary=f"Applied {len(res['applied'])} item(s) safely via proposal queue.",
                    time=None,
                    quiet=getattr(args, "json", False),
                )
                cmd_log(log_args)
            except Exception:
                pass

        if getattr(args, "json", False):
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            prefix = "[DRY-RUN] " if res["dry_run"] else ""
            print(f"✅ {prefix}Applied {len(res['applied'])} item(s) from `{pid}` (status={res['proposal_status']})")
            for a in res["applied"]:
                print(f"  - [{a['action']}] {a['item_id']} → {a['target_page']}.md")
            if res["blocked_conflicts"]:
                print(f"🔴 Blocked {len(res['blocked_conflicts'])} CONFLICT item(s) (pass --force-conflict after manual verification):")
                for c in res["blocked_conflicts"]:
                    print(f"  - {c['item_id']} ({c['target_page']}.md): {'; '.join(c['warnings'])}")
        return 0

    print(f"Error: Unknown proposals action '{action}'", file=sys.stderr)
    return 1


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
    paths = resolve_wiki_paths(args.root, use_hub=getattr(args, "hub", False))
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


# ── Command: log ──────────────────────────────────────────────────────────────

def cmd_log(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root, use_hub=getattr(args, "hub", False))
    log_path = paths.wiki_dir / "log.md"
    ts = args.time or datetime.now().strftime("%Y-%m-%d %H:%M")

    entry_lines = [f"## [{ts}] {args.op} | {args.title.strip()}"]
    if args.source:
        entry_lines.append(f"- **Source**: {args.source.strip()}")
    if args.files:
        flat_files: List[str] = []
        for item in args.files:
            for part in item.split(","):
                p = part.strip()
                if p:
                    flat_files.append(p)
        if flat_files:
            entry_lines.append(f"- **Files**: {', '.join(flat_files)}")
    if args.summary:
        entry_lines.append(f"- **Summary**: {args.summary.strip()}")
    new_entry = "\n".join(entry_lines)

    if log_path.is_file():
        header_lines, entries = _parse_log_sections(log_path.read_text(encoding="utf-8"))
        if not header_lines:
            header_lines = ["# Knowledge Base Log", "", "> Append-only operation log (newest-first)."]
    else:
        header_lines = ["# Knowledge Base Log", "", "> Append-only operation log (newest-first)."]
        entries = []

    # Avoid exact-header duplicates if retried in the same minute with the same title
    first_line = entry_lines[0].strip()
    entries = [e for e in entries if e.splitlines()[0].strip() != first_line]
    entries.insert(0, new_entry)

    header_text = "\n".join(header_lines).rstrip()
    body_text = "\n\n".join(entries)
    log_path.write_text(f"{header_text}\n\n{body_text}\n", encoding="utf-8")
    if not getattr(args, "quiet", False):
        print(f"📝 Logged → {log_path} ({first_line})")
    return 0


# ── Command: mark-ingested ────────────────────────────────────────────────────

def _resolve_raw_target(paths: WikiPaths, raw_arg: str) -> Tuple[str, Path]:
    candidates = [
        (paths.project_root / raw_arg),
        (paths.raw_dir / raw_arg),
        Path(raw_arg).expanduser(),
    ]
    for cand in candidates:
        resolved = cand.resolve()
        if resolved.is_file():
            try:
                rel = resolved.relative_to(paths.project_root.resolve()).as_posix()
            except ValueError:
                rel = _normalize_raw_relpath(raw_arg)
            return rel, resolved
    raise FileNotFoundError(f"Raw file not found: {raw_arg}")


def _apply_done_suffix(path: Path, suffix: str) -> Path:
    if not suffix or path.stem.endswith(suffix):
        return path
    return path.with_name(f"{path.stem}{suffix}{path.suffix}")


def _render_manifest_table_from_dict(manifest: Dict[str, dict]) -> str:
    if not manifest:
        return "_No ingested files yet._"
    lines = [
        "| Raw File | Digest | Date | Source |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for rel, meta in sorted(manifest.items()):
        sha12 = str(meta.get("sha256", ""))[:12]
        note = str(meta.get("note", "")).strip()
        note_col = f"`sha256:{sha12}`" + (f"（{note}）" if note else "")
        dt = str(meta.get("ingested_at", "-"))
        src = str(meta.get("source", "-")).strip()
        src_link = src if src.startswith("[[") else f"[[{src}]]"
        lines.append(f"| `{rel}` | {note_col} | {dt} | {src_link} |")
    return "\n".join(lines)


def _update_index_manifest_table(
    index_path: Path,
    records: List[Tuple[str, str, str, str, str]],
    full_manifest: Optional[Dict[str, dict]] = None,
) -> bool:
    """Idempotently upsert rows into index.md's Manifest block or trailing markdown table."""
    if not index_path.is_file():
        return False
    raw_text = index_path.read_text(encoding="utf-8")

    # Prefer explicit MANIFEST markers if present
    if MANIFEST_START in raw_text and MANIFEST_END in raw_text and full_manifest is not None:
        table_md = _render_manifest_table_from_dict(full_manifest)
        block = f"{MANIFEST_START}\n{table_md}\n{MANIFEST_END}"
        pattern = re.compile(re.escape(MANIFEST_START) + r".*?" + re.escape(MANIFEST_END), re.DOTALL)
        index_path.write_text(pattern.sub(lambda _: block, raw_text, count=1), encoding="utf-8")
        return True

    lines = raw_text.splitlines()

    # Locate the last markdown table separator (typical manifest table at bottom of index.md)
    sep_idx: Optional[int] = None
    for idx, line in enumerate(lines):
        if re.match(r"^\s*\|[\s:\-|]+\|\s*$", line) and line.count("|") >= 4:
            sep_idx = idx
    if sep_idx is None:
        return False

    # Find end of that table
    table_end = sep_idx + 1
    while table_end < len(lines) and lines[table_end].lstrip().startswith("|"):
        table_end += 1

    # Upsert each record
    for rel, sha12, note, date_str, source_link in records:
        note_col = f"`sha256:{sha12}`" + (f"（{note}）" if note else "")
        row = f"| `{rel}` | {note_col} | {date_str} | {source_link} |"
        replaced = False
        for i in range(sep_idx + 1, table_end):
            if f"`{rel}`" in lines[i]:
                lines[i] = row
                replaced = True
                break
        if not replaced:
            lines.insert(table_end, row)
            table_end += 1

    index_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def cmd_mark_ingested(args: argparse.Namespace) -> int:
    paths = resolve_wiki_paths(args.root, use_hub=getattr(args, "hub", False))
    manifest_path = paths.wiki_dir / ".manifest.json"

    manifest: Dict[str, dict] = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                entries = loaded.get("files") if isinstance(loaded.get("files"), dict) else loaded
                manifest = {k: v for k, v in entries.items() if isinstance(v, dict)}
        except (OSError, json.JSONDecodeError):
            manifest = {}

    source_clean = args.source.strip().removeprefix("[[").removesuffix("]]")
    if source_clean.endswith(".md"):
        source_clean = source_clean[:-3]
    source_link = f"[[{source_clean}]]"
    date_str = args.date or datetime.now().strftime("%Y-%m-%d")
    note = (args.note or "").strip()

    explicit_suffix = getattr(args, "done_suffix", None)
    no_rename = getattr(args, "no_rename", False)
    effective_suffix = "" if no_rename else (explicit_suffix if explicit_suffix is not None else paths.done_suffix)

    table_records: List[Tuple[str, str, str, str, str]] = []
    renamed_log: List[Tuple[str, str]] = []
    for raw_arg in args.raw_paths:
        try:
            old_rel, full = _resolve_raw_target(paths, raw_arg)
        except FileNotFoundError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        rel = old_rel
        if effective_suffix:
            target = _apply_done_suffix(full, effective_suffix)
            if target != full:
                if target.exists():
                    print(f"Error: Rename target already exists: {target}", file=sys.stderr)
                    return 1
                full.rename(target)
                full = target
                try:
                    rel = full.resolve().relative_to(paths.project_root.resolve()).as_posix()
                except ValueError:
                    rel = full.name
                manifest.pop(old_rel, None)
                renamed_log.append((old_rel, rel))

        sha256, md5 = compute_file_hashes(full)
        manifest[rel] = {
            "sha256": sha256,
            "sha256_short": sha256[:12],
            "md5": md5,
            "size": full.stat().st_size,
            "ingested_at": date_str,
            "source": source_clean,
            **({"note": note} if note else {}),
        }
        table_records.append((rel, sha256[:12], note, date_str, source_link))

    ordered_manifest = {k: manifest[k] for k in sorted(manifest.keys())}
    manifest_path.write_text(json.dumps(ordered_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    table_updated = False
    if not args.no_index_table:
        table_updated = _update_index_manifest_table(
            paths.wiki_dir / "index.md", table_records, full_manifest=ordered_manifest
        )

    print(f"✅ Recorded {len(table_records)} raw file(s) in {manifest_path.name}" + (" and index.md." if table_updated else "."))
    for old_r, new_r in renamed_log:
        print(f"  ↪ renamed: {old_r} -> {new_r}")
    for rel, sha12, _, _, src in table_records:
        print(f"  - {rel} (sha256:{sha12}) -> {src}")
    return 0


# ── Command: brief & today ────────────────────────────────────────────────────

def _strip_manifest_section(index_text: str) -> str:
    """Trim verbose Raw Manifest tables from index.md for compact cold-start output."""
    if MANIFEST_START in index_text and MANIFEST_END in index_text:
        index_text = re.sub(
            re.escape(MANIFEST_START) + r".*?" + re.escape(MANIFEST_END),
            "_(manifest omitted in brief)_",
            index_text,
            flags=re.DOTALL,
        )
    lines = index_text.splitlines()
    out: List[str] = []
    for line in lines:
        if re.match(r"^##\s+.*(Ingested Raw Manifest|已摄入原始文件清单|已消化原件清单)", line, re.IGNORECASE):
            break
        out.append(line)
    return "\n".join(out).rstrip()


def _collect_brief_bundle(paths: WikiPaths) -> dict:
    files = scan_wiki_files(paths.wiki_dir, include_archive=False)
    raw_status = inspect_raw_status(paths, files)

    purpose_text = paths.purpose_path.read_text(encoding="utf-8", errors="replace").strip() if paths.purpose_path.is_file() else ""
    hot_text = files["hot"]["content"].strip() if "hot" in files else ""
    index_raw = files["index"]["content"].strip() if "index" in files else ""
    index_compact = _strip_manifest_section(index_raw) if index_raw else ""

    hot_lines = len(hot_text.splitlines()) if hot_text else 0
    warning_count = sum(
        len(re.findall(r"^\s*>\s*\[!warning\]", strip_code_blocks(d["body"]), re.MULTILINE | re.IGNORECASE))
        for d in files.values()
        if d["basename"] not in ("log", "index")
    )

    meta = {
        "project_root": str(paths.project_root),
        "wiki_dir": str(paths.wiki_dir),
        "layout": paths.layout,
        "total_pages": len(files),
        "hot_lines": hot_lines,
        "warning_callouts": warning_count,
        "raw_synced": raw_status["synced"],
        "raw_total": raw_status["total_raw"],
        "raw_new": len(raw_status["new"]),
        "raw_modified": len(raw_status["modified"]),
        "raw_missing": len(raw_status["missing"]),
    }
    return {
        "meta": meta,
        "raw_status": raw_status,
        "purpose": purpose_text,
        "hot": hot_text,
        "index": index_compact,
    }


def cmd_brief(args: argparse.Namespace) -> int:
    use_hub = getattr(args, "hub", False)
    with_hub = getattr(args, "with_hub", False)
    compact = getattr(args, "compact", False)
    project_card_id = getattr(args, "project", None)

    paths = resolve_wiki_paths(args.root, use_hub=use_hub)
    bundle = _collect_brief_bundle(paths)

    hub_bundle = None
    if with_hub and not use_hub:
        hub_paths = resolve_hub_paths()
        if hub_paths and hub_paths.wiki_dir.resolve() != paths.wiki_dir.resolve():
            hub_bundle = _collect_brief_bundle(hub_paths)

    project_card_text = ""
    linked_project_hot = ""
    linked_drift_note = ""
    if project_card_id:
        search_roots = [paths]
        if hub_bundle:
            hp = resolve_hub_paths()
            if hp:
                search_roots.append(hp)
        found_card: Optional[Path] = None
        for cand_paths in search_roots:
            if cand_paths.projects_dir:
                cand = cand_paths.projects_dir / project_card_id / "project.md"
                if cand.is_file():
                    found_card = cand
                    break
        if found_card is None:
            print(f"Error: Project card '{project_card_id}' not found.", file=sys.stderr)
            return 1
        project_card_text = found_card.read_text(encoding="utf-8", errors="replace").strip()
        fm_card = parse_frontmatter(project_card_text)
        raw_src = str(fm_card.get("source_path", "") or fm_card.get("path", "")).strip()
        if raw_src:
            src_dir = Path(raw_src).expanduser()
            if src_dir.is_dir():
                lp = resolve_wiki_paths(str(src_dir), exit_on_error=False)
                if lp and (lp.wiki_dir / "hot.md").is_file() and lp.wiki_dir.resolve() != paths.wiki_dir.resolve():
                    lhot = lp.wiki_dir / "hot.md"
                    linked_project_hot = lhot.read_text(encoding="utf-8", errors="replace").strip()
                    card_mt = found_card.stat().st_mtime
                    hot_mt = lhot.stat().st_mtime
                    if abs(card_mt - hot_mt) >= 12 * 3600:
                        linked_drift_note = (
                            f"[drift notice: project.md={datetime.fromtimestamp(card_mt).strftime('%Y-%m-%d %H:%M')} "
                            f"vs local wiki/hot.md={datetime.fromtimestamp(hot_mt).strftime('%Y-%m-%d %H:%M')}]"
                        )

    if args.json:
        payload = {
            "meta": bundle["meta"],
            "compact": compact,
            "hot": bundle["hot"],
            "raw_new_paths": [item["path"] for item in bundle["raw_status"]["new"]],
        }
        if not compact:
            payload["purpose"] = bundle["purpose"]
            payload["index"] = bundle["index"]
        if hub_bundle is not None:
            hub_payload = {
                "meta": hub_bundle["meta"],
                "hot": hub_bundle["hot"],
            }
            if not compact:
                hub_payload["purpose"] = hub_bundle["purpose"]
                hub_payload["index"] = hub_bundle["index"]
            payload["hub"] = hub_payload
        if project_card_text:
            card_obj: dict = {"id": project_card_id, "content": project_card_text}
            if linked_project_hot:
                card_obj["linked_hot"] = linked_project_hot
            if linked_drift_note:
                card_obj["drift_notice"] = linked_drift_note
            payload["project_card"] = card_obj
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    meta = bundle["meta"]
    raw_status = bundle["raw_status"]
    sections: List[str] = []

    if hub_bundle is not None:
        hmeta = hub_bundle["meta"]
        sections.append("=== Global Hub Context (Cross-Project Shared Layer) ===")
        sections.append(
            f"Hub   : {hmeta['project_root']} (pages={hmeta['total_pages']}, hot_lines={hmeta['hot_lines']}, "
            f"inbox_new={hmeta['raw_new']})"
        )
        if hub_bundle["hot"]:
            hub_hot = _compact_markdown_for_brief(hub_bundle["hot"]) if compact else hub_bundle["hot"]
            sections.append("\n--- [Hub] hot.md ---\n" + hub_hot)
        if not compact and hub_bundle["index"]:
            sections.append("\n--- [Hub] index.md (navigation) ---\n" + hub_bundle["index"])
        sections.append("\n" + "=" * 60 + "\n")

    sections.extend([
        "=== LLM Project Wiki Cold-Start Brief ===",
        f"Root  : {paths.project_root} (layout={paths.layout}, pages={meta['total_pages']}, hot_lines={meta['hot_lines']})",
    ])
    if raw_status["raw_dir_exists"]:
        sections.append(
            f"Raw   : {raw_status['synced']}/{raw_status['total_raw']} synced "
            f"(new={len(raw_status['new'])}, modified={len(raw_status['modified'])}, missing={len(raw_status['missing'])})"
        )
    if meta["warning_callouts"]:
        sections.append(f"Notes : {meta['warning_callouts']} [!warning] deprecated/conflict callout(s) across wiki")

    if not compact and bundle["purpose"]:
        sections.append("\n--- purpose.md ---\n" + bundle["purpose"])
    if bundle["hot"]:
        hot_text = _compact_markdown_for_brief(bundle["hot"]) if compact else bundle["hot"]
        sections.append("\n--- hot.md ---\n" + hot_text)
    if not compact and bundle["index"]:
        sections.append("\n--- index.md (navigation) ---\n" + bundle["index"])
    if compact:
        sections.append("\n[compact mode: purpose.md & index.md omitted; drop --compact or run 'search' for full navigation]")
    if project_card_text:
        sections.append(f"\n--- project.md ({project_card_id}) ---\n" + project_card_text)
        if linked_drift_note:
            sections.append(linked_drift_note)
        if linked_project_hot:
            sections.append(f"\n--- [Linked Project] {project_card_id}/wiki/hot.md ---\n" + linked_project_hot)

    output = "\n".join(sections)
    max_chars = args.max_chars
    if max_chars > 0 and len(output) > max_chars:
        omitted = len(output) - max_chars
        output = output[:max_chars].rstrip() + f"\n\n... [truncated {omitted} chars; pass --max-chars 0 for full brief]"
    print(output)
    return 0


def cmd_today(args: argparse.Namespace) -> int:
    use_hub = getattr(args, "hub", False)
    if use_hub:
        paths = resolve_wiki_paths(args.root, use_hub=True)
    else:
        paths = resolve_wiki_paths(args.root, exit_on_error=False)
        if paths is None:
            paths = resolve_wiki_paths(None, use_hub=True)

    files = scan_wiki_files(paths.wiki_dir, include_archive=False)
    raw_status = inspect_raw_status(paths, files)
    hot_text = files["hot"]["content"].strip() if "hot" in files else ""

    if getattr(args, "json", False):
        payload = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "root": str(paths.project_root),
            "is_hub": paths.is_hub,
            "inbox_new": len(raw_status["new"]),
            "inbox_modified": len(raw_status["modified"]),
            "inbox_synced": raw_status["synced"],
            "new_files": [x["path"] for x in raw_status["new"]],
            "hot": hot_text,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"=== Today Snapshot ({datetime.now().strftime('%Y-%m-%d %H:%M')}) ===")
    print(f"Root  : {paths.project_root}")
    if raw_status["raw_dir_exists"]:
        print(
            f"Inbox : new={len(raw_status['new'])} | modified={len(raw_status['modified'])} | "
            f"synced={raw_status['synced']}/{raw_status['total_raw']}"
        )
        if raw_status["new"]:
            for item in raw_status["new"][:10]:
                print(f"  - [NEW] {item['path']}")
    print("")
    if hot_text:
        print(hot_text)
    else:
        print("(No hot.md found)")
    return 0


# ── Command: init ─────────────────────────────────────────────────────────────

def _build_rules_snippet(layout: str, lang: str) -> str:
    wiki_prefix = "wiki" if layout == "visible" else ".ai_wiki/wiki"
    purpose_path = f"{wiki_prefix}/purpose.md" if layout == "visible" else ".ai_wiki/purpose.md"
    if lang == "zh":
        return (
            f"{RULES_BLOCK_START}\n"
            "## 项目知识库（LLM Project Wiki）\n\n"
            f"- **新会话必读**：开始任务前先读 `{purpose_path}`、`{wiki_prefix}/hot.md` 与 `{wiki_prefix}/index.md`（或运行 `wiki_helper.py brief` 一键加载），按索引按需查阅相关页，不盲目重读 `raw/` 原件。\n"
            f"- **单一事实源与收尾沉淀**：一类知识只维护在一个权威页（实时指标/状态仅存 `hot.md`，其他页用 `[[wikilink]]` 引用）；任务收尾前若产出新结论、架构决策或实验里程碑，及时 `distill` 并用 `wiki_helper.py log` 记入 `log.md`，冲突标 `> [!warning]`。\n"
            f"- **原始资料层**：`raw/` 严格只读不可变；放入新素材后按 `llm-project-wiki` 技能分批执行增量 `ingest`，并用 `wiki_helper.py mark-ingested` 写入哈希 Manifest。\n"
            f"{RULES_BLOCK_END}"
        )
    return (
        f"{RULES_BLOCK_START}\n"
        "## Project Memory (LLM Project Wiki)\n\n"
        f"- **Session Start**: Before coding or analysis, read `{purpose_path}`, `{wiki_prefix}/hot.md`, and `{wiki_prefix}/index.md` (or run `wiki_helper.py brief`); open topic pages on demand instead of re-reading `raw/`.\n"
        f"- **SSOT & Distillation**: Keep each fact in one canonical page (live metrics exclusively in `hot.md`; link elsewhere via `[[wikilink]]`). Before finishing a milestone or decision, `distill` updates and append via `wiki_helper.py log`; mark superseded claims with `> [!warning]`.\n"
        f"- **Immutable Raw Layer**: Treat `raw/` as strictly read-only; run incremental `ingest` via the `llm-project-wiki` skill and record hashes with `wiki_helper.py mark-ingested`.\n"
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


def _resolve_template_root() -> Path:
    script_dir = Path(__file__).resolve().parent
    candidates = [
        (script_dir / ".." / "templates").resolve(),
        (script_dir / "templates").resolve(),
        (Path(sys.prefix) / "share" / "llm-project-wiki" / "templates").resolve(),
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[0]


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

    template_root = _resolve_template_root()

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
        description="LLM Project Wiki v3.2 CLI — dual-layer memory (Project Wiki + Global Hub): brief, today, lint, log, mark-ingested, index, search (hybrid FTS5 + offline semantic), consolidate, proposals, catchup, archive, check-raw, and init.",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="Project root (or wiki directory). Defaults to upward auto-detection from cwd.",
    )
    parser.add_argument(
        "--hub",
        action="store_true",
        help="Operate directly on Global Hub (LLM_WIKI_HUB > ~/.config/llm-wiki/config.json > ~/.wiki-hub).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_brief = sub.add_parser("brief", help="Output one-shot cold-start context (purpose + hot + compact index + raw summary)")
    p_brief.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Load Global Hub brief directly")
    p_brief.add_argument("--with-hub", action="store_true", help="Prepend Global Hub shared context before current project brief")
    p_brief.add_argument("--compact", action="store_true", help="Lightweight mode: omit purpose.md and index.md, output metadata + hot.md only")
    p_brief.add_argument("--project", default=None, help="Append isolated project card (<projects_dir>/<id>/project.md)")
    p_brief.add_argument("--max-chars", type=int, default=12000, help="Character budget for brief output (0 = unlimited, default: 12000)")
    p_brief.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_today = sub.add_parser("today", help="Show current hot.md priorities and pending inbox/raw count (defaults to Hub if outside a project)")
    p_today.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Target Global Hub")
    p_today.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_lint = sub.add_parser("lint", help="Check broken links, orphans, unindexed pages, log headers, stubs, hot bloat, and raw integrity")
    p_lint.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Lint Global Hub")
    p_lint.add_argument("--strict", action="store_true", help="Exit with code 1 on warnings as well as errors")
    p_lint.add_argument("--fail-on-new-raw", action="store_true", help="Treat un-ingested raw/inbox files as warnings (instead of info)")
    p_lint.add_argument("--max-hot-lines", type=int, default=DEFAULT_MAX_HOT_LINES, help=f"Warn when hot.md exceeds N lines (0 = disable, default: {DEFAULT_MAX_HOT_LINES})")
    p_lint.add_argument("--max-hot-chars", type=int, default=DEFAULT_MAX_HOT_CHARS, help=f"Warn when hot.md exceeds N chars (0 = disable, default: {DEFAULT_MAX_HOT_CHARS})")
    p_lint.add_argument("--stale-days", type=int, default=90, help="Flag cold/stale topic pages untouched for N days with 0 links & 0 search hits (0 = disable, default: 90)")
    p_lint.add_argument("--fail-on-stale", action="store_true", help="Treat cold/stale memory candidates as warnings (instead of info)")
    p_lint.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_raw = sub.add_parser("check-raw", help="Compare raw/inbox files against ingested manifest & sources/*.md")
    p_raw.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Check Global Hub inbox/raw")
    p_raw.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_raw.add_argument("--strict", action="store_true", help="Exit with code 1 if any unsynced/modified/missing raw file exists")

    p_mark = sub.add_parser("mark-ingested", help="Optionally rename with done_suffix, compute SHA256/MD5, and record in .manifest.json (and index.md)")
    p_mark.add_argument("raw_paths", nargs="+", help="One or more raw/inbox file paths (relative to root or raw_dir)")
    p_mark.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Target Global Hub")
    p_mark.add_argument("--source", required=True, help="Compiled source page name (e.g. 2026-12-07_meeting)")
    p_mark.add_argument("--note", default="", help="Optional short note for the manifest entry")
    p_mark.add_argument("--date", default=None, help="Ingested date YYYY-MM-DD (default: today)")
    p_mark.add_argument("--done-suffix", default=None, help="Rename file stem with suffix (e.g. '--done') before hashing; overrides .wiki.json done_suffix")
    p_mark.add_argument("--no-rename", action="store_true", help="Skip renaming even when .wiki.json sets done_suffix")
    p_mark.add_argument("--no-index-table", action="store_true", help="Only update .manifest.json without touching index.md")

    p_log = sub.add_parser("log", help="Atomically prepend a timestamped operation entry to log.md")
    p_log.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Target Global Hub")
    p_log.add_argument("op", choices=["distill", "ingest", "query", "lint", "archive", "promote", "init"], help="Operation type")
    p_log.add_argument("title", help="Concise one-line entry title")
    p_log.add_argument("--files", action="append", default=[], help="Affected wiki/code files (repeatable or comma-separated)")
    p_log.add_argument("--source", default="", help="Optional source reference")
    p_log.add_argument("--summary", default="", help="Optional 1-2 sentence summary of changes")
    p_log.add_argument("--time", default=None, help="Explicit timestamp 'YYYY-MM-DD HH:MM' (default: now)")

    p_idx = sub.add_parser("build-index", help="Safely update index.md (preserves content outside AUTO-INDEX markers)")
    p_idx.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Target Global Hub")
    p_idx.add_argument("--by", choices=["auto", "dir", "tag"], default="auto", help="Grouping strategy (default: auto)")
    p_idx.add_argument("--stdout", action="store_true", help="Print generated index block without writing")
    p_idx.add_argument("--force", action="store_true", help="Overwrite existing index.md even without markers")

    p_search = sub.add_parser("search", help="Search pages via derived SQLite FTS5 trigram index (or regex), with cross-project & session support")
    p_search.add_argument("query", help="Search query (multi-term FTS5 + fuzzy CN/EN fallback, or regex with --regex)")
    p_search.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Search Global Hub only")
    p_search.add_argument("--with-hub", action="store_true", help="Search both current project wiki and Global Hub")
    p_search.add_argument("--all-projects", action="store_true", help="Search Global Hub + all local project wikis linked in 02_projects/*/project.md")
    p_search.add_argument("--project", default=None, help="Search Global Hub + one specific registered project ID")
    p_search.add_argument("--include-sessions", action="store_true", help="Also search recent Antigravity/Codex/Claude session titles & previews (read-only)")
    p_search.add_argument("--fuzzy", action="store_true", help="Force OR + stopword-stripped fuzzy retrieval even on multi-term queries")
    p_search.add_argument("--strict-and", action="store_true", help="Disable fuzzy fallback when strict AND returns 0 results")
    p_search.add_argument("-r", "--regex", action="store_true", help="Treat query as a regular expression")
    p_search.add_argument("-s", "--case-sensitive", action="store_true", help="Case-sensitive match")
    p_search.add_argument("--type", default=None, help="Filter by page kind (comma-separated: hot,topic,decision,entity,source,project,log)")
    p_search.add_argument("--exclude-log", action="store_true", help="Exclude log.md and archive/ from search results")
    p_search.add_argument("--include-archive", action="store_true", help="Also search archive/")
    p_search.add_argument("--mode", choices=["auto", "hybrid", "fts", "semantic"], default="auto", help="Retrieval engine: auto (hybrid if vectors exist else fts), hybrid, fts, or semantic")
    p_search.add_argument("--min-sim", type=float, default=0.45, help="Minimum cosine similarity threshold for semantic hits (default: 0.45)")
    p_search.add_argument("--max-results", type=int, default=5, help="Cap returned pages (default: 5; 0 = unlimited)")
    p_search.add_argument("--max-snippets", type=int, default=2, help="Max matching lines shown per page (default: 2)")
    p_search.add_argument("--context", type=int, default=1, help="Context lines printed around each hit line (default: 1; 0 = hit line only)")
    p_search.add_argument("--max-chars", type=int, default=6000, help="Character budget for text output (default: 6000; 0 = unlimited)")
    p_search.add_argument("--exclude-hot", action="store_true", help="Drop hot.md pages from results")
    p_search.add_argument("--include-hot", action="store_true", help="Keep full hot.md priority even for non-status queries")
    p_search.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_dbidx = sub.add_parser("index", help="Build or incrementally sync the derived SQLite FTS5 + optional offline semantic index")
    p_dbidx.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Index Global Hub")
    p_dbidx.add_argument("--with-hub", action="store_true", help="Index current project + Global Hub")
    p_dbidx.add_argument("--all-projects", action="store_true", help="Index Global Hub + all registered local project wikis")
    p_dbidx.add_argument("--project", default=None, help="Index Global Hub + one specific registered project ID")
    p_dbidx.add_argument("--semantic", action="store_true", help="Build/sync local offline dense embeddings (requires fastembed)")
    p_dbidx.add_argument("--no-semantic", action="store_true", help="Skip semantic chunk sync even if embeddings exist")
    p_dbidx.add_argument("--embed-model", default=None, help="Override local embedding model (default: BAAI/bge-small-zh-v1.5)")
    p_dbidx.add_argument("--rebuild", action="store_true", help="Drop and rebuild the derived SQLite index from scratch")
    p_dbidx.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_cons = sub.add_parser("consolidate", help="Collect un-distilled signals and create safe ADD/UPDATE/CONFLICT consolidation proposals")
    p_cons.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Target Global Hub")
    p_cons.add_argument("--project", default=None, help="Target one registered project ID")
    p_cons.add_argument("--days", type=int, default=14, help="Session lookback window in days (default: 14)")
    p_cons.add_argument("--pack", action="store_true", help="Print compact consolidation packet for Agent/Subagent extraction (no proposal written)")
    p_cons.add_argument("--draft", action="store_true", help="Create deterministic zero-API draft proposal in .cache/proposals/")
    p_cons.add_argument("--llm", action="store_true", help="Use configured local/HTTP OpenAI-compatible LLM for extraction (falls back to draft)")
    p_cons.add_argument("--submit", default=None, help="Submit structured proposal JSON from file path or '-' (stdin) with conflict & budget validation")
    p_cons.add_argument("--background", action="store_true", help="Quiet background mode (for Stop hook)")
    p_cons.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_prop = sub.add_parser("proposals", help="List, inspect, safely apply, or reject consolidation proposals")
    p_prop.add_argument("proposal_action", choices=["list", "show", "apply", "reject"], help="Proposal queue action")
    p_prop.add_argument("proposal_id", nargs="?", default=None, help="Proposal ID (required for show/apply/reject)")
    p_prop.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Target Global Hub proposal queue")
    p_prop.add_argument("--project", default=None, help="Filter/resolve proposal context for a project ID")
    p_prop.add_argument("--status", choices=["pending", "applied", "rejected", "all"], default="pending", help="Status filter for list (default: pending)")
    p_prop.add_argument("--item", action="append", default=[], help="Operate only on specific item_id(s) (repeatable)")
    p_prop.add_argument("--dry-run", action="store_true", help="Preview apply without mutating target Markdown files")
    p_prop.add_argument("--force-conflict", action="store_true", help="Allow applying CONFLICT items after manual verification")
    p_prop.add_argument("--reason", default="", help="Optional rejection reason")
    p_prop.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_catch = sub.add_parser("catchup", help="Detect Antigravity/Codex/Claude sessions newer than project wiki/hot.md")
    p_catch.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Scan all projects registered in Global Hub")
    p_catch.add_argument("--project", default=None, help="Focus on one registered project ID")
    p_catch.add_argument("--days", type=int, default=14, help="Lookback window in days (default: 14)")
    p_catch.add_argument("--max-items", type=int, default=5, help="Max pending sessions displayed per project (default: 5)")
    p_catch.add_argument("--max-chars", type=int, default=3500, help="Character budget for catchup output (0 = unlimited, default: 3500)")
    p_catch.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_arch = sub.add_parser("archive", help="Archive old log.md entries by month (newest-first, deduplicated)")
    p_arch.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Target Global Hub")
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
        "brief": cmd_brief,
        "today": cmd_today,
        "lint": cmd_lint,
        "check-raw": cmd_check_raw,
        "mark-ingested": cmd_mark_ingested,
        "log": cmd_log,
        "build-index": cmd_build_index,
        "index": cmd_index,
        "catchup": cmd_catchup,
        "search": cmd_search,
        "consolidate": cmd_consolidate,
        "proposals": cmd_proposals,
        "archive": cmd_archive,
        "init": cmd_init,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
