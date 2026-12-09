from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.docsync import flags_sync


def absl_flag(name: str, default: str, help_text: str) -> str:
    return f'ABSL_FLAG(bool, {name}, {default}, "{help_text}");\n'


class SourceParserTests(unittest.TestCase):
    def test_escapes_are_decoded(self) -> None:
        self.assertEqual(
            flags_sync._join_string_literals(r'"a:\n - b,\t\"c\"" "\\d \x41\101\0"'),
            'a:\n - b,\t"c"\\d AA\0',
        )

    def test_digit_separator_is_not_a_char_literal(self) -> None:
        text = ('ABSL_FLAG(uint32_t, budget, 50\'000, "Budget in ns");\n'
                'ABSL_FLAG(uint32_t, mask, 0xFFFF\'FFFF, "Mask");\n'
                'ABSL_FLAG(char8_t, digit, u8\'0\', "Digit");\n'
                "void F() { char c = ')'; }\n")
        decls = [(d["name"], d["default_expr"], d["description"])
                 for d in flags_sync.parse_absl_flags(text)]
        self.assertEqual(decls, [("budget", "50'000", "Budget in ns"),
                                 ("mask", "0xFFFF'FFFF", "Mask"),
                                 ("digit", "u8'0'", "Digit")])

    def test_server_declaration_wins_over_test_and_bench_redeclarations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            src = Path(temporary_dir)
            files = {
                "src/server/dfly_bench.cc": absl_flag("tcp_nodelay", "false", "bench"),
                "src/facade/dragonfly_connection.cc": absl_flag("tcp_nodelay", "true", "server"),
                "src/server/test_utils.cc": absl_flag("force_epoll", "false", "tests"),
                "src/server/dfly_main.cc": absl_flag("force_epoll", "false", "server")
                + "int main(int argc, char* argv[]) {}\n",
                "src/facade/ok_main.cc": absl_flag("port", "0", "no-op in ok_backend")
                + "int main(int argc, char* argv[]) {}\n",
                "src/server/main_service.cc": absl_flag("port", "6379", "server"),
            }
            for rel, text in files.items():
                (src / rel).parent.mkdir(parents=True, exist_ok=True)
                (src / rel).write_text(text)
            names = {"tcp_nodelay", "force_epoll", "port"}
            with redirect_stdout(io.StringIO()):
                grouped = flags_sync.extract_source_facts(src, names, groups={
                    "tcp_nodelay": "facade/dragonfly_connection.cc",
                    "force_epoll": "server/dfly_main.cc",
                })
                ungrouped = flags_sync.extract_source_facts(src, names)
        for facts in (grouped, ungrouped):
            self.assertEqual(facts["tcp_nodelay"]["description"], "server")
            self.assertEqual(facts["tcp_nodelay"]["default_expr"], "true")
            self.assertEqual(facts["force_epoll"]["description"], "server")
            self.assertEqual(facts["port"]["description"], "server")


class DryRunTests(unittest.TestCase):
    def test_dry_run_neither_calls_openai_nor_writes_the_page(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            flags_page = root / "flags.md"
            text = "### `--port`\n\n`default: 1`\n\nRedis port.\n"
            flags_page.write_text(text)
            facts = root / "facts.json"
            facts.write_text(json.dumps({"tag": "v2.0.0", "meta": {}, "data": {"flags": {
                "port": {"default": "6379", "description": "Redis port.", "type": "int32",
                         "group": "server/main_service.cc"},
            }}}))
            with (
                patch.multiple(flags_sync, FLAGS_PAGE=flags_page, SOURCE_DIR=root / "source",
                               create_client=lambda: self.fail("must not call OpenAI"),
                               load_or_capture_source=lambda *_a, **_k: self.fail("no source")),
                patch.object(flags_sync.sys, "argv",
                             ["flags_sync.py", "--facts", str(facts), "--dry-run"]),
                patch.dict(flags_sync.os.environ, {"OPENAI_API_KEY": "test"}),
                redirect_stdout(io.StringIO()) as out,
            ):
                flags_sync.main()
            self.assertEqual(flags_page.read_text(), text)
        self.assertIn("--dry-run", out.getvalue())


class PolishRunTests(unittest.TestCase):
    INTRO = "# Flags\n\n## Available Flags\n\n"
    PORT = "### `--port`\n  Redis port.\n\n  `default: 6379`\n\n"
    BIND = "### `--bind`\n  Bind address.\n\n  `default: \"\"`\n"
    ADDED = ("### `--MAXSEARCHRESULTS`\n  Maximum number of results that `FT.SEARCH` returns.\n\n"
             "  `default: 1000000`\n")

    def run_polish(self, markdown: str) -> tuple[int, str, str]:
        """(exit code, page, report) of a run whose LLM answers `markdown`."""
        usage = {"input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 0,
                 "response_status": "completed"}
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            flags_page = root / "flags.md"
            flags_page.write_text(self.INTRO + self.PORT + self.BIND)
            facts = root / "facts.json"
            facts.write_text(json.dumps({"tag": "v2.0.0", "meta": {}, "data": {"flags": {
                "port": {"default": "6379", "description": "Redis port.", "type": None,
                         "group": "server/main_service.cc"},
                "bind": {"default": '""', "description": "Bind address.", "type": None,
                         "group": "facade/dragonfly_listener.cc"},
                "MAXSEARCHRESULTS": {
                    "default": "1000000", "type": None, "group": "server/search/search_family.cc",
                    "description": "Maximum number of results from ft.search command"},
            }}}))
            with (
                patch.multiple(
                    flags_sync, FLAGS_PAGE=flags_page, SOURCE_DIR=root / "source",
                    create_client=lambda: SimpleNamespace(close=lambda: None),
                    call_llm=lambda *_a, **_k: ({"markdown": markdown, "notes": []}, usage),
                    load_or_capture_source=lambda *_a, **_k: {}),
                patch.object(flags_sync.sys, "argv", ["flags_sync.py", "--facts", str(facts)]),
                patch.dict(flags_sync.os.environ, {"OPENAI_API_KEY": "test"}),
                redirect_stdout(io.StringIO()) as out,
            ):
                code = flags_sync.main()
            return code, flags_page.read_text(), out.getvalue()

    def test_new_flag_is_added_and_reported_next_to_its_help_text(self) -> None:
        polished = self.INTRO + self.PORT + self.ADDED + "\n" + self.BIND
        code, page, report = self.run_polish(polished)
        self.assertEqual((code, page), (0, polished))
        self.assertIn("LLM polish: applied\n  refreshed 1 flag section(s)\n", report)
        self.assertIn("=== Sections written by the LLM (1) — compare each with the server's "
                      "help text, check where a new one was placed ===\n"
                      "  --MAXSEARCHRESULTS\n"
                      "    new:  after --port, before --bind\n"
                      "    help: Maximum number of results from ft.search command\n"
                      "    page: Maximum number of results that `FT.SEARCH` returns.\n"
                      "          `default: 1000000`\n", report)
        self.assertNotIn("kept the page's text", report)

    def test_new_flag_the_model_put_first_goes_to_the_end_of_the_page(self) -> None:
        code, page, report = self.run_polish(self.INTRO + self.ADDED + "\n" + self.PORT + self.BIND)
        self.assertEqual(code, 0)
        self.assertEqual(page, self.INTRO + self.PORT + self.BIND + "\n" + self.ADDED)
        self.assertIn("  --MAXSEARCHRESULTS\n"
                      "    new:  last on the page, after --bind (moved: the model put it above "
                      "the first section)\n", report)
        self.assertNotIn("kept the page's text", report)


class MergePolishTests(unittest.TestCase):
    MECH = ("# Flags\n\nIntro.\n\n## Available Flags\n\n"
            "### `--alpha`\n  Alpha flag.\n\n  `default: 1`\n\n"
            "### `--beta`\n  Beta flag.\n\n  `default: 2`\n\n"
            "### `--gamma`\n  Gamma flag.\n\n  `default: 3`\n")

    def polished(self) -> str:
        return ("# Flags\n\nIntro rewritten.\n\n## Available Flags\n\n"
                "### `--alpha`\n  Alpha flag, reworded.\n\n  `default: 1`\n\n"
                "### `--beta`\n  Beta flag with new help.\n\n  `default: 2`\n\n"
                "### `--beta_two`\n  New flag.\n\n  `default: 0`\n\n"
                "### `--gamma`\n  Gamma flag.\n\n  `default: 3`\n")

    def test_only_editable_and_new_sections_come_from_the_llm(self) -> None:
        merged, discarded, added, moved = flags_sync.merge_polish(
            self.MECH, self.polished(), {"beta", "beta_two"})
        self.assertEqual(moved, [])
        self.assertIn("Intro.\n", merged)
        self.assertNotIn("Intro rewritten", merged)
        self.assertIn("  Alpha flag.\n", merged)
        self.assertIn("  Beta flag with new help.\n", merged)
        self.assertEqual(discarded, ["alpha"])
        self.assertEqual(added, ["beta_two"])
        names = [s for s in flags_sync.parse_sections(merged)]
        self.assertEqual(names, ["alpha", "beta", "beta_two", "gamma"])

    def test_unchanged_page_is_byte_identical(self) -> None:
        self.assertEqual(flags_sync.merge_polish(self.MECH, self.MECH, set()),
                         (self.MECH, [], [], []))

    def test_new_section_after_the_last_one_keeps_spacing(self) -> None:
        polished = self.MECH + "\n### `--omega`\n  Last.\n\n  `default: 9`\n"
        # `gamma` now ends with a blank line: that is not an edit of its text.
        self.assertEqual(flags_sync.merge_polish(self.MECH, polished, {"omega"}),
                         (polished, [], ["omega"], []))

    def test_new_sections_above_the_first_one_go_to_the_end(self) -> None:
        first = "### `--Aaa`\n  Sorts first.\n\n  `default: 1`\n\n"
        second = "### `--aab`\n  Sorts second.\n\n  `default: 2`\n\n"
        late = "### `--beta_two`\n  Placed by the model.\n\n  `default: 0`\n\n"
        polished = (self.MECH.replace("### `--alpha`", first + second + "### `--alpha`")
                    .replace("### `--gamma`", late + "### `--gamma`"))
        merged, discarded, added, moved = flags_sync.merge_polish(
            self.MECH, polished, {"Aaa", "aab", "beta_two"})
        self.assertEqual(merged, self.MECH.replace("### `--gamma`", late + "### `--gamma`")
                         + "\n" + first + second.rstrip("\n") + "\n")
        self.assertEqual((discarded, added, moved), ([], ["Aaa", "aab", "beta_two"], ["Aaa", "aab"]))
        self.assertEqual(list(flags_sync.parse_sections(merged)),
                         ["alpha", "beta", "beta_two", "gamma", "Aaa", "aab"])

    def test_section_place(self) -> None:
        names = ["port", "bind", "dir"]
        self.assertEqual([flags_sync.section_place(names, k) for k in range(3)],
                         ["first on the page, before --bind", "after --port, before --dir",
                          "last on the page, after --bind"])
        self.assertEqual(flags_sync.section_place(["port"], 0), "first on the page")

    def test_flag_names_with_capital_letters_are_sections(self) -> None:
        page = self.MECH.replace(
            "### `--gamma`",
            "### `--MAXSEARCHRESULTS`\n  Limit.\n\n  `default: 1000000`\n\n### `--gamma`")
        sections = flags_sync.parse_sections(page)
        self.assertEqual(list(sections), ["alpha", "beta", "MAXSEARCHRESULTS", "gamma"])
        self.assertEqual(sections["beta"].body, "  Beta flag.\n\n  `default: 2`\n\n")
        self.assertEqual(sections["MAXSEARCHRESULTS"].default, "1000000")
        server = {name: {"default": section.default, "group": "server/a.cc"}
                  for name, section in sections.items()}

        # A documented flag is neither missing nor obsolete, and a new one is merged.
        text, mech = flags_sync.mechanical_pass(page, server, server)
        self.assertEqual((text, mech.missing_from_doc, mech.removed_from_doc), (page, [], []))
        _, mech = flags_sync.mechanical_pass(self.MECH, server, server)
        self.assertEqual(mech.missing_from_doc, ["MAXSEARCHRESULTS"])
        self.assertEqual(flags_sync.merge_polish(self.MECH, page, {"MAXSEARCHRESULTS"}),
                         (page, [], ["MAXSEARCHRESULTS"], []))
        self.assertEqual(flags_sync.validate_polish(page, server, set(server), {}), [])
        duplicated = page + "\n### `--MAXSEARCHRESULTS`\n  Again.\n\n  `default: 1000000`\n"
        self.assertIn("duplicate flag section(s): ['MAXSEARCHRESULTS']",
                      flags_sync.validate_polish(duplicated, server, set(server), {}))
        deduplicated, dropped = flags_sync.deduplicate_sections(duplicated)
        self.assertEqual(dropped, ["MAXSEARCHRESULTS"])
        self.assertEqual(list(flags_sync.parse_sections(deduplicated)), list(sections))

    def test_help_text_changes(self) -> None:
        sections = flags_sync.parse_sections(self.MECH)
        current = {"alpha": {"description": "a"}, "beta": {"description": "new"}, "gamma": {"description": "g"}}
        previous = {"alpha": {"description": "a"}, "beta": {"description": "old"}}
        changes = flags_sync.help_text_changes(sections, current, previous)
        self.assertEqual(changes, [{"flag": "beta", "previous_help": "old", "current_help": "new"}])



class EnumValueTests(unittest.TestCase):
    def test_a_mapping_line_documents_the_value(self) -> None:
        listed = "  Where:\n  - `0` — `NONE` — no compression.\n  - `3` — `MULTI_ENTRY_LZ4` — LZ4.\n"
        table = "| Value | Name |\n| --- | --- |\n| 3 | MULTI_ENTRY_LZ4 |\n"
        self.assertTrue(flags_sync.documents_enum_value(listed, "3", "MULTI_ENTRY_LZ4"))
        self.assertTrue(flags_sync.documents_enum_value(table, "3", "MULTI_ENTRY_LZ4"))

    def test_a_mention_without_the_mapping_does_not(self) -> None:
        prose = "  The server reports MULTI_ENTRY_LZ4, the mode added in v1.3.\n"
        self.assertFalse(flags_sync.documents_enum_value(prose, "3", "MULTI_ENTRY_LZ4"))
        self.assertFalse(flags_sync.documents_enum_value("  - `3` — `MULTI_ENTRY_LZ4X`\n",
                                                         "3", "MULTI_ENTRY_LZ4"))


if __name__ == "__main__":
    unittest.main()
