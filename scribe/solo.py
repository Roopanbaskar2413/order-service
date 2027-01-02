"""Solo mode: one engineer, on their own laptop. Nothing is added to the repository.

The book lives in ~/.scribe/books/<repo>/, outside every clone, so it is never
pushed and a new clone of the same repo finds it again.
"""

from __future__ import annotations

import contextlib
import difflib
import getpass
import hashlib
import json
import os
import re
import select
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scribe import facts, models, tocheck
from scribe.coverage import CODE, PRIVATE, SKIP_DIRS, TEST_FILE
from scribe.links import with_imports
from scribe.core import (
    CLIENT_WORDS, EVERYTHING_BELOW, JARGON, Change, apply_edits, clean, new_line, parse, redact, run,
)
from scribe.models import ModelError
from scribe.pages import SECTIONS, STATUS, STICKY, UNWRITTEN, Page, alike, plain

COMMANDS = ("install", "key", "start", "status", "review", "update", "rewrite", "merge", "hook")
HOOKS = ("pre-push", "post-merge", "post-rewrite")
MARK = "# added by scribe"
ask = models.ask  # tests swap this for a fake

IGNORED = (".github/", ".gitignore", "README.md")
MAX_FILE_CHARS = 20_000
MAX_WORDED = 40  # refusals given to the model to put in plain words; the rest show the code's
MAX_PAGE_CHARS = 60_000
ANSWER_SECONDS = 90


def home() -> Path:
    return Path(os.environ.get("SCRIBE_HOME") or Path.home() / ".scribe")


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")
    if check and done.returncode:
        raise SystemExit(f"Scribe: git {args[0]} failed: {done.stderr.strip()[:300]}")
    return done.stdout.strip() if not done.returncode else ""


def today() -> str:
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%-d %b")


# --- settings and storage ----------------------------------------------------


def private_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        handle.write(text)
    temp.replace(path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def load_settings() -> None:
    # A push from an editor button doesn't see your shell, so settings live in a file.
    for name, value in read_json(home() / "config.json", {}).items():
        os.environ.setdefault(name, value)


class Book:
    def __init__(self) -> None:
        origin = git("config", "--get", "remote.origin.url", check=False)
        ident = origin or git("rev-list", "--max-parents=0", "HEAD").split()[0]
        # The same repo over https or ssh is the same book.
        same = re.sub(r"^\w+://|^[\w.-]+@|\.git$|/$", "", ident)
        same = re.sub(r"^[\w.-]+@", "", same).replace(":", "/").lower()
        name = re.sub(r"[^\w-]+", "-", same.rsplit("/", 1)[-1])[:40]
        self.dir = home() / "books" / f"{name}-{hashlib.sha256(same.encode()).hexdigest()[:8]}"
        self.pages_dir = self.dir / "pages"
        self.state = read_json(self.dir / "state.json", {"read": [], "pending": {}})

    def exists(self) -> bool:
        return (self.dir / "state.json").exists()

    def pages(self) -> list[Page]:
        return [Page(str(p), p.read_text()) for p in sorted(self.pages_dir.glob("*.md"))]

    def mark_read(self, commit: str) -> None:
        self.state["read"] = [c for c in self.state["read"] if c != commit][-199:] + [commit]

    def save(self) -> None:
        private_write(self.dir / "state.json", json.dumps(self.state, indent=1))


@contextlib.contextmanager
def locked(book: Book):
    """One Scribe at a time per book, as each task has its own clone."""
    import fcntl

    book.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(book.dir / "lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        book.state = read_json(book.dir / "state.json", {"read": [], "pending": {}})
        yield


# --- asking you --------------------------------------------------------------


def terminal_answer(question: str, seconds: int | None = None) -> str | None:
    """Ask on the terminal (a hook's normal input is taken by git). None: nobody there."""
    try:
        with open("/dev/tty", "r") as tty_in, open("/dev/tty", "w") as tty_out:
            tty_out.write(question)
            tty_out.flush()
            if seconds and not select.select([tty_in], [], [], seconds)[0]:
                tty_out.write("\n(no answer, leaving it for `scribe review`)\n")
                return None
            line = tty_in.readline()
            return line.strip() if line else None
    except OSError:
        return None


answer = terminal_answer  # tests swap this


def differences(before: str, after: str) -> list[tuple[dict, list[int], int, int]]:
    """Each changed block: (new index -> the old line it replaced, removed old indexes, c, d).

    Lines are paired by how alike they are, not by their position in the block.
    """
    old, new = before.split("\n"), after.split("\n")
    out = []
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        gone = [i for i in range(a, b) if old[i].strip() and not old[i].startswith(STATUS)]
        came = [n for n in range(c, d) if new[n].strip() and not new[n].startswith(STATUS)]
        scores = sorted(((alike(old[i], new[n]), i, n) for i in gone for n in came), reverse=True)
        pairs: dict[int, int] = {}
        for score, i, n in scores:
            if score >= 0.5 and n not in pairs and i not in pairs.values():
                pairs[n] = i
        out.append((pairs, [i for i in gone if i not in pairs.values()], c, d))
    return out


def removed_lines(before: str, after: str) -> list[tuple[str, int]]:
    """Lines that are gone, with nothing in their place: (text, where it would go back)."""
    if not before:
        return []
    old = before.split("\n")
    out = []
    for pairs, gone, c, _ in differences(before, after):
        for i in gone:
            earlier = [n for n, o in pairs.items() if o < i]
            out.append((old[i], max(earlier) + 1 if earlier else c))
    return out


def changed_lines(before: str, after: str) -> str:
    """Only what changed. -N undoes new line N, +N puts removed line N back."""
    old, new = before.split("\n"), after.split("\n")
    shown, number = [], 0
    for pairs, gone, c, d in differences(before, after):
        for i in sorted(pairs.values()):
            shown.append(f"  -      {old[i]}")
        for i in gone:
            if before:
                number += 1
                shown.append(f"  - (+{number}) {old[i]}")
        shown += [f"  +[{n + 1:>3}] {new[n]}" for n in range(c, d)
                  if new[n] and not new[n].startswith(STATUS)]
    return "\n".join(shown)


def put_back(path: Path, before: str, numbers: list[int]) -> bool:
    """Put removed lines back where they were."""
    gone = removed_lines(before, path.read_text())
    wanted = sorted({n for n in numbers if 0 < n <= len(gone)})
    lines = path.read_text().split("\n")
    for n in reversed(wanted):  # bottom up, so the places stay right
        text, at = gone[n - 1]
        lines.insert(at, text)
    if wanted:
        path.write_text("\n".join(lines))
    return bool(wanted)


def drop_line(path: Path, before: str, number: int) -> bool:
    """Undo line N. A changed line gets its old text back; a new or old one is removed."""
    page = Page(path.name, path.read_text())
    at = page.find({"line": str(number)})
    if at is None:
        return False
    if before:
        for pairs, _, _, _ in differences(before, page.text):
            if at in pairs:
                lines = page.text.split("\n")
                lines[at] = before.split("\n")[pairs[at]]
                path.write_text("\n".join(lines))
                return True
    page.replace_at(at, "")
    path.write_text(page.text)
    return True


def set_status(path: Path, status: str) -> None:
    text = path.read_text()
    path.write_text(re.sub(rf"^{STATUS} .*$", lambda _: f"{STATUS} {status}", text, count=1, flags=re.M))


def edit_by_hand(path: Path) -> None:
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
    try:
        with open("/dev/tty") as tty_in, open("/dev/tty", "w") as tty_out:
            subprocess.run([*editor.split(), str(path)], stdin=tty_in, stdout=tty_out)
    except OSError as error:
        print(f"Scribe: could not open an editor ({error}). The page is {path}")


def words(line: str) -> list[str]:
    """The words that carry the meaning: capitals, punctuation and a/an/the don't."""
    return [w for w in re.findall(r"[\w']+", plain(line)) if w not in ("a", "an", "the")]


SMALL = set("a an and are as at be by for from has have in is it its of on or so that the their "
            "then there they this to was with".split())
NOT = re.compile(r"(?i)\b(no|not|never|cannot|can't|without|only|nobody|none)\b")
MAX_ALIKE = 6


def about_the_same(one: str, other: str) -> bool:
    """Could two lines be saying one thing in different words? Cheap, before asking a model."""
    mine, theirs = set(words(one)) - SMALL, set(words(other)) - SMALL
    if not mine or not theirs:
        return False
    numbers = {w for w in mine if w.isdigit()}
    if numbers and not numbers & theirs:
        return False
    return len(mine & theirs) >= 2 and len(mine & theirs) / min(len(mine), len(theirs)) >= 0.5


def replaced(before: str, after: str) -> list[tuple[str, str]]:
    """(wrong line, its replacement or empty) for each line a correction took out."""
    old, new = before.split("\n"), after.split("\n")
    out = []
    for pairs, gone, _, _ in differences(before, after):
        out += [(old[i], new[n]) for n, i in pairs.items()]
        out += [(old[i], "") for i in gone]
    return [(wrong, right) for wrong, right in out
            if len(plain(wrong)) > 20 and words(wrong) != words(right) and wrong not in new]


def said_elsewhere(book: Book, name: str, before: str, after: str) -> list[tuple[str, str, str]]:
    """Where else the book says what was just corrected: (page, line, replacement).

    The same sentence is offered as it is. A line in other words is offered only if the
    model says it is wrong too. Nothing is changed here.
    """
    fixes = replaced(before, after)
    found, maybe = [], []
    for other in book.pages():
        path = Path(other.path)
        if path.name == name:
            continue
        editable, sections = other._editable(), other.sections()
        for at, line in enumerate(other.text.split("\n")):
            if not editable[at] or not line.strip() or sections[at] in ("Recent changes", "A client might say"):
                continue
            for wrong, right in fixes:
                if words(line) == words(wrong):
                    found.append((path.name, line, right))
                    break
                if about_the_same(line, wrong) and NOT.findall(line) == NOT.findall(wrong):
                    maybe.append((path.name, line, wrong, right))
                    break
    if maybe:
        found += judged(maybe[:MAX_ALIKE])
    return found


def judged(maybe: list[tuple[str, str, str, str]]) -> list[tuple[str, str, str]]:
    listed = "\n".join(
        f"{n}. line: {line}\n   corrected elsewhere from: {wrong}\n   to: {right or '(removed)'}"
        for n, (_, line, wrong, right) in enumerate(maybe, 1)
    )
    try:
        data = parse(ask(f"""One line of a book about a software project was corrected. Other pages may
say the same wrong thing in other words.
{EVERYTHING_BELOW}
Name only the lines that are now wrong because of that correction. A line that is about
something else, or is still true, is not wrong. Naming none is a good answer.
Answer with JSON only: {{"wrong": [{{"number": 1, "new": "the corrected line, or empty to remove it"}}]}}

BEGIN LINES
{redact(listed)}
END LINES"""))
    except ModelError:
        return []
    out = []
    for item in data.get("wrong") if isinstance(data.get("wrong"), list) else []:
        if not isinstance(item, dict) or not str(item.get("number", "")).isdigit():
            continue
        n = int(item["number"]) - 1
        if 0 <= n < len(maybe):
            name, line, _, _ = maybe[n]
            fixed = new_line(item.get("new"))
            if fixed.strip() != line.strip():
                out.append((name, line, fixed))
    return out


def same_elsewhere(book: Book, name: str, before: str, after: str) -> None:
    """A wrong line is often on a second page too. Offer to fix it there the same way."""
    for other, line, right in said_elsewhere(book, name, before, after):
        path = book.pages_dir / other
        page = Page(str(path), path.read_text())
        lines = page.text.split("\n")
        if line not in lines:
            continue
        action = f"change it to: {right}" if right else "remove it there too (only if it is wrong there)"
        reply = answer(f"\n{other} says it too:\n  {line}\n{action}? (yes/no): ")
        if reply and reply.lower() in ("y", "yes"):
            book.state["pending"].setdefault(other, page.text)
            page.replace_at(lines.index(line), right)
            path.write_text(page.text)


HELP = ("yes / Enter for later / -N to undo line N / +N to put a removed line back / "
        "e to edit / or type what is wrong: ")


def review(book: Book, seconds: int | None = None) -> None:
    approved, stopped = 0, False
    queue = list(book.state["pending"])
    while queue and not stopped:
        name = queue.pop(0)
        path = book.pages_dir / name
        before = book.state["pending"].get(name, "")
        while path.exists():
            text = path.read_text()
            shown = changed_lines(before, text) or f"  (no lines changed: {Page(name, text).status})"
            reply = answer(f"\n{name}\n{shown}\n{HELP}", seconds)
            if reply is None:
                stopped = True
                break
            if reply == "":
                break
            if reply.lower() in ("y", "yes"):
                set_status(path, f"reviewed {today()}")
                del book.state["pending"][name]
                approved += 1
                break
            if reply.lower() == "e":
                edit_by_hand(path)
            elif re.fullmatch(r"-\d+", reply):
                if not drop_line(path, before, int(reply[1:])):
                    print("Scribe: that line can't be dropped.")
                    continue
            elif re.fullmatch(r"\+\d+", reply):
                if not put_back(path, before, [int(reply[1:])]):
                    print("Scribe: there is no removed line with that number.")
                    continue
            else:
                try:
                    revise(path, reply, before)
                except ModelError as error:
                    print(f"Scribe: the model could not rewrite it ({clean(error)}). "
                          "Type -N to drop a line, or e to edit it yourself.")
                    continue
            same_elsewhere(book, name, text, path.read_text())
            queue += [n for n in book.state["pending"] if n != name and n not in queue]
        if not path.exists():
            book.state["pending"].pop(name, None)
        book.save()
    book.save()
    if seconds is None and not stopped:
        check_gaps(book)
    print(f"\nReview done: {approved} approved, {len(book.state['pending'])} left for later.")
    if book.state.get("gaps"):
        print(f"{len(book.state['gaps'])} change(s) not in the book are still open.")


def check_gaps(book: Book) -> None:
    """What no page took in. Each stays until you say you have read it."""
    for item in list(book.state.get("gaps", [])):
        reply = answer(f"\nNot in the book ({item['ref']}): {item['body']}\n"
                       "yes = I have read it / Enter for later: ")
        if reply is None:
            break
        if reply.lower() in ("y", "yes"):
            book.state["gaps"].remove(item)
            book.save()


def revise(path: Path, correction: str, before: str = "") -> None:
    page = Page(str(path), path.read_text())
    gone = removed_lines(before, page.text)
    removed = ""
    if gone:
        listed = "\n".join(f"{n}. {text}" for n, (text, _) in enumerate(gone, 1))
        removed = f"\nBEGIN REMOVED LINES\n{redact(listed)}\nEND REMOVED LINES"
    data = parse(ask(f"""One page of a plain-words book about a software project is wrong.
{EVERYTHING_BELOW}
Fix only what the engineer's correction says. The page lines are numbered: give the number
of each line to change. The "N| " is not part of the text.
If the correction says something is missing, add it in "additions".
To put back lines from REMOVED LINES, give their numbers in "restore".
Answer with JSON only:
{{"edits": [{{"line": 12, "new": "replacement, or empty to remove"}}],
  "additions": [{{"section": "one of {SECTIONS}", "line": "text without the dash"}}], "restore": []}}

BEGIN CORRECTION
{redact(correction)}
END CORRECTION
BEGIN PAGE
{page.numbered()}
END PAGE{removed}"""))
    done, _ = apply_edits(page, data.get("edits"), None)
    numbers = [int(n) for n in data.get("restore") or [] if str(n).isdigit()]
    back = [gone[n - 1] for n in numbers if 0 < n <= len(gone)]
    missing = data.get("additions") if isinstance(data.get("additions"), list) else []
    done += sum(page.add_bullet(str(a.get("section")), clean(a.get("line"))) for a in missing
                if isinstance(a, dict) and a.get("section") != "Recent changes" and clean(a.get("line")))
    if not done and not back:
        raise ModelError("it did not say which line to change")
    lines = page.text.split("\n")
    for text, at in reversed(back):
        if text not in lines:
            lines.insert(min(at, len(lines)), text)
    path.write_text("\n".join(lines))


# --- reading changes ---------------------------------------------------------


def base_for(book: Book, target: str) -> str:
    """The newest commit already read that leads to target."""
    for commit in reversed(book.state["read"]):
        if subprocess.run(["git", "merge-base", "--is-ancestor", commit, target],
                          capture_output=True).returncode == 0:
            return commit
    for commit in reversed(book.state["read"]):  # another branch: start where they split
        split = git("merge-base", commit, target, check=False)
        if split:
            return split
    return ""


def commit_notes(start: str, target: str) -> list[tuple[str, set[str]]]:
    """(message, files) for each commit after start, newest first."""
    out = []
    for sha in git("rev-list", "--no-merges", f"{start}..{target}").split():
        files = git("diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", "-z", sha)
        out.append((git("log", "-1", "--format=%B", sha), set(filter(None, files.split("\0")))))
    return out


def take_on_new_files(pages: list[Page], base: str, target: str) -> list[Page]:
    """A file this change added and a page's code now calls into joins that page's list.

    Without this, later changes to it would never reach the page. Returns the pages changed.
    """
    added = set(filter(None, git("diff", "--no-renames", "--diff-filter=A", "--name-only", "-z",
                                 base, target).split("\0")))
    if not added:
        return []
    known, changed = source_files(), []
    for page in pages:
        own = [f for f in sorted(page.files) if f in known]
        extra = [f for f in with_imports(own, known) if f in added and f not in page.files]
        if extra:
            page.text = re.sub(r"^(- \*\*Files:\*\*.*)$", lambda m: f"{m.group(1)}, {', '.join(extra)}",
                               page.text, count=1, flags=re.M)
            changed.append(page)
    return changed


def read_changes(book: Book, target: str = "HEAD") -> bool:
    """Bring the book up to `target`. A page the model can't do is retried next time."""
    target = git("rev-parse", f"{target}^{{commit}}")
    base = base_for(book, target)
    if not base:
        print("Scribe: this clone has none of the commits read before. Fetch more history.")
        return False
    behind = book.state.setdefault("behind", {})  # page -> commit it is still at
    if base == target and not behind:
        return True
    pages = book.pages()
    listed = set().union(*(p.files for p in pages)) if pages else set()
    groups: dict[str, list[Page]] = {base: []} if pages else {}
    for page in pages:
        groups.setdefault(behind.get(Path(page.path).name, base), []).append(page)
    older = set().union(set(), *(p.files for start, group in groups.items() if start != base for p in group))

    short, updated, failed, found = target[:7], 0, {}, []
    for start, group in groups.items():
        if start == target:
            continue
        if not git("rev-parse", "--verify", "-q", f"{start}^{{commit}}", check=False):
            names = ", ".join(Path(p.path).name for p in group)
            found.append(f"{names or 'the changes'}: could not be compared, commit {start[:7]} is gone here")
            continue
        names = git("diff", "--no-renames", "--name-only", "-z", start, target).split("\0")
        diffs = {  # a secrets file is named as not sent; its content is never read
            n: "" if PRIVATE.search(n) else git("diff", "--no-renames", start, target, "--", n)
            for n in names if n
        }
        change = Change(short, today(), diffs, git("log", "--format=%B", f"{start}..{target}"),
                        commits=commit_notes(start, target))
        for page in take_on_new_files(group, start, target):  # the list only, nothing to review
            Path(page.path).write_text(page.text)
            listed |= page.files
        before = {p.path: p.text for p in group}
        mine = set(diffs) - older if start == base else set().union(set(), *(p.files for p in group))
        result = run(group, change, ask, reviewed=False, pending="", ignored=IGNORED + own_copy(), listed=listed,
                     gap_files=mine)
        found += tocheck.bodies(result.gaps, result.suggestions, result.unchecked)
        for line in result.report:
            if "could not check" in line or "not applied" in line:
                print(f"Scribe: {line.replace(str(book.pages_dir) + '/', '')}")
        for path_text in result.failed:
            failed[Path(path_text).name] = start
        for page in result.changed_pages:
            if page.path in result.failed:
                continue
            path = Path(page.path)
            same = without_status(page.text) == without_status(before[page.path])
            if same and not page.status.startswith("not checked"):
                continue  # nothing to show you
            book.state["pending"].setdefault(path.name, before[page.path])
            # Every new edit needs a fresh look, whatever the page said before.
            page.text = re.sub(rf"^{STATUS} .*$", lambda _: f"{STATUS} {_new_status(page, short)}",
                               page.text, count=1, flags=re.M)
            path.write_text(page.text)
            updated += 1
    book.state["behind"] = failed
    waiting = book.state.setdefault("gaps", [])
    seen = {tocheck.key(i["body"]) for i in waiting}
    new = [b for b in dict.fromkeys(found) if tocheck.key(b) not in seen]
    waiting += [{"date": today(), "ref": short, "body": b} for b in new]
    book.mark_read(target)
    book.save()
    print(f"Scribe: read up to {short}, {updated} page(s) to review.")
    if new:
        print(f"Scribe: {len(new)} change(s) are not in the book. Please check:")
        for body in new[:10]:
            print(f"  {body}")
        if len(new) > 10:
            print(f"  and {len(new) - 10} more: `scribe status`")
    if failed:
        print(f"Scribe: {len(failed)} page(s) not done yet. Run `scribe update` later.")
    return not failed


def without_status(text: str) -> str:
    return re.sub(rf"^{STATUS} .*$", "", text, flags=re.M)


def _new_status(page: Page, short: str) -> str:
    return page.status if page.status.startswith(STICKY) else f"not reviewed ({short})"


# --- the first book ----------------------------------------------------------


def own_copy() -> tuple[str, ...]:
    """A repository that carries its own copy of Scribe doesn't want pages about Scribe."""
    here = Path("scribe/tocheck.py").is_file() and Path("scribe/run.py").is_file()
    return ("scribe/",) if here else ()


def empty(path: str) -> bool:
    """Only blank lines and comments, like most __init__.py files. Nothing to write a page about."""
    try:
        with open(path, errors="replace") as handle:
            return all(not line.strip() or line.lstrip().startswith(("#", "//")) for line in handle)
    except OSError:
        return False


def source_files() -> list[str]:
    own = own_copy()
    return [
        f for f in git("ls-files", "-z").split("\0")
        if CODE.search(f) and not SKIP_DIRS.search(f) and not PRIVATE.search(f) and not f.startswith(own)
        and not TEST_FILE.search(f) and not empty(f)
        and Path(f).is_file() and not Path(f).is_symlink()
    ]


def read_source(path: str) -> str:
    return redact(Path(path).read_text(errors="replace")[:MAX_FILE_CHARS])


# A big project is listed a part at a time, so that every file is put in front of the model.
GROUP_FILES = 200
MAX_PAGES = 150
PER_LISTING = 25
MAX_FAILED_IN_A_ROW = 3


def in_no_page(features: list[dict], files: list[str]) -> str:
    """One line naming the code files the first book does not cover, or ""."""
    covered = {f for feature in features for f in with_imports(feature["files"], files)}
    missed = [f for f in files if f not in covered]
    if not missed:
        return ""
    names = ", ".join(f"`{f}`" for f in missed[:15])
    full = f" (the limit of {max_pages()} pages was reached)" if len(features) >= max_pages() else ""
    return f"{len(missed)} of {len(files)} code files are in no page, such as {names}{full}"


def max_pages() -> int:
    return int(os.environ.get("SCRIBE_MAX_PAGES") or MAX_PAGES)


def in_parts(files: list[str]) -> list[list[str]]:
    """The files in parts of at most GROUP_FILES, a folder kept together when it fits."""
    folders: dict[str, list[str]] = {}
    for path in sorted(files):
        folders.setdefault(os.path.dirname(path), []).append(path)
    parts: list[list[str]] = [[]]
    for mine in folders.values():
        if parts[-1] and len(parts[-1]) + len(mine) > GROUP_FILES:
            parts.append([])
        for start in range(0, len(mine), GROUP_FILES):
            if start:
                parts.append([])
            parts[-1] += mine[start:start + GROUP_FILES]
    return parts


def list_features(files: list[str]) -> list[dict]:
    readme = redact(Path("README.md").read_text(errors="replace")[:6000]) if Path("README.md").is_file() else ""
    parts, limit = in_parts(files), max_pages()
    features: list[dict] = []
    by_name: dict[str, dict] = {}
    for number, part in enumerate(parts, 1):
        where = ""
        if len(parts) > 1:
            print(f"Scribe: listing features, part {number} of {len(parts)}")
            known = "\n".join(f["name"] for f in features) or "(none yet)"
            where = f"""
This is part {number} of {len(parts)} of the files. When files belong to a feature already
found, give that feature its exact name again. At most {PER_LISTING} new ones from this part.

BEGIN FEATURES FOUND SO FAR
{known}
END FEATURES FOUND SO FAR"""
        data = parse(ask(f"""List the features of this software project, as a client would name them.
{EVERYTHING_BELOW}
At most {PER_LISTING}, with no overlap: each behaviour belongs to exactly one feature. Join things a
client sees as one (sign up, login and login limits are one; viewing and editing the same
thing are one). For each, give the files (from the list only) that make it work.{where}
Answer with JSON only: {{"features": [{{"name": "short name", "files": ["path"]}}]}}

BEGIN README
{readme}
END README
BEGIN FILES
{chr(10).join(part)}
END FILES"""))
        listed, added = set(part), 0
        for item in data.get("features") or []:
            if not isinstance(item, dict) or not clean(item.get("name")):
                continue
            name = clean(item["name"], 60)
            own = [f for f in item.get("files") or [] if f in listed]
            same = by_name.get(name.casefold())
            if same:
                same["files"] += [f for f in own if f not in same["files"]]
            elif len(features) < limit and added < PER_LISTING and (own or len(parts) == 1):
                by_name[name.casefold()] = {"name": name, "files": own}
                features.append(by_name[name.casefold()])
                added += 1
    if not features:
        raise ModelError("the model listed no features")
    return features


def overlapping(features: list[dict]) -> list[tuple[int, int]]:
    """Pairs that use almost the same files, so their pages may repeat each other."""
    out = []
    for i, one in enumerate(features):
        for j in range(i + 1, len(features)):
            a, b = set(one["files"]), set(features[j]["files"])
            if a and b and len(a & b) / len(a | b) >= 0.8:
                out.append((i + 1, j + 1))
    return out


def check_list(features: list[dict], files: list[str]) -> list[dict] | None:
    while True:
        print("\nFeatures found:")
        for number, feature in enumerate(features, 1):
            print(f"  {number}. {feature['name']}  ({len(feature['files'])} files)")
        for a, b in overlapping(features):
            print(f"  {a} and {b} use almost the same files. Type {a}+{b} to make them one page.")
        reply = answer("yes to write these / -3 to drop one / +Name to add one / no to stop: ")
        if reply is None or reply.lower() in ("n", "no"):
            return None
        if reply.lower() in ("y", "yes"):
            return features
        joined = re.fullmatch(r"(\d+)\+(\d+)", reply)
        if joined:
            a, b = sorted(int(n) for n in joined.groups())
            if 0 < a < b <= len(features):
                extra = features.pop(b - 1)
                one = features[a - 1]
                one["files"] += [f for f in extra["files"] if f not in one["files"]]
                one["name"] = clean(f"{one['name']} and {extra['name']}", 60)
            continue
        if re.fullmatch(r"-\d+", reply) and 0 < int(reply[1:]) <= len(features):
            del features[int(reply[1:]) - 1]
        elif reply.startswith("+") and clean(reply[1:]):
            name = clean(reply[1:], 60)
            where = answer("which files? (part of a path, Enter to skip): ") or ""
            features.append({"name": name, "files": [f for f in files if where and where in f][:15]})


def check_claims(claims: list[str], sources: str) -> set[int]:
    """Which claims the model can show lines of code for. One more call for each page."""
    listed = "\n".join(f"{n}. {claim}" for n, claim in enumerate(claims, 1))
    data = parse(ask(f"""Check claims about some code. Be strict: a wrong claim will be told to a client.
{EVERYTHING_BELOW}
A claim in plain words often sums up several lines, so read all of the code before you judge.
Say "ok": true when the code, taken together, shows every part of the claim, and copy into
"quotes" the few lines (1 to 6) that show it, each exactly as written. If any part is wrong,
mixed up with another case, or not shown anywhere, say false.
Answer with JSON only: {{"claims": [{{"n": 1, "ok": true, "quotes": ["...", "..."]}}]}}

BEGIN CLAIMS
{listed}
END CLAIMS
BEGIN CODE
{sources}
END CODE"""))
    items = data.get("claims")
    if not isinstance(items, list):
        raise ModelError("the check gave no verdicts")

    def shown(entry: dict) -> bool:
        quotes = entry.get("quotes")
        if not isinstance(quotes, list):
            return False
        # A lone bracket or "else:" proves nothing either way; every other line must be real.
        real = [q for q in quotes if len(facts.squash(q)) >= 6]
        return bool(real) and all(facts.in_code(q, sources) for q in real)

    return {
        int(i["n"]) - 1 for i in items
        if isinstance(i, dict) and str(i.get("n", "")).isdigit() and i.get("ok") is True and shown(i)
    }


def write_page(feature: dict, commit: str, known: list[str]) -> str:
    # The model names the main files; what they call into changes the feature too.
    files = with_imports(feature["files"], known)
    sources, size, partly = [], 0, []
    for path in files:
        text = read_source(path)
        if size + len(text) > MAX_PAGE_CHARS:
            partly += files[files.index(path):]
            break
        if Path(path).stat().st_size > MAX_FILE_CHARS:
            partly.append(path)
        sources.append(f"FILE {path}\n{text}")
        size += len(text)
    code = "\n".join(sources)
    # From the whole of each file, so that none is missed in a file too long to send.
    found = [r for path in files for r in facts.refusals(path, redact(Path(path).read_text(errors="replace")))]
    listed = "\n".join(
        f"{n}. {r.file} {r.function}: {'when ' + r.when + ' -> ' if r.when else ''}{r.error} {r.message}"
        for n, r in enumerate(found[:MAX_WORDED], 1)
    ) or "(none)"
    data = parse(ask(f"""Write one page of a plain-words book about a software project.
Feature: {feature['name']}
{EVERYTHING_BELOW}
Plain words. Say only what the code shows. No links.
An engineer will read this while a client is complaining, so the failures matter most.
The failures found in the code are numbered below. For EVERY number, say in plain words
when it happens, without naming the error (it is added for you), and what the client
would say. Put any other way the code fails a request in "other_failures", each with one
line of code copied exactly that shows it.
{CLIENT_WORDS}
Answer with JSON only:
{{"client_words": "what it does, one sentence a client would say",
  "how": ["short step", "..."], "tables": ["database table names used"],
  "refusals": [{{"id": 1, "when": "the case in plain words", "client_says": "their complaint"}}],
  "other_failures": [{{"when": "the case", "evidence": "a line of the code", "client_says": "..."}}],
  "problems": ["known limits visible in the code"],
  "client_might_say": ["other questions or complaints, not only happy requests"]}}

BEGIN FAILURES
{listed}
END FAILURES
BEGIN CODE
{code}
END CODE"""))

    def items(key: str) -> list:
        value = data.get(key)
        return value if isinstance(value, list) else []

    worded, others, complaints = {}, [], []
    for entry in items("refusals") + items("other_failures"):
        if not isinstance(entry, dict):
            continue
        said = clean(entry.get("client_says"))
        if said and not JARGON.search(said) and said not in complaints:
            complaints.append(said)
        when, number = clean(entry.get("when")).rstrip(" .:"), str(entry.get("id", ""))
        if number.isdigit() and 0 < int(number) <= len(found):
            # The error is read from the code, so the model's words may not name one.
            if when and not facts.ERROR_NAME.search(when):
                worded[int(number) - 1] = when
        elif when:
            evidence = str(entry.get("evidence") or "")
            backed = facts.in_code(evidence, code) and not facts.names_not_shown(when, evidence)
            others.append((when, backed))

    first = [clean(data.get("client_words"))]
    how = [clean(i) for i in items("how")[:12] if clean(i)]
    problems = [clean(i) for i in items("problems")[:12] if clean(i)]
    claims = first + how + [worded[i] for i in sorted(worded)] + [w for w, _ in others] + problems
    checked, confirmed = True, set(range(len(claims)))
    if os.environ.get("SCRIBE_CHECK") != "0":
        try:
            confirmed = check_claims(claims, code)
        except ModelError as error:
            print(f"Scribe: could not check {feature['name']} against the code ({clean(error)})")
            checked = False
    at = iter(range(len(claims)))

    def verdict(claim: str) -> bool:
        number = next(at)
        return number in confirmed and not facts.invented(claim, code)

    def marked(claim: str) -> str:
        return claim if verdict(claim) else f"{claim} {facts.UNCONFIRMED}"

    first = [marked(c) for c in first]
    how = [marked(c) for c in how]
    # Where the model's words don't hold, the line falls back to the code's own condition.
    for number in sorted(worded):
        if not verdict(worded[number]):
            del worded[number]
    refused = list(dict.fromkeys(r.line(worded.get(n, "")) for n, r in enumerate(found)))
    for when, backed in others:
        sound = verdict(when) and backed
        refused.append(f"- {when}" if sound else f"- {when} {facts.UNCONFIRMED}")
    problems = [marked(c) for c in problems]

    def bullets(found_items: list) -> str:
        return "\n".join(f"- {i}" for i in found_items) or "- Not known."

    might = [clean(i) for i in items("client_might_say")[:12] if clean(i) and not JARGON.search(str(i))]
    tables = ", ".join(t for t in map(str, items("tables")) if re.fullmatch(r"\w+", t))
    status = f"not reviewed (first book, from {commit}{'' if checked else ', not checked against the code'})"
    return f"""# {feature['name']}

{STATUS} {status}

## In client words

{first[0]}

## How it works

{bullets(how)}

Refused or fails when:

{chr(10).join(refused) or '- None seen in this code.'}

## Uses

- **Files:** {', '.join(files)}
- **Tables:** {tables}{f"{chr(10)}- **Not read in full (too long):** {', '.join(partly)}" if partly else ""}

## Recent changes

- First book written {today()}, from {commit}.

## Known problems

{bullets(problems)}

## A client might say

These are guesses, not heard on a call.

{bullets(list(dict.fromkeys(complaints + might)))}
"""


def unconfirmed(pages: dict[str, str]) -> list[str]:
    """One line for each page that says something the code did not confirm."""
    out = []
    for name, text in pages.items():
        count = text.count(facts.UNCONFIRMED)
        if count:
            out.append(f"`{name}`: {count} line(s) could not be confirmed in the code, marked on the page")
        if "not checked against the code" in text:
            out.append(f"`{name}`: not checked against the code, the model failed")
    return out


def first_book(book: Book) -> bool:
    reply = answer(f"{models.notice()} At work, ask your manager first.\nGo on? (yes/no): ")
    if reply is None or reply.lower() not in ("y", "yes"):
        print("Scribe: stopped, nothing was sent.")
        return False
    files = source_files()
    commit = git("rev-parse", "HEAD")
    features = check_list(list_features(files), files)
    if features is None:
        print("Scribe: stopped, no book written.")
        return False
    pages, unwritten = write_pages(features, commit[:7], files)
    if unwritten:
        print(f"Scribe: {len(unwritten)} page(s) not written yet. Run `scribe start` again later.")
    for name, text in pages.items():
        private_write(book.pages_dir / name, text)
    missed = in_no_page(features, files)
    open_items = ([missed] if missed else []) + unconfirmed(pages)
    for item in open_items:
        print(f"Scribe: {item}.")
    book.state["gaps"] = [{"date": today(), "ref": commit[:7], "body": item} for item in open_items]
    book.mark_read(commit)
    book.state["pending"] = dict.fromkeys(pages, "")  # review shows the whole page
    book.save()
    print(f"Book written: {book.pages_dir}\nRead the pages, then mark them with `scribe review`.")
    return True


def write_pages(features: list[dict], commit: str, files: list[str]) -> tuple[dict, list]:
    """({file name: page}, names of those left unwritten).

    When the model fails several times in a row (a daily limit, most likely), the rest
    are left as stubs without asking, to be finished later.
    """
    pages: dict[str, str] = {}
    unwritten, failed = [], 0
    for number, feature in enumerate(features, 1):
        stem = re.sub(r"[^a-z0-9]+", "-", feature["name"].lower()).strip("-") or f"feature-{number}"
        slug, count = stem, 1
        while f"{slug}.md" in pages:
            count += 1
            slug = f"{stem}-{count}"
        text = ""
        if failed < MAX_FAILED_IN_A_ROW:
            print(f"Writing {number}/{len(features)}: {feature['name']}")
            try:
                text = write_page(feature, commit, files)
                failed = 0
            except ModelError as error:
                failed += 1
                print(f"Scribe: could not write {slug} ({clean(error)})")
                if failed == MAX_FAILED_IN_A_ROW:
                    print("Scribe: the model keeps failing, so the other pages wait for another run.")
        if not text:
            unwritten.append(slug)
            text = stub_page(feature, commit)
        pages[f"{slug}.md"] = text
    return pages, unwritten


def finish(book: Book) -> None:
    """Write the pages an earlier run could not."""
    waiting = [p for p in book.pages() if p.unwritten]
    if not waiting:
        return
    known, commit, failed = source_files(), git("rev-parse", "--short", "HEAD"), 0
    print(f"Scribe: {len(waiting)} page(s) still to write.")
    for page in waiting:
        feature = {"name": title(page), "files": sorted(page.files & set(known))}
        try:
            write_again(book, Path(page.path), feature, "", "", commit, known)
            failed = 0
        except ModelError as error:
            failed += 1
            print(f"Scribe: could not write {Path(page.path).stem} ({clean(error)})")
            if failed == MAX_FAILED_IN_A_ROW:
                print("Scribe: the model keeps failing. Run `scribe start` again later.")
                return


def stub_page(feature: dict, commit: str) -> str:
    empty = "\n\n".join(f"## {s}\n\n- Not known." for s in ("In client words", "How it works"))
    return f"""# {feature['name']}

{STATUS} {UNWRITTEN}, from {commit})

{empty}

## Uses

- **Files:** {', '.join(feature['files'])}
- **Tables:** 

## Recent changes

- Not written yet, from {commit}.

## Known problems

- Not known.

## A client might say

- Not known.
"""


def recent_changes(text: str) -> str:
    match = re.search(r"^## Recent changes\n\n(.*?)(?=\n## )", text, re.M | re.S)
    return match.group(1) if match else ""


def title(page: Page) -> str:
    return page.text.split("\n", 1)[0].removeprefix("# ")


def write_again(book: Book, path: Path, feature: dict, history: str, before: str,
                commit: str, known: list[str]) -> None:
    text = write_page(feature, commit, known)
    if history:
        text = text.replace(recent_changes(text), history)
    book.state["pending"].setdefault(path.name, before)
    book.state.setdefault("behind", {}).pop(path.name, None)
    private_write(path, text)
    book.save()


def rewrite(book: Book, only: str = "") -> bool:
    """Write pages again from today's code: same features, same history."""
    read_changes(book)
    known, commit = source_files(), git("rev-parse", "--short", "HEAD")
    pages = [p for p in book.pages() if not only or Path(p.path).stem == only.removesuffix(".md")]
    if not pages:
        print(f"Scribe: no page called {only}.")
        return False
    failed = []
    for number, page in enumerate(pages, 1):
        path = Path(page.path)
        print(f"Rewriting {number}/{len(pages)}: {title(page)}")
        feature = {"name": title(page), "files": sorted(page.files & set(known))}
        history = recent_changes(page.text)
        if "Not written yet" in history:
            history = ""
        try:
            write_again(book, path, feature, history, page.text, commit, known)
        except ModelError as error:
            print(f"Scribe: could not ({clean(error)}). Page left as it was.")
            failed.append(path.stem)
    print(f"Done. Check what changed with `scribe review`."
          + (f" Not rewritten: {', '.join(failed)}." if failed else ""))
    return not failed


def merge(book: Book, names: list[str]) -> bool:
    """Make one page out of two that cover the same thing."""
    paths = [book.pages_dir / f"{n.removesuffix('.md')}.md" for n in names]
    if len(set(paths)) != 2 or not all(p.exists() for p in paths):
        print("Scribe: give two page names, such as `scribe merge login rate-limiting`.")
        return False
    one, two = (Page(str(p), p.read_text()) for p in paths)
    known, commit = source_files(), git("rev-parse", "--short", "HEAD")
    feature = {"name": title(one), "files": sorted((one.files | two.files) & set(known))}
    history = "\n".join(h.strip() for h in (recent_changes(one.text), recent_changes(two.text)) if h.strip())
    write_again(book, paths[0], feature, history + "\n", one.text, commit, known)
    paths[1].replace(paths[1].with_suffix(".md.old"))
    book.state["pending"].pop(paths[1].name, None)
    book.state["behind"].pop(paths[1].name, None)
    book.save()
    print(f"One page now: {paths[0].name}. The other is kept as {paths[1].stem}.md.old. Run `scribe review`.")
    return True


# --- hooks and commands ------------------------------------------------------


def add_hooks() -> None:
    hooks = Path(git("rev-parse", "--git-path", "hooks")).resolve()
    top = Path(git("rev-parse", "--show-toplevel")).resolve()
    common = Path(git("rev-parse", "--git-common-dir")).resolve()
    if top in hooks.parents and common not in hooks.parents:
        print(f"Scribe: this repo keeps its hooks in {hooks}, which is shared with your team,\n"
              "so none were added. Run `scribe update` by hand instead.")
        return
    hooks.mkdir(parents=True, exist_ok=True)
    launcher = f'"{sys.executable}" "{Path(__file__).resolve().parent / "run.py"}"'
    for name in HOOKS:
        hook = hooks / name
        if hook.exists() and MARK not in hook.read_text(errors="replace"):
            hook.replace(hooks / f"{name}.before-scribe")
            print(f"Scribe: your {name} hook is kept and still runs first.")
        hook.write_text(f"""#!/bin/sh
{MARK}
input=$(cat)
if [ -x "$0.before-scribe" ]; then
  printf '%s\\n' "$input" | "$0.before-scribe" "$@" || exit $?
fi
printf '%s\\n' "$input" | {launcher} hook {name} "$@" || true
exit 0
""")
        hook.chmod(0o755)
    print("Scribe: hooks added to this clone (push, pull, rebase).")


def hook(name: str, args: list[str]) -> None:
    """Never blocks git: the shell script ignores what this returns."""
    lines = sys.stdin.read().split("\n")
    if name == "post-rewrite" and args[:1] != ["rebase"]:
        return
    book = Book()
    if not book.exists():
        return
    os.environ.setdefault("SCRIBE_TRIES", "1")
    os.environ.setdefault("SCRIBE_TIMEOUT", "30")
    targets = ["HEAD"]
    if name == "pre-push":
        targets = [
            parts[1] for parts in (line.split() for line in lines)
            if len(parts) == 4 and set(parts[1]) != {"0"} and parts[0].startswith(("refs/heads/", "HEAD"))
        ]
    with locked(book):
        for target in targets:
            read_changes(book, target)
        if book.state.get("gaps"):
            print(f"Scribe: {len(book.state['gaps'])} change(s) not in the book. Run `scribe review`.")
        if book.state["pending"]:
            review(book, ANSWER_SECONDS)
            if book.state["pending"]:
                print(f"Scribe: {len(book.state['pending'])} page(s) not reviewed. Run `scribe review`.")


def install() -> None:
    tool = home() / "tool"
    shutil.rmtree(tool / "scribe", ignore_errors=True)
    shutil.copytree(Path(__file__).resolve().parent, tool / "scribe",
                    ignore=shutil.ignore_patterns("__pycache__", "tests"))
    command = Path.home() / ".local" / "bin" / "scribe"
    command.parent.mkdir(parents=True, exist_ok=True)
    command.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tool / "scribe" / "run.py"}" "$@"\n')
    command.chmod(0o755)
    print(f"Installed: {command}")
    if str(command.parent) not in os.environ.get("PATH", "").split(os.pathsep):
        print(f'Add it to your PATH once:  echo \'export PATH="$HOME/.local/bin:$PATH"\' >> ~/.zshrc')


def save_key(local: bool, model: str = "") -> None:
    settings = read_json(home() / "config.json", {})
    if local:
        settings.update(SCRIBE_MODELS="ollama", OLLAMA_URL="http://localhost:11434")
        installed = models.ollama_installed(settings["OLLAMA_URL"])
        if not model and len(installed) == 1:
            model = installed[0]
        elif not model and installed:
            for number, name in enumerate(installed, 1):
                print(f"  {number}. {name}")
            reply = input("Which model? (number): ").strip()
            if not (reply.isdigit() and 0 < int(reply) <= len(installed)):
                raise SystemExit("Scribe: no model picked, nothing saved.")
            model = installed[int(reply) - 1]
        if model:
            settings["SCRIBE_OLLAMA_MODEL"] = model
        print(f"Local model: {settings.get('SCRIBE_OLLAMA_MODEL', 'llama3.2')}")
    else:
        key = getpass.getpass("Paste your Gemini API key (it stays on this machine): ").strip()
        if not key:
            raise SystemExit("Scribe: no key given.")
        settings.update(SCRIBE_MODELS="gemini", GEMINI_API_KEY=key)
    private_write(home() / "config.json", json.dumps(settings))
    print(f"Saved in {home() / 'config.json'}, readable only by you.")


def main(argv: list[str]) -> int:
    command, args = argv[0], argv[1:]
    if command == "install":
        install()
        return 0
    if command == "key":
        save_key(args[:1] == ["ollama"], args[1] if len(args) > 1 else "")
        return 0
    load_settings()
    if command == "hook":
        hook(args[0], args[1:])
        return 0

    book = Book()
    try:
        if command == "start":
            with locked(book):
                if not book.exists() and not first_book(book):
                    return 1
                add_hooks()
                read_changes(book)
                finish(book)
        elif not book.exists():
            print("Scribe: no book for this repo yet. Run `scribe start`.")
            return 1
        elif command == "status":
            pages = book.pages()
            print(f"Book: {book.pages_dir}")
            print(f"Last commit read: {book.state['read'][-1][:7]}")
            waiting = sorted(book.state["pending"])
            print(f"{len(pages)} pages, {len(waiting)} not reviewed")
            for name in waiting:
                print(f"  {name}")
            gaps = book.state.get("gaps", [])
            print(f"{len(gaps)} change(s) not in the book")
            for item in gaps:
                print(f"  {item['ref']}: {item['body']}")
        elif command == "review":
            with locked(book):
                if not book.state["pending"] and not book.state.get("gaps"):
                    print("Scribe: nothing to review.")
                review(book)
        elif command == "rewrite":
            with locked(book):
                if not rewrite(book, args[0] if args else ""):
                    return 1
        elif command == "merge":
            with locked(book):
                if not merge(book, args):
                    return 1
        elif command == "update":
            with locked(book):
                if not read_changes(book):
                    return 1
    except ModelError as error:
        print(f"Scribe: the model could not do this ({clean(error)}).")
        return 1
    return 0
