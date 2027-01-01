# Scribe, solo mode

For one engineer on their own Mac or Linux machine. Nothing is added to the repository
or pushed. At work, ask your manager first: with Gemini, code goes to an outside AI service
(Google's Gemini API). On a free key, Google may use and read what is sent.

## Set up (once)

From a folder that holds `scribe/`:

```bash
python3 -m scribe install
scribe key            # paste your Gemini key
scribe key ollama     # or stay on your machine; asks which model and remembers it
```

## In each clone

```bash
scribe start          # first time: writes the book. New clone: just adds the hooks
```

## Day to day

```
you git push   -> Scribe reads your changes -> you say yes, or type what is wrong
you git pull   -> Scribe reads teammates' changes into your book
```

```bash
scribe status         # pages not reviewed, last commit read
scribe review         # go through the waiting edits
scribe update         # read everything since the last commit, by hand
scribe rewrite [page] # write pages again (after you update Scribe itself)
scribe merge a b      # make one page out of two that overlap
```

- A change no page took in is listed by `scribe update`, `status` and `review` until you
  say you have read it.
- Scribe never blocks git. A page the model can't do is left alone and caught up later.
- In review: `yes`, Enter (later), `-12` (undo line 12: a changed line gets its old text back),
  `+1` (put removed line 1 back), `e` (edit), or type what is wrong.
- An edit is applied only if the model can point to a changed line of code that shows it,
  and a line is removed only if code was removed (known problems aside). Changes to comments
  alone are not sent at all. This cuts made-up edits down; it does not stop them all, so read
  what you approve.
- Each update takes one more model call, a second look for lines left out of date.
- A push from an editor button has no terminal: the edit waits as "not reviewed".
- At a push it waits 90 seconds for your answer, then leaves it for `scribe review`.
- The book is in `~/.scribe/books/`, so a new clone of the same repo finds it.

## Limits

- One book per repo: changes from a branch you pushed but never merged stay in it.
- A brand new feature gets no page of its own yet; Scribe names the files no page lists.
- A large project gets up to 150 pages (`SCRIBE_MAX_PAGES`), one AI call each. If the model
  stops part way, `scribe start` writes the rest later.
