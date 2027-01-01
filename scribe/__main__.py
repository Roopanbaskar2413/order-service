"""Run Scribe.

  python -m scribe pr                 inside GitHub Actions, on a pull request
  python -m scribe main               inside GitHub Actions, on a push to main
  python -m scribe comment            inside GitHub Actions, on a `/scribe ...` comment
  python -m scribe first-book         inside GitHub Actions, run by hand
  python -m scribe local BASE [HEAD]  on your own machine; edits book/, commits nothing

Solo mode, on your own laptop (see scribe/SOLO.md):

  python -m scribe install            puts the `scribe` command on your machine
  scribe key [ollama [model]]         save your Gemini key, or use a local Ollama model
  scribe start                        first book, or add the hooks to a new clone
  scribe status | review | update
  scribe rewrite [page]               write pages again from the current code
  scribe merge PAGE PAGE              make one page out of two that overlap
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scribe import github, solo, team, tocheck
from scribe.core import IGNORED, Change, run
from scribe.models import ask
from scribe.pages import Page

BOOK = Path("book")
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, errors="replace"
    ).stdout


def today() -> str:
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%-d %b")


def diffs(base: str, head: str) -> dict[str, str]:
    names = git("diff", "--no-renames", "--name-only", "-z", base, head).split("\0")
    return {n: git("diff", "--no-renames", base, head, "--", n) for n in names if n}


def load_pages() -> list[Page]:
    return [Page(p.as_posix(), p.read_text()) for p in sorted(BOOK.glob("*.md"))]


def save(pages: list[Page]) -> None:
    for page in pages:
        Path(page.path).write_text(page.text)


def commit_and_push(
    paths: list[str], message: str, branch: str, retry: bool, author: str = ""
) -> bool:
    git("add", "--", *paths)
    if not git("status", "--porcelain", "--", *paths).strip():
        return False
    git("-c", f"user.name={github.BOT}", "-c", f"user.email={BOT_EMAIL}",
        "commit", "-m", message, *(["--author", author] if author else []), "--", *paths)
    try:
        git("push", "origin", f"HEAD:{branch}")
    except subprocess.CalledProcessError:
        # Someone else pushed meanwhile. On a pull request their push starts a new run,
        # so give up. On main, put our page commit on top and try once more.
        if not retry:
            raise
        git("-c", f"user.name={github.BOT}", "-c", f"user.email={BOT_EMAIL}",
            "pull", "--rebase", "origin", branch)
        git("push", "origin", f"HEAD:{branch}")
    return True


def keep_hand_edits(base: str) -> list[str]:
    """Start each page from before the pull request, unless a person edited it in it.

    Running twice on the same pull request then gives one set of edits, not two.
    Returns the pages a person edited.
    """
    by_hand = []
    for path in git("diff", "--name-only", base, "HEAD", "--", "book").split():
        if path.startswith(tocheck.DIR):  # redone item by item, so ticks are kept either way
            continue
        authors = git("log", "--format=%ae", f"{base}..HEAD", "--", path).split()
        if any(author != BOT_EMAIL for author in authors):
            by_hand.append(path)
        elif git("ls-tree", base, "--", path).strip():
            git("checkout", base, "--", path)
    return by_hand


def only_book_or_tests_changed(number: int, head: str) -> bool:
    """Was the code already checked, with nothing but the book or tests pushed since?"""
    comment = github.scribe_comment(number)
    checked = comment and re.search(r"<!-- checked (\w+) -->", comment["body"])
    if not checked:
        return False
    try:
        git("merge-base", "--is-ancestor", checked.group(1), head)
    except subprocess.CalledProcessError:
        return False
    if any(not name.startswith(IGNORED) for name in diffs(checked.group(1), head)):
        return False
    body = comment["body"].replace(checked.group(0), f"<!-- checked {head} -->")
    github.upsert_comment(number, body)
    return True


def already_checked(number: int, head: str, pages: list[Page], result) -> list[str]:
    """When the model fails on a rerun: files an earlier run saw, unchanged since.

    Their items stay as that run left them, instead of being listed as new ones.
    Returns those items and takes the files' new ones off `result`.
    """
    failed = set().union(set(), *(p.files for p in pages if p.path in result.failed))
    comment = failed and github.scribe_comment(number)
    seen = comment and re.search(r"<!-- (?:checked|partial) (\w+)", comment["body"])
    if not seen:
        return []
    try:
        git("merge-base", "--is-ancestor", seen.group(1), head)
    except subprocess.CalledProcessError:
        return []
    same = failed - set(diffs(seen.group(1), head))
    result.gaps = [g for g in result.gaps if g.file not in same]
    starts = tuple(f"`{f}`" for f in same)
    return [i["body"] for i in tocheck.of(f"PR #{number}") if i["body"].startswith(starts)]


def pull_request(event: dict) -> None:
    pr = event["pull_request"]
    number, head = pr["number"], git("rev-parse", "HEAD").strip()
    if event.get("action") == "synchronize" and only_book_or_tests_changed(number, head):
        print("Scribe: the code is as it was last checked.")
        return
    base = git("merge-base", pr["base"]["sha"], head).strip()
    note = f"{pr['title']}\n\n{pr.get('body') or ''}\n\n{git('log', '--format=%B', '--invert-grep', '--grep=^Scribe:', f'{base}..{head}')}"
    change = Change(f"PR #{number}", today(), diffs(base, head), note, github.linked_bugs(note))

    by_hand = keep_hand_edits(base)
    every = load_pages()
    pages = [p for p in every if p.path not in by_hand]
    listed_more = solo.take_on_new_files(pages, base, head)
    listed = set().union(*(p.files for p in every)) if every else set()
    result = run(pages, change, ask, reviewed=True, listed=listed)
    save(listed_more + result.changed_pages)
    if result.failed:  # keep what an earlier run wrote rather than going back to the old page
        git("checkout", head, "--", *result.failed)
    result.report += [f"`{p}`: edited by hand in this pull request, left as it is" for p in by_hand]
    if every:
        carried = already_checked(number, head, every, result)
        found = tocheck.bodies(result.gaps, result.suggestions, result.unchecked)
        tocheck.save(change.ref, change.date, found + carried)

    commit_and_push(["book"], f"Scribe: update the book for PR #{number}",
                             pr["head"]["ref"], retry=False)
    final = git("rev-parse", "HEAD").strip()

    found = team.changes(base, git)
    lines = [github.COMMENT_MARK, "### Scribe", *team.gap_block(change.ref)]
    if found:
        lines.append(f"This pull request changes {len(found)} place(s) in the book. "
                     "Please read them with the code.")
    lines += [f"- {line}" for line in result.report]
    if result.mismatches:
        lines += ["", "**The note and the code may disagree** (this never blocks the merge):"]
        lines += [f"- {m}" for m in result.mismatches]
    lines += team.card_block(found)
    if result.failed:
        lines += ["", "I could not check every page. If this merges as it is, I will try those "
                      "again on main and mark them not reviewed."]
        lines.append(f"<!-- partial {final} {','.join(result.failed)} -->")
    else:
        lines.append(f"<!-- checked {final} -->")
    github.upsert_comment(number, "\n".join(lines))


def push_to_main(event: dict) -> None:
    if not load_pages():
        print("Scribe: no book yet. Run the Scribe workflow by hand to write one.")
        return
    branch = event.get("ref", "refs/heads/main").removeprefix("refs/heads/")
    before, after = event["before"], event["after"]
    try:
        git("merge-base", "--is-ancestor", before, after)
    except subprocess.CalledProcessError:  # first push or force push
        before = git("rev-parse", f"{after}~1").strip()

    # Walk main one step at a time; skip what was already checked on its pull request.
    steps = git("rev-list", "--first-parent", "--reverse", f"{before}..{after}").split()
    files: dict[str, str] = {}
    notes, shas, leftovers = [], [], []
    commits: dict[str, list] = {}  # step -> (message, files) of the commits it brought in
    pending: list = []
    for sha in steps:
        left = github.left_to_check(sha)
        if left == set():
            continue
        changed = diffs(f"{sha}~1", sha)
        message = git("log", "-1", "--format=%B", sha)
        brought = solo.commit_notes(f"{sha}~1", sha)
        if left:
            commits[sha[:7]] = brought
            leftovers.append((sha[:7], changed, message, left))
            continue
        pending = brought + pending
        for name, diff in changed.items():
            files[name] = files.get(name, "") + diff
        notes.append(message)
        shas.append(sha[:7])

    jobs = [(short, changed, message, only) for short, changed, message, only in leftovers]
    if shas:
        commits[shas[-1]] = pending
        jobs.append((shas[-1], files, "\n".join(notes), None))
    if not jobs:
        print("Scribe: everything here was checked on its pull request.")
        return

    for short, changed, message, only in jobs:
        pages = load_pages()
        save(solo.take_on_new_files(pages, before, "HEAD"))
        listed = set().union(*(p.files for p in pages)) if pages else set()
        change = Change(short, today(), changed, message, github.linked_bugs(message),
                        commits[short])
        wanted = [p for p in pages if only is None or p.path in only]
        # Retrying failed pages only: the other files were seen on the pull request.
        theirs = None if only is None else set().union(set(), *(p.files for p in wanted))
        result = run(wanted, change, ask, reviewed=False, listed=listed, gap_files=theirs)
        save(result.changed_pages)
        print("\n".join(result.report))
        if pages:
            found = tocheck.bodies(result.gaps, result.suggestions, result.unchecked)
            tocheck.save(short, change.date, found)
            warn(result.gaps, short)
    save_to_main(jobs[-1][0], branch)


def warn(gaps: list, short: str) -> None:
    """Show what the book did not take in on the run itself, not only in its log."""
    def safe(text: str) -> str:
        return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")

    for gap in gaps[:20]:
        where = safe(gap.file).replace(":", "%3A").replace(",", "%2C")
        line = f",line={gap.line}" if gap.line else ""
        print(f"::warning file={where}{line}::Scribe, not in the book: {safe(gap.code or gap.why)}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if gaps and summary:
        with open(summary, "a") as handle:
            handle.write(f"### Scribe: not in the book ({short})\n\n"
                         + "".join(f"- {g.text()}\n" for g in gaps[:200]) + f"\nKept in {tocheck.path(short)}.\n")


def save_to_main(short: str, branch: str) -> None:
    try:
        commit_and_push(["book"], f"Scribe: mark pages for {short} as not reviewed", branch, retry=True)
    except subprocess.CalledProcessError:
        # A protected branch takes no direct push. Keep the work on a branch of its own.
        spare = f"scribe/book-{short}"
        git("push", "origin", f"HEAD:refs/heads/{spare}")
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        link = f"{server}/{os.environ.get('GITHUB_REPOSITORY', '')}/compare/{branch}...{spare}?expand=1"
        message = f"Scribe could not push to {branch}. Its book changes are on {spare}: open {link}"
        print(f"::error::{message}")
        raise SystemExit(message) from None


def local(base: str, head: str = "HEAD") -> None:
    note = git("log", "--format=%B", f"{base}..{head}")
    change = Change(git("rev-parse", "--short", head).strip(), today(), diffs(base, head), note)
    result = run(load_pages(), change, ask, reviewed=True)
    save(result.changed_pages)
    print("\n".join(result.report + result.mismatches))
    found = tocheck.bodies(result.gaps, result.suggestions, result.unchecked)
    if found:
        print("Not in the book, please check:")
        print("\n".join(f"- {b}" for b in found))


def main(argv: list[str]) -> int:
    if argv[:1] and argv[0] in solo.COMMANDS:
        return solo.main(argv)
    if argv[:1] == ["local"] and len(argv) in (2, 3):
        local(*argv[1:])
    elif argv in (["pr"], ["main"], ["comment"]):
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        if argv == ["comment"]:
            team.command(event, git, load_pages, commit_and_push)
        elif argv == ["pr"]:
            pull_request(event)
        else:
            push_to_main(event)
    elif argv == ["first-book"]:
        note = team.first_book(git, commit_and_push)
        print(note)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(note + "\n")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
