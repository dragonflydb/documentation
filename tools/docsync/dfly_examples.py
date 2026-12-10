#!/usr/bin/env python3
"""dfly_examples.py — helper: the example blocks of a doc page, and whether the
output a page shows for a command says the same as a server reply.

docs_sync.py uses it to decide which replies of a changed example block to
replace, examples_check.py to find the examples that are wrong.

A page example is curated text: it may order a set differently than this
server run, quote a status reply, carry comments, or show sample values of an
earlier run. compare() tells such differences from the ones that mislead the
reader:

    same            equal
    comment         equal without the page's `#` / `//` comments
    format          the same values written differently: quotes around a status
                    reply, index alignment, `(empty list or set)`, the escape
                    style of a string, the digits of a float
    order           the same elements in another order, for a command whose
                    reply order is unspecified (see unordered_reply)
    volatile        the reply changes from run to run (two replies are given,
                    or the command picks at random); what does not change
                    equals the page, what changes has the same type on the page
                    and, where the runs differ in digits only, the same text
                    around the digits
    bare            the page shows no output, the server replies without an error

    number          equal after masking every run of digits (not volatile)
    volatile-shape  the reply changes from run to run and the page differs in
                    what does not change, or has another layout
    nodata          the server has no data ((nil), empty, 0) where the page shows some
    bare-error      the page shows no output, the server replies with an error
    error-text      both are errors, with different texts
    error           the server replies with an error, the page shows a result
    mismatch        anything else

The first six are COSMETIC: the example is right as it stands. The rest are
differences a human has to look at; they are never decided here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

PROMPT = "dragonfly> "

COSMETIC = frozenset({"same", "comment", "format", "order", "volatile", "bare"})
# Least to most severe; a block is as bad as its worst command.
SEVERITY = ("same", "comment", "format", "order", "volatile", "bare", "number",
            "volatile-shape", "nodata", "bare-error", "error-text", "mismatch", "error",
            "failed", "not-run")
RANK = {name: rank for rank, name in enumerate(SEVERITY)}


# --- Fenced blocks ------------------------------------------------------------

_FENCE_OPEN_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<ticks>`{3,})(?P<info>[^`]*)$")


@dataclass(frozen=True)
class FencedBlock:
    start: int              # offset of the opening fence line in the text
    end: int                # offset after the closing fence line, without its newline
    line: int               # 1-based line number of the opening fence
    indent: str             # whitespace before the fences (a block inside a list item)
    info: str               # info string, e.g. "shell" or "bash"
    opening: str            # the opening fence line as written
    closing: str            # the closing fence line as written
    body: tuple[str, ...]   # the lines between the fences, without `indent`

    def render(self, body: list[str]) -> str:
        """The block with another body, fences and indentation as written."""
        return "\n".join([self.opening] + [self.indent + line if line else line
                                           for line in body] + [self.closing])


def fenced_blocks(text: str) -> list[FencedBlock]:
    """Every fenced code block of `text`, whatever its info string or
    indentation. A fence that is never closed is not a block."""
    blocks: list[FencedBlock] = []
    offset = 0
    open_match = None
    open_offset = open_line = 0
    body: list[str] = []
    for number, raw in enumerate(text.split("\n"), 1):
        if open_match is None:
            m = _FENCE_OPEN_RE.match(raw)
            if m:
                open_match, open_offset, open_line, body = m, offset, number, []
        else:
            stripped = raw.strip()
            ticks = open_match.group("ticks")
            if stripped.startswith(ticks) and not stripped.strip("`"):
                indent = open_match.group("indent")
                blocks.append(FencedBlock(
                    start=open_offset, end=offset + len(raw), line=open_line, indent=indent,
                    info=open_match.group("info").strip(), opening=open_match.group(0),
                    closing=raw,
                    body=tuple(line[len(indent):] if line.startswith(indent) else line.lstrip(" \t")
                               for line in body)))
                open_match = None
            else:
                body.append(raw)
        offset += len(raw) + 1
    return blocks


@dataclass(frozen=True)
class Example:
    command: str             # the text after the prompt, stripped
    output: tuple[str, ...]  # the lines up to the next prompt, as written
    index: int               # index of the prompt line in the block body


def block_examples(body: tuple[str, ...] | list[str]) -> tuple[list[str], list[Example]]:
    """(lines before the first prompt, the `dragonfly>` commands with the
    output the page shows for each)."""
    preamble: list[str] = []
    examples: list[Example] = []
    start = None
    for index, line in enumerate(body):
        if line.startswith(PROMPT):
            if start is not None:
                examples.append(Example(body[start][len(PROMPT):].strip(),
                                        tuple(body[start + 1:index]), start))
            start = index
        elif start is None:
            preamble.append(line)
    if start is not None:
        examples.append(Example(body[start][len(PROMPT):].strip(),
                                tuple(body[start + 1:]), start))
    return preamble, examples


def _sort_get_before(text: str) -> bool:
    """`text` is a SORT command up to a `GET `: the `#` that follows it is the
    pattern for the element itself (`SORT mylist BY weight_* GET # GET object_*`)."""
    words = text.split()
    return (len(words) > 2 and words[0].upper() in ("SORT", "SORT_RO")
            and words[-1].upper() == "GET")


def command_without_comment(command: str) -> str:
    """The command line without a trailing ` # comment`. A `#` inside quotes is
    an argument, and so is the `#` of `SORT key GET #`. redis-cli has no
    comments: it would send `#` and the words after it as arguments."""
    quote = None
    i = 0
    while i < len(command):
        ch = command[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif (ch == "#" and i and command[i - 1] in " \t"
              and (i + 1 == len(command) or command[i + 1] in " \t")
              and not _sort_get_before(command[:i])):
            return command[:i].rstrip()
        i += 1
    return command


# --- redis-cli output ---------------------------------------------------------

ERROR_LINE_RE = re.compile(r"^[ \t]*(?:\d+[)#~>][ \t]+)*\(error\)[ \t]")
_PREFIX_RE = re.compile(r"[ \t]*(\d+)([)#~>])(?:[ \t]+|$)")
_MAP_KEY_RE = re.compile(r'("(?:[^"\\]|\\.)*"|\S+) => ')
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+(?=[eE]))(?:[eE][+-]?\d+)?$")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "a": "\a", "b": "\b", "\\": "\\", '"': '"'}
EMPTY_VALUES = frozenset({("nil",), ("empty", "array"), ("empty", "hash"), ("empty", "set"),
                          ("i", 0), ("s", "")})


def clean(lines) -> list[str]:
    """Non-blank lines without trailing whitespace."""
    return [line.rstrip() for line in lines if line.strip()]


def is_error(lines) -> bool:
    return any(ERROR_LINE_RE.match(line) for line in lines)


def _unquote(text: str) -> str | None:
    """The string a redis-cli `"..."` token stands for, or None if `text` is not one."""
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        return None
    out: list[str] = []
    body = text[1:-1]
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == '"':
            return None  # an unescaped quote: two tokens, not one string
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= len(body):
            return None
        nxt = body[i + 1]
        if nxt == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", body[i + 2:i + 4]):
            out.append(chr(int(body[i + 2:i + 4], 16)))
            i += 4
        elif nxt in _ESCAPES:
            out.append(_ESCAPES[nxt])
            i += 2
        else:
            out.append(nxt)
            i += 2
    return "".join(out)


def value_key(text: str, json_text: bool = False) -> tuple:
    """What a reply value says, apart from how redis-cli or the page writes it.
    A quoted string and the same bare text are one value (`"PONG"`, PONG)."""
    text = text.strip()
    if text in ("(empty array)", "(empty list or set)"):
        return ("empty", "array")
    if text in ("(empty hash)", "(empty set)"):
        return ("empty", text[7:-1])
    if text == "(nil)":
        return ("nil",)
    if text in ("(true)", "(false)"):
        return ("b", text == "(true)")
    m = re.fullmatch(r"\(integer\) (-?\d+)", text)
    if m:
        return ("i", int(m.group(1)))
    m = re.fullmatch(r"\(double\) (\S+)", text)
    if m:
        try:
            return ("d", float(m.group(1)))
        except ValueError:
            return ("d", m.group(1))
    if text.startswith("(error) "):
        return ("e", text[8:].strip())
    string = _unquote(text)
    if string is None:
        string = text
    if _FLOAT_RE.match(string):
        try:
            return ("f", float(string))
        except ValueError:
            pass
    if json_text and string[:1] in "{[":
        try:
            return ("j", json.dumps(json.loads(string), sort_keys=True))
        except ValueError:
            pass
    return ("s", string)


def value_kind(key: tuple) -> str:
    return key[0]


Element = tuple[tuple, tuple]  # (path of indices, value key)


def _parse(lines: list[str], json_text: bool = False) -> list[tuple[int, int, tuple, tuple]] | None:
    """(line index, column where the line's value starts, path, value key) for
    every value of a redis-cli reply; None when the layout cannot be read."""
    parsed: list[tuple[int, int, tuple, tuple]] = []
    stack: list[tuple[int, int, str]] = []  # (column of the first digit, of the mark, index+mark)

    def prefixes(text: str, pos: int) -> tuple[list[tuple[int, int, str]], int]:
        found = []
        while True:
            m = _PREFIX_RE.match(text, pos)
            if not m:
                return found, pos
            found.append((m.start(1), m.start(2), m.group(1) + m.group(2)))
            pos = m.end()

    for number, line in enumerate(lines):
        tokens, pos = prefixes(line, 0)
        if not tokens:
            if line[:1] in " \t" and stack:
                return None  # an indented line without an index inside an array
            stack = []
            parsed.append((number, 0, (), value_key(line, json_text)))
            continue
        first = tokens[0]
        level = None
        for depth in range(len(stack) - 1, -1, -1):
            if stack[depth][0] == first[0] or stack[depth][1] == first[1]:
                level = depth
                break
        if level is None:
            if parsed:
                return None  # indented like no element before it
            level = 0
        stack = stack[:level] + tokens
        value_start = pos
        shift = 0
        while stack[-1][2].endswith("#"):
            m = _MAP_KEY_RE.match(line, pos)
            if not m:
                break
            path = tuple(entry[2] for entry in stack)
            parsed.append((number, value_start, path + ("key",), value_key(m.group(1), json_text)))
            # redis-cli puts the later elements of a map value under the map
            # key, not under the first index of the value.
            shift += pos - m.end()
            nested, pos = prefixes(line, m.end())
            if not nested:
                break
            stack = stack + [(digit + shift, mark + shift, text) for digit, mark, text in nested]
        parsed.append((number, value_start, tuple(entry[2] for entry in stack),
                       value_key(line[pos:], json_text)))
    return parsed


def reply_elements(lines: list[str], json_text: bool = False) -> list[Element] | None:
    """The values of a redis-cli reply with their place in it: the path of
    array indices and the value. Index padding (` 1)` in an array of ten) and
    the indentation it causes do not matter. None when the layout cannot be
    read, e.g. a page that indents the elements of one array differently."""
    parsed = _parse(lines, json_text)
    return None if parsed is None else [(path, value) for _n, _c, path, value in parsed]


def _tree(elements: list[Element]):
    """Nested lists of value keys from reply_elements(). Lines without an
    index (a status reply, verbatim text) stay one ordered unit."""
    if any(not path for path, _value in elements):
        if len(elements) == 1:
            return elements[0][1]
        return ("text", tuple(elements))
    root: dict = {}
    for path, value in elements:
        node = root
        for step in path:
            node = node.setdefault(step, {})
        node[None] = value

    def build(node):
        children = [build(child) for step, child in node.items() if step is not None]
        if not children:
            return node.get(None)
        return ([node[None]] if None in node else []) + children
    return build(root)


# --- Commands whose reply order is unspecified ---------------------------------

# The collection is the reply itself.
_UNORDERED = frozenset({
    "ACL CAT", "ACL LIST", "ACL USERS", "FT._LIST", "HKEYS", "HVALS", "KEYS",
    "PUBSUB CHANNELS", "PUBSUB SHARDCHANNELS", "SDIFF", "SINTER", "SMEMBERS", "SPOP",
    "SRANDMEMBER", "SUNION",
})
# The collection is the second element; the first is the cursor.
_UNORDERED_SCAN = frozenset({"SCAN", "SSCAN"})
# Flat field/value pairs.
_UNORDERED_PAIRS = frozenset({"CONFIG GET", "HGETALL"})
# Sorted only with ASC or DESC.
_UNORDERED_GEO = frozenset({"GEORADIUS", "GEORADIUSBYMEMBER", "GEORADIUSBYMEMBER_RO",
                            "GEORADIUS_RO", "GEOSEARCH"})


def unordered_reply(command: str) -> str | None:
    """How the reply of `command` may be reordered without changing what it
    says: "set" (its elements), "scan" (the elements after the cursor),
    "pairs" (field/value pairs), "json" (members of JSON objects and the
    matches of a multi-path), or None when the order is part of the reply."""
    words = command.split()
    if not words:
        return None
    name = words[0].upper()
    two = " ".join(words[:2]).upper()
    if name in _UNORDERED or two in _UNORDERED:
        return "set"
    if name in _UNORDERED_SCAN:
        return "scan"
    if name in _UNORDERED_PAIRS or two in _UNORDERED_PAIRS:
        return "pairs"
    if name in _UNORDERED_GEO and not {"ASC", "DESC"} & {w.upper() for w in words[1:]}:
        return "set"
    if name.startswith("JSON.") and name != "JSON.MGET":
        return "json"
    return None


# The reply is a random pick. Later replies of the same session may depend on it.
_RANDOM = frozenset({"HRANDFIELD", "RANDOMKEY", "SPOP", "SRANDMEMBER", "ZRANDMEMBER"})


def random_reply(command: str) -> bool:
    """The command picks its reply at random. Two runs may pick the same, so
    two equal replies do not show that the reply is fixed."""
    words = command.split()
    return bool(words) and words[0].upper() in _RANDOM


def _sorted(nodes: list) -> list:
    return sorted(nodes, key=repr)


def _unordered_key(tree, how: str):
    if not isinstance(tree, list):
        return tree
    if how == "set":
        return _sorted(tree)
    if how == "scan":
        return [tree[0]] + [_sorted(node) if isinstance(node, list) else node
                            for node in tree[1:]]
    if how == "pairs":
        if all(isinstance(node, list) for node in tree):
            return _sorted(tree)  # RESP3: one map entry per element
        if len(tree) % 2:
            return tree
        return _sorted([tree[i:i + 2] for i in range(0, len(tree), 2)])
    def deep(node):
        return _sorted([deep(child) for child in node]) if isinstance(node, list) else node
    return deep(tree)


# --- Comments -----------------------------------------------------------------

def _strip_inline_comment(line: str) -> str:
    in_quotes = False
    i = 0
    while i < len(line):
        ch = line[i]
        if in_quotes:
            if ch == "\\":
                i += 1
            elif ch == '"':
                in_quotes = False
        elif ch == '"':
            in_quotes = True
        elif ((ch == "#" or line.startswith("//", i)) and i and line[i - 1] in " \t"):
            end = i + (1 if ch == "#" else 2)
            if end == len(line) or line[end] in " \t":
                return line[:i].rstrip()
        i += 1
    return line


def without_comments(page: list[str], reply: list[str]) -> list[str]:
    """The page output without `#` / `//` comment lines and trailing comments.
    A line the reply has as well (an INFO section header) is output."""
    real = set(reply)
    out: list[str] = []
    for line in page:
        if line in real:
            out.append(line)
        elif not line.lstrip().startswith(("#", "//")):
            out.append(_strip_inline_comment(line))
    return [line for line in out if line.strip()]


# --- Comparison ---------------------------------------------------------------

def _mask(key: tuple) -> tuple:
    return tuple(re.sub(r"\d+", "N", str(part)) for part in key)


_HEX_ONLY_RE = re.compile(r"[0-9a-fA-F]*")


def _sample_of(page: tuple, reply: tuple, other: tuple) -> bool:
    """Whether the page's value can be a sample of a reply value that the other
    run gives differently. It has to be of the same type. For a string more
    can be said in two cases. Both runs give hex digits only (a number, a
    hash, a random password): the page has to show hex digits too. The runs
    give the same text with other digits (an address or a counter in a line
    of `name=value` fields, an id): the page has to show that text around
    digits of its own, so a field the page lacks is no sample value."""
    if value_kind(page) != value_kind(reply):
        return False
    if value_kind(reply) != "s" or value_kind(other) != "s":
        return True
    if _HEX_ONLY_RE.fullmatch(reply[1]) and _HEX_ONLY_RE.fullmatch(other[1]):
        return bool(_HEX_ONLY_RE.fullmatch(page[1]))
    if _mask(reply) == _mask(other):
        return _mask(page) == _mask(reply)
    return True


def compare(page_lines, reply_lines, command: str = "", other_reply=None,
            random: bool = False) -> str:
    """Class of the difference between the output a page shows for `command`
    and the server's reply (see the module docstring). `other_reply` is the
    reply of a second, independent run of the same commands; without it a
    reply that changes from run to run cannot be recognised. `random` says
    that the reply depends on a random pick (random_reply() of this command or
    of one before it in the session): the page shows one of the possible
    replies, so only the layout and the types of the values are compared."""
    page, reply = clean(page_lines), clean(reply_lines)
    if page == reply:
        return "same"
    shown = without_comments(page, reply)
    if shown == reply:
        return "comment"
    if not shown:
        return "bare-error" if is_error(reply) else "bare"
    how = unordered_reply(command)
    as_json = how == "json"
    page_el, reply_el = reply_elements(shown, as_json), reply_elements(reply, as_json)
    readable = page_el is not None and reply_el is not None
    if readable and page_el == reply_el:
        return "format"
    if readable and how and _unordered_key(_tree(page_el), how) == _unordered_key(
            _tree(reply_el), how):
        return "order"
    page_error, reply_error = is_error(shown), is_error(reply)
    if reply_error:
        return "error-text" if page_error else "error"
    if random:
        if (readable and len(page_el) == len(reply_el)
                and all(p[0] == r[0] and value_kind(p[1]) == value_kind(r[1])
                        for p, r in zip(page_el, reply_el))):
            return "volatile"
        return "volatile-shape"
    if other_reply is not None and clean(other_reply) != reply:
        other_el = reply_elements(clean(other_reply), as_json)
        if (readable and other_el is not None and len(page_el) == len(reply_el) == len(other_el)
                and all(p[0] == r[0] == o[0] and (p[1] == r[1] if r[1] == o[1]
                                                   else _sample_of(p[1], r[1], o[1]))
                        for p, r, o in zip(page_el, reply_el, other_el))):
            return "volatile"
        return "volatile-shape"
    if readable and len(page_el) == len(reply_el) and all(
            p[0] == r[0] and _mask(p[1]) == _mask(r[1]) for p, r in zip(page_el, reply_el)):
        return "number"
    if readable and len(reply_el) == 1 and reply_el[0][1] in EMPTY_VALUES:
        return "nodata"
    return "mismatch"


def is_cosmetic(difference: str) -> bool:
    return difference in COSMETIC
