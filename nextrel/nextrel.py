#!/usr/bin/env python3
"""Issue the next release codename from the user's Markdown queue."""
import fcntl
import os
from pathlib import Path
import random
import re
import string
import sys
from tempfile import NamedTemporaryFile

if __name__ == "__main__":
    sys.dont_write_bytecode = True
from codex_call import Codex, CodexError

HISTORY = Path(__file__).resolve().with_name("release-codenames.txt")
LETTERS = string.ascii_uppercase
HEADER = "\n# Release names\n" + "-" * 58 + "\n"
THEMES = ("rivers", "islands", "towns", "mountains", "plants", "birds",
          "animals", "mythological figures", "stars", "minerals", "flowers")
SCHEMA = {
    "type": "object",
    "properties": {"names": {"type": "array", "items": {"type": "string"}}},
    "required": ["names"],
    "additionalProperties": False,
}


def valid(name):
    return isinstance(name, str) and 1 <= len(name) <= 9 and name.isalpha()


def parse_queue(text):
    if not text.strip():
        return HEADER, []
    header = re.match(r"\n# Release names\n-{3,}\n", text)
    if not header:
        raise ValueError("invalid queue header")
    rows = text[header.end():].splitlines()
    if len(rows) > 26:
        raise ValueError("too many queue rows")
    names = []
    for initial, row in zip(LETTERS[26 - len(rows):], rows):
        match = re.fullmatch(rf"\| {initial} \| ([^|]+) \|", row)
        if not match or not valid(match[1]) or match[1][0].upper() != initial:
            raise ValueError(f"expected a valid {initial} row in a consecutive queue ending at Z")
        names.append(match[1])
    return header[0], names


def render(header, names):
    return header + "".join(f"| {name[0].upper()} | {name} |\n" for name in names)


def generate(used, codex):
    theme = random.choice(THEMES)
    batch = {}
    needed = LETTERS
    for attempt in range(2):
        prompt = (
            f"Choose distinctive release codenames from the theme of {theme}. "
            f"Return exactly one word per initial, in this order: {' '.join(needed)}. "
            "Each word must have 1-9 letters only, start with its uppercase initial, "
            "and be unique ignoring case. No tools or file access."
        )
        if attempt:
            blocked = sorted(s for s in used if s[0].upper() in needed)
            prompt += "\nAvoid these taken names, ignoring case: " + ", ".join(blocked)
        reply = codex.ask(prompt, schema=SCHEMA).response
        if not isinstance(reply, dict) or set(reply) != {"names"}:
            raise ValueError("expected a names object from Codex")
        names = reply["names"]
        if not isinstance(names, list) or len(names) != len(needed):
            raise ValueError("wrong number of generated names")
        for initial, name in zip(needed, names):
            if not valid(name) or name[0].upper() != initial:
                raise ValueError(f"invalid generated name for {initial}")
            if name.casefold() not in used:
                batch[initial] = name
        needed = "".join(c for c in LETTERS if c not in batch)
        if not needed:
            result = [batch[c] for c in LETTERS]
            if len({s.casefold() for s in result}) != 26:
                raise ValueError("duplicate generated names")
            return result
    raise ValueError(f"generated names already used for {needed}")


def save(path, text):
    """Replace one file atomically, retaining existing permission bits."""
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            if path.exists():
                os.fchmod(tmp.fileno(), path.stat().st_mode & 0o777)
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def issue(queue, history, codex):
    # Lock a stable inode across file replacements and the entire Z rollover.
    lock = os.open(history.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = history.read_text(encoding="utf-8")
        past = [s.strip() for s in original.splitlines() if s.strip()]
        used = {s.casefold() for s in past}
        if not past or not all(map(valid, past)) or len(used) != len(past):
            raise ValueError("empty, malformed or duplicate history")
        if queue.is_symlink() or history.is_symlink() or queue.resolve() == history.resolve():
            raise ValueError("queue and history must be separate regular files")
        header, names = parse_queue(queue.read_text(encoding="utf-8") if queue.exists() else "")
        if any(s.casefold() in used for s in names):
            raise ValueError("queue overlaps history. Check the last history entry before editing.")
        if not names:
            names = generate(used, codex)
            save(queue, render(header, names))

        name = names[0]
        separator = "" if original.endswith("\n") else "\n"
        save(history, original + separator + name + "\n")
        try:
            save(queue, render(header, names[1:]))
        except OSError:
            save(history, original)
            raise
        try:
            print(name, flush=True)
        except (OSError, ValueError) as exc:
            # A pipe can fail after a partial write. Never issue this name twice.
            raise OSError(f"{name} recorded but stdout failed: {exc}") from exc
        if len(names) == 1:
            try:
                save(queue, render(header, generate(used | {name.casefold()}, codex)))
            except (CodexError, OSError, ValueError) as exc:
                print(f"nextrel: Z issued. Refill failed: {exc}. Run again to retry.", file=sys.stderr)
    finally:
        os.close(lock)


def main():
    if len(sys.argv) != 1:
        print("Usage: nextrel.py", file=sys.stderr)
        return 2
    try:
        issue(Path.home() / "rels.md", HISTORY, Codex())
    except (CodexError, OSError, ValueError) as exc:
        print(f"nextrel: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
