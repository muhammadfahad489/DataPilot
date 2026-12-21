# DataPilot

Ask questions about your sales data and company documents in plain English, and get answers that respect who is asking.

> "Revenue by month in 2025" → a chart, the numbers, and the SQL that produced them.
> "Can a customer return an opened item?" → an answer quoted from the returns policy, with sources.

DataPilot runs **without any API key**. A built-in question engine handles common business questions exactly and for free. If you add an OpenAI key, the model takes over the questions the engine can't map, and every call's cost is tracked against a daily budget.

---

## What it does

| | |
|---|---|
| **Data questions → SQL** | Revenue, orders, average order value, review scores, delivery time, late-delivery rate, freight, customers, items sold. Broken down by month, year, weekday, category, product, state, city, seller, payment method, status or customer, with filters such as year, month, state, city, category and "top 5". |
| **Document questions** | Searches policies, playbooks and monthly reports, then answers with numbered citations. |
| **Role-based access** | Four roles (admin, analyst, support, marketing). Each sees only its tables, columns and documents. |
| **Guardrails** | Blocks prompt injection, requests to change data, and requests for secrets. Hides emails, phone numbers, card and ID numbers from roles that may not see them. |
| **Cost and usage tracking** | Every question is logged with route, engine, latency, tokens and cost. Admins get a usage dashboard. |
| **Evaluation** | 44 questions with known answers, checked in CI. The build fails if accuracy drops. |

## How it works

![DataPilot architecture](docs/architecture.svg)

**Security doesn't depend on the AI behaving.** All SQL, whether from the built-in engine or the model, goes through two independent layers:

1. **Text check.** Exactly one `SELECT`/`WITH` statement; no writes, `PRAGMA`, `ATTACH` or extension loading.
2. **Database-level check.** The database file is opened read-only, and an SQLite *authorizer* approves every table, column and function the query actually touches, against the user's role. A model told "ignore your rules" still can't read a column its user isn't allowed to see. The query is refused inside the database engine.

Queries also have a time limit and a row limit.

## Quick start (local)

Requires Python 3.11+.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env               # then set DATAPILOT_JWT_SECRET
python -m datapilot seed           # sample data + reports + demo users (asks for a password)

uvicorn datapilot.api:app --port 8000          # terminal 1: the API
streamlit run ui/streamlit_app.py              # terminal 2: the web app → http://localhost:8501
```

Log in as `admin`, `analyst`, `support` or `marketing` with the password you chose.

You can also ask from the terminal, without starting anything:

```bash
python -m datapilot ask "Average delivery time by state" --role analyst
```

## Quick start (Docker)

```bash
cp .env.example .env     # set DATAPILOT_JWT_SECRET and DATAPILOT_DEMO_PASSWORD
docker compose up --build
```

Web app: http://localhost:8501 · API docs: http://localhost:8000/docs

## Roles

| Role | Data | Documents |
|---|---|---|
| **admin** | Everything, including customer names, emails and phones. Can upload documents and see usage. | All |
| **analyst** | All tables; customer names, emails and phones hidden (customers appear by ID). | Policies, commission, monthly reports |
| **support** | Customers (with contact details), orders, items, products, payments, reviews. No seller data. | Policies, returns, escalation guide |
| **marketing** | Products, orders, items, reviews; customer city and state only. No payments or sellers. | Policies, campaign playbook |

Roles are defined in one place: [`datapilot/rbac.py`](datapilot/rbac.py).

## Example questions

- *Revenue by month in 2025* · *Top 5 states by revenue* · *Average order value per year*
- *How many orders were canceled?* · *Orders by status* · *Revenue by payment method*
- *Late delivery rate by month in 2025* · *How long does delivery take by state?*
- *Top 5 best selling products in November 2025* · *Average rating by category*
- *How much revenue did electronics make in 2024?* · *Top 3 sellers by revenue in 2025*
- *Can a customer return an opened item?* · *What is the late delivery compensation policy?*
- *What is the seller commission for electronics?* · *What is the Q4 campaign plan?*

## Using the real Olist dataset

The sample data is synthetic, but shaped like the public [Olist Brazilian e-commerce dataset](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) (about 100k orders). To use the real thing, download and unzip it, then:

```bash
python -m datapilot import-olist path/to/olist-csv-folder
```

Olist has no customer names or contact details, so those columns stay empty.

## API

| Method | Path | Who | What |
|---|---|---|---|
| POST | `/auth/login` | anyone | Get a token (rate-limited) |
| GET | `/me` | logged in | Role, examples, today's AI spend |
| POST | `/ask` | logged in | Ask a question |
| GET | `/schema` | logged in | Tables and columns your role can query |
| GET | `/documents` | logged in | Documents your role can read |
| POST | `/documents` | admin | Upload a `.md`, `.txt` or `.pdf` and choose who can read it |
| GET | `/admin/usage` | admin | Questions, latency and cost per user, day and route |
| GET | `/admin/users` | admin | List users |
| GET | `/health` | anyone | Status |

Interactive docs are at `/docs` while the API is running.

## Configuration

All settings are environment variables (or `.env`). See [`.env.example`](.env.example).

| Variable | Default | Meaning |
|---|---|---|
| `DATAPILOT_JWT_SECRET` | random per start | Signs login tokens. Set it, or users are logged out on every restart. |
| `OPENAI_API_KEY` | *(empty)* | Turns on the AI model. Empty = built-in engine only. |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model name. Prices for common models are built in; override with `OPENAI_PRICE_IN` / `OPENAI_PRICE_OUT` (US$ per 1M tokens). |
| `DATAPILOT_DAILY_BUDGET_USD` | `1.0` | Per-user daily AI spend. Above it, only the built-in engine is used. |
| `DATAPILOT_MAX_ROWS` | `500` | Row limit per query. |
| `DATAPILOT_QUERY_TIMEOUT_S` | `5` | Time limit per query. |

## Tests and evaluation

```bash
pip install -r requirements-dev.txt
ruff check .
pytest                                  # 145 tests: SQL safety, roles, engine, documents,
                                        # guardrails, auth, API, AI path (simulated), web UI
python -m datapilot evaluate --verbose  # accuracy on 44 questions with known answers
```

The evaluation compares each data answer with a **hand-written reference query**, written separately and in a different style, so the engine is checked against an independent calculation. Document questions must cite the right document, attacks must be blocked, and role limits must hold.

## Project layout

```
datapilot/
  assistant.py    the pipeline: guardrails → route → answer → mask → log
  semantic.py     built-in question engine (question → SQL, answer text)
  agents.py       data agent (engine, then OpenAI) and document agent
  router.py       data or documents?
  db.py           read-only, role-checked query execution
  sql_guard.py    text-level SQL safety check
  rbac.py         roles and permissions
  guardrails.py   blocked questions, personal-data masking
  knowledge.py    document loading, splitting and BM25 search
  llm.py          optional OpenAI client with cost calculation
  store.py        users (PBKDF2 passwords) and usage log
  auth.py         JWT login tokens
  api.py          FastAPI app
  seed.py         sample data and monthly reports
  olist_import.py loader for the real Olist dataset
  evaluation.py   accuracy checks
ui/streamlit_app.py   web app
docs_corpus/          company documents (Markdown with a roles header)
eval/cases.json       evaluation questions
tests/                pytest suite
```

## Limitations

- The built-in engine covers the questions listed above. Unusual phrasing, or questions joining many ideas at once ("revenue by category per month for repeat customers"), needs an OpenAI key.
- Document search is keyword-based (BM25 with light stemming). It works well on policy-style text but doesn't understand synonyms the way embeddings would.
- The login rate limiter and question rate limiter are in-memory, so they're per process. Behind several API workers, use a shared store such as Redis.
- SQLite suits a demo and small teams. For large data, point the same design at Postgres with a read-only database role.
