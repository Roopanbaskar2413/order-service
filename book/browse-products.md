# Browse products

Status: updated with PR #2

## In client words

“Anyone can see the products, their prices and stock, without signing in.”

## How it works

```
list:    saved copy in Redis? -> yes: return it
                              -> no: read database, keep a copy 60 s

one item: read database directly -> not there: 404
```

- The list comes 20 at a time by default, 100 at most, oldest product first.

## Uses

- **Files:** app/api/routes/products.py, app/core/cache.py, app/schemas/product.py, app/models/product.py
- **Tables:** products
- **Also:** Redis, for the saved list

## Recent changes

- **29 Dec, PR #2:** Only administrators can change products, and deactivated accounts are blocked. Reason: so that one user cannot change or remove the shop's products.
- **29 Dec, 20ee89a:** an order now clears the saved list, so stock shows correctly.
- **29 Dec, 7ef4c67:** if Redis can’t clear the list, the save still succeeds.

## Known problems

- If clearing fails, the list can be out of date for up to 60 seconds.
- If Redis is down, the list fails with an error. A single product still loads.
- There is no search or filter.

## A client might say

These are guesses, not heard on a call.

- “The stock number is wrong.”
- “I changed the price but it still shows the old one.”
- “The product page isn’t loading.”
- “Can customers search?”
