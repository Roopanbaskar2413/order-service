"""The few GitHub API calls Scribe needs."""

from __future__ import annotations

import json
import os
import re
import urllib.request

BOT = "github-actions[bot]"
COMMENT_MARK = "<!-- scribe -->"


def api(method: str, path: str, body: dict | None = None):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(
        f"{base}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def linked_bugs(note: str) -> str:
    """Text of up to three issues mentioned as #12 in the note."""
    texts = []
    for number in list(dict.fromkeys(re.findall(r"(?<!\w)#(\d+)\b", note)))[:3]:
        try:
            issue = api("GET", f"issues/{number}")
        except OSError:
            continue
        if "pull_request" not in issue:
            texts.append(f"#{number} {issue.get('title', '')}\n{(issue.get('body') or '')[:2000]}")
    return "\n\n".join(texts)


def scribe_comment(pr: int) -> dict | None:
    # Only the Actions bot counts, so nobody can fake "Scribe already checked this".
    for page in range(1, 11):
        comments = api("GET", f"issues/{pr}/comments?per_page=100&page={page}")
        for comment in comments:
            if comment["user"]["login"] == BOT and COMMENT_MARK in comment["body"]:
                return comment
        if len(comments) < 100:
            break
    return None


MAX_COMMENT = 65_000  # GitHub refuses a longer one, which would lose the whole report


def fitted(body: str) -> str:
    if len(body) <= MAX_COMMENT:
        return body
    marks = "".join(re.findall(r"\n<!-- (?:checked|partial) .*?-->", body))
    return (body[: MAX_COMMENT - 1000] + "\n```\n\nCut here, too long for a comment. "
            "See book/to-check/ and the Files tab.\n" + marks[:900])


def upsert_comment(pr: int, body: str) -> None:
    body = fitted(body)
    existing = scribe_comment(pr)
    if existing:
        api("PATCH", f"issues/comments/{existing['id']}", {"body": body})
    else:
        api("POST", f"issues/{pr}/comments", {"body": body})


def left_to_check(sha: str) -> set[str] | None:
    """What Scribe still has to do for a commit that reached main.

    None: everything (no pull request Scribe looked at). An empty set: nothing.
    Otherwise: the pages the model could not do on the pull request.
    """
    try:
        for pr in api("GET", f"commits/{sha}/pulls"):
            if not pr.get("merged_at"):
                continue
            comment = scribe_comment(pr["number"])
            if not comment:
                continue
            head = re.escape(pr["head"]["sha"])
            if f"<!-- checked {pr['head']['sha']} -->" in comment["body"]:
                return set()
            partial = re.search(rf"<!-- partial {head} (\S+) -->", comment["body"])
            if partial:
                return set(partial.group(1).split(","))
    except OSError:
        return None
    return None
