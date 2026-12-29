# Profile

Status: first book, written from main at 5b24eed, read but not run

## In client words

“I can see my own account details.”

## How it works

```
request with token -> token valid and user exists? -> id, email, name
                                no -> 401
```

## Uses

- **Files:** app/api/routes/users.py, app/api/deps.py, app/core/security.py, app/schemas/user.py, app/models/user.py
- **Tables:** users

## Recent changes

- None since the first build (17 Dec, fce2d52).

## Known problems

- View only. There is no way to edit or delete an account.

## A client might say

These are guesses, not heard on a call.

- “How do I change my name or email?”
- “How do I delete my account?”
- “It says it could not validate my credentials.”
