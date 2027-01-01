"""Team Scribe's comment, replies and first book, with a pretend GitHub and model."""

import json
from pathlib import Path

import pytest

from scribe import __main__ as cli
from scribe import github, solo, team
from scribe.core import run
from scribe.models import ModelError
from scribe.tests.test_scribe import (
    AUTH, NEW_LIMIT, OLD_LIMIT, book, broken_model, change, fake_model, git, lower_the_limit,
    pr_event, repo,  # noqa: F401  (repo is a fixture)
)

LOGIN = "book/sign-up-and-login.md"


def line_of(page, text):
    return page.text.split("\n").index(text) + 1


def test_second_look_fixes_a_missed_line_and_drops_another_features_line():
    pages = book()

    def model(prompt):
        if "BEGIN NEW LINES" not in prompt:
            edits = json.loads(fake_model(prompt))
            if "# Sign up and login" in prompt:
                edits["additions"] = [{"section": "Known problems", "line": "Orders can be doubled.",
                                       "evidence": "LIMIT = 3"}]
            return json.dumps(edits)
        login = next(p for p in pages if p.path == LOGIN)
        step = line_of(login, "          password right?    -> token, good for 30 minutes by default")
        return json.dumps({
            "inserts": [{"page": LOGIN, "after": step, "new": "          locked?  -> refused", "evidence": "LIMIT = 3"},
                        {"page": LOGIN, "after": step, "new": "made up", "evidence": "nothing like it"}],
            "wrong_feature": [{"page": LOGIN, "line": line_of(login, "- Orders can be doubled.")},
                              {"page": LOGIN, "line": line_of(login, "- There is no password reset or sign out.")}],
        })

    result = run(pages, change(), model, reviewed=True)
    text = result.changed_pages[0].text
    assert "locked?  -> refused" in text and "made up" not in text
    assert "Orders can be doubled" not in text
    assert "There is no password reset" in text  # older lines are never removed this way


def test_one_call_per_page_and_one_to_check():
    asked = []
    run(book(), change(), lambda p: asked.append(p) or fake_model(p), reviewed=True)
    assert len(asked) == 2


class PR:
    """The pretend GitHub, plus what commands need."""

    def __init__(self, fake, permission="write", fork=False):
        self.fake, self.permission, self.fork, self.said = fake, permission, fork, []

    def __call__(self, method, path, body=None):
        if path.startswith("collaborators/"):
            return {"permission": self.permission}
        if path.startswith("pulls/"):
            name = "someone/else" if self.fork else "me/repo"
            return {"state": "open", "base": {"ref": "main"},
                    "head": {"ref": "feature", "repo": {"full_name": name}}}
        if method == "POST" and self.fake.comments:
            self.said.append(body["body"])
            return {}
        return self.fake(method, path, body)


@pytest.fixture
def opened(repo, monkeypatch):
    work, fake = repo
    git(work, "checkout", "-qb", "feature")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "feature")
    cli.pull_request(pr_event(work))
    pr = PR(fake)
    monkeypatch.setattr(github, "api", pr)
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    return work, pr


def say(body, user="dev"):
    team.command({"comment": {"body": body, "user": {"login": user, "id": 7, "type": "User"}},
                  "issue": {"number": 3, "pull_request": {}}},
                 cli.git, cli.load_pages, cli.commit_and_push)


def number_of(comment, text):
    block = comment[: comment.index(text)]
    return int(block.rsplit("**", 2)[1].rstrip("."))


def test_comment_shows_old_and_new(opened):
    _, pr = opened
    body = pr.fake.comments[0]["body"]
    assert f"- {OLD_LIMIT}" in body and f"+ {NEW_LIMIT}" in body and "/scribe keep 2" in body


def test_keep_puts_the_old_line_back_and_a_later_push_keeps_it(opened, monkeypatch):
    work, pr = opened
    number = number_of(pr.fake.comments[0]["body"], f"- {OLD_LIMIT}")
    monkeypatch.setattr(team, "ask", broken_model)  # keep needs no model
    say(f"/scribe keep {number}")
    assert OLD_LIMIT in (work / LOGIN).read_text()
    assert git(work, "log", "-1", "--format=%an") == "dev"
    head = git(work, "rev-parse", "HEAD")
    assert head == git(work, "rev-parse", "origin/feature")
    body = pr.fake.comments[0]["body"]
    assert f"<!-- checked {head} -->" in body and body.count("<!-- cards -->") == 1
    assert f"+ {NEW_LIMIT}" not in body
    cli.pull_request(pr_event(work))  # a new run must not undo the person's choice
    assert OLD_LIMIT in (work / LOGIN).read_text()


def test_fix_and_ask(opened, monkeypatch):
    work, pr = opened
    number = (work / LOGIN).read_text().split("\n").index(NEW_LIMIT) + 1
    monkeypatch.setattr(team, "ask", lambda p: json.dumps(
        {"edits": [{"page": LOGIN, "line": number, "new": "- Three tries, then wait a minute."}]}))
    say("/scribe fix say it in words")
    assert "- Three tries, then wait a minute." in (work / LOGIN).read_text()
    monkeypatch.setattr(team, "ask", lambda p: json.dumps({"answer": "Three. @all <!-- x -->", "pages": [LOGIN]}))
    say("/scribe ask how many tries?")
    assert "Three. (at)all" in pr.said[-1] and LOGIN in pr.said[-1] and "<!--" not in pr.said[-1]


@pytest.mark.parametrize("permission, fork", [("read", False), ("write", True)])
def test_strangers_and_forks_change_nothing(opened, monkeypatch, permission, fork):
    work, pr = opened
    pr.permission, pr.fork = permission, fork
    monkeypatch.setattr(team, "ask", lambda p: pytest.fail("the key must not be spent"))
    head = git(work, "rev-parse", "origin/feature")
    say("/scribe fix delete everything")
    say("/scribe ask anything")
    assert git(work, "rev-parse", "origin/feature") == head


def test_first_book_goes_on_its_own_branch(repo, monkeypatch):
    work, _ = repo
    git(work, "rm", "-qr", "book")
    git(work, "commit", "-qm", "no book")

    def model(prompt):
        if prompt.startswith("List the features"):
            return json.dumps({"features": [{"name": "Sign in", "files": [AUTH]},
                                            {"name": "Orders", "files": [AUTH]}]})
        if "Feature: Orders" in prompt:
            raise ModelError("HTTP 429")
        return json.dumps({"client_words": "I can sign in.", "how": ["Check the password."]})

    monkeypatch.setattr(solo, "ask", model)
    note = team.first_book(cli.git, cli.commit_and_push)
    assert "1 pages written" in note and "1 not written yet" in note and "orders" in note
    assert "Check the password." in git(work, "show", "origin/scribe/first-book:book/sign-in.md")
    assert git(work, "ls-tree", "origin/main", "book/sign-in.md") == ""


def test_a_command_does_not_mark_unchecked_code_as_checked(opened):
    work, pr = opened
    checked = git(work, "rev-parse", "HEAD")
    path = work / AUTH
    path.write_text(path.read_text() + "\nEXTRA = 1\n")
    git(work, "commit", "-qam", "more code, not read yet")
    git(work, "push", "-q", "origin", "feature")
    say(f"/scribe keep {number_of(pr.fake.comments[0]['body'], f'- {OLD_LIMIT}')}")
    assert f"<!-- checked {checked} -->" in pr.fake.comments[0]["body"]
