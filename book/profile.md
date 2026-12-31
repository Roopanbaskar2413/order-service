# Profile

Status: updated with PR #6

## In client words

“I can see my own account details.”

## How it works

```
request with token -> token valid, user exists, and user is active? -> id, email, name
                                no -> 401
```

- Admins can deactivate an account by email, reactivate it, and see a list of deactivated accounts. They can't deactivate their own.

## Uses

- **Files:** app/api/routes/users.py, app/api/deps.py, app/core/security.py, app/schemas/user.py, app/models/user.py
- **Tables:** users

## Recent changes

- **31 Dec, PR #6:** Admins can now view a list of deactivated accounts. Commit note: "Test, do not merge: Scribe's new to-check list on a real model".
- **31 Dec, 0a81ad2:** admins can deactivate and reactivate accounts.
- **29 Dec, PR #2:** Deactivated accounts are now blocked.

## Known problems

- View only. There is no way to edit or delete an account.

## A client might say

These are guesses, not heard on a call.

- “How do I change my name or email?”
- “How do I delete my account?”
- “It says it could not validate my credentials.”
