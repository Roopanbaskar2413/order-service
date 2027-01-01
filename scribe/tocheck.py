"""book/to-check/: what Scribe could not put in the book, kept until a person ticks it.

One file for each pull request or push, so that two pull requests never conflict.
"""

from __future__ import annotations

import re
from pathlib import Path

DIR = "book/to-check"
HEAD = """# To check

Changes that no line of the book quotes, and lines Scribe would not write on its own.
Read each one, add to the book what is missing, then tick it (`[x]`).
Delete this file once everything in it is ticked.
"""
ITEM = re.compile(r"^- \[([ xX])\] (.*?), (PR #\d+|[0-9a-f]{7,}): (.*)$")


def path(ref: str) -> str:
    return f"{DIR}/{ref.replace('PR #', 'pr-')}.md"


def items(text: str) -> list[dict]:
    out = []
    for line in text.split("\n"):
        match = ITEM.match(line)
        if match:
            done, date, ref, body = match.groups()
            out.append({"done": done != " ", "date": date, "ref": ref, "body": body})
    return out


def key(body: str) -> str:
    return re.sub(r"` line \d+", "`", body)  # lines move as more is pushed


def render(found: list[dict]) -> str:
    lines = [f"- [{'x' if i['done'] else ' '}] {i['date']}, {i['ref']}: {i['body']}" for i in found]
    return HEAD + "\n" + "\n".join(lines) + "\n" if lines else ""


def bodies(gaps: list, suggestions: list, unchecked: list = ()) -> list[str]:
    """What a run has to hand to a person: unquoted changes, then lines it would not write."""
    return [g.text() for g in gaps] + [
        f'`{page.rsplit("/", 1)[-1]}` line not written, the code did not prove it: "{line}"'
        for page, line in suggestions
    ] + ([f"{len(unchecked)} page(s) use the changed files and were not checked, over the limit for one "
          "change: " + ", ".join(f"`{p.rsplit('/', 1)[-1]}`" for p in unchecked[:30])
          + (" and more" if len(unchecked) > 30 else "")] if unchecked else [])


def of(ref: str) -> list[dict]:
    file = Path(path(ref))
    return items(file.read_text()) if file.exists() else []


def open_elsewhere(ref: str) -> set[str]:
    """What other runs already list and nobody has ticked."""
    return {
        key(i["body"]) for file in Path(DIR).glob("*.md")
        for i in items(file.read_text()) if not i["done"] and i["ref"] != ref
    }


def _write(ref: str, found: list[dict]) -> None:
    file = Path(path(ref))
    if found:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(render(found))
    elif file.exists():
        file.unlink()


def save(ref: str, date: str, new: list[str]) -> None:
    """Make `ref`'s list these items, keeping ticks. What is now covered leaves it."""
    before = of(ref)
    ticked = {key(i["body"]) for i in before if i["done"]}
    dates = {key(i["body"]): i["date"] for i in before}
    seen = open_elsewhere(ref)
    found = []
    for body in new:  # the same text twice in one file is two places, so both stay
        if key(body) not in seen:
            found.append({"done": key(body) in ticked, "date": dates.get(key(body), date),
                          "ref": ref, "body": body})
    _write(ref, found)


def waiting(ref: str) -> list[dict]:
    return [i for i in of(ref) if not i["done"]]


def tick(number: str, ref: str) -> int:
    """Tick open item `number` (or "all") of this run. Returns how many were ticked."""
    found = of(ref)
    open_items = [i for i in found if not i["done"]]
    if number == "all":
        chosen = open_items
    elif number.isdigit() and 0 < int(number) <= len(open_items):
        chosen = [open_items[int(number) - 1]]
    else:
        return 0
    for item in chosen:
        item["done"] = True
    if chosen:
        _write(ref, found)
    return len(chosen)
