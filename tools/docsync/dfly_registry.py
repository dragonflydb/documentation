"""dfly_registry.py — find command registrations in the Dragonfly C++ source.

Shared by compat_sync.py and docs_sync.py, so both read a registration the
same way.

Dragonfly registers a command as `CI{"NAME", flags, arity, ...}` followed by
chained calls, one of which names the handler:

    CI{"GET", ...}.SetAsyncHandler(CmdGet)
    CI{"BITPOS", ...}.SetHandler(&BitPos)
    CI{"SORT", ...}.HFUNC(Sort)                                HFUNC, MFUNC: macros
    CI{"EVAL", ...}.MFUNC(Eval).SetValidator(&EvalValidator)   a call after it
    CI{"FT.CREATE", ...}.SetAclCategories(kSearch).HFUNC(FtCreate)
                                                               a call before it (v2.2.0)

HFUNC and MFUNC are defined per file, and the definition says which function
the argument stands for:

    #define HFUNC(x) SetHandler(&Cmd##x)                       HFUNC(Get)    -> CmdGet
    #define HFUNC(x) SetHandler(&GenericFamily::x)             HFUNC(Rename) -> GenericFamily::Rename
    #define MFUNC(x) SetHandler([this](...) { this->x(...); }) MFUNC(Eval)   -> Eval

An entry without a handler call is an ACL-only subcommand (`CLIENT KILL`,
flagged CO::HIDDEN): its container command runs it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator

# Handler macros, defined per file.
MACRO_CALLS = frozenset({"HFUNC", "HFUNC2", "MFUNC"})
# Chained calls that name the handler function.
HANDLER_CALLS = MACRO_CALLS | {"SetHandler", "SetAsyncHandler"}

_REGISTRATION_RE = re.compile(r'(?<![A-Za-z0-9_])CI\{\s*"(?P<command>[^"]+)"')
# Whitespace and comments between the parts of a call chain.
_GAP = r"(?:\s|//[^\n]*|/\*.*?\*/)*"
_CHAINED_CALL_RE = re.compile(_GAP + r"\." + _GAP + r"(?P<name>[A-Za-z_]\w*)\s*\(", re.DOTALL)
_QUALIFIER = r"(?:[A-Za-z_]\w*\s*::\s*)*"
# HFUNC(Sort), SetHandler(&BitPos), SetHandler(&GenericFamily::Sort).
_HANDLER_ARG_RE = re.compile(
    r"\s*&?\s*(?P<qualifier>" + _QUALIFIER + r")(?P<fn>[A-Za-z_]\w*)\s*$")
# `#define HFUNC(x) <body>`; a backslash continues the body on the next line.
_MACRO_RE = re.compile(
    r"^[ \t]*#[ \t]*define[ \t]+(?P<name>[A-Za-z_]\w*)\([ \t]*(?P<param>[A-Za-z_]\w*)[ \t]*\)"
    r"(?P<body>(?:\\\r?\n|[^\n])*)",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Registration:
    command: str                # the name as written: "GET", "ACL SETUSER", "FT.CREATE"
    body: str                   # the rest of CI{...}: flags, arity, key positions, ACL
    handler: str | None         # the handler call's argument: "Sort" of HFUNC(Sort);
                                # None: ACL-only entry
    functions: tuple[str, ...]  # names the handler may be defined under, best first:
                                # ("GenericFamily::Sort",); empty without a handler
    calls: tuple[str, ...]      # the chained calls, in order
    start: int                  # offset of `CI{`
    end: int                    # offset after the last chained call

    @property
    def hidden(self) -> bool:
        return "HIDDEN" in self.body


def find_matching(text: str, open_pos: int, open_ch: str = "{", close_ch: str = "}") -> int:
    """Index of the brace matching the one at open_pos, or -1. C/C++ aware:
    braces inside // and /* */ comments, "strings" and 'char' literals don't
    count (else an apostrophe truncates the capture). A ' between digits is a
    digit separator (100'000), not a char literal."""
    depth = 0
    i = open_pos
    n = len(text)
    state: str | None = None  # None | "line" | "block" | '"' | "'"
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "line":
            if c == "\n":
                state = None
        elif state == "block":
            if c == "*" and nxt == "/":
                state = None
                i += 2
                continue
        elif state in ('"', "'"):
            if c == "\\":
                i += 2
                continue
            if c == state:
                state = None
        elif c == "/" and nxt == "/":
            state = "line"
            i += 2
            continue
        elif c == "/" and nxt == "*":
            state = "block"
            i += 2
            continue
        elif c in ('"', "'"):
            if c == "'" and i > 0 and text[i - 1].isdigit() and nxt.isdigit():
                i += 1  # digit separator (100'000), not a char literal
                continue
            state = c
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


# What may stand between the start of a line and the name in a function
# definition: `static`, `const`, `std::optional<T>`, `OpResult<vector<string>>*`,
# `decltype(auto)`, `[[nodiscard]]`. Statements that end in `{` are not
# definitions, so their keywords are not specifiers: `return Foo(x, [] {`.
_NOT_A_SPECIFIER = (r"(?!(?:return|co_return|co_await|co_yield|else|case|throw|new|delete|if|"
                    r"while|for|switch|do|goto|using|typedef|namespace)\b)")
_QUALIFIED_NAME = r"[A-Za-z_]\w*(?:\s*::\s*[A-Za-z_]\w*)*"
_SPECIFIER = (_NOT_A_SPECIFIER
              + r"(?:decltype\s*\([^()]*\)|\[\[[^\]\n]*\]\]|" + _QUALIFIED_NAME
              + r"(?:<[^;{}()]*>)?)(?:[ \t]*[*&]+\s*|\s+)")
_DEFINITION_HEAD = (r"(?:^|\n)[ \t]*(?:template\s*<[^;{}()]*>\s*)?(?:" + _SPECIFIER + r")+")
# Parameters (a `= {}` default included), cv-qualifiers, a trailing return type.
_DEFINITION_TAIL = (r"\s*\((?:=\s*\{\s*\}|[^{};])*?\)\s*"
                    r"(?:(?:const|noexcept|override|final)\s*)*(?:->\s*[^;{}]+)?\{")


def find_definition(text: str, fn: str) -> tuple[int, int] | None:
    """(start, end) of the definition of function `fn` in `text`, from its
    return type (or `template <...>`) to its closing brace; None when `text`
    does not define it.

    `fn` may be qualified: "GenericFamily::Rename" does not match
    `Renamer::Rename`, while "Rename" matches a member of any class. A
    definition starts its line with a return type, so a call is not taken for
    one: `if (!tracker.Wait(timeout)) {` and `return Wait(x, [] {` are skipped,
    and so are constructors."""
    if "::" in fn:
        qualifier, base = fn.rsplit("::", 1)
        name = _QUALIFIER + r"\s*::\s*".join(
            re.escape(part.strip()) for part in qualifier.split("::")) + r"\s*::\s*"
    else:
        base, name = fn, _QUALIFIER
    definition_re = re.compile(_DEFINITION_HEAD + name + re.escape(base) + _DEFINITION_TAIL)
    for m in definition_re.finditer(text):
        open_brace = m.end() - 1
        close = find_matching(text, open_brace)
        if close > open_brace:
            start = m.start() + (1 if text[m.start()] == "\n" else 0)
            return start, close + 1
    return None


def _macro_template(body: str, param: str) -> str | None:
    """How a handler macro spells the function, with `{}` for its argument:
    "Cmd{}" for `&Cmd##x`, "GenericFamily::{}" for `&GenericFamily::x`, "{}" for
    `this->x`. None for a body of another shape."""
    param = re.escape(param)
    address = re.search(
        r"&\s*(?P<qualifier>" + _QUALIFIER + r")(?:(?P<prefix>[A-Za-z_]\w*)\s*##\s*)?"
        + param + r"\b", body)
    if address:
        return (re.sub(r"\s+", "", address.group("qualifier"))
                + (address.group("prefix") or "") + "{}")
    if re.search(r"\bthis\s*->\s*" + param + r"\b", body):
        return "{}"
    return None


def handler_macros(text: str) -> list[tuple[int, str, str | None]]:
    """(offset, macro, template) of every handler macro `text` defines; see
    _macro_template for the template."""
    return [(m.start(), m.group("name"), _macro_template(m.group("body"), m.group("param")))
            for m in _MACRO_RE.finditer(text) if m.group("name") in MACRO_CALLS]


def _handler_functions(call: str, qualifier: str, fn: str, offset: int,
                       macros: list[tuple[int, str, str | None]]) -> tuple[str, ...]:
    if call not in MACRO_CALLS:
        return (re.sub(r"\s+", "", qualifier) + fn,)
    # The definition in force: the last one above the registration.
    template = None
    for defined_at, macro, macro_template in macros:
        if macro == call and defined_at < offset:
            template = macro_template
    if template:
        return (template.format(fn),)
    # No definition in this file, or one of an unknown shape: the two spellings
    # Dragonfly uses.
    return (f"Cmd{fn}", fn)


def iter_registrations(text: str) -> Iterator[Registration]:
    """Every `CI{"NAME", ...}` registration in `text`, with the handler its call
    chain names. The chain is walked call by call, so a call before the handler
    (`.SetAclCategories(...)`) or after it (`.SetValidator(...)`) is not mistaken
    for a missing handler."""
    macros = handler_macros(text)
    for m in _REGISTRATION_RE.finditer(text):
        close_brace = find_matching(text, m.start() + len("CI"))
        if close_brace < 0:
            continue
        handler: str | None = None
        functions: tuple[str, ...] = ()
        calls: list[str] = []
        pos = close_brace + 1
        while True:
            call = _CHAINED_CALL_RE.match(text, pos)
            if not call:
                break
            close = find_matching(text, call.end() - 1, "(", ")")
            if close < 0:
                break
            name = call.group("name")
            calls.append(name)
            if handler is None and name in HANDLER_CALLS:
                arg = _HANDLER_ARG_RE.match(text[call.end():close])
                if arg:
                    handler = arg.group("fn")
                    functions = _handler_functions(name, arg.group("qualifier"), handler,
                                                   m.start(), macros)
            pos = close + 1
        yield Registration(m.group("command"), text[m.end():close_brace], handler,
                           functions, tuple(calls), m.start(), pos)
