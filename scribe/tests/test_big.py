"""A large project: more than one listing, many pages, and a model that runs out."""

import json

from scribe import __main__ as cli
from scribe import solo, team, tocheck
from scribe.core import run
from scribe.models import ModelError
from scribe.pages import Page
from scribe.tests.test_scribe import AUTH, change, git, repo  # noqa: F401 - `repo` is a fixture
from scribe.tests.test_solo import commit, me  # noqa: F401 - `me` is a fixture


def page(name, files, status="reviewed", body=""):
    return Page(f"book/{name}.md", f"# {name}\n\nStatus: {status}\n\n## How it works\n\n- {body or name}\n\n"
                f"## Uses\n\n- **Files:** {files}\n- **Tables:** \n\n## Recent changes\n\n- none\n")


def test_parts_cover_every_file_and_keep_folders_together(monkeypatch):
    monkeypatch.setattr(solo, "GROUP_FILES", 4)
    files = [f"a/{n}.py" for n in range(3)] + [f"b/{n}.py" for n in range(3)] + [f"c/{n}.py" for n in range(9)]
    parts = solo.in_parts(files)
    assert sorted(sum(parts, [])) == sorted(files) and all(len(p) <= 4 for p in parts)
    assert ["a/0.py", "a/1.py", "a/2.py"] in parts


def test_a_feature_found_in_two_parts_is_one_page(monkeypatch):
    monkeypatch.setattr(solo, "GROUP_FILES", 2)
    asked = []

    def model(prompt):
        asked.append(prompt)
        if "part 1 of 2" in prompt:
            return json.dumps({"features": [{"name": "Orders", "files": ["a/x.py"]}]})
        return json.dumps({"features": [{"name": "orders", "files": ["b/x.py", "a/x.py"]},
                                        {"name": "Refunds", "files": ["b/y.py"]}]})

    monkeypatch.setattr(solo, "ask", model)
    found = solo.list_features(["a/x.py", "a/y.py", "b/x.py", "b/y.py"])
    assert found == [{"name": "Orders", "files": ["a/x.py", "b/x.py"]}, {"name": "Refunds", "files": ["b/y.py"]}]
    assert "Orders" in asked[1].split("BEGIN FEATURES FOUND SO FAR")[1]


def test_there_can_be_more_than_25_pages(monkeypatch):
    monkeypatch.setattr(solo, "GROUP_FILES", 30)
    files = [f"{folder}/{n:02}.py" for folder in "abc" for n in range(30)]

    def model(prompt):
        listed = prompt.split("BEGIN FILES\n")[1].split("\nEND FILES")[0].split("\n")
        return json.dumps({"features": [{"name": f, "files": [f]} for f in listed]})

    monkeypatch.setattr(solo, "ask", model)
    assert len(solo.list_features(files)) == 75  # 25 from each part
    monkeypatch.setenv("SCRIBE_MAX_PAGES", "40")
    assert len(solo.list_features(files)) == 40
    assert "limit of 40 pages" in solo.in_no_page([{"files": []}] * 40, files)


def test_writing_stops_asking_once_the_model_keeps_failing(monkeypatch):
    asked = []

    def out_of_quota(feature, commit, known):
        asked.append(feature["name"])
        raise ModelError("HTTP 429")

    monkeypatch.setattr(solo, "write_page", out_of_quota)
    pages, unwritten = solo.write_pages([{"name": "Same", "files": []}] * 6, "abc1234", [])
    assert len(asked) == 3 and len(pages) == len(unwritten) == 6
    assert "same-6.md" in pages and all(Page("p", t).unwritten for t in pages.values())


def test_running_the_first_book_again_writes_what_was_left(repo, monkeypatch):
    work, _ = repo
    monkeypatch.setenv("SCRIBE_CHECK", "0")
    git(work, "rm", "-qr", "book")
    git(work, "commit", "-qm", "no book")
    git(work, "push", "-q", "origin", "main")

    def model(prompt):
        if prompt.startswith("List the features"):
            return json.dumps({"features": [{"name": "Sign in", "files": [AUTH]},
                                            {"name": "Orders", "files": [AUTH]}]})
        if "Feature: Orders" in prompt:
            raise ModelError("HTTP 429")
        return json.dumps({"client_words": "I can sign in.", "how": ["Check the password."]})

    monkeypatch.setattr(solo, "ask", model)
    assert "1 not written yet" in team.first_book(cli.git, cli.commit_and_push)
    git(work, "checkout", "-q", "main")
    asked = []
    monkeypatch.setattr(solo, "ask", lambda p: asked.append(p) or json.dumps(
        {"client_words": "I can order.", "how": ["Place it."]}))
    assert "1 pages written" in team.first_book(cli.git, cli.commit_and_push)
    assert len(asked) == 1  # no second listing, and the written page is not written again
    assert "I can order." in git(work, "show", "origin/scribe/first-book:book/orders.md")
    assert "I can sign in." in git(work, "show", "origin/scribe/first-book:book/sign-in.md")


def test_an_empty_file_gets_no_page(me):
    commit(me, "__init__.py", "", "empty")
    commit(me, "notes.py", "# only a note\n\n", "comment")
    assert solo.source_files() == ["auth.py"]


def test_solo_start_finishes_unwritten_pages(me):
    book = solo.Book()
    path = book.pages_dir / "login.md"
    path.write_text(solo.stub_page({"name": "Login", "files": ["auth.py"]}, "abc1234"))
    assert solo.main(["start"]) == 0
    assert "I can sign in." in path.read_text() and "login.md" in solo.Book().state["pending"]


def test_a_shared_file_asks_about_the_closest_pages_and_names_the_rest(monkeypatch):
    monkeypatch.setenv("SCRIBE_MAX_PAGES_PER_CHANGE", "2")
    pages = [page("wide", f"{AUTH}, app/a.py, app/b.py"), page("login", AUTH), page("also", f"{AUTH}, app/a.py"),
             page("later", AUTH, "not checked (not written yet, from abc1234)")]
    asked = []

    def model(prompt):
        asked.append(prompt)
        return json.dumps({"summary": "", "edits": [], "additions": []})

    result = run(pages, change(), model, reviewed=False)
    assert [p.split("This page is about ONE feature: \"")[1].split('"')[0]
            for p in asked if "BEGIN PAGE" in p] == ["login", "also"]
    assert result.unchecked == ["book/wide.md"]
    [line] = [b for b in tocheck.bodies([], [], result.unchecked)]
    assert "`wide.md`" in line


def test_a_question_to_a_big_book_reads_only_the_closest_pages(monkeypatch):
    pages = [page(f"p{n}", "a.py", body="shows the list") for n in range(60)]
    pages[41] = page("p41", "a.py", body="refunds take a week")
    asked = []
    monkeypatch.setattr(team, "ask", lambda p: asked.append(p) or '{"answer": "A week."}')
    answer = team.answer_question(pages, "how long do refunds take?")
    assert "refunds take a week" in asked[0] and asked[0].count("PAGE book/") == team.MAX_READ
    assert "20 closest of 60 pages" in answer
