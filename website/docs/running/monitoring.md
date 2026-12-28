# Watching the server

There are three ways to ask Cerebrum how it is. None changes anything.

| Address | Who | What for |
|---|---|---|
| `GET /api/health` | anyone | Up or not. Docker's health check uses it. It answers 503 when the main vault can't be served, and `degraded` when another can't. |
| `GET /api/status` | an admin | What is wrong, and where. |
| `/metrics` on the backend | your monitoring system | The counts and what is up, over time. |

## Status

```sh
curl -H "Authorization: Bearer <an admin's token>" http://127.0.0.1:7811/api/status
```

The token must be a full one: a [read-only token](agents-and-access.md) or one for
certain vaults is refused.

```json
{
  "version": "0.9.0",
  "commit": "8718cfd",
  "status": "ok",
  "started_at": "2026-12-25T08:00:00Z",
  "embeddings": "ok",
  "vaults": [
    {
      "name": "default",
      "status": "ready",
      "reason": null,
      "notes": 1204,
      "note_problems": 1,
      "watching": true,
      "meaning": { "embedded": 1190, "failed": 0 },
      "history": "on"
    }
  ]
}
```

- `status` is `degraded` when a vault is `unavailable`, with the `reason` beside it,
  when the embeddings service doesn't answer (`embeddings` is `down`), or when a
  vault's `history` is `failed`. Cerebrum asks a service that is down again until it
  answers, at most 5 minutes apart.
- `note_problems` counts files that need repair. `GET /api/note-problems` lists
  them, and Settings does under **Preferences**.
- `watching` false means that changes made outside Cerebrum show only at the next
  rescan, within 5 minutes (`WATCHER_BACKSTOP_INTERVAL_SECONDS`). With
  `WATCHER_ENABLED=false` they show only after a restart.
- `meaning` counts the notes that search by meaning can find; it is `null` with that
  search off. Right after you turn it on, `embedded` climbs until it reaches `notes`.
- `history` is `failed` when it is on and could not be opened, so no versions are kept,
  or when the last version could not be written: the backend's log says why.

## Metrics

Set `CEREBRUM_METRICS=true` in `.env` and run `docker compose up -d`. The backend
then serves `/metrics` in the format Prometheus reads, without a sign-in. The web
server doesn't forward it, so only a container on the same Docker network reaches
it, at `http://backend:8000/metrics`. It holds the names of your vaults and how many
notes they have, and nothing from the notes.

With several server processes, each answers with its own `cerebrum_start_time_seconds`, so
that number can go back and forth.

Alerts worth having: `cerebrum_vault_up == 0`, `cerebrum_history_up == 0`.
