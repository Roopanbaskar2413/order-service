# Sign up and login

Status: updated with PR #5

## In client words

“I can create an account with my email and password, then sign in.”

## How it works

```
sign up:  email + name + password -> email free? -> save (password hashed)
                                        no -> 409

sign in:  too many failures? -> 429
          password right?    -> token, good for 15 minutes by default
          wrong              -> 401, failure counted
```

- The email is stored in lowercase. The password must be 8 to 72 characters.
- Limits: 5 failed sign-ins per email, or 20 per network address, each in 60 seconds.

## Uses

- **Files:** app/api/routes/auth.py, app/core/security.py, app/core/config.py, app/core/cache.py, app/schemas/auth.py, app/schemas/user.py, app/models/user.py, app/core/lifetimes.py
- **Tables:** users
- **Also:** Redis, for the failure counts

## Recent changes

- **31 Dec, PR #5:** Sign-ins now last for 15 minutes by default instead of 30. Reason: Shorter sign-ins, so that a stolen token stops working sooner.
- **29 Dec, PR #2:** Added an admin flag to user accounts. Reason: so that one user cannot change or remove the shop's products.
- **17 Dec, dfcff1d:** added the limit per network address and made the counting safe. Reason: so one attacker can’t try many accounts.

## Known problems

- The README mentions only the email limit, not the address limit.
- People sharing one office network can hit the address limit together.
- A successful sign-in clears the email count, not the address count.
- If Redis is down, sign-in fails with an error.
- There is no password reset or sign out.
- A deactivated account can still sign in, but every request after that is refused.

## A client might say

These are guesses, not heard on a call.

- “I can’t log in.”
- “It says too many attempts.”
- “It keeps logging me out.”
- “It says my email is already registered.”
