"""Which parts of a change does no line of the book quote?

This is worked out from the diff alone. A model that answers "nothing to change", or
fails, or writes about only half of a change, cannot make the rest disappear: only a
line that was really written, quoting the code, takes a part off the list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Never read or send these.
PRIVATE = re.compile(r"(^|/)(\.env[^/]*|[^/]*\.(pem|key|p12|pfx)|[^/]*(secret|credential)[^/]*)$", re.I)
CODE = re.compile(
    r"\.(py|js|jsx|ts|tsx|go|java|kt|rb|rs|php|cs|swift|scala|c|h|cpp|sql|vue|svelte|html)$"
)
# Tests, other people's code and built files: named in the report, not described.
SKIP_DIRS = re.compile(r"(^|/)(node_modules|vendor|dist|build|\.venv|venv|tests?|__tests__|scratch|__pycache__)/")
TEST_FILE = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go)|[^/]*\.(test|spec)\.[jt]sx?|conftest\.py)$")
TRANSLATIONS = re.compile(r"(^|/)(locales?|lang|i18n|translations?)/([^/]+/)?[^/]*\.(json|ya?ml|po|mo|properties)$")
MANIFEST = re.compile(r"(^|/)(package\.json|pyproject\.toml|requirements[^/]*\.txt|go\.mod|Gemfile|Cargo\.toml|"
                      r"Dockerfile|docker-compose[^/]*\.ya?ml|\.pre-commit-config\.yaml|\.?mise\.toml|\.tool-versions)$")
MIGRATION = re.compile(r"(^|/)(alembic/versions|migrations)/[^/]+$")
# Changes here don't change what the software does.
NOT_BEHAVIOUR = re.compile(
    r"(?i)(\.(md|rst|png|jpe?g|gif|ico|svg|webp|woff2?|ttf|lock)|(^|/)(package-lock\.json|pnpm-lock\.yaml|LICENSE))$"
)
UNQUOTED = "no book line quotes it"
NEVER_SENT = "looks like it holds secrets, so it was never sent to the model"
MAX_PER_FILE = 12
MAX_ITEMS = 40  # past this, a list nobody would read: one item per file instead

_JS = (".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte")
_JS_STARTS = (r"\s*(export\s+)?(default\s+)?(async\s+)?(function\b|class\b)"
              r"|\s*(app|router)\.(get|post|put|patch|delete|use)\("
              r"|\s*(export\s+)?const\s+\w+\s*=\s*(async\s*)?(\(|function)")
STARTS = {".py": r"\s*(@|(async\s+)?def\s|class\s)", ".go": r"func\s", **dict.fromkeys(_JS, _JS_STARTS)}
# A line that turns a request down. Each one is its own part of a change.
REFUSES = {".py": r"\s*raise\b", ".go": r".*\b(errors\.New|http\.Error)\b",
           **dict.fromkeys(_JS, r"\s*throw\b|.*\.status\(\s*[45]\d\d")}
IMPORT = {".py": r"\s*(import\s+\S|from\s+\S+\s+import\b)",
          **dict.fromkeys(_JS, r"\s*(import\b|(const|let|var)\s+[\w{}\s,]+=\s*require\()")}


@dataclass(frozen=True)
class Gap:
    file: str
    line: int  # 0: the file as a whole
    code: str
    why: str = UNQUOTED

    def text(self) -> str:
        """One markdown line. The code sits in backticks, so it can't mention or link."""
        where = f"`{self.file}`" + (f" line {self.line}" if self.line else "")
        what = f": `{self.code}`" if self.code else ""
        # A line of code must not pass for one of the hidden markers in Scribe's comment.
        return f"{where}{what} ({self.why})".replace("<!--", "<! --")


@dataclass
class Unit:
    """One part of a change: a run of changed lines, cut at each new function or refusal."""

    file: str
    lines: list = field(default_factory=list)  # (sign, text, line number)


def squash(text: str) -> str:
    return " ".join(text.split())


def unsigned(quote: str) -> str:
    """A quoted diff line without its + or - (models often copy the sign too)."""
    return squash(re.sub(r"""^\s*[+-](?=[\s\w@"'()\[\]{}#*])""", "", quote))


def only_versions(path: str, diff: str) -> bool:
    """In a list of dependencies, did nothing but version numbers (and hashes) move?"""
    if not MANIFEST.search(path):
        return False
    sides = []
    for sign in "-+":
        lines = [squash(line[1:]) for line in diff.split("\n")
                 if line[:1] == sign and line[:3] != sign * 3]
        sides.append(sorted(re.sub(r"[0-9a-f]{32,}|v?\d+(\.\d+)*([-+.]?(rc|alpha|beta|a|b)\d*)?", "#", l)
                            for l in lines))
    return bool(sides[0]) and sides[0] == sides[1]


def _kind(path: str) -> str:
    return path[path.rfind("."):].lower()


def _blocks(diff: str):
    """Runs of + and - lines that sit together."""
    block, old, new = [], 0, 0
    for line in diff.split("\n"):
        if line.startswith("diff --git "):  # several commits' diffs of one file, end to end
            if block:
                yield block
            block, old, new = [], 0, 0
            continue
        header = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)", line)
        inside = old or new
        if header:
            old, new = int(header.group(1)) or 1, int(header.group(2)) or 1
        elif line.startswith("@@"):  # a diff without line numbers
            old, new = 1, 1
        sign = line[:1]
        if header or line.startswith("@@") or not inside and line.startswith(("---", "+++")):
            if block:
                yield block
            block = []
        elif sign == "+":
            block.append(("+", line[1:], new))
            new += 1
        elif sign == "-":
            block.append(("-", line[1:], old))
            old += 1
        else:
            if block:
                yield block
            block, old, new = [], old + 1 if old else 0, new + 1 if new else 0
    if block:
        yield block


def _split(path: str, block: list) -> list[list]:
    kind = _kind(path)
    side = "+" if any(sign == "+" for sign, _, _ in block) else "-"
    mine = [x for x in block if x[0] == side]
    other = [x for x in block if x[0] != side]
    starts, refuses = STARTS.get(kind), REFUSES.get(kind)
    parts, current, decorating, seen_code = [], [], False, False
    for item in mine:
        text = item[1]
        if starts and re.match(starts, text):
            decorator = text.lstrip().startswith("@")
            if current and seen_code and not decorating:
                parts.append(current)
                current = []
            decorating = decorator
        current.append(item)
        seen_code = seen_code or bool(text.strip())
    parts.append(current)

    if refuses:
        cut = []
        for part in parts:
            ends, depth, open_at = [], 0, None
            for i, (_, text, _) in enumerate(part):
                if open_at is None and re.match(refuses, text):
                    open_at, depth = i, 0
                if open_at is not None:
                    depth += text.count("(") - text.count(")")
                    if depth <= 0:
                        ends.append(i + 1)
                        open_at = None
            last = 0
            for end in ends[:-1]:  # what follows the last refusal stays with it
                cut.append(part[last:end])
                last = end
            cut.append(part[last:])
        parts = cut
    parts = [p for p in parts if p] or [[]]
    parts[0] = other + parts[0]
    return parts


def _sources(lines: list, side: str) -> dict:
    """{imported name: where from} for the one-line Python and JavaScript imports on one side."""
    found = {}
    for sign, text, _ in lines:
        if sign != side:
            continue
        python = re.match(r"\s*from\s+([\w.]+)\s+import\s+([\w., ]+)", text)
        script = re.match(r"""\s*import\s+\{?([\w, ]+)\}?\s+from\s+['"]([^'"]+)['"]""", text)
        module, names = (python.group(1), python.group(2)) if python else (
            (script.group(2), script.group(1)) if script else ("", ""))
        for name in names.split(","):
            if name.strip():
                found[name.split()[-1]] = module
    return found


def _trivial(path: str, lines: list) -> bool:
    """Only blank lines, comments, imports or lone brackets."""
    was, now = _sources(lines, "-"), _sources(lines, "+")
    if any(was[name] != now[name] for name in was.keys() & now.keys()):
        return False  # the same name now comes from other code
    kind = _kind(path)
    comment = "#" if kind == ".py" else "//"
    imports = IMPORT.get(kind)
    for side in "+-":
        depth = 0
        for sign, text, _ in lines:
            if sign != side:
                continue
            bare = text.strip()
            if depth > 0:  # inside a bracketed import
                depth += bare.count("(") + bare.count("{") - bare.count(")") - bare.count("}")
                continue
            if not bare or bare.startswith(comment) or re.fullmatch(r"[()\[\]{},:;\s]+", bare):
                continue
            if imports and re.match(imports, text):
                depth = bare.count("(") + bare.count("{") - bare.count(")") - bare.count("}")
                continue
            return False
    return True


def units(path: str, diff: str) -> list[Unit]:
    if not CODE.search(path) or MIGRATION.search(path):  # one item for the whole file
        lines = [x for block in _blocks(diff) for x in block]
        return [Unit(path, lines)]
    found = []
    for block in _blocks(diff):
        for part in _split(path, block):
            if part and not _trivial(path, part):
                found.append(Unit(path, part))
    return found


def _shown(unit: Unit) -> tuple[int, str]:
    kind = _kind(unit.file)
    if MIGRATION.search(unit.file):
        return 0, "database migration"
    if not CODE.search(unit.file):
        return 0, ""
    side = [x for x in unit.lines if x[0] == "+"] or unit.lines
    comment = "#" if kind == ".py" else "//"
    meant = [x for x in side if x[1].strip() and not x[1].strip().startswith(comment)
             and not re.match(IMPORT.get(kind, r"(?!)"), x[1])] or side
    # A route's decorator says the most; a bare one like @property says nothing.
    for pattern in (STARTS.get(kind), REFUSES.get(kind)):
        for item in meant:
            if pattern and re.match(pattern, item[1]) and not re.fullmatch(r"\s*@[\w.]+", item[1]):
                return item[2], ("" if item[0] == "+" else "removed: ") + squash(item[1])
    sign, text, number = meant[0]
    return number, ("" if sign == "+" else "removed: ") + squash(text)


def _quoted(found: list[Unit], quotes: list) -> set[int]:
    """Which units do these quotes point at? A quote that fits several points at none."""
    covered = set()
    for files, quote in quotes:
        for part in str(quote or "").split("\n"):
            part = unsigned(part)
            if len(part) < 6:
                continue
            exact, inside = [], []
            for number, unit in enumerate(found):
                if unit.file not in files:
                    continue
                lines = [squash(text) for _, text, _ in unit.lines]
                if part in lines:
                    exact.append(number)
                if any(part in line for line in lines):
                    inside.append(number)
            for hits in (exact, inside):
                if len(hits) == 1:
                    covered.add(hits[0])
                    break
    return covered


def uncovered(diffs: dict[str, str], quotes: list, hide=lambda text: text) -> list[Gap]:
    """The parts of these diffs that no quote points at. `hide` removes keys from shown code."""
    found = [u for path, diff in sorted(diffs.items()) for u in units(path, diff)]
    covered = _quoted(found, quotes)
    by_file: dict[str, list[Gap]] = {}
    for number, unit in enumerate(found):
        if number not in covered:
            line, code = _shown(unit)
            code = hide(code).replace("`", "'")[:100]
            by_file.setdefault(unit.file, []).append(Gap(unit.file, line, code))
    gaps = []
    limit = MAX_PER_FILE if sum(map(len, by_file.values())) <= MAX_ITEMS else 1
    for path, mine in by_file.items():
        if len(mine) > limit:
            gaps.append(Gap(path, 0, "", f"{len(mine)} changed places that no book line quotes"))
        else:
            gaps += mine
    return gaps
