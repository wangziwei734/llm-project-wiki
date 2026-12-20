#!/usr/bin/env python3
"""LLM Project Wiki CLI Helper (v3.0).

Zero-dependency standard-library utility supporting dual-layer memory:
- Project Wiki layouts:
  - Custom config via `.wiki.json` (custom `wiki_dir`, `raw_dir`, `done_suffix`)
  - Explicit Karpathy-style layout: `<project>/wiki/` + `<project>/raw/`
  - Legacy hidden layout:           `<project>/.ai_wiki/wiki/`
- Global Hub (`LLM_WIKI_HUB` > `~/.config/llm-wiki/config.json` > `~/.wiki-hub`)
  with cross-layer `brief --with-hub`, `search --hub/--with-hub`, and `today`.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple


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

        line_hits: List[Tuple[int, str]] = []
        for idx, line in enumerate(data["content"].splitlines(), 1):
            if any(p.search(line) for p in patterns):
                snippet = line.strip()
                if len(snippet) > 120:
                    snippet = snippet[:117] + "..."
                line_hits.append((idx, snippet))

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
            line_hits = []
            for idx, line in enumerate(content.splitlines(), 1):
                if any(p.search(line) for p in patterns):
                    snippet = line.strip()
                    if len(snippet) > 120:
                        snippet = snippet[:117] + "..."
                    line_hits.append((idx, snippet))
            score = min(len(line_hits), 15) + 16
            results.append((score, scope, rel_key, "project", line_hits))
    return results


def cmd_search(args: argparse.Namespace) -> int:
    use_hub = getattr(args, "hub", False)
    with_hub = getattr(args, "with_hub", False)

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

    allowed_types: Optional[Set[str]] = None
    type_arg = getattr(args, "type", None)
    if type_arg:
        allowed_types = {t.strip().lower() for t in type_arg.split(",") if t.strip()}
    exclude_log = getattr(args, "exclude_log", False)

    targets: List[Tuple[str, WikiPaths]] = []
    if use_hub:
        hub_paths = resolve_wiki_paths(args.root, use_hub=True)
        targets.append(("hub", hub_paths))
    else:
        proj_paths = resolve_wiki_paths(args.root)
        targets.append(("project", proj_paths))
        if with_hub:
            hub_paths = resolve_hub_paths()
            if hub_paths and hub_paths.wiki_dir.resolve() != proj_paths.wiki_dir.resolve():
                targets.append(("hub", hub_paths))

    results: List[Tuple[int, str, str, str, List[Tuple[int, str]]]] = []
    for scope, wpaths in targets:
        results.extend(
            _search_single_wiki(
                wpaths, scope, patterns, allowed_types, exclude_log, args.include_archive
            )
        )

    results.sort(key=lambda r: (-r[0], r[1], r[2]))
    multi_scope = len(targets) > 1

    if getattr(args, "json", False):
        payload = {
            "query": args.query,
            "count": len(results),
            "results": [
                {
                    "scope": scope,
                    "page": rel_key,
                    "kind": kind,
                    "score": score,
                    "matches": [{"line": ln, "snippet": sn} for ln, sn in hits[: args.max_snippets]],
                    "total_matches": len(hits),
                }
                for score, scope, rel_key, kind, hits in results
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"=== Search Results for '{args.query}' ({len(results)} page(s)) ===")
    for _, scope, rel_key, _, hits in results:
        prefix = f"[{scope}] " if multi_scope else ""
        print(f"- {prefix}[[{rel_key}]] ({len(hits)} line match(es))")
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
            payload["project_card"] = {"id": project_card_id, "content": project_card_text}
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
            sections.append("\n--- [Hub] hot.md ---\n" + hub_bundle["hot"])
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
        sections.append("\n--- hot.md ---\n" + bundle["hot"])
    if not compact and bundle["index"]:
        sections.append("\n--- index.md (navigation) ---\n" + bundle["index"])
    if compact:
        sections.append("\n[compact mode: purpose.md & index.md omitted; drop --compact or run 'search' for full navigation]")
    if project_card_text:
        sections.append(f"\n--- project.md ({project_card_id}) ---\n" + project_card_text)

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
        description="LLM Project Wiki v3.0 CLI — dual-layer memory (Project Wiki + Global Hub): brief, today, lint, log, mark-ingested, index, search, archive, check-raw, and init.",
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

    p_search = sub.add_parser("search", help="Search pages with multi-term AND / regex, kind weighting, and optional Hub scope")
    p_search.add_argument("query", help="Search query (space-separated terms for AND, or regex with --regex)")
    p_search.add_argument("--hub", action="store_true", default=argparse.SUPPRESS, help="Search Global Hub only")
    p_search.add_argument("--with-hub", action="store_true", help="Search both current project wiki and Global Hub")
    p_search.add_argument("-r", "--regex", action="store_true", help="Treat query as a regular expression")
    p_search.add_argument("-s", "--case-sensitive", action="store_true", help="Case-sensitive match")
    p_search.add_argument("--type", default=None, help="Filter by page kind (comma-separated: hot,topic,decision,entity,source,project,log)")
    p_search.add_argument("--exclude-log", action="store_true", help="Exclude log.md and archive/ from search results")
    p_search.add_argument("--include-archive", action="store_true", help="Also search archive/")
    p_search.add_argument("--max-snippets", type=int, default=5, help="Max matching lines shown per page (default: 5)")
    p_search.add_argument("--json", action="store_true", help="Output machine-readable JSON")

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
        "search": cmd_search,
        "archive": cmd_archive,
        "init": cmd_init,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
