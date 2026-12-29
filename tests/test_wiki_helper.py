#!/usr/bin/env python3
"""Unit tests for scripts/wiki_helper.py (v2.1)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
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
                "# Detector Ablation\n\nAdding ConvBlock improved mAP50 from 0.712 to 0.748.\n",
                encoding="utf-8",
            )
            code, out, _ = run_cli("--root", str(root), "search", "ConvBlock 0.748")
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


class TestV21CommandsAndFixes(unittest.TestCase):
    def test_log_prepend_dedup_and_no_duplicate_h1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "general", "--lang", "en")

            c1, out1, err1 = run_cli(
                "--root", str(root), "log", "distill", "First event",
                "--time", "2026-12-01 10:00",
                "--files", "[[hot]], [[overview]]",
                "--summary", "Initial summary",
            )
            self.assertEqual(c1, 0, err1)
            self.assertIn("First event", out1)

            c2, _, err2 = run_cli(
                "--root", str(root), "log", "ingest", "Second event",
                "--time", "2026-12-02 09:30",
                "--source", "raw/chat.png",
            )
            self.assertEqual(c2, 0, err2)

            # Retry same timestamp+title should deduplicate instead of duplicating
            c3, _, err3 = run_cli(
                "--root", str(root), "log", "ingest", "Second event",
                "--time", "2026-12-02 09:30",
                "--summary", "Updated summary",
            )
            self.assertEqual(c3, 0, err3)

            log_text = (root / "wiki" / "log.md").read_text(encoding="utf-8")
            _, entries = wh._parse_log_sections(log_text)
            self.assertEqual(len(entries), 2)
            self.assertTrue(entries[0].startswith("## [2026-12-02 09:30] ingest | Second event"))
            self.assertIn("Updated summary", entries[0])
            self.assertTrue(entries[1].startswith("## [2026-12-01 10:00] distill | First event"))

            # Must not create duplicate H1 headers
            c_lint, out_lint, _ = run_cli("--root", str(root), "lint")
            self.assertEqual(c_lint, 0, out_lint)

    def test_mark_ingested_manifest_json_and_index_upsert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "research", "--lang", "zh")
            raw = root / "raw"
            f1 = raw / "chat1.png"
            f2 = raw / "notes.txt"
            f1.write_bytes(b"fake-png-bytes")
            f2.write_text("meeting notes", encoding="utf-8")

            c1, out1, err1 = run_cli(
                "--root", str(root), "mark-ingested", "raw/chat1.png", "notes.txt",
                "--source", "2026-12-07_meeting",
                "--note", "batch 1",
                "--date", "2026-12-07",
            )
            self.assertEqual(c1, 0, err1)
            self.assertIn("Recorded 2 raw file(s)", out1)

            manifest_path = root / "wiki" / ".manifest.json"
            self.assertTrue(manifest_path.is_file())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertIn("raw/chat1.png", manifest)
            self.assertIn("raw/notes.txt", manifest)

            # Upsert again should not duplicate rows in index.md
            c2, _, err2 = run_cli(
                "--root", str(root), "mark-ingested", "raw/chat1.png",
                "--source", "2026-12-07_meeting",
                "--note", "updated note",
                "--date", "2026-12-07",
            )
            self.assertEqual(c2, 0, err2)
            idx_text = (root / "wiki" / "index.md").read_text(encoding="utf-8")
            self.assertEqual(idx_text.count("`raw/chat1.png`"), 1)
            self.assertIn("updated note", idx_text)

            # check-raw should report 2/2 synced
            c_chk, out_chk, _ = run_cli("--root", str(root), "check-raw", "--json", "--strict")
            self.assertEqual(c_chk, 0, out_chk)
            st = json.loads(out_chk)
            self.assertEqual(st["synced"], 2)
            self.assertEqual(st["new"], [])

            # Tampering f1 is caught via .manifest.json SHA256
            f1.write_bytes(b"tampered-bytes")
            c_chk2, out_chk2, _ = run_cli("--root", str(root), "check-raw", "--json", "--strict")
            self.assertEqual(c_chk2, 1)
            st2 = json.loads(out_chk2)
            self.assertEqual([m["path"] for m in st2["modified"]], ["raw/chat1.png"])

    def test_lint_raw_new_severity_hot_bloat_debt_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "research", "--lang", "en")
            # Drop a new raw file (pending ingest, NOT corruption)
            (root / "raw" / "incoming.txt").write_text("pending raw note", encoding="utf-8")
            # Add a warning callout & TODO into hot.md
            hot_path = root / "wiki" / "hot.md"
            hot_path.write_text(
                hot_path.read_text(encoding="utf-8")
                + "\n> [!warning] Deprecated: old metric\n\nTODO: fill GFLOPs\n",
                encoding="utf-8",
            )

            # lint --strict passes when only pending raw/new files exist
            c_strict, out_strict, _ = run_cli("--root", str(root), "lint", "--strict")
            self.assertEqual(c_strict, 0, out_strict)
            self.assertIn("Pending Raw Ingest: 1 new file(s)", out_strict)
            self.assertIn("Knowledge Debt", out_strict)

            # --fail-on-new-raw upgrades pending raw/new to warning -> strict fails
            c_fail, _, _ = run_cli("--root", str(root), "lint", "--strict", "--fail-on-new-raw")
            self.assertEqual(c_fail, 1)

            # hot.md bloat warning when exceeding --max-hot-lines
            c_bloat, out_bloat, _ = run_cli("--root", str(root), "lint", "--strict", "--max-hot-lines", "5", "--json")
            self.assertEqual(c_bloat, 1)
            payload = json.loads(out_bloat)
            self.assertTrue(payload["hot_bloat"])
            self.assertEqual(payload["debt"]["warning_callouts"][0]["count"], 1)
            self.assertEqual(payload["debt"]["todos"][0]["count"], 1)

    def test_raw_wikiignore_and_macosx_and_multipath_manifest_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "research", "--lang", "en")
            raw = root / "raw"
            (raw / "__MACOSX").mkdir()
            (raw / "__MACOSX" / "._junk.png").write_bytes(b"mac")
            (raw / ".ipynb_checkpoints").mkdir()
            (raw / ".ipynb_checkpoints" / "nb.ipynb").write_text("{}", encoding="utf-8")
            (raw / "scratch").mkdir()
            (raw / "scratch" / "tmp.log").write_text("ignore me", encoding="utf-8")
            (raw / "draft.bak").write_text("bak", encoding="utf-8")
            (raw / ".wikiignore").write_text("# comment\nscratch/\n*.bak\n", encoding="utf-8")

            a = raw / "a.txt"
            b = raw / "b.txt"
            a.write_text("alpha", encoding="utf-8")
            b.write_text("beta", encoding="utf-8")
            ha = hashlib.sha256(b"alpha").hexdigest()[:12]
            hb = hashlib.sha256(b"beta").hexdigest()[:12]

            # Two paths on one line with distinct sha256 values must not bleed hash from a to b
            idx = root / "wiki" / "index.md"
            idx.write_text(
                idx.read_text(encoding="utf-8")
                + f"| `raw/a.txt` sha256:{ha} & `raw/b.txt` sha256:{hb} | multi | 2026-12-07 | [[s]] |\n",
                encoding="utf-8",
            )
            c, out, _ = run_cli("--root", str(root), "check-raw", "--json", "--strict")
            self.assertEqual(c, 0, out)
            st = json.loads(out)
            self.assertEqual(st["total_raw"], 2)
            self.assertEqual(st["synced"], 2)

            # Mutating b.txt must be caught against hb (not ha)
            b.write_text("beta-changed", encoding="utf-8")
            c2, out2, _ = run_cli("--root", str(root), "check-raw", "--json")
            self.assertEqual(c2, 0)
            st2 = json.loads(out2)
            self.assertEqual([m["path"] for m in st2["modified"]], ["raw/b.txt"])

    def test_search_ranking_type_filter_exclude_log_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "ml", "--lang", "en")
            # Verbose log mentions keyword 20 times, while hot.md mentions it once
            (root / "wiki" / "log.md").write_text(
                "# Log\n\n" + "\n".join(f"## [2026-12-01 10:{i:02d}] distill | METRIC_KEY entry {i}" for i in range(20)),
                encoding="utf-8",
            )
            (root / "wiki" / "hot.md").write_text("# Hot\n\nPrimary METRIC_KEY metric: 0.8162\n", encoding="utf-8")
            (root / "wiki" / "topics" / "guide.md").write_text("# Guide\n\nMETRIC_KEY rule details.\n", encoding="utf-8")

            c, out, _ = run_cli("--root", str(root), "search", "METRIC_KEY", "--json")
            self.assertEqual(c, 0)
            res = json.loads(out)["results"]
            # Non-status queries demote hot.md so durable pages win; status queries keep its boost
            self.assertEqual(res[0]["page"], "topics/guide")
            self.assertEqual({r["page"] for r in res}, {"topics/guide", "hot", "log"})

            c_status, out_status, _ = run_cli("--root", str(root), "search", "METRIC_KEY 现在状态", "--json")
            self.assertEqual(c_status, 0)
            self.assertEqual(json.loads(out_status)["results"][0]["page"], "hot")

            c_ex, out_ex, _ = run_cli("--root", str(root), "search", "METRIC_KEY", "--exclude-log", "--json")
            self.assertEqual(c_ex, 0)
            pages_ex = [r["page"] for r in json.loads(out_ex)["results"]]
            self.assertNotIn("log", pages_ex)

            c_tp, out_tp, _ = run_cli("--root", str(root), "search", "METRIC_KEY", "--type", "topic", "--json")
            self.assertEqual(c_tp, 0)
            self.assertEqual([r["page"] for r in json.loads(out_tp)["results"]], ["topics/guide"])

    def test_brief_cold_start_pack_truncation_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "research", "--lang", "zh")
            (root / "raw" / "pending.jpg").write_bytes(b"img")

            c1, out1, err1 = run_cli("--root", str(root), "brief")
            self.assertEqual(c1, 0, err1)
            self.assertIn("Cold-Start Brief", out1)
            self.assertIn("purpose.md", out1)
            self.assertIn("hot.md", out1)
            self.assertIn("new=1", out1)
            self.assertNotIn("已摄入原始文件清单", out1)

            c2, out2, _ = run_cli("--root", str(root), "brief", "--max-chars", "120")
            self.assertEqual(c2, 0)
            self.assertIn("truncated", out2)

            c3, out3, _ = run_cli("--root", str(root), "brief", "--json")
            self.assertEqual(c3, 0)
            data = json.loads(out3)
            self.assertEqual(data["meta"]["raw_new"], 1)
            self.assertEqual(data["raw_new_paths"], ["raw/pending.jpg"])

    def test_search_snippet_ranking_context_and_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "ml", "--lang", "en")
            (root / "wiki" / "entities").mkdir(exist_ok=True)
            (root / "wiki" / "entities" / "windows-machine.md").write_text(
                "---\n"
                "type: entity\n"
                "summary: Windows host SSH access notes\n"
                "tags: [ssh, windows]\n"
                "---\n\n"
                "# Windows 主机\n\n"
                "- 用途：跑训练的 Windows 台式机\n"
                "- SSH 连接配置：windows → 2889913417@10.126.126.2:22\n"
                "- 宿主机：Windows 11\n",
                encoding="utf-8",
            )
            c, out, err = run_cli("--root", str(root), "search", "ssh", "--json")
            self.assertEqual(c, 0, err)
            data = json.loads(out)
            self.assertEqual(len(data["results"]), 1)
            matches = data["results"][0]["matches"]
            self.assertGreaterEqual(len(matches), 1)
            self.assertEqual(matches[0]["line"], 10)
            self.assertIn("10.126.126.2", matches[0]["snippet"])
            self.assertNotIn("summary:", matches[0]["snippet"])

            c_txt, out_txt, _ = run_cli("--root", str(root), "search", "ssh")
            self.assertEqual(c_txt, 0)
            self.assertIn("L10: - SSH 连接配置", out_txt)
            self.assertIn("L9: - 用途", out_txt)
            self.assertIn("L11: - 宿主机", out_txt)

            c_ctx0, out_ctx0, _ = run_cli("--root", str(root), "search", "ssh", "--context", "0")
            self.assertEqual(c_ctx0, 0)
            self.assertIn("L10: - SSH 连接配置", out_ctx0)
            self.assertNotIn("L9:", out_ctx0)
            self.assertNotIn("L11:", out_ctx0)

    def test_search_default_result_cap_and_exclude_hot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cli("--root", str(root), "init", "--preset", "ml", "--lang", "en")
            for i in range(10):
                (root / "wiki" / "topics" / f"note-{i}.md").write_text(
                    f"# Note {i}\n\nBUDGET_TOKEN item {i}\n", encoding="utf-8"
                )
            (root / "wiki" / "hot.md").write_text("# Hot\n\nBUDGET_TOKEN live status\n", encoding="utf-8")

            c, out, err = run_cli("--root", str(root), "search", "BUDGET_TOKEN", "--json")
            self.assertEqual(c, 0, err)
            data = json.loads(out)
            self.assertEqual(len(data["results"]), 5)

            c0, out0, _ = run_cli("--root", str(root), "search", "BUDGET_TOKEN", "--max-results", "0", "--json")
            self.assertEqual(c0, 0)
            self.assertGreater(len(json.loads(out0)["results"]), 5)

            c_ex, out_ex, _ = run_cli(
                "--root", str(root), "search", "BUDGET_TOKEN", "--max-results", "0", "--exclude-hot", "--json"
            )
            self.assertEqual(c_ex, 0)
            self.assertNotIn("hot", [r["page"] for r in json.loads(out_ex)["results"]])


class TestV30DualLayerAndCustomConfig(unittest.TestCase):
    def _make_hub(self, hub_root: Path) -> None:
        (hub_root / "00_inbox" / "meetings").mkdir(parents=True)
        (hub_root / "01_brain" / "lab" / "sources").mkdir(parents=True)
        (hub_root / "01_brain" / "rules").mkdir(parents=True)
        (hub_root / "02_projects" / "alpha").mkdir(parents=True)
        (hub_root / ".wiki.json").write_text(
            json.dumps({
                "wiki_dir": "01_brain",
                "raw_dir": "00_inbox",
                "done_suffix": "--done",
                "projects_dir": "02_projects",
                "hub_mode": True,
            }),
            encoding="utf-8",
        )
        (hub_root / "01_brain" / "purpose.md").write_text("# Hub Purpose\nShared cross-project layer.\n", encoding="utf-8")
        (hub_root / "01_brain" / "hot.md").write_text("# Hub Hot\n\n## Top 3\n1. Finish alpha benchmark\n", encoding="utf-8")
        (hub_root / "01_brain" / "index.md").write_text(
            "# Hub Index\n\n<!-- AUTO-INDEX:START -->\n<!-- AUTO-INDEX:END -->\n\n"
            "## Manifest\n\n<!-- MANIFEST:START -->\n<!-- MANIFEST:END -->\n",
            encoding="utf-8",
        )
        (hub_root / "01_brain" / "rules" / "style.md").write_text(
            "---\nsummary: Global style rules\n---\n# Style\nSHARED_RULE_TOKEN_XYZ\n",
            encoding="utf-8",
        )
        (hub_root / "02_projects" / "alpha" / "project.md").write_text(
            "---\nsummary: Alpha isolated card\n---\n# Alpha\nALPHA_ONLY_METRIC=0.91\n",
            encoding="utf-8",
        )

    def test_custom_wiki_json_and_done_suffix_rename_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "hub"
            self._make_hub(hub)
            raw_note = hub / "00_inbox" / "meetings" / "sync.md"
            raw_note.write_text("meeting notes v1", encoding="utf-8")

            c0, out0, err0 = run_cli("--root", str(hub), "check-raw", "--json")
            self.assertEqual(c0, 0, err0)
            st0 = json.loads(out0)
            self.assertEqual([x["path"] for x in st0["new"]], ["00_inbox/meetings/sync.md"])

            # mark-ingested should rename first to sync--done.md and then hash
            c1, out1, err1 = run_cli(
                "--root", str(hub), "mark-ingested",
                "00_inbox/meetings/sync.md",
                "--source", "lab/sources/sync_summary",
            )
            self.assertEqual(c1, 0, err1)
            self.assertIn("sync--done.md", out1)
            self.assertFalse(raw_note.exists())
            done_note = hub / "00_inbox" / "meetings" / "sync--done.md"
            self.assertTrue(done_note.is_file())

            # check-raw must report 1/1 synced and 0 missing
            c2, out2, err2 = run_cli("--root", str(hub), "check-raw", "--strict", "--json")
            self.assertEqual(c2, 0, err2)
            st2 = json.loads(out2)
            self.assertEqual(st2["synced"], 1)
            self.assertEqual(st2["missing"], [])
            self.assertEqual(st2["new"], [])

            # --no-rename skips suffix
            raw_keep = hub / "00_inbox" / "keep.txt"
            raw_keep.write_text("stay", encoding="utf-8")
            c3, _, err3 = run_cli(
                "--root", str(hub), "mark-ingested", "00_inbox/keep.txt",
                "--source", "lab/sources/keep", "--no-rename",
            )
            self.assertEqual(c3, 0, err3)
            self.assertTrue(raw_keep.is_file())

    def test_dual_layer_brief_search_today_and_promote_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "hub"
            proj = Path(tmp) / "project"
            self._make_hub(hub)
            run_cli("--root", str(proj), "init", "--preset", "ml", "--lang", "en")
            (proj / "wiki" / "hot.md").write_text("# Project Hot\nLOCAL_PROJ_TOKEN=42\n", encoding="utf-8")

            old_env = os.environ.get("LLM_WIKI_HUB")
            os.environ["LLM_WIKI_HUB"] = str(hub)
            try:
                # 1. brief --with-hub combines Global Hub + Project
                c1, out1, err1 = run_cli("--root", str(proj), "brief", "--with-hub", "--json")
                self.assertEqual(c1, 0, err1)
                data1 = json.loads(out1)
                self.assertIn("hub", data1)
                self.assertIn("Finish alpha benchmark", data1["hub"]["hot"])
                self.assertIn("LOCAL_PROJ_TOKEN=42", data1["hot"])

                # 2. brief --hub --project alpha loads isolated project card
                c2, out2, err2 = run_cli("brief", "--hub", "--project", "alpha", "--json")
                self.assertEqual(c2, 0, err2)
                data2 = json.loads(out2)
                self.assertEqual(data2["project_card"]["id"], "alpha")
                self.assertIn("ALPHA_ONLY_METRIC=0.91", data2["project_card"]["content"])

                # 3. search --hub & search --with-hub
                c3, out3, err3 = run_cli("search", "SHARED_RULE_TOKEN_XYZ", "--hub", "--json")
                self.assertEqual(c3, 0, err3)
                r3 = json.loads(out3)["results"]
                self.assertEqual(len(r3), 1)
                self.assertEqual(r3[0]["scope"], "hub")

                c4, out4, err4 = run_cli("--root", str(proj), "search", "ALPHA_ONLY_METRIC", "--with-hub", "--json")
                self.assertEqual(c4, 0, err4)
                r4 = json.loads(out4)["results"]
                self.assertEqual(len(r4), 1)
                self.assertEqual(r4[0]["scope"], "hub")
                self.assertEqual(r4[0]["kind"], "project")

                # 4. today --hub & log promote --hub
                c5, out5, err5 = run_cli("today", "--hub", "--json")
                self.assertEqual(c5, 0, err5)
                d5 = json.loads(out5)
                self.assertTrue(d5["is_hub"])
                self.assertIn("Finish alpha benchmark", d5["hot"])

                c6, _, err6 = run_cli("log", "promote", "Promote alpha metric", "--hub", "--summary", "Moved to career ledger")
                self.assertEqual(c6, 0, err6)
                self.assertIn("promote | Promote alpha metric", (hub / "01_brain" / "log.md").read_text(encoding="utf-8"))
            finally:
                if old_env is None:
                    os.environ.pop("LLM_WIKI_HUB", None)
                else:
                    os.environ["LLM_WIKI_HUB"] = old_env

    def test_brief_compact_omits_index_and_purpose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "hub"
            proj = Path(tmp) / "project"
            self._make_hub(hub)
            run_cli("--root", str(proj), "init", "--preset", "ml", "--lang", "en")
            (proj / "wiki" / "hot.md").write_text("# Project Hot\nHOT_SIGNAL_ONLY\n", encoding="utf-8")

            old_env = os.environ.get("LLM_WIKI_HUB")
            os.environ["LLM_WIKI_HUB"] = str(hub)
            try:
                # Text compact mode keeps hot.md and omits purpose.md & index.md
                c1, out1, err1 = run_cli("--root", str(proj), "brief", "--with-hub", "--compact")
                self.assertEqual(c1, 0, err1)
                self.assertIn("HOT_SIGNAL_ONLY", out1)
                self.assertIn("Finish alpha benchmark", out1)
                self.assertNotIn("--- purpose.md ---", out1)
                self.assertNotIn("--- index.md (navigation) ---", out1)
                self.assertNotIn("--- [Hub] index.md (navigation) ---", out1)
                self.assertIn("[compact mode:", out1)

                # JSON compact mode omits purpose & index
                c2, out2, err2 = run_cli("--root", str(proj), "brief", "--with-hub", "--compact", "--json")
                self.assertEqual(c2, 0, err2)
                d2 = json.loads(out2)
                self.assertTrue(d2["compact"])
                self.assertNotIn("purpose", d2)
                self.assertNotIn("index", d2)
                self.assertNotIn("index", d2["hub"])

                # Default non-compact still includes index & purpose
                c3, out3, err3 = run_cli("--root", str(proj), "brief", "--with-hub")
                self.assertEqual(c3, 0, err3)
                self.assertIn("--- index.md (navigation) ---", out3)
                self.assertIn("--- purpose.md ---", out3)
            finally:
                if old_env is None:
                    os.environ.pop("LLM_WIKI_HUB", None)
                else:
                    os.environ["LLM_WIKI_HUB"] = old_env

    def test_lint_hot_chars_budget_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            run_cli("--root", str(proj), "init", "--preset", "ml", "--lang", "en")
            # Few lines (3 lines) but long characters (> 4500)
            (proj / "wiki" / "hot.md").write_text("# Hot\n\n" + ("A" * 5000) + "\n", encoding="utf-8")

            c1, out1, err1 = run_cli("--root", str(proj), "lint", "--strict", "--json")
            self.assertEqual(c1, 1, err1)
            d1 = json.loads(out1)
            self.assertTrue(d1["hot_bloat"])
            self.assertGreater(d1["hot_chars"], d1["max_hot_chars"])
            self.assertLessEqual(d1["hot_lines"], d1["max_hot_lines"])

            # Disabling char budget via --max-hot-chars 0 clears the warning
            c2, out2, err2 = run_cli("--root", str(proj), "lint", "--strict", "--max-hot-chars", "0", "--json")
            self.assertEqual(c2, 0, err2)
            d2 = json.loads(out2)
            self.assertFalse(d2["hot_bloat"])


class TestV31DerivedSqliteAndSessionRadar(unittest.TestCase):
    def _make_linked_hub_and_projects(self, tmp_path: Path):
        hub = tmp_path / "hub"
        p_alpha = tmp_path / "proj_alpha"
        p_beta = tmp_path / "proj_beta"
        (hub / "00_inbox").mkdir(parents=True)
        (hub / "01_brain" / "rules").mkdir(parents=True)
        (hub / "02_projects" / "alpha").mkdir(parents=True)
        (hub / "02_projects" / "beta").mkdir(parents=True)
        (hub / ".wiki.json").write_text(
            json.dumps({
                "wiki_dir": "01_brain",
                "raw_dir": "00_inbox",
                "done_suffix": "--done",
                "projects_dir": "02_projects",
                "hub_mode": True,
            }),
            encoding="utf-8",
        )
        (hub / "01_brain" / "hot.md").write_text("# Hub Hot\n\n本周 Top 3：推进论文。\n", encoding="utf-8")
        (hub / "01_brain" / "rules" / "writing.md").write_text(
            "---\nsummary: 论文引言逻辑链与写作规范\ntags: [写作, 引言]\n---\n"
            "# 写作红线\n\n引言必须按痛点-局限-方法三段式展开，避免防御性表达。\n",
            encoding="utf-8",
        )
        run_cli("--root", str(p_alpha), "init", "--preset", "ml", "--lang", "zh")
        run_cli("--root", str(p_beta), "init", "--preset", "ml", "--lang", "zh")
        (p_alpha / "wiki" / "hot.md").write_text("# Alpha Hot\n\nLOCAL_ALPHA_METRIC=0.8812\n", encoding="utf-8")
        (p_alpha / "wiki" / "topics" / "ablation.md").write_text(
            "# 消融实验\n\nDemoNet 模块消融提升了小目标召回率。\n", encoding="utf-8"
        )
        (p_beta / "wiki" / "hot.md").write_text("# Beta Hot\n\nLOCAL_BETA_METRIC=0.9531\n", encoding="utf-8")

        (hub / "02_projects" / "alpha" / "project.md").write_text(
            f"---\nproject_id: alpha\nsource_path: {p_alpha}\nsummary: Alpha 课题\n---\n# Alpha Card\n",
            encoding="utf-8",
        )
        (hub / "02_projects" / "beta" / "project.md").write_text(
            f"---\nproject_id: beta\nsource_path: {p_beta}\nsummary: Beta 课题\n---\n# Beta Card\n",
            encoding="utf-8",
        )
        return hub, p_alpha, p_beta

    def test_sqlite_fts5_index_and_incremental_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub, p_alpha, _ = self._make_linked_hub_and_projects(Path(tmp))
            old_env = os.environ.get("LLM_WIKI_HUB")
            os.environ["LLM_WIKI_HUB"] = str(hub)
            try:
                c1, out1, err1 = run_cli("index", "--all-projects", "--rebuild", "--json")
                self.assertEqual(c1, 0, err1)
                d1 = json.loads(out1)
                self.assertGreater(d1["upserted"], 0)
                self.assertIn("hub", d1["scopes"])
                self.assertIn("proj:alpha", d1["scopes"])
                self.assertIn("proj:beta", d1["scopes"])
                self.assertTrue(Path(d1["db_path"]).is_file())

                # No changes -> 0 upserted, 0 deleted
                c2, out2, err2 = run_cli("index", "--all-projects", "--json")
                self.assertEqual(c2, 0, err2)
                d2 = json.loads(out2)
                self.assertEqual(d2["upserted"], 0)
                self.assertEqual(d2["deleted"], 0)

                # Add a new page -> 1 upserted
                new_page = p_alpha / "wiki" / "topics" / "fresh.md"
                new_page.write_text("# Fresh\n\nUNIQUE_DELTA_TOKEN_9981\n", encoding="utf-8")
                c3, out3, err3 = run_cli("index", "--all-projects", "--json")
                self.assertEqual(c3, 0, err3)
                self.assertEqual(json.loads(out3)["upserted"], 1)

                # Delete page -> 1 deleted
                new_page.unlink()
                c4, out4, err4 = run_cli("index", "--all-projects", "--json")
                self.assertEqual(c4, 0, err4)
                self.assertEqual(json.loads(out4)["deleted"], 1)
            finally:
                if old_env is None:
                    os.environ.pop("LLM_WIKI_HUB", None)
                else:
                    os.environ["LLM_WIKI_HUB"] = old_env

    def test_brief_compact_strips_frontmatter_and_quick_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "hub"
            proj = Path(tmp) / "project"
            (hub / "00_inbox" / "meetings").mkdir(parents=True)
            (hub / "01_brain" / "lab" / "sources").mkdir(parents=True)
            (hub / "01_brain" / "rules").mkdir(parents=True)
            (hub / "02_projects" / "alpha").mkdir(parents=True)
            (hub / ".wiki.json").write_text(
                json.dumps({
                    "wiki_dir": "01_brain",
                    "raw_dir": "00_inbox",
                    "done_suffix": "--done",
                    "projects_dir": "02_projects",
                    "hub_mode": True,
                }),
                encoding="utf-8",
            )
            (hub / "01_brain" / "purpose.md").write_text(
                "# Hub Purpose\nShared cross-project layer.\n", encoding="utf-8"
            )
            (hub / "02_projects" / "alpha" / "project.md").write_text(
                "---\nsummary: Alpha isolated card\n---\n# Alpha\n", encoding="utf-8"
            )
            (hub / "01_brain" / "hot.md").write_text(
                "---\ntype: hot\ntags: [x]\n---\n# Hub Hot\n\n## Top 3\n1. Finish alpha benchmark\n\n"
                "## 四、全局快捷跳转\n- link only\n",
                encoding="utf-8",
            )
            run_cli("--root", str(proj), "init", "--preset", "ml", "--lang", "en")
            (proj / "wiki" / "hot.md").write_text(
                "---\ntype: hot\nupdated: 2026-12-28\n---\n# Project Hot\nHOT_SIGNAL_ONLY\n",
                encoding="utf-8",
            )
            old_env = os.environ.get("LLM_WIKI_HUB")
            os.environ["LLM_WIKI_HUB"] = str(hub)
            try:
                c, out, err = run_cli("--root", str(proj), "brief", "--with-hub", "--compact")
                self.assertEqual(c, 0, err)
                self.assertIn("Finish alpha benchmark", out)
                self.assertIn("HOT_SIGNAL_ONLY", out)
                self.assertNotIn("type: hot", out)
                self.assertNotIn("全局快捷跳转", out)
                self.assertNotIn("link only", out)
            finally:
                if old_env is None:
                    os.environ.pop("LLM_WIKI_HUB", None)
                else:
                    os.environ["LLM_WIKI_HUB"] = old_env

    def test_search_chinese_fuzzy_fallback_and_cross_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub, _, _ = self._make_linked_hub_and_projects(Path(tmp))
            old_env = os.environ.get("LLM_WIKI_HUB")
            os.environ["LLM_WIKI_HUB"] = str(hub)
            try:
                # Chinese query with question stopword "怎么写" triggers fuzzy fallback instead of 0 hits
                c1, out1, err1 = run_cli("search", "引言 怎么写", "--hub", "--json")
                self.assertEqual(c1, 0, err1)
                d1 = json.loads(out1)
                self.assertEqual(d1["engine"], "sqlite-fts5")
                self.assertTrue(d1["fuzzy_fallback"])
                self.assertIn("rules/writing", [r["page"] for r in d1["results"]])

                # Strict AND disables fuzzy fallback
                c2, out2, err2 = run_cli("search", "引言 怎么写", "--hub", "--strict-and", "--json")
                self.assertEqual(c2, 0, err2)
                self.assertEqual(json.loads(out2)["count"], 0)

                # --all-projects searches across Hub + alpha + beta
                c3, out3, err3 = run_cli("search", "LOCAL_BETA_METRIC", "--all-projects", "--json")
                self.assertEqual(c3, 0, err3)
                d3 = json.loads(out3)
                self.assertEqual(d3["count"], 1)
                self.assertEqual(d3["results"][0]["scope"], "proj:beta")

                # --project alpha isolates away beta
                c4, out4, err4 = run_cli("search", "LOCAL_BETA_METRIC", "--project", "alpha", "--json")
                self.assertEqual(c4, 0, err4)
                self.assertEqual(json.loads(out4)["count"], 0)
            finally:
                if old_env is None:
                    os.environ.pop("LLM_WIKI_HUB", None)
                else:
                    os.environ["LLM_WIKI_HUB"] = old_env

    def test_catchup_radar_and_brief_linked_hot_drift(self) -> None:
        import sqlite3
        import time

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hub, p_alpha, p_beta = self._make_linked_hub_and_projects(tmp_path)

            # Set alpha hot.md mtime to 2 days ago to simulate stale hot.md vs fresh card & sessions
            now_ts = time.time()
            old_ts = now_ts - 48 * 3600
            os.utime(p_alpha / "wiki" / "hot.md", (old_ts, old_ts))

            # Build mock Antigravity and Codex sqlite DBs + Claude jsonl
            agy_db = tmp_path / "agy.db"
            conn = sqlite3.connect(str(agy_db))
            conn.execute(
                """CREATE TABLE conversation_summaries (
                    conversation_id TEXT, title TEXT, preview TEXT, workspace_uris TEXT,
                    step_count INTEGER, last_modified_time TEXT, parent_conversation_id TEXT
                )"""
            )
            conn.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "cid-1",
                    "Alpha 第三轮消融分析",
                    "DemoNet 新消融结果",
                    json.dumps([p_alpha.as_uri()]),
                    42,
                    datetime.fromtimestamp(now_ts - 600).isoformat(),
                    "",
                ),
            )
            conn.commit()
            conn.close()

            codex_db = tmp_path / "codex.db"
            conn = sqlite3.connect(str(codex_db))
            conn.execute(
                """CREATE TABLE threads (
                    id TEXT, cwd TEXT, title TEXT, first_user_message TEXT,
                    updated_at INTEGER, tokens_used INTEGER, attached_thread_parent_id TEXT
                )"""
            )
            conn.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("tid-1", str(p_alpha), "修复 Alpha loss bug", "检查 loss 梯度", int(now_ts - 300), 125000, ""),
            )
            conn.commit()
            conn.close()

            claude_dir = tmp_path / "claude_proj"
            claude_dir.mkdir()
            (claude_dir / "sess1.jsonl").write_text(
                json.dumps({"cwd": str(p_alpha), "type": "user", "message": {"content": "审阅 Alpha 论文引言"}}) + "\n",
                encoding="utf-8",
            )

            env_patch = {
                "LLM_WIKI_HUB": str(hub),
                "LLM_WIKI_AGY_DB": str(agy_db),
                "LLM_WIKI_CODEX_DB": str(codex_db),
                "LLM_WIKI_CLAUDE_DIR": str(claude_dir),
            }
            old_vals = {k: os.environ.get(k) for k in env_patch}
            os.environ.update(env_patch)
            try:
                c1, out1, err1 = run_cli("catchup", "--hub", "--json")
                self.assertEqual(c1, 0, err1)
                d1 = json.loads(out1)
                by_id = {p["project_id"]: p for p in d1["projects"]}
                self.assertEqual(by_id["alpha"]["pending_sessions_count"], 3)
                self.assertGreaterEqual(by_id["alpha"]["drift_hours"], 40.0)
                self.assertEqual(by_id["beta"]["pending_sessions_count"], 0)

                # search --include-sessions finds mock session
                c2, out2, err2 = run_cli("search", "Alpha 消融", "--hub", "--include-sessions", "--json")
                self.assertEqual(c2, 0, err2)
                d2 = json.loads(out2)
                self.assertTrue(any("Alpha" in s["title"] for s in d2.get("sessions", [])))

                # brief --hub --project alpha attaches linked local hot.md and drift notice
                c3, out3, err3 = run_cli("brief", "--hub", "--project", "alpha", "--compact", "--json")
                self.assertEqual(c3, 0, err3)
                d3 = json.loads(out3)
                self.assertIn("LOCAL_ALPHA_METRIC=0.8812", d3["project_card"]["linked_hot"])
                self.assertIn("drift notice", d3["project_card"]["drift_notice"])
            finally:
                for k, v in old_vals.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class TestV32SemanticAndConsolidation(unittest.TestCase):
    def _make_mock_embedder(self):
        # Deterministic 5-dim orthogonal semantic space:
        # [quantum/entanglement, gpu/vram/oom, detection/yolo/map, memory/consolidation, other]
        def _embed(texts):
            vecs = []
            for t in texts:
                low = t.lower()
                v = [0.0, 0.0, 0.0, 0.0, 0.0]
                if any(k in low for k in ("quantum", "entangle", "量子", "纠缠", "退相干")):
                    v[0] += 1.0
                if any(k in low for k in ("gpu", "vram", "oom", "显存", "cuda")):
                    v[1] += 1.0
                if any(k in low for k in ("yolo", "map", "检测", "ablation")):
                    v[2] += 1.0
                if any(k in low for k in ("memory", "consolidat", "记忆", "整合")):
                    v[3] += 1.0
                if sum(v) == 0.0:
                    v[4] = 1.0
                vecs.append(v)
            return vecs
        return _embed

    def test_hybrid_semantic_chunk_sync_rrf_and_stale_audit(self):
        import wiki_semantic

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sem_proj"
            root.mkdir()
            code, _, err = run_cli("--root", str(root), "init", "--preset", "ml", "--lang", "zh")
            self.assertEqual(code, 0, err)

            wiki = root / "wiki"
            (wiki / "topics").mkdir(exist_ok=True)
            (wiki / "topics" / "quantum-notes.md").write_text(
                "---\ntype: topic\nupdated: 2026-12-28\n---\n\n"
                "# 量子系统记录\n\n## 退相干控制\n\n量子纠缠态观测需要低温隔离。\n",
                encoding="utf-8",
            )
            (wiki / "topics" / "gpu-tips.md").write_text(
                "---\ntype: topic\nupdated: 2026-01-01\n---\n\n"
                "# 显卡排错\n\n## 显存管理\n\n禁止开启 expandable_segments 防止 CUDA 异常。\n",
                encoding="utf-8",
            )
            (wiki / "topics" / "cold-note.md").write_text(
                "---\ntype: topic\nupdated: 2025-01-01\n---\n\n"
                "# 历史冷笔记\n\n一段很久以前写过且无人引用的旧记录，长度足够避免被当成 stub 占位页面。\n" * 3,
                encoding="utf-8",
            )

            wiki_semantic.set_embedder_override(self._make_mock_embedder(), model_name="mock-zh-en")
            try:
                # 1. Incremental semantic index
                c1, out1, err1 = run_cli("--root", str(root), "index", "--semantic", "--json")
                self.assertEqual(c1, 0, err1)
                d1 = json.loads(out1)
                self.assertTrue(d1["semantic"]["enabled"])
                self.assertGreater(d1["semantic"]["embedded_chunks"], 0)

                # Second run with no file changes should reuse 100% of chunks
                c2, out2, err2 = run_cli("--root", str(root), "index", "--semantic", "--json")
                self.assertEqual(c2, 0, err2)
                d2 = json.loads(out2)
                self.assertEqual(d2["semantic"]["embedded_chunks"], 0)
                self.assertGreater(d2["semantic"]["reused_chunks"], 0)

                # 2. Cross-lingual query ("quantum entanglement") misses pure FTS5, hits #1 in hybrid semantic!
                c_fts, out_fts, _ = run_cli("--root", str(root), "search", "quantum entanglement", "--mode", "fts", "--json")
                self.assertEqual(c_fts, 0)
                self.assertEqual(json.loads(out_fts)["count"], 0)

                c_hyb, out_hyb, err_hyb = run_cli("--root", str(root), "search", "quantum entanglement", "--mode", "auto", "--json")
                self.assertEqual(c_hyb, 0, err_hyb)
                d_hyb = json.loads(out_hyb)
                self.assertEqual(d_hyb["engine"], "hybrid-fts5+semantic")
                self.assertEqual(d_hyb["results"][0]["page"], "topics/quantum-notes")
                self.assertIsNotNone(d_hyb["results"][0]["score_detail"]["sem_sim"])

                # Search gpu-tips once so its access counter > 0 (exempt from cold memory)
                c_gpu, _, _ = run_cli("--root", str(root), "search", "CUDA VRAM", "--mode", "auto", "--json")
                self.assertEqual(c_gpu, 0)

                # 3. Stale/Cold memory decay audit: cold-note should be flagged, gpu-tips should NOT
                c_lint, out_lint, _ = run_cli("--root", str(root), "lint", "--stale-days", "90", "--json")
                self.assertEqual(c_lint, 0)
                d_lint = json.loads(out_lint)
                cold_pages = [c["page"] for c in d_lint["cold_memories"]]
                self.assertIn("topics/cold-note.md", cold_pages)
                self.assertNotIn("topics/gpu-tips.md", cold_pages)

                # --fail-on-stale + --strict exits 1
                c_strict, _, _ = run_cli("--root", str(root), "lint", "--stale-days", "90", "--fail-on-stale", "--strict")
                self.assertEqual(c_strict, 1)
            finally:
                wiki_semantic.reset_embedder_cache()

    def test_safe_consolidation_proposals_conflict_guard_and_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hub = tmp_path / "hub"
            (hub / "01_brain").mkdir(parents=True)
            (hub / "00_inbox").mkdir()
            (hub / "02_projects" / "demo").mkdir(parents=True)
            (hub / ".wiki.json").write_text(
                json.dumps({"wiki_dir": "01_brain", "raw_dir": "00_inbox", "projects_dir": "02_projects", "hub_mode": True}),
                encoding="utf-8",
            )
            (hub / "01_brain" / "hot.md").write_text("# Hub Hot\n\n## Top 3\n- Item A\n", encoding="utf-8")

            proj = tmp_path / "demo_proj"
            proj.mkdir()
            run_cli("--root", str(proj), "init", "--preset", "ml", "--lang", "zh")
            hot_p = proj / "wiki" / "hot.md"
            hot_p.write_text(
                "# Demo Hot\n\n## 当前指标\n- baseline mAP=0.72\n\n## 最近进展\n- 完成数据清洗\n",
                encoding="utf-8",
            )
            (hub / "02_projects" / "demo" / "project.md").write_text(
                f"---\ntype: project\nsource_path: {proj}\n---\n# Demo\n",
                encoding="utf-8",
            )

            # Seed a pending_distill.jsonl marker as Stop hook would
            pending_file = hub / ".cache" / "pending_distill.jsonl"
            pending_file.parent.mkdir(parents=True, exist_ok=True)
            pending_file.write_text(
                json.dumps({
                    "time": "2026-12-29 12:00",
                    "agent": "agy",
                    "project": "demo",
                    "root": str(proj.resolve()),
                    "session_id": "s-1",
                    "changed_files": ["train.py"],
                }) + "\n",
                encoding="utf-8",
            )

            old_hub = os.environ.get("LLM_WIKI_HUB")
            os.environ["LLM_WIKI_HUB"] = str(hub)
            try:
                # 1. Draft consolidation & deduplication
                c_dr, out_dr, err_dr = run_cli("--root", str(proj), "consolidate", "--draft", "--json")
                self.assertEqual(c_dr, 0, err_dr)
                d_dr = json.loads(out_dr)
                self.assertTrue(d_dr["created"])

                c_dr2, out_dr2, _ = run_cli("--root", str(proj), "consolidate", "--draft", "--json")
                self.assertEqual(c_dr2, 0)
                self.assertTrue(json.loads(out_dr2).get("deduplicated"))

                # 2. Submit structured proposal with safe UPDATE, safe ADD, and metric CONFLICT
                prop_payload = {
                    "proposal_id": "prop-test-01",
                    "summary": "Update progress and test conflict guard",
                    "items": [
                        {
                            "item_id": "i-upd",
                            "action": "UPDATE",
                            "target_page": "hot",
                            "old_text": "- 完成数据清洗",
                            "new_text": "- 完成数据清洗与 5-fold 切分",
                            "evidence": "train.py",
                        },
                        {
                            "item_id": "i-conflict",
                            "action": "ADD",
                            "target_page": "hot",
                            "target_section": "## 当前指标",
                            "new_text": "- new run mAP=0.79",
                            "evidence": "eval.log",
                        },
                        {
                            "item_id": "i-drift",
                            "action": "UPDATE",
                            "target_page": "hot",
                            "old_text": "NON_EXISTENT_LINE",
                            "new_text": "- should escalate",
                        },
                    ],
                }
                prop_file = tmp_path / "submit.json"
                prop_file.write_text(json.dumps(prop_payload, ensure_ascii=False), encoding="utf-8")

                c_sub, out_sub, err_sub = run_cli("--root", str(proj), "consolidate", "--submit", str(prop_file), "--json")
                self.assertEqual(c_sub, 0, err_sub)
                sub_items = {it["item_id"]: it for it in json.loads(out_sub)["proposal"]["items"]}
                self.assertEqual(sub_items["i-upd"]["action"], "UPDATE")
                self.assertEqual(sub_items["i-conflict"]["action"], "CONFLICT")
                self.assertEqual(sub_items["i-drift"]["action"], "CONFLICT")

                # 3. Safe apply: applies i-upd, blocks i-conflict & i-drift, logs distill, clears pending_distill
                c_app, out_app, err_app = run_cli("--root", str(proj), "proposals", "apply", "prop-test-01", "--json")
                self.assertEqual(c_app, 0, err_app)
                d_app = json.loads(out_app)
                self.assertEqual([a["item_id"] for a in d_app["applied"]], ["i-upd"])
                self.assertEqual(len(d_app["blocked_conflicts"]), 2)
                self.assertIn("完成数据清洗与 5-fold 切分", hot_p.read_text(encoding="utf-8"))
                self.assertNotIn("mAP=0.79", hot_p.read_text(encoding="utf-8"))
                self.assertIn("Apply consolidation proposal prop-test-01", (proj / "wiki" / "log.md").read_text(encoding="utf-8"))
                self.assertEqual(pending_file.read_text(encoding="utf-8").strip(), "")

                # 4. Reject remaining conflict items cleanly
                c_rej, out_rej, err_rej = run_cli("--root", str(proj), "proposals", "reject", "prop-test-01", "--reason", "manual resolve", "--json")
                self.assertEqual(c_rej, 0, err_rej)
                self.assertEqual(json.loads(out_rej)["proposal_status"], "rejected")
            finally:
                if old_hub is None:
                    os.environ.pop("LLM_WIKI_HUB", None)
                else:
                    os.environ["LLM_WIKI_HUB"] = old_hub


if __name__ == "__main__":
    unittest.main()
