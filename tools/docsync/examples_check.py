#!/usr/bin/env python3
"""examples_check.py — compare every `dragonfly>` example of the documentation
with a live Dragonfly server and report the examples whose output differs in
substance. No LLM is involved and nothing under docs/ is written.

docs_sync.py only looks at the pages of its plan, and there only at the blocks
the LLM changed. This check covers every example of every page, however old.

How a page is run. Each fenced block that has `dragonfly> ` lines is one
redis-cli session (the session planner of docs_sync.py). The page runs four
times:

    continuous  all blocks in page order on one server    } each twice, on
    fresh       every block on a server of its own        } independent servers

A block is judged in the way (continuous or fresh) that reproduces it better:
some pages tell one story across their blocks, others restart in every block.
The second run starts more than a second after the first one ended and feeds
its commands with a pause between them. A reply that differs between the two
runs changes from run to run (ids, the clock, time that passed), so only its
layout is compared with the page. So is a random pick (SPOP, SRANDMEMBER, ...)
and every reply after it in the same session. A number that both runs agree on
and the page does not show gets a third run, which waits more than a second
before that command: a time to live in whole seconds is another number after
the wait, a count is the same.

A block whose session did not end as planned is never counted as checked.
After a timeout the commands from the one that did not return are `failed`.
When redis-cli wrote to stderr or exited with an error, every command of the
block is: it may have dropped a reply and gone on in a new connection, so no
reply of the session can be trusted. When output came after the last reply,
the last command is.

What is reported. dfly_examples.compare() gives every command a class. The
cosmetic ones (another order of a set, quotes, comments, sample ids, ...) are
never reported. The others are, unless tools/docsync/examples_known.json lists
them: differences that were reviewed and left as they are, because the example
needs a replica, a cluster, another client, a pause or data the page does not
create. A known difference is reported again when it turns into another kind
(an output that differs, an error, a block that does not complete) or when
the server's reply changes its layout.

    python3 tools/docsync/examples_check.py --tag v2.2.0
    python3 tools/docsync/examples_check.py --tag v2.2.0 --skip-pull docs/command-reference/strings
    python3 tools/docsync/examples_check.py --tag v2.2.0 --also-update-out pages.txt
    python3 tools/docsync/examples_check.py --tag v2.2.0 --update-known

Exit status: 0 when there is nothing new, 1 when new differences were found,
2 when the check itself failed.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import itertools
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import dfly_examples, dfly_refs, docs_sync
except ImportError:  # Direct execution: python tools/docsync/examples_check.py
    import dfly_examples
    import dfly_refs
    import docs_sync

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = REPO_ROOT / "docs"
REPORTS_DIR = REPO_ROOT / "tools" / "generated" / "examples"
KNOWN_PATH = Path(__file__).resolve().parent / "examples_known.json"
MODES = ("continuous", "fresh")
# The second run of a page starts this long after the first one ended, so that
# a reply holding the clock time in seconds differs between the two runs.
RUN_GAP_S = 1.1
# The second run feeds its lines this far apart, so that a reply holding the
# milliseconds that passed since an earlier command (PTTL, an idle time)
# differs between the two runs.
LINE_DELAY_S = 0.02
# A reply in whole seconds (TTL, FIELDTTL) is the same in two runs that are
# milliseconds apart. A number that both runs agree on and the page does not
# show gets a third run, which waits this long before the command: a number
# that depends on the clock is another one after the wait, a number that does
# not (DBSIZE) stays. The third run counts for these commands only, because
# its waits change what the later commands of the block reply.
CLOCK_PAUSE_S = 1.1
# At most this many waits in one block: its session has BLOCK_TIMEOUT_S in all.
MAX_CLOCK_PAUSES = 10
# A known difference is identified by its kind, not its class: the class of a
# reply that changes from run to run depends on whether the two runs happened
# to agree (mismatch or volatile-shape).
KIND = {"number": "differs", "volatile-shape": "differs", "nodata": "differs",
        "mismatch": "differs", "bare-error": "error", "error-text": "error", "error": "error",
        "failed": "failed"}
KNOWN_ABOUT = (
    "Examples whose output differs from a live server, reviewed and left as they are: they "
    "need a replica, a cluster, another client, a pause or data the page does not create, or "
    "they show a placeholder. examples_check.py reports only differences that are not listed "
    "here. `difference` is the class the check gave it. `reply` identifies the layout of the "
    "server's reply (digits masked, values of INFO fields left out); null when the layout "
    "itself changes from run to run. Rewrite this file with --update-known after a review."
)
# A `name:value` line of INFO: the name is part of the reply's layout, the value is not.
INFO_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*):")


# --- Pages ---------------------------------------------------------------------

def page_blocks(text: str) -> list[dict]:
    """The fenced blocks of a page that have `dragonfly> ` lines: {line, info,
    indented, commands, lines, outputs, push}. `line` is the line of the
    opening fence, `lines` the line of each command. A trailing ` # comment`
    is not part of a command."""
    blocks: list[dict] = []
    for block in dfly_examples.fenced_blocks(text):
        _preamble, examples = dfly_examples.block_examples(block.body)
        if not examples:
            continue
        commands = [dfly_examples.command_without_comment(e.command) for e in examples]
        blocks.append({
            "line": block.line, "info": block.info, "indented": bool(block.indent),
            "commands": commands, "lines": [block.line + 1 + e.index for e in examples],
            "outputs": [list(e.output) for e in examples],
            "push": any(docs_sync.command_name(c) in docs_sync.PUSH_MODE_COMMANDS
                        for c in commands),
        })
    return blocks


def pages_to_check(paths: list[str], filter_glob: str = "") -> list[Path]:
    found: list[Path] = []
    for raw in paths or [str(DOCS_DIR)]:
        path = Path(raw)
        if not path.is_absolute():
            path = (Path.cwd() / path) if (Path.cwd() / path).exists() else REPO_ROOT / path
        if path.is_dir():
            found += sorted(path.rglob("*.md"))
        elif path.exists():
            found.append(path)
        else:
            raise RuntimeError(f"{raw}: no such page or directory")
    pages = []
    for path in found:
        rel = rel_path(path)
        if rel.startswith("docs/") and not docs_sync.is_published(rel):
            continue
        if filter_glob and not docs_sync.matches_filter(rel, filter_glob):
            continue
        if path not in pages:
            pages.append(path)
    return pages


def rel_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


# --- Servers -------------------------------------------------------------------

class Servers:
    """Boots Dragonfly containers of one tag and removes them, also on exit."""

    def __init__(self, tag: str, flags: list[str]) -> None:
        self.tag = tag
        self.flags = flags
        self._seq = itertools.count()
        self._lock = threading.Lock()
        self._live: set[str] = set()
        atexit.register(self.remove_all)

    def boot(self) -> docs_sync.DockerSession:
        with self._lock:
            name = f"dfly-examples-{os.getpid()}-{next(self._seq)}"
            self._live.add(name)
        return docs_sync.boot_docker(self.tag, name=name, flags=self.flags)

    def remove(self, name: str) -> None:
        docs_sync.remove_container(name)
        with self._lock:
            self._live.discard(name)

    def remove_all(self) -> None:
        with self._lock:
            names = sorted(self._live)
        for name in names:
            self.remove(name)


def run_block(session, commands: list[str], line_delay: float = 0.0,
              pause_before: frozenset[int] = frozenset()) -> tuple[list[str], str | None]:
    """(replies per command, failure or None) of one redis-cli session. No
    FLUSHALL: the server is new, or the page goes on from its earlier blocks.
    `pause_before` holds the indexes of the commands to wait CLOCK_PAUSE_S before.

    The replies before a command that did not return are kept. None is kept
    when redis-cli wrote to stderr or exited with an error of its own, as in
    docs_sync.run_example_block: it lost the connection, dropped a reply and
    went on in a new connection without the state of the block, so every
    reply marker may have come and still no reply can be trusted."""
    plan = docs_sync.plan_session(commands, flush=False)
    pauses: dict[int, float] = {}
    line = 0
    for index, step in enumerate(plan.steps):
        if index in pause_before:
            pauses[line] = CLOCK_PAUSE_S
        line += 1 if step.marker is None else 2  # the command, then its reply marker
    run = session.run_session(plan.script(), line_delay=line_delay, pauses=pauses or None)
    split = docs_sync.split_session_output(run.stdout, plan)
    failure = split.failure
    if run.timed_out:
        failure = (f"timed out after {docs_sync.BLOCK_TIMEOUT_S} s"
                   + (f" ({failure})" if failure else ""))
    stderr = run.stderr.strip()
    untrusted = None
    if stderr:
        untrusted = "redis-cli stderr: " + " | ".join(stderr.splitlines()[:2])
    elif run.returncode != 0 and not run.timed_out:
        untrusted = f"redis-cli exited with status {run.returncode}"
    if untrusted:
        return [], f"{failure}; {untrusted}" if failure else untrusted
    return split.outputs, failure


def unconfirmed_numbers(block: dict, replies: list[str], replies_b: list[str]) -> frozenset[int]:
    """Indexes of the block's commands whose reply is the same in both runs
    and differs from the page in a number only (the first MAX_CLOCK_PAUSES)."""
    found = [k for k, reply in enumerate(replies[:len(block["commands"])])
             if k < len(replies_b) and reply == replies_b[k]
             and dfly_examples.compare(block["outputs"][k],
                                       dfly_examples.clean(reply.split("\n")),
                                       block["commands"][k]) == "number"]
    return frozenset(found[:MAX_CLOCK_PAUSES])


def run_page(servers, blocks: list[dict]) -> dict:
    """{(mode, run, block index): (replies, failure)} for the blocks that can
    run. Runs "A" and "B" use servers of their own; B starts RUN_GAP_S after A
    ended and feeds its lines LINE_DELAY_S apart. Run "C" exists for the
    blocks with unconfirmed_numbers(): it waits CLOCK_PAUSE_S before each of
    those commands."""
    runs: dict = {}

    def continuous(name: str, waits: dict[int, frozenset[int]] | None = None) -> None:
        last = len(blocks) - 1 if waits is None else max(waits)
        session = servers.boot()
        stuck = None  # after a docker timeout the server is not used again
        try:
            for index, block in enumerate(blocks[:last + 1]):
                if block["push"]:
                    continue
                if stuck is None:
                    try:
                        runs[("continuous", name, index)] = run_block(
                            session, block["commands"], 0.0 if name == "A" else LINE_DELAY_S,
                            (waits or {}).get(index, frozenset()))
                        continue
                    except docs_sync.DockerTimeout as e:
                        stuck = f"docker timeout: {e}"
                runs[("continuous", name, index)] = ([], stuck)
        finally:
            servers.remove(session.container)

    def fresh(name: str, waits: dict[int, frozenset[int]] | None = None) -> None:
        for index, block in enumerate(blocks):
            if block["push"] or (waits is not None and index not in waits):
                continue
            session = servers.boot()
            try:
                runs[("fresh", name, index)] = run_block(
                    session, block["commands"], 0.0 if name == "A" else LINE_DELAY_S,
                    (waits or {}).get(index, frozenset()))
            except docs_sync.DockerTimeout as e:
                runs[("fresh", name, index)] = ([], f"docker timeout: {e}")
            finally:
                servers.remove(session.container)

    def all_runs(mode, label: str) -> None:
        mode("A")
        time.sleep(RUN_GAP_S)
        mode("B")
        waits = {}
        for index, block in enumerate(blocks):
            if not block["push"]:
                found = unconfirmed_numbers(block, runs[(label, "A", index)][0],
                                            runs[(label, "B", index)][0])
                if found:
                    waits[index] = found
        if waits:
            mode("C", waits)

    with ThreadPoolExecutor(2) as pool:
        for future in [pool.submit(all_runs, continuous, "continuous"),
                       pool.submit(all_runs, fresh, "fresh")]:
            future.result()
    return runs


# --- Judging -------------------------------------------------------------------

def reply_layout(reply: list[str]) -> list[str]:
    """The reply without what changes from run to run in most replies: digits
    are masked (ids, times, sizes) and INFO's `name:value` lines keep the name."""
    return [m.group(1) + ":" if (m := INFO_LINE_RE.match(line)) else re.sub(r"\d+", "N", line)
            for line in reply]


def reply_fingerprint(reply: list[str], reply_b: list[str] | None) -> str | None:
    """Identifies the layout of a reply (reply_layout). None when the layout
    itself changes from run to run (`reply_b` is the other run when it differs)."""
    layout = reply_layout(reply)
    if reply_b is not None and reply_layout(reply_b) != layout:
        return None
    return hashlib.sha1("\n".join(layout).encode("utf-8")).hexdigest()[:10]


def judge_block(block: dict, runs: dict, index: int, random_before: bool = False) -> dict:
    """The record of one block: the difference class of each command, in the
    way (continuous or fresh) that leaves fewer commands to report; in page
    order when both leave as many. `random_before` says that an earlier block
    of the page has a random pick. A way in which a session failed
    (run_block) has at least one `failed` command, so a block that was not
    verified is never taken for one without differences."""
    count = len(block["commands"])
    per_mode: dict = {}
    # A random pick, and what follows it in the session: in page order the
    # session is the page so far, on a new server it is the block.
    picks = [dfly_examples.random_reply(c) for c in block["commands"]]
    random_after = {"continuous": [random_before or any(picks[:k + 1]) for k in range(count)],
                    "fresh": [any(picks[:k + 1]) for k in range(count)]}
    for mode in MODES:
        if block["push"]:
            per_mode[mode] = ([{"difference": "not-run", "reply": [], "reply_b": None}
                               for _ in range(count)], None)
            continue
        (a_out, a_fail), (b_out, b_fail) = runs[(mode, "A", index)], runs[(mode, "B", index)]
        # The run that waited before the numbers A and B agree on, if there are any.
        c_out = runs.get((mode, "C", index), ([], None))[0]
        waited = unconfirmed_numbers(block, a_out, b_out)
        commands = []
        for k in range(count):
            if k >= len(a_out) or k >= len(b_out):
                commands.append({"difference": "failed", "reply": [], "reply_b": None})
                continue
            a = dfly_examples.clean(a_out[k].split("\n"))
            b = dfly_examples.clean((c_out[k] if k in waited and k < len(c_out)
                                     else b_out[k]).split("\n"))
            commands.append({
                "difference": dfly_examples.compare(block["outputs"][k], a,
                                                    block["commands"][k], b,
                                                    random_after[mode][k]),
                "reply": a, "reply_b": b if b != a else None})
        failure = a_fail or b_fail
        if failure and not any(c["difference"] == "failed" for c in commands):
            # Every command has a reply in both runs, yet a session did not end
            # as planned (output after the last reply marker, a timeout after
            # it). The block is not verified: its last reply is the one in doubt.
            commands[-1] = {"difference": "failed", "reply": [], "reply_b": None}
        per_mode[mode] = (commands, failure)

    def worst(mode: str) -> int:
        return max((dfly_examples.RANK[c["difference"]] for c in per_mode[mode][0]), default=0)

    mode = min(MODES, key=lambda m: (sum(reportable(c) for c in per_mode[m][0]),
                                     m != "continuous"))
    other = MODES[1 - MODES.index(mode)]
    commands, failure = per_mode[mode]
    return {
        "line": block["line"], "info": block["info"], "indented": block["indented"],
        "mode": mode, "failure": failure,
        "difference": dfly_examples.SEVERITY[worst(mode)],
        "other_mode_difference": dfly_examples.SEVERITY[worst(other)],
        "commands": [{
            "command": block["commands"][k], "line": block["lines"][k],
            "page": dfly_examples.clean(block["outputs"][k]),
            "reply": c["reply"], "reply_b": c["reply_b"], "difference": c["difference"],
            "fingerprint": (reply_fingerprint(c["reply"], c["reply_b"])
                            if c["difference"] not in ("failed", "not-run") else None),
        } for k, c in enumerate(commands)],
    }


def check_page(servers, path: Path) -> list[dict]:
    blocks = page_blocks(path.read_text(encoding="utf-8"))
    if not blocks:
        return []
    runs = run_page(servers, blocks)
    rel = rel_path(path)
    records = []
    random_before = False
    for index, block in enumerate(blocks):
        records.append({"page": rel, **judge_block(block, runs, index, random_before)})
        random_before = random_before or (not block["push"] and any(
            dfly_examples.random_reply(command) for command in block["commands"]))
    return records


# --- Known differences ----------------------------------------------------------

def reportable(command: dict) -> bool:
    return (command["difference"] not in dfly_examples.COSMETIC
            and command["difference"] != "not-run")


def load_known(path: Path) -> dict[str, list[dict]]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("pages", {})


def is_known(known: dict[str, list[dict]], page: str, command: dict) -> bool:
    for entry in known.get(page, []):
        if (entry["command"] == command["command"]
                and KIND.get(entry["difference"]) == KIND[command["difference"]]
                and (entry.get("reply") is None or command["fingerprint"] is None
                     or entry["reply"] == command["fingerprint"])):
            return True
    return False


def unused_known(known: dict[str, list[dict]], records: list[dict],
                 checked: set[str]) -> list[tuple[str, dict]]:
    """Known entries of checked pages that no command of this run matches."""
    seen = {(r["page"], c["command"], KIND[c["difference"]])
            for r in records for c in r["commands"] if reportable(c)}
    return [(page, entry) for page in sorted(checked) for entry in known.get(page, [])
            if (page, entry["command"], KIND.get(entry["difference"])) not in seen]


def updated_known(known: dict[str, list[dict]], records: list[dict],
                  checked: set[str]) -> dict[str, list[dict]]:
    """`known` with the entries of the checked pages replaced by what this run
    found. A `why` that someone wrote for an entry is kept."""
    out = {page: entries for page, entries in known.items() if page not in checked}
    for record in records:
        for command in record["commands"]:
            if not reportable(command):
                continue
            entry = {"command": command["command"], "difference": command["difference"],
                     "reply": command["fingerprint"]}
            for old in known.get(record["page"], []):
                if (old["command"] == entry["command"] and old.get("why")
                        and KIND.get(old["difference"]) == KIND[entry["difference"]]):
                    entry["why"] = old["why"]
                    break
            entries = out.setdefault(record["page"], [])
            if entry not in entries:
                entries.append(entry)
    return {page: out[page] for page in sorted(out) if out[page]}


def dump_known(tag: str, pages: dict[str, list[dict]]) -> str:
    """The known-differences file: one entry per line, so that a diff of the
    file shows which examples were accepted."""
    lines = ["{", f'  "about": {json.dumps(KNOWN_ABOUT)},', f'  "tag": {json.dumps(tag)},',
             '  "pages": {']
    page_chunks = []
    for page, entries in pages.items():
        rows = ",\n".join("      " + json.dumps(entry, ensure_ascii=False) for entry in entries)
        page_chunks.append(f"    {json.dumps(page)}: [\n{rows}\n    ]")
    lines.append(",\n".join(page_chunks))
    lines += ["  }", "}"]
    return "\n".join(lines) + "\n"


# --- Report --------------------------------------------------------------------

def short(lines: list[str], limit: int = 6, width: int = 160) -> list[str]:
    out = [line[:width] + ("…" if len(line) > width else "") for line in lines[:limit]]
    if len(lines) > limit:
        out.append(f"... ({len(lines) - limit} more line(s))")
    return out or ["(no output)"]


def new_differences(records: list[dict], known: dict[str, list[dict]]) -> list[tuple[dict, dict]]:
    return [(record, command) for record in records for command in record["commands"]
            if reportable(command) and not is_known(known, record["page"], command)]


def print_report(records: list[dict], new: list[tuple[dict, dict]], unused: list,
                 failures: list[tuple[str, str]]) -> None:
    commands = [c for r in records for c in r["commands"]]
    by_class: dict[str, int] = {}
    for command in commands:
        by_class[command["difference"]] = by_class.get(command["difference"], 0) + 1
    print(f"\nChecked {len({r['page'] for r in records})} page(s), {len(records)} block(s), "
          f"{len(commands)} command(s).")
    print("  " + ", ".join(f"{name} {by_class[name]}" for name in dfly_examples.SEVERITY
                           if name in by_class))
    differing = [c for c in commands if reportable(c)]
    print(f"  cosmetic or equal: {len(commands) - len(differing) - by_class.get('not-run', 0)}; "
          f"not run (SUBSCRIBE, MONITOR): {by_class.get('not-run', 0)}; "
          f"known differences: {len(differing) - len(new)}; new differences: {len(new)}")
    if new:
        blocks = {(r["page"], r["line"]) for r, _c in new}
        print(f"\nNew differences: {len(new)} command(s) in {len(blocks)} block(s) on "
              f"{len({page for page, _l in blocks})} page(s). Fix the page, or accept them "
              "with --update-known when the example cannot run on its own:")
        for record, command in new:
            how = ("after the page's earlier blocks" if record["mode"] == "continuous"
                   else "on a new server")
            print(f"\n{record['page']}:{command['line']}  [{command['difference']}, block run "
                  f"{how}]\n    dragonfly> {command['command']}")
            for label, lines in (("page", command["page"]), ("server", command["reply"])):
                for n, line in enumerate(short(lines)):
                    print(f"    {label + ':' if not n else '':8}{line}")
            if record["failure"]:
                print(f"    block:  {record['failure']}")
    if unused:
        print(f"\nKnown differences that no longer occur: {len(unused)} "
              "(--update-known drops them):")
        for page, entry in unused:
            print(f"  {page}  [{entry['difference']}]  {entry['command']}")
    if failures:
        print(f"\nPages that could not be checked: {len(failures)}")
        for page, error in failures:
            print(f"  {page}: {error}")


def also_update_lines(new: list[tuple[dict, dict]], tag: str) -> list[str]:
    """`path<TAB>reason` lines for docs_sync.py --also-update: one per page
    with new differences, the reason naming what the server replies."""
    by_page: dict[str, list[str]] = {}
    for record, command in new:
        page = " / ".join(command["page"][:3]) or "no output"
        reply = " / ".join(command["reply"][:3]) or "no reply"
        by_page.setdefault(record["page"], []).append(
            f"`{command['command']}` (line {command['line']}): the page shows {page[:200]}; "
            f"Dragonfly {tag} replies {reply[:200]}")
    return [f"{page}\texamples_check.py: example output differs from the server "
            f"({len(items)} command(s)). " + "; ".join(items[:5])
            + (f"; and {len(items) - 5} more" if len(items) > 5 else "")
            for page, items in sorted(by_page.items())]


# --- Main ----------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tag", required=True, help="Dragonfly image tag to check against.")
    ap.add_argument("--skip-pull", action="store_true",
                    help="Skip docker pull for the Dragonfly image.")
    ap.add_argument("--jobs", type=int, default=12,
                    help="Pages checked at once (each runs 2 containers). Default 12.")
    ap.add_argument("--filter", default="",
                    help="Glob to limit the pages (docs/command-reference/strings/*).")
    ap.add_argument("--flag", action="append", default=[], metavar="--FLAG",
                    help="A Dragonfly flag for every server, e.g. --flag=--cluster_mode=emulated.")
    ap.add_argument("--known", type=Path, default=KNOWN_PATH,
                    help="File of reviewed differences. Default: tools/docsync/examples_known.json.")
    ap.add_argument("--update-known", action="store_true",
                    help="Rewrite the known-differences file for the checked pages with what "
                         "this run found. Do it after reviewing the new differences.")
    ap.add_argument("--also-update-out", type=Path,
                    help="Write the pages with new differences, with the reason, as a file "
                         "for docs_sync.py --also-update.")
    ap.add_argument("paths", nargs="*", help="Pages or directories. Default: docs/.")
    args = ap.parse_args(argv)

    image_ref = f"{docs_sync.DRAGONFLY_IMAGE}:{args.tag}"
    try:
        pages = pages_to_check(args.paths, args.filter)
        if not args.skip_pull:
            dfly_refs.docker_pull(image_ref)
        version, _commit = dfly_refs.image_version(image_ref)
    except (RuntimeError, OSError) as e:
        print(f"ERROR: {docs_sync.error_detail(e)}", file=sys.stderr)
        return 2
    pages = [p for p in pages if dfly_examples.PROMPT in p.read_text(encoding="utf-8")]
    print(f"image: {version}")
    print(f"pages with `dragonfly>` examples: {len(pages)}")

    servers = Servers(args.tag, args.flag)
    records: list[dict] = []
    failures: list[tuple[str, str]] = []

    def safe(path: Path):
        try:
            return path, check_page(servers, path)
        except Exception as e:  # a page that cannot be checked is reported; the run goes on
            return path, e

    try:
        with ThreadPoolExecutor(max(1, args.jobs)) as pool:
            for done, (path, result) in enumerate(pool.map(safe, pages), 1):
                rel = rel_path(path)
                if isinstance(result, Exception):
                    failures.append((rel, docs_sync.error_detail(result)))
                    print(f"[{done}/{len(pages)}] {rel}: CHECK FAILED {result}", flush=True)
                    continue
                records += result
                worst = max((dfly_examples.RANK[r["difference"]] for r in result), default=0)
                print(f"[{done}/{len(pages)}] {rel}: {len(result)} block(s), "
                      f"{dfly_examples.SEVERITY[worst]}", flush=True)
    finally:
        servers.remove_all()

    checked = {rel_path(p) for p in pages} - {page for page, _e in failures}
    known = load_known(args.known)
    new = new_differences(records, known)
    unused = unused_known(known, records, checked)
    print_report(records, new, unused, failures)

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = REPORTS_DIR / f"check_{args.tag}_{ts}.json"
    for record, command in new:
        command["new"] = True
    report_path.write_text(json.dumps({
        "tag": args.tag, "image": version, "flags": args.flag,
        "generated_at": ts, "records": records, "failures": failures,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nReport saved: {rel_path(report_path)}")

    if args.also_update_out:
        lines = also_update_lines(new, args.tag)
        args.also_update_out.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        print(f"Pages for docs_sync.py --also-update: {len(lines)} in {args.also_update_out}")
    if args.update_known:
        pages_known = updated_known(known, records, checked)
        args.known.write_text(dump_known(args.tag, pages_known), encoding="utf-8")
        print(f"Known differences written: {sum(map(len, pages_known.values()))} on "
              f"{len(pages_known)} page(s) in {rel_path(args.known)}")
        return 2 if failures else 0
    if failures:
        return 2
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
