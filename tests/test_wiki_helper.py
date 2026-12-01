#!/usr/bin/env python3
"""Unit tests for scripts/wiki_helper.py (v2.0)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import wiki_helper as wh  # noqa: E402


def run_cli(*argv: str) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        try:
            code = wh.main(list(argv))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class TestParsing(unittest.TestCase):
    def test_frontmatter_multiline_quotes_and_hr_in_body(self) -> None:
        doc = (
            "\ufeff---\n"
            'summary: "Core architecture choice"\n'
            'tags: [architecture, "object detection", \'yolo\']\n'
            "aliases:\n"
            "  - 'Hot Context'\n"
            '  - "Main Hub"\n'
            "raw_files:\n"
            "  - raw/chat/1.jpg\n"
            "  - raw/meeting.txt\n"
            "---\n"
            "# Title\n\n"
            "Intro paragraph.\n\n"
            "---\n"
            "Below horizontal rule.\n"
        )
        fm = wh.parse_frontmatter(doc)
        self.assertEqual(fm["summary"], "Core architecture choice")
        self.assertEqual(fm["tags"], ["architecture", "object detection", "yolo"])
        self.assertEqual(fm["aliases"], ["Hot Context", "Main Hub"])
        self.assertEqual(fm["raw_files"], ["raw/chat/1.jpg", "raw/meeting.txt"])
        body = wh.get_body_without_frontmatter(doc)
        self.assertIn("Below horizontal rule.", body)
        self.assertTrue(body.startswith("# Title"))

    def test_wikilink_extraction_ignores_code_anchors_and_assets(self) -> None:
        md = (
            "Real link [[topics/foo#Section 1|Foo Display]] and [[bar.md]].\n"
            "Page-local anchor [[#OnlyHeading]] should be ignored.\n"
            "Image embed ![[diagram.png]] and pdf [[paper.pdf]] ignored.\n"
            "Inline code `[[fake-inline]]` ignored.\n"
            "```markdown\n"
            "Example [[fake-fenced]] inside code block.\n"
            "```\n"
        )
        links = wh.extract_wikilinks(md)
        self.assertEqual(links, ["topics/foo", "bar"])


class TestInitAndLayouts(unittest.TestCase):
    def test_init_visible_research_and_idempotent_rules_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agents_file = root / "AGENTS.md"
            agents_file.write_text("# Existing Project Rules\n\nKeep this intact.\n", encoding="utf-8")

            code, out, err = run_cli(
                "--root", str(root),
                "init", "--layout", "visible", "--preset", "research", "--lang", "zh", "--inject-rules", "auto",
            )
            self.assertEqual(code, 0, err)
            self.assertTrue((root / "wiki" / "hot.md").is_file())
            self.assertTrue((root / "wiki" / "overview.md").is_file())
            self.assertTrue((root / "wiki" / "index.md").is_file())
            self.assertTrue((root / "wiki" / "purpose.md").is_file())
            self.assertTrue((root / "raw").is_dir())
            self.assertTrue((root / "wiki" / "sources").is_dir())

            # Inject again via --force: existing files preserved, rules block replaced idempotently
            code2, _, err2 = run_cli(
                "--root", str(root),
                "init", "--layout", "visible", "--preset", "research", "--lang", "en", "--inject-rules", "auto", "--force",
            )
            self.assertEqual(code2, 0, err2)
            agents_text = agents_file.read_text(encoding="utf-8")
            self.assertIn("Keep this intact.", agents_text)
            self.assertEqual(agents_text.count(wh.RULES_BLOCK_START), 1)
            self.assertIn("Project Memory (LLM Project Wiki)", agents_text)

    def test_upward_detection_for_legacy_hidden_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, _, err = run_cli(
                "--root", str(root),
                "init", "--layout", "hidden", "--preset", "ml", "--lang", "en",
            )
            self.assertEqual(code, 0, err)
            nested = root / "src" / "models" / "heads"
            nested.mkdir(parents=True)

            old_cwd = os.getcwd()
            try:
                os.chdir(nested)
                paths = wh.resolve_wiki_paths(None)
                self.assertEqual(paths.layout, "hidden")
                self.assertEqual(paths.wiki_dir, (root / ".ai_wiki" / "wiki").resolve())
                self.assertEqual(paths.purpose_path, (root / ".ai_wiki" / "purpose.md").resolve())
            finally:
                os.chdir(old_cwd)


class TestLintAndIndex(unittest.TestCase):
    def test_lint_orphans_aliases_archive_and_overview_ssot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "research", "--lang", "en")
            wiki = root / "wiki"

            # Page A links to Page B via alias and uses a #heading anchor
            (wiki / "topics" / "page_a.md").write_text(
                "---\n"
                "summary: Topic A links to Topic B via alias.\n"
                "tags: [core]\n"
                "---\n"
                "# Page A\n\n"
                "See [[AliasB#Details]] and `[[not-a-real-link]]`. Self link [[page_a]].\n"
                "Content padding so this page is definitely longer than one hundred characters for stub checking.\n",
                encoding="utf-8",
            )
            # Page B has alias AliasB and links back to Page A
            (wiki / "topics" / "page_b.md").write_text(
                "---\n"
                "summary: Topic B linked via alias.\n"
                "aliases:\n"
                "  - AliasB\n"
                "---\n"
                "# Page B\n\n"
                "Linked from [[page_a]]. Enough body text here to exceed the one hundred character threshold comfortably.\n",
                encoding="utf-8",
            )
            # True orphan page C (even after build-index lists it in index.md!)
            (wiki / "topics" / "orphan_c.md").write_text(
                "---\n"
                "summary: Unreferenced orphan page.\n"
                "---\n"
                "# Orphan C\n\n"
                "Nobody semantically references this page, though index.md will list it. Also self link [[orphan_c]].\n",
                encoding="utf-8",
            )
            # Archive file with dead link must be ignored by lint & build-index
            (wiki / "archive" / "archive-2025-01.md").write_text(
                "# Log Archive — 2025-01\n\n## [2025-01-01] Old [[deleted-page]]\n",
                encoding="utf-8",
            )

            # Build index safely (preserving manifest)
            code_idx, out_idx, err_idx = run_cli("--root", str(root), "build-index")
            self.assertEqual(code_idx, 0, err_idx)
            index_text = (wiki / "index.md").read_text(encoding="utf-8")
            self.assertIn("Ingested Raw Manifest", index_text)
            self.assertIn("[[orphan_c]] — Unreferenced orphan page.", index_text)
            self.assertNotIn("archive-2025-01", index_text)

            # Lint: 0 errors, 1 warning (orphan_c), alias link to page_b counted, archive ignored
            code_lint, out_lint, _ = run_cli("--root", str(root), "lint")
            self.assertEqual(code_lint, 0, out_lint)
            self.assertIn("Broken Links:\n  None! Perfect.", out_lint)
            self.assertIn("topics/orphan_c.md", out_lint)
            self.assertNotIn("topics/page_b.md", out_lint)
            self.assertNotIn("archive-2025-01", out_lint)

            # Strict mode returns 1 on warnings
            code_strict, _, _ = run_cli("--root", str(root), "lint", "--strict")
            self.assertEqual(code_strict, 1)

            # Violating overview.md SSOT table triggers error (exit code 1 even without --strict)
            (wiki / "overview.md").write_text(
                "# Overview\n\n| Fact | Value |\n| --- | --- |\n| mAP | 0.85 |\n",
                encoding="utf-8",
            )
            code_err, out_err, _ = run_cli("--root", str(root), "lint")
            self.assertEqual(code_err, 1)
            self.assertIn("violates hot.md SSOT", out_err)

    def test_build_index_refuses_to_overwrite_handwritten_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wiki = root / "wiki"
            wiki.mkdir()
            (wiki / "index.md").write_text("# Custom Hand-Edited Index\n\nKeep me!\n", encoding="utf-8")
            code, _, err = run_cli("--root", str(root), "build-index")
            self.assertEqual(code, 1)
            self.assertIn("Refusing to overwrite", err)
            self.assertIn("Keep me!", (wiki / "index.md").read_text(encoding="utf-8"))


class TestCheckRawSearchArchive(unittest.TestCase):
    def test_check_raw_new_modified_missing_and_ignore_junk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "research", "--lang", "zh")
            raw = root / "raw"
            wiki = root / "wiki"

            # Create raw files + junk files
            (raw / ".DS_Store").write_bytes(b"junk")
            (raw / "~$temp.docx").write_bytes(b"lock")
            f1 = raw / "note1.txt"
            f1.write_text("original content", encoding="utf-8")
            f2 = raw / "note2.txt"
            f2.write_text("second file", encoding="utf-8")
            h1 = hashlib.sha256(b"original content").hexdigest()[:12]

            # Record f1 with sha256 and a missing raw file in index.md Manifest
            idx_path = wiki / "index.md"
            idx_path.write_text(
                idx_path.read_text(encoding="utf-8")
                + f"| `raw/note1.txt` | sha256:{h1} | 2026-11-30 | [[s1]] |\n"
                + "| `raw/deleted.txt` | gone | 2026-11-30 | [[s0]] |\n",
                encoding="utf-8",
            )

            # First check: f1 synced, f2 new, deleted.txt missing, junk ignored
            code, out, _ = run_cli("--root", str(root), "check-raw", "--json")
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["synced"], 1)
            self.assertEqual([x["path"] for x in data["new"]], ["raw/note2.txt"])
            self.assertEqual(data["missing"], ["raw/deleted.txt"])
            self.assertEqual(data["modified"], [])

            # Mutate f1 -> detected as modified!
            f1.write_text("tampered content", encoding="utf-8")
            code2, out2, _ = run_cli("--root", str(root), "check-raw", "--json", "--strict")
            self.assertEqual(code2, 1)
            data2 = json.loads(out2)
            self.assertEqual(len(data2["modified"]), 1)
            self.assertEqual(data2["modified"][0]["path"], "raw/note1.txt")

    def test_search_multiterm_and_regex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "ml", "--lang", "en")
            (root / "wiki" / "decisions" / "yolo11.md").write_text(
                "# YOLO11n Ablation\n\nAdding FM-Down improved mAP50 from 0.712 to 0.748.\n",
                encoding="utf-8",
            )
            code, out, _ = run_cli("--root", str(root), "search", "FM-Down 0.748")
            self.assertEqual(code, 0)
            self.assertIn("[[decisions/yolo11]]", out)
            self.assertIn("L3:", out)

            code_re, out_re, _ = run_cli("--root", str(root), "search", r"0\.7\d{2}", "--regex")
            self.assertEqual(code_re, 0)
            self.assertIn("[[decisions/yolo11]]", out_re)

    def test_archive_dedup_and_chronological_order_across_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "general", "--lang", "en")
            log_path = root / "wiki" / "log.md"

            # Build 6 entries (newest-first) in 2026-10
            entries = [
                f"## [2026-10-{day:02d} 12:00] distill | Event {day}"
                for day in range(20, 14, -1)
            ]
            log_path.write_text("# Knowledge Base Log\n\n" + "\n".join(entries) + "\n", encoding="utf-8")

            # Dry run does not mutate log.md
            code_dry, out_dry, _ = run_cli("--root", str(root), "archive", "--threshold", "3", "--keep", "4", "--dry-run")
            self.assertEqual(code_dry, 0)
            self.assertIn("[DRY RUN]", out_dry)
            self.assertFalse((root / "wiki" / "archive" / "archive-2026-10.md").exists())

            # Run 1: keep top 4 (20, 19, 18, 17), archive (16, 15)
            code1, _, _ = run_cli("--root", str(root), "archive", "--threshold", "3", "--keep", "4")
            self.assertEqual(code1, 0)

            # Run 2: prepend 2 newer entries (22, 21), then keep top 3 (22, 21, 20), archive (19, 18, 17)
            current = log_path.read_text(encoding="utf-8")
            updated = current.replace(
                "## [2026-10-20",
                "## [2026-10-22 12:00] distill | Event 22\n\n## [2026-10-21 12:00] distill | Event 21\n\n## [2026-10-20",
            )
            log_path.write_text(updated, encoding="utf-8")
            code2, _, _ = run_cli("--root", str(root), "archive", "--threshold", "3", "--keep", "3")
            self.assertEqual(code2, 0)

            arch = (root / "wiki" / "archive" / "archive-2026-10.md").read_text(encoding="utf-8")
            _, arch_entries = wh._parse_log_sections(arch)
            days = [e.splitlines()[0].split("Event ")[1] for e in arch_entries]
            # Must stay strictly newest-first: 19, 18, 17, 16, 15 (no inversion, no duplicates!)
            self.assertEqual(days, ["19", "18", "17", "16", "15"])


if __name__ == "__main__":
    unittest.main()
