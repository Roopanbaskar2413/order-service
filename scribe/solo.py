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

from scribe import models
from scribe.links import with_imports
from scribe.core import CLIENT_WORDS, EVERYTHING_BELOW, Change, apply_edits, clean, parse, redact, run
from scribe.models import ModelError
from scribe.pages import STATUS, STICKY, Page, alike

COMMANDS = ("install", "key", "start", "status", "review", "update", "rewrite", "merge", "hook")
HOOKS = ("pre-push", "post-merge", "post-rewrite")
MARK = "# added by scribe"
ask = models.ask  # tests swap this for a fake

IGNORED = (".github/", ".gitignore", "README.md")
# Never read or send these.
PRIVATE = re.compile(r"(^|/)(\.env[^/]*|[^/]*\.(pem|key|p12|pfx)|[^/]*(secret|credential)[^/]*)$", re.I)
CODE = re.compile(
    r"\.(py|js|jsx|ts|tsx|go|java|kt|rb|rs|php|cs|swift|scala|c|h|cpp|sql|vue|svelte|html)$"
)
SKIP_DIRS = re.compile(r"(^|/)(node_modules|vendor|dist|build|\.venv|venv|tests?|__pycache__)/")
# Words a customer would never say.
JARGON = re.compile(
    r"(?i)\b(api|endpoint|token|jwt|database|db|schema|payload|cache|redis|http|request body|"
    r"query|null|boolean|connection pool|[45]\d\d)\b|\w_\w|\(\)"
)
MAX_FILE_CHARS = 20_000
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


def changed_lines(before: str, after: str) -> str:
    """Only what changed. New lines carry their number, so one can be dropped by it."""
    old, new = before.split("\n"), after.split("\n")
    shown = []
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        shown += [f"  -      {line}" for line in old[a:b] if line and not line.startswith(STATUS)]
        shown += [f"  +[{n + 1:>3}] {new[n]}" for n in range(c, d)
                  if new[n] and not new[n].startswith(STATUS)]
    return "\n".join(shown)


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


def same_elsewhere(book: Book, name: str, before: str, after: str) -> None:
    """A wrong line is often on a second page too. Offer to fix it there the same way."""
    old, new = before.split("\n"), after.split("\n")
    fixes = []
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            for offset, line in enumerate(old[a:b]):
                if len(line) > 20 and not line.startswith(STATUS) and line not in new:
                    fixes.append((line, new[c + offset] if tag == "replace" and c + offset < d else ""))
    for other in book.pages():
        path = Path(other.path)
        if path.name == name:
            continue
        for wrong, right in fixes:
            lines = other.text.split("\n")
            at = next((i for i, line in enumerate(lines) if alike(line, wrong) > 0.85), None)
            if at is None:
                continue
            action = f"change it to: {right}" if right else "remove it"
            reply = answer(f"\n{path.name} says it too:\n  {lines[at]}\n{action}? (yes/no): ")
            if reply and reply.lower() in ("y", "yes"):
                book.state["pending"].setdefault(path.name, other.text)
                other.replace_at(at, right)
                path.write_text(other.text)


HELP = "yes / Enter for later / -N to drop line N / e to edit / or type what is wrong: "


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
                page = Page(name, text)
                at = page.find({"line": reply[1:]})
                if at is None:
                    print("Scribe: that line can't be dropped.")
                    continue
                page.replace_at(at, "")
                path.write_text(page.text)
            else:
                try:
                    revise(path, reply)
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
    print(f"\nReview done: {approved} approved, {len(book.state['pending'])} left for later.")


def revise(path: Path, correction: str) -> None:
    page = Page(str(path), path.read_text())
    data = parse(ask(f"""One page of a plain-words book about a software project is wrong.
{EVERYTHING_BELOW}
Fix only what the engineer's correction says. The page lines are numbered: give the number
of each line to change. The "N| " is not part of the text.
Answer with JSON only: {{"edits": [{{"line": 12, "new": "replacement, or empty to remove"}}]}}

BEGIN CORRECTION
{redact(correction)}
END CORRECTION
BEGIN PAGE
{page.numbered()}
END PAGE"""))
    done, _ = apply_edits(page, data.get("edits"), None)
    if not done:
        raise ModelError("it did not say which line to change")
    path.write_text(page.text)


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
    groups: dict[str, list[Page]] = {}
    for page in pages:
        groups.setdefault(behind.get(Path(page.path).name, base), []).append(page)

    short, updated, failed = target[:7], 0, {}
    for start, group in groups.items():
        if start == target or not git("rev-parse", "--verify", "-q", f"{start}^{{commit}}", check=False):
            continue
        names = git("diff", "--no-renames", "--name-only", "-z", start, target).split("\0")
        diffs = {
            n: git("diff", "--no-renames", start, target, "--", n)
            for n in names if n and not PRIVATE.search(n)
        }
        change = Change(short, today(), diffs, git("log", "--format=%B", f"{start}..{target}"))
        before = {p.path: p.text for p in group}
        result = run(group, change, ask, reviewed=False, pending="", ignored=IGNORED, listed=listed)
        for line in result.report:
            if "could not check" in line or "not applied" in line or (
                    line.startswith("No page lists") and start == base):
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
    book.mark_read(target)
    book.save()
    print(f"Scribe: read up to {short}, {updated} page(s) to review.")
    if failed:
        print(f"Scribe: {len(failed)} page(s) not done yet. Run `scribe update` later.")
    return not failed


def without_status(text: str) -> str:
    return re.sub(rf"^{STATUS} .*$", "", text, flags=re.M)


def _new_status(page: Page, short: str) -> str:
    return page.status if page.status.startswith(STICKY) else f"not reviewed ({short})"


# --- the first book ----------------------------------------------------------


def source_files() -> list[str]:
    return [
        f for f in git("ls-files", "-z").split("\0")
        if CODE.search(f) and not SKIP_DIRS.search(f) and not PRIVATE.search(f)
        and Path(f).is_file() and not Path(f).is_symlink()
    ]


def read_source(path: str) -> str:
    return redact(Path(path).read_text(errors="replace")[:MAX_FILE_CHARS])


def list_features(files: list[str]) -> list[dict]:
    readme = redact(Path("README.md").read_text(errors="replace")[:6000]) if Path("README.md").is_file() else ""
    data = parse(ask(f"""List the features of this software project, as a client would name them.
{EVERYTHING_BELOW}
At most 25, with no overlap: each behaviour belongs to exactly one feature. Join things a\nclient sees as one (sign up, login and login limits are one; viewing and editing the same\nthing are one). For each, give the files (from the list only) that make it work.
Answer with JSON only: {{"features": [{{"name": "short name", "files": ["path"]}}]}}

BEGIN README
{readme}
END README
BEGIN FILES
{chr(10).join(files[:1500])}
END FILES"""))
    features = []
    for item in data.get("features") or []:
        if isinstance(item, dict) and clean(item.get("name")):
            own = [f for f in item.get("files") or [] if f in files]
            features.append({"name": clean(item["name"], 60), "files": own})
    if not features:
        raise ModelError("the model listed no features")
    return features[:25]


def check_list(features: list[dict], files: list[str]) -> list[dict] | None:
    while True:
        print("\nFeatures found:")
        for number, feature in enumerate(features, 1):
            print(f"  {number}. {feature['name']}  ({len(feature['files'])} files)")
        reply = answer("yes to write these / -3 to drop one / +Name to add one / no to stop: ")
        if reply is None or reply.lower() in ("n", "no"):
            return None
        if reply.lower() in ("y", "yes"):
            return features
        if re.fullmatch(r"-\d+", reply) and 0 < int(reply[1:]) <= len(features):
            del features[int(reply[1:]) - 1]
        elif reply.startswith("+") and clean(reply[1:]):
            name = clean(reply[1:], 60)
            where = answer("which files? (part of a path, Enter to skip): ") or ""
            features.append({"name": name, "files": [f for f in files if where and where in f][:15]})


def write_page(feature: dict, commit: str, known: list[str]) -> str:
    # The model names the main files; what they call into changes the feature too.
    files = with_imports(feature["files"], known)
    sources, size = [], 0
    for path in files:
        text = read_source(path)
        if size + len(text) > MAX_PAGE_CHARS:
            break
        sources.append(f"FILE {path}\n{text}")
        size += len(text)
    data = parse(ask(f"""Write one page of a plain-words book about a software project.
Feature: {feature['name']}
{EVERYTHING_BELOW}
Plain words. Say only what the code shows. No links.
An engineer will read this while a client is complaining, so the failures matter most:
list EVERY case where the code refuses or fails the request (not found, not allowed,
not enough, limit reached, invalid input), and what the client would say when it happens.
{CLIENT_WORDS}
Answer with JSON only:
{{"client_words": "what it does, one sentence a client would say",
  "how": ["short step", "..."], "tables": ["database table names used"],
  "refusals": [{{"when": "the case, and the error the code gives", "client_says": "their complaint"}}],
  "problems": ["known limits visible in the code"],
  "client_might_say": ["other questions or complaints, not only happy requests"]}}

BEGIN CODE
{chr(10).join(sources)}
END CODE"""))

    refusals = [r for r in data.get("refusals") or [] if isinstance(r, dict)][:12]
    for r in refusals:
        if JARGON.search(clean(r.get("client_says"))):
            r["client_says"] = ""
    refused = "\n".join(f"- {clean(r.get('when'))}" for r in refusals if clean(r.get("when")))
    complaints = "".join(f"- {clean(r.get('client_says'))}\n" for r in refusals if clean(r.get("client_says")))

    def bullets(key: str) -> str:
        items = data.get(key) if isinstance(data.get(key), list) else []
        if key == "client_might_say":
            items = [i for i in items if not JARGON.search(str(i))]
        return "\n".join(f"- {clean(i)}" for i in items[:12] if clean(i)) or "- Not known."

    tables = data.get("tables") if isinstance(data.get("tables"), list) else []
    tables = ", ".join(t for t in map(str, tables) if re.fullmatch(r"\w+", t)) or ""
    return f"""# {feature['name']}

{STATUS} not reviewed (first book, from {commit})

## In client words

{clean(data.get('client_words'))}

## How it works

{bullets('how')}

Refused or fails when:

{refused or '- None seen in this code.'}

## Uses

- **Files:** {', '.join(files)}
- **Tables:** {tables}

## Recent changes

- First book written {today()}, from {commit}.

## Known problems

{bullets('problems')}

## A client might say

These are guesses, not heard on a call.

{complaints}{bullets('client_might_say')}
"""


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
    pages = {}
    for number, feature in enumerate(features, 1):
        print(f"Writing {number}/{len(features)}: {feature['name']}")
        slug = re.sub(r"[^a-z0-9]+", "-", feature["name"].lower()).strip("-") or f"feature-{number}"
        while f"{slug}.md" in pages:
            slug += "-2"
        try:
            pages[f"{slug}.md"] = write_page(feature, commit[:7], files)
        except ModelError as error:
            print(f"Scribe: could not write it ({clean(error)}). `scribe rewrite {slug}` does it later.")
            pages[f"{slug}.md"] = stub_page(feature, commit[:7])
    for name, text in pages.items():
        private_write(book.pages_dir / name, text)
    book.mark_read(commit)
    book.state["pending"] = dict.fromkeys(pages, "")  # review shows the whole page
    book.save()
    print(f"Book written: {book.pages_dir}\nRead the pages, then mark them with `scribe review`.")
    return True


def stub_page(feature: dict, commit: str) -> str:
    empty = "\n\n".join(f"## {s}\n\n- Not known." for s in ("In client words", "How it works"))
    return f"""# {feature['name']}

{STATUS} not checked (not written yet, from {commit})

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
            if reply.isdigit() and 0 < int(reply) <= len(installed):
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
        elif command == "review":
            with locked(book):
                if not book.state["pending"]:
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
