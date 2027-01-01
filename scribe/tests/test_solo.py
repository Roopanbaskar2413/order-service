"""Solo mode, on throwaway repositories with real git hooks and a fake model."""

import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scribe import solo
from scribe.models import ModelError

OLD = "- Sign-in locks after 5 wrong passwords."
NEW = "- Sign-in locks after 3 wrong passwords."


def fake_model(prompt):
    if prompt.startswith("List the features"):
        return json.dumps({"features": [{"name": "Login", "files": ["auth.py", "nope.py"]}]})
    if prompt.startswith("Write one page"):
        return json.dumps({"client_words": "I can sign in.", "how": [OLD[2:]], "tables": ["users"],
                           "refusals": [{"when": "Wrong password: 401", "client_says": "It rejects my password."}],
                           "problems": [], "client_might_say": ["I can't log in."]})
    if "BEGIN CORRECTION" in prompt:
        return json.dumps({"edits": [{"old": NEW, "new": "- Sign-in locks after three tries."}]})
    if "BEGIN PROBLEMS" in prompt:
        return json.dumps({"fixed": []})
    edits = [{"old": OLD, "new": NEW, "evidence": "+LIMIT = 3"}] if OLD in prompt else []
    return json.dumps({"summary": "the limit is now 3", "evidence": "+LIMIT = 3", "edits": edits})


class Answers:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def __call__(self, question, seconds=None):
        self.asked.append(question)
        return self.replies.pop(0) if self.replies else None


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def commit(cwd, name, text, message):
    (cwd / name).write_text(text)
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", message)


def clone(tmp_path, name):
    work = tmp_path / name
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(work))
    git(work, "config", "user.name", name)
    git(work, "config", "user.email", f"{name}@example.com")
    return work


@pytest.fixture
def me(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(tmp_path / "origin.git"))
    work = clone(tmp_path, "me")
    git(work, "checkout", "-qb", "main")
    commit(work, "auth.py", "LIMIT = 5\n", "start")
    commit(work, ".env", "PASSWORD=x\n", "env")
    git(work, "push", "-q", "origin", "main")
    monkeypatch.setenv("SCRIBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SCRIBE_CHECK", "0")  # the claim check has its own tests
    monkeypatch.chdir(work)
    monkeypatch.setattr(solo, "ask", fake_model)
    monkeypatch.setattr(solo, "answer", Answers("yes", "yes"))
    assert solo.main(["start"]) == 0
    return work


def page():
    return (solo.Book().pages_dir / "login.md").read_text()


def pending():
    return list(solo.Book().state["pending"])


def test_start_writes_the_book_outside_the_clone(me):
    assert OLD in page() and "**Files:** auth.py\n" in page() and "nope.py" not in page()
    assert not solo.Book().dir.is_relative_to(me)
    assert git(me, "status", "--porcelain") == ""
    assert all((me / ".git/hooks" / h).exists() for h in solo.HOOKS)


def test_update_then_review_with_a_correction(me, monkeypatch):
    monkeypatch.setattr(solo, "answer", Answers("yes"))
    solo.main(["review"])
    assert pending() == [] and "Status: reviewed" in page()
    commit(me, "auth.py", "LIMIT = 3\n", "lower limit")
    assert solo.main(["update"]) == 0
    assert NEW in page() and "Status: not reviewed" in page()
    seen = Answers("say three, in words", "yes")
    monkeypatch.setattr(solo, "answer", seen)
    solo.main(["review"])
    assert "after three tries" in page() and "Status: reviewed" in page() and pending() == []
    assert NEW in seen.asked[0] and "+[ 11]" in seen.asked[0]


def test_model_failure_changes_nothing_and_catches_up(me, monkeypatch):
    commit(me, "auth.py", "LIMIT = 3\n", "lower limit")

    def broken(prompt):
        raise ModelError("offline")

    monkeypatch.setattr(solo, "ask", broken)
    before = page()
    assert solo.main(["update"]) == 1 and page() == before
    monkeypatch.setattr(solo, "ask", fake_model)
    assert solo.main(["update"]) == 0 and NEW in page()


def test_private_files_are_never_sent(me, monkeypatch):
    sent = []
    monkeypatch.setattr(solo, "ask", lambda p: sent.append(p) or fake_model(p))
    commit(me, ".env", "PASSWORD=topsecretvalue\n", "env again")
    commit(me, "auth.py", "LIMIT = 3\n", "lower limit")
    solo.main(["update"])
    assert sent and not any("topsecretvalue" in p for p in sent)


def test_a_new_clone_finds_the_book_and_keeps_old_hooks(me, tmp_path, monkeypatch):
    other = clone(tmp_path, "task2")
    old = other / ".git/hooks/pre-push"
    old.write_text("#!/bin/sh\necho old >> ran.txt\n")
    old.chmod(0o755)
    monkeypatch.chdir(other)
    monkeypatch.setattr(solo, "ask", lambda p: pytest.fail("no model call needed"))
    assert solo.main(["start"]) == 0
    assert (other / ".git/hooks/pre-push.before-scribe").exists()
    assert solo.main(["start"]) == 0  # twice must not nest the hooks
    assert "ran.txt" not in (other / ".git/hooks/pre-push.before-scribe").name
    assert "echo old" in (other / ".git/hooks/pre-push.before-scribe").read_text()


def test_team_hooks_folder_is_not_touched(me):
    git(me, "config", "core.hooksPath", ".husky")
    solo.add_hooks()
    assert not (me / ".husky").exists()


@pytest.mark.parametrize("how", ["push", "merge", "rebase", "rebase-with-local-work"])
def test_real_git_hooks(me, tmp_path, monkeypatch, how):
    """Real git runs the installed hook, which runs the real code against a fake Ollama."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Ollama(BaseHTTPRequestHandler):
        def do_POST(self):
            prompt = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["prompt"]
            body = json.dumps({"response": fake_model(prompt)}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = dict(os.environ, SCRIBE_MODELS="ollama", no_proxy="127.0.0.1", NO_PROXY="127.0.0.1",
               OLLAMA_URL=f"http://127.0.0.1:{server.server_port}")

    def run(*args):
        # start_new_session: no terminal, like a push from an editor button.
        return subprocess.run(["git", *args], cwd=me, env=env, check=True, capture_output=True,
                              text=True, start_new_session=True)

    try:
        if how == "push":
            commit(me, "auth.py", "LIMIT = 3\n", "lower limit")
            run("push", "origin", "main")
        else:
            mate = clone(tmp_path, "mate")
            commit(mate, "auth.py", "LIMIT = 3\n", "lower limit")
            git(mate, "push", "-q", "origin", "main")
            if how == "rebase-with-local-work":
                commit(me, "other.py", "x = 1\n", "mine")
            run("pull", "--no-rebase" if how == "merge" else "--rebase", "origin", "main")
    finally:
        server.shutdown()
    assert NEW in page(), "the hook did not update the book"
    assert "Status: not reviewed" in page() and pending() == ["login.md"]


def test_pages_list_refusals_and_the_files_they_call(me, monkeypatch):
    (me / "app").mkdir()
    commit(me, "app/cache.py", "def clear(): pass\n", "cache")
    commit(me, "app/shop.py", "VALUE = 1\n", "shop")
    commit(me, "auth.py", "from app.cache import clear\nfrom app import shop\nimport os\n", "calls")
    solo.main(["update"])
    monkeypatch.setattr(solo, "answer", Answers("yes"))
    solo.main(["review"])
    path = solo.Book().pages_dir / "login.md"
    path.write_text(path.read_text().replace("## Recent changes\n\n", "## Recent changes\n\n- Old history line.\n"))

    assert solo.main(["rewrite"]) == 0
    text = page()
    assert "**Files:** app/cache.py, app/shop.py, auth.py\n" in text
    assert "- Wrong password: 401" in text and "- It rejects my password." in text
    assert "- Old history line." in text and "Status: not reviewed" in text
    assert pending() == ["login.md"]


def two_pages(me, monkeypatch):
    """A second page that shares a line and a file with the first."""
    book = solo.Book()
    login = (book.pages_dir / "login.md").read_text()
    (book.pages_dir / "limits.md").write_text(login.replace("# Login", "# Limits"))
    monkeypatch.setattr(solo, "answer", Answers("yes", "yes"))
    solo.main(["review"])


def test_made_up_edits_are_refused_and_fixed_problems_removed(me, monkeypatch, capsys):
    path = solo.Book().pages_dir / "login.md"
    path.write_text(path.read_text().replace("- Not known.", "- A missing description is erased."))
    commit(me, "auth.py", "LIMIT = 3\n", "Keep the description when it is left out")

    def model(prompt):
        number = next((l.split("|")[0] for l in prompt.split("\n") if "description is erased" in l), "0")
        if "BEGIN PROBLEMS" in prompt:
            return json.dumps({"fixed": [{"line": int(number), "evidence": "+LIMIT = 3"}]})
        return json.dumps({"summary": "descriptions are kept", "evidence": "LIMIT = 3",
                           "edits": [{"line": 8, "new": "Sign-in is now optional.", "evidence": "get_current_user"}]})

    monkeypatch.setattr(solo, "ask", model)
    assert solo.main(["update"]) == 0
    text = page()
    assert "optional" not in text and "description is erased" not in text
    assert 'Commit note: "Keep the description when it is left out".' in text
    assert "not applied" in capsys.readouterr().out


def test_one_failing_page_keeps_the_others_and_is_retried(me, monkeypatch):
    two_pages(me, monkeypatch)
    commit(me, "auth.py", "LIMIT = 3\n", "lower limit")

    def flaky(prompt):
        if "# Limits" in prompt:
            raise ModelError("HTTP 429")
        return fake_model(prompt)

    monkeypatch.setattr(solo, "ask", flaky)
    assert solo.main(["update"]) == 1
    assert NEW in page() and pending() == ["login.md"]
    monkeypatch.setattr(solo, "ask", fake_model)
    assert solo.main(["update"]) == 0
    assert NEW in (solo.Book().pages_dir / "limits.md").read_text()
    assert page().count("the limit is now 3") == 1


def test_review_drops_a_line_and_offers_the_other_page(me, monkeypatch, capsys):
    book = solo.Book()
    login = (book.pages_dir / "login.md").read_text()
    (book.pages_dir / "limits.md").write_text(login)
    number = login.split("\n").index(OLD) + 1
    monkeypatch.setattr(solo, "answer", Answers(f"-{number}", "yes", "yes"))
    solo.main(["review"])
    assert OLD not in page() and OLD not in (book.pages_dir / "limits.md").read_text()
    assert "Review done: 1 approved" in capsys.readouterr().out


def test_a_correction_finds_the_line_by_number_when_copied_badly(me, monkeypatch):
    path = solo.Book().pages_dir / "login.md"
    number = path.read_text().split("\n").index(OLD) + 1
    monkeypatch.setattr(solo, "ask", lambda p: json.dumps(
        {"edits": [{"line": str(number), "old": "locks after 5 wrong password", "new": "Locks after a few tries."}]}))
    solo.revise(path, "say a few")
    assert "- Locks after a few tries." in page()


def test_client_lines_drop_developer_talk(me, monkeypatch):
    monkeypatch.setattr(solo, "ask", lambda p: json.dumps({
        "client_words": "x", "how": ["y"], "client_might_say": ["The API returns 401", "I can't get in."]}))
    text = solo.write_page({"name": "Login", "files": ["auth.py"]}, "abc", ["auth.py"])
    assert "I can't get in." in text and "401" not in text


def test_merge_makes_one_page(me, monkeypatch):
    two_pages(me, monkeypatch)
    assert solo.main(["merge", "login", "limits"]) == 0
    assert sorted(p.name for p in solo.Book().pages_dir.glob("*.md")) == ["login.md"]


def test_the_chosen_local_model_is_saved(me, monkeypatch):
    monkeypatch.setattr(solo.models, "ollama_installed", lambda url: ["llama3.2", "qwen"])
    monkeypatch.setattr("builtins.input", lambda q: "2")
    solo.main(["key", "ollama"])
    assert json.loads((solo.home() / "config.json").read_text())["SCRIBE_OLLAMA_MODEL"] == "qwen"
