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
- A first book has at most 25 pages, so a large codebase will have files in no page. The
  list's first item says how many. Changes to them are listed, not written up.
- Very long files are read only in part. The page says which.
- Tests, built files, docs, translations and pure version bumps are named in the report only.
- Only Gemini runs inside GitHub Actions. Ollama works when you run Scribe on a laptop.
- If your main branch is protected, pages for a direct push go to a `scribe/book-...` branch
  and the run is marked failed, with a link to merge it.
- It was built and tested on a small Python project. Try it on one repository first.
