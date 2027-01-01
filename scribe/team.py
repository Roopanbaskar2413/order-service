"""Team Scribe on a pull request: the comment, the replies, and the first book."""

from __future__ import annotations

import difflib
import math
import os
import re
from pathlib import Path

from scribe import github, models, solo, tocheck
from scribe.core import (
    CLIENT_WORDS, EVERYTHING_BELOW, apply_edits, clean, parse, redact,
)
from scribe.models import ModelError
from scribe.pages import SECTIONS, STATUS, Page

ask = models.ask  # tests swap this for a fake
MAX_CARDS = 30
MAX_READ = 20  # pages sent for a question or a correction
MAX_COMMAND = 1000
HELP = """Reply on this pull request:
- `/scribe keep 2` puts back the old line of change 2 (no AI call)
- `/scribe fix <what is wrong or missing>` rewrites or adds lines (one AI call)
- `/scribe done 2` or `/scribe done all` ticks off what was not in the book (no AI call)
- `/scribe ask <question>` answers from the book (one AI call)"""


def changes(base: str, git) -> list[tuple[str, int, list[str], list[str]]]:
    """Every block of lines this pull request changed in the book: (page, at, old, new)."""
    found = []
    for path in sorted(git("diff", "--name-only", base, "HEAD", "--", "book").split()):
        if path.startswith(tocheck.DIR) or not git("ls-tree", base, "--", path).strip() or not Path(path).exists():
            continue
        old = git("show", f"{base}:{path}").split("\n")
        new = Path(path).read_text().split("\n")
        matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
        for tag, a, b, c, d in matcher.get_opcodes():
            was, now = old[a:b], new[c:d]
            if tag != "equal" and not all(l.startswith(STATUS) or not l for l in was + now):
                found.append((path, c, was, now))
    return found


def cards(found: list) -> list[str]:
    """Old and new, red and green, one numbered block per change."""
    lines = []
    for number, (path, _, was, now) in enumerate(found[:MAX_CARDS], 1):
        show = lambda mark, block: [f"{mark} {l.replace('```', '')[:400]}" for l in block if l]
        lines += ["", f"**{number}.** `{path}`", "```diff", *show("-", was), *show("+", now), "```"]
    if len(found) > MAX_CARDS:
        lines.append(f"…and {len(found) - MAX_CARDS} more in the Files tab.")
    return lines


def keep(found: list, number: int) -> str:
    """Put one change back the way it was. Returns the page, or "" if there is no such number."""
    if not 0 < number <= len(found):
        return ""
    path, at, was, now = found[number - 1]
    lines = Path(path).read_text().split("\n")
    lines[at : at + len(now)] = was
    Path(path).write_text("\n".join(lines))
    return path


def whole_book(pages: list[Page]) -> str:
    return "\n".join(f"PAGE {p.path}\n{p.numbered()}" for p in pages)


def relevant(pages: list[Page], text: str) -> list[Page]:
    """The pages that share the rarest words with the question. All of a small book."""
    if len(pages) <= MAX_READ + 5:
        return pages
    words = lambda s: {w.rstrip("s") for w in re.findall(r"[a-z0-9]{3,}", s.lower())}
    each = [words(p.text) for p in pages]
    wanted = {w: math.log(len(pages) / n) for w in words(text) if (n := sum(w in e for e in each))}
    scores = [sum(v for w, v in wanted.items() if w in e) for e in each]
    best = sorted(range(len(pages)), key=lambda i: (-scores[i], i))[:MAX_READ]
    return [pages[i] for i in sorted(best)]


def fix(pages: list[Page], correction: str) -> list[str]:
    """Rewrite what the person says is wrong, on every page that says it."""
    pages = relevant(pages, correction)
    data = parse(ask(f"""A plain-words book about a software project has something wrong in it.
{EVERYTHING_BELOW}
Fix only what the engineer's correction says, on every page where it is wrong. Do not move
lines to pages about other features. {CLIENT_WORDS}
If the correction says something is missing, add it on the one page it belongs to.
The lines are numbered; the "N| " is not part of the text.
Answer with JSON only: {{"edits": [{{"page": "book/x.md", "line": 12, "new": "or empty to remove"}}],
  "additions": [{{"page": "book/x.md", "section": "one of {SECTIONS}", "line": "text without the dash"}}]}}

BEGIN CORRECTION
{redact(correction)}
END CORRECTION
BEGIN BOOK
{whole_book(pages)}
END BOOK"""))
    edited = []
    for page in pages:
        mine = [e for e in data.get("edits") or [] if isinstance(e, dict) and e.get("page") == page.path]
        done, _ = apply_edits(page, mine, None)
        done += add_lines(page, [a for a in data.get("additions") or []
                                 if isinstance(a, dict) and a.get("page") == page.path])
        if done:
            Path(page.path).write_text(page.text)
            edited.append(page.path)
    return edited


def add_lines(page: Page, additions: list) -> int:
    """Lines a person said are missing."""
    added = 0
    for item in additions:
        if isinstance(item, dict) and item.get("section") != "Recent changes":
            line = clean(item.get("line"))
            if line and f"- {line}" not in page.text.split("\n"):
                added += page.add_bullet(str(item.get("section")), line)
    return added


def only_some(read: list, every: list) -> str:
    return f"\n\nI read the {len(read)} closest of {len(every)} pages." if len(read) < len(every) else ""


def answer_question(pages: list[Page], question: str) -> str:
    every, pages = pages, relevant(pages, question)
    data = parse(ask(f"""Answer an engineer's question from this book about their software, and only from it.
{EVERYTHING_BELOW}
If the book doesn't say, answer that it doesn't. Short and plain.
Answer with JSON only: {{"answer": "...", "pages": ["book/x.md"]}}

BEGIN QUESTION
{redact(question)}
END QUESTION
BEGIN BOOK
{whole_book(pages)}
END BOOK"""))
    text = clean(data.get("answer"), 1500) or "The book doesn't say."
    used = [p.path for p in pages if p.path in (data.get("pages") or [])]
    return text + (f"\n\nFrom: {', '.join(f'`{p}`' for p in used)}" if used else "") + only_some(pages, every)


def may_write(login: str) -> bool:
    """Only people who can push here may change pages or spend the AI key."""
    try:
        return github.api("GET", f"collaborators/{login}/permission")["permission"] in ("admin", "write")
    except (OSError, KeyError):
        return False


def command(event: dict, git, load_pages, commit_and_push) -> None:
    """A `/scribe ...` comment on a pull request."""
    comment, issue = event["comment"], event["issue"]
    words = comment["body"].strip().split(None, 2)
    if "pull_request" not in issue or not words or words[0] != "/scribe":
        return
    login, number = comment["user"]["login"], issue["number"]
    if comment["user"].get("type") == "Bot" or not may_write(login):
        print("Scribe: ignored, only people with write access can give commands.")
        return

    def say(text: str) -> None:
        github.api("POST", f"issues/{number}/comments", {"body": text})

    verb = words[1].lower() if len(words) > 1 else "help"
    rest = (words[2] if len(words) > 2 else "").strip()[:MAX_COMMAND]
    pr = github.api("GET", f"pulls/{number}")
    repo = os.environ["GITHUB_REPOSITORY"]
    if (pr["head"]["repo"] or {}).get("full_name") != repo or pr["state"] != "open":
        say("Scribe only takes commands on open pull requests from a branch of this repository.")
        return
    if verb not in ("keep", "fix", "ask", "done") or not rest:
        say(HELP)
        return

    branch = pr["head"]["ref"]
    git("fetch", "origin", branch, pr["base"]["ref"])
    git("checkout", "-B", "scribe-command", f"origin/{branch}")
    if not Path("book").is_dir():
        say("This branch has no book yet. Merge the main branch into it first.")
        return
    base = git("merge-base", f"origin/{pr['base']['ref']}", "HEAD").strip()
    before = git("rev-parse", "HEAD").strip()
    pages = load_pages()

    try:
        if verb == "ask":
            say(f"**Scribe:** {answer_question(pages, rest)}")
            return
        if verb == "done":
            if not tocheck.tick(rest.lower(), f"PR #{number}"):
                say("There is no open item with that number.")
                return
            edited = [tocheck.path(f"PR #{number}")]
        elif verb == "keep":
            path = keep(changes(base, git), int(rest) if rest.isdigit() else 0)
            edited = [path] if path else []
        else:
            edited = fix(pages, rest)
    except ModelError as error:
        say(f"Scribe could not do that ({clean(error)}). Try again later; `/scribe keep N` needs no AI.")
        return
    if not edited:
        say("I changed nothing: I could not tell which line you meant."
            + only_some(relevant(pages, rest), pages) if verb == "fix" else
            "I changed nothing: I could not tell which line you meant.")
        return

    # Committed in the asker's name, so a later run treats it as their edit and keeps it.
    author = f"{login} <{comment['user']['id']}+{login}@users.noreply.github.com>"
    commit_and_push(edited, f"Scribe: {verb} asked by {login}", branch, retry=False, author=author)
    update_comment(number, base, git, before)
    say(f"Done: {', '.join(f'`{p}`' for p in edited)}. The list above is up to date.")


def gap_block(ref: str) -> list[str]:
    """The open items of this pull request, numbered for `/scribe done`."""
    waiting = tocheck.waiting(ref)
    lines = [GAPS_START]
    if waiting:
        lines += ["", f"**Not in the book: {len(waiting)} to check.** No line of the book quotes these. "
                      "Add what is missing with `/scribe fix ...`, then `/scribe done N`."]
        lines += [f"{n}. {i['body']}" for n, i in enumerate(waiting[:MAX_CARDS], 1)]
        if len(waiting) > MAX_CARDS:
            lines.append(f"…and {len(waiting) - MAX_CARDS} more in `{tocheck.path(ref)}`.")
        lines.append("")
    return [*lines, GAPS_END]


def update_comment(number: int, base: str, git, before: str) -> None:
    """Keep the Scribe comment's report and redo its cards after a command."""
    existing = github.scribe_comment(number)
    body = existing["body"] if existing else f"{github.COMMENT_MARK}\n### Scribe"
    found = re.findall(r"<!-- (?:checked|partial) .*?-->", body)
    kept = body.split(CARDS_START)[0]
    kept = re.sub(r"<!-- (?:checked|partial) .*?-->", "", kept).rstrip()
    block = "\n".join(gap_block(f"PR #{number}"))
    pattern = re.compile(f"{GAPS_START}.*?{GAPS_END}", re.S)
    kept = pattern.sub(lambda _: block, kept) if pattern.search(kept) else f"{kept}\n{block}"
    # Only the book moved. A marker for an older commit stays old, so that newer code
    # that is still waiting to be checked is not skipped.
    head = git("rev-parse", "HEAD").strip()
    markers = [m.replace(f" {before} ", f" {head} ") for m in found]
    lines = [kept, *card_block(changes(base, git)), *markers]
    github.upsert_comment(number, "\n".join(lines))


CARDS_START, CARDS_END = "<!-- cards -->", "<!-- /cards -->"
GAPS_START, GAPS_END = "<!-- gaps -->", "<!-- /gaps -->"


def card_block(found: list) -> list[str]:
    body = cards(found) if found else ["", "No lines of the book differ from before."]
    return [CARDS_START, *body, "", HELP, CARDS_END]


# --- the first book ----------------------------------------------------------


def first_book(git, commit_and_push) -> str:
    """Write a book for a repository that has none, on its own branch, for review.

    Run again, it writes the pages an earlier run had to leave.
    """
    commit = git("rev-parse", "--short", "HEAD").strip()
    branch = "scribe/first-book"
    if not list(Path("book").glob("*.md")):
        if git("ls-remote", "--heads", "origin", branch).strip():  # not merged yet: go on there
            git("fetch", "origin", branch)
            git("checkout", "-B", branch, f"origin/{branch}")
    elif any(p.unwritten for p in book_pages()):
        branch = f"scribe/rest-of-book-{commit}"

    existing = book_pages()
    waiting = [p for p in existing if p.unwritten]
    if existing and not waiting:
        return "This repository already has a book."
    files = solo.source_files()
    if existing:
        features = [{"name": solo.title(p), "files": sorted(p.files & set(files))} for p in waiting]
    else:
        features = solo.list_features(files)
    git("checkout", "-B", branch)
    Path("book").mkdir(exist_ok=True)
    pages, unwritten = solo.write_pages(features, commit, files)
    # A page being finished keeps its own file name.
    names = [p.path for p in waiting] if existing else [f"book/{n}" for n in pages]
    for path, text in zip(names, pages.values()):
        Path(path).write_text(text)
    missed = "" if existing else solo.in_no_page(features, files)
    written = {Path(path).name: text for path, text in zip(names, pages.values())}
    open_items = ([missed] if missed else []) + solo.unconfirmed(written)
    if open_items:
        tocheck.save(commit, solo.today(), open_items)
    if len(unwritten) == len(features) and existing:
        return f"Nothing written: the model failed. {len(waiting)} page(s) still to write."
    commit_and_push(["book"], "Scribe: first book", branch, retry=False)
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    link = f"{server}/{os.environ.get('GITHUB_REPOSITORY', '')}/compare/{branch}?expand=1"
    note = f"{len(features) - len(unwritten)} pages written. Open a pull request to review them: {link}"
    if unwritten:
        note += (f"\n{len(unwritten)} not written yet (the model failed): {', '.join(unwritten[:10])}"
                 f"{' and more' if len(unwritten) > 10 else ''}. Run this workflow again later.")
    return note + (f"\n{missed}" if missed else "")


def book_pages() -> list[Page]:
    return [Page(p.as_posix(), p.read_text()) for p in sorted(Path("book").glob("*.md"))]
