# Install Scribe in your repository

Scribe keeps one plain-words page per feature in `book/`, in step with your code. It runs
in your own GitHub Actions with your own AI key. There is no Scribe server.

## Before you start

- **Your code goes to Google.** Scribe sends source and diffs to the Gemini API under your
  key. Use a paid key for private code: with a free one, Google may use and read what is sent.
  Files whose names look like secrets are never sent, and things that look like keys are
  hidden, but no filter catches everything.
- **You need** a repository on GitHub with Actions turned on, and admin rights on it.

## Four steps

1. From the folder that holds the download: `unzip scribe-company.zip -d /path/to/your-repo`.
   It adds `scribe/` and `.github/workflows/scribe.yml`. If your main branch is not called
   `main`, change `branches: [main]` in the workflow. Commit and push.
2. On GitHub: Settings, Secrets and variables, Actions, New repository secret.
   Name `GEMINI_API_KEY`, value your key.
3. Actions, Scribe, Run workflow. It writes the first book on the branch `scribe/first-book`.
   If it cannot push, turn on Settings, Actions, General, "Read and write permissions".
   If it says some pages are not written yet, run it again later. It writes only those.
4. Open a pull request from that branch. Read every page before you merge it: nobody has
   checked them yet. Mark each one you have read by editing its `Status:` line.

## Every day

Open pull requests as usual. Scribe commits its page edits to the branch and posts one comment.

- **The page edits** show old and new lines. Read them like code.
- **"Not in the book"** lists what no line covers. Add what is missing with
  `/scribe fix <what is missing>`, then tick it with `/scribe done 1` (or `done all`).
- The same list is kept in `book/to-check/`. A push straight to main adds to it too.

## What it does not do

- A change is taken off the list when a written line quotes it. That does not prove the line
  is right or complete. A person still has to read it.
- A first book has at most 150 pages (variable `SCRIBE_MAX_PAGES`). Files in no page are
  counted on the list, and changes to them are listed, not written up.
- The first book costs one AI call for each 200 files and two for each page: one writes it,
  one checks it against the code. A project of 1,000 files can need about 280 calls. A free
  key allows far fewer in a day. A variable `SCRIBE_CHECK` set to `0` skips the check.
- Error names, status codes and messages under "Refused or fails when" are read from the
  code (Python, JavaScript and TypeScript). The model only puts them in plain words.
- A line the check could not confirm ends "(not confirmed in the code)". The check is the
  same model asked again, so it can be wrong in both directions. Read every page.
- One change asks about at most 12 pages (`SCRIBE_MAX_PAGES_PER_CHANGE`), plus the second
  look. The other pages are named on the list.
- On a large book, `/scribe ask` and `fix` read the 20 closest pages, and say so.
- GitHub may hold your other checks on Scribe's own commit until someone approves them.
- Very long files are read only in part. The page says which.
- Tests, built files, docs, translations and pure version bumps are named in the report only.
- Only Gemini runs inside GitHub Actions. Ollama works when you run Scribe on a laptop.
- If your main branch is protected, pages for a direct push go to a `scribe/book-...` branch
  and the run is marked failed, with a link to merge it.
- The real model has only been run on a small Python project. Try it on one repository first.
