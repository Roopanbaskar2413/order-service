# Scribe

Keeps the pages in `book/` (one per feature) in step with the code.

```
pull request -> read diff + note + linked bug -> pages that list those files
             -> change only the wrong lines -> commit to the PR -> you review both

lands on main without that -> pages updated and marked "not reviewed"
```

- A note that contradicts the code gets a comment. It never blocks a merge.
- A change too big to show line by line marks the page "not checked".
- A reason is quoted from the author's own words, or their commit note is quoted as it is.
- An edit is applied only when the model can point to a changed line that shows it. This cuts
  made-up edits down; it does not stop them all, so read what you approve.
- A branch older than Scribe needs `main` merged into it first.
- "not reviewed" and "not checked" stay until you edit the `Status:` line yourself.
- A page you edit by hand in a pull request is left alone.

## On the pull request

Scribe posts one comment with each changed place, old in red and new in green. Reply:

```
/scribe keep 2                 put back the old line of change 2 (no AI call)
/scribe fix <what is wrong>    rewrite it, on every page that says it (1 AI call)
/scribe ask <question>         answer from the book (1 AI call)
```

Only people with write access can give commands. Forks can't.

One run costs one AI call per affected page, plus one that checks them all again.

## Add it to another repository

1. Copy `scribe/template.yml` to `.github/workflows/scribe.yml`. If your main branch has
   another name, change `branches: [main]`.
2. Add the secret `GEMINI_API_KEY` (Settings, Secrets and variables, Actions).
3. Actions, Scribe, Run workflow. It writes the first book on the branch `scribe/first-book`
   (one AI call to list the features, one per page). Open a pull request from it and read it.

To use another Gemini model, add a variable `SCRIBE_GEMINI_MODEL`.

With a free Gemini key, Google may use and read what is sent. Use a paid key for private code.

## Backup model on your own machine

GitHub's runners can't reach Ollama on your laptop, so the backup works when you run Scribe yourself:

```bash
SCRIBE_MODELS=ollama OLLAMA_URL=http://localhost:11434 python -m scribe local main
```

It edits `book/` and commits nothing.

## Not built yet

The Slack or mail ping when a change skips Scribe, and the lead nudge.

## What is sent to the model

The diff, the PR note, the linked bug and the page. Things that look like keys are hidden,
but no filter catches everything.

## Solo mode

To run it on your own laptop, with no change to the repo, see [SOLO.md](SOLO.md).
