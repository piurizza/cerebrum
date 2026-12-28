# Testing

Use Node 22 for every frontend, desktop and documentation command: newer
versions break some frontend tests.

## Everything

```sh
make check    # lint, type checks and every test suite
```

CI runs the same checks on every pull request, plus a few more listed below.

## By part

| Part | Command | Covers |
|---|---|---|
| Backend | `make test-backend` | pytest: the API, MCP tools, indexing, the watcher, accounts. |
| Frontend | `make test-frontend` | vitest unit and component tests, and a production build. |
| Desktop | `make test-desktop` | vitest for the desktop app's own screen. |
| Documentation | `make test-website` | The site's scripts, and that every release has an upgrade page. |

The backend tests need a PostgreSQL server that `CEREBRUM_TEST_DATABASE_URL` names. Each
that uses it makes a database of its own and drops it. CI runs them on the newest and the
oldest version Cerebrum supports. A server you run without Docker
can use the same one, as `backend/.env.example` sets it up.

```sh
docker run -d --name cerebrum-test-db -p 127.0.0.1:5433:5432 \
  -e POSTGRES_HOST_AUTH_METHOD=trust pgvector/pgvector:1.0.0-pg18-trixie
export CEREBRUM_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5433/postgres
```

Generated files have their own checks, which fail when the file no longer
matches its source:

```sh
make check-api-types   # frontend API types vs the backend's schema
make check-docs-api    # REST API reference page vs the backend's schema
```

When one fails, run the matching `generate-` target and commit the result.

The [configuration reference](../reference/configuration.md) is checked too: a
backend test fails when a variable is added to the code, a `.env.example`
file, the Compose file or the install script without a row there, or when a
Compose default differs from the backend's.

## End-to-end tests

The Playwright tests in `frontend/e2e/` drive a real browser against a running
stack. They don't run in CI.

```sh
make up
cd frontend
E2E_USERNAME=<account> E2E_PASSWORD=<password> npm run test:e2e
```

Use a test account on a local stack, never a real one. `E2E_BASE_URL` points
them at another address than `http://localhost:7811`.

## In CI only

- **Installer:** runs the install script on x86_64 and arm64 against images
  built from the pull request: a fresh install, then a rerun.
- **Desktop smoke test:** installs and launches the Windows desktop app when it
  changes.
- **Dependency vulnerabilities:** checks every lockfile against known
  advisories, on pull requests and weekly. `make audit-deps` runs it locally.

## Documentation checks

```sh
make docs-check            # strict build, no third-party requests, local links
make docs-check-runtime    # loads every page in a browser; fails on any outside request
```

The site must never make a visitor's browser contact another host. The first
check reads the built files; the second watches what the pages actually load.

## Comparing search rules

`backend/scripts/search_replay.py` scores how well search finds the right
note, offline. Give it a vault folder and a file of queries, one JSON object
per line with the `query`, the `expected` note path and, optionally, a `kind`
(such as `keyword`, `paraphrase` or `cross-language`) to get scores per kind.
For a query that no note answers, `expected` is `null`:

```
cd backend
uv run python scripts/search_replay.py <vault folder> <queries.jsonl>
```

For each rule (`all-words`, `any-word`, `keyword`, and `recall`, the rule of
`POST /api/recall`) it prints how often the expected note is the first hit, how often it is in the top 10, and how many
queries found nothing. It only reads the vault: the index is built in memory.

With `CEREBRUM_EMBEDDINGS_URL` set, it also embeds the notes and scores
`hybrid` (the search Cerebrum serves with search by meaning on) and
`meaning-only`; without it, it says those were skipped. To use Cerebrum's
own embedder from a checkout, fetch the model once and start it on a free
port:

```
cd embedder
uv run python scripts/download_model.py models/multilingual-e5-small
PYTHONPATH=src EMBEDDER_MODEL_DIR=models/multilingual-e5-small \
  EMBEDDER_HOST=127.0.0.1 EMBEDDER_PORT=18765 uv run python -m cerebrum_embedder
```

A demo vault of 36 notes in English and Italian, with paraphrased and
cross-language queries, is in `backend/tests/fixtures/search_replay/`;
`prompts.jsonl` there has whole prompts, a few of which no note answers. The
test that checks hybrid against keyword search on it runs only when
`CEREBRUM_REPLAY_EMBEDDINGS_URL` names an embeddings service.
