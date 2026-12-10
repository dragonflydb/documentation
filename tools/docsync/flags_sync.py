#!/usr/bin/env python3
"""flags_sync.py — Synchronize docs/managing-dragonfly/flags.md with reality.

Three-stage pipeline:

  1. Capture facts. Two sources:
       a) Docker (`dfly_facts.py`) — authoritative for default values, types,
          groups, and the short ABSL_FLAG help string.
       b) Source code (parsed inline) — provides the ABSL_FLAG declaration's
          file/line, surrounding C++ comment block, and (when the flag's type
          is an enum) the enum's value list with comments. This is what gives
          the LLM enough context to write quality descriptions for new flags
          and to expand enum-typed defaults like `compression_mode = 3` into
          something a reader can actually understand.

  2. Mechanical pass.
     a) Delete sections for flags the server no longer reports (the binary
        is the authoritative source — if a flag isn't there the doc was
        wrong).
     b) For each remaining flag, replace the single `default: ...` line if
        the value differs. A byte-equivalence check skips cosmetic
        reformatting (`0` vs `0B`, `128MiB` vs `128.00MiB`).
     **Enum-typed defaults** (doc has a number, server reports an uppercase
     enum constant) are NOT mechanically rewritten — keeping the integer is
     better for the CLI reader, and the LLM polish is responsible for adding
     the enum-value table to the description.

  3. LLM polish. OpenAI receives the mechanically-fixed page (already with
     obsolete flags removed and defaults updated), the ground-truth dict
     restricted to flags that should be in the output, the source-code data
     per flag, and explicit instructions: add missing flags using their
     ABSL_FLAG help and any surrounding C++ comment context; for enum-typed
     defaults, expand the description with a value table; preserve
     human-written content. The model may only change the sections of new
     flags, of flags whose `--helpfull` text changed since `--previous-tag`,
     and of enum defaults to expand: the page is rebuilt from the mechanical
     result and takes only those sections from the model's output, so every
     other byte stays as it was. The output is validated (every flag present,
     defaults match modulo equivalence, no duplicates) — if validation
     fails the LLM output is discarded and the mechanical-only result
     stays on disk.

Usage:
    python tools/docsync/flags_sync.py --tag v2.1.0 --previous-tag v2.0.0
    python tools/docsync/flags_sync.py --tag v1.38.0
    python tools/docsync/flags_sync.py --tag v1.38.0 --dry-run
    python tools/docsync/flags_sync.py --tag v1.38.0 --no-llm
    python tools/docsync/flags_sync.py --tag v1.38.0 --skip-source
    python tools/docsync/flags_sync.py --facts tools/generated/facts/v1.38.0.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

try:
    from .openai_llm import (
        call_json,
        configured_model,
        create_client,
        strict_object_schema,
    )
except ImportError:  # Direct execution: python tools/docsync/flags_sync.py
    from openai_llm import (
        call_json,
        configured_model,
        create_client,
        strict_object_schema,
    )

try:
    from . import dfly_refs
except ImportError:
    import dfly_refs

REPO_ROOT = Path(__file__).resolve().parents[2]
FLAGS_PAGE = REPO_ROOT / "docs" / "managing-dragonfly" / "flags.md"
FACTS_DIR = REPO_ROOT / "tools" / "generated" / "facts"
SOURCE_DIR = REPO_ROOT / "tools" / "generated" / "source"

DRAGONFLY_REPO = "https://github.com/dragonflydb/dragonfly.git"
DRAGONFLY_CHECKOUT = Path("/tmp/dragonfly-docsync")
DRAGONFLY_IMAGE = "docker.dragonflydb.io/dragonflydb/dragonfly"

MODEL = configured_model()
MAX_TOKENS = 64000

# A flag name is a C++ identifier: `--MAXSEARCHRESULTS` is a flag like any other.
FLAG_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
SECTION_RE = re.compile(
    rf"^###[ \t]+`--(?P<name>{FLAG_NAME})`[ \t]*\n"
    r"(?P<body>.*?)(?=^###[ \t]+`--|\Z)",
    re.DOTALL | re.MULTILINE,
)
DEFAULT_RE = re.compile(r"`default:\s*(?P<v>[^`]*)`")

# Flags declared in upstream libraries are not part of Dragonfly's documented
# surface. They show up in --helpfull because Dragonfly statically links the
# glog / absl libraries, but they are general-purpose logging / argument
# plumbing flags (--v, --vmodule, --alsologtoemail, --colorlogtostdout,
# --symbolize_stacktrace, --fromenv, --tryfromenv, --undefok, ...). Hiding
# them from auto-add prevents the LLM polish from polluting flags.md with
# upstream-library noise.
UPSTREAM_GROUP_PREFIXES = (
    "glog-src/",
    "abseil_cpp-src/",
)


def filter_user_facing(flags: dict[str, dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name, info in flags.items():
        group = info.get("group") or ""
        if any(group.startswith(p) for p in UPSTREAM_GROUP_PREFIXES):
            continue
        out[name] = info
    return out


# --- Value-equivalence (so cosmetic byte reformatting isn't a fix) -----------

_BYTE_UNIT_TO_BYTES: dict[str, int] = {
    "":  1,  "b":   1,
    "k": 1024, "kb": 1024, "kib": 1024,
    "m": 1024 ** 2, "mb": 1024 ** 2, "mib": 1024 ** 2,
    "g": 1024 ** 3, "gb": 1024 ** 3, "gib": 1024 ** 3,
    "t": 1024 ** 4, "tb": 1024 ** 4, "tib": 1024 ** 4,
}
_BYTE_VALUE_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*$")


def _parse_byte_value(s: str) -> int | None:
    m = _BYTE_VALUE_RE.match(s)
    if not m:
        return None
    unit = m.group(2).lower()
    if unit not in _BYTE_UNIT_TO_BYTES:
        return None
    return int(round(float(m.group(1)) * _BYTE_UNIT_TO_BYTES[unit]))


def values_equivalent(a: str, b: str) -> bool:
    """True if `a` and `b` represent the same value modulo byte-unit
    formatting (`0` == `0B`, `128MiB` == `128.00MiB`, `65536` == `64.0KiB`).
    Returns False for anything we cannot prove equal."""
    if a.strip() == b.strip():
        return True
    ab = _parse_byte_value(a)
    bb = _parse_byte_value(b)
    return ab is not None and ab == bb


_ENUM_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_INT_RE = re.compile(r"^-?\d+$")


def is_enum_change(doc: str, server: str) -> bool:
    """True if the doc has an integer default and the server reports an
    UPPERCASE_ENUM constant. We do NOT mechanically apply such changes —
    a number is a more useful default for a CLI reader, and the LLM polish
    will expand the description with the enum-value table."""
    return bool(_INT_RE.match(doc.strip()) and _ENUM_NAME_RE.match(server.strip()))


def documents_enum_value(body: str, number: str, name: str) -> bool:
    """True if one line of a flag section maps the integer default to the enum
    constant the server reports, as a list item (`- `3` — `MULTI_ENTRY_LZ4``)
    or a table row. A mention of the constant elsewhere does not count."""
    num = re.compile(rf"(?<![\w.]){re.escape(number.strip())}(?![\w.])")
    const = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name.strip())}(?![A-Za-z0-9_])")
    return any(num.search(line) and const.search(line) for line in body.splitlines())


# --- Section parsing ---------------------------------------------------------

@dataclass
class FlagSection:
    name: str
    span: tuple[int, int]
    body: str
    default: str | None


@dataclass
class MechResult:
    fixed_defaults: list[tuple[str, str, str]] = field(default_factory=list)
    failed_defaults: list[tuple[str, str]] = field(default_factory=list)
    deferred_enum: list[tuple[str, str, str]] = field(default_factory=list)  # (name, doc, server)
    removed_from_doc: list[str] = field(default_factory=list)  # in doc, no longer on server — deleted
    missing_from_doc: list[str] = field(default_factory=list)


def parse_sections(text: str) -> dict[str, FlagSection]:
    out: dict[str, FlagSection] = {}
    for m in SECTION_RE.finditer(text):
        name = m.group("name")
        body = m.group("body")
        dm = DEFAULT_RE.search(body)
        default = dm.group("v").strip() if dm else None
        out[name] = FlagSection(
            name=name, span=(m.start(), m.end()),
            body=body, default=default,
        )
    return out


# --- Source code parsing (inline) -------------------------------------------


# Bump when parsing changes, so cached source facts are re-parsed.
SOURCE_PARSER_VERSION = 2


def _is_digit_separator(text: str, i: int) -> bool:
    """A `'` inside a numeric literal (50'000, 0xFFFF'FFFF) is a C++14 digit
    separator. After an identifier or an encoding prefix (u8'0', L'x') it opens
    a char literal."""
    if text[i] != "'" or i == 0 or i + 1 >= len(text) or not text[i + 1].isalnum():
        return False
    start = i
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "'_"):
        start -= 1
    return text[start].isdigit()


def _split_top_level_commas(body: str) -> list[int]:
    """Indices of `,` at paren depth 0, ignoring chars in strings/chars."""
    out: list[int] = []
    depth = 0
    in_str: str | None = None
    i = 0
    while i < len(body):
        c = body[i]
        if in_str:
            if c == "\\" and i + 1 < len(body):
                i += 2
                continue
            if c == in_str:
                in_str = None
        elif c == '"' or (c == "'" and not _is_digit_separator(body, i)):
            in_str = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            out.append(i)
        i += 1
    return out


def _find_matching_paren(text: str, open_pos: int) -> int:
    """Return position of `)` matching `(` at open_pos, or -1."""
    depth = 0
    in_str: str | None = None
    i = open_pos
    while i < len(text):
        c = text[i]
        if in_str:
            if c == "\\" and i + 1 < len(text):
                i += 2
                continue
            if c == in_str:
                in_str = None
        elif c == '"' or (c == "'" and not _is_digit_separator(text, i)):
            in_str = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


_STRING_LITERAL_RE = re.compile(r'"((?:[^"\\]|\\.)*)"', re.DOTALL)
_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f",
                   "v": "\v", "?": "?", '"': '"', "'": "'", "\\": "\\"}
_ESCAPE_RE = re.compile(r"\\(x[0-9A-Fa-f]+|[0-7]{1,3}|.)", re.DOTALL)


def _decode_escape(m: re.Match) -> str:
    esc = m.group(1)
    if esc[0] == "x":
        return chr(int(esc[1:], 16) & 0xFF)
    if esc[0] in "01234567":
        return chr(int(esc, 8) & 0xFF)
    return _SIMPLE_ESCAPES.get(esc, esc)


def _join_string_literals(s: str) -> str:
    """Concatenate adjacent C++ string literals: `"foo" "bar"` -> `foobar`."""
    parts = _STRING_LITERAL_RE.findall(s)
    if not parts:
        return s.strip().strip(';').strip()
    joined = "".join(p for p in parts)
    return _ESCAPE_RE.sub(_decode_escape, joined)


def _comments_above(text: str, line_start: int) -> str:
    """Collect contiguous `// ...` lines and `/* ... */` block above `line_start`."""
    lines_before = text[:line_start].split("\n")
    out: list[str] = []
    in_block = False
    for line in reversed(lines_before):
        stripped = line.strip()
        if not out and stripped == "":
            continue
        if stripped.startswith("//"):
            out.insert(0, stripped[2:].strip())
            continue
        if stripped.endswith("*/"):
            out.insert(0, stripped)
            in_block = True
            continue
        if in_block:
            out.insert(0, stripped)
            if stripped.startswith("/*"):
                in_block = False
            continue
        break
    return "\n".join(out)


def parse_absl_flags(text: str) -> list[dict]:
    """Yield each ABSL_FLAG declaration as
    {name, type, default_expr, description, comments, line}."""
    out: list[dict] = []
    for m in re.finditer(r"\bABSL_FLAG\s*\(", text):
        open_paren = m.end() - 1
        close_paren = _find_matching_paren(text, open_paren)
        if close_paren < 0:
            continue
        body = text[open_paren + 1:close_paren]
        commas = _split_top_level_commas(body)
        if len(commas) < 3:
            continue
        type_str = body[:commas[0]].strip()
        name = body[commas[0] + 1:commas[1]].strip()
        default_expr = body[commas[1] + 1:commas[2]].strip()
        desc_raw = body[commas[2] + 1:].strip()
        if not name or not name.replace("_", "").isalnum():
            continue
        line_start = text.rfind("\n", 0, m.start()) + 1
        comments = _comments_above(text, line_start)
        out.append({
            "name": name,
            "type": type_str,
            "default_expr": default_expr,
            "description": _join_string_literals(desc_raw),
            "comments": comments,
            "line": text.count("\n", 0, m.start()) + 1,
        })
    return out


def parse_enum_definitions(text: str) -> dict[str, list[dict]]:
    """Find `enum [class] Name [: type] { values };` blocks. Return
    {name: [{name, value, comment}, ...]}.

    For implicit enum values (no `= N`), assign the standard C++ positional
    value (0 for the first, prev+1 thereafter). When a value is explicit
    we record the source expression as a string and resume incrementing
    from the parsed integer if the expression is a plain integer.
    """
    out: dict[str, list[dict]] = {}
    pat = re.compile(
        r"\benum\s+(?:class\s+|struct\s+)?(?P<name>[A-Z][A-Za-z0-9_]*)"
        r"(?:\s*:\s*[\w:]+)?\s*\{(?P<body>[^}]*)\}\s*;",
        re.DOTALL,
    )
    for m in pat.finditer(text):
        body = m.group("body")
        values: list[dict] = []
        next_implicit = 0
        for raw in body.split(","):
            line = raw.strip()
            if not line:
                continue
            comment = ""
            cmt_m = re.search(r"//(.*)$", line)
            if cmt_m:
                comment = cmt_m.group(1).strip()
                line = line[:cmt_m.start()].rstrip()
            if "=" in line:
                nm, _, vl = line.partition("=")
                vl = vl.strip()
                # If the value is a plain integer, use it & resume incrementing.
                try:
                    next_implicit = int(vl, 0) + 1
                    value_str = vl
                except ValueError:
                    value_str = vl  # leave non-integer expression as-is
                values.append({"name": nm.strip(), "value": value_str, "comment": comment})
            else:
                values.append({"name": line.strip(), "value": str(next_implicit),
                               "comment": comment})
                next_implicit += 1
        if values:
            out[m.group("name")] = values
    return out


def _enum_type_token(type_str: str) -> str | None:
    """For type strings like `dfly::CompressionMode`, return `CompressionMode`.
    For primitive types (bool, int, std::string) return None."""
    bare = type_str.split("::")[-1].strip().rstrip("&*")
    if bare in {"bool", "int", "int32_t", "int64_t", "uint32_t", "uint64_t",
                "uint16_t", "uint8_t", "size_t", "double", "float", "string"}:
        return None
    if not re.match(r"^[A-Z][A-Za-z0-9_]*$", bare):
        return None
    return bare


_MAIN_RE = re.compile(r"^\s*int\s+main\s*\(", re.MULTILINE)


def _declaration_rank(path: str, group: str | None, other_binary: bool) -> int:
    """Lower is better. Test, benchmark and other binaries redeclare server flags
    (force_epoll in test_utils.cc, tcp_nodelay in dfly_bench.cc, bind in
    ok_main.cc); the server's declaration is the one in the file --helpfull
    names as the flag's group."""
    if group and (path == group or path.endswith("/" + group)):
        return 0
    name = Path(path).name
    if other_binary or "_test." in name or name.startswith("test_") or "bench" in name:
        return 2
    return 1


def extract_source_facts(
    src: Path, target_names: set[str], verbose: bool = True,
    groups: dict[str, str | None] | None = None,
) -> dict[str, dict]:
    """Scan dragonfly source, return {flag_name: {file, line, type,
    default_expr, description, comments, enum_values?}} for every
    ABSL_FLAG whose name is in `target_names`. When a name is declared more
    than once, `groups` (flag -> declaring file from --helpfull) picks the
    server's declaration."""
    groups = groups or {}
    if verbose:
        print(f"  scanning C++ source under {src}...")
    grep = subprocess.run(
        ["grep", "-rln", "ABSL_FLAG", str(src),
         "--include=*.cc", "--include=*.h"],
        capture_output=True, text=True, check=False,
    )
    files = sorted(Path(p) for p in grep.stdout.splitlines() if p)
    flags: dict[str, dict] = {}
    ranks: dict[str, int] = {}
    enum_pool: dict[str, list[dict]] = {}
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # A file with its own main() other than the server's is another binary.
        other_binary = f.name != "dfly_main.cc" and bool(_MAIN_RE.search(text))
        for decl in parse_absl_flags(text):
            if decl["name"] not in target_names:
                continue
            decl["file"] = str(f.relative_to(src))
            rank = _declaration_rank(decl["file"], groups.get(decl["name"]), other_binary)
            if rank < ranks.get(decl["name"], 3):
                flags[decl["name"]] = decl
                ranks[decl["name"]] = rank
        enum_pool.update(parse_enum_definitions(text))
    # Also walk header files that didn't contain ABSL_FLAG (for enums).
    for f in src.rglob("*.h"):
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        enum_pool.update(parse_enum_definitions(text))
    for name, info in flags.items():
        token = _enum_type_token(info["type"])
        if token and token in enum_pool:
            info["enum_values"] = enum_pool[token]
            info["enum_name"] = token
    if verbose:
        with_enum = sum(1 for v in flags.values() if "enum_values" in v)
        print(f"  parsed {len(flags)} ABSL_FLAG declaration(s); "
              f"{with_enum} have an enum-typed default")
    return flags


def load_or_capture_source(args: argparse.Namespace, target_names: set[str],
                           facts_commit: str | None,
                           groups: dict[str, str | None] | None = None) -> dict[str, dict]:
    """Source facts for the commit the server facts came from.

    The cache records the commit it was parsed at and the flags it was parsed
    for. It is reused only while that still is the tag's commit (the facts'
    commit, else the tag upstream) and it covers every flag in `target_names`:
    facts re-captured at the same commit can list a flag the cache never saw.
    """
    cache = SOURCE_DIR / f"{args.tag}.json"
    if facts_commit is None:
        print("  WARNING: facts have no meta.dragonfly_commit (captured before commit "
              "tracking); source is taken at the tag's current commit, which may not "
              f"match them. Re-capture with --tag {args.tag} to pin it.", file=sys.stderr)
    expected = facts_commit or dfly_refs.upstream_tag_commit(args.tag)
    if cache.exists() and not args.refresh_source:
        cached = json.loads(cache.read_text(encoding="utf-8"))
        commit = cached.get("commit") if isinstance(cached.get("flags"), dict) else None
        if cached.get("parser") != SOURCE_PARSER_VERSION:
            print(f"  cached source facts come from parser version {cached.get('parser') or 1}, "
                  f"current is {SOURCE_PARSER_VERSION}; re-parsing")
        elif commit and (expected is None or commit == expected):
            # The cache holds the declarations of the flags it was parsed for only.
            targets = cached.get("targets")
            unseen = sorted(target_names - set(targets or []))
            if not unseen:
                print(f"  using cached source facts: {cache.relative_to(REPO_ROOT)} "
                      f"(Dragonfly {dfly_refs.short(commit)})")
                return {n: cached["flags"][n] for n in target_names if n in cached["flags"]}
            if targets is None:
                print("  cached source facts do not record the flags they were parsed for; "
                      "re-parsing")
            else:
                print(f"  cached source facts were not parsed for {len(unseen)} of the server's "
                      f"flags ({', '.join('--' + n for n in unseen[:5])}"
                      f"{', ...' if len(unseen) > 5 else ''}); re-parsing")
        else:
            print(f"  cached source facts are from {dfly_refs.short(commit)}, "
                  f"expected {dfly_refs.short(expected)}; re-parsing")
    commit = dfly_refs.ensure_checkout(DRAGONFLY_CHECKOUT, args.tag, DRAGONFLY_REPO)
    dfly_refs.check_same_commit(args.tag, source=commit, facts=facts_commit)
    facts = extract_source_facts(DRAGONFLY_CHECKOUT, target_names, groups=groups)
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(cache.suffix + ".tmp")
    tmp.write_text(
        json.dumps({"tag": args.tag, "commit": commit, "parser": SOURCE_PARSER_VERSION,
                    "targets": sorted(target_names), "flags": facts},
                   indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(tmp, cache)
    return facts


# --- Facts loading -----------------------------------------------------------

def load_facts(args: argparse.Namespace) -> dict:
    if args.facts:
        return json.loads(args.facts.read_text(encoding="utf-8"))
    return dfly_refs.load_facts(
        args.tag, FACTS_DIR, f"{DRAGONFLY_IMAGE}:{args.tag}",
        skip_pull=args.skip_pull, refresh=args.refresh_facts,
    )


# --- Mechanical pass ---------------------------------------------------------

def patch_default(text: str, section: FlagSection, new_default: str) -> str | None:
    s, e = section.span
    section_text = text[s:e]
    new_section, count = DEFAULT_RE.subn(
        f"`default: {new_default}`", section_text, count=1,
    )
    if count != 1:
        return None
    return text[:s] + new_section + text[e:]


def mechanical_pass(
    text: str,
    all_server_flags: dict[str, dict],
    user_facing_flags: dict[str, dict],
) -> tuple[str, MechResult]:
    """Two stages on the page text:
      1. Remove sections for flags the server no longer reports — these are
         obsolete and the server is the authoritative source.
      2. Fix `default: ...` lines for the remaining flags whose default
         value drifted.
    """
    result = MechResult()
    sections = parse_sections(text)

    doc_names = set(sections.keys())
    all_server_names = set(all_server_flags.keys())
    user_facing_names = set(user_facing_flags.keys())

    result.missing_from_doc = sorted(user_facing_names - doc_names)
    result.removed_from_doc = sorted(doc_names - all_server_names)

    # Stage 1: delete obsolete sections. Walk in reverse position so earlier
    # spans remain valid as we mutate the text.
    if result.removed_from_doc:
        for name in sorted(result.removed_from_doc,
                           key=lambda n: -sections[n].span[0]):
            s, e = sections[name].span
            text = text[:s] + text[e:]
        # Re-parse for stage 2 since spans have shifted.
        sections = parse_sections(text)

    # Stage 2: fix defaults for flags still in both doc and server.
    remaining = set(sections.keys()) & all_server_names
    for name in sorted(remaining, key=lambda n: -sections[n].span[0]):
        sec = sections[name]
        server_default = all_server_flags[name].get("default", "")
        if sec.default is None:
            result.failed_defaults.append((name, "section has no `default: ...` line"))
            continue
        if values_equivalent(sec.default, server_default):
            continue
        if is_enum_change(sec.default, server_default):
            # Defer: keep the integer in `default:`, let the LLM polish add
            # an enum-value table to the description instead.
            result.deferred_enum.append((name, sec.default, server_default))
            continue
        new_text = patch_default(text, sec, server_default)
        if new_text is None:
            result.failed_defaults.append(
                (name, "could not substitute `default:` (matches != 1)"),
            )
            continue
        text = new_text
        result.fixed_defaults.append((name, sec.default, server_default))

    return text, result


# --- LLM polish --------------------------------------------------------------

POLISH_SYSTEM = """\
You are polishing a Dragonfly DB flag-reference page (docs/managing-dragonfly/flags.md).

You will receive:
  - The current page (already mechanically reconciled — every default value
    you see for an existing flag has been pre-fixed and is authoritative).
  - `must_be_present`: the EXACT list of flag names whose `### `--<name>``
    section must appear in the output. Not a subset, not a superset —
    EXACTLY this list. Treat it as the closed-world set.
  - `ground_truth`: dict { flag_name -> { default, description, type, group } }
    captured from the running binary's `--helpfull`. Restricted to
    `must_be_present` plus a few flags the page already documents that the
    server still reports. `description` is verbatim help text.
  - `source_facts`: dict { flag_name -> { type, default_expr, description,
    comments, file, line, enum_name?, enum_values? } } captured from the
    Dragonfly C++ source. Restricted to the same set as `ground_truth`.
    `comments` are the C++ comments immediately above the ABSL_FLAG
    declaration; they often contain rationale. `enum_values` is present
    only when the flag's type is an enum; each entry has { name, value,
    comment }.
  - `flags_to_add`: subset of `must_be_present` — flags the server reports
    that are NOT yet in the page; you must write new sections for these.
  - `flags_to_update`: list of { flag, previous_help, current_help } for
    documented flags whose `--helpfull` text changed since the previous
    release. Update their sections so they match `current_help`.
  - `enum_defaults_to_expand`: list of { flag, doc_default, server_default }.
    For each, the page's `default:` MUST stay as the integer (it is what the
    CLI accepts). The flag's description in the polished page MUST list the
    enum's values, e.g.:

        `default: 3`

        Where:
        - `0` — `NONE` — single-entry, no compression.
        - `2` — `SINGLE_ENTRY_LZ4` — ...
        - `3` — `MULTI_ENTRY_LZ4` — ...

    Use the `enum_values` data from `source_facts` to populate the table;
    do NOT invent a meaning that's not in the comments or enum names.

Hard rules:
  1. The output MUST contain a `### `--<name>`` section for EXACTLY the
     flags in `must_be_present`. Adding a flag not in this list is a
     fatal error. Omitting one is a fatal error. The set must match
     character-for-character.
  2. Every `default: X` line in the output MUST equal `ground_truth[name].default`
     (modulo byte-equivalence — `0` ≡ `0B`, `128MiB` ≡ `128.00MiB`).
     EXCEPTION: for flags listed in `enum_defaults_to_expand`, the
     `default:` line MUST be the integer `doc_default` (e.g. `3`), NOT the
     enum name. The enum name and meaning go in the description body.
  3. For flags already documented: change a section only if the flag is in
     `flags_to_update` or `enum_defaults_to_expand`. Keep the rest of such a
     section's wording. Every other existing section, and everything outside
     the flag sections, is restored byte-for-byte from the input after you
     answer, so edits there are discarded. Do not rewrite for style.
  4. For flags in `flags_to_add`: write a clear, neutral description using
     `--helpfull` text + `source_facts.comments`. Do not invent capabilities
     beyond what those texts say. Stay close to the help text: keep each of
     its statements, and keep every condition ("if ...", "when ...",
     "once ...") on the action it limits. Splitting a sentence must not turn
     a conditional action into an unconditional one.
  5. Preserve every non-flag piece (intro paragraphs, headings, examples).
  6. Section ordering: keep already-present flags in their current positions.
     Place newly-added flags near related flags (by `group`) when an obvious
     anchor exists; otherwise at the end of `## Available Flags`. The lists
     and dicts you receive are sorted by name: that order is not the page's.
     Never put a new section above the first existing one.
  7. Each flag MUST appear EXACTLY ONCE. Do NOT emit "see above" stubs,
     consolidated index sections, or any duplicate `### `--<name>`` headers.
     The output is parsed by counting `### `--name`` occurrences; two for
     the same name fails the check. If you find yourself tempted to
     reference a flag again later in the page, instead leave just the
     single canonical section and link to it from surrounding prose.

Your response MUST be a single JSON object and NOTHING else. The very first
character of your response must be `{` and the very last must be `}`. No
preamble like "I'll analyze the inputs", no closing remark, no markdown
fences (```), no explanation. The schema:

  { "markdown": "<full file content>",
    "notes":    ["<short bullet about decisions you made>", ...] }

If you violate this format the downstream parser will discard your work.
"""

POLISH_SCHEMA = strict_object_schema({
    "markdown": {"type": "string"},
    "notes": {"type": "array", "items": {"type": "string"}},
})


def call_llm(client, system_prompt: str, user_text: str) -> tuple[dict, dict]:
    return call_json(
        client,
        system_prompt=system_prompt,
        user_text=user_text,
        schema_name="flags_polish",
        schema=POLISH_SCHEMA,
        model=MODEL,
        max_output_tokens=MAX_TOKENS,
        stream=True,
    )


def build_polish_user_text(
    page_text: str,
    ground_truth: dict[str, dict],
    source_facts: dict[str, dict],
    must_be_present: list[str],
    flags_to_add: list[str],
    enum_defaults_to_expand: list[dict],
    flags_to_update: list[dict] | None = None,
) -> str:
    parts = [
        "=== must_be_present ===",
        "(closed-world set — output MUST have exactly these "
        f"`### `--<name>`` sections, no others, no duplicates; "
        f"{len(must_be_present)} flag(s))",
        json.dumps(must_be_present, indent=2),
        "",
        "=== ground_truth ===",
        json.dumps(ground_truth, indent=2, sort_keys=True, ensure_ascii=False),
        "",
        "=== source_facts ===",
        json.dumps(source_facts, indent=2, sort_keys=True, ensure_ascii=False),
        "",
        "=== flags_to_add ===",
        json.dumps(flags_to_add, indent=2),
        "",
        "=== enum_defaults_to_expand ===",
        json.dumps(enum_defaults_to_expand, indent=2),
        "",
        "=== flags_to_update ===",
        json.dumps(flags_to_update or [], indent=2, ensure_ascii=False),
        "",
        "=== current page ===",
        page_text,
        "",
        "=== task ===",
        "Produce the JSON {markdown, notes}. JSON only.",
    ]
    return "\n".join(parts)


# --- Validation --------------------------------------------------------------

def repair_stub_sections(
    polished: str, original: str,
) -> tuple[str, list[str]]:
    """Detect "stub" flag sections in `polished` (no `default:` line, often
    bodies like "Duplicate removed — see above" or "Intentionally omitted")
    and substitute the corresponding section from `original` if it has one.

    This guards against an LLM failure mode where the model self-polices
    against duplicates by replacing a real section with a stub, even though
    no actual duplicate exists.
    """
    polished_secs = parse_sections(polished)
    original_secs = parse_sections(original)

    candidates: list[tuple[str, tuple[int, int]]] = [
        (name, polished_secs[name].span)
        for name in polished_secs
        if polished_secs[name].default is None and name in original_secs
        and original_secs[name].default is not None
    ]
    candidates.sort(key=lambda x: -x[1][0])  # process highest position first

    text = polished
    repaired: list[str] = []
    for name, (s, e) in candidates:
        orig_s, orig_e = original_secs[name].span
        text = text[:s] + original[orig_s:orig_e] + text[e:]
        repaired.append(name)
    return text, repaired


_LENIENT_HEADER_RE = re.compile(
    rf"^###[ \t]+`--(?P<name>{FLAG_NAME})`[^\n]*\n",
    re.MULTILINE,
)


def deduplicate_sections(text: str) -> tuple[str, list[str]]:
    """Remove duplicate `### `--<name>`` sections, keeping the longest one
    (richest content). Returns (deduped_text, dropped_flag_names).

    Uses a lenient header regex that matches even when the LLM adds trailing
    text on the header line (e.g. `### `--foo` is defined above.`) — those
    stubs would otherwise hide from the strict SECTION_RE.
    """
    headers = list(_LENIENT_HEADER_RE.finditer(text))
    if not headers:
        return text, []
    grouped: dict[str, list[tuple[int, int]]] = {}
    for i, m in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        grouped.setdefault(m.group("name"), []).append((m.start(), end))
    drop_spans: list[tuple[int, int]] = []
    dropped: list[str] = []
    for name, spans in grouped.items():
        if len(spans) <= 1:
            continue
        # Keep the longest section; on tie, the earliest in the file.
        keep_idx = max(range(len(spans)),
                       key=lambda i: (spans[i][1] - spans[i][0], -spans[i][0]))
        for i, (s, e) in enumerate(spans):
            if i != keep_idx:
                drop_spans.append((s, e))
                dropped.append(name)
    drop_spans.sort(reverse=True)
    out = text
    for s, e in drop_spans:
        out = out[:s] + out[e:]
    return out, dropped


def restore_missing_sections(
    polished: str, original: str, must_be_present: set[str],
) -> tuple[str, list[str]]:
    """If a flag is in `must_be_present` AND was a real section in `original`
    (with a `default:` line) but is missing from `polished`, paste the
    original section into `polished` at a position close to where it lived
    in `original` (right after the closest preceding flag that is in both)."""
    polished_secs = parse_sections(polished)
    original_secs = parse_sections(original)

    missing = sorted(
        n for n in must_be_present
        if n in original_secs and original_secs[n].default is not None
        and n not in polished_secs
    )
    if not missing:
        return polished, []

    original_order = sorted(original_secs.keys(),
                            key=lambda n: original_secs[n].span[0])
    text = polished
    restored: list[str] = []
    for name in missing:
        s_orig, e_orig = original_secs[name].span
        section_text = original[s_orig:e_orig]
        # Find the closest preceding flag in original that is also currently
        # in `text`, and append after it.
        idx = original_order.index(name)
        anchor: str | None = None
        for j in range(idx - 1, -1, -1):
            if original_order[j] in parse_sections(text):
                anchor = original_order[j]
                break
        current = parse_sections(text)
        if anchor and anchor in current:
            anchor_s, anchor_e = current[anchor].span
            text = text[:anchor_e] + section_text + text[anchor_e:]
        else:
            first_h3 = _LENIENT_HEADER_RE.search(text)
            if first_h3:
                text = text[:first_h3.start()] + section_text + text[first_h3.start():]
            else:
                # No H3 anywhere — append at end (degenerate case).
                text = text.rstrip() + "\n\n" + section_text
        restored.append(name)
    return text, restored


def merge_polish(mech_text: str, polished: str,
                 editable: set[str]) -> tuple[str, list[str], list[str], list[str]]:
    """Rebuild the page from `mech_text` and take from `polished` only the
    bodies of `editable` sections and the sections it adds; a new section goes
    after the section that precedes it in `polished`. A new section that
    `polished` puts above every existing one goes to the end of the page, the
    prompt's default place for a new flag: on the v2.2.0 run the model put
    `--MAXSEARCHRESULTS`, the first name of its sorted input, above `--port`.
    Everything else keeps the bytes of the mechanical pass.
    Returns (text, discarded edits, added, added sections moved to the end)."""
    mech = list(SECTION_RE.finditer(mech_text))
    if not mech:
        return mech_text, [], [], []
    pol_matches = list(SECTION_RE.finditer(polished))
    pol = {m.group("name"): m.group("body") for m in pol_matches}
    pol_order = [m.group("name") for m in pol_matches]
    mech_names = {m.group("name") for m in mech}
    entries: list[list[str]] = []
    discarded: list[str] = []
    for m in mech:
        name, body = m.group("name"), m.group("body")
        # The blank lines after a section depend on what follows it, not on its text.
        if name in pol and pol[name].rstrip("\n") != body.rstrip("\n"):
            if name in editable:
                body = pol[name]
            else:
                discarded.append(name)
        entries.append([name, mech_text[m.start():m.start("body")], body])
    added: list[str] = []
    moved: list[str] = []
    for i, name in enumerate(pol_order):
        if name in mech_names:
            continue
        placed = {e[0] for e in entries}
        anchor = next((p for p in reversed(pol_order[:i]) if p in placed), None)
        if anchor is None or anchor in moved:
            # No existing section precedes it in `polished`.
            pos = len(entries)
            moved.append(name)
        else:
            pos = next(k for k, e in enumerate(entries) if e[0] == anchor) + 1
        entries.insert(pos, [name, f"### `--{name}`\n", pol[name]])
        added.append(name)
    rewritten = set(added) | {n for n in editable if n in pol}
    parts = [mech_text[:mech[0].start()]]
    for k, (name, header, body) in enumerate(entries):
        last = k == len(entries) - 1
        if name in rewritten:
            body = body.rstrip("\n") + ("\n" if last else "\n\n")
        elif not last and not body.endswith("\n\n"):
            body = body.rstrip("\n") + "\n\n"
        elif last and not body.endswith("\n"):
            body += "\n"
        parts.append(header + body)
    return "".join(parts), discarded, added, moved


def section_place(names: list[str], k: int) -> str:
    """Where section `k` sits among the page's sections `names`, for the report."""
    if k == 0:
        return "first on the page" + (f", before --{names[1]}" if len(names) > 1 else "")
    if k == len(names) - 1:
        return f"last on the page, after --{names[k - 1]}"
    return f"after --{names[k - 1]}, before --{names[k + 1]}"


def help_text_changes(sections: dict[str, "FlagSection"], current: dict[str, dict],
                      previous: dict[str, dict]) -> list[dict]:
    """Documented flags whose --helpfull text changed between two releases."""
    out = []
    for name in sorted(sections):
        old, new = previous.get(name), current.get(name)
        if old and new and old.get("description") != new.get("description"):
            out.append({"flag": name, "previous_help": old.get("description", ""),
                        "current_help": new.get("description", "")})
    return out


def validate_polish(
    polished: str,
    all_server_flags: dict[str, dict],
    must_be_present: set[str],
    enum_default_keep_int: dict[str, str],   # name -> integer that must stay in `default:`
) -> list[str]:
    errors: list[str] = []
    # Duplicate-section detection has to run on the raw text — parse_sections
    # collapses duplicates (last one wins) so it cannot tell us by itself.
    head_counts: dict[str, int] = {}
    for n in re.findall(rf"^###\s+`--({FLAG_NAME})`", polished, re.MULTILINE):
        head_counts[n] = head_counts.get(n, 0) + 1
    dupes = sorted(n for n, c in head_counts.items() if c > 1)
    if dupes:
        errors.append(f"duplicate flag section(s): {dupes[:10]}"
                      f"{'...' if len(dupes) > 10 else ''}")
    found = parse_sections(polished)
    found_names = set(found.keys())

    missing = must_be_present - found_names
    if missing:
        errors.append(f"missing {len(missing)} flag(s) from output: "
                      f"{sorted(missing)[:10]}{'...' if len(missing) > 10 else ''}")

    unexpected = found_names - must_be_present
    if unexpected:
        errors.append(f"unexpected flag(s) added: "
                      f"{sorted(unexpected)[:10]}"
                      f"{'...' if len(unexpected) > 10 else ''}")

    for name, sec in sorted(found.items()):
        if name in enum_default_keep_int:
            expected = enum_default_keep_int[name]
            got = sec.default or ""
            if got.strip() != expected.strip():
                errors.append(
                    f"--{name}: enum-typed default should remain `{expected}` "
                    f"(integer), got `{got}`"
                )
            continue
        if name not in all_server_flags:
            continue
        truth = all_server_flags[name].get("default", "")
        got = sec.default or ""
        if not values_equivalent(got, truth):
            errors.append(f"--{name}: default `{got}` != server `{truth}`")
    return errors


# --- Reporting ---------------------------------------------------------------

def print_report(
    raw_count: int,
    user_count: int,
    excluded_examples: list[str],
    mech: MechResult,
    polish_changed_flags: list[str] | None,
    polish_validation_errors: list[str],
    polish_skipped_reason: str | None,
    polish_notes: list[str],
    dry_run: bool,
    help_updates: list[str] | None = None,
    polish_discarded: list[str] | None = None,
    pending_enum: set[str] | None = None,
    written: list[tuple[str, str, str, str | None]] | None = None,
) -> int:
    print("")
    print("Ground truth:")
    print(f"  total server flags ({{--helpfull}}):  {raw_count}")
    print(f"  user-facing (Dragonfly):            {user_count}")
    excluded_n = raw_count - user_count
    sample = ", ".join(f"--{n}" for n in excluded_examples[:5])
    print(f"  upstream/library (excluded):        {excluded_n}"
          f" — e.g. {sample}{', ...' if len(excluded_examples) > 5 else ''}")
    print(f"  (these are glog/absl logging & arg-plumbing flags;")
    print(f"   they are statically linked but are not Dragonfly's documented surface)")

    print("")
    print("Mechanical pass:")
    print(f"  default values fixed:        {len(mech.fixed_defaults)}")
    print(f"  enum-typed deferred to LLM:  {len(mech.deferred_enum)}")
    print(f"  default-fix failures:        {len(mech.failed_defaults)}")
    print(f"  obsolete sections removed:   {len(mech.removed_from_doc)}")
    print(f"  flags missing from doc:      {len(mech.missing_from_doc)}")

    if mech.fixed_defaults:
        print("\n=== Defaults updated mechanically ===")
        for name, old, new in mech.fixed_defaults:
            print(f"  --{name}: `{old}` → `{new}`")

    if mech.deferred_enum:
        print("\n=== Enum-typed defaults deferred to LLM polish ===")
        print("  (kept as integer in `default:`; LLM expands description "
              "with the value table)")
        for name, doc, server in mech.deferred_enum:
            done = pending_enum is not None and name not in pending_enum
            print(f"  --{name}: doc=`{doc}` server=`{server}`"
                  + ("  (value table already on the page)" if done else ""))

    if help_updates is None:
        print("\nHelp-text changes: not checked (pass --previous-tag to let the LLM update "
              "documented flags whose --helpfull text changed)")
    elif help_updates:
        print(f"\n=== Documented flags whose --helpfull text changed ({len(help_updates)}) ===")
        for n in help_updates:
            print(f"  --{n}")
    else:
        print("\nHelp-text changes: none since the previous release")

    if polish_skipped_reason:
        print(f"\nLLM polish: skipped ({polish_skipped_reason})")
    elif polish_validation_errors:
        print(f"\nLLM polish: VALIDATION FAILED — output discarded")
        for e in polish_validation_errors[:20]:
            print(f"  ✗ {e}")
        if len(polish_validation_errors) > 20:
            print(f"  ... ({len(polish_validation_errors) - 20} more)")
    else:
        print(f"\nLLM polish: applied")
        if polish_changed_flags:
            print(f"  refreshed {len(polish_changed_flags)} flag section(s)")
        for n in polish_notes[:10]:
            print(f"  note: {n}")
        if polish_discarded:
            print(f"  kept the page's text for {len(polish_discarded)} section(s) the LLM "
                  f"rewrote but was not allowed to change: "
                  f"{', '.join('--' + n for n in polish_discarded[:10])}"
                  f"{' ...' if len(polish_discarded) > 10 else ''}")
        if written:
            # Nothing checks the wording or the place of a new section: a reworded
            # sentence can say something else, and the model chooses the neighbours.
            print(f"\n=== Sections written by the LLM ({len(written)}) — compare each with "
                  f"the server's help text, check where a new one was placed ===")
            for name, help_text, body, place in written:
                print(f"  --{name}")
                if place:
                    print(f"    new:  {place}")
                print(f"    help: {help_text}")
                lines = [line.strip() for line in body.splitlines() if line.strip()]
                for k, line in enumerate(lines):
                    print(f"    {'page:' if k == 0 else '     '} {line}")

    failed = 0

    if mech.failed_defaults:
        failed = 1
        print(f"\n=== Default-fix FAILURES ({len(mech.failed_defaults)}) ===")
        for name, reason in mech.failed_defaults:
            print(f"  --{name}: {reason}")

    if mech.removed_from_doc:
        print(f"\n=== Removed obsolete flag sections "
              f"({len(mech.removed_from_doc)}) — server no longer reports these ===")
        for n in mech.removed_from_doc:
            print(f"  --{n}")

    if mech.missing_from_doc and (polish_skipped_reason or polish_validation_errors):
        failed = 1
        print(f"\n=== Flags missing from doc, NOT added "
              f"({len(mech.missing_from_doc)}) — re-run with LLM polish ===")
        for n in mech.missing_from_doc[:30]:
            print(f"  --{n}")
        if len(mech.missing_from_doc) > 30:
            print(f"  ... ({len(mech.missing_from_doc) - 30} more)")

    if dry_run:
        print("\n(dry-run — flags.md not written, OpenAI not called)")
    return failed


# --- Main --------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--tag", help="Dragonfly tag (e.g. v1.38.0).")
    g.add_argument("--facts", type=Path,
                   help="Pre-captured facts JSON (skips Docker).")
    ap.add_argument("--skip-pull", action="store_true",
                    help="Skip docker pull when capturing facts.")
    ap.add_argument("--refresh-facts", action="store_true",
                    help="Re-capture facts even if cached. (Cached facts from "
                         "another commit than the tag's are re-captured automatically.)")
    ap.add_argument("--refresh-source", action="store_true",
                    help="Re-parse source even if cached. (A cache from another commit "
                         "than the facts' is re-parsed automatically; re-parsing "
                         "force-fetches tags.)")
    ap.add_argument("--skip-source", action="store_true",
                    help="Skip C++ source parsing (LLM gets --helpfull only).")
    ap.add_argument("--dry-run", action="store_true",
                    help="Run the mechanical pass and print the report without writing "
                         "the page or calling OpenAI (facts may still be captured).")
    ap.add_argument("--no-llm", action="store_true",
                    help="Skip LLM polish step (mechanical pass only).")
    prev = ap.add_mutually_exclusive_group()
    prev.add_argument("--previous-tag",
                      help="The release the page currently documents (e.g. v2.0.0). Flags whose "
                           "--helpfull text changed since then are the only existing sections "
                           "the LLM may update.")
    prev.add_argument("--previous-facts", type=Path,
                      help="Pre-captured facts JSON of the previous release, instead of "
                           "--previous-tag.")
    args = ap.parse_args()

    if args.facts and not args.skip_source:
        # We need a tag to fetch source. If --facts is used without --tag,
        # try to read tag from the facts file.
        try:
            facts_preview = json.loads(args.facts.read_text(encoding="utf-8"))
            args.tag = facts_preview.get("tag")
        except Exception:
            args.tag = None
        if not args.tag:
            print("warning: --facts without --tag and tag not in facts file; "
                  "skipping source capture")
            args.skip_source = True

    if not FLAGS_PAGE.exists():
        ap.error(f"flags page not found: {FLAGS_PAGE}")

    try:
        facts = load_facts(args)
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    all_server_flags = facts["data"]["flags"]
    if not all_server_flags:
        # The mechanical pass deletes every documented flag the server does not
        # report; an empty flag set would wipe the page.
        print("ERROR: facts contain no flags; refusing to sync flags.md", file=sys.stderr)
        return 2
    user_facing_flags = filter_user_facing(all_server_flags)
    excluded = sorted(set(all_server_flags) - set(user_facing_flags))

    previous_flags: dict[str, dict] | None = None
    if args.previous_facts or args.previous_tag:
        try:
            if args.previous_facts:
                previous = json.loads(args.previous_facts.read_text(encoding="utf-8"))
            else:
                previous = dfly_refs.load_facts(
                    args.previous_tag, FACTS_DIR, f"{DRAGONFLY_IMAGE}:{args.previous_tag}",
                    skip_pull=args.skip_pull, refresh=False)
        except (RuntimeError, OSError, ValueError) as e:
            print(f"ERROR: cannot load the previous release's facts: {e}", file=sys.stderr)
            return 2
        previous_flags = previous["data"]["flags"]

    page_text = FLAGS_PAGE.read_text(encoding="utf-8")
    mech_text, mech = mechanical_pass(page_text, all_server_flags, user_facing_flags)

    polish_skipped_reason: str | None = None
    polish_validation_errors: list[str] = []
    polish_changed_flags: list[str] | None = None
    polish_notes: list[str] = []
    final_text = mech_text

    mech_sections = parse_sections(mech_text)
    help_updates = (help_text_changes(mech_sections, all_server_flags, previous_flags)
                    if previous_flags is not None else [])
    # An enum default whose section already maps the integer to the server's
    # constant has its value table.
    pending_enum = [(n, doc, server) for (n, doc, server) in mech.deferred_enum
                    if n in mech_sections
                    and not documents_enum_value(mech_sections[n].body, doc, server)]
    editable = (set(mech.missing_from_doc) | {n for n, _, _ in pending_enum}
                | {u["flag"] for u in help_updates})
    polish_discarded: list[str] = []
    polish_moved: list[str] = []

    will_run_llm = (
        not args.no_llm
        and not args.dry_run
        and bool(os.getenv("OPENAI_API_KEY"))
        and bool(editable)
    )

    if args.no_llm:
        polish_skipped_reason = "--no-llm"
    elif args.dry_run:
        polish_skipped_reason = "--dry-run (OpenAI is not called)"
    elif not os.getenv("OPENAI_API_KEY"):
        polish_skipped_reason = "OPENAI_API_KEY not set"
    elif not editable:
        polish_skipped_reason = ("nothing for the LLM to write: no new flags, no changed help "
                                 "text, no enum table to add")

    source_facts: dict[str, dict] = {}
    if will_run_llm and not args.skip_source:
        target = set(all_server_flags.keys())
        try:
            source_facts = load_or_capture_source(
                args, target, dfly_refs.facts_commit(facts),
                groups={n: f.get("group") for n, f in all_server_flags.items()},
            )
        except Exception as e:
            print(f"  warning: source capture failed ({e}); "
                  f"LLM will only have --helpfull data")
            source_facts = {}

    if will_run_llm:
        try:
            client = create_client()
        except RuntimeError as exc:
            polish_skipped_reason = str(exc)
        else:
            print(f"\nCalling OpenAI ({MODEL}) for full-page polish...")
            # Closed-world set: exactly the flags that should appear in the
            # output. Existing in the page (mechanically reconciled) plus
            # new user-facing ones to add. Upstream glog/absl flags that
            # aren't already in the doc are excluded by construction.
            must_be_present_set = (
                set(parse_sections(mech_text).keys()) | set(mech.missing_from_doc)
            )
            must_be_present = sorted(must_be_present_set)
            # Restrict ground_truth and source_facts to this set so the LLM
            # can't be tempted to add upstream flags it sees in the dict.
            gt_for_llm = {
                n: all_server_flags[n] for n in must_be_present_set
                if n in all_server_flags
            }
            sf_for_llm = {
                n: source_facts[n] for n in must_be_present_set
                if n in source_facts
            }
            enum_defaults_to_expand = [
                {"flag": n, "doc_default": doc, "server_default": server}
                for (n, doc, server) in pending_enum
            ]
            user_text = build_polish_user_text(
                mech_text, gt_for_llm, sf_for_llm, must_be_present,
                mech.missing_from_doc, enum_defaults_to_expand, help_updates,
            )
            try:
                try:
                    parsed, usage = call_llm(client, POLISH_SYSTEM, user_text)
                finally:
                    client.close()
            except Exception as e:
                polish_skipped_reason = f"LLM call failed: {e}"
            else:
                print(f"  tokens: in={usage['input_tokens']} "
                      f"out={usage['output_tokens']} "
                      f"reasoning={usage['reasoning_tokens']} "
                      f"status={usage['response_status']}")
                polished = parsed.get("markdown", "")
                polish_notes = parsed.get("notes", []) or []
                if not polished.strip():
                    polish_validation_errors.append("LLM returned empty markdown")
                else:
                    polished, dropped = deduplicate_sections(polished)
                    if dropped:
                        polish_notes.append(
                            f"auto-deduped {len(dropped)} duplicate section(s): "
                            f"{sorted(set(dropped))}"
                        )
                    polished, repaired = repair_stub_sections(polished, mech_text)
                    if repaired:
                        polish_notes.append(
                            f"auto-repaired {len(repaired)} stub section(s) "
                            f"from input: {sorted(set(repaired))}"
                        )
                    polished, restored = restore_missing_sections(
                        polished, mech_text, must_be_present_set,
                    )
                    if restored:
                        polish_notes.append(
                            f"auto-restored {len(restored)} missing section(s) "
                            f"from input: {sorted(set(restored))}"
                        )
                    polished, polish_discarded, _added, polish_moved = merge_polish(
                        mech_text, polished, editable)
                    enum_keep_int = {n: doc for (n, doc, _) in mech.deferred_enum}
                    polish_validation_errors = validate_polish(
                        polished, all_server_flags, must_be_present_set, enum_keep_int,
                    )
                    if polish_validation_errors:
                        # Save raw output so the user can inspect it.
                        debug = SOURCE_DIR.parent / "llm_debug" / f"flags_polish_validation_failed_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.md"
                        debug.parent.mkdir(parents=True, exist_ok=True)
                        debug.write_text(polished, encoding="utf-8")
                        print(f"  raw LLM output saved to "
                              f"{debug.relative_to(REPO_ROOT)} for inspection")
                    if not polish_validation_errors:
                        final_text = polished
                        polish_changed_flags = sorted(editable)

    if not args.dry_run:
        FLAGS_PAGE.write_text(final_text, encoding="utf-8")

    written: list[tuple[str, str, str, str | None]] = []
    if polish_changed_flags:
        final_sections = parse_sections(final_text)
        names = list(final_sections)
        for k, n in enumerate(names):
            if n not in editable:
                continue
            place = None
            if n in mech.missing_from_doc:
                place = section_place(names, k)
                if n in polish_moved:
                    place += " (moved: the model put it above the first section)"
            written.append((n, all_server_flags.get(n, {}).get("description", ""),
                            final_sections[n].body, place))

    return print_report(
        raw_count=len(all_server_flags),
        user_count=len(user_facing_flags),
        excluded_examples=excluded,
        mech=mech,
        polish_changed_flags=polish_changed_flags,
        polish_validation_errors=polish_validation_errors,
        polish_skipped_reason=polish_skipped_reason,
        polish_notes=polish_notes,
        dry_run=args.dry_run,
        help_updates=[u["flag"] for u in help_updates] if previous_flags is not None else None,
        polish_discarded=polish_discarded,
        pending_enum={n for n, _, _ in pending_enum},
        written=written,
    )


if __name__ == "__main__":
    sys.exit(main())
