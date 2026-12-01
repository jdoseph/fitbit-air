# Fitbit Air

Personal recovery / strain / sleep / training-load (ACWR) scoring MVP.
Python 3.13 · FastAPI · SQLite (stdlib `sqlite3`) · `uv`.

See [`docs/specs/slice-01-core.md`](docs/specs/slice-01-core.md) for the scoring formulas and API contract.

## Setup

```bash
uv sync
```

## Seed sample data

Generates 60 deterministic days (2026-01-01 .. 2026-03-01):

```bash
uv run fitbit-air-seed --db fitbit_air.db   # flags: --days 60 --seed 42 --end-date 2026-03-01
```

`--db` defaults to `$FITBIT_AIR_DB`, else `fitbit_air.db`.

## Run the API

```bash
FITBIT_AIR_DB=fitbit_air.db uv run uvicorn fitbit_air.api:app
curl 'http://127.0.0.1:8000/today?date=2026-03-01'
```

`GET /today?date=YYYY-MM-DD` returns sleep, strain, recovery and ACWR (date defaults to today).

## Test

```bash
uv run pytest
```
