from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.docsync import compat_sync


class CheckoutTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_dir.cleanup)
        self.root = Path(temporary_dir.name)
        self.source = self.root / "source"
        self.checkout = self.root / "checkout"
        self.source.mkdir()
        self.git(self.source, "init", "--quiet")
        self.git(self.source, "config", "user.name", "Docsync Test")
        self.git(self.source, "config", "user.email", "docsync@example.com")
        self.commit("one", "v1")
        with redirect_stdout(io.StringIO()):
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v1", refresh=False,
            )

    @staticmethod
    def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
        )

    def commit(self, content: str, tag: str) -> None:
        (self.source / "content.txt").write_text(content, encoding="utf-8")
        self.git(self.source, "add", "content.txt")
        self.git(self.source, "commit", "--quiet", "-m", content)
        self.git(self.source, "tag", tag)

    def test_missing_cached_tag_is_fetched_and_checked_out(self) -> None:
        self.commit("two", "v2")

        output = io.StringIO()
        with redirect_stdout(output):
            resolved = compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v2", refresh=False,
            )

        self.assertEqual(resolved, self.checkout)
        self.assertEqual(
            self.git(self.checkout, "describe", "--tags", "--exact-match").stdout.strip(),
            "v2",
        )
        self.assertIn("fetching tags", output.getvalue())

    def rev(self, cwd: Path, ref: str) -> str:
        return self.git(cwd, "rev-parse", f"{ref}^{{commit}}").stdout.strip()

    def move_v1_upstream(self) -> None:
        (self.source / "content.txt").write_text("moved", encoding="utf-8")
        self.git(self.source, "commit", "--quiet", "-am", "moved")
        self.git(self.source, "tag", "--force", "v1")

    def test_checkout_is_retried_after_partially_failed_fetch(self) -> None:
        self.commit("two", "v2")
        self.move_v1_upstream()
        # A stale lock makes the v1 update fail (fetch exits non-zero) while the
        # new v2 tag is still installed.
        (self.checkout / ".git" / "refs" / "tags" / "v1.lock").write_text("")

        with redirect_stdout(io.StringIO()):
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v2", refresh=False,
            )

        self.assertEqual(self.rev(self.checkout, "HEAD"), self.rev(self.source, "v2"))

    def test_cached_tag_that_moved_upstream_is_refetched(self) -> None:
        self.move_v1_upstream()
        output = io.StringIO()
        with redirect_stdout(output):
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v1", refresh=False,
            )
        self.assertEqual(self.rev(self.checkout, "HEAD"), self.rev(self.source, "v1"))
        self.assertIn("moved upstream", output.getvalue())

    def test_moved_tag_is_refetched_with_refresh(self) -> None:
        self.move_v1_upstream()
        with redirect_stdout(io.StringIO()):
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v1", refresh=True,
            )
        self.assertEqual((self.checkout / "content.txt").read_text(), "moved")

    def test_cached_tag_deleted_upstream_is_an_error(self) -> None:
        self.git(self.source, "tag", "-d", "v1")
        with redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError) as raised:
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v1", refresh=False,
            )
        self.assertIn("no longer exists upstream", str(raised.exception))

    def test_tag_that_became_a_branch_upstream_recovers_with_refresh(self) -> None:
        self.git(self.source, "tag", "-d", "v1")
        self.git(self.source, "branch", "v1")
        with redirect_stdout(io.StringIO()):
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v1", refresh=True,
            )

    def test_revision_expressions_are_not_mistaken_for_tags(self) -> None:
        self.commit("two", "v2")
        with redirect_stdout(io.StringIO()):
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v2", refresh=False,
            )
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v2~1", refresh=False,
            )
        self.assertEqual(self.rev(self.checkout, "HEAD"), self.rev(self.source, "v1"))

    def test_source_dir_tag_missing_upstream_is_rejected(self) -> None:
        with (
            patch.object(compat_sync.dfly_refs, "upstream_tag_lookup", return_value=(True, None)),
            redirect_stdout(io.StringIO()),
            self.assertRaises(RuntimeError) as raised,
        ):
            compat_sync.verify_source_dir_ref(self.checkout, "v1")
        self.assertIn("does not exist upstream", str(raised.exception))

    def test_source_dir_inside_another_repo_has_no_commit(self) -> None:
        nested = self.checkout / "unpacked"
        nested.mkdir()
        self.assertIsNone(compat_sync.source_dir_commit(nested))
        self.assertEqual(compat_sync.source_dir_commit(self.checkout), self.rev(self.checkout, "HEAD"))

    def test_missing_source_dir_is_a_checkout_error(self) -> None:
        args = SimpleNamespace(dragonfly_source_dir=self.root / "missing", dragonfly_ref="v1")
        with self.assertRaises(RuntimeError):
            compat_sync.resolve_dragonfly_source(args)

    def test_source_dir_at_another_commit_than_ref_is_rejected(self) -> None:
        self.commit("two", "v2")
        with redirect_stdout(io.StringIO()):
            compat_sync.ensure_checkout(
                "fixture", str(self.source), self.checkout, "v2", refresh=False,
            )
        with (
            patch.object(compat_sync.dfly_refs, "upstream_tag_lookup", return_value=(False, None)),
            redirect_stdout(io.StringIO()),
        ):
            compat_sync.verify_source_dir_ref(self.checkout, "v2")
            with self.assertRaises(RuntimeError) as raised:
                compat_sync.verify_source_dir_ref(self.checkout, "v1")
        self.assertIn("--dragonfly-ref 'v1'", str(raised.exception))

    def test_unknown_ref_has_contextual_error(self) -> None:
        with redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError) as raised:
                compat_sync.ensure_checkout(
                    "fixture", str(self.source), self.checkout, "does-not-exist",
                    refresh=False,
                )

        message = str(raised.exception)
        self.assertIn("fixture ref 'does-not-exist'", message)
        self.assertIn(str(self.checkout), message)
        self.assertIn(": ", message)

    def test_main_reports_checkout_failure_without_traceback(self) -> None:
        stderr = io.StringIO()
        with (
            patch.object(compat_sync, "resolve_redis_source", return_value=self.source),
            patch.object(
                compat_sync,
                "resolve_dragonfly_source",
                side_effect=RuntimeError("missing ref"),
            ),
            patch.object(
                compat_sync.sys,
                "argv",
                ["compat_sync.py", "--redis-ref", "8.6.4", "--dragonfly-ref", "bad"],
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(stderr),
        ):
            self.assertEqual(compat_sync.main(), 2)

        self.assertEqual(
            stderr.getvalue().strip(),
            "ERROR: source checkout failed: missing ref",
        )


class ReviewFailureTests(unittest.TestCase):
    def test_main_writes_deterministic_artifacts_before_review_failure_exit(self) -> None:
        row = compat_sync.CompatRow("String", "GET", "supported")
        assessment = compat_sync.Assessment(row, "supported", "")
        review_error = {
            "type": "review-error",
            "command": "GET",
            "family": "String",
            "status": "supported",
            "message": "temporary API failure",
        }
        review_flag = {
            "type": "review-flag",
            "command": "SET",
            "family": "String",
            "status": "supported",
            "suggested_status": "partial",
            "message": "A concrete option may be missing.",
        }

        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            generated = root / "generated"
            args = SimpleNamespace(
                add_missing_rows=False,
                filter=[],
                input=root / "compatibility.md",
                limit=0,
                output=root / "compatibility.md",
                progress_every=0,
                review=True,
                review_model="gpt-5.6-terra",
                review_workers=1,
                write_table=True,
            )
            parser = SimpleNamespace(parse_args=lambda: args)

            def write_artifacts(out_dir, *_args, extra_tasks=None, **_kwargs):
                out_dir.mkdir(parents=True)
                (out_dir / "tasks.json").write_text(
                    json.dumps({"tasks": extra_tasks or []}), encoding="utf-8",
                )

            stderr = io.StringIO()
            with (
                patch.dict(os.environ, {"OPENAI_API_KEY": "test"}, clear=True),
                patch.multiple(
                    compat_sync,
                    add_cli_args=lambda: parser,
                    create_client=lambda: SimpleNamespace(close=lambda: None),
                    REPO_ROOT=root,
                    COMPAT_GENERATED=generated,
                    resolve_redis_source=lambda _args: root,
                    resolve_dragonfly_source=lambda _args: root,
                    parse_compat_table=lambda _path: ("before\n", [row], "after\n"),
                    load_redis_specs_from_checkout=lambda _root: {},
                    resolve_module_sources=lambda _args: {"search": root},
                    load_module_specs=lambda _dirs: {
                        "GET": compat_sync.RedisCommandSpec("GET"),
                    },
                    module_source_versions=lambda _dirs: {"search": "test@sha"},
                    DragonflySource=lambda _root: SimpleNamespace(registered={"GET"}),
                    missing_command_tasks=lambda *_args: [],
                    build_assessments=lambda *_args: [assessment],
                    review_assessments=lambda *_args: ([review_flag], [review_error]),
                    write_artifacts=write_artifacts,
                    verification_note=lambda _args: "verified",
                    render_compat_table=lambda *_args: "rendered\n",
                ),
                redirect_stdout(io.StringIO()),
                redirect_stderr(stderr),
            ):
                result = compat_sync.main()

            self.assertEqual(result, 2)
            artifact_dirs = list(generated.iterdir())
            self.assertEqual(len(artifact_dirs), 1)
            payload = json.loads((artifact_dirs[0] / "tasks.json").read_text())
            self.assertEqual(payload["tasks"], [review_flag, review_error])
            self.assertEqual(args.output.read_text(), "rendered\n")
            self.assertIn("deterministic outputs were written", stderr.getvalue())


class UnresolvedImplementationTests(unittest.TestCase):
    """main() on a source tree: the table is written only when the handler
    source of every registered command was found."""

    PAGE = (
        "# Command compatibility\n"
        "\n"
        "| Command Family | Command | Dragonfly Support | Details |\n"
        "|:--|:--|:--|:--|\n"
        '| <span class="family">String</span> | <span class="command">GET</span> | {support} | {details} |\n'
        "\n"
        "Verification: Dragonfly v2.1.0; Redis 8.6.4; modules: BF, CF, CMS, FT, JSON, TDIGEST, TOPK, TS.\n"
    )
    SUPPORTED = '<span class="support supported">Fully supported</span>'
    PARTIAL = '<span class="support partial">Partially supported</span>'

    def run_main(self, chain: str, support: str, details: str) -> SimpleNamespace:
        temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_dir.cleanup)
        root = Path(temporary_dir.name)
        server = root / "dfly" / "src" / "server"
        server.mkdir(parents=True)
        (server / "string_family.cc").write_text(textwrap.dedent(
            f"""
            void CmdGet(CmdArgList args, CommandContext* cmd_cntx) {{
              cmd_cntx->rb()->SendOk();
            }}

            void StringFamily::Register(CommandRegistry* registry) {{
              *registry << CI{{"GET", CO::READONLY | CO::FAST, 2, 1, 1}}{chain};
            }}
            """), encoding="utf-8")
        page = root / "compatibility.md"
        page.write_text(self.PAGE.format(support=support, details=details), encoding="utf-8")
        before = page.read_text(encoding="utf-8")
        args = SimpleNamespace(
            add_missing_rows=False, filter=[], limit=0, input=page, output=page,
            progress_every=0, review=False, write_table=True,
            dragonfly_ref="v2.2.0", redis_ref="8.6.4",
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.multiple(
                compat_sync,
                add_cli_args=lambda: SimpleNamespace(parse_args=lambda: args),
                REPO_ROOT=root,
                COMPAT_GENERATED=root / "generated",
                resolve_redis_source=lambda _args: root,
                resolve_dragonfly_source=lambda _args: root / "dfly",
                load_redis_specs_from_checkout=lambda _root: {
                    "GET": compat_sync.RedisCommandSpec("GET", group="string", tokens=["EX"]),
                },
                resolve_module_sources=lambda _args: {},
                load_module_specs=lambda _dirs: {"GET": compat_sync.RedisCommandSpec(
                    "GET", group="string", tokens=["EX"])},
                module_source_versions=lambda _dirs: {},
                source_dir_commit=lambda _root: None,
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = compat_sync.main()
        [artifacts] = (root / "generated").iterdir()
        return SimpleNamespace(
            code=code, before=before, page=page.read_text(encoding="utf-8"),
            stdout=stdout.getvalue(), stderr=stderr.getvalue(),
            tasks=json.loads((artifacts / "tasks.json").read_text())["tasks"],
            draft=(artifacts / "draft_table.md").read_text(encoding="utf-8"),
        )

    def test_v2_2_0_registration_chain_is_assessed_and_written(self) -> None:
        run = self.run_main(".SetAclCategories(kRead).HFUNC(Get)", self.SUPPORTED, "")

        self.assertEqual(run.code, 0, run.stderr)
        self.assertEqual(run.stderr, "")
        # The handler body was read: it does not parse EX.
        self.assertIn(f"| {self.PARTIAL} | Missing: EX. |", run.page)
        self.assertIn("Verification: Dragonfly v2.2.0; Redis 8.6.4;", run.page)
        self.assertEqual(run.page, run.draft)

    def test_table_is_not_written_when_a_handler_source_is_not_found(self) -> None:
        run = self.run_main(".SetCoroutine(&CmdGet)", self.PARTIAL, "Missing: EX.")

        self.assertEqual(run.code, 2)
        self.assertEqual(run.page, run.before)
        self.assertIn("--write-table refused: handler source not found", run.stdout)
        self.assertIn("ERROR: handler source not found for 1 registered command(s): GET.",
                      run.stderr)
        self.assertIn("the table was not written", run.stderr)
        self.assertIn("tools/docsync/dfly_registry.py", run.stderr)
        # The row is reported and keeps its curated label in the draft.
        self.assertEqual(
            [(task["type"], task["command"]) for task in run.tasks],
            [("unresolved-implementation", "GET")],
        )
        self.assertIn(f"| {self.PARTIAL} | Missing: EX. |", run.draft)
        self.assertIn("String / GET: Dragonfly registers GET, but its handler source was not "
                      "found", run.stdout)


class CuratedDetailsTests(unittest.TestCase):
    def apply(self, curated: tuple[str, str], derived: tuple[str, str]):
        row = compat_sync.CompatRow("Server", "MEMORY USAGE", curated[0], curated[1])
        assessment = compat_sync.Assessment(row, derived[0], derived[1],
                                            deterministic_change=True)
        [out], change_log = compat_sync.assessments_to_rows([row], [assessment])
        return out, change_log

    def test_prose_in_a_missing_list_is_not_an_option_token(self) -> None:
        row = compat_sync.CompatRow("Server", "MEMORY USAGE", "partial",
                                    "Missing: SAMPLES, which is accepted but ignored.")
        self.assertEqual(compat_sync._curated_missing_tokens(row), {"SAMPLES"})
        self.assertEqual(compat_sync._missing_tokens("Missing: MALLOC-STATS, ignored."),
                         {"MALLOC-STATS"})

    def test_note_on_an_unchanged_unsupported_row_is_kept_and_rendered(self) -> None:
        out, change_log = self.apply(("unsupported", "Use MEMORY DECOMMIT instead."),
                                     ("unsupported", ""))
        self.assertEqual(out.details, "Use MEMORY DECOMMIT instead.")
        self.assertEqual(change_log, [])
        self.assertIn("Use MEMORY DECOMMIT instead.",
                      compat_sync.render_compat_table("", [out], ""))

    def test_curated_wording_is_kept_while_the_missing_options_are_the_same(self) -> None:
        curated = "Missing: SAMPLES, which is accepted but ignored."
        out, change_log = self.apply(("partial", curated), ("partial", "Missing: SAMPLES."))
        self.assertEqual(out.details, curated)
        self.assertEqual(change_log, [])

    def test_tokens_with_digits_are_options(self) -> None:
        self.assertEqual(compat_sync._missing_tokens("Missing: ANDOR, DIFF1, ONE."),
                         {"ANDOR", "DIFF1", "ONE"})

    def test_missing_list_on_a_non_partial_row_is_not_kept(self) -> None:
        out, [entry] = self.apply(("supported", "Missing: BIT."), ("supported", ""))
        self.assertEqual(out.details, "")
        self.assertEqual(entry["replaced_details"], "Missing: BIT.")

    def test_wording_that_names_another_option_is_not_kept(self) -> None:
        row = compat_sync.CompatRow("Connection", "CLIENT KILL", "partial",
                                    "Missing: MAXAGE, SKIPME, USER, laddr.")
        a = compat_sync.Assessment(row, "partial", "Missing: MAXAGE, SKIPME, USER.",
                                   deterministic_change=True,
                                   option_tokens=["LADDR", "MAXAGE", "SKIPME", "USER"])
        [out], [entry] = compat_sync.assessments_to_rows([row], [a])
        self.assertEqual(out.details, "Missing: MAXAGE, SKIPME, USER.")
        self.assertEqual(entry["replaced_details"], "Missing: MAXAGE, SKIPME, USER, laddr.")

    def test_escaped_pipe_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            page = Path(temporary_dir) / "compatibility.md"
            page.write_text(
                "| Command Family | Command | Dragonfly Support | Details |\n"
                "|:--|:--|:--|:--|\n"
                '| <span class="family">Server</span> | <span class="command">MEMORY PURGE</span> '
                '| <span class="support unsupported">Unsupported</span> | Use A \\| B instead. |\n'
            )
            before, rows, after = compat_sync.parse_compat_table(page)
            self.assertEqual(rows[0].details, "Use A | B instead.")
            first = compat_sync.render_compat_table(before, rows, after)
            page.write_text(first)
            before, rows, after = compat_sync.parse_compat_table(page)
            self.assertEqual(rows[0].details, "Use A | B instead.")
            self.assertEqual(compat_sync.render_compat_table(before, rows, after), first)

    def test_curated_text_is_replaced_and_logged_when_the_verdict_changes(self) -> None:
        curated = "Missing: SAMPLES, which is accepted but ignored."
        for derived in (("partial", "Missing: SAMPLES, TOP."), ("supported", "")):
            out, [entry] = self.apply(("partial", curated), derived)
            self.assertEqual(out.details, derived[1])
            self.assertEqual(entry["replaced_details"], curated)


class DirtyWriteTableTests(unittest.TestCase):
    def test_write_table_is_refused_for_a_dirty_labelled_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            dfly = root / "dfly"
            (dfly / "src").mkdir(parents=True)
            for args in (["init", "--quiet"], ["config", "user.name", "T"],
                         ["config", "user.email", "t@example.com"]):
                subprocess.run(["git", *args], cwd=dfly, check=True, capture_output=True)
            (dfly / "src" / "a.cc").write_text("one")
            subprocess.run(["git", "add", "."], cwd=dfly, check=True, capture_output=True)
            subprocess.run(["git", "commit", "--quiet", "-m", "one"], cwd=dfly, check=True,
                           capture_output=True)
            (dfly / "src" / "a.cc").write_text("edited")
            page = root / "compatibility.md"
            page.write_text("original\n")
            args = SimpleNamespace(
                add_missing_rows=False, filter=[], limit=0, input=page, output=page,
                progress_every=0, review=False, write_table=True, dragonfly_ref="v2.0.0",
            )
            stderr = io.StringIO()
            with (
                patch.multiple(
                    compat_sync,
                    add_cli_args=lambda: SimpleNamespace(parse_args=lambda: args),
                    resolve_redis_source=lambda _args: root,
                    resolve_dragonfly_source=lambda _args: dfly,
                    parse_compat_table=lambda _path: ("", [], ""),
                    load_redis_specs_from_checkout=lambda _root: {},
                    resolve_module_sources=lambda _args: {},
                    load_module_specs=lambda _dirs: {"GET": compat_sync.RedisCommandSpec("GET")},
                    module_source_versions=lambda _dirs: {},
                    DragonflySource=lambda _root: self.fail("must stop before indexing"),
                ),
                redirect_stdout(io.StringIO()),
                redirect_stderr(stderr),
            ):
                self.assertEqual(compat_sync.main(), 2)
            self.assertEqual(page.read_text(), "original\n")
            self.assertIn("--write-table refused", stderr.getvalue())


class DragonflySourceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_dir.cleanup)
        self.root = Path(temporary_dir.name)
        self.server = self.root / "src" / "server"
        self.server.mkdir(parents=True)

    def write_source(self, name: str, source: str) -> None:
        (self.server / name).write_text(textwrap.dedent(source), encoding="utf-8")

    def test_follows_callbacks_templates_and_unique_shared_helpers(self) -> None:
        self.write_source(
            "family_utils.h",
            """
            template <class P = long> consteval auto ExpiryOneOf() {
              return OneOf("", TagValue<P>("EX", nullptr));
            }

            template <class P = long> consteval auto ExpiryOrPersist() {
              return OneOf("", ExpiryOneOf<P>(), Exist("PERSIST", nullptr));
            }
            """,
        )
        self.write_source(
            "example_family.cc",
            """
            Args ParseExpireArgs(Parser* parser) {
              return parser->Options("NX", "XX");
            }

            void CmdExpire(Parser parser) {
              parser.Next(ParseExpireArgs);
            }

            template <Output output>
            void ExpireTimeGeneric(Parser parser) {
              parser.ExpectTag("FIELDS");
            }

            void CmdExpireTime(Parser parser) {
              ExpireTimeGeneric<Output::Milliseconds>(parser);
            }

            void CmdGetEx(Parser parser) {
              auto options = ExpiryOrPersist<Value>();
            }

            void Register(Registry* registry) {
              *registry << CI{"EXPIRE", 0}.HFUNC(Expire)
                        << CI{"HPEXPIRETIME", 0}.HFUNC(ExpireTime)
                        << CI{"GETEX", 0}.HFUNC(GetEx);
            }
            """,
        )

        source = compat_sync.DragonflySource(self.root)

        expire = source.implementation("EXPIRE")
        self.assertTrue(compat_sync._token_honored("NX", expire))
        self.assertTrue(compat_sync._token_honored("XX", expire))
        self.assertTrue(
            compat_sync._token_honored("FIELDS", source.implementation("HPEXPIRETIME")),
        )
        getex = source.implementation("GETEX")
        self.assertTrue(compat_sync._token_honored("EX", getex))
        self.assertTrue(compat_sync._token_honored("PERSIST", getex))

    def test_includes_only_the_referenced_file_scope_grammar(self) -> None:
        self.write_source(
            "example_family.cc",
            """
            constexpr auto kUsedGrammar =
                Compile(Options(Exist("USED", nullptr)));
            constexpr auto kUnusedGrammar =
                Compile(Options(Exist("UNRELATED", nullptr)));

            void CmdCompiled(Parser parser) {
              kUsedGrammar.Apply(&parser);
            }

            void Register(Registry* registry) {
              *registry << CI{"COMPILED", 0}.HFUNC(Compiled);
            }
            """,
        )

        implementation = compat_sync.DragonflySource(self.root).implementation("COMPILED")

        self.assertTrue(compat_sync._token_honored("USED", implementation))
        self.assertFalse(compat_sync._token_honored("UNRELATED", implementation))

    def test_default_braces_do_not_absorb_a_sibling_function(self) -> None:
        source = """
            void ParseCount(Parser* parser, string_view error = {}) {
              parser->Check("ANY");
            }

            void ParseSibling(Parser* parser) {
              parser->Check("UNRELATED");
            }
        """
        text = textwrap.dedent(source)

        span = compat_sync._find_definition_in_text(text, "ParseCount")

        self.assertIsNotNone(span)
        assert span is not None
        body = text[span[0]:span[1]]
        self.assertIn('"ANY"', body)
        self.assertNotIn('"UNRELATED"', body)

    def test_trailing_return_function_does_not_absorb_a_sibling(self) -> None:
        text = textwrap.dedent(
            """
            auto First(Parser* parser) -> Result {
              return Parse(parser);
            }

            void Sibling(Parser* parser) {
              parser->Check("UNRELATED");
            }
            """,
        )

        span = compat_sync._find_definition_in_text(text, "First")

        self.assertIsNotNone(span)
        assert span is not None
        body = text[span[0]:span[1]]
        self.assertIn("return Parse(parser);", body)
        self.assertNotIn('"UNRELATED"', body)
        self.assertEqual(
            [match.group("name") for match in compat_sync._FN_DEF_RE.finditer(text)],
            ["First", "Sibling"],
        )

    def test_mapnext_does_not_walk_sibling_subcommand_callbacks(self) -> None:
        body = (
            'parser.MapNext("CREATE", &CreateGroup, '
            '"SETID", &SetId);'
        )

        self.assertEqual(compat_sync._delegate_callees(body, set()), [])

    def test_follows_family_manager_run_for_parent_subcommands(self) -> None:
        self.write_source(
            "memory_cmd.cc",
            """
            void MemoryCmd::Run(Parser parser) {
              string subcommand = parser.Next();
              if (subcommand == "STATS") {
                SendStats();
              }
            }
            """,
        )
        self.write_source(
            "server_family.cc",
            """
            void ServerFamily::Memory(Parser parser) {
              MemoryCmd memory_cmd;
              memory_cmd.Run(parser);
            }

            void Register(Registry* registry) {
              *registry << CI{"MEMORY", 0}.HFUNC(Memory);
            }
            """,
        )

        source = compat_sync.DragonflySource(self.root)

        self.assertTrue(source.command_exists("MEMORY STATS"))
        self.assertFalse(source.command_exists("MEMORY UNKNOWN"))

    def test_curated_tokens_missing_from_upstream_spec_are_rechecked(self) -> None:
        self.write_source(
            "bloom_family.cc",
            """
            void CmdInfo(Parser parser) {
              parser.Check("CAPACITY");
            }

            void Register(Registry* registry) {
              *registry << CI{"BF.INFO", 0}.HFUNC(Info);
            }
            """,
        )
        row = compat_sync.CompatRow(
            family="Bloom Filter",
            command="BF.INFO",
            status="partial",
            details="Missing: ERROR, TIGHTENING.",
        )
        spec = compat_sync.RedisCommandSpec(
            name="BF.INFO",
            group="bf",
            tokens=["CAPACITY"],
        )

        assessment = compat_sync.deterministic_assessment(
            row,
            spec,
            compat_sync.DragonflySource(self.root),
        )

        self.assertEqual(assessment.proposed_status, "partial")
        self.assertEqual(
            assessment.unsupported_details,
            "Missing: ERROR, TIGHTENING.",
        )
        self.assertIn("upstream-spec-gap", {task["type"] for task in assessment.tasks})

    def test_public_module_source_supplement_fills_commands_json_gap(self) -> None:
        module = self.root / "module"
        (module / "src").mkdir(parents=True)
        (module / "commands.json").write_text("{}", encoding="utf-8")
        (module / "src" / "rebloom.c").write_text(
            'RegisterCommand(ctx, "cf.compact", Handler, "readonly", "read");',
            encoding="utf-8",
        )

        specs = compat_sync.load_module_specs({"bloom": module})

        self.assertIn("CF.COMPACT", specs)
        self.assertEqual(specs["CF.COMPACT"].group, "cf")

    def test_reply_builder_literal_does_not_honor_an_option(self) -> None:
        # v2.1.0: the CLIENT TRACKINGINFO reply has a "redirect" field. CLIENT
        # TRACKING never parses REDIRECT, but its implementation text is the
        # parent CLIENT handler, which also walks the TRACKINGINFO sibling.
        self.write_source(
            "server_family.cc",
            """
            void ClientTracking(CmdArgParser parser, CommandContext* cmd_cntx) {
              if (parser.Check("ON")) {
                is_on = true;
              } else if (!parser.Check("OFF")) {
                return cmd_cntx->SendError(kSyntaxErr);
              }
              if (parser.Check("OPTIN")) {
                option = Tracking::OPTIN;
              } else if (parser.Check("OPTOUT")) {
                option = Tracking::OPTOUT;
              } else if (parser.Check("NOLOOP")) {
                noloop = true;
              }
              return cmd_cntx->rb()->SendOk();
            }

            void ClientTrackingInfo(ParsedArgs args, CommandContext* cmd_cntx) {
              auto* rb = static_cast<RedisReplyBuilder*>(cmd_cntx->rb());
              rb->StartCollection(3, CollectionType::MAP);
              rb->SendBulkString("flags");
              rb->SendBulkStrArr(flags, CollectionType::SET);
              rb->SendBulkString("redirect");
              // REDIRECT is not supported, so 0 means tracking is on without redirection.
              rb->SendLong(is_on ? 0 : -1);
              rb->SendBulkString("prefixes");
              rb->SendEmptyArray();
            }

            void ServerFamily::Client(CmdArgParser parser, CommandContext* cmd_cntx) {
              string sub_cmd = absl::AsciiStrToUpper(parser.Next<string_view>());
              if (sub_cmd == "TRACKING") {
                return ClientTracking(CmdArgParser{sub_args}, cmd_cntx);
              } else if (sub_cmd == "TRACKINGINFO") {
                return ClientTrackingInfo(sub_args, cmd_cntx);
              }
            }

            void ServerFamily::Register(CommandRegistry* registry) {
              *registry << CI{"CLIENT", 0}.HFUNC(Client);
            }
            """,
        )
        source = compat_sync.DragonflySource(self.root)

        implementation = source.implementation("CLIENT TRACKING")
        self.assertIn('rb->SendBulkString("redirect");', implementation)
        self.assertTrue(compat_sync._token_honored("OPTIN", implementation))
        self.assertFalse(compat_sync._token_honored("REDIRECT", implementation))
        self.assertTrue(source.command_exists("CLIENT TRACKINGINFO"))

        row = compat_sync.CompatRow(
            family="Connection",
            command="CLIENT TRACKING",
            status="partial",
            details="Missing: BCAST, PREFIX, REDIRECT.",
        )
        spec = compat_sync.RedisCommandSpec(
            name="CLIENT TRACKING",
            group="connection",
            tokens=["ON", "OFF", "REDIRECT", "PREFIX", "BCAST", "OPTIN", "OPTOUT", "NOLOOP"],
        )
        assessment = compat_sync.deterministic_assessment(row, spec, source)

        self.assertEqual(assessment.proposed_status, "partial")
        self.assertEqual(assessment.unsupported_details, "Missing: BCAST, PREFIX, REDIRECT.")

    def test_registration_with_a_call_before_the_handler_is_assessed(self) -> None:
        # v2.2.0 registers FT.* as CI{...}.SetAclCategories(...).HFUNC(FtSearch).
        # The handler was not found, no option could be checked, and the rows
        # came out "Fully supported".
        (self.server / "search").mkdir()
        self.write_source(
            "search/search_family.cc",
            """
            void CmdFtSearch(CmdArgList args, CommandContext* cmd_cntx) {
              CmdArgParser parser{args};
              if (parser.Check("NOCONTENT")) {}
            }

            void SearchFamily::Register(CommandRegistry* registry) {
              *registry << CI{"FT.SEARCH", kReadOnlyMask, -3, 0, 0}
                               .SetAclCategories(kQuery)
                               .HFUNC(FtSearch);
            }
            """,
        )
        source = compat_sync.DragonflySource(self.root)

        self.assertEqual(source.registered, {"FT.SEARCH"})
        self.assertIsNone(source.unresolved_handler("FT.SEARCH"))
        row = compat_sync.CompatRow("Search", "FT.SEARCH", "partial",
                                    "Missing: NOCONTENT, WITHSCORES.")
        spec = compat_sync.RedisCommandSpec(
            name="FT.SEARCH", group="search", tokens=["NOCONTENT", "WITHSCORES"],
        )
        assessment = compat_sync.deterministic_assessment(row, spec, source)

        self.assertEqual(assessment.proposed_status, "partial")
        self.assertEqual(assessment.unsupported_details, "Missing: WITHSCORES.")
        self.assertTrue(assessment.deterministic_change)

    def test_handler_macro_selects_the_command_handler(self) -> None:
        # generic_family.cc: Renamer::Rename stands above the RENAME handler, and
        # v2.1.0 server_family.cc calls tracker.Wait() in a condition above the
        # WAIT handler. Both were taken for the handler body.
        self.write_source(
            "generic_family.cc",
            """
            ErrorReply Renamer::Rename(bool destination_should_not_exist) {
              if (parser.Check("NOTRENAME")) {}
            }

            void GenericFamily::Rename(CmdArgParser parser, CommandContext* cmd_cntx) {
              if (parser.Check("NX")) {}
            }

            #define HFUNC(x) SetHandler(&GenericFamily::x)

            void GenericFamily::Register(CommandRegistry* registry) {
              *registry << CI{"RENAME", CO::JOURNALED, 3, 1, 2}.HFUNC(Rename);
            }
            """,
        )
        self.write_source(
            "server_family.cc",
            """
            void ServerFamily::Shutdown() {
              if (!tracker.Wait(kDispatchTimeout)) {
                parser.Check("NOTWAIT");
              }
            }

            void ServerFamily::Wait(CmdArgParser parser, CommandContext* cmd_cntx) {
              if (parser.Check("NUMREPLICAS")) {}
            }

            #define HFUNC(x) SetHandler(HandlerFunc(this, &ServerFamily::x))

            void ServerFamily::Register(CommandRegistry* registry) {
              *registry << CI{"WAIT", CO::NOSCRIPT, 3, 0, 0}.HFUNC(Wait);
            }
            """,
        )
        source = compat_sync.DragonflySource(self.root)

        rename = source.handler_impl("RENAME")
        self.assertTrue(compat_sync._token_honored("NX", rename))
        self.assertFalse(compat_sync._token_honored("NOTRENAME", rename))
        wait = source.handler_impl("WAIT")
        self.assertTrue(compat_sync._token_honored("NUMREPLICAS", wait))
        self.assertFalse(compat_sync._token_honored("NOTWAIT", wait))

    def test_hidden_acl_only_entry_is_assessed_through_its_container(self) -> None:
        self.write_source(
            "server_family.cc",
            """
            void ClientKill(CmdArgParser parser, CommandContext* cmd_cntx) {
              if (parser.Check("LADDR")) {}
              cmd_cntx->rb()->SendLong(KillClients());
            }

            void ServerFamily::Client(CmdArgParser parser, CommandContext* cmd_cntx) {
              string sub_cmd = absl::AsciiStrToUpper(parser.Next<string_view>());
              if (sub_cmd == "KILL") {
                return ClientKill(parser, cmd_cntx);
              }
            }

            void ServerFamily::Register(CommandRegistry* registry) {
              *registry << CI{"CLIENT", CO::NOSCRIPT, -2, 0, 0, acl::kClient}.HFUNC(Client)
                        << CI{"CLIENT KILL", CO::HIDDEN, -1, 0, 0, acl::kClientAdmin};
            }
            """,
        )
        source = compat_sync.DragonflySource(self.root)

        self.assertEqual(source.registered, {"CLIENT"})
        self.assertIsNone(source.unresolved_handler("CLIENT KILL"))
        self.assertTrue(source.command_exists("CLIENT KILL"))
        spec = compat_sync.RedisCommandSpec(
            name="CLIENT KILL", group="connection", tokens=["LADDR", "MAXAGE"],
        )
        self.assertEqual(source.missing_options("CLIENT KILL", spec), ["MAXAGE"])

    def test_registered_command_without_handler_source_keeps_the_curated_row(self) -> None:
        self.write_source(
            "example_family.cc",
            """
            void Register(Registry* registry) {
              *registry << CI{"NEWFORM", 0}.SetCoroutine(&NewForm)
                        << CI{"NOBODY", 0}.HFUNC(DefinedNowhere);
            }
            """,
        )
        source = compat_sync.DragonflySource(self.root)

        self.assertEqual(source.registered, {"NEWFORM", "NOBODY"})
        # A handler call the parser does not know, and a handler defined nowhere.
        self.assertEqual(source.unresolved_handler("NEWFORM"), "NEWFORM")
        self.assertEqual(source.unresolved_handler("NOBODY"), "NOBODY")
        # A subcommand is assessed from the container that dispatches it.
        self.assertEqual(source.unresolved_handler("NOBODY SUB"), "NOBODY")
        self.assertIsNone(source.unresolved_handler("ABSENT"))
        self.assertIsNone(source.unresolved_handler("ABSENT SUB"))

        spec = compat_sync.RedisCommandSpec(name="NEWFORM", group="generic", tokens=["A", "B"])
        with self.assertRaises(LookupError):
            source.missing_options("NEWFORM", spec)

        rows, assessments = [], []
        for command, registered in (("NEWFORM", "NEWFORM"), ("NOBODY SUB", "NOBODY")):
            row = compat_sync.CompatRow("Generic", command, "partial", "Missing: A.")
            assessment = compat_sync.deterministic_assessment(row, spec, source)
            self.assertEqual(assessment.proposed_status, "partial")
            self.assertEqual(assessment.unsupported_details, "Missing: A.")
            self.assertFalse(assessment.deterministic_change)
            [task] = assessment.tasks
            self.assertEqual(task["type"], "unresolved-implementation")
            self.assertEqual(task["registered_command"], registered)
            rows.append(row)
            assessments.append(assessment)

        self.assertEqual(compat_sync.unresolved_implementations(assessments),
                         {"NEWFORM": ["NEWFORM"], "NOBODY": ["NOBODY SUB"]})
        self.assertEqual(compat_sync.assessments_to_rows(rows, assessments), (rows, []))

    def test_registered_subcommand_is_not_assessed_from_its_container(self) -> None:
        self.write_source(
            "acl_family.cc",
            """
            void AclFamily::Acl(CmdArgParser parser, CommandContext* cmd_cntx) {
              cmd_cntx->SendError("Wrong number of arguments for acl command");
            }

            void AclFamily::List(CmdArgParser parser, CommandContext* cmd_cntx) {
              cmd_cntx->rb()->SendOk();
            }

            void AclFamily::SetUser(CmdArgParser parser, CommandContext* cmd_cntx) {
              if (parser.Check("RESET")) {}
            }

            #define HFUNC(x) SetHandler(HandlerFunc(this, &AclFamily::x))

            void AclFamily::Register(CommandRegistry* registry) {
              *registry << CI{"ACL", 0}.HFUNC(Acl)
                        << CI{"ACL LIST", 0}.HFUNC(List)
                        << CI{"ACL SETUSER", 0}.SetCoroutine(&AclFamily::SetUser);
            }
            """,
        )
        source = compat_sync.DragonflySource(self.root)

        self.assertEqual(source.registered, {"ACL", "ACL LIST", "ACL SETUSER"})
        # ACL SETUSER names its handler with a call the parser does not know.
        # ACL is readable, but its code is not the source of ACL SETUSER.
        self.assertEqual(source.unresolved_handler("ACL SETUSER"), "ACL SETUSER")
        self.assertEqual(source.handler_impl("ACL SETUSER"), "")
        self.assertEqual(source.implementation("ACL SETUSER"), "")
        # A subcommand whose own handler was read, and one with no registration
        # of its own: ACL dispatches it.
        self.assertIsNone(source.unresolved_handler("ACL LIST"))
        self.assertIn("AclFamily::List", source.handler_impl("ACL LIST"))
        self.assertIsNone(source.unresolved_handler("ACL WHOAMI"))
        self.assertIn("AclFamily::Acl", source.handler_impl("ACL WHOAMI"))

        row = compat_sync.CompatRow("Server", "ACL SETUSER", "supported", "")
        spec = compat_sync.RedisCommandSpec(name="ACL SETUSER", group="server", tokens=["RESET"])
        assessment = compat_sync.deterministic_assessment(row, spec, source)
        self.assertEqual(assessment.proposed_status, "supported")
        self.assertFalse(assessment.deterministic_change)
        [task] = assessment.tasks
        self.assertEqual(task["type"], "unresolved-implementation")
        self.assertEqual(task["registered_command"], "ACL SETUSER")
        self.assertEqual(compat_sync.unresolved_implementations([assessment]),
                         {"ACL SETUSER": ["ACL SETUSER"]})

    def test_reply_call_scan_skips_comments_and_keeps_rejections(self) -> None:
        text = textwrap.dedent(
            """
            void CmdExample(CmdArgParser parser, CommandContext* cmd_cntx) {
              // A comment naming rb->SendError( does not open a reply call.
              if (parser.Check("NOW")) {}
              rb->SendSimpleString(StrCat('(', "FIELD"));
              if (parser.Check("FORCE")) {}
              Exist("ABORT", &Opts::abort);
              return cmd_cntx->SendError("SHUTDOWN ABORT is not supported");
            }
            """,
        )

        self.assertTrue(compat_sync._token_honored("NOW", text))
        self.assertFalse(compat_sync._token_honored("FIELD", text))
        # The '(' char literal does not leave the scan inside the reply call.
        self.assertTrue(compat_sync._token_honored("FORCE", text))
        # The rejection check still reads the SendError message.
        self.assertFalse(compat_sync._token_honored("ABORT", text))


if __name__ == "__main__":
    unittest.main()
