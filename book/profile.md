# Profile

Status: not reviewed (changed on main, 0a81ad2)

## In client words

“I can see my own account details.”

## How it works

```
request with token -> token valid, user exists, and user is active? -> id, email, name
                                no -> 401
```

- Admins can deactivate an account by email, and reactivate it. They can't deactivate their own.

## Uses

- **Files:** app/api/routes/users.py, app/api/deps.py, app/core/security.py, app/schemas/user.py, app/models/user.py
- **Tables:** users

## Recent changes

- **29 Dec, PR #2:** Deactivated accounts are now blocked. Reason: Only admins can change products, and deactivated accounts are blocked.

## Known problems

- View only. There is no way to edit or delete an account.

## A client might say

These are guesses, not heard on a call.

- “How do I change my name or email?”
- “How do I delete my account?”
- “It says it could not validate my credentials.”
