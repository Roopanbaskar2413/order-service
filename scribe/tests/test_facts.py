"""Error names come from the code, and claims the code doesn't show are marked."""

import json

from scribe import coverage, facts, solo
from scribe.core import run
from scribe.pages import Page
from scribe.tests.test_scribe import AUTH, change
from scribe.tests.test_solo import commit, me  # noqa: F401 - `me` is a fixture

CODE = '''from fastapi import HTTPException, status

denied = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Please sign in")


class QueryTimeout(Exception):
    pass


def run_query(sql):
    if not isinstance(sql, str):
        raise TypeError(f"SQL must be a string, got {type(sql).__name__}")
    if not sql.startswith("SELECT"):
        raise ValueError("Only SELECT queries are allowed")
    try:
        return go(sql)
    except OSError as error:
        if late():
            raise QueryTimeout("query took too long") from None
        raise error


def who(token):
    if token is None:
        raise denied
    elif token.old:
        raise HTTPException(409, detail="Signed in elsewhere")
    raise NotImplementedError
'''


def test_every_raise_is_read_with_its_own_name_and_condition():
    found = [(r.function, r.error, r.message, r.when) for r in facts.refusals("db.py", CODE)]
    assert found == [
        ("run_query", "TypeError", "SQL must be a string, got {type(sql).__name__}", "not isinstance(sql, str)"),
        ("run_query", "ValueError", "Only SELECT queries are allowed", "not sql.startswith('SELECT')"),
        ("run_query", "QueryTimeout", "query took too long", "late()"),
        ("who", "HTTPException 401", "Please sign in", "token is None"),
        ("who", "HTTPException 409", "Signed in elsewhere", "token.old"),
    ]


def test_javascript_throws_and_statuses_are_read():
    code = "if (t.taken) {\n  throw new Conflict('Table taken');\n}\nif (!u) res.status(404).json({ error: 'No user' });\n"
    assert [(r.error, r.message, r.when) for r in facts.refusals("a.ts", code)] == [
        ("Conflict", "Table taken", "t.taken"), ("status 404", "No user", "!u")]


def test_names_and_numbers_the_code_lacks_are_caught():
    assert facts.invented("It raises ValidationError after 20 rows", "raise ValueError\nLIMIT = 20") == ["ValidationError"]
    assert facts.invented("Waits 30 seconds", "TIMEOUT = 5") == ["30"]
    assert facts.invented("Gives 409 for 1 item", "status.HTTP_409_CONFLICT") == []
    assert facts.invented("Adds 300 orders", "for i in range(1, 301):") == []


def write(me, monkeypatch, answer, verdicts):
    commit(me, "db.py", CODE, "code")
    monkeypatch.setenv("SCRIBE_CHECK", "1")

    def model(prompt):
        if prompt.startswith("Check claims"):
            listed = prompt.split("BEGIN CLAIMS\n")[1].split("\nEND CLAIMS")[0].split("\n")
            return json.dumps({"claims": [
                {"n": n, "ok": True, "quotes": q if isinstance(q, list) else [q]} for n, claim in (line.split(". ", 1) for line in listed)
                for word, q in verdicts.items() if word in claim]})
        return json.dumps(answer)

    monkeypatch.setattr(solo, "ask", model)
    return solo.write_page({"name": "Queries", "files": ["db.py"]}, "abc1234", ["db.py"])


def test_the_model_cannot_name_the_wrong_error(me, monkeypatch):
    text = write(me, monkeypatch, {"refusals": [
        {"id": 1, "when": "The query is not text, giving ValueError"},
        {"id": 2, "when": "The query is not a read"},
    ]}, {"not a read": 'if not sql.startswith("SELECT"):'})
    assert '- When `not isinstance(sql, str)`: `TypeError` "SQL must be a string' in text
    assert '- The query is not a read: `ValueError` "Only SELECT queries are allowed" (run_query, db.py)' in text
    assert text.count("(run_query, db.py)") == 3 and "(who, db.py)" in text  # none left out


def test_claims_the_code_does_not_show_are_marked(me, monkeypatch):
    answer = {
        "how": ["Runs the query.", "Retries 7 times.", "Sends an email."],
        "refusals": [{"id": 1, "when": "The disk is full"}],
        "other_failures": [{"when": "The network drops, raising ConnectionError", "evidence": "return go(sql)"}],
        "problems": ["Only reads."],
    }
    text = write(me, monkeypatch, answer, {
        "Runs the query": "return go(sql)", "Retries": "return go(sql)", "Sends": "send_mail(user)",
        "network": "return go(sql)", "Only reads": 'if not sql.startswith("SELECT"):'})
    assert "- Runs the query.\n" in text
    assert f"- Retries 7 times. {facts.UNCONFIRMED}" in text  # quoted real code, but no 7 anywhere
    assert f"- Sends an email. {facts.UNCONFIRMED}" in text  # quoted a line that isn't there
    assert "The disk is full" not in text and "When `not isinstance(sql, str)`" in text
    assert f"ConnectionError {facts.UNCONFIRMED}" in text
    assert "- Only reads.\n" in text
    assert "could not be confirmed" in solo.unconfirmed({"queries.md": text})[0]


def test_a_claim_may_rest_on_several_lines_but_each_must_be_real(me, monkeypatch):
    real = ['if not sql.startswith("SELECT"):', "return go(sql)"]
    text = write(me, monkeypatch, {"how": ["Refuses writes, then runs.", "Logs it, then runs."]},
                 {"Refuses": real + [")"], "Logs": ["return go(sql)", "log.info(sql)"]})
    assert "- Refuses writes, then runs.\n" in text
    assert f"- Logs it, then runs. {facts.UNCONFIRMED}" in text


def test_a_check_that_fails_is_said_on_the_page(me, monkeypatch):
    commit(me, "db.py", CODE, "code")
    monkeypatch.setenv("SCRIBE_CHECK", "1")
    monkeypatch.setattr(solo, "ask", lambda p: json.dumps({"how": ["Runs."]}))
    text = solo.write_page({"name": "Queries", "files": ["db.py"]}, "abc1234", ["db.py"])
    assert "not checked against the code" in Page("q", text).status


def test_an_update_may_not_state_a_name_or_number_the_change_lacks():
    page = Page("book/a.md", f"# A\n\nStatus: ok\n\n## How it works\n\n- Locks after 5 tries.\n\n"
                f"## Uses\n\n- **Files:** {AUTH}\n\n## Recent changes\n\n- none\n")

    def model(prompt):
        if "BEGIN PAGE" not in prompt:
            return json.dumps({})
        return json.dumps({"summary": "locks after 9 tries", "evidence": "LIMIT = 3",
                           "edits": [{"line": 7, "new": "- Locks after 4 tries.", "evidence": "LIMIT = 3"}]})

    result = run([page], change(), model, reviewed=True)
    assert "Locks after 5 tries." in result.changed_pages[0].text if result.changed_pages else True
    assert ("book/a.md", "- Locks after 4 tries.") in result.suggestions
    assert not any("9 tries" in p.text for p in [page])


def test_a_failure_the_change_removed_is_listed_if_the_page_keeps_it():
    text = ('# A\n\nStatus: ok\n\n## How it works\n\n- Too long: `ValueError` "Only SELECT queries are allowed" '
            f'(run_query, {AUTH})\n\n## Uses\n\n- **Files:** {AUTH}\n')
    diff = '@@ -1 +0,0 @@\n-        raise ValueError("Only SELECT queries are allowed")\n'
    result = run([Page("book/a.md", text)], change(diff=diff), lambda p: "{}", reviewed=True)
    assert any(g.file == "book/a.md" and "takes it out of" in g.why for g in result.gaps)


def test_an_import_from_somewhere_else_is_listed():
    moved = "@@ -1 +1 @@\n-from app.rules import check\n+from app.loose import check\n"
    added = "@@ -1 +1 @@\n-from app.rules import check\n+from app.rules import check, other\n"
    assert coverage.uncovered({"a.py": moved}, [])
    assert coverage.uncovered({"a.py": added}, []) == []


def test_a_file_with_newer_python_syntax_still_has_its_failures_read():
    newer = 'def f(x):\n    try:\n        go()\n    except KeyError, ValueError:\n        raise Oops("bad input")\n'
    assert [(r.function, r.error, r.message) for r in facts.refusals("a.py", newer)] == [("f", "Oops", "bad input")]
    broken = 'if late:\n    raise Timeout("slow")\n    def (:\n'
    assert [(r.error, r.message, r.when) for r in facts.refusals("a.py", broken)] == [("Timeout", "slow", "late")]
