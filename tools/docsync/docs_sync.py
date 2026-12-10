#!/usr/bin/env python3
"""docs_sync.py — Update doc pages based on Dragonfly source changes between tags.

Two phases. The first is a single LLM call that produces a plan. The second
runs one LLM session per file in that plan, with Docker-verified examples
and the source code at the new tag as factual ground truth.

Phase 1 — Discover:
  * Compute the source-tree diff between <before> and <after> in the
    Dragonfly checkout (commit messages + per-file stat — never the raw
    diff, which is too noisy and too big).
  * Walk every .md under docs/ and build an index of (path, H1, first
    descriptive paragraph).
  * One LLM call returns a plan: which doc files need updates and why,
    plus optional pointers to relevant source files.
  * If --also-update <file> is given, every path in that file is force-
    appended to the plan even if the LLM said "no change".
  * The plan is saved to tools/generated/update_plans/<ts>.json.

Phase 2 — Update each file:
  * For each entry in the plan, read the current page.
  * Identify the topic (H1 → command name when it matches a real server
    command; otherwise generic page).
  * Pull the relevant source excerpts at <after> (handler body, ABSL_FLAG
    declarations, etc.).
  * Boot a Dragonfly Docker container at <after>. Run every eligible ```shell
    block already on the page in one redis-cli session (FLUSHALL first) and
    capture the actual output. Blocks that require replication, native-cluster,
    failover, or remote-node state are preserved because a standalone container
    cannot verify them; blocks with SUBSCRIBE/PSUBSCRIBE/SSUBSCRIBE/MONITOR are
    preserved because they never return.
  * The LLM produces the updated markdown with strict rules: only facts
    that the source or Docker confirms; general-case complexity only;
    never invent options or behaviors.
  * Changed and new example blocks then run on a fresh container, after the
    unchanged blocks that precede them, and their output replaces the LLM's.
    (The first container keeps the ACL users, CONFIG changes and scripts the
    current examples made.)

CLI:
    python docs_sync.py --before v1.37.0 --after v1.38.0
    python docs_sync.py --before v1.37.0 --after v1.38.0 --also-update extra.txt
    python docs_sync.py --before v1.37.0 --after v1.38.0 --discover-only
    python docs_sync.py --update-only-from tools/generated/update_plans/<ts>.json
    python docs_sync.py --before v1.37.0 --after v1.38.0 --dry-run
    python docs_sync.py --before v1.37.0 --after v1.38.0 --filter "docs/command-reference/strings/*"
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path
from typing import Iterable

try:
    from .openai_llm import (
        DEFAULT_BALANCED_MODEL,
        call_json,
        configured_model,
        create_client,
        strict_object_schema,
    )
except ImportError:  # Direct execution: python tools/docsync/docs_sync.py
    from openai_llm import (
        DEFAULT_BALANCED_MODEL,
        call_json,
        configured_model,
        create_client,
        strict_object_schema,
    )

try:
    from . import acl_model, dfly_examples, dfly_refs, dfly_registry
except ImportError:
    import acl_model
    import dfly_examples
    import dfly_refs
    import dfly_registry

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = REPO_ROOT / "docs"
GENERATED = REPO_ROOT / "tools" / "generated"
PLANS_DIR = GENERATED / "update_plans"
LLM_DEBUG_DIR = GENERATED / "llm_debug"
FACTS_DIR = GENERATED / "facts"

# Pages another docsync script owns end to end. docs_sync never plans or edits
# them: its LLM output would overwrite values those scripts validated.
OWNED_PAGES = {
    "docs/managing-dragonfly/flags.md": "flags_sync.py",
    "docs/command-reference/compatibility.md": "compat_sync.py",
}

DRAGONFLY_REPO_URL = "https://github.com/dragonflydb/dragonfly.git"
DRAGONFLY_CHECKOUT = Path("/tmp/dragonfly-docsync")
DRAGONFLY_IMAGE = "docker.dragonflydb.io/dragonflydb/dragonfly"

DISCOVER_MODEL = configured_model(DEFAULT_BALANCED_MODEL)
UPDATE_MODEL = configured_model()
DISCOVER_MAX_TOKENS = 24000
# The discover prompt lists every commit and changed file. The caps only
# guard against a pathological range; hitting one prints a warning.
DISCOVER_MAX_COMMITS = 1000
DISCOVER_MAX_FILES = 2000
# A commit is listed with its message: the subject line rarely names the
# commands whose replies changed, the body does. Longer bodies are cut.
DISCOVER_MAX_BODY_CHARS = 1500
UPDATE_MAX_TOKENS = 48000
PING_TIMEOUT_S = 30


# --- Helpers ----------------------------------------------------------------

def run(cmd: list[str], cwd: Path | None = None, check: bool = True,
        timeout: float | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=check,
                          timeout=timeout)


def ensure_dragonfly_checkout(tag: str) -> str:
    """Check out `tag` at its current upstream commit; return the commit."""
    return dfly_refs.ensure_checkout(DRAGONFLY_CHECKOUT, tag, DRAGONFLY_REPO_URL)


def resolve_before(ref: str) -> str:
    """Commit of --before: a tag (matched to upstream), or any local revision
    when `ref` is a tag neither upstream nor in the checkout. Failures to bring
    a real tag up to date are errors, never a silent fallback to a stale tag."""
    lookup = dfly_refs.upstream_tag_lookup(ref, DRAGONFLY_REPO_URL)
    if lookup[1] or dfly_refs.local_tag_commit(DRAGONFLY_CHECKOUT, ref):
        return dfly_refs.ensure_tag(DRAGONFLY_CHECKOUT, ref, DRAGONFLY_REPO_URL, lookup)
    commit = dfly_refs.resolve_commit(DRAGONFLY_CHECKOUT, ref)
    if not commit:
        raise RuntimeError(f"Dragonfly ref {ref!r} is neither a tag nor a revision in "
                           f"{DRAGONFLY_CHECKOUT}")
    return commit


def normalize_doc_path(path: str) -> str:
    """Repo-relative, normalized path of a page under docs/. Raises ValueError for
    a path outside docs/, so `docs/a/../flags.md` cannot bypass OWNED_PAGES."""
    if not isinstance(path, str) or not path:
        raise ValueError(f"{path!r} is not a page under docs/")
    normalized = Path(os.path.normpath(REPO_ROOT / path))
    try:
        normalized.relative_to(DOCS_DIR)
    except ValueError:
        raise ValueError(f"{path!r} is not a page under docs/") from None
    return str(normalized.relative_to(REPO_ROOT))


def plannable_path(path: str, source: str) -> str | None:
    """Normalized path to put in a plan, or None (with a note) for a path that
    is outside docs/ or owned by another docsync script."""
    try:
        rel = normalize_doc_path(path)
    except ValueError as e:
        print(f"  WARNING: {source}: {e}; not planned", file=sys.stderr)
        return None
    if rel in OWNED_PAGES:
        print(f"  {source}: {rel} is owned by {OWNED_PAGES[rel]}; not planned")
        return None
    if not is_published(rel):
        print(f"  {source}: {rel} is not published (a path part starts with `_`); not planned")
        return None
    return rel


def is_published(rel: str) -> bool:
    """Docusaurus excludes `_`-prefixed files and directories by default."""
    return not any(part.startswith("_") for part in Path(rel).relative_to("docs").parts)


# --- Markdown index ----------------------------------------------------------

H1_RE = re.compile(r"^#[ \t]+(?P<text>[^\n]+?)\s*$", re.MULTILINE)
FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def extract_h1(text: str) -> str | None:
    m = H1_RE.search(text)
    if not m:
        return None
    return m.group("text").strip().strip("`").strip()


def extract_first_paragraph(text: str, max_chars: int = 400) -> str:
    """Return the first descriptive paragraph after H1, stripped of import
    statements and component tags. Truncated to max_chars."""
    body = FRONTMATTER_RE.sub("", text)
    h1m = H1_RE.search(body)
    if h1m:
        body = body[h1m.end():]
    cleaned: list[str] = []
    for line in body.split("\n"):
        s = line.strip()
        if not s:
            if cleaned:
                break
            continue
        if s.startswith(("import ", "<", "##", "###", "```", "**Time complexity:**",
                         "**ACL")):
            continue
        cleaned.append(s)
        if sum(len(x) for x in cleaned) > max_chars:
            break
    para = " ".join(cleaned).strip()
    if len(para) > max_chars:
        para = para[:max_chars].rstrip() + "…"
    return para


def matches_filter(rel: str, filter_glob: str) -> bool:
    """--filter accepts a repo-relative (docs/...) or docs-relative glob."""
    return (not filter_glob or fnmatch(rel, filter_glob)
            or fnmatch(str(Path(rel).relative_to("docs")) if rel.startswith("docs/") else rel,
                       filter_glob))


def collect_md_index(filter_glob: str = "") -> list[dict]:
    out: list[dict] = []
    for f in sorted(DOCS_DIR.rglob("*.md")):
        rel = str(f.relative_to(REPO_ROOT))
        if rel in OWNED_PAGES or not is_published(rel) or not matches_filter(rel, filter_glob):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        out.append({
            "path": rel,
            "h1": extract_h1(text),
            "summary": extract_first_paragraph(text),
        })
    return out


# --- Source diff summary -----------------------------------------------------

def collect_source_diff_summary(before: str, after: str) -> dict:
    after_commit = ensure_dragonfly_checkout(after)
    before_commit = resolve_before(before)
    print(f"  diff range: {before} @ {dfly_refs.short(before_commit)} .. "
          f"{after} @ {dfly_refs.short(after_commit)}")
    log = run(["git", "log", "--no-merges", "--pretty=%h %s",
               f"{before_commit}..{after_commit}"], cwd=DRAGONFLY_CHECKOUT).stdout
    # A body holds newlines and any punctuation: NUL and RS separate the fields.
    bodies = run(["git", "log", "--no-merges", "--pretty=format:%h%x00%b%x1e",
                  f"{before_commit}..{after_commit}"], cwd=DRAGONFLY_CHECKOUT).stdout
    commit_bodies = {}
    for record in bodies.split("\x1e"):
        commit, _, body = record.strip("\n").partition("\x00")
        if commit and body.strip():
            commit_bodies[commit] = body.strip()
    # --numstat prints full paths (--stat shortens long ones to ".../"), and
    # --no-renames lists a rename as delete + add instead of "{old => new}".
    numstat = run(["git", "diff", "--numstat", "--no-renames",
                   f"{before_commit}..{after_commit}"], cwd=DRAGONFLY_CHECKOUT).stdout
    files = []
    for line in numstat.splitlines():
        added, deleted, path = line.split("\t", 2)
        files.append({"path": path, "added": added, "deleted": deleted})
    return {
        "before": before,
        "after": after,
        "before_commit": before_commit,
        "after_commit": after_commit,
        "commits": [l for l in log.splitlines() if l.strip()],
        "commit_bodies": commit_bodies,
        "files": files,
        "files_changed": [f["path"] for f in files],
    }


def commits_touching_file(before: str, after: str, src_file: str) -> list[str]:
    """Return commits between before and after that touched src_file."""
    p = run(
        ["git", "log", "--no-merges", "--pretty=%h %s",
         f"{before}..{after}", "--", src_file],
        cwd=DRAGONFLY_CHECKOUT, check=False,
    )
    return [l for l in p.stdout.splitlines() if l.strip()]


def build_diff_context(diff: dict, related_files: list[str], reason: str) -> dict:
    """Compose the per-file diff_context to pass to the update LLM session."""
    commits_per_file = []
    for f in related_files:
        # Resolved commits, not tag names: a tag may move while discover runs.
        commits = commits_touching_file(diff["before_commit"], diff["after_commit"], f)
        if commits:
            commits_per_file.append({"file": f, "commits": commits})
    return {
        "before": diff["before"],
        "after": diff["after"],
        "discovery_reason": reason,
        "commits_per_file": commits_per_file,
    }


# --- LLM helpers -------------------------------------------------------------

def call_llm_streaming(client, system_prompt: str, user_text: str,
                       max_tokens: int, model: str, schema_name: str,
                       schema: dict) -> tuple[dict, dict]:
    return call_json(
        client,
        system_prompt=system_prompt,
        user_text=user_text,
        schema_name=schema_name,
        schema=schema,
        model=model,
        max_output_tokens=max_tokens,
        stream=True,
    )


# --- Phase 1: Discover -------------------------------------------------------

DISCOVER_SYSTEM = """\
You triage which documentation pages need updating after a Dragonfly DB
release. You receive a summary of source-code changes between two tags
(commit messages + per-file stat) and an index of every Markdown page
under docs/.

Read the whole message of each commit, not only its first line: the body
names the commands whose replies, arguments or errors changed. The page of
such a command is a candidate even when the first line does not name it.

Decide, for each page, whether the source changes plausibly require an
update. Be conservative: only flag a page when there is a credible link
between a commit / changed file and the page's topic. Do not invent
links. Pages whose topic is unrelated to the source changes (e.g. a
generic installation guide unaffected by a server change) should not be
flagged.

Return JSON only — no prose, no markdown fences, no preamble:

  {
    "files_to_update": [
      { "path":  "docs/...md",
        "reason": "<one sentence stating which commit / file motivates this>",
        "related_source_files": ["src/server/...cc", ...] },
      ...
    ],
    "no_update_needed_summary": "<one short sentence about the pages that
                                  were not flagged>"
  }

The output JSON's first character must be `{` and the last must be `}`.
"""

DISCOVER_SCHEMA = strict_object_schema({
    "files_to_update": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "reason": {"type": "string"},
                "related_source_files": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": ["path", "reason", "related_source_files"],
            "additionalProperties": False,
        },
    },
    "no_update_needed_summary": {"type": "string"},
})


def omitted_note(total: int, kept: int, what: str) -> str:
    if total <= kept:
        return ""
    print(f"  WARNING: discover prompt omits {total - kept} of {total} {what}",
          file=sys.stderr)
    return f"... {total - kept} more {what} omitted"


# Trailers name people (`Signed-off-by: Name <email>`); the triage needs none.
COMMIT_TRAILER_RE = re.compile(r"^[A-Za-z][A-Za-z-]*-by:", re.IGNORECASE)


def commit_with_message(line: str, bodies: dict[str, str]) -> str:
    """A `<hash> <subject>` line followed by the commit body, indented and cut
    at DISCOVER_MAX_BODY_CHARS."""
    body = "\n".join(text for text in bodies.get(line.split(" ", 1)[0], "").splitlines()
                     if text.strip() and not COMMIT_TRAILER_RE.match(text.strip()))
    if len(body) > DISCOVER_MAX_BODY_CHARS:
        body = body[:DISCOVER_MAX_BODY_CHARS].rstrip() + " ... (message cut)"
    return line + "".join(f"\n    {text}" for text in body.splitlines())


def build_discover_prompt(diff: dict, md_index: list[dict]) -> str:
    commits = diff["commits"]
    bodies = diff.get("commit_bodies", {})
    # Server source first, so a capped list never drops it for fuzz seeds/CI files.
    files = sorted(diff["files"], key=lambda f: not f["path"].startswith("src/"))
    parts = [
        f"=== source diff summary {diff['before']}..{diff['after']} ===",
        f"commits ({len(commits)}), each with its message (cut at "
        f"{DISCOVER_MAX_BODY_CHARS} characters):",
        "\n".join(commit_with_message(line, bodies) for line in commits[:DISCOVER_MAX_COMMITS]),
        omitted_note(len(commits), DISCOVER_MAX_COMMITS, "commits"),
        "",
        f"files_changed ({len(files)}; +added -deleted lines, src/ first):",
        "\n".join(f"{f['path']} +{f['added']} -{f['deleted']}"
                  for f in files[:DISCOVER_MAX_FILES]),
        omitted_note(len(files), DISCOVER_MAX_FILES, "files"),
        "",
        f"=== docs index ({len(md_index)} markdown files) ===",
        json.dumps(md_index, indent=2, ensure_ascii=False),
        "",
        "=== task ===",
        "Produce the JSON {files_to_update, no_update_needed_summary}.",
        "JSON only.",
    ]
    return "\n".join(p for p in parts if p)


MANUAL_REASON = "manual override (--also-update)"


def discover_phase(before: str, after: str, also_update: list[str | tuple[str, str]],
                   md_filter: str, dry_run: bool = False) -> dict:
    print(f"\n[Phase 1] Discover updates needed between {before} and {after}")
    diff = collect_source_diff_summary(before, after)
    print(f"  source diff: {len(diff['commits'])} commits, "
          f"{len(diff['files_changed'])} files changed")
    if not diff["commits"]:
        if not also_update:
            raise RuntimeError(f"no commits between {before} and {after}; check the tags")
        print(f"  WARNING: no commits between {before} and {after}; only "
              f"--also-update pages are planned", file=sys.stderr)
    md_index = collect_md_index(md_filter)
    print(f"  docs index:  {len(md_index)} markdown file(s)")

    plan: dict = {
        "before": before,
        "after": after,
        # The update phase refuses a plan whose tags have moved since discovery.
        "before_commit": diff["before_commit"],
        "after_commit": diff["after_commit"],
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files_to_update": [],
        "llm_summary": "",
        "manual_overrides": [],
    }

    if not diff["commits"]:
        pass  # empty range: nothing to triage, only --also-update pages
    elif dry_run:
        print(f"  --dry-run: not asking OpenAI to triage {len(diff['commits'])} commits "
              f"against {len(md_index)} pages; the plan holds only --also-update pages")
    elif not os.getenv("OPENAI_API_KEY"):
        print("  WARNING: OPENAI_API_KEY not set — skipping LLM analysis. "
              "Plan will only contain --also-update entries (if any).")
    else:
        try:
            client = create_client()
        except RuntimeError as exc:
            print(f"  WARNING: {exc} — LLM analysis skipped.")
        else:
            user_text = build_discover_prompt(diff, md_index)
            print(f"  asking OpenAI ({DISCOVER_MODEL}) to triage...")
            try:
                parsed, usage = call_llm_streaming(
                    client, DISCOVER_SYSTEM, user_text,
                    DISCOVER_MAX_TOKENS, DISCOVER_MODEL,
                    "docs_discovery", DISCOVER_SCHEMA,
                )
            finally:
                client.close()
            print(f"  tokens: in={usage['input_tokens']} "
                  f"out={usage['output_tokens']} "
                  f"reasoning={usage['reasoning_tokens']}")
            plan["files_to_update"] = []
            for entry in parsed.get("files_to_update", []) or []:
                rel = plannable_path(entry.get("path", ""), "discovery")
                if rel:
                    plan["files_to_update"].append({**entry, "path": rel})
            plan["llm_summary"] = parsed.get("no_update_needed_summary", "") or ""

    # Attach diff_context for every LLM-discovered entry. Files added via
    # --also-update get diff_context = null so the update session does NOT
    # narrow its focus based on the source diff.
    for entry in plan["files_to_update"]:
        related = entry.get("related_source_files", []) or []
        reason = entry.get("reason", "")
        entry["diff_context"] = build_diff_context(diff, related, reason)

    if also_update:
        planned = {e["path"]: e for e in plan["files_to_update"]}
        for item in also_update:
            path, reason = (item, "") if isinstance(item, str) else item
            path = plannable_path(path, "--also-update")
            if not path:
                continue
            plan["manual_overrides"].append(path)
            if path in planned:
                # The path was already in the LLM-discovered list; keep the
                # diff_context that we built for it. Do NOT downgrade it to
                # null, because the diff context is genuine evidence. A reason
                # given with --also-update is sent to the update LLM as well.
                if reason:
                    planned[path]["manual_reason"] = reason
                continue
            planned[path] = {
                "path": path,
                "reason": reason or MANUAL_REASON,
                "related_source_files": [],
                "diff_context": None,
            }
            plan["files_to_update"].append(planned[path])

    if dry_run:
        print("\n  (dry-run — plan not saved)")
    else:
        PLANS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        plan_path = PLANS_DIR / f"plan_{ts}.json"
        plan_path.write_text(
            json.dumps(plan, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        plan["_plan_path"] = str(plan_path.relative_to(REPO_ROOT))
        print(f"\n  plan saved: {plan['_plan_path']}")
    print(f"  files to update: {len(plan['files_to_update'])}")
    if plan["manual_overrides"]:
        print(f"  manual overrides: {len(plan['manual_overrides'])}")
    return plan


# --- Source extraction (for Phase 2) ----------------------------------------

HANDLER_BODY_MAX_CHARS = 8000

# name -> (file, its text, registration)
Registrations = dict[str, tuple[Path, str, dfly_registry.Registration]]


def command_registrations(src_root: Path) -> Registrations:
    """The commands of the Dragonfly checkout by their registered names
    (dfly_registry.py reads the registration). Test files are skipped. A hidden
    entry with no call chain is ACL-only (`CLIENT KILL`) and is left out: its
    container command runs it. Every other entry stays, also when no handler
    was read from its chain: the container's code is not its source."""
    found: Registrations = {}
    src = src_root / "src"
    for path in sorted(p for pattern in ("*.cc", "*.h") for p in src.rglob(pattern)):
        if "_test" in path.name:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "CI{" not in text:
            continue
        for reg in dfly_registry.iter_registrations(text):
            if reg.calls or not reg.hidden:
                found.setdefault(acl_model.normalise_name(reg.command), (path, text, reg))
    return found


def handler_names(command: str) -> list[str]:
    """Registered names whose handler runs `command`, most specific first: the
    hidden command a subcommand is routed to (XGROUP HELP -> _XGROUP_HELP), a
    subcommand registered with its own handler (ACL SETUSER), then the first
    word, whose handler dispatches every other subcommand (CLIENT KILL)."""
    words = acl_model.normalise_name(command).split(" ")
    names: list[str] = []
    if len(words) > 1:
        pair = " ".join(words[:2])
        if len(words) == 2 and pair in acl_model.ROUTED_SUBCOMMANDS:
            names.append(acl_model.ROUTED_SUBCOMMANDS[pair])
        names.append(pair)
    names.append(words[0])
    return names


def _handler_source(registrations: Registrations, src_root: Path, command: str) -> dict | None:
    for name in handler_names(command):
        if name not in registrations:
            continue
        path, text, reg = registrations[name]
        for function in reg.functions:
            span = dfly_registry.find_definition(text, function)
            if not span:
                continue
            body = text[span[0]:span[1]]
            if len(body) > HANDLER_BODY_MAX_CHARS:
                body = body[:HANDLER_BODY_MAX_CHARS] + "\n// ... (truncated)\n}"
            return {
                "file": str(path.relative_to(src_root)),
                "registration_line": text[:reg.start].count("\n") + 1,
                "handler_function": function,
                "handler_body": body,
            }
        # Registered, but its handler call was not read, or the handler is not
        # defined next to its registration. Do not fall back to the container:
        # its code is another command's.
        return None
    return None


def find_command_handler_source(src_root: Path, command: str) -> dict | None:
    """Locate the C++ handler of `command` in the Dragonfly checkout. Returns
    {file, registration_line, handler_function, handler_body} or None."""
    return _handler_source(command_registrations(src_root), src_root, command)


def commands_without_handler_source(src_root: Path, commands: Iterable[str]) -> list[str]:
    """The `commands` find_command_handler_source() finds no handler for."""
    registrations = command_registrations(src_root)
    return sorted(c for c in commands if _handler_source(registrations, src_root, c) is None)


# --- MDX safety net (forbid raw <placeholder> JSX-confusable angle brackets) -

# Common HTML elements that Docusaurus / MDX 3 accept as-is when the page
# uses them deliberately (e.g. `<details><summary>...</summary></details>`
# blocks, inline `<code>...</code>`, `<b>`, etc.). We only consider these
# "safe" — every OTHER lowercase `<tag>` is treated as a placeholder that
# would crash the build.
KNOWN_HTML_TAGS = frozenset({
    "a", "abbr", "address", "article", "aside", "b", "blockquote", "br",
    "button", "cite", "code", "col", "colgroup", "dd", "del", "details",
    "div", "dl", "dt", "em", "figcaption", "figure", "footer", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hr", "i", "img", "input", "ins",
    "kbd", "label", "li", "main", "mark", "nav", "noscript", "ol", "p",
    "pre", "s", "samp", "section", "small", "span", "strong", "sub",
    "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead",
    "time", "tr", "u", "ul", "var", "wbr",
})

_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_INDENTED_RE = re.compile(r"^( {4,}|\t)")
_PLACEHOLDER_RE = re.compile(r"<([a-z][a-z0-9_:.\-]*)>")
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")


def _wrap_placeholders_in_prose(line: str) -> str:
    """Wrap bare `<placeholder>` in inline code, preserving content already
    inside backtick spans and leaving known HTML tags alone."""
    def sub_outside_code(s: str) -> str:
        return _PLACEHOLDER_RE.sub(
            lambda m: m.group(0)
            if m.group(1).lower() in KNOWN_HTML_TAGS
            else f"`<{m.group(1)}>`",
            s,
        )
    out: list[str] = []
    last = 0
    for m in _INLINE_CODE_RE.finditer(line):
        out.append(sub_outside_code(line[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(sub_outside_code(line[last:]))
    return "".join(out)


def fix_mdx_jsx_unsafe(text: str) -> str:
    """Make `text` safe for MDX 3 parsing.

    MDX 3 treats `<word>` as JSX even inside indented code blocks, so a
    bare `<key>` placeholder breaks the site build. Strategy:
      * Inside fenced ``` ... ``` blocks: leave content untouched.
      * Inside 4-space indented blocks that contain placeholders: convert
        the whole block to a fenced ```text``` block (safe).
      * In prose: wrap `<word>` placeholders in inline code (`` `<word>` ``)
        unless `word` is a known HTML element or already inside an existing
        backtick span.
    """
    lines = text.splitlines()
    out: list[str] = []
    in_fence = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            out.append(line)
            i += 1
            continue
        if not in_fence and _INDENTED_RE.match(line):
            j = i
            block: list[str] = []
            while j < len(lines):
                ln = lines[j]
                if _FENCE_RE.match(ln):
                    break
                if ln.strip() == "" or _INDENTED_RE.match(ln):
                    block.append(ln)
                    j += 1
                else:
                    break
            while block and block[-1].strip() == "":
                block.pop()
            if any(_PLACEHOLDER_RE.search(b) for b in block):
                stripped = [b[4:] if b.startswith("    ") else b.lstrip("\t")
                            for b in block]
                out.append("```text")
                out.extend(stripped)
                out.append("```")
                i = i + len(block)
                continue
            out.extend(block)
            i = i + len(block)
            continue
        if not in_fence:
            line = _wrap_placeholders_in_prose(line)
        out.append(line)
        i += 1
    result = "\n".join(out)
    if text.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


# --- Docker example verification --------------------------------------------

PROMPT = "dragonfly> "
CLI_PREFIX = "$ redis-cli "
# A line that a shell runs. Other than a `$ redis-cli COMMAND` line it means
# that the block starts a server or a client of its own.
SHELL_LINE_RE = re.compile(r"^(?:\$>? |redis-cli\b)")


def example_blocks(text: str) -> list[dfly_examples.FencedBlock]:
    """The fenced blocks the example harness looks at, in page order: every
    ```shell block and any other fenced block with a `dragonfly> ` line
    (```bash, no info string, a block inside a list item). "Block N" in notes
    and results is the N-th of them."""
    return [block for block in dfly_examples.fenced_blocks(text)
            if (block.info == "shell" and not block.indent)
            or any(line.startswith(PROMPT) for line in block.body)]

# A whole block runs in one redis-cli session, so all replies arrive on one
# stream. After each command the harness sends this unknown command; Dragonfly
# answers `(error) ERR unknown command `__DOCSYNC_SEP_<n>__`` (it upper-cases
# the name), also after HELLO 3 and for a user with -@all. The marker replies
# split the stream per command.
REPLY_MARKER = "__DOCSYNC_SEP_{}__"
REPLY_MARKER_RE = re.compile(r"^\(error\) ERR unknown command\b.*?__DOCSYNC_SEP_(\d+)__",
                             re.IGNORECASE)
# In a session redis-cli prints how long a command took when it took 0.5 s or
# more, e.g. `(1.00s)` after `BLPOP k 1`. A one-shot call does not print it.
TIMING_LINE_RE = re.compile(r"^\(\d+\.\d\ds\)$")
# A server error reply, at top level or nested in an array reply (EXEC).
ERROR_REPLY_RE = re.compile(r"^[ \t]*(?:\d+[)#][ \t]+)*\(error\)[ \t]")
# redis-cli's own answer to a line it cannot parse (an unbalanced quote).
CLI_PARSE_ERROR = "Invalid argument(s)"
# Inside MULTI the server answers each command with one line, QUEUED or a
# queue-time error. These commands run at once instead and end the
# transaction: EXEC/DISCARD (the exec group) and RESET (main_service.cc). No
# marker is sent inside MULTI: the server rejects an unknown command there and
# EXEC then fails with EXECABORT.
MULTI_ENDERS = frozenset({"DISCARD", "EXEC", "RESET"})
# redis-cli handles these itself: it exits without sending them, so the
# session ends there and no reply marker follows.
REDIS_CLI_EXIT_COMMANDS = frozenset({"EXIT", "QUIT"})
# Bounds for the `docker` calls of the example harness. BLOCK_TIMEOUT_S bounds
# one block (one redis-cli session) or one `$ redis-cli` line. coreutils
# `timeout` enforces it inside the container: killing only the local docker
# CLI would leave a blocked redis-cli in the container, consuming data that
# later examples push. The host-side limit is a backstop.
BLOCK_TIMEOUT_S = 30
KILL_AFTER_S = 5
HOST_GRACE_S = 15
PROBE_TIMEOUT_S = 5
DOCKER_RUN_TIMEOUT_S = 120
DOCKER_RM_TIMEOUT_S = 60


EXAMPLE_PROMPTS = ("dragonfly> ", "dragonfly$> ", CLI_PREFIX)


def example_commands(text: str) -> Counter:
    """Every `dragonfly>` / `dragonfly$>` command line and `$ redis-cli`
    invocation in any fenced block."""
    out: Counter = Counter()
    for block in dfly_examples.fenced_blocks(text):
        for line in block.body:
            line = line.strip()
            if line.startswith(EXAMPLE_PROMPTS):
                out[line] += 1
    return out


def prose_lines(text: str) -> list[str]:
    """Non-blank lines outside the front matter and fenced blocks."""
    body = FRONTMATTER_RE.sub("", text, count=1)
    parts: list[str] = []
    last = 0
    for block in dfly_examples.fenced_blocks(body):
        parts.append(body[last:block.start])
        last = block.end
    parts.append(body[last:])
    return [line.strip() for line in "".join(parts).splitlines() if line.strip()]


def removed_prose(input_md: str, output_md: str) -> list[str]:
    """Prose lines of the input that the output no longer contains verbatim:
    removed or rewritten text a human should check."""
    kept = Counter(prose_lines(output_md))
    removed = []
    for line in prose_lines(input_md):
        if kept[line]:
            kept[line] -= 1
        else:
            removed.append(line)
    return removed


def extract_redis_invocations(text: str) -> list[str]:
    """Every `dragonfly>` and `$ redis-cli` line of the page's example blocks."""
    invocations: list[str] = []
    for block in example_blocks(text):
        lines = list(block.body)
        invocations += block_commands(lines) + block_cli_lines(lines)
    return invocations


def block_commands(lines: list[str]) -> list[str]:
    """The `dragonfly>` commands of a block, in order."""
    return [line[len(PROMPT):].strip() for line in lines if line.startswith(PROMPT)]


def block_cli_lines(lines: list[str]) -> list[str]:
    """The `$ redis-cli` lines of a block, without the prefix."""
    return [line[len(CLI_PREFIX):].strip() for line in lines if line.startswith(CLI_PREFIX)]


def block_own_session_lines(lines: list[str]) -> list[str]:
    """The lines of a block that start a server or a client of its own
    (`$> dragonfly --cluster_mode=emulated`, `redis-cli -p 6380`): its
    `dragonfly>` lines are not a session against the harness's server."""
    return [line for line in lines
            if SHELL_LINE_RE.match(line) and not line.startswith(CLI_PREFIX)]


class DockerTimeout(RuntimeError):
    """The host-side limit on a `docker` call fired. The process in the
    container may still be running, so the container must not be reused."""


class ExampleRunError(RuntimeError):
    """A changed or new example block did not run to completion, so its
    output is unknown and the page must not be written."""


@dataclass
class SessionRun:
    stdout: str
    stderr: str
    returncode: int
    timed_out: bool  # the in-container `timeout` ended redis-cli


def _decode(data: bytes | str | None) -> str:
    """Text as subprocess's text mode gives it: UTF-8, universal newlines."""
    if data is None:
        return ""
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass
class DockerSession:
    container: str
    tag: str

    def _redis_cli(self, stdin: bool) -> list[str]:
        return (["docker", "exec"] + (["-i"] if stdin else []) + [
            self.container, "timeout", "-k", str(KILL_AFTER_S), str(BLOCK_TIMEOUT_S),
            "redis-cli", "--no-raw"])

    def _run(self, cmd: list[str], stdin: str | None = None, line_delay: float = 0.0,
             pauses: dict[int, float] | None = None) -> SessionRun:
        limit = BLOCK_TIMEOUT_S + KILL_AFTER_S + HOST_GRACE_S
        timed_out = DockerTimeout(
            f"`docker exec {self.container} ... redis-cli` did not finish in {limit} s "
            f"although redis-cli runs under `timeout {BLOCK_TIMEOUT_S}` in the container")
        if stdin is None or not (line_delay or pauses):
            try:
                p = subprocess.run(cmd, input=None if stdin is None else stdin.encode("utf-8"),
                                   capture_output=True, timeout=limit)
            except subprocess.TimeoutExpired:
                raise timed_out from None
            stdout, stderr, returncode = p.stdout, p.stderr, p.returncode
        else:
            # A session script is far smaller than a pipe buffer, so writing
            # it never blocks, whatever redis-cli has printed so far.
            process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE)
            deadline = time.monotonic() + limit
            try:
                for number, line in enumerate(stdin.splitlines(keepends=True)):
                    if pauses and number in pauses:
                        time.sleep(pauses[number])
                    process.stdin.write(line.encode("utf-8"))
                    process.stdin.flush()
                    time.sleep(line_delay)
                    if time.monotonic() > deadline:
                        break
            except OSError:
                pass  # redis-cli has exited (QUIT, timeout): its output says why
            try:
                stdout, stderr = process.communicate(
                    timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise timed_out from None
            returncode = process.returncode
        # timeout(1) exits 124 after SIGTERM and 137 after the SIGKILL that -k sends.
        return SessionRun(_decode(stdout), _decode(stderr), returncode,
                          returncode in (124, 137))

    def exec(self, argv: list[str]) -> tuple[str, str, int | None]:
        """One redis-cli call with `argv` (used for `$ redis-cli` lines).
        Returns (stdout, stderr, returncode); returncode is None on a timeout."""
        run = self._run(self._redis_cli(stdin=False) + argv)
        stderr = run.stderr.rstrip()
        if run.timed_out:
            stderr = "\n".join(filter(None, [stderr, f"timed out after {BLOCK_TIMEOUT_S} s"]))
        return run.stdout.rstrip(), stderr, None if run.timed_out else run.returncode

    def run_session(self, script: str, line_delay: float = 0.0,
                    pauses: dict[int, float] | None = None) -> SessionRun:
        """Feed `script` to one interactive redis-cli on stdin. redis-cli parses
        each line itself (quotes, \\x escapes), as for a reader typing it.
        With `line_delay` the lines are fed that many seconds apart; `pauses`
        maps the number of a script line to the seconds to wait before it."""
        return self._run(self._redis_cli(stdin=True), stdin=script, line_delay=line_delay,
                         pauses=pauses)


def remove_container(container: str) -> None:
    """Remove the container and, with `-v`, the anonymous volume the image
    declares for /data. Without it every container leaves a volume behind;
    examples_check.py boots about two thousand containers in a run, and Docker
    stops starting containers once tens of thousands of volumes exist."""
    try:
        subprocess.run(["docker", "rm", "-f", "-v", container], capture_output=True,
                       timeout=DOCKER_RM_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        print(f"  WARNING: `docker rm -f -v {container}` did not finish in "
              f"{DOCKER_RM_TIMEOUT_S} s; remove the container by hand", file=sys.stderr)


def boot_docker(tag: str, emulated_cluster: bool = False, name: str | None = None,
                flags: Iterable[str] = ()) -> DockerSession:
    """Boot the local image; the caller has already pulled and verified it.
    `name` is the container name (examples_check.py runs several at once) and
    `flags` are more Dragonfly flags."""
    image_ref = f"{DRAGONFLY_IMAGE}:{tag}"
    container = name or f"dfly-docs-sync-{tag.replace('.', '-')}-{os.getpid()}"
    args = ["docker", "run", "-d", "--pull=never", "--name", container, image_ref, *flags]
    if emulated_cluster:
        args.append("--cluster_mode=emulated")
    try:
        run(args, timeout=DOCKER_RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        remove_container(container)
        raise RuntimeError(f"`docker run` of {image_ref} did not finish in "
                           f"{DOCKER_RUN_TIMEOUT_S} s") from None
    deadline = time.time() + PING_TIMEOUT_S
    while time.time() < deadline:
        # The probe also checks that the image has `timeout`, which every
        # example run relies on.
        try:
            p = run(["docker", "exec", container, "timeout", str(PROBE_TIMEOUT_S),
                     "redis-cli", "PING"], check=False,
                    timeout=PROBE_TIMEOUT_S + HOST_GRACE_S)
        except subprocess.TimeoutExpired:
            continue
        if p.returncode == 0 and "PONG" in p.stdout:
            return DockerSession(container=container, tag=tag)
        if p.returncode in (126, 127):
            remove_container(container)
            raise RuntimeError(f"{image_ref} cannot run `timeout ... redis-cli`: "
                               f"{(p.stderr or p.stdout).strip()}")
        time.sleep(0.3)
    remove_container(container)
    raise RuntimeError(f"Dragonfly {tag} did not respond to PING")


def kill_docker(session: DockerSession) -> None:
    remove_container(session.container)


def tokenize_invocation(cmd: str) -> list[str]:
    """Split a `dragonfly>` command line into redis-cli argv.

    Uses shell-style tokenization (shlex) so quoted values are unquoted the
    way a shell / the redis-cli REPL would handle them — e.g.
    `HSETEX k 30 user "alice"` yields the value `alice`, not the literal
    `"alice"` (which the server would store with the quotes, rendering as
    `"\\"alice\\""` under --no-raw). Falls back to a plain whitespace split
    if the line is not valid shell syntax (e.g. an unbalanced quote), so a
    malformed example degrades to the old behaviour instead of raising.

    Used for `$ redis-cli` lines and to read command names. `dragonfly>`
    lines are sent to redis-cli as written instead, without a trailing
    comment (plan_session).
    """
    try:
        return shlex.split(cmd)
    except ValueError:
        return cmd.split()


def command_name(command: str) -> str:
    argv = tokenize_invocation(command)
    return argv[0].upper() if argv else ""


TOPOLOGY_DEPENDENT_COMMANDS = frozenset({
    "ASKING",
    "CLUSTER",
    "DFLYCLUSTER",
    "DFLYMIGRATE",
    "FAILOVER",
    "MIGRATE",
    "PSYNC",
    "READONLY",
    "READWRITE",
    "REPLCONF",
    "REPLICAOF",
    "REPLTAKEOVER",
    "ROLE",
    "SENTINEL",
    "SLAVEOF",
    "SYNC",
    "WAIT",
    "WAITAOF",
})

# Commands after which redis-cli waits for pushed messages and never reads the
# next line, so a session that contains them never ends.
PUSH_MODE_COMMANDS = frozenset({"MONITOR", "PSUBSCRIBE", "SSUBSCRIBE", "SUBSCRIBE"})

REDIS_CLI_OPTIONS_WITH_VALUE = frozenset({
    "--cacert",
    "--cacertdir",
    "--cert",
    "--key",
    "--pass",
    "--sni",
    "--user",
    "--uri",
    "-a",
    "-h",
    "-n",
    "-p",
    "-s",
    "-u",
})


def strip_redis_cli_options(argv: list[str]) -> list[str]:
    """Return command arguments from a `$ redis-cli [options] COMMAND` line."""
    index = 0
    while index < len(argv) and argv[index].startswith("-"):
        option = argv[index]
        option_name = option.split("=", 1)[0]
        index += 1
        if option_name in REDIS_CLI_OPTIONS_WITH_VALUE and "=" not in option:
            index += 1
    return argv[index:]


def topology_skip_reason(invocation: str) -> str | None:
    """Explain why an example cannot be verified in the default container.

    A single Dragonfly process, even in emulated cluster mode, cannot reproduce
    replica acknowledgements, native-cluster slot migration, remote-node state,
    or failover. Replacing curated output with that process's response corrupts
    otherwise valid examples.
    """
    argv = strip_redis_cli_options(tokenize_invocation(invocation))
    if not argv:
        return None

    command = argv[0].upper()
    if command == "CLUSTER" and len(argv) > 1 and argv[1].upper() in {"HELP", "KEYSLOT"}:
        return None
    if command in TOPOLOGY_DEPENDENT_COMMANDS:
        return f"{command} requires configured replication, cluster, or remote-node state"

    info_sections = {arg.upper() for arg in argv[1:]}
    if command == "INFO" and (
        not info_sections
        or "DEFAULT" in info_sections
        or bool(info_sections & {"ALL", "CLUSTER", "REPLICATION"})
    ):
        return "INFO output depends on configured replication or cluster state"

    return None


def push_mode_skip_reason(invocation: str) -> str | None:
    """Explain why an example would never finish in a redis-cli session."""
    argv = strip_redis_cli_options(tokenize_invocation(invocation))
    if argv and argv[0].upper() in PUSH_MODE_COMMANDS:
        return (f"{argv[0].upper()} switches the connection to push mode: redis-cli "
                "then waits for messages and never returns")
    return None


def block_skip(invocations: list[str]) -> tuple[str, str] | None:
    """(kind, reason) when a block is kept as written instead of being run:
    kind is "topology" or "push-mode"."""
    for kind, check in (("topology", topology_skip_reason),
                        ("push-mode", push_mode_skip_reason)):
        for invocation in invocations:
            reason = check(invocation)
            if reason:
                return kind, reason
    return None


# --- One redis-cli session per block -------------------------------------------

@dataclass(frozen=True)
class SessionStep:
    command: str
    marker: int | None  # reply marker sent after the command; None inside MULTI


@dataclass(frozen=True)
class SessionPlan:
    steps: tuple[SessionStep, ...]
    terminal: int | None = None  # extra marker when the block ends inside MULTI

    def script(self) -> str:
        lines: list[str] = []
        for step in self.steps:
            lines.append(step.command)
            if step.marker is not None:
                lines.append(REPLY_MARKER.format(step.marker))
        if self.terminal is not None:
            lines.append(REPLY_MARKER.format(self.terminal))
        return "\n".join(lines) + "\n"


@dataclass
class SessionSplit:
    outputs: list[str]               # one reply per completed step, in order
    failed_step: int | None = None   # step whose reply could not be told apart
    failure: str | None = None


def plan_session(commands: list[str], flush: bool = True) -> SessionPlan:
    """The redis-cli input for one block: FLUSHALL (if `flush`), then each
    command line as written, each followed by a reply marker except inside
    MULTI. A trailing ` # comment` of a line is not sent: redis-cli has no
    comments, so the server would get its words as arguments and reply with
    an error, or run another command than the page shows."""
    steps: list[SessionStep] = []
    marker = 0
    in_multi = False
    for command in (["FLUSHALL"] if flush else []) + list(commands):
        command = dfly_examples.command_without_comment(command)
        name = command_name(command)
        if in_multi and name in MULTI_ENDERS:
            in_multi = False
        elif in_multi or name == "MULTI":
            in_multi = True
            steps.append(SessionStep(command, None))
            continue
        steps.append(SessionStep(command, marker))
        marker += 1
    return SessionPlan(tuple(steps), marker if in_multi else None)


def split_session_output(stdout: str, plan: SessionPlan) -> SessionSplit:
    """Split one session's stdout into the reply of each step of `plan`.

    A step followed by a marker owns every line up to that marker's reply. A
    step inside MULTI owns exactly one line. Stops at the first step whose
    reply cannot be told apart and names it in `failure`."""
    lines = stdout.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    pos = 0
    outputs: list[str] = []
    in_multi = False

    def marker_at(index: int) -> int | None:
        m = REPLY_MARKER_RE.match(lines[index]) if index < len(lines) else None
        return int(m.group(1)) if m else None

    for index, step in enumerate(plan.steps):
        name = command_name(step.command)
        if step.marker is None:
            if pos >= len(lines):
                return SessionSplit(outputs, index, f"no reply to `{step.command}`")
            if marker_at(pos) is not None:
                return SessionSplit(outputs, index,
                                    f"a reply marker came where `{step.command}` should reply")
            line = lines[pos]
            pos += 1
            if name == "MULTI" and not in_multi:
                if line != "OK":
                    return SessionSplit(
                        outputs, index,
                        f"`{step.command}` replied {line!r}, not OK, so the commands after "
                        "it were not queued and their replies cannot be told apart")
                in_multi = True
            elif line != "QUEUED" and not line.startswith("(error)"):
                return SessionSplit(
                    outputs, index,
                    f"`{step.command}` replied {line!r} inside MULTI, not QUEUED or an error")
            outputs.append(line)
            continue
        segment: list[str] = []
        while pos < len(lines) and marker_at(pos) is None:
            segment.append(lines[pos])
            pos += 1
        if pos >= len(lines):
            return SessionSplit(outputs, index, f"no reply marker after `{step.command}`")
        got = marker_at(pos)
        pos += 1
        if got != step.marker:
            return SessionSplit(outputs, index, f"reply marker {got} came after "
                                                f"`{step.command}`, expected {step.marker}")
        if segment and TIMING_LINE_RE.match(segment[-1]):
            segment.pop()
        outputs.append("\n".join(segment).rstrip())
        if name in MULTI_ENDERS:
            in_multi = False
    if plan.terminal is not None:
        if marker_at(pos) != plan.terminal:
            return SessionSplit(outputs, len(plan.steps),
                                "no reply marker at the end of the block")
        pos += 1
    trailing = [line for line in lines[pos:] if line.strip()]
    if trailing:
        return SessionSplit(outputs, len(plan.steps),
                            f"unexpected output after the last reply marker: {trailing[:3]}")
    return SessionSplit(outputs)


def error_reply(output: str) -> str | None:
    """The first server error line of a reply, or redis-cli's parse error."""
    for line in output.split("\n"):
        if ERROR_REPLY_RE.match(line):
            return line.strip()
    if output.strip() == CLI_PARSE_ERROR:
        return CLI_PARSE_ERROR
    return None


@dataclass
class BlockRun:
    outputs: list[str]   # trusted replies of the block's commands, in order
    failure: str | None  # why the block did not complete or cannot be trusted


def run_example_block(session: DockerSession, commands: list[str]) -> BlockRun:
    """FLUSHALL, then the block's command lines, in one redis-cli session.

    `outputs` keeps the replies before the step that failed. It keeps none
    when FLUSHALL did not reply OK (an earlier example set requirepass or
    turned the default user off, so every reply is NOAUTH), when redis-cli
    wrote to stderr (it lost the connection, e.g. on CLIENT KILL of its own
    address, dropped that reply and went on in a new connection without the
    block's state) or when it exited non-zero. Raises DockerTimeout when the
    host-side backstop fires."""
    plan = plan_session(commands, flush=True)
    session_run = session.run_session(plan.script())
    split = split_session_output(session_run.stdout, plan)
    outputs = split.outputs[1:]
    flush_reply = split.outputs[0] if split.outputs else None
    failure = split.failure
    stderr = session_run.stderr.strip()
    if session_run.timed_out:
        stuck = (plan.steps[split.failed_step].command
                 if split.failed_step is not None and split.failed_step < len(plan.steps)
                 else None)
        failure = (f"timed out after {BLOCK_TIMEOUT_S} s"
                   + (f": `{stuck}` did not return" if stuck else ""))
    elif failure is None:
        if flush_reply != "OK":
            failure = (f"FLUSHALL before the block replied {flush_reply!r}, not OK, so the "
                       "block did not start from an empty keyspace")
        elif stderr:
            failure = ("redis-cli reported a connection error: a reply may be missing and "
                       "the commands after it may have run in a new connection")
        elif session_run.returncode != 0:
            failure = f"redis-cli exited with status {session_run.returncode}"
        if failure:
            outputs = []
    if stderr:
        # redis-cli retries a command whose connection broke in a new
        # connection and reports only a failed retry, so the reply that broke
        # cannot be told from the ones that followed it.
        outputs = []
    if (failure and split.failed_step is not None and split.failed_step < len(plan.steps)
            and command_name(plan.steps[split.failed_step].command) in REDIS_CLI_EXIT_COMMANDS):
        failure += " (redis-cli exits on QUIT and EXIT without sending them to the server)"
    if failure and stderr:
        failure += f" (redis-cli stderr: {' | '.join(stderr.splitlines()[:3])})"
    return BlockRun(outputs, failure)


def observe_examples(session: DockerSession, text: str) -> tuple[list[dict], list[str]]:
    """Run the page's current examples (example_blocks) before the LLM call,
    block by block with the rules of verify_and_substitute_examples, and
    return (observations, notes). A block that does not complete is reported
    (`not_run`, `failure`) and the next block still runs: the in-container
    timeout has already ended its redis-cli. `$ redis-cli` lines run as
    separate calls after the block's session. Raises DockerTimeout."""
    observations: list[dict] = []
    commands_run = blocks_run = 0
    error_replies: list[str] = []
    incomplete: list[str] = []
    for number, block in enumerate(example_blocks(text), 1):
        lines = list(block.body)
        commands = block_commands(lines)
        cli_lines = block_cli_lines(lines)
        invocations = commands + [CLI_PREFIX + inv for inv in cli_lines]
        skip = block_skip(commands + cli_lines)
        if not skip and block_own_session_lines(lines):
            skip = ("redis-cli", "the block starts a server or a client of its own "
                                 f"(`{block_own_session_lines(lines)[0]}`), so it is not run")
        if skip:
            observations.extend({"block": number, "invocation": inv, "skipped": True,
                                 "skip_reason": skip[1]} for inv in invocations)
            continue
        if commands:
            blocks_run += 1
            block_run = run_example_block(session, commands)
            for index, command in enumerate(commands):
                if index >= len(block_run.outputs):
                    observations.append({"block": number, "invocation": command,
                                         "not_run": True, "failure": block_run.failure})
                    continue
                output = block_run.outputs[index]
                reply = error_reply(output)
                observations.append({"block": number, "invocation": command,
                                     "output": output, "error_reply": bool(reply)})
                commands_run += 1
                if reply:
                    error_replies.append(f"block {number}: {command} -> {reply}")
            if block_run.failure:
                incomplete.append(f"block {number}: {block_run.failure}")
        for inv in cli_lines:
            stdout, stderr, rc = session.exec(tokenize_invocation(inv))
            output = stdout if stdout else stderr
            observations.append({"block": number, "invocation": CLI_PREFIX + inv,
                                 "output": output, "returncode": rc,
                                 "error_reply": bool(error_reply(output)) or rc != 0})
    notes: list[str] = []
    if blocks_run:
        notes.append(f"ran the page's current examples before the LLM call: {commands_run} "
                     f"`dragonfly>` invocation(s) in {blocks_run} block(s), one redis-cli "
                     "session per block (FLUSHALL first)")
    if error_replies:
        notes.append(f"current examples gave {len(error_replies)} error repl(ies): "
                     + "; ".join(error_replies[:5]) + ("; ..." if len(error_replies) > 5 else ""))
    if incomplete:
        notes.append("current example block(s) that did not complete: " + "; ".join(incomplete))
    return observations, notes


def normalize_for_compare(text: str) -> list[str]:
    """Reduce text to the sequence of its non-blank lines, with each line's
    trailing whitespace stripped but internal whitespace preserved.

    Two texts that compare equal under this normalization differ ONLY in
    blank-line counts and/or trailing-whitespace — i.e. they are
    semantically identical. Real edits change at least one non-blank line.
    """
    return [l.rstrip() for l in text.split("\n") if l.strip()]


# Any ACL metadata line, also a qualified one such as
# `**ACL categories (Dragonfly v2.0.2):**`. acl_sync.py owns them all.
ACL_LINE_LOOSE_RE = re.compile(r"^[ \t]*[\-*]?[ \t]*\*\*ACL[ \t]+categor[^\n]*$",
                               re.MULTILINE | re.IGNORECASE)


TIME_COMPLEXITY_RE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?\*\*Time complexity:?\*\*",
                                re.IGNORECASE)
# The next metadata line (`- **ACL categories:**`), which ends the statement.
BOLD_LINE_RE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?\*\*")


def time_complexity_statements(text: str) -> list[tuple[int, int]]:
    """[start, end) line ranges of the page's `**Time complexity:**`
    statements: the line and the lines that continue it, up to a blank line,
    the next `**...**` line, a heading or a fence."""
    lines = text.split("\n")
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(lines):
        if not TIME_COMPLEXITY_RE.match(lines[i]):
            i += 1
            continue
        end = i + 1
        while (end < len(lines) and lines[end].strip() and not BOLD_LINE_RE.match(lines[end])
               and not lines[end].lstrip().startswith(("#", "```"))):
            end += 1
        spans.append((i, end))
        i = end
    return spans


def restore_time_complexity(input_md: str, output_md: str) -> tuple[str, list[dict]]:
    """`output_md` with every Time complexity statement as `input_md` has it,
    and what the LLM wrote instead: [{"kept", "proposed"}]. Nothing in the
    inputs of the update can verify a complexity, so the page's statement
    stays and the proposal goes to a person. The statements pair in page
    order; when their number differs nothing is restored and
    validate_update_output() rejects the page."""
    old_lines, new_lines = input_md.split("\n"), output_md.split("\n")
    old = time_complexity_statements(input_md)
    new = time_complexity_statements(output_md)
    if len(old) != len(new):
        return output_md, []
    proposals: list[dict] = []
    for (a, b), (c, d) in reversed(list(zip(old, new))):
        if old_lines[a:b] == new_lines[c:d]:
            continue
        if [line.rstrip() for line in old_lines[a:b]] != [line.rstrip() for line in new_lines[c:d]]:
            proposals.insert(0, {"kept": "\n".join(old_lines[a:b]),
                                 "proposed": "\n".join(new_lines[c:d])})
        new_lines[c:d] = old_lines[a:b]
    return "\n".join(new_lines), proposals


def validate_update_output(input_md: str, output_md: str) -> list[str]:
    """Structural sanity check between LLM output and the input page.
    Returns list of error strings (empty = pass).

    These checks catch catastrophic LLM failures like returning `...`,
    truncating mid-document, or losing the frontmatter / H1 / required
    JSX imports. We do NOT call validation a soft warning — anything
    here means we refuse to write the file.
    """
    errors: list[str] = []

    if len(output_md.strip()) < 80:
        errors.append(
            f"output is catastrophically short "
            f"({len(output_md.strip())} non-whitespace chars; "
            f"input was {len(input_md)})"
        )
    elif len(output_md) < len(input_md) * 0.5:
        errors.append(
            f"output ({len(output_md)} chars) shrunk to less than half "
            f"of input ({len(input_md)} chars) — likely truncation"
        )

    if re.match(r"\A\s*\.{3,}\s*\Z", output_md):
        errors.append("output is a placeholder (`...`)")

    in_fm = bool(re.match(r"\A---\n.*?\n---\n", input_md, re.DOTALL))
    out_fm = bool(re.match(r"\A---\n.*?\n---\n", output_md, re.DOTALL))
    if in_fm and not out_fm:
        errors.append("frontmatter (---...---) block was lost")
    elif in_fm:
        in_front = FRONTMATTER_RE.match(input_md).group(0)
        out_front = FRONTMATTER_RE.match(output_md)
        if not out_front or out_front.group(0) != in_front:
            errors.append("frontmatter was changed; it must stay byte-identical")

    # Existing examples may get setup lines and new commands, but no existing
    # command may disappear: a command that fails in isolation needs setup, not
    # removal, and a replaced example loses what a human chose to show.
    dropped = example_commands(input_md) - example_commands(output_md)
    if dropped:
        listed = "; ".join(sorted(dropped)[:5]) + ("; ..." if len(dropped) > 5 else "")
        errors.append(f"{sum(dropped.values())} existing example command(s) were removed "
                      f"or changed: {listed}")

    if re.search(r"^# ", input_md, re.MULTILINE) \
            and not re.search(r"^# ", output_md, re.MULTILINE):
        errors.append("H1 header was lost")

    in_h2 = len(re.findall(r"^## ", input_md, re.MULTILINE))
    out_h2 = len(re.findall(r"^## ", output_md, re.MULTILINE))
    if out_h2 < in_h2:
        errors.append(
            f"H2 section count dropped from {in_h2} to {out_h2} — "
            f"page structure was changed"
        )

    if "<PageTitle" in input_md and "<PageTitle" not in output_md:
        errors.append("<PageTitle ...> tag was lost")

    if "import PageTitle" in input_md and "import PageTitle" not in output_md:
        errors.append("`import PageTitle from ...` line was lost")

    # A standalone container cannot validate these examples, and a redis-cli
    # session never ends on a push-mode command. Require the LLM to preserve
    # every such existing shell block byte-for-byte.
    for example_block in example_blocks(input_md):
        block = input_md[example_block.start:example_block.end]
        lines = list(example_block.body)
        skip = block_skip(block_commands(lines) + block_cli_lines(lines))
        if skip and block not in output_md:
            if skip[0] == "topology":
                errors.append(
                    "topology-dependent shell block was modified without a "
                    "topology-specific runtime fixture"
                )
            else:
                errors.append(
                    "push-mode shell block (SUBSCRIBE, PSUBSCRIBE, SSUBSCRIBE or "
                    "MONITOR) was modified; it cannot be run in a redis-cli session"
                )

    # Time complexity: rule #2. A changed statement is restored before this
    # check (restore_time_complexity); one more or one less cannot be.
    in_complexity = len(time_complexity_statements(input_md))
    out_complexity = len(time_complexity_statements(output_md))
    if in_complexity != out_complexity:
        errors.append(
            f"a `**Time complexity:**` statement was "
            f"{'added' if out_complexity > in_complexity else 'removed'} (rule #2): the "
            f"input page has {in_complexity}, the output has {out_complexity}")

    # ACL lines: rule #4 says do not modify, remove or add one. Every ACL-like
    # input line must appear verbatim in the output, and the output may not
    # have ACL-like lines the input does not have.
    in_acl = Counter(line.rstrip() for line in ACL_LINE_LOOSE_RE.findall(input_md))
    out_acl = Counter(line.rstrip() for line in ACL_LINE_LOOSE_RE.findall(output_md))
    for line in (in_acl - out_acl):
        errors.append(
            f"ACL categories line was modified or removed (rule #4 — owned by "
            f"acl_sync.py): {line.strip()!r}"
        )
    for line in (out_acl - in_acl):
        errors.append(
            f"ACL categories line was added (rule #4 — owned by acl_sync.py): "
            f"{line.strip()!r}"
        )

    return errors


def pair_blocks(baseline: list[dfly_examples.FencedBlock], baseline_text: str,
                blocks: list[dfly_examples.FencedBlock], text: str) -> dict[int, int]:
    """{index in `blocks`: index in `baseline`} for the blocks of the new text
    that the baseline has too. Identical blocks pair first, in page order
    (a block that only moved is not a changed block). Between them a changed
    block pairs with the baseline block it shares the most `dragonfly>` lines
    with; a block that shares none is new."""
    old = [baseline_text[block.start:block.end] for block in baseline]
    new = [text[block.start:block.end] for block in blocks]
    old_commands = [Counter(block_commands(list(block.body))) for block in baseline]
    new_commands = [Counter(block_commands(list(block.body))) for block in blocks]
    pairs: dict[int, int] = {}

    def pair_changed(i1: int, i2: int, j1: int, j2: int) -> None:
        memo: dict[tuple[int, int], tuple[int, tuple]] = {}

        def best(i: int, j: int) -> tuple[int, tuple]:
            if i == i2 or j == j2:
                return 0, ()
            if (i, j) not in memo:
                options = []
                shared = sum((old_commands[i] & new_commands[j]).values())
                if shared:
                    score, rest = best(i + 1, j + 1)
                    options.append((score + shared, ((j, i),) + rest))
                options += [best(i + 1, j), best(i, j + 1)]
                memo[(i, j)] = max(options, key=lambda option: option[0])
            return memo[(i, j)]
        pairs.update(best(i1, j1)[1])

    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            pairs.update({j1 + k: i1 + k for k in range(i2 - i1)})
        elif tag == "replace":
            pair_changed(i1, i2, j1, j2)
    return pairs


def classify_blocks(text: str, baseline_text: str | None = None,
                    ) -> list[tuple[int, dfly_examples.FencedBlock, str]]:
    """(number, block, kind) for each example block of `text` (example_blocks),
    numbered from 1.

    kind is "topology" or "push-mode" (kept as written: a standalone container
    cannot verify the block, or redis-cli never returns from it), "unchanged"
    (`baseline_text` has the same block, see pair_blocks), "redis-cli" (has
    `$ redis-cli` lines, which the verifier does not run, or starts a server
    or client of its own: kept as written), "no-commands" (no `dragonfly>`
    line) or "changed"."""
    blocks = example_blocks(text)
    same: set[int] = set()
    if baseline_text is not None:
        baseline = example_blocks(baseline_text)
        same = {j for j, i in pair_blocks(baseline, baseline_text, blocks, text).items()
                if text[blocks[j].start:blocks[j].end]
                == baseline_text[baseline[i].start:baseline[i].end]}
    classified: list[tuple[int, dfly_examples.FencedBlock, str]] = []
    for index, block in enumerate(blocks):
        lines = list(block.body)
        commands = block_commands(lines)
        skip = block_skip(commands + block_cli_lines(lines))
        if skip:
            kind = skip[0]
        elif index in same:
            kind = "unchanged"
        elif block_cli_lines(lines) or block_own_session_lines(lines):
            kind = "redis-cli"
        elif not commands:
            kind = "no-commands"
        else:
            kind = "changed"
        classified.append((index + 1, block, kind))
    return classified


def unverified_new_blocks(text: str, baseline_text: str) -> list[dict]:
    """Topology-dependent, push-mode and `$ redis-cli` blocks of `text` that
    `baseline_text` does not have: they are never run, so their output is as
    the LLM wrote it."""
    out: list[dict] = []
    for number, block, kind in classify_blocks(text, baseline_text):
        if (kind in ("topology", "push-mode", "redis-cli")
                and text[block.start:block.end] not in baseline_text):
            first = next((line for line in block.body if line.startswith((PROMPT, CLI_PREFIX))),
                         "")
            command = first[len(PROMPT):] if first.startswith(PROMPT) else first
            out.append({"block": number, "kind": kind, "command": command.strip()})
    return out


def kept_separator_lines(predicted: list[str], actual: list[str]) -> list[str]:
    """The blank and `#` comment lines that end the predicted output of a
    command: the page's spacing and comments before the next command, kept
    when the output is replaced. A `#` line that the actual output also has
    (an INFO section header) is output, not a comment."""
    actual_lines = set(actual)
    start = len(predicted)
    while start and (not predicted[start - 1].strip()
                     or (predicted[start - 1].lstrip().startswith("#")
                         and predicted[start - 1] not in actual_lines)):
        start -= 1
    return predicted[start:]


def observed_replies(observations: list[dict] | None) -> dict[int, list[str]]:
    """{block number: the reply to each `dragonfly>` command} from
    observe_examples(), for the blocks that ran to completion."""
    replies: dict[int, list[str] | None] = {}
    for record in observations or []:
        if record["invocation"].startswith(CLI_PREFIX):
            continue
        number = record["block"]
        if "output" not in record:  # the block was skipped or did not complete
            replies[number] = None
        elif replies.get(number, []) is not None:
            replies.setdefault(number, []).append(record["output"])
    return {number: block for number, block in replies.items() if block is not None}


@dataclass
class OutputChoice:
    """What the page shows under one command of a changed block."""
    command: str
    written: list[str]      # the lines under the command in the updated page
    reply: list[str]        # the server's reply in the verification run
    source: str             # "page": `written` is kept; "server": `reply` is written
    why: str
    difference: str         # dfly_examples.compare() class of `written` against `reply`
    existing: bool          # the command is in the block of the input page
    edited: bool = False    # ... and the update changed the output under it


def choose_block_outputs(examples: list[dfly_examples.Example], replies: list[str],
                         base_examples: list[dfly_examples.Example] | None,
                         base_replies: list[str] | None,
                         earlier_same: bool) -> list[OutputChoice]:
    """For each command of a changed block: keep the output the page shows, or
    write the server's reply.

    `replies` are the server's replies in the verification run. `base_examples`
    is the same block in the input page (None for a new block) and
    `base_replies` what the server replied to it before the update, on another
    server (None when that run did not complete). `earlier_same` says that the
    example blocks before this one did not change.

    A new command gets the server's reply. An existing command keeps its
    output when the output says what the server replies (dfly_examples.compare:
    equal, or another order of a set, quotes, comments, sample values of a
    reply that changes from run to run). Otherwise:

    * an output the update changed is replaced by the reply;
    * an output the update did not touch is replaced only when the update is
      what makes it differ: it said what the server replied before the
      update, the commands before it changed, and it no longer does;
    * an output the update did not touch is kept when the update is not what
      makes it differ: the reply is the same as before the update, nothing
      that runs before the command changed, or the output differed from the
      reply before the update as well (a sample id of another run, an example
      that needs a pause, data of an earlier block, another client).
      examples_check.py reports those. Their commands may hold values of the
      run they were written from (an id that a later XDEL names), so replies
      of this run in their place would not fit the block.

    The reply before the update serves as a second run of the same commands,
    which shows the replies that change from run to run, only where nothing
    that runs before the command changed. A random pick and the replies after
    it in the block are samples in any case. A kept sample can stand next to a
    reply of this run (a new command): the caller reports such blocks."""
    commands = [example.command for example in examples]
    base_commands = [example.command for example in base_examples or []]
    base_of: dict[int, int] = {}
    matcher = difflib.SequenceMatcher(None, base_commands, commands, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            base_of.update({j1 + k: i1 + k for k in range(i2 - i1)})

    def reply_lines(reply: str) -> list[str]:
        return reply.split("\n") if reply else []

    choices: list[OutputChoice] = []
    picks = [dfly_examples.random_reply(command) for command in commands]
    base_picks = [dfly_examples.random_reply(command) for command in base_commands]
    for j, example in enumerate(examples):
        written = list(example.output)
        actual = reply_lines(replies[j])
        i = base_of.get(j)
        if i is None:
            choices.append(OutputChoice(example.command, written, actual, "server",
                                        "new command",
                                        dfly_examples.compare(written, actual, example.command),
                                        existing=False))
            continue
        edited = (dfly_examples.clean(written)
                  != dfly_examples.clean(base_examples[i].output))
        same_prefix = i == j and commands[:j + 1] == base_commands[:j + 1]
        before = base_replies[i] if base_replies is not None else None
        second = before if same_prefix and earlier_same else None
        # A random pick (SPOP, SRANDMEMBER) and what follows it in the block:
        # two runs may agree by chance, so the page's sample is no error.
        random = any(picks[:j + 1])
        difference = dfly_examples.compare(
            written, actual, example.command,
            None if second is None else reply_lines(second), random)
        source, why = "server", ""
        if edited and difference == "bare":
            why = "the update removed the output the page showed"
        elif dfly_examples.is_cosmetic(difference):
            source, why = "page", {
                "same": "equal to the reply",
                "volatile": "sample values of a reply that changes from run to run",
            }.get(difference, f"says what the server replies ({difference})")
        elif edited:
            why = "the changed output does not say what the server replies"
        elif before is not None and before == replies[j]:
            source, why = "page", ("differs from the reply as it did before the update: the "
                                   "reply did not change")
        elif same_prefix and earlier_same:
            source, why = "page", ("differs from the reply as it did before the update: nothing "
                                   "that runs before the command changed")
        elif before is not None and not dfly_examples.is_cosmetic(dfly_examples.compare(
                written, reply_lines(before), example.command, None, any(base_picks[:i + 1]))):
            source, why = "page", ("differed from the reply before the update as well: the "
                                   "update is not what makes it differ")
        else:
            why = ("it said what the server replied before the update and no longer does: "
                   "the commands before it changed" if before is not None else
                   "the commands before it changed and the output does not match the reply")
        choices.append(OutputChoice(example.command, written, actual, source, why, difference,
                                    existing=True, edited=edited))
    return choices


def verify_and_substitute_examples(
    text: str, session: DockerSession, baseline_text: str | None = None,
    observations: list[dict] | None = None, decisions: list[dict] | None = None,
) -> tuple[str, list[dict], list[str]]:
    """Run every changed or new example block (example_blocks) in Docker and
    make its outputs say what the server replies. Returns (new_text, errors,
    notes).

    Each block runs in ONE redis-cli session that starts with `FLUSHALL`:
    keys never leak from one block into the next, and connection state
    (SELECT, AUTH, HELLO 3, MULTI/EXEC, CLIENT settings) carries from line to
    line inside a block, as for a reader who types the block into redis-cli.
    Server state that FLUSHALL keeps (ACL users, CONFIG SET, scripts) carries
    into later blocks, as for that reader: unchanged blocks before the last
    changed one are replayed in page order for it, and their text is kept.
    Give a session whose server has not run this page's examples yet.

    Blocks that `baseline_text` has too (pair_blocks) are preserved to avoid
    churn from dynamic values and nondeterministic reply ordering. Blocks
    containing topology-dependent commands are also preserved verbatim: a
    single container cannot authoritatively verify replication, failover, or
    native-cluster output. So are blocks with SUBSCRIBE, PSUBSCRIBE,
    SSUBSCRIBE or MONITOR, which never return.

    In a changed block a new command gets the server's reply. An existing
    command keeps the output the page shows, unless that output does not say
    what the server replies and the update changed it, or it said what the
    server replied before the update and the commands before it changed
    (choose_block_outputs). `observations` are the records
    observe_examples() made of `baseline_text` before the update; without
    them fewer outputs can be kept. Without `baseline_text` every command is
    new. Where a reply is written, the blank and `#` comment lines that end
    the output it replaces (spacing and comments before the next command)
    are kept. The fences and the indentation of a block stay as written.

    `errors` lists the server errors (or redis-cli's parse error) the page
    shows as output, as {block, command, reply}, `block` being the 1-based
    number of the example block. Those replies are still written: a page may
    document an error case. `notes` is a flat list of human-readable strings.
    `decisions`, when given, receives one record per command of a changed
    block: {block, command, source, why, difference, existing, edited,
    written, reply}.

    Raises ExampleRunError when a changed block does not complete or cannot
    be trusted (timeout, a reply marker that never came, FLUSHALL refused, a
    lost connection), and DockerTimeout when the host-side limit fires: the
    caller must not write the page.
    """
    errors: list[dict] = []
    notes: list[str] = []
    out_parts: list[str] = []
    last_pos = 0
    invocation_count = 0
    block_count = 0
    written_new = replaced = kept_different = 0
    kept = {"topology": 0, "push-mode": 0, "redis-cli": 0}
    new_kept: list[int] = []
    unchanged_block_count = 0
    replayed = 0
    replay_failures: list[str] = []
    blocks = classify_blocks(text, baseline_text)
    last_changed = max((number for number, _block, kind in blocks if kind == "changed"),
                       default=0)
    baseline = example_blocks(baseline_text) if baseline_text is not None else []
    pairs = (pair_blocks(baseline, baseline_text, [block for _n, block, _k in blocks], text)
             if baseline_text is not None else {})
    before_update = observed_replies(observations)
    block_texts = [text[block.start:block.end] for _n, block, _k in blocks]
    baseline_texts = [baseline_text[block.start:block.end] for block in baseline]

    for number, block, kind in blocks:
        out_parts.append(text[last_pos:block.start])
        last_pos = block.end
        written_block = text[block.start:block.end]
        lines = list(block.body)
        commands = block_commands(lines)
        if kind != "changed":
            out_parts.append(written_block)
            if kind in kept:
                kept[kind] += 1
                if baseline_text is not None and written_block not in baseline_text:
                    new_kept.append(number)
            elif kind == "unchanged":
                unchanged_block_count += 1
                if commands and number < last_changed:
                    replay = run_example_block(session, commands)
                    replayed += 1
                    if replay.failure:
                        replay_failures.append(f"block {number}: {replay.failure}")
            continue

        block_count += 1
        block_run = run_example_block(session, commands)
        if block_run.failure:
            line_no = text.count("\n", 0, block.start) + 1
            raise ExampleRunError(f"example block {number} (line {line_no}, first command "
                                  f"`{commands[0]}`): {block_run.failure}")
        preamble, examples = dfly_examples.block_examples(lines)
        base_index = pairs.get(number - 1)
        base_examples = base_replies = None
        if base_index is not None:
            base_examples = dfly_examples.block_examples(baseline[base_index].body)[1]
            base_replies = before_update.get(base_index + 1)
            if base_replies is not None and len(base_replies) != len(base_examples):
                base_replies = None
        choices = choose_block_outputs(
            examples, block_run.outputs, base_examples, base_replies,
            earlier_same=(base_index is not None
                          and block_texts[:number - 1] == baseline_texts[:base_index]))
        rebuilt = list(preamble)
        for example, choice in zip(examples, choices):
            rebuilt.append(lines[example.index])
            invocation_count += 1
            if choice.source == "page":
                rebuilt.extend(choice.written)
                differs = not dfly_examples.is_cosmetic(choice.difference)
                kept_different += differs
                shows_reply = not differs and choice.difference != "bare"
            else:
                rebuilt.extend(choice.reply)
                rebuilt.extend(kept_separator_lines(choice.written, choice.reply))
                written_new += not choice.existing
                replaced += choice.existing
                shows_reply = True
            reply = error_reply("\n".join(choice.reply))
            if reply and shows_reply:
                errors.append({"block": number, "command": choice.command, "reply": reply})
            if decisions is not None:
                decisions.append({
                    "block": number, "command": choice.command, "source": choice.source,
                    "why": choice.why, "difference": choice.difference,
                    "existing": choice.existing, "edited": choice.edited,
                    "written": dfly_examples.clean(choice.written),
                    "reply": dfly_examples.clean(choice.reply)})
        out_parts.append(block.render(rebuilt))

    out_parts.append(text[last_pos:])
    new_text = "".join(out_parts)

    if invocation_count:
        notes.append(
            f"verified {invocation_count} `dragonfly>` invocation(s) in "
            f"{block_count} block(s), one redis-cli session per block (FLUSHALL first)"
            + (f"; {len(errors)} error repl(ies)" if errors else "")
        )
        if baseline_text is not None:
            notes.append(
                f"wrote the server's reply under {written_new} new command(s) and in place "
                f"of {replaced} existing output(s); kept the other "
                f"{invocation_count - written_new - replaced} output(s) as written"
                + (f", {kept_different} of them differ from the reply as they did before "
                   "the update" if kept_different else "")
            )
    if replayed:
        notes.append(
            f"replayed {replayed} unchanged block(s) before the changed ones, in page "
            "order, for the server state they leave (ACL users, CONFIG, scripts); "
            "their text is kept"
        )
    if replay_failures:
        notes.append("replayed unchanged block(s) that did not complete (their text is "
                     "kept): " + "; ".join(replay_failures))
    if kept["topology"]:
        notes.append(
            f"preserved {kept['topology']} topology-dependent example block(s) "
            "without standalone output substitution"
        )
    if kept["push-mode"]:
        notes.append(
            f"preserved {kept['push-mode']} push-mode example block(s) (SUBSCRIBE, "
            "PSUBSCRIBE, SSUBSCRIBE or MONITOR never return in a redis-cli session); "
            "their output is as written"
        )
    if kept["redis-cli"]:
        notes.append(
            f"preserved {kept['redis-cli']} new or changed example block(s) with "
            "`$ redis-cli` or other shell lines as written: the verifier does not run them"
        )
    if new_kept:
        notes.append(
            f"{len(new_kept)} of the topology-dependent, push-mode or `$ redis-cli` "
            f"block(s) are not in "
            f"the input page (block(s) {', '.join(map(str, new_kept))}): they were not "
            "run, so their output is the LLM's prediction"
        )
    if unchanged_block_count:
        notes.append(
            f"preserved {unchanged_block_count} unchanged example block(s) "
            "without dynamic-output churn"
        )
    return new_text, errors, notes


# --- Sibling style reference ------------------------------------------------

_EXCLUDE_SIBLING_NAMES = frozenset({
    "index.md", "_category_.md", "README.md",
})


def pick_sibling_style_reference(file_rel: str) -> tuple[str, str] | None:
    """Pick a sibling page in the same directory to act as a visual style
    template. We prefer the shortest sibling that has H2 sections — short
    pages are cleaner templates and less likely to drown the prompt.
    Returns (relative_path, full_text) or None if no sibling fits."""
    target = (REPO_ROOT / file_rel).resolve()
    parent = target.parent
    candidates: list[tuple[int, Path, str]] = []
    for f in parent.glob("*.md"):
        if f == target or f.name in _EXCLUDE_SIBLING_NAMES:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        if len(text) < 200:
            continue
        if "\n## " not in text:
            continue
        candidates.append((len(text), f, text))
    if not candidates:
        return None
    candidates.sort()
    _, path, text = candidates[0]
    if len(text) > 4000:
        text = text[:4000] + "\n\n<!-- (sibling truncated for brevity) -->\n"
    return str(path.relative_to(REPO_ROOT)), text


# --- Phase 2: Update each file ----------------------------------------------

UPDATE_SYSTEM = """\
You are updating a single Dragonfly DB documentation page so that it matches
the current state of the source code. Strict rules — violations make the
page unusable:

1. Only assert facts that are supported by the inputs you receive (the
   current page, the source code excerpts, the Docker-verified examples,
   the runtime facts, and the diff_context if provided). Never invent
   options, return shapes, behaviors, complexities, or anything else.
2. **Do NOT modify, remove or add a `**Time complexity:**` statement** (the
   line and the lines that continue it). The caller keeps the page's text.
   If the source proves the stated complexity wrong, leave the statement as
   it is and say so in `notes`, with the evidence: a person decides.
3. Every example shown as a `dragonfly>` interaction inside a fenced code
   block (existing or new) is normally run in Docker by the caller AFTER you
   produce the markdown, and the caller makes the output under each eligible
   `dragonfly>` line say what the server replied:
     * under a NEW `dragonfly>` line it writes the server's reply, whatever
       you wrote there;
     * an existing output that you CHANGE stays as you wrote it when it says
       what the server replies, and is replaced by the reply when it does not;
     * an existing output that you do NOT touch is kept as it is. The caller
       does not refresh it. So correct an existing output only where
       docker_example_observations shows that it is wrong, and leave every
       other output byte-identical: its comments, its sample ids, timestamps
       and random picks, and the order in which it lists a set or a hash are
       not errors.

   Commands whose output depends on replication, failover, native-cluster
   configuration, or another remote node are intentionally NOT executed in the
   standalone verification container. Neither are blocks with SUBSCRIBE,
   PSUBSCRIBE, SSUBSCRIBE or MONITOR: they never return in a redis-cli
   session. Their input records have `skipped: true`. Preserve such existing
   blocks byte-for-byte: command lines, output, comments, and explanatory
   prose. A response from an unconfigured or emulated standalone instance is
   never evidence that a curated replica or cluster example is wrong.

   Output order for map-like or shard-aggregated replies can be nondeterministic.
   Do not rewrite an existing example merely to match a different valid ordering
   or another run's dynamic values.

   The caller runs each such block in ONE redis-cli session that
   starts with `FLUSHALL`, so each block starts from a clean keyspace —
   prior examples never leak into the next one. Within a block the
   connection persists: keys, SELECT, AUTH, HELLO 3, MULTI/EXEC and CLIENT
   settings carry from one `dragonfly>` line to the next, so `SET k 1`
   followed by `GET k` works as a chain. Keys and connection state do not
   carry into the next block. Server state that FLUSHALL keeps (ACL users,
   CONFIG SET values, loaded scripts) does, in page order, as for a reader
   who runs the blocks one after another: a block that re-creates an ACL
   user an earlier block made modifies that user.

   In docker_example_observations, `error_reply: true` marks a server error
   reply. The caller writes such replies into the page as the example
   output, so a block should only produce an error where the page means to
   show one. Records with `not_run: true` and a `failure` are commands the
   caller could not complete or trust (no reply within 30 s, a reply
   redis-cli cannot parse, a lost connection, or a FLUSHALL the server
   refused); they say nothing about server behavior. A changed or new
   block that does not complete makes the caller reject the whole page, so
   never write a blocking command (BLPOP, BRPOP, BLMOVE, XREAD BLOCK, ...
   with timeout 0) that waits for data no earlier line of the same block
   provides, a command that closes the block's own connection (QUIT, or
   CLIENT KILL matching it), or a command that makes the server refuse the
   next block's FLUSHALL (requirepass, or turning the default user off).

   Rules:
     * Place new examples in their natural place — inside the page's
       existing `## Examples` (or equivalent) section, beside related
       existing examples. NEVER append a new fenced block at the bottom
       of the page just to host a new example — that changes the page
       structure.
     * Each block should be SELF-CONTAINED. If demonstrating a command
       requires keys / streams / sets to already exist, include the
       setup commands at the top of the same block (e.g. write
       `dragonfly> RPUSH mylist a b c` before `dragonfly> LRANGE mylist 0 -1`).
       Extending an example with a few setup lines so the reader sees a
       meaningful result is encouraged.
     * For existing examples, you may keep them as-is or extend them
       with setup lines to make them clearer. The caller runs every
       eligible invocation either way.
     * Do not invent commands you cannot justify from the source or
       runtime facts.
4. **Do NOT modify, remove or add a `**ACL categor(y|ies):**` line**,
   including qualified variants such as
   `**ACL categories (Dragonfly v2.0.2):**`. That metadata is owned by a
   separate tool (`acl_sync.py`). Leave every such line byte-identical to
   what is in the input page — same prefix (with or without leading dash),
   same label, same category list, same order — and do not add one to a
   page that has none.
5. **Do NOT change the page structure.** Keep every existing section in
   its current position. Do not add new top-level (`##`) sections that
   the input page does not already have. Do not move examples or any
   content between sections. Do not split or merge sections. Change
   CONTENT inside existing sections only.
6. Preserve the page's frontmatter, `import PageTitle from ...` line,
   and the `<PageTitle ...>` tag verbatim — they are required by the
   site build.
7. Preserve any human-written context that the source/Docker cannot
   refute. If you cannot verify a claim and cannot disprove it, leave it
   unchanged.
8. Match the **existing visual style** of the page EXACTLY. The reader
   must not be able to tell the page was edited just by looking at the
   formatting. Specifically, do NOT change:
     * heading levels or section hierarchy
     * whether the metadata block uses bullets (`- **Time complexity:**`)
       or plain (`**Time complexity:**`)
     * how parameters are introduced (plain bullets vs
       `<details><summary>` blocks)
     * how examples are framed (with/without intro paragraph,
       single-block vs per-step)
     * link style (relative vs absolute, with/without titles)
     * paragraph break conventions, list bullet character
   You will receive a `sibling_style_reference` — another page from the
   same category — purely as a style template. Match its conventions
   when the input page has gaps. Never introduce a new style that
   would make this page look different from its siblings. Change
   CONTENT, not FORM.
9. Cross-page link lists must already be at the END of the page if the
   input has them. Do not move existing inline links into a list at the
   end. Do not introduce a new "See also" section if the input does not
   have one.
10. Never write a bare `<placeholder>` token (e.g. `<key>`, `<pattern>`,
    `<sha1>`) outside a fenced ``` ... ``` code block. Docusaurus parses
    prose as MDX 3 and treats `<key>` as an unclosed JSX tag — the build
    WILL fail. In prose, use inline code (`` `<key>` ``) or plain words
    ("the key"). Standard HTML elements like `<details>`, `<summary>`,
    `<code>`, `<b>` ARE allowed in prose because MDX recognizes them.
11. If the source code, runtime facts, and Docker-verified examples all
    confirm what the page already says, output the markdown BYTE-IDENTICAL
    to the input. Do not rewrite for style; do not paraphrase; do not
    add or remove blank lines that were already there. The caller skips
    the disk write when the output equals the input — saving a no-op
    edit. If you say in your `notes` that the output is byte-identical
    to the input, then the markdown field MUST actually be byte-identical
    — it is checked.
12. NEVER reply with a placeholder like `...`, `TBD`, "see input", or
    "unchanged from above" inside the `markdown` field. The `markdown`
    field MUST contain the FULL page content, every line. The caller
    rejects any output that is shorter than half of the input or that
    is just an ellipsis — and treats that as a hard failure that
    prevents the file from being written.

If `diff_context` is present in your input it tells you which source
commits motivated this update — focus the edit on what those commits
changed. If `diff_context` is absent (e.g. this file came from a manual
override), perform a full review against the current source state
without assuming which areas need attention. If `update_reason` is present
it says what a person or a check found wrong on the page: look at that
first, and change the page only where the other inputs confirm it.

Output JSON only. The first character must be `{` and the last must be `}`.
No preamble, no markdown fences around the JSON, no explanation.

Schema:

  { "markdown": "<full updated page content>",
    "notes":    ["<short bullet about a decision>", ...] }

The caller runs every eligible `dragonfly>` invocation in your `markdown`
in a Docker container. Topology-dependent and push-mode blocks are preserved
instead. You do not have to predict the output of a new line: the caller
writes the server's reply there. You DO have to put each example in the
correct section (no appending blocks just to host examples).
"""

UPDATE_SCHEMA = strict_object_schema({
    "markdown": {"type": "string"},
    "notes": {"type": "array", "items": {"type": "string"}},
})


def update_reasons(entry: dict) -> list[str]:
    """Why a plan entry is in the plan, as far as its diff_context does not say
    it: the reason given with --also-update, and the `reason` of an entry that
    was written or changed by hand (its diff_context is absent or carries
    another text)."""
    context = entry.get("diff_context") or {}
    reasons: list[str] = []
    for reason in (entry.get("manual_reason"), entry.get("reason")):
        reason = (reason or "").strip()
        if (reason and reason != MANUAL_REASON and reason not in reasons
                and reason != context.get("discovery_reason")):
            reasons.append(reason)
    return reasons


def build_update_user_text(
    file_rel: str,
    page_text: str,
    handler_info: dict | None,
    facts_entry: dict | None,
    acl_categories: list[str],
    docker_examples: list[dict],
    sibling_style: tuple[str, str] | None = None,
    diff_context: dict | None = None,
    reasons: list[str] | None = None,
) -> str:
    parts = [
        f"=== file_path ===\n{file_rel}",
        "",
        "=== current_page ===",
        page_text,
        "",
    ]
    if reasons:
        parts += [
            "=== update_reason (why a person or a check put this page in the plan; a lead "
            "to verify against the other inputs, not a fact to copy) ===",
            "\n".join(reasons),
            "",
        ]
    if diff_context is not None:
        parts += [
            "=== diff_context (commits between the two tags that motivated "
            "this update — focus your edit on what they changed) ===",
            json.dumps(diff_context, indent=2, ensure_ascii=False),
            "",
        ]
    else:
        parts += [
            "=== diff_context ===",
            "(absent — this file came from a manual override; review the "
            "current source state generally without assuming a focus area)",
            "",
        ]
    if sibling_style is not None:
        sib_path, sib_text = sibling_style
        parts += [
            "=== sibling_style_reference (do NOT copy content; only mirror "
            "formatting / structure conventions) ===",
            f"path: {sib_path}",
            sib_text,
            "",
        ]
    if handler_info:
        parts += [
            "=== source_handler (current state at the new tag) ===",
            f"file: {handler_info['file']}",
            f"registration_line: {handler_info['registration_line']}",
            f"function: {handler_info['handler_function']}",
            "body:",
            handler_info["handler_body"],
            "",
        ]
    if facts_entry:
        parts += [
            "=== runtime_facts (COMMAND output) ===",
            json.dumps(facts_entry, indent=2),
            "",
        ]
    if acl_categories:
        parts += [
            "=== acl_categories (informational only — DO NOT modify the "
            "ACL line in the page; this is owned by acl_sync.py) ===",
            ", ".join(sorted(acl_categories)),
            "",
        ]
    parts += [
        "=== docker_example_observations (one redis-cli session per example block, "
        "FLUSHALL first; topology-dependent and push-mode blocks are skipped) ===",
        json.dumps(docker_examples, indent=2, ensure_ascii=False),
        "",
        "=== task ===",
        "Produce the JSON {markdown, notes}. JSON only.",
    ]
    return "\n".join(parts)


def retry_section(errors: list[str]) -> str:
    """The part of the second update prompt that names what was wrong with the
    first answer; empty for the first prompt."""
    if not errors:
        return ""
    return "\n".join([
        "",
        "",
        "=== previous_answer_rejected ===",
        "Your previous answer for this page was rejected by the caller's checks and was "
        "not written:",
        *[f"- {error}" for error in errors],
        "Produce the page again from the inputs above without these errors. Keep every "
        "existing example command line exactly as it is. If an existing command is wrong "
        "for this server (the observations show an error reply), still keep the line and "
        "its output unchanged and describe the problem in `notes`: a person decides how "
        "the example changes.",
    ])


def needs_emulated_cluster(handler_info: dict | None, command: str | None) -> bool:
    if command and command.split()[0] in {"CLUSTER", "READONLY", "READWRITE",
                                           "DFLYCLUSTER"}:
        return True
    if handler_info and "cluster_family.cc" in handler_info.get("file", ""):
        return True
    return False


def page_command_resolution(rel: str, command: str | None, facts: dict) -> acl_model.Resolution:
    """How the server resolves the command a command-reference page documents,
    the way acl_sync.py does (acl_model.resolve): the command's own entry, an
    ACL-only subcommand entry such as `CLIENT|KILL`, or the container's entry.
    `categories` is None when the page documents no server command. Pages
    outside docs/command-reference/ never do: an H1 such as "Cluster Mode" would
    resolve to CLUSTER."""
    if not command or not rel.startswith("docs/command-reference/"):
        return acl_model.Resolution(None, "none", None)
    return acl_model.resolve(command, acl_model.command_acl_view(facts),
                             acl_model.server_commands(facts))


def save_debug_markdown(kind: str, rel: str, markdown: str) -> str:
    """Save LLM markdown that was not written to the page; returns its path."""
    LLM_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug = re.sub(r"[^a-z0-9]+", "_", rel.lower())[:60]
    debug = LLM_DEBUG_DIR / f"{kind}_{slug}_{ts}.md"
    debug.write_text(markdown, encoding="utf-8")
    try:
        return str(debug.relative_to(REPO_ROOT))
    except ValueError:
        return str(debug)


def update_one_file(
    entry: dict,
    after_tag: str,
    facts: dict,
    src: Path,
    dry_run: bool,
) -> dict:
    """Update one file. Returns a result record."""
    result: dict = {
        "path": entry.get("path"),
        "status": "pending",
        "reason_input": entry.get("reason", ""),
        "notes": [],
    }
    try:
        rel = normalize_doc_path(entry.get("path"))
    except ValueError as e:
        result["status"] = "failed"
        result["error"] = str(e)
        return result
    result["path"] = rel
    abs_path = REPO_ROOT / rel
    if rel in OWNED_PAGES:
        result["status"] = "skipped"
        result["error"] = f"owned by {OWNED_PAGES[rel]}; docs_sync does not edit it"
        return result
    if not abs_path.exists():
        result["status"] = "missing"
        result["error"] = f"file not found: {rel}"
        return result

    page_text = abs_path.read_text(encoding="utf-8")
    h1 = extract_h1(page_text)
    command = h1.upper() if h1 else None
    resolution = page_command_resolution(rel, command, facts)
    documents_command = resolution.categories is not None
    handler_info = None
    if command and (documents_command or not dry_run):
        handler_info = find_command_handler_source(src, command)
    if documents_command and handler_info is None:
        # The LLM would rewrite the page of a server command without seeing the
        # command's code. A dry run reports it too.
        result["status"] = "failed"
        result["error"] = (
            f"handler source of {command} not found in {src}; the page was not sent to "
            "OpenAI. Dragonfly registers or defines the command in a way "
            "tools/docsync/dfly_registry.py does not read"
        )
        return result
    if dry_run:
        result["status"] = "skipped"
        result["notes"].append("dry-run: not sent to OpenAI, not written")
        return result

    facts_entry = facts.get("data", {}).get("commands", {}).get(command)
    acl_cats = resolution.categories or []

    invocations = extract_redis_invocations(page_text)
    docker_examples: list[dict] = []
    session = None
    client = None
    is_command_page = bool(facts_entry)
    needs_docker = bool(invocations) or is_command_page
    emu = needs_emulated_cluster(handler_info, command)
    observed = False

    try:
        if needs_docker:
            try:
                session = boot_docker(after_tag, emulated_cluster=emu)
            except Exception as e:
                # Without a server the LLM's predicted example output would be
                # written unverified, so do not update the page at all.
                result["status"] = "failed"
                result["error"] = f"docker boot failed: {error_detail(e)}"
                return result
        if session and invocations:
            observed = True
            try:
                docker_examples, observe_notes = observe_examples(session, page_text)
            except DockerTimeout as e:
                result["status"] = "failed"
                result["error"] = (f"running the page's current examples failed: {e}; "
                                   "the page was not sent to OpenAI")
                return result
            result["notes"].extend(observe_notes)

        if not os.getenv("OPENAI_API_KEY"):
            result["status"] = "skipped"
            result["error"] = "OPENAI_API_KEY not set"
            return result
        try:
            client = create_client()
        except RuntimeError as exc:
            result["status"] = "skipped"
            result["error"] = str(exc)
            return result
        sibling_style = pick_sibling_style_reference(rel)
        if sibling_style:
            result["notes"].append(
                f"using sibling style reference: {sibling_style[0]}"
            )
        diff_context = entry.get("diff_context")
        if diff_context:
            result["notes"].append(
                f"using diff_context ({len(diff_context.get('commits_per_file', []))} "
                f"related source file(s))"
            )
        reasons = update_reasons(entry)
        if reasons:
            result["notes"].append("the plan's reason for this page was sent to the LLM")
        user_text = build_update_user_text(
            rel, page_text, handler_info, facts_entry, acl_cats,
            docker_examples, sibling_style, diff_context, reasons,
        )
        rejected: list[str] = []
        for attempt in (1, 2):
            print(f"  -> {rel}: calling OpenAI ({UPDATE_MODEL})"
                  + (", second attempt" if rejected else "") + "...")
            parsed, usage = call_llm_streaming(
                client, UPDATE_SYSTEM, user_text + retry_section(rejected),
                UPDATE_MAX_TOKENS, UPDATE_MODEL, "docs_update", UPDATE_SCHEMA,
            )
            print(f"     tokens: in={usage['input_tokens']} "
                  f"out={usage['output_tokens']} "
                  f"reasoning={usage['reasoning_tokens']}")
            new_md = parsed.get("markdown", "")
            notes = parsed.get("notes", []) or []

            if not new_md.strip():
                result["notes"].extend(notes)
                result["status"] = "failed"
                result["error"] = "LLM returned empty markdown"
                return result

            # Nothing the LLM receives can verify a complexity: the page's
            # statement stays, the proposal is reported.
            new_md, complexity = restore_time_complexity(page_text, new_md)

            # Structural validation — catches catastrophic LLM failures like
            # returning `...`, truncating mid-document, or losing required
            # structure. Run BEFORE Docker verification because we don't want
            # to spend Docker time on garbage output.
            struct_errors = validate_update_output(page_text, new_md)
            if not struct_errors:
                break
            debug = save_debug_markdown(
                "docs_sync_rejected" if attempt == 1 else "docs_sync_rejected_retry", rel,
                parsed.get("markdown", ""))
            if attempt == 2:
                result["notes"].extend(notes)
                result["status"] = "failed"
                result["error"] = (
                    f"structural validation failed: {struct_errors}; "
                    f"raw LLM markdown saved to {debug}; the first answer was rejected "
                    f"too: {rejected}"
                )
                return result
            # One more attempt with the errors: an answer that breaks one rule
            # (an example command that is wrong on the server was replaced) is
            # otherwise the loss of every other correct change to the page.
            rejected = struct_errors
            result["notes"].append(
                f"the first LLM answer failed structural validation ({struct_errors}); raw "
                f"markdown saved to {debug}; asked again with these errors")
        result["notes"].extend(notes)
        if complexity:
            result["time_complexity_proposals"] = complexity
            result["notes"].append(
                f"the LLM rewrote {len(complexity)} Time complexity statement(s); the page's "
                "text was kept, the proposal is in time_complexity_proposals")

        # Verify changed and new eligible examples in the LLM's markdown by
        # running them in Docker and substituting the actual output. Unchanged,
        # topology-dependent and push-mode blocks are preserved to avoid false
        # churn. A block that does not complete leaves its output unknown, so
        # the page is not written (as for a container that does not boot).
        unverified = unverified_new_blocks(new_md, page_text)
        if unverified:
            result["unverified_blocks"] = unverified
        if (session is None or observed) and any(
                kind == "changed" for _n, _m, kind in classify_blocks(new_md, page_text)):
            # The pre-LLM pass ran every current example on this server, and
            # FLUSHALL keeps what they left (ACL users, CONFIG SET, scripts):
            # a changed block would see state from examples after it. Verify
            # on a fresh server; earlier blocks are replayed in page order. A
            # page that had no examples and no container gets one here, so
            # examples the LLM added are verified too.
            if session:
                kill_docker(session)
                session = None
            try:
                session = boot_docker(after_tag, emulated_cluster=emu)
            except Exception as e:
                debug = save_debug_markdown("docs_sync_unverified", rel, new_md)
                result["status"] = "failed"
                result["error"] = (f"docker boot for example verification failed: "
                                   f"{error_detail(e)}; the page was not written; raw LLM "
                                   f"markdown saved to {debug}")
                return result
        if session:
            decisions: list[dict] = []
            try:
                new_md, exec_errors, exec_notes = verify_and_substitute_examples(
                    new_md, session, baseline_text=page_text,
                    observations=docker_examples, decisions=decisions,
                )
            except (ExampleRunError, DockerTimeout) as e:
                debug = save_debug_markdown("docs_sync_unverified", rel, new_md)
                result["status"] = "failed"
                result["error"] = (f"example verification failed: {e}; the page was not "
                                   f"written; raw LLM markdown saved to {debug}")
                result["notes"].append(f"example block did not complete: {e}")
                return result
            result["notes"].extend(exec_notes)
            replaced = [{"block": d["block"], "command": d["command"], "was": d["written"],
                         "now": d["reply"], "why": d["why"]}
                        for d in decisions if d["source"] == "server" and d["existing"]]
            if replaced:
                result["rewritten_examples"] = replaced
            differing = [{"block": d["block"], "command": d["command"], "page": d["written"],
                          "reply": d["reply"], "difference": d["difference"], "why": d["why"]}
                         for d in decisions if d["source"] == "page"
                         and not dfly_examples.is_cosmetic(d["difference"])]
            if differing:
                result["example_differences"] = differing
            # A sample of an earlier run (an id, a random pick) that stays next to
            # a reply of this run: the two may not fit together.
            from_this_run = {d["block"] for d in decisions if d["source"] == "server"}
            samples = [{"block": d["block"], "command": d["command"], "page": d["written"],
                        "reply": d["reply"]}
                       for d in decisions if d["source"] == "page"
                       and d["difference"] == "volatile" and d["block"] in from_this_run]
            if samples:
                result["sample_outputs"] = samples
            if exec_errors:
                result["example_errors"] = exec_errors
                result["notes"].append(
                    f"{len(exec_errors)} example repl(ies) are errors and were written "
                    f"into the page as the example output: "
                    + "; ".join(f"block {e['block']}: {e['command']} -> {e['reply']}"
                                for e in exec_errors[:5])
                    + ("; ..." if len(exec_errors) > 5 else "")
                )

        # MDX safety: wrap bare `<placeholder>` tokens, convert indented
        # code-with-placeholders to fenced text blocks.
        safe_md = fix_mdx_jsx_unsafe(new_md)
        if safe_md != new_md:
            result["notes"].append(
                "applied MDX safety pass (wrapped placeholders / "
                "fenced indented blocks)"
            )
            new_md = safe_md

        gone = removed_prose(page_text, new_md)
        if gone:
            result["removed_text"] = gone
            result["notes"].append(f"{len(gone)} line(s) of existing prose were removed or "
                                   f"rewritten; check each against the source")

        # No-change-skip: if the final markdown equals the input — exactly
        # or after stripping cosmetic-only differences (trailing spaces,
        # collapsed blank-line runs) — the page already matches reality.
        # Do not write a no-op edit, the git diff would be pure noise.
        if new_md == page_text:
            result["status"] = "unchanged"
            result["notes"].append(
                "page already matches source/Docker — no write performed"
            )
            return result
        if normalize_for_compare(new_md) == normalize_for_compare(page_text):
            result["status"] = "unchanged"
            result["notes"].append(
                "page differs from input only in whitespace — no write performed"
            )
            return result

        abs_path.write_text(new_md, encoding="utf-8")
        result["status"] = "updated"
    finally:
        if client:
            client.close()
        if session:
            kill_docker(session)
    return result


def update_phase(plan: dict, after_tag: str, skip_pull: bool, dry_run: bool,
                 filter_glob: str = "") -> list[dict]:
    print(f"\n[Phase 2] Update {len(plan['files_to_update'])} file(s) "
          f"against tag {after_tag}")
    source_commit = ensure_dragonfly_checkout(after_tag)
    src = DRAGONFLY_CHECKOUT
    planned = plan.get("after_commit")
    if planned is None:
        print("  WARNING: plan records no after_commit (made before commit tracking); "
              f"cannot verify it was discovered at {after_tag}'s current commit",
              file=sys.stderr)
    elif planned != source_commit:
        raise RuntimeError(
            f"plan was discovered at {after_tag} @ {dfly_refs.short(planned)}, but "
            f"{after_tag} is now {dfly_refs.short(source_commit)}; the tag moved, "
            f"so re-run discover"
        )
    if plan.get("before_commit") and plan.get("before"):
        before_now = resolve_before(plan["before"])
        if before_now != plan["before_commit"]:
            raise RuntimeError(
                f"plan was discovered from {plan['before']} @ "
                f"{dfly_refs.short(plan['before_commit'])}, but {plan['before']} is now "
                f"{dfly_refs.short(before_now)}; the tag moved, so re-run discover"
            )

    # Source, image and facts must all come from the tag's current commit.
    image_ref = f"{DRAGONFLY_IMAGE}:{after_tag}"
    if not skip_pull:
        dfly_refs.docker_pull(image_ref)
    version, image_commit = dfly_refs.image_version(image_ref)
    print(f"  image: {version}")
    if not image_commit:
        raise RuntimeError(f"`dragonfly --version` in {image_ref} has no build commit SHA "
                           f"({version}); cannot verify it is {after_tag}")
    facts = dfly_refs.load_facts(after_tag, FACTS_DIR, image_ref,
                                 skip_pull=True, refresh=False)
    dfly_refs.check_same_commit(after_tag, source=source_commit, image=image_commit,
                                facts=dfly_refs.facts_commit(facts))
    try:
        acl_model.command_acl_view(facts)  # pages read their ACL categories from it
    except acl_model.FactsError as e:
        raise RuntimeError(f"facts for {after_tag}: {e}") from None
    commands = acl_model.server_commands(facts)
    if commands:
        missing = commands_without_handler_source(src, commands)
        print(f"  handler source: found for {len(commands) - len(missing)} of "
              f"{len(commands)} server commands")
        if missing:
            print(f"  WARNING: no handler source for {', '.join(missing)}; the pages that "
                  "document them will fail. Dragonfly registers or defines them in a way "
                  "tools/docsync/dfly_registry.py does not read", file=sys.stderr)

    results: list[dict] = []
    entries = []
    for e in plan["files_to_update"]:
        try:
            e = {**e, "path": normalize_doc_path(e.get("path"))}
        except ValueError:
            entries.append(e)  # invalid path: update_one_file reports it as failed
            continue
        if matches_filter(e["path"], filter_glob):
            entries.append(e)
    for entry in entries:
        try:
            results.append(update_one_file(
                entry, after_tag, facts, src, dry_run,
            ))
        except Exception as e:
            results.append({
                "path": entry["path"],
                "status": "error",
                "error": str(e),
                "notes": [],
            })
    return results


# --- Main --------------------------------------------------------------------

def error_detail(e: Exception) -> str:
    if isinstance(e, subprocess.CalledProcessError):
        return f"{' '.join(e.cmd)} failed: {(e.stderr or '').strip()}"
    return str(e)


def parse_also_update(path: Path | None) -> list[tuple[str, str]]:
    """(page, reason) per line of an --also-update file: the page path, then
    optionally whitespace and why the page needs an update (the update LLM
    reads it). Blank lines and `#` lines are skipped."""
    if not path:
        return []
    out: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        page, _, reason = s.partition("\t") if "\t" in s else s.partition(" ")
        out.append((page.strip(), reason.strip()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--before", help="Older Dragonfly tag.")
    ap.add_argument("--after", help="Newer Dragonfly tag.")
    ap.add_argument("--also-update", type=Path,
                    help="Text file with paths to force-include in the plan, one per "
                         "line. Text after the path is the reason, which the update LLM "
                         "reads (examples_check.py --also-update-out writes such a file).")
    ap.add_argument("--filter", default="",
                    help="Glob to limit which md files are processed "
                         "(docs/command-reference/strings/* or command-reference/strings/*).")
    ap.add_argument("--discover-only", action="store_true",
                    help="Run Phase 1 only; print the plan and exit.")
    ap.add_argument("--update-only-from", type=Path,
                    help="Skip Phase 1; load this saved plan JSON and run "
                         "Phase 2 against it.")
    ap.add_argument("--skip-pull", action="store_true",
                    help="Skip docker pull for the Dragonfly image.")
    ap.add_argument("--dry-run", action="store_true",
                    help="Run the checks (tags, image, facts) and list the pages without "
                         "calling OpenAI or writing pages, plans or results. The checks may "
                         "still check out the source, pull the image and capture facts.")
    args = ap.parse_args()

    if args.update_only_from:
        plan = json.loads(args.update_only_from.read_text(encoding="utf-8"))
        plan["_plan_path"] = str(args.update_only_from.resolve()
                                 .relative_to(REPO_ROOT))
        after_tag = plan.get("after") or args.after
        if not after_tag:
            ap.error("--update-only-from plan has no `after` tag and "
                     "--after not given")
    else:
        if not args.before or not args.after:
            ap.error("--before and --after are required (unless "
                     "--update-only-from is used)")
        also = parse_also_update(args.also_update)
        try:
            plan = discover_phase(args.before, args.after, also, args.filter, args.dry_run)
        except (RuntimeError, subprocess.CalledProcessError) as e:
            print(f"ERROR: {error_detail(e)}", file=sys.stderr)
            return 2
        if args.discover_only:
            print("\n--- Plan summary ---")
            for entry in plan["files_to_update"]:
                print(f"  {entry['path']}")
                print(f"    reason: {entry.get('reason', '')}")
            return 0
        after_tag = args.after

    try:
        results = update_phase(plan, after_tag, args.skip_pull, args.dry_run,
                               args.filter)
    except (RuntimeError, subprocess.CalledProcessError) as e:
        print(f"ERROR: {error_detail(e)}", file=sys.stderr)
        return 2

    counters = {"updated": 0, "unchanged": 0, "failed": 0, "skipped": 0,
                "missing": 0, "error": 0}
    for r in results:
        counters[r["status"]] = counters.get(r["status"], 0) + 1
    print(f"\n--- Phase 2 summary ---")
    for k, v in counters.items():
        if v:
            print(f"  {k}: {v}")
    if counters.get("failed") or counters.get("error"):
        print("\nFailures:")
        for r in results:
            if r["status"] in ("failed", "error"):
                print(f"  {r['path']}: {r.get('error', '?')}")
    flagged = [(r, e) for r in results for e in r.get("example_errors", [])]
    if flagged:
        print(f"\nError replies in verified examples ({len(flagged)}); the page shows "
              "them as the output. Keep the documented error cases, fix the rest:")
        for r, e in flagged:
            print(f"  {r['path']} ({r['status']}): block {e['block']}: "
                  f"{e['command']} -> {e['reply']}")
    rewritten = [r for r in results if r.get("removed_text") and r["status"] == "updated"]
    if rewritten:
        print(f"\nExisting prose removed or rewritten on {len(rewritten)} page(s); check that "
              "each line was wrong before keeping the change:")
        for r in rewritten:
            print(f"  {r['path']}: {len(r['removed_text'])} line(s)")
            for line in r["removed_text"][:3]:
                print(f"      - {line[:140]}")
            if len(r["removed_text"]) > 3:
                print(f"      ... see removed_text in the results file")
    proposals = [(r, e) for r in results for e in r.get("time_complexity_proposals", [])]
    if proposals:
        print(f"\nTime complexity statements the LLM rewrote ({len(proposals)}). The page's "
              "text was kept; apply a proposal by hand if the source proves it:")
        for r, e in proposals:
            print(f"  {r['path']}")
            print(f"      kept:     {' / '.join(e['kept'].splitlines())[:200]}")
            print(f"      proposed: {' / '.join(e['proposed'].splitlines())[:200]}")

    def shown(lines: list[str]) -> str:
        return " / ".join(lines[:3])[:160] + (" / ..." if len(lines) > 3 else "") or "(no output)"

    replaced = [(r, e) for r in results if r["status"] == "updated"
                for e in r.get("rewritten_examples", [])]
    if replaced:
        print(f"\nOutputs of existing examples replaced by the server's reply ({len(replaced)}). "
              "Check that each example still shows what it was written for:")
        for r, e in replaced:
            print(f"  {r['path']}: block {e['block']}: {e['command']}")
            print(f"      was: {shown(e['was'])}")
            print(f"      now: {shown(e['now'])}")
            print(f"      why: {e['why']}")
    differing = [(r, e) for r in results if r["status"] == "updated"
                 for e in r.get("example_differences", [])]
    if differing:
        print(f"\nOutputs of changed blocks kept as written although the server replies "
              f"otherwise ({len(differing)}). They differed before the update too; "
              "examples_check.py lists every such example. Fix the ones that are wrong:")
        for r, e in differing:
            print(f"  {r['path']}: block {e['block']} [{e['difference']}]: {e['command']}")
            print(f"      page:   {shown(e['page'])}")
            print(f"      server: {shown(e['reply'])}")
    samples = [(r, e) for r in results if r["status"] == "updated"
               for e in r.get("sample_outputs", [])]
    if samples:
        print(f"\nSample values kept next to replies of this run ({len(samples)}): the reply "
              "changes from run to run (an id, a random pick, a time) and the page's sample "
              "stays, while another output of the block was written from this run. Check "
              "that the block still fits together:")
        for r, e in samples:
            print(f"  {r['path']}: block {e['block']}: {e['command']}")
            print(f"      page:     {shown(e['page'])}")
            print(f"      this run: {shown(e['reply'])}")
    unverified = [(r, b) for r in results for b in r.get("unverified_blocks", [])]
    if unverified:
        print(f"\nNew example blocks that were not run ({len(unverified)}); their output "
              "is the LLM's prediction. Check them by hand:")
        for r, b in unverified:
            print(f"  {r['path']} ({r['status']}): block {b['block']} ({b['kind']}): "
                  f"{b['command']}")

    if args.dry_run:
        print("\nPages:")
        for r in results:
            print(f"  {r['status']}: {r['path']}" + (f" — {r['error']}" if r.get("error") else ""))
        print("\n(dry-run — results not saved)")
        return 0 if not (counters.get("failed") or counters.get("error")) else 1
    PLANS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    results_path = PLANS_DIR / f"results_{ts}.json"
    results_path.write_text(
        json.dumps({
            "plan_path": plan.get("_plan_path"),
            "after": after_tag,
            "results": results,
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"\nResults saved: {results_path.relative_to(REPO_ROOT)}")
    return 0 if not (counters.get("failed") or counters.get("error")) else 1


if __name__ == "__main__":
    sys.exit(main())
