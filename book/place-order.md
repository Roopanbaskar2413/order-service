# Place order

Status: reviewed 31 Dec

## In client words

“I can buy one or more products in one order, if there is enough stock.”

## How it works

```
lock the products -> exist? no: 404
                  -> enough stock for the total? no: 409
                  -> reduce stock, save order at today's price
                  -> clear the saved product list
```

- You must be signed in with an active account.
- It is all or nothing: if one item fails, no order is made.
- The lock stops two buyers both getting the last item.

## Uses

- **Files:** app/api/routes/orders.py, app/api/routes/products.py (clearing the list), app/api/deps.py, app/core/cache.py, app/schemas/order.py, app/models/order.py, app/models/product.py
- **Tables:** products, orders, order_items, users (sign-in check)

## Recent changes

- **29 Dec, 7ef4c67:** a Redis fault no longer turns a saved order into an error.
- **29 Dec, 20ee89a:** placing an order clears the saved product list.
- **25 Dec, b6aa26a:** stock is checked against the total when one product is on two lines.

## Known problems

- Orders stay “pending”. There is no payment or cancel.
- Sending the same order twice makes two orders.

## A client might say

These are guesses, not heard on a call.

- “It says insufficient stock but the page shows some.”
- “I got charged twice” or “I see two orders.”
- “How do I cancel?”
- “I got an error. Did my order go through?”
