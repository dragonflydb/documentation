from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools.docsync import docs_sync


def marker_reply(n: int) -> str:
    # Dragonfly upper-cases the unknown command name in its error.
    return f"(error) ERR unknown command `__DOCSYNC_SEP_{n}__`"


class FakeDockerSession:
    """Plays `redis-cli --no-raw` reading a session script on stdin, against
    a tiny in-memory server. Keys go away on FLUSHALL, ACL users do not."""

    def __init__(self, timeout_on: str | None = None, drop_connection_on: str | None = None,
                 flush_reply: str = "OK") -> None:
        self.scripts: list[str] = []
        self.calls: list[list[str]] = []
        self.timeout_on = timeout_on
        # redis-cli loses the connection on this line: no reply, a stderr line.
        self.drop_connection_on = drop_connection_on
        self.flush_reply = flush_reply
        self.store: dict[str, str] = {}
        self.users: list[str] = []
        self.ids = 0

    def run_session(self, script: str) -> docs_sync.SessionRun:
        self.scripts.append(script)
        out: list[str] = []
        stderr = ""
        in_multi = False
        queued: list[str] = []
        for line in script.splitlines():
            if line == self.timeout_on:
                return docs_sync.SessionRun("\n".join(out) + "\n", "", 124, True)
            if line == self.drop_connection_on:
                stderr = "Error: Server closed the connection\n"
                continue
            name = line.split()[0].upper()
            if name.startswith("__DOCSYNC_SEP_"):
                out.append(f"(error) ERR unknown command `{name}`")
            elif in_multi and name in ("EXEC", "DISCARD", "RESET"):
                in_multi = False
                if name == "EXEC":
                    replies = [self.reply(q)[0] for q in queued]
                    out.extend(f"{i}) {r}" for i, r in enumerate(replies, 1))
                else:
                    out.append("OK" if name == "DISCARD" else "RESET")
                queued = []
            elif in_multi:
                if name == "MULTI":
                    out.append("(error) ERR MULTI calls can not be nested")
                else:
                    queued.append(line)
                    out.append("QUEUED")
            elif name == "MULTI":
                in_multi = True
                out.append("OK")
            else:
                out.extend(self.reply(line))
        return docs_sync.SessionRun("\n".join(out) + "\n", stderr, 0, False)

    def reply(self, line: str) -> list[str]:
        argv = line.split()
        name = argv[0].upper()
        if name == "FLUSHALL":
            if self.flush_reply != "OK":
                return [self.flush_reply]
            self.store.clear()
            return ["OK"]
        if name == "ACL" and argv[1].upper() == "SETUSER":
            self.users.append(argv[2])
            return ["OK"]
        if name == "ACL" and argv[1].upper() == "USERS":
            return [f'{i}) "{user}"' for i, user in enumerate(self.users, 1)] or ["(empty array)"]
        if name == "SET":
            self.store[argv[1]] = argv[2]
            return ["OK"]
        if name == "GET":
            value = self.store.get(argv[1])
            return [f'"{value}"' if value is not None else "(nil)"]
        if name == "LRANGE":
            return ['1) "a"', '2) "b"']
        if name == "BOOM":
            return ["(error) ERR boom"]
        if name == "NEWID":  # another reply in every run, as the id XADD gives
            self.ids += 1
            return [f'"17968533{self.ids:05d}-0"']
        if name == "EXEC":
            return ["(error) ERR EXEC without MULTI"]
        raise AssertionError(f"unexpected command in session: {line}")

    def exec(self, argv: list[str]) -> tuple[str, str, int | None]:
        self.calls.append(argv)
        return " ".join(argv), "", 0


def plan_and_split(commands: list[str], stdout_lines: list[str]) -> docs_sync.SessionSplit:
    plan = docs_sync.plan_session(commands, flush=False)
    return docs_sync.split_session_output("\n".join(stdout_lines) + "\n", plan)


class SessionSplitterTests(unittest.TestCase):
    def test_plain_replies(self) -> None:
        split = plan_and_split(["SET k v", "GET k"],
                               ["OK", marker_reply(0), '"v"', marker_reply(1)])
        self.assertIsNone(split.failure)
        self.assertEqual(split.outputs, ["OK", '"v"'])

    def test_multi_line_replies(self) -> None:
        split = plan_and_split(
            ["LRANGE l 0 -1", "HELLO 3"],
            ['1) "a"', '2) "b"', marker_reply(0),
             '1# "server" => "redis"', '2# "proto" => (integer) 3', marker_reply(1)])
        self.assertIsNone(split.failure)
        self.assertEqual(split.outputs, ['1) "a"\n2) "b"',
                                         '1# "server" => "redis"\n2# "proto" => (integer) 3'])

    def test_error_replies_are_kept_and_detected(self) -> None:
        split = plan_and_split(["SELECT 0", "GET"], [
            "(error) NOPERM bob has no ACL permissions", marker_reply(0),
            "(error) ERR wrong number of arguments for 'get' command", marker_reply(1)])
        self.assertIsNone(split.failure)
        self.assertEqual(docs_sync.error_reply(split.outputs[0]),
                         "(error) NOPERM bob has no ACL permissions")
        self.assertEqual(docs_sync.error_reply("1) OK\n2) (error) WRONGTYPE Operation"),
                         "2) (error) WRONGTYPE Operation")
        self.assertEqual(docs_sync.error_reply("Invalid argument(s)"), "Invalid argument(s)")
        self.assertIsNone(docs_sync.error_reply('"(error) is just a string here"'))

    def test_multi_queued_exec(self) -> None:
        commands = ["MULTI", "SET a 1", "INCR", "EXEC", "GET a"]
        plan = docs_sync.plan_session(commands, flush=True)
        # No marker between MULTI and EXEC: an unknown command there would abort it.
        self.assertEqual(plan.script(), "FLUSHALL\n__DOCSYNC_SEP_0__\nMULTI\nSET a 1\nINCR\n"
                                        "EXEC\n__DOCSYNC_SEP_1__\nGET a\n__DOCSYNC_SEP_2__\n")
        split = docs_sync.split_session_output("\n".join([
            "OK", marker_reply(0), "OK", "QUEUED",
            "(error) ERR wrong number of arguments for 'incr' command",
            "(error) EXECABORT Transaction discarded because of previous errors",
            marker_reply(1), "(nil)", marker_reply(2)]) + "\n", plan)
        self.assertIsNone(split.failure)
        self.assertEqual(split.outputs, [
            "OK", "OK", "QUEUED", "(error) ERR wrong number of arguments for 'incr' command",
            "(error) EXECABORT Transaction discarded because of previous errors", "(nil)"])

    def test_reset_ends_multi_and_a_block_may_end_inside_multi(self) -> None:
        split = plan_and_split(["MULTI", "SET key value", "RESET", "EXEC"],
                               ["OK", "QUEUED", "RESET", marker_reply(0),
                                "(error) ERR EXEC without MULTI", marker_reply(1)])
        self.assertIsNone(split.failure)
        self.assertEqual(split.outputs[2:], ["RESET", "(error) ERR EXEC without MULTI"])

        plan = docs_sync.plan_session(["MULTI", "SET a 1"], flush=False)
        self.assertEqual(plan.script(), "MULTI\nSET a 1\n__DOCSYNC_SEP_0__\n")
        split = docs_sync.split_session_output(
            "OK\nQUEUED\n" + marker_reply(0) + "\n", plan)
        self.assertIsNone(split.failure)
        self.assertEqual(split.outputs, ["OK", "QUEUED"])

    def test_refused_multi_cannot_be_split(self) -> None:
        split = plan_and_split(["MULTI", "LRANGE l 0 -1", "EXEC"], [
            "(error) NOPERM user has no ACL permissions", '1) "a"', '2) "b"',
            "(error) ERR EXEC without MULTI", marker_reply(0)])
        self.assertEqual(split.failed_step, 0)
        self.assertIn("not OK", split.failure)

    def test_missing_marker(self) -> None:
        split = plan_and_split(["HELLO 3", "SET k v", "GET k"],
                               ['1# "server" => "redis"', marker_reply(0)])
        self.assertEqual(split.outputs, ['1# "server" => "redis"'])
        self.assertEqual(split.failed_step, 1)
        self.assertIn("no reply marker after `SET k v`", split.failure)

    def test_marker_out_of_order_and_trailing_output_fail(self) -> None:
        split = plan_and_split(["PING", "PING"], ["PONG", marker_reply(1), "PONG", marker_reply(0)])
        self.assertEqual(split.failed_step, 0)
        split = plan_and_split(["PING"], ["PONG", marker_reply(0), "stray"])
        self.assertIn("unexpected output", split.failure)

    def test_slow_command_timing_line_is_dropped(self) -> None:
        split = plan_and_split(["BLPOP empty 1"], ["(nil)", "(1.00s)", marker_reply(0)])
        self.assertEqual(split.outputs, ["(nil)"])

    def test_marker_reply_with_redis_style_suffix_is_recognised(self) -> None:
        split = plan_and_split(["PING"], [
            "PONG", "(error) ERR unknown command '__docsync_sep_0__', with args beginning with: "])
        self.assertIsNone(split.failure)


class SessionExampleTests(unittest.TestCase):
    def test_rewritten_block_keeps_the_blank_line_after_it(self) -> None:
        markdown = "Intro.\n\n```shell\ndragonfly> GET key\n(nil)\n```\n\nAfter the block.\n"

        updated, _errors, _notes = docs_sync.verify_and_substitute_examples(
            markdown, FakeDockerSession(),
        )

        self.assertTrue(updated.endswith("(nil)\n```\n\nAfter the block.\n"))

    def test_regular_block_runs_in_one_session(self) -> None:
        session = FakeDockerSession()
        markdown = """\
```shell
dragonfly> SET key value
predicted
dragonfly> GET key
predicted
```
"""

        updated, errors, notes = docs_sync.verify_and_substitute_examples(markdown, session)

        self.assertEqual(errors, [])
        self.assertEqual(session.scripts, [
            "FLUSHALL\n__DOCSYNC_SEP_0__\nSET key value\n__DOCSYNC_SEP_1__\n"
            "GET key\n__DOCSYNC_SEP_2__\n"])
        self.assertIn('dragonfly> SET key value\nOK\ndragonfly> GET key\n"value"\n```', updated)
        self.assertTrue(any("one redis-cli session per block" in note for note in notes))

    def test_command_lines_are_sent_verbatim(self) -> None:
        # redis-cli parses quotes and \\x escapes itself; the harness must not.
        session = FakeDockerSession()
        markdown = '```shell\ndragonfly> SET k "a\\x41 b"   \n```\n'
        docs_sync.verify_and_substitute_examples(markdown, session)
        self.assertIn('\nSET k "a\\x41 b"\n__DOCSYNC_SEP_1__\n', session.scripts[0])

    def test_trailing_comment_of_a_command_line_is_not_sent(self) -> None:
        # redis-cli has no comments. bitop.md: `SET key1 "\xAA"  # 10101010 in
        # binary` replied `ERR syntax error` and the GET after it `(nil)`.
        plan = docs_sync.plan_session(
            ['SET key1 "\\xAA"  # 10101010 in binary', 'SET k "a # b"',
             "SORT mylist GET #  # the elements"], flush=False)
        self.assertEqual(plan.script(),
                         'SET key1 "\\xAA"\n__DOCSYNC_SEP_0__\n'
                         'SET k "a # b"\n__DOCSYNC_SEP_1__\n'
                         "SORT mylist GET #\n__DOCSYNC_SEP_2__\n")

    def test_commented_command_runs_as_the_page_shows_it(self) -> None:
        class StrictSession(FakeDockerSession):
            """Like the real server, rejects words after the arguments of SET."""

            def reply(self, line: str) -> list[str]:
                if line.split()[0].upper() == "SET" and len(line.split()) != 3:
                    return ["(error) ERR syntax error"]
                return super().reply(line)

        baseline = ("```shell\ndragonfly> SET key value  # creates the key\nOK\n"
                    "dragonfly> GET key\n\"value\"\n```\n")
        observations, notes = docs_sync.observe_examples(StrictSession(), baseline)
        # The record names the line as the page has it; the comment was not sent.
        self.assertEqual(observations, [
            {"block": 1, "invocation": "SET key value  # creates the key", "output": "OK",
             "error_reply": False},
            {"block": 1, "invocation": "GET key", "output": '"value"', "error_reply": False}])
        self.assertFalse(any("error repl" in note for note in notes))

        # A command the update adds after it gets the reply of a server on
        # which the commented command ran.
        changed = baseline.replace('"value"\n```', '"value"\ndragonfly> GET key\nguess\n```')
        updated, errors, _notes = docs_sync.verify_and_substitute_examples(
            changed, StrictSession(), baseline_text=baseline, observations=observations)
        self.assertEqual(updated, changed.replace("guess", '"value"'))
        self.assertEqual(errors, [])

    def test_transaction_block_keeps_connection_state(self) -> None:
        session = FakeDockerSession()
        markdown = """\
```shell
dragonfly> MULTI
OK
dragonfly> SET a 1
QUEUED
dragonfly> GET a
QUEUED
dragonfly> EXEC
1) OK
dragonfly> GET a
"0"
```
"""

        updated, errors, _notes = docs_sync.verify_and_substitute_examples(markdown, session)

        self.assertEqual(errors, [])
        self.assertIn('dragonfly> EXEC\n1) OK\n2) "1"\ndragonfly> GET a\n"1"\n```', updated)

    def test_error_replies_are_recorded_and_written(self) -> None:
        markdown = "```shell\ndragonfly> SET k v\nOK\ndragonfly> BOOM\nOK\n```\n"

        updated, errors, notes = docs_sync.verify_and_substitute_examples(
            markdown, FakeDockerSession())

        self.assertEqual(errors, [{"block": 1, "command": "BOOM", "reply": "(error) ERR boom"}])
        self.assertIn("dragonfly> BOOM\n(error) ERR boom\n```", updated)
        self.assertTrue(any("1 error repl(ies)" in note for note in notes))

    def test_block_that_times_out_raises_naming_the_block(self) -> None:
        markdown = ("```shell\ndragonfly> GET key\n(nil)\n```\n\n"
                    "```shell\ndragonfly> SET key value\ndragonfly> BLPOP empty 0\n```\n")
        with self.assertRaises(docs_sync.ExampleRunError) as raised:
            docs_sync.verify_and_substitute_examples(
                markdown, FakeDockerSession(timeout_on="BLPOP empty 0"))
        message = str(raised.exception)
        self.assertIn("example block 2 (line 6", message)
        self.assertIn("`BLPOP empty 0` did not return", message)

    def test_changed_regular_block_is_verified_with_production_baseline(self) -> None:
        session = FakeDockerSession()
        baseline = "```shell\ndragonfly> GET key\nold output\n```\n"
        changed = baseline.replace("old output", "new prediction")

        updated, errors, _notes = docs_sync.verify_and_substitute_examples(
            changed, session, baseline_text=baseline,
        )

        self.assertEqual(errors, [])
        self.assertEqual(len(session.scripts), 1)
        self.assertIn("dragonfly> GET key\n(nil)", updated)

    def test_unchanged_block_does_not_churn_dynamic_output(self) -> None:
        session = FakeDockerSession()
        markdown = "```shell\ndragonfly> GET key\ncurated dynamic output\n```\n"

        updated, errors, notes = docs_sync.verify_and_substitute_examples(
            markdown, session, baseline_text=markdown,
        )

        self.assertEqual(updated, markdown)
        self.assertEqual(errors, [])
        self.assertEqual(session.scripts, [])
        self.assertTrue(any("dynamic-output churn" in note for note in notes))


class FixedSession:
    """Answers every session with one canned redis-cli run."""

    def __init__(self, run: docs_sync.SessionRun) -> None:
        self.run = run

    def run_session(self, _script: str) -> docs_sync.SessionRun:
        return self.run


class UntrustedBlockTests(unittest.TestCase):
    """A block whose replies all arrived can still be wrong; such a block
    fails like one that did not complete."""

    def test_refused_flushall_fails_the_block(self) -> None:
        # An earlier example set requirepass: every reply would be NOAUTH.
        session = FakeDockerSession(flush_reply="(error) NOAUTH Authentication required.")

        block_run = docs_sync.run_example_block(session, ["GET k"])

        self.assertEqual(block_run.outputs, [])
        self.assertIn("FLUSHALL before the block replied", block_run.failure)
        with self.assertRaises(docs_sync.ExampleRunError):
            docs_sync.verify_and_substitute_examples(
                "```shell\ndragonfly> GET k\n(nil)\n```\n", session)
        observations, notes = docs_sync.observe_examples(
            session, "```shell\ndragonfly> GET k\n```\n")
        self.assertTrue(observations[0]["not_run"])
        self.assertTrue(any("did not complete: block 1: FLUSHALL" in n for n in notes))

    def test_lost_connection_fails_the_block(self) -> None:
        # CLIENT KILL of redis-cli's own address: its reply never comes,
        # redis-cli reconnects and runs the rest without the block's state.
        kill = "CLIENT KILL LADDR 127.0.0.1:6379"
        page = f"```shell\ndragonfly> SET k v\nOK\ndragonfly> {kill}\n(integer) 1\n```\n"

        observations, _notes = docs_sync.observe_examples(
            FakeDockerSession(drop_connection_on=kill), page)
        self.assertEqual([o.get("not_run") for o in observations], [True, True])

        with self.assertRaises(docs_sync.ExampleRunError) as raised:
            docs_sync.verify_and_substitute_examples(
                page, FakeDockerSession(drop_connection_on=kill))
        self.assertIn("connection error", str(raised.exception))
        self.assertIn("Server closed the connection", str(raised.exception))

    def test_non_zero_exit_fails_the_block(self) -> None:
        stdout = "\n".join(["OK", marker_reply(0), "PONG", marker_reply(1)]) + "\n"
        block_run = docs_sync.run_example_block(
            FixedSession(docs_sync.SessionRun(stdout, "", 1, False)), ["PING"])
        self.assertEqual(block_run.outputs, [])
        self.assertIn("exited with status 1", block_run.failure)

    def test_quit_is_explained(self) -> None:
        # redis-cli exits on QUIT without sending it: the marker never comes.
        stdout = "\n".join(["OK", marker_reply(0), "PONG", marker_reply(1)]) + "\n"
        block_run = docs_sync.run_example_block(
            FixedSession(docs_sync.SessionRun(stdout, "", 0, False)), ["PING", "QUIT"])
        self.assertEqual(block_run.outputs, ["PONG"])
        self.assertIn("no reply marker after `QUIT`", block_run.failure)
        self.assertIn("exits on QUIT and EXIT", block_run.failure)

    def test_replies_before_a_timeout_are_kept(self) -> None:
        block_run = docs_sync.run_example_block(
            FakeDockerSession(timeout_on="BLPOP empty 0"), ["SET k v", "BLPOP empty 0"])
        self.assertEqual(block_run.outputs, ["OK"])


class ReplayTests(unittest.TestCase):
    BASELINE = ("```shell\ndragonfly> ACL SETUSER alice\nOK\n```\n\n"
                "```shell\ndragonfly> ACL USERS\n1) \"alice\"\n```\n\n"
                "```shell\ndragonfly> ACL SETUSER bob\nOK\n```\n")

    def test_changed_block_sees_server_state_of_earlier_blocks_only(self) -> None:
        session = FakeDockerSession()
        changed = self.BASELINE.replace('1) "alice"', "predicted")

        updated, errors, notes = docs_sync.verify_and_substitute_examples(
            changed, session, baseline_text=self.BASELINE)

        self.assertEqual(errors, [])
        # Block 1 is replayed for the user it creates, block 2 is verified,
        # block 3 comes after the last changed block and is not run.
        self.assertEqual(len(session.scripts), 2)
        self.assertIn("ACL SETUSER alice", session.scripts[0])
        self.assertEqual(updated, self.BASELINE)
        self.assertEqual(session.users, ["alice"])
        self.assertTrue(any("replayed 1 unchanged block(s)" in n for n in notes))

    def test_replayed_block_that_does_not_complete_does_not_fail_the_page(self) -> None:
        session = FakeDockerSession(timeout_on="BLPOP empty 0")
        baseline = ("```shell\ndragonfly> BLPOP empty 0\n(nil)\n```\n\n"
                    "```shell\ndragonfly> GET a\n(nil)\n```\n")
        changed = baseline.replace("GET a\n(nil)", "GET a\npredicted")

        updated, _errors, notes = docs_sync.verify_and_substitute_examples(
            changed, session, baseline_text=baseline)

        self.assertEqual(updated, baseline)
        self.assertTrue(any("did not complete (their text is kept): block 1" in n
                            for n in notes), notes)

    def test_no_changed_block_runs_nothing(self) -> None:
        session = FakeDockerSession()
        docs_sync.verify_and_substitute_examples(self.BASELINE, session,
                                                 baseline_text=self.BASELINE)
        self.assertEqual(session.scripts, [])


class KeptLinesTests(unittest.TestCase):
    def test_blank_and_comment_lines_between_commands_are_kept(self) -> None:
        markdown = ("```shell\n# Set it.\ndragonfly> SET k v\npredicted\n\n# Read it back.\n"
                    "dragonfly> GET k\npredicted\n\ndragonfly> GET k\n# done\n```\n")

        updated, _errors, _notes = docs_sync.verify_and_substitute_examples(
            markdown, FakeDockerSession())

        self.assertEqual(updated, "```shell\n# Set it.\ndragonfly> SET k v\nOK\n\n"
                                  "# Read it back.\ndragonfly> GET k\n\"v\"\n\n"
                                  "dragonfly> GET k\n\"v\"\n# done\n```\n")

    def test_info_section_header_is_output_not_a_comment(self) -> None:
        kept = docs_sync.kept_separator_lines
        self.assertEqual(kept(["# Keyspace", ""], ["# Keyspace"]), [""])
        self.assertEqual(kept(["# Memory", "used_memory:1", ""],
                              ["# Memory", "used_memory:2"]), [""])
        self.assertEqual(kept(["OK", "", "# next step"], ["OK"]), ["", "# next step"])
        self.assertEqual(kept(["predicted"], ["OK"]), [])


class SkippedBlockTests(unittest.TestCase):
    def test_wait_block_is_preserved_verbatim(self) -> None:
        session = FakeDockerSession()
        markdown = """\
```shell
dragonfly> SET foo bar
OK
dragonfly> WAIT 1 100
(integer) 1
```
"""

        updated, errors, notes = docs_sync.verify_and_substitute_examples(markdown, session)

        self.assertEqual(updated, markdown)
        self.assertEqual(errors, [])
        self.assertEqual(session.scripts, [])
        self.assertTrue(any("topology-dependent" in note for note in notes))

    def test_push_mode_block_is_preserved_verbatim(self) -> None:
        for command in ("SUBSCRIBE news", "psubscribe news.*", "SSUBSCRIBE orders", "MONITOR"):
            with self.subTest(command=command):
                session = FakeDockerSession()
                markdown = f"```shell\ndragonfly> {command}\nReading messages...\n```\n"

                updated, errors, notes = docs_sync.verify_and_substitute_examples(
                    markdown, session)

                self.assertEqual(updated, markdown)
                self.assertEqual(session.scripts, [])
                self.assertTrue(any("push-mode" in note for note in notes))
        self.assertIsNone(docs_sync.topology_skip_reason("SUBSCRIBE news"))
        self.assertEqual(docs_sync.block_skip(["SET a 1", "SUBSCRIBE news"])[0], "push-mode")
        self.assertEqual(docs_sync.block_skip(["MONITOR", "WAIT 1 0"])[0], "topology")
        self.assertEqual(docs_sync.block_skip(["-p 6380 monitor"])[0], "push-mode")
        self.assertIsNone(docs_sync.block_skip(["UNSUBSCRIBE", "PUBLISH ch hi"]))

    def test_current_examples_are_observed_per_block(self) -> None:
        session = FakeDockerSession()
        page = ("```shell\ndragonfly> SET key value\nOK\ndragonfly> WAIT 1 100\n```\n\n"
                "```shell\ndragonfly> SUBSCRIBE ch\n```\n\n"
                "```shell\ndragonfly> SET key value\nOK\ndragonfly> BOOM\n```\n\n"
                "```shell\n$ redis-cli -p 6380 GET key\n```\n")

        observations, notes = docs_sync.observe_examples(session, page)

        self.assertEqual([o.get("skipped", False) for o in observations],
                         [True, True, True, False, False, False])
        self.assertIn("replication", observations[0]["skip_reason"])
        self.assertIn("push mode", observations[2]["skip_reason"])
        self.assertEqual(observations[4], {"block": 3, "invocation": "BOOM",
                                           "output": "(error) ERR boom", "error_reply": True})
        self.assertEqual(observations[5]["invocation"], "$ redis-cli -p 6380 GET key")
        self.assertEqual(session.calls, [["-p", "6380", "GET", "key"]])
        self.assertEqual(len(session.scripts), 1)
        self.assertTrue(any("1 error repl(ies)" in note for note in notes))

    def test_observation_records_a_block_that_did_not_complete(self) -> None:
        session = FakeDockerSession(timeout_on="BLPOP empty 0")
        page = ("```shell\ndragonfly> SET k v\ndragonfly> BLPOP empty 0\ndragonfly> GET k\n```\n\n"
                "```shell\ndragonfly> GET k\n```\n")

        observations, notes = docs_sync.observe_examples(session, page)

        self.assertEqual(observations[0]["output"], "OK")
        self.assertTrue(observations[1]["not_run"])
        self.assertIn("`BLPOP empty 0` did not return", observations[1]["failure"])
        self.assertTrue(observations[2]["not_run"])
        self.assertEqual(observations[3], {"block": 2, "invocation": "GET k", "output": "(nil)",
                                           "error_reply": False})
        self.assertTrue(any("did not complete: block 1" in note for note in notes))

    def test_info_replication_is_topology_dependent(self) -> None:
        self.assertIsNotNone(docs_sync.topology_skip_reason("INFO replication"))
        self.assertIsNotNone(docs_sync.topology_skip_reason("INFO"))
        self.assertIsNotNone(docs_sync.topology_skip_reason("INFO default"))
        self.assertIsNone(docs_sync.topology_skip_reason("INFO memory"))

    def test_redis_cli_options_do_not_hide_topology_command(self) -> None:
        self.assertIsNotNone(
            docs_sync.topology_skip_reason("-p 1111 DFLYCLUSTER SLOT-MIGRATION-STATUS")
        )
        self.assertIsNotNone(docs_sync.topology_skip_reason("--tls --user admin ROLE"))

    def test_additional_native_topology_commands_are_skipped(self) -> None:
        self.assertIsNotNone(docs_sync.topology_skip_reason("REPLTAKEOVER 5"))
        self.assertIsNotNone(docs_sync.topology_skip_reason("DFLYMIGRATE FLOW ..."))

    def test_deterministic_cluster_subcommands_remain_verifiable(self) -> None:
        self.assertIsNone(docs_sync.topology_skip_reason("CLUSTER KEYSLOT user:1"))
        self.assertIsNone(docs_sync.topology_skip_reason("CLUSTER HELP"))
        self.assertIsNotNone(docs_sync.topology_skip_reason("CLUSTER NODES"))


PAGE_HEAD = "---\ndescription: test page\n---\n# {title}\n\n"


class StructuralValidationTests(unittest.TestCase):
    def test_structural_validation_rejects_topology_output_rewrite(self) -> None:
        original = PAGE_HEAD.format(title="WAIT") + """\
## Examples

```shell
dragonfly> WAIT 1 100
(integer) 1
```
"""
        rewritten = original.replace("(integer) 1", "(integer) 0")

        errors = docs_sync.validate_update_output(original, rewritten)

        self.assertTrue(any("topology-dependent" in error for error in errors))

    def test_structural_validation_rejects_dflycluster_rewrite(self) -> None:
        original = PAGE_HEAD.format(title="DFLYCLUSTER SLOT-MIGRATION-STATUS") + """\
## Examples

```shell
dragonfly> DFLYCLUSTER SLOT-MIGRATION-STATUS
1) 1) "out"
```
"""
        rewritten = original.replace('1) 1) "out"', "(empty array)")

        errors = docs_sync.validate_update_output(original, rewritten)

        self.assertTrue(any("topology-dependent" in error for error in errors))

    def test_structural_validation_rejects_push_mode_rewrite(self) -> None:
        original = PAGE_HEAD.format(title="SUBSCRIBE") + """\
## Examples

```shell
dragonfly> SUBSCRIBE news
1) "subscribe"
2) "news"
3) (integer) 1
```
"""
        rewritten = original.replace("(integer) 1", "(integer) 2")

        errors = docs_sync.validate_update_output(original, rewritten)

        self.assertTrue(any("push-mode" in error for error in errors))
        self.assertEqual(docs_sync.validate_update_output(original, original), [])

    def acl_page(self, acl_line: str) -> str:
        return PAGE_HEAD.format(title="MEMORY DEFRAGMENT-SEGMENTS") + f"""\
## Syntax

    MEMORY DEFRAGMENT-SEGMENTS [threshold]

**Time complexity:** O(N)

{acl_line}

Relocates segments. This paragraph pads the page past the length checks.
"""

    def test_qualified_acl_line_is_guarded(self) -> None:
        original = self.acl_page("**ACL categories (Dragonfly v2.0.2):** @read, @slow")

        for changed in ("**ACL categories (Dragonfly v2.1.0):** @read, @slow",
                        "**ACL categories:** @admin, @dangerous, @slow",
                        "**ACL categories (Dragonfly v2.0.2):** @read, @slow, @admin"):
            with self.subTest(changed=changed):
                errors = docs_sync.validate_update_output(
                    original, self.acl_page(changed))
                self.assertTrue(any("modified or removed" in e for e in errors), errors)
        self.assertEqual(docs_sync.validate_update_output(original, original), [])
        # Trailing whitespace is cosmetic.
        self.assertEqual(docs_sync.validate_update_output(
            original, original.replace("@read, @slow", "@read, @slow  ")), [])

    def test_every_acl_line_is_guarded_and_none_may_be_added(self) -> None:
        original = self.acl_page("- **ACL categories:** @admin, @slow\n\n"
                                 "**ACL Category:** @dangerous")
        second_changed = original.replace("**ACL Category:** @dangerous",
                                          "**ACL Category:** @fast")
        errors = docs_sync.validate_update_output(original, second_changed)
        self.assertTrue(any("@dangerous" in e for e in errors), errors)

        no_line = self.acl_page("")
        added = no_line.replace("Relocates", "**ACL categories:** @read, @slow\n\nRelocates")
        errors = docs_sync.validate_update_output(no_line, added)
        self.assertTrue(any("was added" in e for e in errors), errors)

        duplicated = original.replace("Relocates", "**ACL Category:** @dangerous\n\nRelocates")
        errors = docs_sync.validate_update_output(original, duplicated)
        self.assertTrue(any("was added" in e for e in errors), errors)


V2_1_FACTS = {"data": {
    "commands": {"ACL": {"arity": -2}, "ACL SETUSER": {"arity": -3},
                 "CLIENT": {"arity": -2}, "MEMORY": {"arity": -2}, "CLUSTER": {"arity": -2}},
    # v2.1.0 ACL CAT spells subcommands with their own entry as CMD|SUB.
    "command_acl": {"ACL": ["@slow"], "ACL|SETUSER": ["@admin", "@dangerous", "@slow"],
                    "CLIENT": ["@connection", "@slow"],
                    "CLIENT|KILL": ["@admin", "@connection", "@dangerous", "@slow"],
                    "MEMORY": ["@read", "@slow"], "CLUSTER": ["@slow"]},
}}


class AclCategoriesTests(unittest.TestCase):
    def test_lookup_follows_acl_model(self) -> None:
        cases = {
            ("docs/command-reference/acl/setuser.md", "ACL SETUSER"):
                ["@admin", "@dangerous", "@slow"],
            ("docs/command-reference/server-management/client-kill.md", "CLIENT KILL"):
                ["@admin", "@connection", "@dangerous", "@slow"],
            ("docs/command-reference/server-management/memory-usage.md", "MEMORY USAGE"):
                ["@read", "@slow"],
        }
        for (rel, command), expected in cases.items():
            with self.subTest(command=command):
                self.assertIsNone(V2_1_FACTS["data"]["command_acl"].get(command))
                self.assertEqual(
                    docs_sync.page_command_resolution(rel, command, V2_1_FACTS).categories,
                    expected)

    def test_pages_that_document_no_server_command_get_no_categories(self) -> None:
        cases = [
            ("docs/managing-dragonfly/cluster-mode.md", "CLUSTER MODE"),
            ("docs/command-reference/acl/setuser.md", None),
            ("docs/command-reference/x.md", "NOSUCH"),
        ]
        for rel, command in cases:
            with self.subTest(rel=rel, command=command):
                self.assertIsNone(
                    docs_sync.page_command_resolution(rel, command, V2_1_FACTS).categories)


class DockerTimeoutTests(unittest.TestCase):
    def test_session_command_runs_under_timeout_in_the_container(self) -> None:
        session = docs_sync.DockerSession(container="c1", tag="v2.1.0")
        completed = subprocess.CompletedProcess([], 0, b"PONG\r\n", b"")
        with patch.object(docs_sync.subprocess, "run", return_value=completed) as run:
            result = session.run_session("PING\n")
        argv = run.call_args.args[0]
        self.assertEqual(argv, ["docker", "exec", "-i", "c1", "timeout", "-k", "5", "30",
                                "redis-cli", "--no-raw"])
        self.assertEqual(run.call_args.kwargs["input"], b"PING\n")
        self.assertGreater(run.call_args.kwargs["timeout"], 30)
        self.assertEqual((result.stdout, result.timed_out), ("PONG\n", False))

    def test_in_container_timeout_is_reported(self) -> None:
        session = docs_sync.DockerSession(container="c1", tag="v2.1.0")
        completed = subprocess.CompletedProcess([], 124, b"", b"")
        with patch.object(docs_sync.subprocess, "run", return_value=completed):
            self.assertTrue(session.run_session("BLPOP l 0\n").timed_out)
            stdout, stderr, rc = session.exec(["BLPOP", "l", "0"])
        self.assertIsNone(rc)
        self.assertIn("timed out after 30 s", stderr)

    def test_host_side_timeout_raises(self) -> None:
        session = docs_sync.DockerSession(container="c1", tag="v2.1.0")
        expired = subprocess.TimeoutExpired(["docker"], 50, output=b"partial")
        with patch.object(docs_sync.subprocess, "run", side_effect=expired):
            with self.assertRaises(docs_sync.DockerTimeout):
                session.run_session("PING\n")
            with self.assertRaises(docs_sync.DockerTimeout):
                session.exec(["PING"])

    def test_boot_reports_an_image_without_timeout(self) -> None:
        missing = subprocess.CompletedProcess([], 126, "", 'exec: "timeout": not found')
        removed: list[str] = []
        with patch.multiple(docs_sync,
                            run=lambda cmd, **_k: missing if cmd[1] == "exec" else None,
                            remove_container=removed.append):
            with self.assertRaises(RuntimeError) as raised:
                docs_sync.boot_docker("v2.1.0")
        self.assertIn("cannot run `timeout ... redis-cli`", str(raised.exception))
        self.assertEqual(len(removed), 1)

    def test_removing_a_container_removes_its_anonymous_volume(self) -> None:
        # The image declares a volume for /data: without -v each of the
        # thousands of containers of an examples_check.py run leaves one behind.
        completed = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(docs_sync.subprocess, "run", return_value=completed) as run:
            docs_sync.kill_docker(docs_sync.DockerSession(container="c1", tag="v2.1.0"))
        self.assertEqual(run.call_args.args[0], ["docker", "rm", "-f", "-v", "c1"])

    def test_boot_survives_a_hung_ping(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **_kwargs):
            calls.append(cmd)
            if cmd[1] == "exec" and len(calls) == 2:
                raise subprocess.TimeoutExpired(cmd, 20)
            return subprocess.CompletedProcess(cmd, 0, "PONG\n", "")

        with patch.object(docs_sync, "run", side_effect=fake_run):
            session = docs_sync.boot_docker("v2.1.0")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1][3:6], ["timeout", "5", "redis-cli"])
        self.assertTrue(session.container.startswith("dfly-docs-sync-v2-1-0-"))


class FakeClient:
    def close(self) -> None:
        pass


class UpdateOneFileTests(unittest.TestCase):
    HANDLER = {"file": "src/server/acl/acl_family.cc", "registration_line": 976,
               "handler_function": "AclFamily::SetUser",
               "handler_body": "void AclFamily::SetUser(CmdArgParser parser) {\n}"}

    def run_update(self, page: str, llm_markdown: str | list[str], session: FakeDockerSession,
                   rel: str = "docs/command-reference/acl/setuser.md",
                   boot=None, kill=None, handler: dict | None = HANDLER,
                   dry_run: bool = False, entry: dict | None = None):
        """`llm_markdown` is the LLM's answer, or its answers to successive calls."""
        prompts: list[str] = []
        answers = [llm_markdown] if isinstance(llm_markdown, str) else list(llm_markdown)

        def fake_llm(_client, _system, user_text, *_args):
            prompts.append(user_text)
            return ({"markdown": answers[min(len(prompts), len(answers)) - 1], "notes": []},
                    {"input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 0})

        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            path = root / rel
            path.parent.mkdir(parents=True)
            path.write_text(page)
            with (
                patch.multiple(
                    docs_sync, REPO_ROOT=root, DOCS_DIR=root / "docs",
                    LLM_DEBUG_DIR=root / "llm_debug",
                    boot_docker=boot or (lambda *_a, **_k: session),
                    kill_docker=kill or (lambda _s: None),
                    create_client=FakeClient,
                    call_llm_streaming=fake_llm,
                    find_command_handler_source=lambda *_a: handler,
                    pick_sibling_style_reference=lambda _rel: None,
                ),
                patch.dict(docs_sync.os.environ, {"OPENAI_API_KEY": "test"}),
                redirect_stdout(io.StringIO()),
            ):
                result = docs_sync.update_one_file({"path": rel, **(entry or {})}, "v2.1.0",
                                                   V2_1_FACTS, root, dry_run=dry_run)
            written = path.read_text()
            debug = sorted((root / "llm_debug").glob("*.md")) if (root / "llm_debug").exists() else []
        return result, written, prompts, debug

    PAGE = PAGE_HEAD.format(title="ACL SETUSER") + """\
## Examples

**ACL categories:** @admin, @dangerous, @slow

Padding text that keeps the page well above the structural length checks.

```shell
dragonfly> GET key
(nil)
```
"""

    def test_handler_source_is_shown_to_the_llm(self) -> None:
        llm = self.PAGE.replace("Padding text", "Changed padding text")
        result, _written, prompts, _debug = self.run_update(self.PAGE, llm, FakeDockerSession())

        self.assertEqual(result["status"], "updated")
        handler = prompts[0].split("=== source_handler")[1].split("=== ")[0]
        self.assertIn("file: src/server/acl/acl_family.cc", handler)
        self.assertIn("function: AclFamily::SetUser", handler)
        self.assertIn("void AclFamily::SetUser(CmdArgParser parser) {", handler)

    def test_command_page_without_handler_source_is_not_sent_to_the_llm(self) -> None:
        # v2.2.0 changed how FT.* are registered; their handlers were not found
        # and the pages were updated without the command's code.
        booted: list[str] = []
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run):
                result, written, prompts, _debug = self.run_update(
                    self.PAGE, self.PAGE.replace("Padding", "Changed"), FakeDockerSession(),
                    boot=lambda *_a, **_k: booted.append("boot"), handler=None, dry_run=dry_run)

                self.assertEqual(result["status"], "failed")
                self.assertIn("handler source of ACL SETUSER not found", result["error"])
                self.assertIn("tools/docsync/dfly_registry.py", result["error"])
                self.assertEqual(prompts, [])
                self.assertEqual(booted, [])
                self.assertEqual(written, self.PAGE)

    def test_page_that_documents_no_server_command_needs_no_handler(self) -> None:
        page = PAGE_HEAD.format(title="Cluster Mode") + (
            "## Usage\n\nPadding text that keeps the page well above the structural "
            "length checks of the validator.\n")
        llm = page.replace("Padding text", "Changed padding text")

        result, written, prompts, _debug = self.run_update(
            page, llm, FakeDockerSession(), rel="docs/managing-dragonfly/cluster-mode.md",
            handler=None)

        self.assertEqual(result["status"], "updated")
        self.assertNotIn("=== source_handler", prompts[0])
        self.assertEqual(written, llm)

    def test_dry_run_of_a_command_page_with_a_handler_is_skipped(self) -> None:
        result, written, prompts, _debug = self.run_update(
            self.PAGE, self.PAGE, FakeDockerSession(),
            boot=lambda *_a, **_k: self.fail("must not boot"), dry_run=True)

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(prompts, [])
        self.assertEqual(written, self.PAGE)

    def test_block_that_does_not_complete_fails_the_page(self) -> None:
        llm = self.PAGE.replace("(nil)\n```", "(nil)\ndragonfly> BLPOP empty 0\n(nil)\n```")
        result, written, prompts, debug = self.run_update(
            self.PAGE, llm, FakeDockerSession(timeout_on="BLPOP empty 0"))

        self.assertEqual(result["status"], "failed")
        self.assertIn("example block 1", result["error"])
        self.assertIn("`BLPOP empty 0` did not return", result["error"])
        self.assertEqual(written, self.PAGE)
        self.assertEqual(len(debug), 1)
        self.assertIn("@admin, @dangerous, @slow", prompts[0].split("=== acl_categories")[1])

    def test_error_replies_are_listed_in_the_result(self) -> None:
        llm = self.PAGE.replace("(nil)\n```", "(nil)\ndragonfly> BOOM\nOK\n```")
        result, written, _prompts, _debug = self.run_update(self.PAGE, llm, FakeDockerSession())

        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["example_errors"],
                         [{"block": 1, "command": "BOOM", "reply": "(error) ERR boom"}])
        self.assertIn("dragonfly> BOOM\n(error) ERR boom\n```", written)

    def booting(self, sessions: list[FakeDockerSession], fail_on: int | None = None):
        booted: list[FakeDockerSession] = []
        killed: list[FakeDockerSession] = []

        def boot(*_args, **_kwargs):
            if len(booted) == fail_on:
                raise RuntimeError("Dragonfly v2.1.0 did not respond to PING")
            booted.append(sessions[len(booted)])
            return booted[-1]

        return booted, killed, boot, killed.append

    def test_changed_block_is_verified_on_a_fresh_container(self) -> None:
        # The pre-LLM pass leaves ACL users behind; the changed block must not see them.
        page = self.PAGE.replace("dragonfly> GET key\n(nil)",
                                 "dragonfly> ACL SETUSER alice\nOK\ndragonfly> ACL USERS\n"
                                 '1) "alice"')
        llm = page.replace('1) "alice"', '1) "alice"\n2) "predicted"')
        sessions = [FakeDockerSession(), FakeDockerSession()]
        booted, killed, boot, kill = self.booting(sessions)

        result, written, _prompts, _debug = self.run_update(
            page, llm, sessions[0], boot=boot, kill=kill)

        self.assertEqual(result["status"], "unchanged", result)
        self.assertEqual(booted, sessions)
        self.assertEqual(killed, sessions)
        self.assertEqual(len(sessions[0].scripts), 1)  # the pre-LLM pass
        self.assertEqual(len(sessions[1].scripts), 1)  # the changed block, on its own
        self.assertEqual(sessions[1].users, ["alice"])
        self.assertEqual(written, page)

    def test_unchanged_examples_need_no_second_container(self) -> None:
        sessions = [FakeDockerSession(), FakeDockerSession()]
        booted, killed, boot, kill = self.booting(sessions)
        llm = self.PAGE.replace("Padding text", "Changed padding text")

        result, written, _prompts, _debug = self.run_update(
            self.PAGE, llm, sessions[0], boot=boot, kill=kill)

        self.assertEqual(result["status"], "updated")
        self.assertEqual(booted, sessions[:1])
        self.assertEqual(killed, sessions[:1])
        self.assertEqual(written, llm)

    def test_second_container_that_does_not_boot_fails_the_page(self) -> None:
        sessions = [FakeDockerSession(), FakeDockerSession()]
        booted, killed, boot, kill = self.booting(sessions, fail_on=1)
        llm = self.PAGE.replace("(nil)\n```", "(nil)\ndragonfly> GET key\n(nil)\n```")

        result, written, _prompts, debug = self.run_update(
            self.PAGE, llm, sessions[0], boot=boot, kill=kill)

        self.assertEqual(result["status"], "failed")
        self.assertIn("docker boot for example verification failed", result["error"])
        self.assertEqual(written, self.PAGE)
        self.assertEqual(len(debug), 1)
        self.assertEqual(killed, sessions[:1])

    def test_examples_added_to_a_page_without_examples_are_verified(self) -> None:
        page = PAGE_HEAD.format(title="Running in containers") + (
            "## Usage\n\nPadding text that keeps the page well above the structural "
            "length checks of the validator.\n")
        llm = page + "\n```shell\ndragonfly> SET k v\npredicted\n```\n"
        session = FakeDockerSession()
        booted, killed, boot, kill = self.booting([session])

        result, written, _prompts, _debug = self.run_update(
            page, llm, session, rel="docs/managing-dragonfly/containers.md",
            boot=boot, kill=kill)

        self.assertEqual(result["status"], "updated")
        self.assertEqual(booted, [session])
        self.assertEqual(killed, [session])
        self.assertTrue(written.endswith("dragonfly> SET k v\nOK\n```\n"))

    def test_new_push_mode_block_is_reported_as_unverified(self) -> None:
        llm = self.PAGE + '\n```shell\ndragonfly> SUBSCRIBE news\n1) "subscribe"\n```\n'

        result, written, _prompts, _debug = self.run_update(self.PAGE, llm, FakeDockerSession())

        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["unverified_blocks"],
                         [{"block": 2, "kind": "push-mode", "command": "SUBSCRIBE news"}])
        self.assertTrue(any("LLM's prediction" in note for note in result["notes"]))
        self.assertEqual(written, llm)
        self.assertEqual(docs_sync.unverified_new_blocks(self.PAGE, self.PAGE), [])

    def test_new_redis_cli_block_is_kept_and_reported_as_unverified(self) -> None:
        llm = self.PAGE + "\n```shell\n$ redis-cli -3 HELLO\npredicted\n```\n"
        session = FakeDockerSession()

        result, written, _prompts, _debug = self.run_update(self.PAGE, llm, session)

        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["unverified_blocks"],
                         [{"block": 2, "kind": "redis-cli", "command": "$ redis-cli -3 HELLO"}])
        self.assertTrue(any("`$ redis-cli` or other shell lines as written" in note
                            for note in result["notes"]))
        self.assertEqual(written, llm)
        self.assertEqual(session.calls, [])


class HandlerSourceTests(unittest.TestCase):
    """find_command_handler_source on a source tree shaped like Dragonfly's."""

    SOURCES = {
        "src/server/string_family.cc": """
            void CmdGet(CmdArgParser parser, CommandContext* cmd_cntx) {
              auto key = parser.Next();
            }

            void CmdSet(CmdArgParser parser, CommandContext* cmd_cntx) {
              // {filler}
            }

            #define HFUNC(x) SetHandler(&Cmd##x)

            void RegisterStringFamily(CommandRegistry* registry) {
              *registry
                  << CI{"GET", CO::READONLY | CO::FAST, 2, 1, 1}.SetAsyncHandler(CmdGet)
                  << CI{"SET", CO::JOURNALED | CO::DENYOOM, -3, 1, 1}.HFUNC(Set);
            }
        """,
        "src/server/bitops_family.cc": """
            void BitPos(CmdArgParser parser, CommandContext* cmd_cntx) {
              char open = '{';
            }

            void BitOpsFamily::Register(CommandRegistry* registry) {
              *registry << CI{"BITPOS", CO::CommandOpt::READONLY, -3, 1, 1}.SetHandler(&BitPos);
            }
        """,
        "src/server/generic_family.cc": """
            ErrorReply Renamer::Rename(bool destination_should_not_exist) {
              return FetchData();
            }

            void GenericFamily::Rename(CmdArgParser parser, CommandContext* cmd_cntx) {
              cmd_cntx->SendError(RenameGeneric(parser));
            }

            #define HFUNC(x) SetHandler(&GenericFamily::x)

            void GenericFamily::Register(CommandRegistry* registry) {
              *registry << CI{"RENAME", CO::JOURNALED, 3, 1, 2}.HFUNC(Rename)
                        << CI{"LOST", CO::FAST, 1, 0, 0}.HFUNC(DefinedElsewhere)
                        << CI{"NEWFORM", CO::FAST, 1, 0, 0}.SetCoroutine(&NewForm);
            }
        """,
        "src/server/search/search_family.cc": """
            void CmdFtCreate(CmdArgParser parser, CommandContext* cmd_cntx) {
              ParseCreateParams(&parser);
            }

            #define HFUNC(x) SetHandler(&Cmd##x)

            void SearchFamily::Register(CommandRegistry* registry) {
              *registry
                  << CI{"FT.CREATE", kChangeMask, -2, 0, 0}.SetAclCategories(kSearch).HFUNC(FtCreate);
            }
        """,
        "src/server/acl/acl_family.cc": """
            void AclFamily::Acl(CmdArgParser parser, CommandContext* cmd_cntx) {
              cmd_cntx->SendError("Wrong number of arguments for acl command");
            }

            void AclFamily::SetUser(CmdArgParser parser, CommandContext* cmd_cntx) {
              auto username = parser.Next();
            }

            #define HFUNC(x) SetHandler(HandlerFunc(this, &AclFamily::x))

            void AclFamily::GetUser(CmdArgParser parser, CommandContext* cmd_cntx) {
              auto username = parser.Next();
            }

            void AclFamily::Register(CommandRegistry* registry) {
              *registry << CI{"ACL", CO::NOSCRIPT, 0, 0, 0, acl::kAcl}.HFUNC(Acl)
                        << CI{"ACL SETUSER", CO::ADMIN, -3, 0, 0, acl::kSetUser}.HFUNC(SetUser)
                        << CI{"ACL GETUSER", CO::ADMIN, 2, 0, 0, acl::kGetUser}.SetCoroutine(
                               &AclFamily::GetUser);
            }
        """,
        "src/server/server_family.cc": """
            void ServerFamily::Client(CmdArgParser parser, CommandContext* cmd_cntx) {
              if (sub_cmd == "KILL") return ClientKill(parser, cmd_cntx);
            }

            #define HFUNC(x) SetHandler(HandlerFunc(this, &ServerFamily::x))

            void ServerFamily::Register(CommandRegistry* registry) {
              *registry << CI{"CLIENT", CO::NOSCRIPT, -2, 0, 0, acl::kClient}.HFUNC(Client)
                        << CI{"CLIENT KILL", CO::HIDDEN, -1, 0, 0, acl::kClientAdmin};
            }
        """,
        "src/server/stream_family.cc": """
            void CmdXGroup(CmdArgParser parser, CommandContext* cmd_cntx) {
              parser.MapNext("CREATE", &XGroupCreate);
            }

            void XGroupHelp(CmdArgParser parser, CommandContext* cmd_cntx) {
              SendHelp(cmd_cntx);
            }

            #define HFUNC(x) SetHandler(&Cmd##x)

            void StreamFamily::Register(CommandRegistry* registry) {
              *registry << CI{"XGROUP", CO::JOURNALED, -3, 2, 2}.HFUNC(XGroup)
                        << CI{"_XGROUP_HELP", CO::NOSCRIPT | CO::HIDDEN, 1, 0, 0}.SetHandler(
                               XGroupHelp);
            }
        """,
        # Test files register commands of their own.
        "src/server/generic_family_test.cc": """
            void CmdGet(CmdArgParser parser, CommandContext* cmd_cntx) {
              FromATest();
            }

            void Register(CommandRegistry* registry) {
              *registry << CI{"GET", 0, 2, 1, 1}.SetHandler(&CmdGet)
                        << CI{"ONLYINTEST", 0, 1, 0, 0}.SetHandler(&CmdGet);
            }
        """,
    }

    def setUp(self) -> None:
        temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_dir.cleanup)
        self.root = Path(temporary_dir.name)
        for rel, source in self.SOURCES.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            source = textwrap.dedent(source).replace(
                "{filler}", "x" * 2 * docs_sync.HANDLER_BODY_MAX_CHARS)
            path.write_text(source, encoding="utf-8")

    def find(self, command: str) -> dict | None:
        return docs_sync.find_command_handler_source(self.root, command)

    def test_every_registration_form_resolves_to_its_handler(self) -> None:
        cases = {
            # command: (file, function, a line of its body)
            "GET": ("src/server/string_family.cc", "CmdGet", "auto key = parser.Next();"),
            "BITPOS": ("src/server/bitops_family.cc", "BitPos", "char open = '{';"),
            # v2.2.0: a call between CI{...} and HFUNC.
            "FT.CREATE": ("src/server/search/search_family.cc", "CmdFtCreate",
                          "ParseCreateParams(&parser);"),
            # The macro names the class: not Renamer::Rename, defined above it.
            "RENAME": ("src/server/generic_family.cc", "GenericFamily::Rename",
                       "cmd_cntx->SendError(RenameGeneric(parser));"),
            # A subcommand registered with its own handler, not the ACL container.
            "ACL SETUSER": ("src/server/acl/acl_family.cc", "AclFamily::SetUser",
                            "auto username = parser.Next();"),
            "ACL": ("src/server/acl/acl_family.cc", "AclFamily::Acl", "Wrong number of arguments"),
            # An ACL-only entry and a plain subcommand: the container runs them.
            "CLIENT KILL": ("src/server/server_family.cc", "ServerFamily::Client",
                            'if (sub_cmd == "KILL")'),
            "CLIENT LIST": ("src/server/server_family.cc", "ServerFamily::Client",
                            'if (sub_cmd == "KILL")'),
            # Routed to a hidden command (acl_model.ROUTED_SUBCOMMANDS).
            "XGROUP HELP": ("src/server/stream_family.cc", "XGroupHelp", "SendHelp(cmd_cntx);"),
            "XGROUP CREATE": ("src/server/stream_family.cc", "CmdXGroup", "parser.MapNext("),
        }
        for command, (file, function, line) in cases.items():
            with self.subTest(command=command):
                found = self.find(command)
                self.assertIsNotNone(found)
                self.assertEqual((found["file"], found["handler_function"]), (file, function))
                self.assertIn(line, found["handler_body"])
                # The body is that function alone: the `'{'` literal in BitPos
                # does not carry it into the next function.
                self.assertTrue(found["handler_body"].rstrip().endswith("}"))
                self.assertNotIn("CommandRegistry* registry", found["handler_body"])
                self.assertFalse(found["handler_body"].startswith("\n"))

    def test_registration_line_points_at_the_entry(self) -> None:
        found = self.find("ACL SETUSER")
        source = (self.root / "src/server/acl/acl_family.cc").read_text().splitlines()
        self.assertIn('CI{"ACL SETUSER"', source[found["registration_line"] - 1])

    def test_long_handler_is_truncated(self) -> None:
        body = self.find("SET")["handler_body"]
        self.assertTrue(body.startswith("void CmdSet(CmdArgParser parser"))
        self.assertTrue(body.endswith("// ... (truncated)\n}"))
        self.assertLess(len(body), docs_sync.HANDLER_BODY_MAX_CHARS + 40)

    def test_unknown_names_and_test_files_resolve_to_nothing(self) -> None:
        for command in ("NOSUCH", "QUERY SYNTAX", "ONLYINTEST"):
            with self.subTest(command=command):
                self.assertIsNone(self.find(command))
        self.assertNotIn("FromATest", self.find("GET")["handler_body"])

    def test_registered_command_without_a_readable_handler_is_a_gap(self) -> None:
        # LOST: the handler is not defined next to its registration. NEWFORM: a
        # handler call dfly_registry does not know.
        self.assertIsNone(self.find("LOST"))
        self.assertIsNone(self.find("NEWFORM"))
        self.assertEqual(
            docs_sync.commands_without_handler_source(
                self.root, ["GET", "ACL SETUSER", "CLIENT", "LOST", "NEWFORM", "FT.CREATE"]),
            ["LOST", "NEWFORM"],
        )

    def test_registered_subcommand_does_not_take_the_handler_of_its_container(self) -> None:
        # ACL GETUSER has a registration of its own, with a handler call
        # dfly_registry does not know. ACL is readable, but its code is not the
        # source of ACL GETUSER.
        self.assertIsNone(self.find("ACL GETUSER"))
        self.assertEqual(
            docs_sync.commands_without_handler_source(
                self.root, ["ACL", "ACL SETUSER", "ACL GETUSER", "CLIENT KILL", "CLIENT LIST"]),
            ["ACL GETUSER"],
        )
        # A hidden entry with no call chain is ACL-only: its container runs it.
        self.assertEqual(self.find("CLIENT KILL")["handler_function"], "ServerFamily::Client")

    def test_hidden_command_with_an_unread_handler_does_not_take_its_container(self) -> None:
        # XGROUP HELP runs in the hidden _XGROUP_HELP. With a handler call
        # dfly_registry does not know, the entry still has a call chain: it is
        # not ACL-only, and the code of XGROUP is not its source.
        path = self.root / "src/server/stream_family.cc"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("}.SetHandler(\n"), 1)
        path.write_text(text.replace("}.SetHandler(\n", "}.SetCoroutine(\n"), encoding="utf-8")

        self.assertIsNone(self.find("XGROUP HELP"))
        self.assertEqual(self.find("XGROUP CREATE")["handler_function"], "CmdXGroup")
        self.assertEqual(
            docs_sync.commands_without_handler_source(
                self.root, ["XGROUP", "XGROUP CREATE", "XGROUP HELP", "CLIENT KILL"]),
            ["XGROUP HELP"],
        )

    def update_phase(self, commands: list[str]) -> tuple[str, str]:
        sha = "a" * 40
        facts = {"meta": {"dragonfly_commit": sha},
                 "data": {"commands": {c: {} for c in commands},
                          "command_acl": {c: ["@slow"] for c in commands}}}
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.multiple(docs_sync, DRAGONFLY_CHECKOUT=self.root,
                           ensure_dragonfly_checkout=lambda _tag: sha),
            patch.multiple(docs_sync.dfly_refs,
                           image_version=lambda _ref: (f"dragonfly v2.2.0-{sha}", sha),
                           load_facts=lambda *_a, **_k: facts),
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            docs_sync.update_phase({"after_commit": sha, "files_to_update": []}, "v2.2.0",
                                   skip_pull=True, dry_run=True)
        return stdout.getvalue(), stderr.getvalue()

    def test_update_phase_reports_handler_coverage(self) -> None:
        stdout, stderr = self.update_phase(["GET", "SET", "ACL", "ACL SETUSER", "FT.CREATE"])
        self.assertIn("handler source: found for 5 of 5 server commands", stdout)
        self.assertEqual(stderr, "")

        stdout, stderr = self.update_phase(["GET", "LOST", "NEWFORM"])
        self.assertIn("handler source: found for 1 of 3 server commands", stdout)
        self.assertIn("WARNING: no handler source for LOST, NEWFORM;", stderr)
        self.assertIn("tools/docsync/dfly_registry.py", stderr)


class SummaryTests(unittest.TestCase):
    def test_summary_lists_error_replies_and_unverified_blocks(self) -> None:
        results = [{"path": "docs/command-reference/x.md", "status": "updated", "notes": [],
                    "example_errors": [{"block": 1, "command": "BOOM",
                                        "reply": "(error) ERR boom"}],
                    "unverified_blocks": [{"block": 2, "kind": "push-mode",
                                           "command": "SUBSCRIBE news"}]}]
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            plan = root / "plan.json"
            plan.write_text('{"after": "v2.1.0", "files_to_update": []}')
            out = io.StringIO()
            with (
                patch.multiple(docs_sync, REPO_ROOT=root, PLANS_DIR=root / "plans",
                               update_phase=lambda *_a, **_k: results),
                patch.object(docs_sync.sys, "argv",
                             ["docs_sync.py", "--update-only-from", str(plan)]),
                redirect_stdout(out),
            ):
                code = docs_sync.main()
        self.assertEqual(code, 0)
        self.assertIn("docs/command-reference/x.md (updated): block 1: BOOM -> "
                      "(error) ERR boom", out.getvalue())
        self.assertIn("New example blocks that were not run (1)", out.getvalue())
        self.assertIn("docs/command-reference/x.md (updated): block 2 (push-mode): "
                      "SUBSCRIBE news", out.getvalue())


class UnpublishedPageTests(unittest.TestCase):
    def test_unpublished_pages_are_neither_indexed_nor_planned(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            for rel in ("docs/command-reference/stream/xgroup.md",
                        "docs/command-reference/pubsub/_unsupported/xgroup.md",
                        "docs/command-reference/_draft.md"):
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# XGROUP\n\nContainer.\n")
            with (
                patch.multiple(docs_sync, REPO_ROOT=root, DOCS_DIR=root / "docs"),
                redirect_stdout(io.StringIO()),
            ):
                indexed = [entry["path"] for entry in docs_sync.collect_md_index()]
                planned = docs_sync.plannable_path(
                    "docs/command-reference/pubsub/_unsupported/xgroup.md", "--also-update")
                kept = docs_sync.plannable_path("docs/command-reference/stream/xgroup.md", "--also-update")
        self.assertEqual(indexed, ["docs/command-reference/stream/xgroup.md"])
        self.assertIsNone(planned)
        self.assertEqual(kept, "docs/command-reference/stream/xgroup.md")


class ContentGuardTests(unittest.TestCase):
    PAGE = """---
description: "Offload large string values to SSD/NVMe storage."
---

import PageTitle from '@site/src/components/PageTitle';

# FT.ALIASDEL

<PageTitle title="Redis FT.ALIASDEL Command (Documentation) | Dragonfly" />

## Syntax

    FT.ALIASDEL alias

Batch I/O counters are available through `INFO stats`.
Padding text that keeps the page well above the structural length checks of the validator.

## Examples

```shell
dragonfly> FT.ALIASDEL products
OK
dragonfly> FT.SEARCH products-v2 * NOCONTENT
1) (integer) 1
2) "v2:1"
```

``` bash
dragonfly> FT.CREATE idx ON JSON SCHEMA $.title AS title TEXT
```
"""

    def test_changed_front_matter_is_rejected(self) -> None:
        out = self.PAGE.replace("SSD/NVMe", "SSD/NMe")
        self.assertIn("frontmatter was changed; it must stay byte-identical",
                      docs_sync.validate_update_output(self.PAGE, out))

    def test_removed_or_replaced_example_commands_are_rejected(self) -> None:
        out = self.PAGE.replace("dragonfly> FT.SEARCH products-v2 * NOCONTENT\n1) (integer) 1\n2) \"v2:1\"\n", "")
        out = out.replace("$.title AS title TEXT", "$.title AS title_text TEXT")
        errors = docs_sync.validate_update_output(self.PAGE, out)
        self.assertTrue(any(e.startswith("2 existing example command(s) were removed") for e in errors), errors)

    def test_changed_redis_cli_invocations_are_rejected(self) -> None:
        page = self.PAGE + "\n```shell\n$ redis-cli -3 HELLO\n```\n"
        out = page.replace("$ redis-cli -3 HELLO", "$ redis-cli -2 HELLO")
        errors = docs_sync.validate_update_output(page, out)
        self.assertTrue(any(e.startswith("1 existing example command(s) were removed") for e in errors), errors)

    def test_added_setup_lines_are_accepted(self) -> None:
        out = self.PAGE.replace("```shell\n", "```shell\ndragonfly> FT.CREATE products-v2 ON HASH PREFIX 1 v2: SCHEMA title TEXT\nOK\n", 1)
        self.assertEqual(docs_sync.validate_update_output(self.PAGE, out), [])

    def test_removed_prose_is_reported(self) -> None:
        out = self.PAGE.replace("Batch I/O counters are available through `INFO stats`.\n", "")
        self.assertEqual(docs_sync.removed_prose(self.PAGE, out),
                         ["Batch I/O counters are available through `INFO stats`."])
        self.assertEqual(docs_sync.removed_prose(self.PAGE, self.PAGE), [])


class ExampleBlockTests(unittest.TestCase):
    PAGE = (
        "# T\n\n```shell\ndragonfly> SET k v\nOK\n```\n\n"
        "```bash\ndragonfly> GET k\n\"v\"\n```\n\n"
        "- A step:\n\n  ```\n  dragonfly> GET k\n  \"v\"\n  ```\n\n"
        "```bash\n$ ls\n```\n\n"
        "```shell\n$ redis-cli PING\nPONG\n```\n"
    )

    def test_example_blocks_are_shell_blocks_and_blocks_with_a_dragonfly_prompt(self) -> None:
        blocks = docs_sync.example_blocks(self.PAGE)
        self.assertEqual([(b.info, b.indent) for b in blocks],
                         [("shell", ""), ("bash", ""), ("", "  "), ("shell", "")])
        self.assertEqual(docs_sync.extract_redis_invocations(self.PAGE),
                         ["SET k v", "GET k", "GET k", "PING"])

    def test_examples_of_every_block_are_observed(self) -> None:
        observations, notes = docs_sync.observe_examples(FakeDockerSession(), self.PAGE)
        self.assertEqual([(o["block"], o["invocation"], o.get("output")) for o in observations],
                         [(1, "SET k v", "OK"), (2, "GET k", "(nil)"), (3, "GET k", "(nil)"),
                          (4, "$ redis-cli PING", "PING")])
        self.assertIn("3 `dragonfly>` invocation(s) in 3 block(s)", notes[0])

    def test_commands_of_indented_blocks_are_guarded_and_are_not_prose(self) -> None:
        self.assertEqual(docs_sync.example_commands(self.PAGE)["dragonfly> GET k"], 2)
        out = self.PAGE.replace("  dragonfly> GET k\n", "  dragonfly> GET other\n")
        errors = docs_sync.validate_update_output("x" * 100 + self.PAGE, "x" * 100 + out)
        self.assertTrue(any(e.startswith("1 existing example command(s) were removed")
                            for e in errors), errors)
        self.assertEqual(docs_sync.prose_lines(self.PAGE), ["# T", "- A step:"])

    def test_block_that_starts_its_own_server_is_not_run(self) -> None:
        page = ("```bash\n$> dragonfly --maxmemory=1gb\n$> redis-cli\n"
                "dragonfly> GET key\n\"v\"\n```\n")
        session = FakeDockerSession()
        observations, _notes = docs_sync.observe_examples(session, page)
        self.assertEqual(session.scripts, [])
        self.assertTrue(observations[0]["skipped"])
        self.assertIn("$> dragonfly --maxmemory=1gb", observations[0]["skip_reason"])

        changed = page.replace('"v"', '"v"\ndragonfly> GET other\n"w"')
        updated, _errors, notes = docs_sync.verify_and_substitute_examples(
            changed, session, baseline_text=page)
        self.assertEqual(updated, changed)
        self.assertEqual(session.scripts, [])
        self.assertEqual(docs_sync.unverified_new_blocks(changed, page),
                         [{"block": 1, "kind": "redis-cli", "command": "GET key"}])
        self.assertTrue(any("other shell lines as written" in note for note in notes))

    def test_changed_bash_and_indented_blocks_keep_their_fences(self) -> None:
        page = ("```bash\ndragonfly> SET k v\nOK\n```\n\n"
                "1. Read it:\n\n   ``` bash\n   dragonfly> GET k\n   \"curated\"\n   ```\n")
        observations, _notes = docs_sync.observe_examples(FakeDockerSession(), page)
        changed = (page.replace("OK\n```", "OK\ndragonfly> GET k\nguess\n```")
                   .replace('   "curated"\n', '   "curated"\n\n   dragonfly> GET missing\n   guess\n'))
        updated, _errors, notes = docs_sync.verify_and_substitute_examples(
            changed, FakeDockerSession(), baseline_text=page, observations=observations)
        self.assertEqual(updated, (
            "```bash\ndragonfly> SET k v\nOK\ndragonfly> GET k\n\"v\"\n```\n\n"
            "1. Read it:\n\n   ``` bash\n   dragonfly> GET k\n   \"curated\"\n\n"
            "   dragonfly> GET missing\n   (nil)\n   ```\n"))
        self.assertIn("verified 4 `dragonfly>` invocation(s) in 2 block(s)", notes[0])


class BlockPairingTests(unittest.TestCase):
    A = "```shell\ndragonfly> SET a 1\nOK\ndragonfly> GET a\ncurated a\n```"
    B = "```shell\ndragonfly> SET b 1\nOK\ndragonfly> GET b\ncurated b\n```"
    NEW = "```shell\ndragonfly> SET n 1\nguess\n```"

    def kinds(self, text: str, baseline: str) -> list[str]:
        return [kind for _n, _b, kind in docs_sync.classify_blocks(text, baseline)]

    def pairs(self, text: str, baseline: str) -> dict[int, int]:
        return docs_sync.pair_blocks(docs_sync.example_blocks(baseline), baseline,
                                     docs_sync.example_blocks(text), text)

    def test_block_that_only_moved_is_unchanged(self) -> None:
        baseline = f"{self.A}\n\n{self.B}\n"
        text = f"{self.NEW}\n\n{self.A}\n\n{self.B}\n"
        self.assertEqual(self.kinds(text, baseline), ["changed", "unchanged", "unchanged"])
        self.assertEqual(self.pairs(text, baseline), {1: 0, 2: 1})

        session = FakeDockerSession()
        updated, _errors, _notes = docs_sync.verify_and_substitute_examples(
            text, session, baseline_text=baseline)
        self.assertEqual(updated, text.replace("guess", "OK"))
        self.assertEqual(len(session.scripts), 1)  # the curated blocks are not run

    def test_changed_block_pairs_with_the_block_it_shares_commands_with(self) -> None:
        baseline = f"{self.A}\n\n{self.B}\n"
        changed_b = self.B.replace("curated b\n", "curated b\ndragonfly> GET c\nguess\n")
        text = f"{self.A}\n\n{self.NEW}\n\n{changed_b}\n"
        self.assertEqual(self.kinds(text, baseline), ["unchanged", "changed", "changed"])
        self.assertEqual(self.pairs(text, baseline), {0: 0, 2: 1})

        # The new block is not taken for a changed block B: B keeps its output.
        observations, _notes = docs_sync.observe_examples(FakeDockerSession(), baseline)
        updated, _errors, _notes = docs_sync.verify_and_substitute_examples(
            text, FakeDockerSession(), baseline_text=baseline, observations=observations)
        self.assertIn("dragonfly> GET b\ncurated b\ndragonfly> GET c\n(nil)\n```", updated)
        self.assertIn("dragonfly> SET n 1\nOK\n```", updated)

    def test_blocks_without_common_commands_do_not_pair(self) -> None:
        self.assertEqual(self.pairs(f"{self.NEW}\n", f"{self.A}\n"), {})
        self.assertEqual(self.kinds(f"{self.NEW}\n", f"{self.A}\n"), ["changed"])

    def test_observed_replies_of_complete_blocks(self) -> None:
        observations = [
            {"block": 1, "invocation": "SET a 1", "output": "OK"},
            {"block": 1, "invocation": "GET a", "output": '"1"'},
            {"block": 2, "invocation": "GET b", "output": "(nil)"},
            {"block": 2, "invocation": "BLPOP l 0", "not_run": True, "failure": "timed out"},
            {"block": 3, "invocation": "WAIT 1 0", "skipped": True, "skip_reason": "topology"},
            {"block": 4, "invocation": "GET c", "output": "(nil)"},
            {"block": 4, "invocation": "$ redis-cli PING", "output": "PONG"},
        ]
        self.assertEqual(docs_sync.observed_replies(observations),
                         {1: ["OK", '"1"'], 4: ["(nil)"]})
        self.assertEqual(docs_sync.observed_replies(None), {})


def block_body(text: str) -> list[str]:
    return text.strip("\n").split("\n")


class OutputChoiceTests(unittest.TestCase):
    """choose_block_outputs: which outputs of a changed block stay as the page
    shows them. The cases are the ones the v2.2.0 sync damaged or met."""

    def choose(self, base: str | None, new: str, replies: list[str],
               before: list[str] | None, earlier_same: bool = True) -> list[docs_sync.OutputChoice]:
        examples = docs_sync.dfly_examples.block_examples(block_body(new))[1]
        base_examples = (None if base is None
                         else docs_sync.dfly_examples.block_examples(block_body(base))[1])
        self.assertEqual(len(examples), len(replies))
        return docs_sync.choose_block_outputs(examples, replies, base_examples, before,
                                              earlier_same)

    def sources(self, choices: list[docs_sync.OutputChoice]) -> list[str]:
        return [choice.source for choice in choices]

    BASE = textwrap.dedent("""\
        dragonfly> SET k v
        OK
        dragonfly> GET k
        "v"   # the value
        """)

    def test_new_command_gets_the_reply_and_untouched_outputs_stay(self) -> None:
        choices = self.choose(self.BASE, self.BASE + "dragonfly> STRLEN k\n(integer) 99\n",
                              ["OK", '"v"', "(integer) 1"], ["OK", '"v"'])
        self.assertEqual(self.sources(choices), ["page", "page", "server"])
        self.assertEqual([c.existing for c in choices], [True, True, False])
        self.assertEqual([c.difference for c in choices], ["same", "comment", "number"])
        self.assertEqual(choices[2].reply, ["(integer) 1"])

    def test_new_block_gets_every_reply(self) -> None:
        choices = self.choose(None, self.BASE, ["OK", '"v"'], None)
        self.assertEqual(self.sources(choices), ["server", "server"])
        self.assertFalse(any(c.existing for c in choices))

    def test_example_that_needs_a_pause_is_kept(self) -> None:
        # fieldexpire.md: the page shows the TTL some seconds later.
        base = textwrap.dedent("""\
            dragonfly> SET k v EX 10
            OK
            dragonfly> TTL k
            (integer) 7  # three seconds later
            """)
        replies = ["OK", "(integer) 10", "(integer) 1"]
        choices = self.choose(base, base + "dragonfly> PERSIST k\n(integer) 0\n", replies,
                              ["OK", "(integer) 10"])
        self.assertEqual(self.sources(choices), ["page", "page", "server"])
        self.assertEqual(choices[1].difference, "number")
        self.assertIn("the reply did not change", choices[1].why)
        # Also when a setup line was put before it, or an earlier block changed.
        with_setup = "dragonfly> DEL other\n(integer) 0\n" + base
        choices = self.choose(base, with_setup, ["(integer) 0", "OK", "(integer) 10"],
                              ["OK", "(integer) 10"])
        self.assertEqual(self.sources(choices), ["server", "page", "page"])
        choices = self.choose(base, base + "dragonfly> PERSIST k\n(integer) 0\n", replies,
                              ["OK", "(integer) 10"], earlier_same=False)
        self.assertEqual(self.sources(choices), ["page", "page", "server"])

    def test_sample_of_a_random_reply_is_kept_when_an_output_is_corrected(self) -> None:
        # zrandmember.md: the update corrects one output; the random picks of
        # the block must not be drawn again.
        base = textwrap.dedent("""\
            dragonfly> ZADD z 1 one 2 two 3 three
            (integer) 3
            dragonfly> ZRANDMEMBER z
            "two"
            dragonfly> ZRANDMEMBER z 1 WITHSCORES
            "one"
            "1"
            """)
        new = base.replace('"one"\n"1"', '1) "one"\n2) "1"')
        choices = self.choose(base, new,
                              ["(integer) 3", '"one"', '1) "three"\n2) "3"'],
                              ["(integer) 3", '"three"', '1) "two"\n2) "2"'])
        self.assertEqual(self.sources(choices), ["page", "page", "page"])
        self.assertEqual([c.difference for c in choices], ["same", "volatile", "volatile"])
        self.assertEqual([c.edited for c in choices], [False, False, True])

    def test_changed_output_that_is_wrong_is_replaced(self) -> None:
        new = self.BASE.replace('"v"   # the value', '"changed"')
        choices = self.choose(self.BASE, new, ["OK", '"v"'], ["OK", '"v"'])
        self.assertEqual(self.sources(choices), ["page", "server"])
        self.assertIn("changed output does not say what the server replies", choices[1].why)
        # A changed output that says the same in other words stays as written.
        new = self.BASE.replace('"v"   # the value', 'v')
        choices = self.choose(self.BASE, new, ["OK", '"v"'], ["OK", '"v"'])
        self.assertEqual(self.sources(choices), ["page", "page"])
        self.assertEqual(choices[1].difference, "format")

    def test_removed_output_is_put_back(self) -> None:
        new = self.BASE.replace('"v"   # the value\n', "")
        choices = self.choose(self.BASE, new, ["OK", '"v"'], ["OK", '"v"'])
        self.assertEqual(self.sources(choices), ["page", "server"])
        # A command the page shows without output stays without it.
        bare = "dragonfly> SET k v\ndragonfly> GET k\n\"v\"\n"
        choices = self.choose(bare, bare + "dragonfly> DEL k\n", ["OK", '"v"', "(integer) 1"],
                              ["OK", '"v"'])
        self.assertEqual(self.sources(choices), ["page", "page", "server"])
        self.assertEqual(choices[0].difference, "bare")

    def test_setup_line_changes_what_an_existing_command_replies(self) -> None:
        base = textwrap.dedent("""\
            dragonfly> LRANGE mylist 0 -1
            1) "a"
            2) "b"
            """)
        # The setup makes the block give what the page shows: nothing to replace.
        choices = self.choose(base, "dragonfly> RPUSH mylist a b\n(integer) 2\n" + base,
                              ["(integer) 2", '1) "a"\n2) "b"'], ["(empty array)"])
        self.assertEqual(self.sources(choices), ["server", "page"])
        # The setup gives other data. The output did not say what the server
        # replied before the update either, so it is not this run's to rewrite:
        # it stays and is reported.
        choices = self.choose(base, "dragonfly> RPUSH mylist x\n(integer) 1\n" + base,
                              ["(integer) 1", '1) "x"'], ["(empty array)"])
        self.assertEqual(self.sources(choices), ["server", "page"])
        self.assertEqual(choices[1].difference, "mismatch")
        self.assertIn("differed from the reply before the update as well", choices[1].why)

    def test_new_line_changes_what_a_correct_output_must_say(self) -> None:
        base = textwrap.dedent("""\
            dragonfly> RPUSH mylist a b
            (integer) 2
            dragonfly> LRANGE mylist 0 -1
            1) "a"
            2) "b"
            """)
        new = base.replace("dragonfly> LRANGE",
                           "dragonfly> RPUSH mylist c\n(integer) 3\ndragonfly> LRANGE")
        choices = self.choose(base, new, ["(integer) 2", "(integer) 3", '1) "a"\n2) "b"\n3) "c"'],
                              ["(integer) 2", '1) "a"\n2) "b"'])
        self.assertEqual(self.sources(choices), ["page", "server", "server"])
        self.assertIn("said what the server replied before the update and no longer does",
                      choices[2].why)
        # Without the run before the update nobody knows what it said: the
        # commands before it changed, so the reply is written.
        choices = self.choose(base, new, ["(integer) 2", "(integer) 3", '1) "a"\n2) "b"\n3) "c"'],
                              None)
        self.assertEqual(self.sources(choices), ["page", "server", "server"])

    STREAM = textwrap.dedent("""\
        dragonfly> XADD s * f v
        "1526919030474-55"
        dragonfly> XLEN s
        (integer) 1  # one entry
        """)

    def test_sample_id_stays_next_to_a_new_reply(self) -> None:
        # The new XRANGE shows the id of this run. The id under XADD is the
        # page's sample and stays; update_one_file reports the pair.
        new = self.STREAM + "dragonfly> XRANGE s - +\nguess\n"
        choices = self.choose(self.STREAM, new,
                              ['"1796853367240-0"', "(integer) 1",
                               '1) 1) "1796853367240-0"\n   2) 1) "f"\n      2) "v"'],
                              ['"1796853300000-0"', "(integer) 1"])
        self.assertEqual(self.sources(choices), ["page", "page", "server"])
        self.assertEqual([c.difference for c in choices[:2]], ["volatile", "comment"])
        # Without a new reply in the block the sample id stays as well.
        new = self.STREAM.replace("# one entry", "# a single entry")
        choices = self.choose(self.STREAM, new, ['"1796853367240-0"', "(integer) 1"],
                              ['"1796853300000-0"', "(integer) 1"])
        self.assertEqual(self.sources(choices), ["page", "page"])
        self.assertEqual(choices[0].difference, "volatile")

    def test_block_that_names_its_sample_id_is_left_alone(self) -> None:
        # stream/xdel.md: XDEL names the id the page shows, which no run gives
        # again. A reply of this run under XADD or XLEN would contradict the
        # XDEL between them, whatever else changed in the block or before it.
        base = textwrap.dedent("""\
            dragonfly> XADD s * f v
            "1526919030474-55"
            dragonfly> XDEL s 1526919030474-55
            (integer) 1
            dragonfly> XLEN s
            (integer) 0
            """)
        replies = ['"1796853367240-0"', "(integer) 0", "(integer) 1"]
        before = ['"1796853300000-0"', "(integer) 0", "(integer) 1"]
        for earlier_same in (True, False):
            choices = self.choose(base, base + "dragonfly> PING\nPONG\n", replies + ["PONG"],
                                  before, earlier_same)
            self.assertEqual(self.sources(choices), ["page", "page", "page", "server"])
        choices = self.choose(base, "dragonfly> DEL s\n(integer) 0\n" + base,
                              ["(integer) 0"] + replies, before)
        self.assertEqual(self.sources(choices), ["server", "page", "page", "page"])
        self.assertEqual([c.difference for c in choices[1:]], ["number", "number", "number"])
        self.assertIn("differed from the reply before the update as well", choices[1].why)
        self.assertIn("the reply did not change", choices[2].why)

    def test_change_in_an_earlier_block_does_not_replace_a_sample(self) -> None:
        # The reply before the update is no second run here: the id may differ
        # because of the earlier block. It still shows that the page's id was
        # not the server's before the update, so the id stays and is reported.
        new = self.STREAM.replace("# one entry", "# a single entry")
        choices = self.choose(self.STREAM, new, ['"1796853367240-0"', "(integer) 1"],
                              ['"1796853300000-0"', "(integer) 1"], earlier_same=False)
        self.assertEqual(self.sources(choices), ["page", "page"])
        self.assertEqual(choices[0].difference, "number")
        self.assertIn("differed from the reply before the update as well", choices[0].why)

    def test_without_the_run_before_the_update(self) -> None:
        # Nothing that runs before the outputs changed: they stay.
        new = self.STREAM.replace("# one entry", "# a single entry")
        choices = self.choose(self.STREAM, new, ['"1796853367240-0"', "(integer) 1"], None)
        self.assertEqual(self.sources(choices), ["page", "page"])
        self.assertEqual(choices[0].difference, "number")
        # Also next to a new reply.
        new = self.STREAM + "dragonfly> XRANGE s - +\nguess\n"
        choices = self.choose(self.STREAM, new,
                              ['"1796853367240-0"', "(integer) 1", '1) 1) "1796853367240-0"'],
                              None)
        self.assertEqual(self.sources(choices), ["page", "page", "server"])
        self.assertEqual(choices[0].difference, "number")


class KeptOutputTests(unittest.TestCase):
    BASELINE = (
        "Intro.\n\n```shell\ndragonfly> SET key value\nOK\n```\n\n"
        "```shell\n# Read the list.\ndragonfly> LRANGE mylist 0 -1  # all of it\n"
        "1) \"a\"  # first\n2) \"b\"\n\n"
        "dragonfly> GET key\n\"curated\"  # set in the block above\n```\n"
    )

    def test_only_what_the_update_added_is_written(self) -> None:
        session = FakeDockerSession()
        observations, _notes = docs_sync.observe_examples(session, self.BASELINE)
        changed = self.BASELINE.replace(
            '"curated"  # set in the block above\n',
            '"curated"  # set in the block above\ndragonfly> GET other\nguess\n')
        decisions: list[dict] = []
        updated, errors, notes = docs_sync.verify_and_substitute_examples(
            changed, FakeDockerSession(), baseline_text=self.BASELINE,
            observations=observations, decisions=decisions)

        self.assertEqual(updated, changed.replace("guess", "(nil)"))
        self.assertEqual(errors, [])
        self.assertEqual([(d["block"], d["command"], d["source"], d["difference"])
                          for d in decisions], [
            (2, "LRANGE mylist 0 -1  # all of it", "page", "comment"),
            (2, "GET key", "page", "nodata"),
            (2, "GET other", "server", "nodata"),
        ])
        self.assertEqual(decisions[1]["written"], ['"curated"  # set in the block above'])
        self.assertEqual(decisions[1]["reply"], ["(nil)"])
        self.assertIn("wrote the server's reply under 1 new command(s) and in place of 0 "
                      "existing output(s); kept the other 2 output(s) as written, 1 of them "
                      "differ from the reply as they did before the update", notes[1])

    def test_without_observations_an_untouched_output_stays(self) -> None:
        # Nothing that runs before `GET key` changed, so the update is not
        # what makes its output differ from the reply.
        changed = self.BASELINE.replace(
            '"curated"  # set in the block above\n',
            '"curated"  # set in the block above\ndragonfly> GET other\nguess\n')
        updated, _errors, _notes = docs_sync.verify_and_substitute_examples(
            changed, FakeDockerSession(), baseline_text=self.BASELINE)
        self.assertEqual(updated, changed.replace("guess", "(nil)"))

    def test_error_reply_under_a_kept_output_is_not_listed_as_shown(self) -> None:
        baseline = "```shell\ndragonfly> BOOM\n(error) ERR boom\ndragonfly> BOOM\nOK\n```\n"
        observations, _notes = docs_sync.observe_examples(FakeDockerSession(), baseline)
        changed = baseline.replace("OK\n```", "OK\ndragonfly> GET k\n```")
        decisions: list[dict] = []
        updated, errors, _notes = docs_sync.verify_and_substitute_examples(
            changed, FakeDockerSession(), baseline_text=baseline, observations=observations,
            decisions=decisions)
        self.assertIn("dragonfly> BOOM\nOK\ndragonfly> GET k\n(nil)\n```", updated)
        self.assertEqual(errors, [{"block": 1, "command": "BOOM", "reply": "(error) ERR boom"}])
        self.assertEqual([d["difference"] for d in decisions], ["same", "error", "bare"])


class TimeComplexityTests(unittest.TestCase):
    # stream/xpending.md: the statement the v2.2.0 update collapsed to one line.
    XPENDING = (
        "- **Time complexity:** O(N) with N being the number of elements returned, so asking "
        "for a small fixed number of entries per call is O(1).\n"
        "  O(M), where M is the total number of entries scanned when used with the `IDLE` "
        "filter.\n"
        "  When the command returns just the summary and the list of consumers is small, it "
        "runs in O(1) time.\n"
        "  Otherwise, an additional O(N) time for iterating every consumer.\n"
        "- **ACL categories:** @read, @stream, @slow\n"
    )
    PAGE = PAGE_HEAD.format(title="XPENDING") + "## Syntax\n\n    XPENDING key group\n\n" + XPENDING + (
        "\nText that keeps the page above the structural length checks, and then some more.\n")

    def test_statement_is_the_line_and_the_lines_that_continue_it(self) -> None:
        lines = self.PAGE.split("\n")
        (start, end), = docs_sync.time_complexity_statements(self.PAGE)
        self.assertTrue(lines[start].startswith("- **Time complexity:** O(N) with N"))
        self.assertEqual(end - start, 4)
        self.assertTrue(lines[end].startswith("- **ACL categories:**"))
        # A statement written as a list (generic/delex.md), and a plain one.
        delex = ("**Time complexity:**\n- O(1) when no condition is specified\n"
                 "- O(N) for digest comparisons\n\n**ACL categories:** @write\n\n"
                 "**Time complexity:** O(1)\n**ACL categories:** @fast\n")
        self.assertEqual(docs_sync.time_complexity_statements(delex), [(0, 3), (6, 7)])
        self.assertEqual(docs_sync.time_complexity_statements("# GET\n\nNo metadata.\n"), [])

    def test_rewritten_statement_is_restored_and_reported(self) -> None:
        collapsed = "- **Time complexity:** O(N) with N being the number of entries returned."
        out = self.PAGE.replace(self.XPENDING.split("- **ACL")[0], collapsed + "\n")
        out = out.replace("and then some more", "and a changed sentence")
        restored, proposals = docs_sync.restore_time_complexity(self.PAGE, out)
        self.assertEqual(restored, self.PAGE.replace("and then some more", "and a changed sentence"))
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["proposed"], collapsed)
        self.assertEqual(proposals[0]["kept"].count("\n"), 3)
        self.assertEqual(docs_sync.validate_update_output(self.PAGE, restored), [])
        # Untouched, or changed in trailing whitespace only: nothing to report.
        self.assertEqual(docs_sync.restore_time_complexity(self.PAGE, self.PAGE), (self.PAGE, []))
        spaced = self.PAGE.replace("every consumer.\n", "every consumer.  \n")
        self.assertEqual(docs_sync.restore_time_complexity(self.PAGE, spaced), (self.PAGE, []))

    def test_added_or_removed_statement_is_rejected(self) -> None:
        removed = self.PAGE.replace(self.XPENDING.split("- **ACL")[0], "")
        self.assertEqual(docs_sync.restore_time_complexity(self.PAGE, removed), (removed, []))
        errors = docs_sync.validate_update_output(self.PAGE, removed)
        self.assertTrue(any("`**Time complexity:**` statement was removed" in e for e in errors),
                        errors)
        errors = docs_sync.validate_update_output(removed, self.PAGE)
        self.assertTrue(any("`**Time complexity:**` statement was added" in e for e in errors),
                        errors)


class UpdateAnswerTests(unittest.TestCase):
    """update_one_file: what happens to the LLM's answer before the examples run."""
    run_update = UpdateOneFileTests.run_update
    PAGE = PAGE_HEAD.format(title="ACL SETUSER") + """\
## Syntax

    ACL SETUSER username [rule ...]

**Time complexity:** O(N) where N is the number of rules provided.
**ACL categories:** @admin, @dangerous, @slow

Padding text that keeps the page well above the structural length checks.

## Examples

```shell
dragonfly> GET key
(nil)
dragonfly> BOOM
OK
```
"""

    def test_time_complexity_is_kept_and_the_proposal_reported(self) -> None:
        llm = (self.PAGE.replace("O(N) where N is the number of rules provided.", "O(1)")
               .replace("Padding text", "Changed padding text"))
        result, written, _prompts, _debug = self.run_update(self.PAGE, llm, FakeDockerSession())
        self.assertEqual(result["status"], "updated")
        self.assertEqual(written, self.PAGE.replace("Padding text", "Changed padding text"))
        self.assertEqual(result["time_complexity_proposals"], [{
            "kept": "**Time complexity:** O(N) where N is the number of rules provided.",
            "proposed": "**Time complexity:** O(1)"}])

    def test_only_the_complexity_changed_means_no_write(self) -> None:
        llm = self.PAGE.replace("O(N) where N is the number of rules provided.", "O(1)")
        result, written, _prompts, _debug = self.run_update(self.PAGE, llm, FakeDockerSession())
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(written, self.PAGE)
        self.assertEqual(len(result["time_complexity_proposals"]), 1)

    def test_rejected_answer_is_asked_again_with_the_errors(self) -> None:
        # json.debug-fields.md, xpending.md: the first answer replaced an
        # example command that is wrong on the server; the whole page failed.
        first = self.PAGE.replace("dragonfly> BOOM\nOK\n", "").replace("Padding", "Changed padding")
        second = self.PAGE.replace("Padding", "Changed padding")
        result, written, prompts, debug = self.run_update(
            self.PAGE, [first, second], FakeDockerSession())
        self.assertEqual(result["status"], "updated")
        self.assertEqual(written, second)
        self.assertEqual(len(prompts), 2)
        self.assertNotIn("previous_answer_rejected", prompts[0])
        self.assertTrue(prompts[1].startswith(prompts[0]))
        retry = prompts[1][len(prompts[0]):]
        self.assertIn("=== previous_answer_rejected ===", retry)
        self.assertIn("1 existing example command(s) were removed or changed: dragonfly> BOOM",
                      retry)
        self.assertEqual([path.name.split("_docs_")[0] for path in debug], ["docs_sync_rejected"])
        self.assertTrue(any("the first LLM answer failed structural validation" in note
                            for note in result["notes"]))
        # The second answer left the example block alone: it is not run again.
        self.assertNotIn("example_differences", result)
        self.assertNotIn("rewritten_examples", result)

    def test_answer_rejected_twice_fails_the_page(self) -> None:
        bad = self.PAGE.replace("dragonfly> BOOM\nOK\n", "")
        result, written, prompts, debug = self.run_update(self.PAGE, bad, FakeDockerSession())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(written, self.PAGE)
        self.assertEqual(len(prompts), 2)
        self.assertIn("structural validation failed", result["error"])
        self.assertIn("the first answer was rejected too", result["error"])
        self.assertEqual(sorted(path.name.split("_docs_")[0] for path in debug),
                         ["docs_sync_rejected", "docs_sync_rejected_retry"])

    def test_reason_of_the_plan_entry_reaches_the_llm(self) -> None:
        llm = self.PAGE.replace("Padding", "Changed padding")
        reason = "examples_check.py: `GET key` (line 15): the page shows \"v\"; Dragonfly replies (nil)"
        _result, _written, prompts, _debug = self.run_update(
            self.PAGE, llm, FakeDockerSession(), entry={"reason": reason, "diff_context": None})
        section = prompts[0].split("=== update_reason")[1].split("\n=== ")[0]
        self.assertIn(reason, section)
        # The default reason of --also-update says nothing: no section.
        _result, _written, prompts, _debug = self.run_update(
            self.PAGE, llm, FakeDockerSession(),
            entry={"reason": docs_sync.MANUAL_REASON, "diff_context": None})
        self.assertNotIn("=== update_reason", prompts[0])

    def test_replaced_and_kept_outputs_are_reported(self) -> None:
        # The LLM changes the first output to a wrong one and adds a command;
        # the second output was wrong before and stays.
        llm = self.PAGE.replace("(nil)\n", '"guess"\n').replace(
            "OK\n```", "OK\ndragonfly> GET other\n```")
        result, written, _prompts, _debug = self.run_update(self.PAGE, llm, FakeDockerSession())
        self.assertEqual(result["status"], "updated")
        self.assertEqual(written, self.PAGE.replace("OK\n```", "OK\ndragonfly> GET other\n(nil)\n```"))
        self.assertEqual(result["rewritten_examples"], [{
            "block": 1, "command": "GET key", "was": ['"guess"'], "now": ["(nil)"],
            "why": "the changed output does not say what the server replies"}])
        self.assertEqual([(e["command"], e["difference"], e["page"], e["reply"])
                          for e in result["example_differences"]],
                         [("BOOM", "error", ["OK"], ["(error) ERR boom"])])
        self.assertNotIn("example_errors", result)
        self.assertNotIn("sample_outputs", result)

    def test_sample_next_to_a_reply_of_this_run_is_reported(self) -> None:
        # NEWID replies another id in every run. The page's sample stays and
        # the new command gets this run's reply, so the pair is reported.
        page = self.PAGE.replace("dragonfly> GET key\n(nil)\n",
                                 'dragonfly> NEWID\n"1526919030474-0"\n')
        llm = page.replace("OK\n```", "OK\ndragonfly> GET other\n```")
        result, written, _prompts, _debug = self.run_update(page, llm, FakeDockerSession())
        self.assertEqual(written, page.replace("OK\n```", "OK\ndragonfly> GET other\n(nil)\n```"))
        self.assertEqual(result["sample_outputs"], [{
            "block": 1, "command": "NEWID", "page": ['"1526919030474-0"'],
            "reply": ['"1796853300002-0"']}])
        self.assertNotIn("rewritten_examples", result)
        # A sample in a block without a reply of this run has nothing to fit.
        llm = page.replace('"1526919030474-0"', '"1526919030474-0"  # the new id')
        result, written, _prompts, _debug = self.run_update(page, llm, FakeDockerSession())
        self.assertEqual(written, llm)
        self.assertNotIn("sample_outputs", result)


class UpdateReasonTests(unittest.TestCase):
    def test_also_update_file_with_reasons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pages.txt"
            path.write_text(
                "# pages found by hand\n\n"
                "docs/command-reference/strings/get.md\n"
                "docs/a.md\texamples_check.py: `GET k` replies (nil); the page shows \"v\"\n"
                "docs/b.md  the note about RESET is out of date  \n", encoding="utf-8")
            self.assertEqual(docs_sync.parse_also_update(path), [
                ("docs/command-reference/strings/get.md", ""),
                ("docs/a.md", 'examples_check.py: `GET k` replies (nil); the page shows "v"'),
                ("docs/b.md", "the note about RESET is out of date"),
            ])
        self.assertEqual(docs_sync.parse_also_update(None), [])

    def test_reasons_that_the_diff_context_does_not_carry(self) -> None:
        reasons = docs_sync.update_reasons
        self.assertEqual(reasons({"reason": docs_sync.MANUAL_REASON, "diff_context": None}), [])
        self.assertEqual(reasons({"reason": "found by the examples check", "diff_context": None}),
                         ["found by the examples check"])
        # A discovered entry: its reason is in diff_context already.
        discovered = {"reason": "commit abc changed GET",
                      "diff_context": {"discovery_reason": "commit abc changed GET"}}
        self.assertEqual(reasons(discovered), [])
        self.assertEqual(reasons({**discovered, "manual_reason": "the example is wrong"}),
                         ["the example is wrong"])
        # A plan edited by hand: the new reason is not in the diff_context.
        self.assertEqual(reasons({**discovered, "reason": "verified: RESET clears the name"}),
                         ["verified: RESET clears the name"])
        self.assertEqual(reasons({}), [])

    def test_update_prompt_shows_the_reason(self) -> None:
        text = docs_sync.build_update_user_text(
            "docs/a.md", "# A\n", None, None, [], [], reasons=["the example is wrong"])
        self.assertIn("=== update_reason", text)
        self.assertIn("\nthe example is wrong\n", text)
        self.assertNotIn("=== update_reason",
                         docs_sync.build_update_user_text("docs/a.md", "# A\n", None, None, [], []))


class PacedSessionTests(unittest.TestCase):
    """DockerSession._run feeding a script slowly (examples_check.py's second run)."""

    def feed(self, expected_waits: list[float], **pacing) -> None:
        """Feed a four-line script; the waits while feeding must be `expected_waits`."""
        waits: list[float] = []
        session = docs_sync.DockerSession(container="none", tag="none")
        with patch.object(docs_sync.time, "sleep", waits.append):
            run = session._run(["cat"], stdin="a\nb\nc\nd\n", **pacing)
        self.assertEqual((run.stdout, run.returncode, run.timed_out, run.stderr),
                         ("a\nb\nc\nd\n", 0, False, ""))
        # Waiting for the process to end may sleep too: only the feeding is compared.
        self.assertEqual(waits[:len(expected_waits)], expected_waits)

    def test_lines_are_fed_apart_and_a_pause_comes_before_its_line(self) -> None:
        # After each line the delay; before "c" (script line 2) the pause.
        self.feed([0.02, 0.02, 1.1, 0.02, 0.02], line_delay=0.02, pauses={2: 1.1})

    def test_pause_without_delay_and_no_pacing(self) -> None:
        self.feed([0.5, 0.0, 0.0, 0.0, 0.7, 0.0], pauses={0: 0.5, 3: 0.7})
        self.feed([])


if __name__ == "__main__":
    unittest.main()
