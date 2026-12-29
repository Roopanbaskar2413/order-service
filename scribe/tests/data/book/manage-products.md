# Manage products

Status: first book, written from main at 5b24eed, read but not run

## In client words

“A signed-in person can add, change and remove products.”

## How it works

```
signed in? -> no: 401
add / change  -> save -> clear the saved list
remove        -> in any order? -> yes: 409, kept
                               -> no: deleted, list cleared
```

- A change must send name, price and stock. A description left out is kept.
- Price and stock can’t be below zero.

## Uses

- **Files:** app/api/routes/products.py, app/api/deps.py, app/core/cache.py, app/schemas/product.py, app/models/product.py, app/models/order.py
- **Tables:** products, order_items (blocks removal), users (sign-in check)

## Recent changes

- **29 Dec, 5b24eed:** a change without a description now keeps the old one. Commit note: "Keep description when an update leaves it out".
- **29 Dec, 20ee89a:** removing an ordered product now returns 409 with a clear message.
- **29 Dec, 7ef4c67:** if Redis can’t clear the list, the save still succeeds.

## Known problems

- Any signed-in user can change or remove any product. There is no admin role.
- A change sends the stock too. An edit made from an old screen can undo recent sales.
- A product that has been ordered can’t be removed, or hidden.

## A client might say

These are guesses, not heard on a call.

- “I can’t delete this product.”
- “Someone changed our prices.”
- “The stock went back up after I edited the item.”
- “Who is allowed to edit products?”
