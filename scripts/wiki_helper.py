import os
import re
import sys
import shutil
import argparse
from datetime import datetime, timedelta
from typing import Dict, List, Set, Tuple


def get_wiki_dir():
    cwd = os.getcwd()
    wiki_path = os.path.join(cwd, '.ai_wiki', 'wiki')
    if not os.path.exists(wiki_path):
        print(f"Error: .ai_wiki/wiki not found in {cwd}. Please run this from the project root.", file=sys.stderr)
        sys.exit(1)
    return wiki_path


def parse_frontmatter(content: str) -> dict:
    frontmatter = {}
    if content.startswith('---'):
        parts = content.split('---', 2)
        if len(parts) >= 3:
            fm_str = parts[1]
            for line in fm_str.split('\n'):
                line = line.strip()
                if line and ':' in line:
                    key, val = line.split(':', 1)
                    key = key.strip()
                    val = val.strip()
                    if val.startswith('[') and val.endswith(']'):
                        items = val[1:-1].split(',')
                        frontmatter[key] = [i.strip() for i in items if i.strip()]
                    else:
                        frontmatter[key] = val
    return frontmatter


def get_body_without_frontmatter(content: str) -> str:
    """Return content after the frontmatter block."""
    if content.startswith('---'):
        parts = content.split('---', 2)
        if len(parts) >= 3:
            return parts[2].strip()
    return content.strip()


def get_all_md_files(wiki_path: str) -> Dict[str, dict]:
    files = {}
    for root, _, filenames in os.walk(wiki_path):
        for name in filenames:
            if name.endswith('.md'):
                path = os.path.join(root, name)
                basename = name[:-3]
                with open(path, 'r', encoding='utf-8') as f:
                    content = f.read()

                fm = parse_frontmatter(content)
                links = re.findall(r'\[\[(.*?)\]\]', content)
                title = basename
                title_match = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
                if title_match:
                    title = title_match.group(1).strip()

                # Get file modification time for stub detection
                mtime = os.path.getmtime(path)

                files[basename] = {
                    'path': path,
                    'title': title,
                    'tags': fm.get('tags', []),
                    'aliases': fm.get('aliases', []),
                    'sources': fm.get('sources', []),
                    'links': links,
                    'content': content,
                    'mtime': mtime,
                }
    return files


# ── lint ──────────────────────────────────────────────────────────────────────

def lint():
    wiki_path = get_wiki_dir()
    files = get_all_md_files(wiki_path)

    # 1. Gather all valid targets (basenames and aliases)
    valid_targets = set(files.keys())
    for f, data in files.items():
        for alias in data['aliases']:
            valid_targets.add(alias)

    # 2. Find dead links
    dead_links = []
    incoming_links = {k: 0 for k in files.keys()}

    for f, data in files.items():
        for link in data['links']:
            target = link.split('|')[0].strip()
            if target not in valid_targets and target not in ('index', 'log', 'hot', 'overview', 'purpose'):
                dead_links.append((f, target))
            if target in incoming_links:
                incoming_links[target] += 1

    # 3. Find orphans (excluding special files)
    special_files = {'index', 'log', 'hot', 'overview', 'purpose'}
    orphans = []
    for f, count in incoming_links.items():
        if count == 0 and f not in special_files:
            orphans.append(f)

    # 4. Detect duplicate headers in log.md
    log_path = os.path.join(wiki_path, 'log.md')
    duplicate_log_headers = False
    if os.path.exists(log_path):
        with open(log_path, 'r', encoding='utf-8') as f:
            log_content = f.read()
        header_count = log_content.count('# 知识库日志') + log_content.count('# Knowledge Base Log')
        if header_count > 1:
            duplicate_log_headers = True

    # 5. Detect stale stubs (< 100 chars body, older than 30 days)
    stale_stubs = []
    now = datetime.now()
    for basename, data in files.items():
        if basename in special_files:
            continue
        body = get_body_without_frontmatter(data['content'])
        if len(body) < 100:
            file_age = now - datetime.fromtimestamp(data['mtime'])
            if file_age > timedelta(days=30):
                stale_stubs.append((basename, file_age.days))

    # 6. Detect hot.md vs overview.md snapshot staleness
    snapshot_drift = None
    hot_path = os.path.join(wiki_path, 'hot.md')
    overview_path = os.path.join(wiki_path, 'overview.md')
    if os.path.exists(hot_path) and os.path.exists(overview_path):
        with open(overview_path, 'r', encoding='utf-8') as f:
            ov_content = f.read()
        # Check if overview still has its own snapshot table
        if '| 事实' in ov_content or '| Fact' in ov_content:
            # Extract dates from both files
            hot_dates = re.findall(r'20\d{2}-\d{2}-\d{2}', files.get('hot', {}).get('content', ''))
            ov_dates = re.findall(r'20\d{2}-\d{2}-\d{2}', ov_content)
            if hot_dates and ov_dates:
                try:
                    latest_hot = max(datetime.strptime(d, '%Y-%m-%d') for d in hot_dates)
                    latest_ov = max(datetime.strptime(d, '%Y-%m-%d') for d in ov_dates)
                    drift_days = (latest_hot - latest_ov).days
                    if drift_days > 7:
                        snapshot_drift = drift_days
                except ValueError:
                    pass

    # ── Report ────────────────────────────────────────────────────────────
    print("=== Wiki Health Report ===")
    print(f"Total Pages: {len(files)}")

    print("\n🔴 Broken Links:")
    if not dead_links:
        print("  None! Perfect.")
    else:
        for f, target in dead_links:
            print(f"  - [{f}.md] references non-existent page: [[{target}]]")

    print("\n🟡 Orphan Pages (no incoming links):")
    if not orphans:
        print("  None! Perfect.")
    else:
        for o in orphans:
            print(f"  - {o}.md")

    if duplicate_log_headers:
        print("\n🔴 log.md has DUPLICATE headers! Multiple '# 知识库日志' / '# Knowledge Base Log' found.")
        print("  Fix: remove the duplicate header block, keep only the first one.")

    if stale_stubs:
        print(f"\n🟡 Stale Stubs (< 100 chars body, > 30 days old):")
        for name, age in stale_stubs:
            print(f"  - {name}.md ({age} days old)")

    if snapshot_drift is not None:
        print(f"\n🟠 overview.md snapshot table is {snapshot_drift} days behind hot.md.")
        print("  Fix: replace the snapshot table in overview.md with '> See [[hot]]'.")

    # Summary
    issue_count = len(dead_links) + len(orphans) + len(stale_stubs)
    issue_count += 1 if duplicate_log_headers else 0
    issue_count += 1 if snapshot_drift else 0
    if issue_count == 0:
        print("\n✅ All clear!")
    else:
        print(f"\n⚠️  {issue_count} issue(s) found.")


# ── build-index ───────────────────────────────────────────────────────────────

def build_index():
    wiki_path = get_wiki_dir()
    files = get_all_md_files(wiki_path)

    special_files = {'index', 'log', 'hot', 'overview', 'purpose'}
    content_pages = {k: v for k, v in files.items() if k not in special_files}

    by_tag = {}
    for k, v in content_pages.items():
        tags = v['tags']
        if not tags:
            tags = ['untagged']
        for tag in tags:
            if tag not in by_tag:
                by_tag[tag] = []
            by_tag[tag].append(k)

    index_path = os.path.join(wiki_path, 'index.md')
    with open(index_path, 'w', encoding='utf-8') as f:
        f.write("---\n")
        f.write("tags: [index, system]\n")
        f.write("---\n")
        f.write("# 📚 Wiki Index\n\n")
        f.write("> Auto-generated by wiki_helper.py\n\n")

        for tag in sorted(by_tag.keys()):
            f.write(f"## {tag.capitalize()}\n")
            for page in sorted(by_tag[tag]):
                title = content_pages[page]['title']
                f.write(f"- [[{page}]] - {title}\n")
            f.write("\n")

    print(f"Successfully built index.md with {len(content_pages)} content pages across {len(by_tag)} categories.")


# ── search ────────────────────────────────────────────────────────────────────

def search_wiki(query: str):
    wiki_path = get_wiki_dir()
    files = get_all_md_files(wiki_path)

    print(f"=== Search Results for '{query}' ===")
    query_lower = query.lower()
    matches = 0
    for basename, data in files.items():
        content_lower = data['content'].lower()
        if query_lower in basename.lower() or query_lower in content_lower:
            matches += 1
            print(f"- [[{basename}]]")

    print(f"\nTotal matches: {matches}")


# ── archive ───────────────────────────────────────────────────────────────────

def archive():
    """Archive old log.md entries. Threshold: 50 entries, keep 15."""
    wiki_path = get_wiki_dir()
    log_path = os.path.join(wiki_path, 'log.md')

    if not os.path.exists(log_path):
        print("No log.md found, nothing to archive.")
        return

    with open(log_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # Split into header and entries
    lines = content.split('\n')

    # Find where entries start (first ## line)
    header_lines = []
    entry_blocks = []
    current_entry = []
    in_entries = False

    for line in lines:
        if line.startswith('## ['):
            in_entries = True
            if current_entry:
                entry_blocks.append('\n'.join(current_entry))
            current_entry = [line]
        elif in_entries:
            current_entry.append(line)
        else:
            header_lines.append(line)

    if current_entry:
        entry_blocks.append('\n'.join(current_entry))

    total = len(entry_blocks)
    threshold = 50
    keep = 15

    if total <= threshold:
        print(f"log.md has {total} entries (threshold: {threshold}). No archiving needed.")
        return

    # Split: keep recent, archive old
    recent = entry_blocks[:keep]
    to_archive = entry_blocks[keep:]

    # Group archived entries by month
    by_month = {}
    for entry in to_archive:
        date_match = re.search(r'\[(\d{4}-\d{2})-\d{2}', entry)
        if date_match:
            month_key = date_match.group(1)
        else:
            month_key = 'unknown'
        if month_key not in by_month:
            by_month[month_key] = []
        by_month[month_key].append(entry)

    # Write archive files
    archive_dir = os.path.join(wiki_path, 'archive')
    os.makedirs(archive_dir, exist_ok=True)

    for month_key, entries in by_month.items():
        archive_path = os.path.join(archive_dir, f'archive-{month_key}.md')
        mode = 'a' if os.path.exists(archive_path) else 'w'
        with open(archive_path, mode, encoding='utf-8') as f:
            if mode == 'w':
                f.write(f"# Log Archive — {month_key}\n\n")
            for entry in entries:
                f.write(entry.rstrip() + '\n')
        print(f"  → Wrote {len(entries)} entries to archive-{month_key}.md")

    # Rewrite log.md with only recent entries
    header = '\n'.join(header_lines).rstrip()
    recent_text = '\n'.join(recent)
    new_content = f"{header}\n\n{recent_text}\n"

    with open(log_path, 'w', encoding='utf-8') as f:
        f.write(new_content)

    archived_count = len(to_archive)
    print(f"\n📦 Archived {archived_count} old log entries. {len(recent)} entries kept.")


# ── init ──────────────────────────────────────────────────────────────────────

def init():
    """Initialize .ai_wiki/ structure for a new project."""
    cwd = os.getcwd()
    wiki_root = os.path.join(cwd, '.ai_wiki')

    if os.path.exists(wiki_root):
        print(f"Error: {wiki_root} already exists. Refusing to overwrite.", file=sys.stderr)
        sys.exit(1)

    # Find template dir (relative to this script)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    template_dir = os.path.join(script_dir, '..', 'templates')
    template_dir = os.path.normpath(template_dir)

    # Create directory structure
    wiki_dir = os.path.join(wiki_root, 'wiki')
    archive_dir = os.path.join(wiki_dir, 'archive')
    os.makedirs(archive_dir, exist_ok=True)

    # Copy templates
    template_map = {
        'purpose.template.md': os.path.join(wiki_root, 'purpose.md'),
        'hot.template.md': os.path.join(wiki_dir, 'hot.md'),
        'log.template.md': os.path.join(wiki_dir, 'log.md'),
    }

    for template_name, dest_path in template_map.items():
        src = os.path.join(template_dir, template_name)
        if os.path.exists(src):
            shutil.copy2(src, dest_path)
            print(f"  ✓ {os.path.relpath(dest_path, cwd)}")
        else:
            print(f"  ⚠ Template not found: {template_name}", file=sys.stderr)

    print(f"\n✅ Initialized .ai_wiki/ in {cwd}")
    print("Next steps:")
    print("  1. Edit .ai_wiki/purpose.md to define your project's mission")
    print("  2. Edit .ai_wiki/wiki/hot.md to set initial context")
    print("  3. Start working — the wiki skill will auto-distill from here")


# ── main ──────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="LLM Project Wiki Helper")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("lint", help="Check for dead links, orphans, duplicate headers, stale stubs")
    subparsers.add_parser("build-index", help="Rebuild the index.md file")
    parser_search = subparsers.add_parser("search", help="Simple text search across the wiki")
    parser_search.add_argument("query", help="Keyword to search for")
    subparsers.add_parser("archive", help="Archive old log.md entries (threshold: 50, keep: 15)")
    subparsers.add_parser("init", help="Initialize .ai_wiki/ structure for a new project")

    args = parser.parse_args()

    if args.command == 'lint':
        lint()
    elif args.command == 'build-index':
        build_index()
    elif args.command == 'search':
        search_wiki(args.query)
    elif args.command == 'archive':
        archive()
    elif args.command == 'init':
        init()
