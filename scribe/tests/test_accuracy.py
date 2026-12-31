"""The ways pages went wrong in real use, each with the guard against it."""

import json

from scribe import solo
from scribe.core import Change, apply_edits, commit_note, cosmetic, run, update_page
from scribe.pages import Page
from scribe.tests.test_solo import NEW, OLD, Answers, commit, me, page, pending  # noqa: F401

PAGE = """# Login

Status: reviewed 29 Dec

## In client words

I can sign in.

## How it works

- Sign-in locks after 5 wrong passwords.
- The password must be 8 to 72 characters.

## Uses

- **Files:** auth.py
- **Tables:** users

## Recent changes

- First book written.

## Known problems

- There is no password reset.

## A client might say

- I can't log in.
"""


def diff(*lines):
    return "diff --git a/auth.py b/auth.py\n@@ -1 +1 @@\n" + "\n".join(lines)


def test_comment_only_changes_never_reach_the_model():
    assert cosmetic("auth.py", diff("-# old words", "+# new words", "+"))
    assert not cosmetic("auth.py", diff("-    x = 1", "+x = 1")), "indentation can change behaviour"
    assert not cosmetic("auth.py", diff("-LIMIT = 5", "+LIMIT = 3"))
    assert not cosmetic("schema.sql", diff("-# a", "+# b"))
    asked = []
    result = run([Page("login.md", PAGE)], Change("abc", "31 Dec", {"auth.py": diff("+# note")}),
                 asked.append, reviewed=False)
    assert asked == [] and result.changed_pages == []


def test_a_true_line_is_not_removed_when_the_change_only_adds_code():
    book = Page("login.md", PAGE)
    number = PAGE.split("\n").index("- The password must be 8 to 72 characters.") + 1
    done, notes = apply_edits(book, [{"line": number, "new": "", "evidence": "+LIMIT = 3"}], diff("+LIMIT = 3"))
    assert done == 0 and "took no code out" in notes[0] and book.text == PAGE
    done, _ = apply_edits(book, [{"line": number, "new": "", "evidence": "-MIN = 8"}], diff("-MIN = 8"))
    assert done == 1


def test_developer_talk_is_not_added_to_what_a_client_might_say():
    book = Page("login.md", PAGE)
    answer = {"summary": "s", "evidence": "+LIMIT = 3", "additions": [
        {"section": "A client might say", "line": "The server returns 423.", "evidence": "+LIMIT = 3"},
        {"section": "A client might say", "line": "It says my account is locked.", "evidence": "+LIMIT = 3"}]}
    update_page(book, Change("abc", "31 Dec", {}), diff("+LIMIT = 3"),
                lambda prompt: json.dumps(answer), check_fixed=False)
    assert "423" not in book.text and "my account is locked" in book.text


def test_the_reason_comes_from_the_line_that_says_why_and_the_right_commit():
    change = Change("abc", "31 Dec", {}, "everything", commits=[
        ("Add order export", {"orders.py"}),
        ("Lower the limit\n\nThree tries, so that guessing is harder. Also tidy.", {"auth.py"}),
    ])
    mine = change.about({"auth.py"})
    assert "export" not in mine.note
    assert commit_note(mine) == "Three tries, so that guessing is harder"
    assert commit_note(Change("abc", "31 Dec", {}, "Lower the limit")) == "Lower the limit"


def test_minus_gives_a_changed_line_its_old_text_back(tmp_path):
    path = tmp_path / "login.md"
    changed = PAGE.replace("after 5 wrong", "after 3 wrong")
    path.write_text(changed)
    number = changed.split("\n").index(NEW) + 1
    assert solo.drop_line(path, PAGE, number)
    assert path.read_text() == PAGE


def test_plus_puts_a_removed_line_back_and_so_can_a_correction(tmp_path, monkeypatch):
    path = tmp_path / "login.md"
    gone = PAGE.replace("- There is no password reset.\n", "")
    path.write_text(gone)
    assert "- (+1) - There is no password reset." in solo.changed_lines(PAGE, gone)
    assert solo.put_back(path, PAGE, [1]) and path.read_text() == PAGE

    path.write_text(gone)
    seen = []
    monkeypatch.setattr(solo, "ask", lambda p: seen.append(p) or json.dumps({"edits": [], "restore": [1]}))
    solo.revise(path, "there is still no password reset, keep that", PAGE)
    assert path.read_text() == PAGE and "BEGIN REMOVED LINES" in seen[0]


def two(me, other_line):
    book = solo.Book()
    login = (book.pages_dir / "login.md").read_text()
    (book.pages_dir / "limits.md").write_text(login.replace(OLD, other_line))
    return book


def test_a_line_that_differs_only_by_its_number_is_not_offered(me, monkeypatch):
    book = two(me, "- Sign-in locks after 9 wrong passwords.")
    monkeypatch.setattr(solo, "ask", lambda p: "{}")
    before = page()
    assert solo.said_elsewhere(book, "login.md", before, before.replace(OLD, NEW)) == []


def test_the_same_fact_in_other_words_is_offered_only_if_the_model_says_so(me, monkeypatch):
    other = "- After 5 wrong passwords the sign-in is locked."
    book = two(me, other)
    before = page()
    fixed = before.replace(OLD, NEW)
    monkeypatch.setattr(solo, "ask", lambda p: json.dumps({"wrong": []}))
    assert solo.said_elsewhere(book, "login.md", before, fixed) == []
    right = "- After 3 wrong passwords the sign-in is locked."
    monkeypatch.setattr(solo, "ask", lambda p: json.dumps({"wrong": [{"number": 1, "new": right}]}))
    assert solo.said_elsewhere(book, "login.md", before, fixed) == [("limits.md", other, right)]


def test_pages_with_the_same_files_can_be_joined_before_writing(monkeypatch):
    features = [{"name": "Sign up", "files": ["auth.py"]}, {"name": "Login limits", "files": ["auth.py"]},
                {"name": "Orders", "files": ["orders.py"]}]
    assert solo.overlapping(features) == [(1, 2)]
    monkeypatch.setattr(solo, "answer", Answers("1+2", "yes"))
    kept = solo.check_list(features, ["auth.py", "orders.py"])
    assert [f["name"] for f in kept] == ["Sign up and Login limits", "Orders"]


def test_a_change_on_main_gets_the_second_look(me, monkeypatch):
    asked = []

    def model(prompt):
        asked.append(prompt)
        return json.dumps({"summary": "", "edits": []})

    commit(me, "auth.py", "LIMIT = 3\n", "lower limit")
    monkeypatch.setattr(solo, "ask", model)
    assert solo.main(["update"]) == 0
    assert len(asked) == 2 and "BEGIN NEW LINES" in asked[1]


def test_a_new_helper_file_joins_the_pages_that_call_it(me, monkeypatch):
    sent = []
    monkeypatch.setattr(solo, "ask", lambda p: sent.append(p) or "{}")
    (me / "helper.py").write_text("def save():\n    return 1\n")
    (me / "unused.py").write_text("x = 1\n")
    (me / "auth.py").write_text("from helper import save\nLIMIT = 5\n")
    commit(me, "helper.py", "def save():\n    return 1\n", "helper")
    for name in ("unused.py", "auth.py"):
        commit(me, name, (me / name).read_text(), name)
    assert solo.main(["update"]) == 0
    assert "**Files:** auth.py, helper.py\n" in page()
    assert "def save" in sent[0]


def test_throwaway_scripts_stay_out_of_the_book(me):
    (me / "data" / "scratch").mkdir(parents=True)
    commit(me, "data/scratch/try.py", "x = 1\n", "scratch")
    assert solo.source_files() == ["auth.py"]
