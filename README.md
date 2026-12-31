# Order Service

A small but production-style backend for an e-commerce shop: users, products and orders.

**Stack:** FastAPI, PostgreSQL, SQLAlchemy 2.0, Alembic, Redis, JWT auth, Docker Compose, pytest, GitHub Actions.

## What it does

- Users register and log in with email + password, and get back a JWT access token.
- Anyone can browse products; only admins can create, update or delete them.
- Admins can deactivate an account and reactivate it later. A deactivated account is refused on
  every request that needs a login, including with a token it already had.
- The product list is cached in Redis for 60 seconds, and the cache is cleared whenever a product changes.
- Logged-in users can place orders for one or more products. Stock is checked and reduced inside
  one database transaction, so two people can't both buy the last item in stock.
- Repeated failed logins for the same email are rate-limited: 5 failures in 60 seconds returns
  429 until the window expires.

## Run it locally

You need Docker (this project was built against Colima, but Docker Desktop works the same way).

```bash
cp .env.example .env        # then set a real POSTGRES_PASSWORD and JWT_SECRET
docker compose up --build
```

The API starts on http://localhost:8000. On startup it applies database migrations automatically.

- Health check: http://localhost:8000/health
- API docs: http://localhost:8000/docs

## Make a user an admin

New accounts are not admins. To let one manage products:

```bash
docker compose exec db psql -U orders -d orders -c "UPDATE users SET is_admin = true WHERE email = 'you@example.com';"
```

## Run the tests

Tests run against a real, throwaway Postgres database (created and dropped automatically) and a
fake in-memory Redis (`fakeredis`), so they don't touch your real data.

```bash
docker compose exec api pytest -v
```

Or locally, without Docker, as long as `POSTGRES_HOST`/`POSTGRES_PORT` point at a reachable
Postgres server:

```bash
pip install -r requirements.txt
pytest -v
```

GitHub Actions runs the same test suite against fresh Postgres and Redis service containers on
every push and pull request (see `.github/workflows/ci.yml`).

## Project layout

```
app/
  main.py            # creates the FastAPI app and plugs in the routes
  core/config.py     # settings read from environment variables
  core/security.py   # password hashing and JWT access tokens
  core/cache.py       # Redis client dependency
  db/base.py         # SQLAlchemy Base class for all models
  db/session.py      # database engine, connection pool, session per request
  models/            # tables: users, products, orders, order_items
  schemas/           # Pydantic request/response models
  api/deps.py        # get_current_user dependency (reads the JWT bearer token)
  api/routes/        # HTTP endpoints: auth, users, products, orders, health
alembic/             # database migrations (version-controlled schema changes)
tests/               # pytest suite (httpx TestClient, fakeredis, a real test database)
.github/workflows/   # CI: runs pytest against Postgres + Redis service containers
Dockerfile           # how the API image is built
docker-compose.yml   # runs the API, Postgres and Redis together
```

## Database schema

- **users**: email (unique), full name, hashed password, active flag
- **products**: name, description, price, stock
- **orders**: belongs to a user, status (pending, paid, shipped, cancelled), total amount
- **order_items**: one line of an order, with quantity and the unit price at the time of ordering

## Endpoints

| Method | Path            | Auth required | Description                                    |
|--------|-----------------|---------------|-------------------------------------------------|
| GET    | `/health`       | no            | API + database health check                     |
| POST   | `/auth/register`| no            | Create a user account                            |
| POST   | `/auth/login`   | no            | Log in, get back a JWT access token              |
| GET    | `/users/me`     | yes           | The current user's profile                       |
| POST   | `/users/deactivate` | admin      | Switch an account off, by email                  |
| POST   | `/users/reactivate` | admin      | Switch an account back on, by email              |
| GET    | `/products`     | no            | Paged product list (`limit`, `offset`), cached   |
| GET    | `/products/{id}`| no            | A single product                                 |
| POST   | `/products`     | admin          | Create a product                                 |
| PUT    | `/products/{id}`| admin          | Replace a product                                |
| DELETE | `/products/{id}`| admin          | Delete a product                                 |
| POST   | `/orders`       | yes           | Place an order for one or more products          |
| GET    | `/orders`       | yes           | List the current user's own orders               |

## Useful commands

```bash
docker compose exec api alembic revision --autogenerate -m "describe change"  # new migration
docker compose exec api alembic upgrade head                                  # apply migrations
docker compose exec db psql -U orders -d orders                               # open the database
docker compose exec redis redis-cli                                           # open the Redis CLI
docker compose exec api pytest -v                                             # run the tests
docker compose down        # stop (data is kept in the pgdata volume)
docker compose down -v     # stop and delete the data
```
