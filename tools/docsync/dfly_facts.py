#!/usr/bin/env python3
"""dfly_facts.py — Capture runtime facts from a Dragonfly Docker image.

Boots the official Dragonfly Docker image at the given tag, queries the live
server for its registered commands, ACL categories, INFO sections and config,
runs `dragonfly --helpfull` in a separate ephemeral container to capture flag
defaults, then tears everything down and writes a JSON snapshot.

This is the runtime oracle for DocSync v2 drift detection. Paired with
source_index.py (static) it provides ground truth for every fact a doc page
might claim.

Usage:
    python tools/docsync/dfly_facts.py --tag v1.38.0
    python tools/docsync/dfly_facts.py --tag v1.38.0 \\
        --output tools/generated/facts/v1.38.0.json
    python tools/docsync/dfly_facts.py --tag v1.38.0 --skip-pull

Output JSON shape (top level):
    {
      "schema_version": 1,
      "tag": "v1.38.0",
      "meta": {
        "captured_at": "2026-...Z",
        "image_digest": "sha256:...",
        "image_id": "sha256:...",
        "image_local_build": false,       # true for build_prerelease_image.sh output
        "dragonfly_version": "dragonfly v1.38.0-<sha>",
        "dragonfly_commit": "<sha>",      # consumers compare this to the tag's commit
        "runtime_config": { "maxmemory": "...", ... }   # volatile, host-dependent
      },
      "data": {
        "commands":        { "BITCOUNT": {arity, flags, ...}, ... },
        "acl_categories":  { "@read": ["GET","MGET",...], ... },
        "command_acl":     { "GET": ["@read","@string","@fast"], ... },
        "flags":           { "tiered_storage_write_depth": {default,description,type,group}, ... },
                           # plus "current" for a flag --helpfull prints with `currently: X;`
        "info_sections":   ["Server","Clients",...]
      }
    }

`data` is bit-stable across runs on the same tag. `meta` is volatile by design
(captured_at varies; runtime_config holds CONFIG GET output where some values
like maxmemory are auto-detected from host memory).

The image must be built from the commit the tag points to upstream; a stale
local image (e.g. after a draft release tag moved), or a tag that does not exist
upstream, aborts the capture. That check needs `git ls-remote` access to GitHub
and is skipped with a warning otherwise.
Docker is never allowed to pull implicitly: with --skip-pull the image must
exist locally.
For reproducibility tests: `jq -S .data <out>.json | sha256sum` should be
identical between two runs on the same tag.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import redis

try:
    from .dfly_refs import docker_pull, image_version, short, upstream_tag_lookup
except ImportError:  # Direct execution: python tools/docsync/dfly_facts.py
    from dfly_refs import docker_pull, image_version, short, upstream_tag_lookup

DRAGONFLY_IMAGE = "docker.dragonflydb.io/dragonflydb/dragonfly"
SCHEMA_VERSION = 1
PING_TIMEOUT_S = 30
ANSI_RE = re.compile(r"\x1b\[[\d;]*m")


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


# --- Docker -------------------------------------------------------------------

def docker_image_labels(image_ref: str) -> tuple[str, dict]:
    """(image ID, config labels) of a local image."""
    p = run(["docker", "image", "inspect", "--format",
             "{{json .Id}}\t{{json .Config.Labels}}", image_ref])
    image_id, labels = p.stdout.strip().split("\t", 1)
    return json.loads(image_id), json.loads(labels) or {}


def docker_image_digest(image_ref: str) -> str:
    p = run(["docker", "inspect", "--format", "{{index .RepoDigests 0}}", image_ref], check=False)
    out = p.stdout.strip()
    if "@" in out:
        return out.split("@", 1)[1]
    return ""


def docker_run_dragonfly(image_ref: str, name: str) -> str:
    """Boot Dragonfly detached. Return container IP on bridge network."""
    run(["docker", "run", "-d", "--pull=never", "--name", name, image_ref])
    p = run([
        "docker", "inspect", name,
        "--format", "{{.NetworkSettings.Networks.bridge.IPAddress}}",
    ])
    ip = p.stdout.strip()
    if not ip:
        raise RuntimeError(f"could not determine bridge IP for container {name}")
    return ip


def docker_rm(name: str) -> None:
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def docker_helpfull(image_ref: str) -> str:
    """Run `dragonfly --helpfull` in an ephemeral container and return raw stdout."""
    p = subprocess.run(
        ["docker", "run", "--rm", "--pull=never", "--entrypoint", "dragonfly",
         image_ref, "--helpfull"],
        capture_output=True, text=True,
    )
    return p.stdout


# --- Connection ---------------------------------------------------------------

def wait_for_ping(ip: str, port: int = 6379, timeout: float = PING_TIMEOUT_S) -> redis.Redis:
    deadline = time.time() + timeout
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            r = redis.Redis(host=ip, port=port, socket_timeout=2, decode_responses=True)
            if r.ping():
                return r
        except (redis.RedisError, OSError) as e:
            last_err = e
        time.sleep(0.3)
    raise RuntimeError(f"Dragonfly never responded to PING within {timeout}s ({last_err})")


# --- Fact capture -------------------------------------------------------------

def capture_commands(r: redis.Redis) -> dict:
    """COMMAND → {NAME: {arity, flags, first_key_pos, last_key_pos, step_count}}.

    redis-py 7.x returns this already parsed as a dict.
    Sub-commands (e.g. ACL DELUSER) are top-level keys.
    """
    raw = r.execute_command("COMMAND")
    out: dict[str, dict] = {}
    if isinstance(raw, dict):
        for name, entry in raw.items():
            if isinstance(entry, dict):
                out[name.upper()] = {
                    "arity": entry.get("arity"),
                    "flags": sorted(entry.get("flags", []) or []),
                    "first_key_pos": entry.get("first_key_pos"),
                    "last_key_pos": entry.get("last_key_pos"),
                    "step_count": entry.get("step_count"),
                }
    elif isinstance(raw, list):
        # Older redis-py: list-of-lists fallback
        for entry in raw:
            if isinstance(entry, list) and len(entry) >= 6:
                name = (entry[0] or "").upper()
                out[name] = {
                    "arity": entry[1],
                    "flags": sorted(entry[2] or []),
                    "first_key_pos": entry[3],
                    "last_key_pos": entry[4],
                    "step_count": entry[5],
                }
    return dict(sorted(out.items()))


def capture_acl(r: redis.Redis) -> tuple[dict, dict]:
    """Return (acl_categories, command_acl).

    acl_categories: {"@read": ["GET","MGET",...], ...}
    command_acl:    {"GET": ["@read","@fast","@string"], ...}  (inverted, per-command)
    """
    cats_raw = r.execute_command("ACL", "CAT") or []
    cats = sorted(c.lower() for c in cats_raw if isinstance(c, str))
    acl_categories: dict[str, list[str]] = {}
    command_acl: dict[str, list[str]] = {}
    for cat in cats:
        # ACL CAT accepts the lowercase form too
        members = r.execute_command("ACL", "CAT", cat) or []
        members_clean = sorted(m.upper() for m in members if isinstance(m, str))
        acl_categories[f"@{cat}"] = members_clean
        for m in members_clean:
            command_acl.setdefault(m, []).append(f"@{cat}")
    for m in command_acl:
        command_acl[m] = sorted(set(command_acl[m]))
    return dict(sorted(acl_categories.items())), dict(sorted(command_acl.items()))


def capture_info_sections(container_name: str) -> list[str]:
    """Return INFO section names by shelling out to redis-cli inside the container.

    redis-py 7.x auto-parses INFO into a flat dict and drops `# Section` markers,
    so we get raw text via the bundled redis-cli instead.
    """
    p = run(["docker", "exec", container_name, "redis-cli", "INFO"])
    sections = []
    for line in p.stdout.split("\n"):
        line = line.strip()
        if line.startswith("# "):
            sections.append(line[2:].strip())
    return sorted(set(sections))


def capture_config(r: redis.Redis) -> dict:
    """CONFIG GET * → dict (sorted)."""
    raw = r.execute_command("CONFIG", "GET", "*")
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        out = {str(k): str(v) for k, v in raw.items()}
    elif isinstance(raw, list):
        # Even-indexed = keys, odd = values
        for k, v in zip(raw[0::2], raw[1::2]):
            out[str(k)] = str(v)
    return dict(sorted(out.items()))


# --- --helpfull parser --------------------------------------------------------

_FLAGS_FROM_RE = re.compile(r"^\s*Flags from\s+(.+?):\s*$")
# A flag name is a C++ identifier: `--MAXSEARCHRESULTS` is a flag like any other.
_FLAG_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_FLAG_LINE_RE = re.compile(rf"^(?P<indent>[ \t]+)--(?P<name>{_FLAG_NAME})(?![A-Za-z0-9_])")
_FLAG_BODY_RE = re.compile(
    rf"^--(?P<name>{_FLAG_NAME})\s*"
    r"\((?P<desc>.*?)\)\s*;?\s*"
    r"(?:type:\s*(?P<type>\S+);?\s*)?"
    r"default:\s*(?P<default>.*?)"
    # Printed only for a flag whose value was changed before the help was printed.
    r"(?:;\s*currently:\s*(?P<current>.*?))?;?\s*$",
    re.DOTALL,
)


def parse_helpfull(text: str) -> dict:
    """Parse `dragonfly --helpfull` output into {flag: {default, description, type, group}}.

    abseil prints a flag as `    --name (help); default: X;` under the
    `  Flags from <file>:` header of its file and wraps it at 80 columns, with the
    wrapped lines indented further. A wrapped line can begin with the name of
    another flag (`      --aof_rewrite_min_size. 0 disables ...`), so an entry is
    told from a wrapped line by its indentation, not by its text.

    Raises RuntimeError for an entry it cannot parse: flags_sync deletes the
    section of every flag the facts do not list and never adds a section for a
    flag they lack, so a skipped entry must not go unnoticed.
    """
    text = ANSI_RE.sub("", text)
    lines = text.split("\n")
    first_group = next((i for i, line in enumerate(lines) if _FLAGS_FROM_RE.match(line)),
                       len(lines))
    entry_indent = min((len(m.group("indent"))
                        for m in map(_FLAG_LINE_RE.match, lines[first_group:]) if m), default=0)

    def entry_name(line: str) -> str | None:
        m = _FLAG_LINE_RE.match(line)
        return m.group("name") if m and len(m.group("indent")) == entry_indent else None

    flags: dict[str, dict] = {}
    unparsed: list[str] = []
    current_group: str | None = None
    i = first_group
    while i < len(lines):
        line = lines[i]
        m = _FLAGS_FROM_RE.match(line)
        if m:
            current_group = m.group(1).strip()
            i += 1
            continue
        name = entry_name(line)
        if name is None:
            i += 1
            continue
        block = [line.strip()]
        i += 1
        while i < len(lines):
            nxt = lines[i]
            if entry_name(nxt) or _FLAGS_FROM_RE.match(nxt):
                break
            # The text after the last flag is not indented.
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= entry_indent:
                break
            if nxt.strip():
                block.append(nxt.strip())
            i += 1
        mb = _FLAG_BODY_RE.match(" ".join(block))
        if not mb:
            unparsed.append(name)
            continue
        flags[name] = {
            "default": mb.group("default").rstrip(";").strip(),
            "description": re.sub(r"\s+", " ", mb.group("desc")).strip(),
            "type": (mb.group("type") or "").strip().rstrip(";") or None,
            "group": current_group,
        }
        if mb.group("current") is not None:
            flags[name]["current"] = mb.group("current").rstrip(";").strip()
    if unparsed:
        raise RuntimeError(
            f"cannot parse {len(unparsed)} flag(s) of `dragonfly --helpfull`: "
            f"{', '.join('--' + n for n in unparsed)}. Update parse_helpfull(): facts "
            f"without these flags would make flags_sync drop or never add their sections")
    return dict(sorted(flags.items()))


# --- Atomic write -------------------------------------------------------------

def write_atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


# --- Main ---------------------------------------------------------------------

def main() -> int:
    try:
        return capture()
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print(f"ERROR: {' '.join(e.cmd)} failed: {(e.stderr or '').strip()}", file=sys.stderr)
        return 1


def capture() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--tag", required=True, help="Dragonfly tag (e.g. v1.38.0)")
    p.add_argument("--output", type=Path, default=None,
                   help="Output JSON path. Default: tools/generated/facts/<tag>.json relative to repo root.")
    p.add_argument("--skip-pull", action="store_true",
                   help="Skip docker pull (use already-cached image).")
    args = p.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    output = args.output or repo_root / "tools" / "generated" / "facts" / f"{args.tag}.json"
    image_ref = f"{DRAGONFLY_IMAGE}:{args.tag}"
    container_name = f"dfly-facts-{args.tag.replace('.', '-')}-{os.getpid()}"

    print(f"[1/5] Image {image_ref}")
    if not args.skip_pull:
        docker_pull(image_ref)
    version, commit = image_version(image_ref)
    print(f"  {version}")
    if not commit:
        # Facts without a commit could never be matched to the tag again.
        raise RuntimeError(f"`dragonfly --version` in {image_ref} has no build commit SHA "
                           f"({version}); cannot pin facts to tag {args.tag}")
    reachable, upstream = upstream_tag_lookup(args.tag)
    if reachable and not upstream:
        # Facts are keyed by tag name; a typo or branch name would pin nothing.
        raise RuntimeError(f"tag {args.tag} does not exist upstream; refusing to capture "
                           f"facts for it")
    if upstream and commit != upstream:
        raise RuntimeError(
            f"image {image_ref} was built from {short(commit)}, but tag {args.tag} "
            f"points to {short(upstream)} upstream. Rebuild or re-pull the image."
        )
    image_digest = docker_image_digest(image_ref)
    image_id, labels = docker_image_labels(image_ref)

    print(f"[2/5] Capture --helpfull (ephemeral container)...")
    helpfull_raw = docker_helpfull(image_ref)
    flags = parse_helpfull(helpfull_raw)
    print(f"  parsed {len(flags)} flags")
    if not flags:
        # An empty facts["data"]["flags"] would make flags_sync delete every
        # section of flags.md, so never write one.
        raise RuntimeError(f"`dragonfly --helpfull` in {image_ref} yielded no flags")

    print(f"[3/5] Boot {container_name}...")
    try:
        ip = docker_run_dragonfly(image_ref, container_name)
        print(f"  IP: {ip}")
        r = wait_for_ping(ip)

        print("[4/5] Capture runtime facts...")
        commands = capture_commands(r)
        print(f"  COMMAND: {len(commands)} entries")
        acl_categories, command_acl = capture_acl(r)
        print(f"  ACL CAT: {len(acl_categories)} categories, {len(command_acl)} command mappings")
        info_sections = capture_info_sections(container_name)
        print(f"  INFO sections: {info_sections}")
        config = capture_config(r)
        print(f"  CONFIG: {len(config)} entries")
    finally:
        docker_rm(container_name)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "tag": args.tag,
        "meta": {
            "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "image_digest": image_digest,
            "image_id": image_id,
            "image_local_build": "io.dragonflydb.local-build.source" in labels,
            "dragonfly_version": version,
            "dragonfly_commit": commit,
            "runtime_config": config,
        },
        "data": {
            "commands": commands,
            "acl_categories": acl_categories,
            "command_acl": command_acl,
            "info_sections": info_sections,
            "flags": flags,
        },
    }

    print(f"[5/5] Write {output}")
    write_atomic_json(output, payload)
    print(f"  wrote {output} ({output.stat().st_size:,} bytes)")
    print(f"\nReproducibility check:")
    print(f"  jq -S .data {output} | sha256sum")
    return 0


if __name__ == "__main__":
    sys.exit(main())
