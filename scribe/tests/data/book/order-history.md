# Order history

Status: first book, written from main at 5b24eed, read but not run

## In client words

“I can see my past orders.”

## How it works

```
signed in? -> no: 401
           -> yes: only my orders, newest first, with their items
```

- Each item shows the price paid at the time, not today’s price.

## Uses

- **Files:** app/api/routes/orders.py, app/api/deps.py, app/schemas/order.py, app/models/order.py
- **Tables:** orders, order_items, users (sign-in check)

## Recent changes

- None to this list since the first build (17 Dec, fce2d52).

## Known problems

- There is no view of a single order.
- All orders come at once, with no paging.
- Items show a product number, not its name.
- Status always reads “pending”, because nothing changes it.

## A client might say

These are guesses, not heard on a call.

- “Where is my order?”
- “Why is it still pending?”
- “I can’t tell what I bought.”
- “The history page is slow.”
