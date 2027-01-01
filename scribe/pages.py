"""Reading and editing one page of the book."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

SECTIONS = [
    "In client words",
    "How it works",
    "Uses",
    "Recent changes",
    "Known problems",
    "A client might say",
]
STATUS = "Status:"
# A page in one of these states stays there until a person changes the line.
STICKY = ("not reviewed", "not checked")
# A page that is only a title and its files, until the model has written it.
UNWRITTEN = "not checked (not written yet"


def plain(line: str) -> str:
    """A line without its number, bullet, quotes or full stop, to compare near-copies."""
    line = re.sub(r"^\s*(?:\d+\|)?\s*(?:[-*]\s+)?", "", line)
    return " ".join(line.split()).strip(" \"'“”.").casefold()


def alike(one: str, other: str) -> float:
    return difflib.SequenceMatcher(None, plain(one), plain(other), autojunk=False).ratio()


@dataclass
class Page:
    path: str
    text: str

    @property
    def title(self) -> str:
        return self.text.split("\n", 1)[0].removeprefix("# ")

    def _uses(self, label: str) -> str:
        match = re.search(rf"^- \*\*{label}:\*\*(.*)$", self.text, re.MULTILINE)
        return match.group(1) if match else ""

    @property
    def files(self) -> set[str]:
        return set(re.findall(r"[\w./-]+\.\w+", self._uses("Files")))

    @property
    def tables(self) -> set[str]:
        without_notes = re.sub(r"\([^)]*\)", "", self._uses("Tables"))
        return set(re.findall(r"\w+", without_notes))

    @property
    def status(self) -> str:
        match = re.search(rf"^{STATUS} (.*)$", self.text, re.MULTILINE)
        return match.group(1) if match else ""

    @property
    def unwritten(self) -> bool:
        return self.status.startswith(UNWRITTEN)

    def set_status(self, status: str) -> None:
        if self.status.startswith(STICKY) and not status.startswith(STICKY):
            return
        self.text = re.sub(
            rf"^{STATUS} .*$", lambda _: f"{STATUS} {status}", self.text, count=1, flags=re.MULTILINE
        )

    def _editable(self) -> list[bool]:
        """For each line: is it inside a section Scribe may change?"""
        allowed, inside = [], False
        for line in self.text.split("\n"):
            if line.startswith("## "):
                inside = line[3:] in SECTIONS
                allowed.append(False)
            else:
                allowed.append(inside and not line.startswith("```"))
        return allowed

    def sections(self) -> list[str]:
        """For each line, the section it is in."""
        out, current = [], ""
        for line in self.text.split("\n"):
            if line.startswith("## "):
                current = line[3:]
            out.append(current)
        return out

    def numbered(self) -> str:
        return "\n".join(f"{n}| {line}" for n, line in enumerate(self.text.split("\n"), 1))

    def find(self, edit: dict) -> int | None:
        """Which editable line does a model mean? Small models rarely copy a line exactly."""
        lines = self.text.split("\n")
        ok = [i for i, yes in enumerate(self._editable()) if yes and lines[i].strip()]
        old = str(edit.get("old") or "")
        number = str(edit.get("line") or "").strip()
        at = int(number) - 1 if number.isdigit() else None
        if at in ok and (not plain(old) or alike(old, lines[at]) > 0.6):
            return at
        if not plain(old):
            return None
        same = [i for i in ok if plain(lines[i]) == plain(old)]
        if not same:
            same = [i for i in ok if alike(old, lines[i]) > 0.85]
        return same[0] if len(same) == 1 else None

    def replace_at(self, index: int, new: str) -> None:
        """Change (or with an empty `new`, remove) one line found by `find`."""
        lines = self.text.split("\n")
        if new:
            if lines[index].startswith("- ") and not new.startswith("- "):
                new = f"- {new}"
            lines[index] = new
        else:
            del lines[index]
        self.text = "\n".join(lines)

    def replace_line(self, old: str, new: str) -> bool:
        """Change one line. `old` must match exactly one editable line."""
        lines = self.text.split("\n")
        hits = [i for i, ok in enumerate(self._editable()) if ok and lines[i] == old]
        if not old.strip() or len(hits) != 1:
            return False
        if new:
            lines[hits[0]] = new
        else:
            del lines[hits[0]]
        self.text = "\n".join(lines)
        return True

    def add_bullet(self, section: str, bullet: str) -> bool:
        """Add a list item at the top (Recent changes) or bottom of a section."""
        if section not in SECTIONS:
            return False
        lines = self.text.split("\n")
        try:
            start = lines.index(f"## {section}")
        except ValueError:
            return False
        end = next(
            (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines)
        )
        items = [i for i in range(start + 1, end) if lines[i].startswith("- ")]
        if not items:
            at = start + 2
        elif section == "Recent changes":
            at = items[0]
        else:
            at = items[-1] + 1
        lines.insert(at, f"- {bullet}")
        self.text = "\n".join(lines)
        return True


def affected(pages: list[Page], changed: list[str], schema_diff: str) -> list[Page]:
    """Pages that list a changed file, or a table named in a changed migration."""
    return [
        page
        for page in pages
        if page.files & set(changed)
        or any(re.search(rf"\b{t}\b", schema_diff) for t in page.tables)
    ]
