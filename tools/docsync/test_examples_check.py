from __future__ import annotations

import io
import itertools
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools.docsync import docs_sync, examples_check
from tools.docsync.test_docs_sync import FakeDockerSession


class FakeServer(FakeDockerSession):
    """The in-memory redis-cli of test_docs_sync.py with a few more commands.
    CLIENT ID answers with the server's number, so it differs between runs."""

    def __init__(self, number: int, timeout_on: str | None = None) -> None:
        super().__init__(timeout_on=timeout_on)
        self.number = number
        self.container = f"fake-{number}"
        self.delays: list[float] = []
        self.pauses: list[dict[int, float]] = []
        self.waited_before: list[str] = []

    def run_session(self, script: str, line_delay: float = 0.0,
                    pauses: dict[int, float] | None = None) -> docs_sync.SessionRun:
        self.delays.append(line_delay)
        self.pauses.append(pauses or {})
        lines = script.splitlines()
        self.waited_before = [lines[number] for number in pauses or {}]
        return super().run_session(script)

    def reply(self, line: str) -> list[str]:
        name = line.upper()
        if name == "PING":
            return ["PONG"]
        if name == "CLIENT ID":
            return [f"(integer) {self.number}"]
        if name.startswith("TTL "):  # a second less after a wait
            return [f"(integer) {59 if line in self.waited_before else 60}"]
        if name == "DBSIZE":
            return [f"(integer) {len(self.store)}"]
        if name.startswith("SRANDMEMBER"):
            return ['"b"']  # every server happens to pick the same member
        if name.startswith("SMEMBERS"):
            return ['1) "a"', '2) "b"', '3) "c"']
        if name.startswith("DEL "):
            return [f"(integer) {int(self.store.pop(line.split()[1], None) is not None)}"]
        return super().reply(line)


class FakeServers:
    def __init__(self, timeout_on: str | None = None, docker_timeout_on: str | None = None) -> None:
        self.numbers = itertools.count(1)
        self.timeout_on = timeout_on
        self.docker_timeout_on = docker_timeout_on
        self.booted: list[FakeServer] = []
        self.removed: list[str] = []
        self.server_class = FakeServer

    def boot(self) -> FakeServer:
        server = self.server_class(next(self.numbers), timeout_on=self.timeout_on)
        if self.docker_timeout_on:
            run_session = server.run_session

            def guarded(script: str, line_delay: float = 0.0,
                        pauses: dict[int, float] | None = None) -> docs_sync.SessionRun:
                if self.docker_timeout_on in script:
                    raise docs_sync.DockerTimeout("docker exec did not finish")
                return run_session(script, line_delay, pauses)
            server.run_session = guarded
        self.booted.append(server)
        return server

    def remove(self, name: str) -> None:
        self.removed.append(name)

    def remove_all(self) -> None:
        pass


class DroppingServer(FakeServer):
    """redis-cli loses the connection on `GET k`: it prints nothing for that
    line, writes to stderr and goes on, so every reply marker still comes."""

    def __init__(self, number: int, timeout_on: str | None = None) -> None:
        super().__init__(number, timeout_on)
        self.drop_connection_on = "GET k"


def servers_of(server_class: type) -> FakeServers:
    servers = FakeServers()
    servers.server_class = server_class
    return servers


def check(page: str, servers: FakeServers | None = None) -> list[dict]:
    servers = servers or FakeServers()
    with tempfile.TemporaryDirectory() as tmp, patch.object(examples_check, "RUN_GAP_S", 0):
        path = Path(tmp) / "page.md"
        path.write_text(page, encoding="utf-8")
        records = examples_check.check_page(servers, path)
    assert sorted(servers.removed) == sorted(s.container for s in servers.booted)
    return records


def differences(records: list[dict]) -> list[list[str]]:
    return [[c["difference"] for c in r["commands"]] for r in records]


class PageBlocksTests(unittest.TestCase):
    def test_blocks_with_dragonfly_prompts_of_any_fence(self) -> None:
        page = (
            "# T\n\n```shell\ndragonfly> SET k v  # a comment\nOK\ndragonfly> GET k\n\"v\"\n```\n\n"
            "- item\n\n  ```bash\n  dragonfly> PING\n  PONG\n  ```\n\n"
            "```shell\n$ redis-cli PING\nPONG\n```\n\n"
            "```\ndragonfly> SUBSCRIBE ch\n```\n")
        blocks = examples_check.page_blocks(page)
        self.assertEqual([b["commands"] for b in blocks],
                         [["SET k v", "GET k"], ["PING"], ["SUBSCRIBE ch"]])
        self.assertEqual([b["info"] for b in blocks], ["shell", "bash", ""])
        self.assertEqual([b["indented"] for b in blocks], [False, True, False])
        self.assertEqual([b["push"] for b in blocks], [False, False, True])
        self.assertEqual(blocks[0]["line"], 3)
        self.assertEqual(blocks[0]["lines"], [4, 6])
        self.assertEqual(blocks[0]["outputs"], [["OK"], ['"v"']])
        self.assertEqual(blocks[1]["lines"], [13])


class CheckPageTests(unittest.TestCase):
    def test_page_that_tells_one_story_is_judged_in_page_order(self) -> None:
        records = check("```shell\ndragonfly> SET k v\nOK\n```\n\n"
                        "```shell\ndragonfly> GET k\n\"v\"\n```\n")
        self.assertEqual([r["mode"] for r in records], ["continuous", "continuous"])
        self.assertEqual(differences(records), [["same"], ["same"]])
        self.assertEqual(records[1]["other_mode_difference"], "nodata")

    def test_page_whose_blocks_start_over_is_judged_on_new_servers(self) -> None:
        records = check("```shell\ndragonfly> SET k v\nOK\n```\n\n"
                        "```shell\ndragonfly> GET k\n(nil)\ndragonfly> SET k w\nOK\n```\n")
        self.assertEqual([r["mode"] for r in records], ["continuous", "fresh"])
        self.assertEqual(differences(records), [["same"], ["same", "same"]])

    def test_wrong_output_is_recorded_with_the_reply(self) -> None:
        records = check("```shell\ndragonfly> SET k v\nOK\ndragonfly> GET k\n\"other\"\n```\n")
        command = records[0]["commands"][1]
        self.assertEqual(command["difference"], "mismatch")
        self.assertEqual((command["page"], command["reply"]), (['"other"'], ['"v"']))
        self.assertEqual(command["line"], 4)
        self.assertEqual(records[0]["difference"], "mismatch")
        self.assertTrue(examples_check.reportable(command))
        self.assertIsNotNone(command["fingerprint"])

    def test_page_order_is_reported_when_both_ways_differ_as_often(self) -> None:
        # In page order only the last reply differs (the key did not expire);
        # on a new server only the first one does.
        records = check("```shell\ndragonfly> SET k v\nOK\n```\n\n"
                        "```shell\ndragonfly> GET k\n\"v\"\ndragonfly> GET k\n(nil)\n```\n")
        self.assertEqual(records[1]["mode"], "continuous")
        self.assertEqual(differences(records)[1], ["same", "mismatch"])

    def test_the_way_with_fewer_differences_is_reported(self) -> None:
        # Page order: both replies of the second block differ. New server: one.
        records = check("```shell\ndragonfly> SET k v\nOK\n```\n\n"
                        "```shell\ndragonfly> GET k\n(nil)\ndragonfly> DEL k\n(integer) 0\n"
                        "dragonfly> GET k\n\"x\"\n```\n")
        self.assertEqual(records[1]["mode"], "fresh")
        self.assertEqual(differences(records)[1], ["same", "same", "nodata"])

    def test_cosmetic_differences_are_not_reportable(self) -> None:
        records = check("```shell\ndragonfly> PING\n\"PONG\"\n"
                        "dragonfly> SMEMBERS s\n1) \"c\"\n2) \"b\"\n3) \"a\"\n"
                        "dragonfly> SET k v  # creates the key\n"
                        "dragonfly> GET k\n\"v\"  # the value\n```\n")
        self.assertEqual(differences(records), [["format", "order", "bare", "comment"]])
        self.assertFalse(any(examples_check.reportable(c) for c in records[0]["commands"]))

    def test_reply_that_differs_between_the_two_runs_is_volatile(self) -> None:
        records = check("```shell\ndragonfly> CLIENT ID\n(integer) 1234\n```\n")
        command = records[0]["commands"][0]
        self.assertEqual(command["difference"], "volatile")
        self.assertIsNotNone(command["reply_b"])
        self.assertNotEqual(command["reply"], command["reply_b"])

    def test_random_pick_and_what_follows_it_are_compared_by_layout(self) -> None:
        # Both runs pick "b"; the page shows another member and what was left
        # after its own pick. Neither is an error.
        page = ("```shell\ndragonfly> SRANDMEMBER s\n\"a\"\n"
                "dragonfly> SMEMBERS s\n1) \"x\"\n2) \"y\"\n3) \"z\"\n```\n\n"
                "```shell\ndragonfly> GET k\n\"sample\"\n```\n")
        records = check(page)
        self.assertEqual(differences(records)[0], ["volatile", "volatile"])
        # In page order the next block may depend on the pick too; on a new
        # server it does not, and there the output is plainly wrong.
        self.assertEqual((records[1]["mode"], records[1]["difference"],
                          records[1]["other_mode_difference"]),
                         ("continuous", "volatile-shape", "nodata"))
        # Another layout is reported: ZRANDMEMBER-like replies changed shape.
        records = check("```shell\ndragonfly> SRANDMEMBER s\n1) \"a\"\n```\n")
        self.assertEqual(differences(records), [["volatile-shape"]])

    def test_second_run_is_paced(self) -> None:
        servers = FakeServers()
        check("```shell\ndragonfly> PING\nPONG\n```\n", servers)
        self.assertEqual(sorted(delay for server in servers.booted for delay in server.delays),
                         [0.0, 0.0, examples_check.LINE_DELAY_S, examples_check.LINE_DELAY_S])
        self.assertEqual(len(servers.booted), 4)  # no third run: nothing to confirm

    def test_number_that_two_runs_agree_on_gets_a_run_that_waits(self) -> None:
        # hsetex.md: FIELDTTL replied 61 or 60 within the same second, so a
        # check found the reply volatile in one run and wrong in the next.
        servers = FakeServers()
        records = check("```shell\ndragonfly> SET k v\nOK\n"
                        "dragonfly> TTL k\n(integer) 4\n"       # the clock: a sample
                        "dragonfly> DBSIZE\n(integer) 7\n"      # not the clock: wrong
                        "dragonfly> GET k\n\"v\"\n```\n", servers)
        self.assertEqual(differences(records), [["same", "volatile", "number", "same"]])
        self.assertEqual([c["reply_b"] for c in records[0]["commands"]],
                         [None, ["(integer) 59"], None, None])
        pause = examples_check.CLOCK_PAUSE_S
        # Runs A and B of both ways, then a third run that waits. Script
        # lines: a command, then its reply marker; TTL is line 2, DBSIZE line 4.
        self.assertEqual(sorted((delay, sorted(pauses.items()))
                                for server in servers.booted
                                for delay, pauses in zip(server.delays, server.pauses)),
                         [(0.0, []), (0.0, []),
                          (examples_check.LINE_DELAY_S, []), (examples_check.LINE_DELAY_S, []),
                          (examples_check.LINE_DELAY_S, [(2, pause), (4, pause)]),
                          (examples_check.LINE_DELAY_S, [(2, pause), (4, pause)])])

    def test_run_that_waits_counts_for_the_unconfirmed_numbers_only(self) -> None:
        # The wait before TTL lets the key of the next command expire in the
        # third run. The page's GET output is wrong in both regular runs and
        # is reported; the third run does not make it a sample.
        class Expiring(FakeServer):
            def reply(self, line: str) -> list[str]:
                if line == "GET short" and self.waited_before:
                    return ["(nil)"]
                return super().reply(line)

        servers = FakeServers()
        servers.server_class = Expiring
        records = check("```shell\ndragonfly> SET short v\nOK\n"
                        "dragonfly> TTL short\n(integer) 4\n"
                        "dragonfly> GET short\n\"other\"\n```\n", servers)
        self.assertEqual(differences(records), [["same", "volatile", "mismatch"]])
        self.assertIsNone(records[0]["commands"][2]["reply_b"])

    def test_third_run_goes_only_as_far_as_the_blocks_that_need_it(self) -> None:
        page = ("```shell\ndragonfly> SET k v\nOK\n```\n\n"
                "```shell\ndragonfly> TTL k\n(integer) 4\n```\n\n"
                "```shell\ndragonfly> GET k\n\"v\"\n```\n")
        servers = FakeServers()
        records = check(page, servers)
        # Page order: the second block's TTL needs the first block's key.
        self.assertEqual([(r["mode"], [c["difference"] for c in r["commands"]]) for r in records],
                         [("continuous", ["same"]), ("continuous", ["volatile"]),
                          ("continuous", ["same"])])
        waiting = [server for server in servers.booted if any(server.pauses)]
        # One server replays the page up to the TTL block; one runs that block alone.
        self.assertEqual(sorted(len(server.scripts) for server in waiting), [1, 2])
        self.assertFalse(any("GET k" in script for server in waiting for script in server.scripts))

    def test_number_that_the_page_shows_gets_no_third_run(self) -> None:
        servers = FakeServers()
        records = check("```shell\ndragonfly> SET k v\nOK\ndragonfly> TTL k\n(integer) 60\n```\n",
                        servers)
        self.assertEqual(differences(records), [["same", "same"]])
        self.assertEqual(len(servers.booted), 4)
        self.assertFalse(any(pauses for server in servers.booted for pauses in server.pauses))

    def test_waits_in_one_block_are_limited(self) -> None:
        commands = "".join("dragonfly> DBSIZE\n(integer) 7\n" for _ in range(14))
        servers = FakeServers()
        records = check("```shell\n" + commands + "```\n", servers)
        self.assertEqual(differences(records), [["number"] * 14])
        limit = examples_check.MAX_CLOCK_PAUSES
        self.assertEqual(sorted(len(pauses) for server in servers.booted
                                for pauses in server.pauses), [0, 0, 0, 0, limit, limit])
        self.assertLess(limit * examples_check.CLOCK_PAUSE_S + 28 * examples_check.LINE_DELAY_S,
                        docs_sync.BLOCK_TIMEOUT_S / 2)

    def test_push_mode_block_is_not_run(self) -> None:
        servers = FakeServers()
        records = check("```shell\ndragonfly> SUBSCRIBE ch\n1) \"subscribe\"\n```\n\n"
                        "```shell\ndragonfly> PING\nPONG\n```\n", servers)
        self.assertEqual(differences(records), [["not-run"], ["same"]])
        self.assertFalse(examples_check.reportable(records[0]["commands"][0]))
        self.assertFalse(any("SUBSCRIBE" in script for s in servers.booted for script in s.scripts))

    def test_block_that_times_out_is_reported_as_failed(self) -> None:
        records = check("```shell\ndragonfly> PING\nPONG\ndragonfly> BLPOP l 0\n(nil)\n```\n",
                        FakeServers(timeout_on="BLPOP l 0"))
        self.assertEqual(differences(records), [["same", "failed"]])
        self.assertIn("timed out", records[0]["failure"])
        self.assertTrue(examples_check.reportable(records[0]["commands"][1]))

    def test_lost_connection_fails_every_command_of_the_block(self) -> None:
        # Every reply marker came and the page shows no output under GET k,
        # so each reply alone looks right. No reply of the session is trusted.
        records = check("```shell\ndragonfly> SET k v\nOK\ndragonfly> GET k\n```\n",
                        servers_of(DroppingServer))
        self.assertEqual(differences(records), [["failed", "failed"]])
        self.assertEqual(records[0]["failure"],
                         "redis-cli stderr: Error: Server closed the connection")
        self.assertEqual(len(examples_check.new_differences(records, {})), 2)

    def test_redis_cli_that_exits_with_an_error_fails_the_block(self) -> None:
        class Exiting(FakeServer):
            def run_session(self, script: str, line_delay: float = 0.0,
                            pauses: dict[int, float] | None = None) -> docs_sync.SessionRun:
                run = super().run_session(script, line_delay, pauses)
                return docs_sync.SessionRun(run.stdout, run.stderr, 1, False)

        records = check("```shell\ndragonfly> PING\nPONG\n```\n", servers_of(Exiting))
        self.assertEqual(differences(records), [["failed"]])
        self.assertEqual(records[0]["failure"], "redis-cli exited with status 1")

    def test_output_after_the_last_reply_fails_the_last_command(self) -> None:
        class Trailing(FakeServer):
            def run_session(self, script: str, line_delay: float = 0.0,
                            pauses: dict[int, float] | None = None) -> docs_sync.SessionRun:
                run = super().run_session(script, line_delay, pauses)
                return docs_sync.SessionRun(run.stdout + "stray line\n", run.stderr,
                                            run.returncode, run.timed_out)

        records = check("```shell\ndragonfly> SET k v\nOK\ndragonfly> GET k\n\"v\"\n```\n",
                        servers_of(Trailing))
        self.assertEqual(differences(records), [["same", "failed"]])
        self.assertIn("unexpected output after the last reply marker", records[0]["failure"])
        self.assertTrue(examples_check.reportable(records[0]["commands"][1]))

    def test_docker_timeout_fails_the_rest_of_the_page_order_run(self) -> None:
        servers = FakeServers(docker_timeout_on="GET stuck")
        records = check("```shell\ndragonfly> GET stuck\n(nil)\n```\n\n"
                        "```shell\ndragonfly> PING\nPONG\n```\n", servers)
        self.assertEqual(differences(records), [["failed"], ["same"]])
        self.assertEqual(records[1]["mode"], "fresh")
        self.assertEqual(records[1]["other_mode_difference"], "failed")

    def test_page_without_examples_boots_nothing(self) -> None:
        servers = FakeServers()
        self.assertEqual(check("# T\n\n```shell\n$ redis-cli PING\nPONG\n```\n", servers), [])
        self.assertEqual(servers.booted, [])


def record(page: str, *commands: tuple[str, str, str | None]) -> dict:
    return {"page": page, "line": 1, "mode": "fresh", "failure": None, "commands": [
        {"command": command, "line": 2 + n, "difference": difference, "fingerprint": fingerprint,
         "page": ["shown"], "reply": ["replied"], "reply_b": None}
        for n, (command, difference, fingerprint) in enumerate(commands)]}


class KnownDifferencesTests(unittest.TestCase):
    KNOWN = {
        "docs/a.md": [
            {"command": "WAIT 1 0", "difference": "number", "reply": "aaaa", "why": "needs a replica"},
            {"command": "CLIENT ID", "difference": "mismatch", "reply": None},
        ],
        "docs/gone.md": [{"command": "GET k", "difference": "nodata", "reply": "bbbb"}],
    }

    def test_known_difference_is_matched_by_command_class_and_reply_layout(self) -> None:
        records = [record("docs/a.md", ("WAIT 1 0", "number", "aaaa"), ("PING", "same", "x"),
                          ("CLIENT ID", "mismatch", "zzzz"), ("SMEMBERS s", "order", "x"))]
        self.assertEqual(examples_check.new_differences(records, self.KNOWN), [])

    def test_new_class_or_new_reply_layout_is_reported_again(self) -> None:
        # The class of a reply that changes from run to run is not stable:
        # another class of the same kind is the same difference.
        records = [record("docs/a.md", ("WAIT 1 0", "mismatch", "aaaa"),
                          ("CLIENT ID", "volatile-shape", None))]
        self.assertEqual(examples_check.new_differences(records, self.KNOWN), [])
        self.assertEqual(examples_check.unused_known(self.KNOWN, records, {"docs/a.md"}), [])
        for command in [("WAIT 1 0", "error", "aaaa"), ("WAIT 1 0", "number", "cccc"),
                        ("WAIT 1 0", "failed", None), ("GET other", "number", "aaaa")]:
            with self.subTest(command=command):
                records = [record("docs/a.md", command)]
                self.assertEqual(len(examples_check.new_differences(records, self.KNOWN)), 1)
        # The same command on another page is not known.
        self.assertEqual(len(examples_check.new_differences(
            [record("docs/b.md", ("WAIT 1 0", "number", "aaaa"))], self.KNOWN)), 1)

    def test_reply_that_changes_from_run_to_run_matches_any_layout(self) -> None:
        records = [record("docs/a.md", ("WAIT 1 0", "number", None))]
        self.assertEqual(examples_check.new_differences(records, self.KNOWN), [])

    def test_known_differences_that_no_longer_occur_are_listed(self) -> None:
        records = [record("docs/a.md", ("WAIT 1 0", "number", "aaaa"), ("CLIENT ID", "volatile", None))]
        unused = examples_check.unused_known(self.KNOWN, records, {"docs/a.md"})
        self.assertEqual([(page, e["command"]) for page, e in unused], [("docs/a.md", "CLIENT ID")])
        # A page that was not checked is not judged.
        unused = examples_check.unused_known(self.KNOWN, records, {"docs/a.md", "docs/gone.md"})
        self.assertEqual([page for page, _e in unused], ["docs/a.md", "docs/gone.md"])

    def test_update_replaces_the_checked_pages_and_keeps_why(self) -> None:
        records = [record("docs/a.md", ("WAIT 1 0", "number", "dddd"), ("PING", "format", "x")),
                   record("docs/c.md", ("GET k", "mismatch", "eeee"), ("GET k", "mismatch", "eeee"))]
        updated = examples_check.updated_known(self.KNOWN, records, {"docs/a.md", "docs/c.md"})
        self.assertEqual(updated, {
            "docs/a.md": [{"command": "WAIT 1 0", "difference": "number", "reply": "dddd",
                           "why": "needs a replica"}],
            "docs/c.md": [{"command": "GET k", "difference": "mismatch", "reply": "eeee"}],
            "docs/gone.md": self.KNOWN["docs/gone.md"],
        })
        # A checked page without differences leaves the file.
        self.assertNotIn("docs/gone.md", examples_check.updated_known(
            self.KNOWN, [], {"docs/gone.md"}))

    def test_known_file_round_trip(self) -> None:
        text = examples_check.dump_known("v2.2.0", self.KNOWN)
        parsed = json.loads(text)
        self.assertEqual(parsed["pages"], self.KNOWN)
        self.assertEqual(parsed["tag"], "v2.2.0")
        # One entry per line, so a diff of the file shows what was accepted.
        self.assertIn('      {"command": "GET k", "difference": "nodata", "reply": "bbbb"}\n', text)
        self.assertEqual(json.loads(examples_check.dump_known("v1", {}))["pages"], {})

    def test_fingerprint_ignores_digits(self) -> None:
        fingerprint = examples_check.reply_fingerprint
        self.assertEqual(fingerprint(["(integer) 10"], None), fingerprint(["(integer) 9"], None))
        self.assertNotEqual(fingerprint(["OK"], None), fingerprint(["(nil)"], None))
        # An id that is another one in every run: the layout is the same, and it
        # is the layout of a run in which both replies happen to be equal.
        sample = fingerprint(['"1796853367240-0"'], ['"1796853369911-0"'])
        self.assertIsNotNone(sample)
        self.assertEqual(sample, fingerprint(['"1796853300000-1"'], None))
        # One more entry is another layout.
        self.assertNotEqual(
            fingerprint(['1) "1796853367240-0"'], ['1) "1796853369911-0"']),
            fingerprint(['1) "1796853367240-0"', '2) "1796853367241-0"'],
                        ['1) "1796853369911-0"', '2) "1796853369912-0"']))

    def test_fingerprint_of_info_is_the_names_of_its_fields(self) -> None:
        fingerprint = examples_check.reply_fingerprint
        run_a = ["# Server", "run_id:8046a582d33e41c6", "used_memory_human:4.85MiB", "",
                 "# Keyspace", "db0:keys=1,expires=0,avg_ttl=0"]
        run_b = ["# Server", "run_id:c1cc0bdaf3ee532c", "used_memory_human:980KiB", "",
                 "# Keyspace", "db0:keys=1,expires=0,avg_ttl=0"]
        info = fingerprint(run_a, run_b)
        self.assertIsNotNone(info)
        self.assertEqual(info, fingerprint(run_b, run_a))
        # A field the server did not print before is another layout.
        self.assertNotEqual(info, fingerprint(run_a[:2] + ["tracking_total_keys:0"] + run_a[2:],
                                              run_b[:2] + ["tracking_total_keys:0"] + run_b[2:]))
        # A value is not part of the layout, a section header is.
        self.assertEqual(fingerprint(["role:master"], None), fingerprint(["role:replica"], None))
        self.assertNotEqual(info, fingerprint(["# Clients"] + run_a[1:], ["# Clients"] + run_b[1:]))
        # Only a line that starts with a name and a colon is such a field.
        self.assertNotEqual(fingerprint(['1) "name:one"'], None),
                            fingerprint(['1) "name:two"'], None))

    def test_fingerprint_is_none_when_the_layout_changes_from_run_to_run(self) -> None:
        fingerprint = examples_check.reply_fingerprint
        self.assertIsNone(fingerprint(['"gjPcyoMtkb"'], ['"TrWmzuLqsa"']))
        self.assertIsNone(fingerprint(['1) "a"', '2) "b"'], ['1) "a"']))


class AlsoUpdateTests(unittest.TestCase):
    def test_one_line_per_page_with_what_the_server_replies(self) -> None:
        records = [record("docs/b.md", ("GET k", "mismatch", "x")),
                   record("docs/a.md", ("WAIT 1 0", "number", "x"), ("TTL k", "number", "x"))]
        new = examples_check.new_differences(records, {})
        lines = examples_check.also_update_lines(new, "v2.2.0")
        self.assertEqual([line.split("\t")[0] for line in lines], ["docs/a.md", "docs/b.md"])
        self.assertIn("2 command(s)", lines[0])
        self.assertIn("`GET k` (line 2): the page shows shown; Dragonfly v2.2.0 replies replied",
                      lines[1])
        self.assertTrue(all("\n" not in line for line in lines))
        # docs_sync.py --also-update reads the lines back as page and reason.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pages.txt"
            path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
            pages = docs_sync.parse_also_update(path)
        self.assertEqual([page for page, _reason in pages], ["docs/a.md", "docs/b.md"])
        self.assertTrue(pages[1][1].startswith("examples_check.py: example output differs"))


class MainTests(unittest.TestCase):
    def run_main(self, root: Path, *args: str,
                 servers: FakeServers | None = None) -> tuple[int, str]:
        out = io.StringIO()
        with patch.object(examples_check, "REPO_ROOT", root), \
                patch.object(examples_check, "DOCS_DIR", root / "docs"), \
                patch.object(examples_check, "REPORTS_DIR", root / "reports"), \
                patch.object(examples_check, "RUN_GAP_S", 0), \
                patch.object(examples_check, "Servers",
                             lambda tag, flags: servers or FakeServers()), \
                patch.object(examples_check.dfly_refs, "image_version",
                             lambda ref: ("dragonfly v2.2.0", None)), \
                redirect_stdout(out), redirect_stderr(out):
            code = examples_check.main(["--tag", "v2.2.0", "--skip-pull",
                                        "--known", str(root / "known.json"), *args])
        return code, out.getvalue()

    def test_new_difference_then_known_then_fixed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "docs" / "_hidden").mkdir(parents=True)
            good = "```shell\ndragonfly> SET k v\nOK\n```\n"
            wrong = "```shell\ndragonfly> SET k v\nOK\ndragonfly> GET k\n\"other\"\n```\n"
            (root / "docs" / "good.md").write_text(good, encoding="utf-8")
            (root / "docs" / "wrong.md").write_text(wrong, encoding="utf-8")
            (root / "docs" / "plain.md").write_text("# No examples\n", encoding="utf-8")
            (root / "docs" / "_hidden" / "draft.md").write_text(wrong, encoding="utf-8")

            code, out = self.run_main(root, "--also-update-out", str(root / "pages.txt"))
            self.assertEqual(code, 1)
            self.assertIn("pages with `dragonfly>` examples: 2", out)
            self.assertIn("docs/wrong.md:4  [mismatch, block run after the page's earlier blocks]",
                          out)
            self.assertIn("new differences: 1", out)
            self.assertNotIn("draft.md", out)
            self.assertTrue((root / "pages.txt").read_text().startswith("docs/wrong.md\t"))
            reports = list((root / "reports").glob("check_v2.2.0_*.json"))
            self.assertEqual(len(reports), 1)
            saved = json.loads(reports[0].read_text())
            self.assertEqual({r["page"] for r in saved["records"]}, {"docs/good.md", "docs/wrong.md"})

            # Accepting the difference makes the next run pass.
            code, out = self.run_main(root, "--update-known")
            self.assertEqual(code, 0)
            self.assertIn("Known differences written: 1 on 1 page(s)", out)
            code, out = self.run_main(root)
            self.assertEqual(code, 0)
            self.assertIn("known differences: 1; new differences: 0", out)

            # The page is fixed: the known difference is listed as gone.
            (root / "docs" / "wrong.md").write_text(wrong.replace("other", "v"), encoding="utf-8")
            code, out = self.run_main(root)
            self.assertEqual(code, 0)
            self.assertIn("Known differences that no longer occur: 1", out)
            code, out = self.run_main(root, "--update-known")
            self.assertEqual(json.loads((root / "known.json").read_text())["pages"], {})

    def test_paths_and_filter_limit_the_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "docs" / "strings").mkdir(parents=True)
            (root / "docs" / "lists").mkdir(parents=True)
            page = "```shell\ndragonfly> PING\nPONG\n```\n"
            (root / "docs" / "strings" / "get.md").write_text(page, encoding="utf-8")
            (root / "docs" / "lists" / "lpop.md").write_text(page, encoding="utf-8")
            code, out = self.run_main(root, str(root / "docs" / "strings"))
            self.assertEqual(code, 0)
            self.assertIn("pages with `dragonfly>` examples: 1", out)
            code, out = self.run_main(root, "--filter", "lists/*")
            self.assertIn("docs/lists/lpop.md", out)
            self.assertNotIn("docs/strings/get.md", out)
            code, out = self.run_main(root, "docs/nosuch.md")
            self.assertEqual(code, 2)
            self.assertIn("no such page or directory", out)

    def test_page_that_cannot_be_checked_fails_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "docs").mkdir()
            (root / "docs" / "a.md").write_text("```shell\ndragonfly> NOSUCH\n```\n", encoding="utf-8")
            code, out = self.run_main(root)
            self.assertEqual(code, 2)
            self.assertIn("Pages that could not be checked: 1", out)

    def test_block_whose_session_failed_is_a_new_difference(self) -> None:
        # Each reply of the block looks right, so without the failure of the
        # session the run would end with "new differences: 0" and exit code 0.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "docs").mkdir()
            (root / "docs" / "a.md").write_text(
                "```shell\ndragonfly> SET k v\nOK\ndragonfly> GET k\n```\n", encoding="utf-8")
            code, out = self.run_main(root, servers=servers_of(DroppingServer))
            self.assertEqual(code, 1)
            self.assertIn("new differences: 2", out)
            self.assertIn("docs/a.md:4  [failed, block run after the page's earlier blocks]", out)
            self.assertIn("block:  redis-cli stderr: Error: Server closed the connection", out)


if __name__ == "__main__":
    unittest.main()
