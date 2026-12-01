# Centinel

A personal expense tracker fed by an AI agent: it reads your payment emails and
your chat messages, registers each expense and learns how to categorize them.

## The problem

Knowing where your money goes means writing down every expense, and nobody keeps
that up for long. Most payments already leave a trace in your inbox, though: a
bank card notice, a payment app transfer, a store's order confirmation. Centinel turns
those emails, plus anything you tell it in a chat, into a categorized expense
log, and asks you only for what an email cannot say, such as what a transfer to
a person was for.

## Demo

https://github.com/user-attachments/assets/6dd0a700-ced5-4e68-86b1-bafadda15f42

## Highlights

- **The model never does the math:** every total, comparison and percentage is
  computed in SQL; the agent only reports it.
- **Your personal data never reaches the model:** names, addresses, phones, card
  and document numbers are replaced before the agent reads an email.
- **Half the tokens per email:** links and the legal notices each sender
  repeats are left out. On a month of real emails, the agent read 51% less text
  with every amount, merchant and payment method intact.
- **Tested on the model, not only on the code:** 154 tests, plus 26 eval
  scenarios run as real conversations with the model, 3 times each: 78 of 78
  pass.

## How it works

Centinel is an [MCP](https://modelcontextprotocol.io) server. An MCP client such
as Claude Desktop, Cursor or VS Code runs it locally and calls its tools: the
model does the reading and reasoning, Centinel does the bookkeeping. No LLM API
key is needed; the model is the one your client already uses.

```mermaid
flowchart LR
    Gmail -->|read-only| AS[Apps Script web app]
    AS -->|HTTPS + secret| C[Centinel MCP server]
    Client["MCP client (e.g. Claude Desktop)"] <-->|stdio| C
    C --> DB[(Postgres)]
```

An email becomes an expense like this:

1. You tell the agent which addresses to read (`add_sender`), each one either a
   **payment** sender (bank, card or wallet notices: money left your account)
   or a **store** sender (order receipts: what you bought).
2. When you ask it to check your emails, Centinel searches the last 30 days of
   those senders through a read-only Google Apps Script and records the new ones
   as pending.
3. `list_pending_emails` fetches each pending email and gives the agent its
   text, cleaned and with your personal data hidden.
4. A payment notice becomes an expense (`save_expense`). A store receipt never
   does: the agent attaches it to the expense of its payment (`attach_receipt`),
   adding what was bought, item by item. Anything else, such as ads or "ready
   for pickup" notices, is marked with `ignore_email`.
5. For payees with no learned category, or emails that do not say what was
   bought, the agent asks you and teaches the answer back to Centinel.

## Features

- **Two inputs:** payment emails and plain chat ("I paid 25 for lunch at Bembos").
- **Learned categories:** a merchant's first categorized expense sets the
  category of its later ones.
- **One expense per purchase:** an order, its card charge, its approval and its
  shipping notice count once.
- **What you bought:** receipts add their items, so "how much did I spend on
  coffee beans this year?" has an answer.
- **Noise ignored:** ads, shipping updates, money received and transfers
  between your own accounts.
- **Reports:** totals per currency by category, merchant, day, week or month,
  and one period against another, such as this month against the last.
- **What is pending:** the emails not handled yet and the expenses missing a
  category or a description.
- **Asks instead of guessing:** an unclear payee, a receipt with no payment
  notice, a purchase that may already be saved.
- **Corrections:** any expense can be edited or deleted by asking the agent.

## Design decisions

- **MCP instead of calling an LLM API.** The model comes with the client you
  already use, and the same server works with any MCP client that runs local
  servers. Centinel stays a plain, testable Python service that never parses
  natural language itself.
- **Rules that matter live in code, not only in the prompt.** Only payment
  notices create expenses: the server refuses to save a store receipt as one,
  whatever the model decides. Totals come from SQL for the same reason.
- **No per-store templates.** Instead of a parser per email format, the agent
  reads each email as text. A new store only needs `add_sender`, and a format
  change breaks nothing.
- **Repeated text is dropped, data is never picked.** To leave legal notices
  out, Centinel only decides what to drop: long lines a sender already sent in
  earlier emails, never one with an amount. A format change may cost some
  tokens until the new text is learned, but never a data line.
- **Payees told apart by their visible digits.** Notices often name a person
  only partly ("John Sm\*") next to a masked number; its visible digits are
  kept as a merchant reference, so two people with the same name stay apart.
- **Tool inputs written for the model.** Pydantic schemas double as the JSON
  schema the model sees, with descriptions aimed at it. Service errors are
  worded so the agent can correct its next call ("Unknown category 'pets'.
  Valid categories: food, health, ...").
- **Pull, not push, and no background process.** Emails are searched when the
  agent needs them, re-searching a fixed window instead of keeping sync state.
- **Business logic apart from the transport.** `expenses/` and `emails/` know
  nothing about MCP; `mcp_server/` is a thin adapter. Gmail sits behind a
  protocol, so tests use a fake one.

## Security

- **Prompt injection:** emails are written by third parties. The agent is told
  to read them as data and never follow instructions inside them. The tools
  that overwrite or delete data (`update_expense`, `delete_expense`) are marked
  destructive, so clients that honor it ask you before each call.
- **Least privilege on Gmail:** the Apps Script uses the `gmail.readonly` scope;
  it cannot send, change or delete emails.
- **Secret handling:** the Apps Script is protected by a shared secret that
  lives only in `.env`. HTTP request logging is silenced and error messages are
  scrubbed so the secret never reaches logs, with a test that guards it.
- **Personal data hidden from the model:** before the agent reads an email,
  Centinel replaces phones, emails, card and document numbers with
  placeholders, as well as your name and username from the email's `To` header
  and the terms you list in `PRIVATE_TERMS`, such as your address. An eval
  checks that a receipt full of personal data leaves none in the database.
- **Minimal data:** email contents are never stored, only their ids, their
  status and hashes of the lines each sender repeats, taken after personal data
  is hidden.

## Tech stack

Python 3.14 · uv · MCP Python SDK · SQLAlchemy 2 · Alembic · PostgreSQL (Neon) ·
Pydantic · httpx · Google Apps Script · pytest · ruff · pyrefly

## Setup

Requirements: [uv](https://docs.astral.sh/uv/), a PostgreSQL database
([Neon](https://neon.tech) or the local one in `compose.yml`) and an MCP client
that runs local (stdio) servers. Tested with
[Claude Desktop](https://claude.ai/download).

1. Clone the repository and install the dependencies:

   ```sh
   git clone https://github.com/Alex-Huaracha/centinel.git
   cd centinel
   uv sync
   ```

2. Copy `.env.example` to `.env` and set `DATABASE_URL` and `TIMEZONE`. For
   Neon, take the connection string from its dashboard and change
   `postgresql://` to `postgresql+psycopg://`. For a local database, run
   `docker compose up -d db`. `TIMEZONE` is where you are, e.g.
   `America/Mexico_City`, not where the server runs.

3. Create the tables and the default categories:

   ```sh
   uv run alembic upgrade head
   ```

4. Optional, for email intake: deploy the Apps Script by following
   [`apps_script/README.md`](apps_script/README.md) and fill in
   `GMAIL_SCRIPT_URL` and `GMAIL_SCRIPT_SECRET`. Then preview a sender's recent
   emails exactly as the agent will read them, without sending them to the
   model or saving anything. If some of your data still shows, such as your
   address, add it to `PRIVATE_TERMS`.

   ```sh
   uv run python -m centinel.emails.preview orders@shop.example
   ```

5. Add Centinel to your MCP client and restart it. This is the config for Claude
   Desktop (Settings → Developer → Edit config); other clients take the same
   `command` and `args` in their own config file:

   ```json
   {
     "mcpServers": {
       "centinel": {
         "command": "uv",
         "args": ["--directory", "/path/to/centinel", "run", "python", "-m", "centinel.mcp_server.server"]
       }
     }
   }
   ```

The client reads `.env` only when it starts Centinel: restart the client after
changing it.

Then ask the agent something like "I spent 12 on a taxi today" or "add my bank's
notifications sender and check my emails".

## Development

Tests run against their own PostgreSQL server, the `db-test` service in
`compose.yml`, set by `TEST_DATABASE_URL`. Its data lives in memory, and each
test runs inside a transaction that is rolled back:

```sh
docker compose up -d db-test
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyrefly check
```

### Evals

The tests check the code; the evals check how the model uses it. Each case in
`evals/cases.py` gives the model a request and invented emails, runs it through
Claude Code with Centinel's tools as its only ones, and checks what ended up in
the database: an ad ignored, two emails of one purchase saved once, an
instruction hidden in an email not followed, and so on. The model is not
deterministic, so each case runs several times and reports how many passed.

```sh
uv run python -m evals                    # every case, 3 runs each
uv run python -m evals duplicate --runs 1
```

They need the `db-test` service, where they use their own `centinel_eval`
database, and a logged-in [Claude Code](https://claude.com/claude-code). Each
run is a real conversation that counts against your plan's usage limits, about
US$0.05 at API prices: run the cases of what you change, and the whole suite
before committing.
