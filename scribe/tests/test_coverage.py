"""No change is missed silently: whatever no book line quotes is put in front of a person."""

import json
import subprocess

import pytest

from scribe import __main__ as cli
from scribe import coverage, github, solo, team, tocheck
from scribe.core import proven, run
from scribe.pages import Page
from scribe.tests.test_scribe import (  # noqa: F401 - `repo` is a fixture
    AUTH, DIFF, NEW_LIMIT, book, broken_model, change, fake_model, git, lower_the_limit,
    pr_event, repo,
)
from scribe.tests.test_solo import Answers, commit, me  # noqa: F401 - `me` is a fixture

ROUTES = """diff --git a/app/users.py b/app/users.py
--- a/app/users.py
+++ b/app/users.py
@@ -10,0 +11,12 @@ def read_me():
+@router.post("/deactivate")
+def deactivate_user(email: str):
+    if email == me.email:
+        raise HTTPException(409, "not your own")
+    user.is_active = False
+
+
+@router.post("/reactivate")
+def reactivate_user(email: str):
+    user.is_active = True
+
+
"""


def nothing(prompt):
    return json.dumps({"summary": "", "edits": [], "additions": [], "fixes": [], "inserts": []})


def codes(gaps):
    return [g.code for g in gaps]


def test_each_new_route_is_listed_when_nothing_quotes_it():
    gaps = coverage.uncovered({"app/users.py": ROUTES}, [])
    assert codes(gaps) == ['@router.post("/deactivate")', '@router.post("/reactivate")']
    assert gaps[0].line == 11 and "app/users.py` line 11" in gaps[0].text()


def test_quoting_one_route_leaves_the_other_listed():
    quotes = [(("app/users.py",), '+@router.post("/deactivate")')]
    assert codes(coverage.uncovered({"app/users.py": ROUTES}, quotes)) == ['@router.post("/reactivate")']


def test_a_quote_that_fits_two_places_counts_for_neither():
    quotes = [(("app/users.py",), "def reactivate_user"), (("app/users.py",), "user.is_active")]
    assert codes(coverage.uncovered({"app/users.py": ROUTES}, quotes)) == ['@router.post("/deactivate")']


def test_every_new_refusal_is_its_own_item():
    diff = """@@ -1,0 +2,6 @@
+    if not user.active:
+        raise HTTPException(
+            403, "switched off")
+    if order.total > 100:
+        raise HTTPException(409, "over the limit")
+    return order
"""
    gaps = coverage.uncovered({"app/x.py": diff}, [(("app/x.py",), '403, "switched off")')])
    assert codes(gaps) == ['raise HTTPException(409, "over the limit")']


def test_imports_comments_and_brackets_are_not_items():
    diff = """@@ -1,2 +1,6 @@
-from a import b
+from a import (
+    b,
+    c,
+)
+# a note
+
"""
    assert coverage.uncovered({"app/x.py": diff}, []) == []


def test_removed_code_and_other_files_are_listed():
    diffs = {"app/x.py": "@@ -5,2 +4,0 @@\n-if order.paid:\n-    refund(order)\n",
             "config.yml": "@@ -1 +1 @@\n-limit: 5\n+limit: 3\n",
             "logo.bin": "Binary files a/logo.bin and b/logo.bin differ\n"}
    gaps = coverage.uncovered(diffs, [])
    assert [(g.file, g.line, g.code) for g in gaps] == [
        ("app/x.py", 5, "removed: if order.paid:"), ("config.yml", 0, ""), ("logo.bin", 0, "")]


def test_a_big_change_is_one_item_per_file():
    diff = "".join(f"@@ -0,0 +{n},1 @@\n+def f{n}():\n" for n in range(1, 40, 2))
    [gap] = coverage.uncovered({"app/x.py": diff}, [])
    assert gap.line == 0 and "20 changed places" in gap.why


def test_a_quote_copied_with_its_sign_still_proves_the_line():
    assert proven('+@router.post("/deactivate")', ROUTES) and proven("+    user.is_active = True", ROUTES)


def test_a_very_big_change_keeps_every_file_but_one_item_each():
    diff = "".join(f"@@ -0,0 +{n},1 @@\n+def f{n}():\n" for n in range(1, 20, 2))
    gaps = coverage.uncovered({f"app/{n}.py": diff for n in range(6)}, [])
    assert [g.file for g in gaps] == [f"app/{n}.py" for n in range(6)]
    assert all("10 changed places" in g.why for g in gaps)


def test_a_silent_model_cannot_hide_a_change():
    result = run(book(), change(), nothing, reviewed=False)
    assert codes(result.gaps) == ["LIMIT = 3"]


def test_a_written_line_takes_its_change_off_the_list():
    result = run(book(), change(), fake_model, reviewed=True)
    assert result.gaps == []


def test_a_history_line_alone_does_not_count():
    def history_only(prompt):
        return json.dumps({"summary": "the limit moved", "evidence": "LIMIT = 3", "edits": []})

    result = run(book(), change(), history_only, reviewed=True)
    assert codes(result.gaps) == ["LIMIT = 3"]


def test_a_refused_line_is_handed_to_the_person():
    def unproven(prompt):
        if "BEGIN PAGE" not in prompt:
            return nothing(prompt)
        return json.dumps({"additions": [{"section": "Known problems", "line": "Refunds take a week.",
                                          "evidence": "something not in the change"}]})

    result = run(book(), change(), unproven, reviewed=True)
    assert result.suggestions == [("book/sign-up-and-login.md", "Refunds take a week.")]


def test_secrets_files_are_never_sent_and_are_listed():
    seen = []
    altered = change()
    altered.diffs = {**altered.diffs, ".env": "+PASSWORD=hunter2\n"}
    result = run(book(), altered, lambda p: seen.append(p) or fake_model(p), reviewed=True)
    assert [(g.file, g.why) for g in result.gaps] == [(".env", coverage.NEVER_SENT)]
    assert not any("hunter2" in p for p in seen)


def test_tests_and_docs_are_named_not_listed():
    altered = change()
    altered.diffs = {"web/__tests__/a.js": "+x()\n", "docs/a.md": "+x\n"}
    result = run(book(), altered, broken_model, reviewed=True)
    assert result.gaps == [] and "web/__tests__/a.js" in " ".join(result.report)


def test_test_files_translations_and_version_bumps_are_named_not_listed():
    altered = change()
    altered.diffs = {
        "web/a.test.ts": "+x()\n", "web/locales/fr.json": '+"a": "b"\n',
        "package.json": '@@ -1 +1 @@\n-  "axios": "^1.2.0",\n+  "axios": "^1.3.1",\n',
    }
    result = run(book(), altered, broken_model, reviewed=True)
    assert result.gaps == []
    assert all(name in " ".join(result.report) for name in altered.diffs)


def test_a_new_dependency_or_a_changed_setting_is_still_listed():
    added = '@@ -1,0 +2 @@\n+  "leftpad": "^1.0.0",\n'
    setting = "@@ -1 +1 @@\n-limit: 5\n+limit: 3\n"
    gaps = coverage.uncovered({"package.json": added, "config.yml": setting}, [])
    assert [g.file for g in gaps] == ["config.yml", "package.json"]
    assert not coverage.only_versions("package.json", added) and not coverage.only_versions("config.yml", setting)


def test_a_migration_is_one_item():
    diff = "@@ -0,0 +1,4 @@\n+def upgrade():\n+    add()\n+def downgrade():\n+    drop()\n"
    [gap] = coverage.uncovered({"app/alembic/versions/1_x.py": diff}, [])
    assert gap.code == "database migration"


def test_keys_are_hidden_in_the_list():
    altered = change(diff='@@ -0,0 +1 @@\n+password = "hunter2222"\n')
    result = run(book(), altered, nothing, reviewed=True)
    assert "hunter2222" not in result.gaps[0].text()


def test_ticks_survive_a_rerun_and_covered_items_leave(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tocheck.save("PR #3", "1 Jan", ["`a.py` line 3: `x` (why)", "`b.py`: `y` (why)"])
    assert tocheck.tick("1", "PR #3") == 1
    tocheck.save("PR #3", "2 Jan", ["`a.py` line 9: `x` (why)"])
    [item] = tocheck.of("PR #3")
    assert item["done"] and "line 9" in item["body"]
    tocheck.save("PR #3", "2 Jan", [])
    assert not (tmp_path / tocheck.path("PR #3")).exists()


def test_each_run_has_its_own_file_and_does_not_repeat_another(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tocheck.save("PR #3", "1 Jan", ["`a.py`: `x` (why)"])
    tocheck.save("abc1234", "2 Jan", ["`a.py`: `x` (why)", "`b.py`: `y` (why)"])
    assert [i["body"] for i in tocheck.of("abc1234")] == ["`b.py`: `y` (why)"]
    assert tocheck.path("PR #3") == "book/to-check/pr-3.md"


def test_several_commits_of_one_file_end_to_end():
    one = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -0,0 +1 @@\n+def a():\n"
    two = one.replace("def a", "def b")
    assert codes(coverage.uncovered({"x.py": one + two}, [])) == ["def a():", "def b():"]


def test_code_cannot_fake_a_hidden_marker():
    [gap] = coverage.uncovered({"a.html": "@@ -0,0 +1 @@\n+<!-- checked abc -->\n"}, [])
    assert "<!--" not in gap.text()


def test_pull_request_lists_the_gap_and_done_ticks_it(repo, monkeypatch):
    work, fake = repo
    git(work, "checkout", "-qb", "feature")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "feature")
    monkeypatch.setattr(cli, "ask", nothing)
    cli.pull_request(pr_event(work))
    cli.pull_request(pr_event(work))
    listed = (work / "book/to-check/pr-3.md").read_text()
    assert listed.count("- [ ]") == 1 and "PR #3: `app/api/routes/auth.py`" in listed
    assert "**Not in the book: 1 to check.**" in fake.comments[0]["body"]
    assert not any("to-check" in p.path for p in cli.load_pages())

    def api(method, path, body=None):
        if path.endswith("permission"):
            return {"permission": "write"}
        if path == "pulls/3":
            return {"state": "open", "base": {"ref": "main"},
                    "head": {"ref": "feature", "repo": {"full_name": "me/x"}}}
        return fake(method, path, body)

    monkeypatch.setenv("GITHUB_REPOSITORY", "me/x")
    monkeypatch.setattr(github, "api", api)
    team.command({"issue": {"number": 3, "pull_request": {}},
                  "comment": {"body": "/scribe done 1", "user": {"login": "dev", "id": 1}}},
                 cli.git, cli.load_pages, cli.commit_and_push)
    assert "- [x]" in git(work, "show", "origin/feature:book/to-check/pr-3.md")
    assert "Not in the book" not in fake.comments[0]["body"]


def test_direct_push_to_main_writes_the_list(repo, monkeypatch, capsys):
    work, _ = repo
    before = git(work, "rev-parse", "HEAD")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "main")
    monkeypatch.setattr(cli, "ask", nothing)
    cli.push_to_main({"before": before, "after": git(work, "rev-parse", "HEAD")})
    short = git(work, "log", "-1", "--skip=1", "--format=%h", "--abbrev=7", "origin/main")
    assert "LIMIT = 3" in git(work, "show", f"origin/main:book/to-check/{short}.md")
    assert "::warning file=app/api/routes/auth.py,line=" in capsys.readouterr().out


def test_protected_main_keeps_the_work_on_a_branch(repo, monkeypatch, tmp_path, capsys):
    work, _ = repo
    before = git(work, "rev-parse", "HEAD")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "main")
    hook = tmp_path / "origin.git" / "hooks" / "pre-receive"
    hook.write_text('#!/bin/sh\nwhile read a b ref; do [ "$ref" != refs/heads/main ] || exit 1; done\n')
    hook.chmod(0o755)
    after = git(work, "rev-parse", "HEAD")
    with pytest.raises(SystemExit, match="could not push to main"):
        cli.push_to_main({"before": before, "after": after})
    spare = git(work, "ls-remote", "origin", "refs/heads/scribe/*")
    assert "refs/heads/scribe/book-" in spare


def test_solo_keeps_the_list_until_you_have_read_it(me, monkeypatch, capsys):
    book = solo.Book()
    book.state["gaps"] = []  # the first book's own items are not what is tested here
    book.save()
    commit(me, "auth.py", "LIMIT = 5\n\ndef refund():\n    return 1\n", "refunds")
    monkeypatch.setattr(solo, "ask", nothing)
    assert solo.main(["update"]) == 0
    assert "1 change(s) are not in the book" in capsys.readouterr().out
    assert solo.main(["status"]) == 0
    assert "def refund():" in capsys.readouterr().out
    monkeypatch.setattr(solo, "answer", Answers(""))
    assert solo.main(["review"]) == 0
    assert len(solo.Book().state["gaps"]) == 1
    monkeypatch.setattr(solo, "answer", Answers("yes", "yes"))  # the page, then the item
    assert solo.main(["review"]) == 0
    assert solo.Book().state["gaps"] == []


def test_the_first_book_leaves_scribes_own_copy_out(me):
    (me / "scribe").mkdir()
    for name in ("run.py", "tocheck.py"):
        commit(me, f"scribe/{name}", "x = 1\n", name)
    assert solo.source_files() == ["auth.py"]


def test_a_correction_can_add_the_missing_line(monkeypatch, tmp_path):
    pages = book()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "book").mkdir()
    target = pages[0]
    monkeypatch.setattr(team, "ask", lambda p: json.dumps({"additions": [
        {"page": target.path, "section": "Known problems", "line": "Accounts can be switched off."}]}))
    assert team.fix(pages, "accounts can be switched off") == [target.path]
    assert "- Accounts can be switched off." in (tmp_path / target.path).read_text()
