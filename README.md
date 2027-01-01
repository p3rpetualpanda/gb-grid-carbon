# GB Grid Carbon Tracker

![CI](https://github.com/p3rpetualpanda/gb-grid-carbon/actions/workflows/ci.yml/badge.svg)
![pipeline](https://github.com/p3rpetualpanda/gb-grid-carbon/actions/workflows/pipeline.yml/badge.svg)
· **[Live dashboard](https://gb-grid-carbon-b8k4zy3yzvfzqzxewxzdsk.streamlit.app/)** · [dbt docs & lineage](https://p3rpetualpanda.github.io/gb-grid-carbon/)

> **When is the cleanest time to use electricity in Great Britain, what drives it, and can we
> predict it?**

An automated pipeline that collects half-hourly GB grid carbon intensity, generation mix,
weather and NESO's wind and solar forecasts every few hours, models and tests it with dbt,
forecasts the next 48 hours with LightGBM, scores that forecast live against the official one,
and serves a Streamlit dashboard. About 9.3M rows since 2017 (6.0M of them NESO embedded forecasts from 2022), all on free tiers.

```mermaid
flowchart LR
  A[Carbon Intensity API] --> E[Python extractors<br/>validate · retry · chunk]
  B[Open-Meteo weather] --> E
  C[NESO Data Portal<br/>wind + solar forecasts] --> E
  E -->|idempotent upserts| R[(MotherDuck<br/>raw + meta)]
  R --> D[dbt models<br/>+ 28 data tests]
  D --> F[48h LightGBM forecast]
  F --> D
  D --> S[Streamlit dashboard]
  G[GitHub Actions<br/>every 3 h, external trigger] --> E
```

## Key findings

From [`docs/findings.md`](docs/findings.md) (every number computed by `analysis/findings.py`, with
95% block-bootstrap confidence intervals). For the business version, see the one-page
**[stakeholder brief](docs/brief.md)** (findings → recommendations → limitations).

- **Carbon intensity fell 48%** (95% CI 44–52%), from 248 gCO₂/kWh in 2018 to 129 in 2025. Wind went from 18% to
  32% of generation, gas from 41% to 28%, and coal disappeared.
- **Midday is now the cleanest time of day from spring to autumn** (solar). Evenings are dirtiest
  all year, and electricity at 03:00 is 26% cleaner than at 18:00.
- **Wind is the main driver:** each +10 km/h of wind is associated with 35 gCO₂/kWh lower
  intensity (r = −0.55).
- **A 33× regional gap:** South Scotland averaged 8 gCO₂/kWh over the last year, South Wales 252.
- **Smart EV charging** (cleanest 3 h overnight instead of plugging in at 18:00) cuts emissions by
  29% (95% CI 26–32%), about 113 kg CO₂ per car per year.

![When is GB electricity cleanest?](docs/img/time_of_day_heatmap.png)

## The forecast

A direct multi-horizon LightGBM model predicts all 96 half-hours of the next 48 h from the
calendar, recent actuals, forecast weather and NESO's own embedded wind/solar forecasts. Over a 12-month
rolling-origin backtest (last run <!-- bt:run_date -->2026-11-01<!-- /bt -->) its MAE is **<!-- bt:model_mae -->18.6<!-- /bt --> gCO₂/kWh**,
**<!-- bt:improvement -->58%<!-- /bt --> better** than the best naïve baseline (<!-- bt:best_baseline_mae -->44.3<!-- /bt -->), and it beats "repeat the last
actual" at every lead time. NESO's published forecast scores <!-- bt:neso_mae -->9.9<!-- /bt -->, but the API keeps only NESO's *final*, short-lead forecast, so the fair comparison is the
**live track record**: both forecasts issued in the same pipeline run, scored when actuals arrive
(`marts.fct_model_vs_official`, shown in the dashboard). Two leakage rules (publication lag,
train-before-test) are enforced by tests. The weather rule (forecast, never observed) is by
construction and untested; training weather is Open-Meteo's historical forecast, which is closer
to a short-range forecast than a true 48 h one. Details:
[`docs/backtest.md`](docs/backtest.md).

**Live so far (`lgbm-direct-v4`, issued 20 Oct 09:39 UTC – 1 Nov 14:00 UTC 2026).** Over 188
forecasts and 18,048 scored half-hours (targets 20 Oct – 3 Nov), our MAE is **15.6 gCO₂/kWh
against NESO's 28.5**, and we were closer to the actual in 75.0% of half-hours. We are ahead at
every lead band, by most at 12–24 h (14.5 vs 30.5) and least at 0–6 h (14.6 vs 17.3, closer 54.3%
of the time). At 24–48 h our live MAE (16.7) is lower than the backtest's (19.6), but 15 days is too
few to say the backtest's long-lead weather is not optimistic. Our bias is −0.4; NESO's is −23.7.
Picking the greenest 3 h window from each fully scored forecast, ours lands 3.8 gCO₂/kWh above the
true best on average, NESO's 15.0. We beat NESO on the daily MAE on 13 of the 15 target days.
Caveats: the window starts when the NESO embedded backfill on MotherDuck finished (earlier v4
issues trained without NESO history); 15 days is too few for a confidence interval
(`analysis/live_bias.py` needs 45); NESO is stored only as its final forecast, so its long-lead
numbers are the weakest comparison here; and single days swing it: our daily bias ran from −21.0 to
+26.2. 22 Oct was our worst day (MAE 28.5, and NESO's 22.7 beat us) because the weather forecast
issued two days earlier had the wind dropping too soon. On 28–30 Oct both forecasts came in too
low, NESO by more (MAE 42–50 vs our 15–23), as wind fell from 41 to 16 km/h over 27–29 Oct and the
1–2 day weather forecast had it too windy (same cause as 22 Oct, opposite sign). The v4.1 label
(persistence decay 2) runs from 1 Nov and is judged separately.

**NESO forecasts as inputs.** NESO's embedded wind/solar forecasts (always the vintage published
before each forecast) cut the backtest MAE from <!-- bt:previous_model_mae -->26.9<!-- /bt --> to <!-- bt:v3_model_mae -->20.8<!-- /bt -->. NESO's transmission wind
forecast is left out: its archive only covers the day each forecast is published, so most 48 h
targets lack it.

**Wind at each wind-farm cluster.** Forecast wind speed at 11 wind points (8 offshore and onshore
wind-farm clusters plus the 3 original wind points), each a separate input, cut it again to the
figure above: a GB average hides calm in one cluster while another blows. If NESO's feed stalls or
a wind point is missing from the weather snapshot, the pipeline falls back to the model without
those inputs and labels the forecasts `lgbm-direct-v4.1-fallback`. If NESO's actuals stop for more
than 6 h, it runs without the actual-based inputs and adds `-no-actuals` to the label. A NESO portal
failure or stale NESO data never stops the scheduled run: the forecast is still published. If a NESO
portal dataset fails to load in three runs in a row, a separate `health` job turns the run red.

## The dashboard

[Live on Streamlit](https://gb-grid-carbon-b8k4zy3yzvfzqzxewxzdsk.streamlit.app/). The **Now** tab
shows the latest intensity, the last 36 h of actuals against what our model and NESO forecast
for them (each from its best-scoring lead time), the next 48 h forecast with a band of its typical live error, NESO's
wind and solar outlook, and what is powering the grid (latest half-hour and the last 7 days).
Other tabs: "when is it greenest?" (the cleanest start time for a task of any length from the
live forecast, plus a month × hour heatmap), trends since 2017 (headline fall and a yearly
table, whole years only), regions (forecast intensity, 30-day average), and the live forecast
track record against NESO, labelled with the model version. Numbers on charts show 2 decimal places.

## Engineering highlights

Found by running against the real APIs, not by unit tests (full write-up in
[`docs/dev_log.md`](docs/dev_log.md)):

- **Silent data loss found by a data-quality check.** After the backfill, a gap query against a
  complete half-hour time spine showed 10.4% of generation-mix periods missing, including *every*
  January 2021–2024. The API returns HTTP 200 but silently drops everything after 31 December when
  a request spans New Year. Splitting requests at 1 January cut missing data to **0.29%**.
- **An off-by-30-minutes API limit.** "Max 31 days per request" also rejects *exactly* 31 days,
  because the API adds the half-hour ending at the start time. Fixed with whole-day windows under
  the limit, plus a regression test that keeps every request inside it.
- **A dbt test caught impossible upstream forecasts.** A physical-range test (0–1000 gCO₂/kWh)
  flagged 16 half-hours in 2018–19 where NESO's published forecast was up to 13,579, about 50×
  reality, while actuals were normal. Staging nulls and flags them (raw keeps the original), so
  they can't distort forecast-accuracy analysis.
- **Rate limiting handled by design.** Open-Meteo's per-minute quota stopped the weather
  backfill. The retry backoff was lengthened, and the backfill resumed from the failed window
  because every loaded window is logged.
- **A live forecast that looked wrong, investigated properly.** On day one the model forecast
  ~170 for 13:30 when the last actual was 88 (it turned out to be 86). Diagnosis: a train/serve
  skew (training issue times on a fixed 6 h grid; fixed with a 6.5 h grid that cycles through
  every half-hour), plus the model under-weighting the latest actual at very short leads. A
  persistence blend was added. Its first tuning (decay 6, quoted then as 0–2 h error 19.1 to
  17.0) did not reproduce on 1 Nov. The re-check (docs/decay_tuning.md) found decay 2 better and
  it is now live: last-6-month 0–2 h MAE 14.8, against 16.2 at decay 6 and 17.7 with no blend.
- **GitHub skipped half the scheduled runs.** At "every 2 hours", GitHub started only 12 of 26
  scheduled runs over 16–18 Oct (median gap 4.4 h). An external scheduler (cron-job.org) now
  calls the workflow-dispatch API every 3 hours with a token scoped to this repo's Actions only,
  and the GitHub schedule is gone (fewer runs, to fit MotherDuck's free tier).
  Overlapping runs are blocked and loads are idempotent, so extra runs are harmless.

## Status

| Phase | Scope | Status |
|---|---|---|
| 1 | Scaffold, tooling, CI | ✅ Done |
| 2 | Live API exploration → `docs/data_dictionary.md` | ✅ Done |
| 3 | Extraction + idempotent loading + backfill (offline tests; 169 pass across the repo now) | ✅ Done |
| 4 | MotherDuck cloud warehouse (same code, `DB_TARGET=motherduck`) | ✅ Done |
| 5 | dbt models (staging → marts) + 28 data tests | ✅ Done |
| 6 | Scheduled GitHub Actions pipeline (every 3 h) + dbt docs site | ✅ Live |
| 7 | Analysis & findings → [`docs/findings.md`](docs/findings.md) | ✅ Done |
| 8 | 48h forecast, backtest, live scoring vs NESO → [`docs/backtest.md`](docs/backtest.md) | ✅ Live |
| 9 | Streamlit dashboard (`app/streamlit_app.py`) → [live](https://gb-grid-carbon-b8k4zy3yzvfzqzxewxzdsk.streamlit.app/) | ✅ Live |
| 10 | NESO embedded wind/solar forecasts as live model inputs (backtest MAE <!-- bt:previous_model_mae -->26.9<!-- /bt --> → <!-- bt:v3_model_mae -->20.8<!-- /bt -->) | ✅ Live |
| 11 | Forecast wind speed at 11 wind-farm points as live model inputs (backtest MAE <!-- bt:v3_model_mae -->20.8<!-- /bt --> → <!-- bt:model_mae -->18.6<!-- /bt -->) | ✅ Live |

Full plan: [`docs/project_plan.md`](docs/project_plan.md). Decisions and surprises:
[`docs/dev_log.md`](docs/dev_log.md). CV bullets and interview notes:
[`docs/showcase.md`](docs/showcase.md).

## Quickstart

Requires Python 3.11+.

**Windows (PowerShell)**
```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\gridcarbon.exe init-db
.\.venv\Scripts\gridcarbon.exe incremental      # last few days of every dataset
.\.venv\Scripts\gridcarbon.exe backfill         # full history (resumable, ~10-20 min)
.\.venv\Scripts\gridcarbon.exe status
.\.venv\Scripts\python.exe -m pytest            # offline tests
```

**Linux / macOS / CI**
```bash
python -m venv .venv && source .venv/bin/activate
make setup && make init-db && make incremental && make status && make check
```

Configuration is via environment variables or a `.env` file (copy `.env.example`).
To use the cloud warehouse instead of the local file, put a [MotherDuck](https://motherduck.com)
token in `.env` and run any command with `DB_TARGET=motherduck` (PowerShell:
`$env:DB_TARGET="motherduck"`). The database is created on first connect.

## Commands

| Command | What it does |
|---|---|
| `gridcarbon init-db` | Create `raw` / `meta` schemas and tables (idempotent) |
| `gridcarbon backfill [-d DATASET]... [--start] [--end]` | Load history window by window; re-run resumes where it stopped |
| `gridcarbon incremental` | Re-fetch from (latest row − 3 days) to now for every dataset, and snapshot the live forecasts |
| `gridcarbon predict` | Train on all history and write the next 48 h forecast to `ml.model_forecasts` (needs `.[ml]`) |
| `gridcarbon status` | Row counts, time coverage and the latest runs |
| `gridcarbon check-warnings [--runs 3]` | Exit 1 if the same dataset was skipped in each of the last runs (a NESO outage we work around only warns) |
| `python analysis/findings.py` | Regenerate `docs/findings.md` + charts from the marts (needs `.[analysis]`) |
| `python analysis/backtest.py` | Re-run the 12-month backtest → `docs/backtest.md` + `docs/backtest_results.json` (~30 s) |
| `python scripts/update_backtest_docs.py` | Copy the latest backtest numbers into this README and `docs/showcase.md` |
| `streamlit run app/streamlit_app.py` | Dashboard; reads MotherDuck if `MOTHERDUCK_TOKEN` is set, else the local file |

dbt (from the `dbt/` folder): `dbt build --profiles-dir .` builds and tests every model against
the local warehouse; set `DBT_TARGET=prod` (plus `MOTHERDUCK_TOKEN`) for MotherDuck.
Main table: `marts.fct_grid_halfhourly`, one row per half-hour on a complete time spine, with
intensity, generation mix, weather and UK local-time calendar.

Datasets: `intensity`, `generation`, `regional` (opt-in for backfill: ~800 MB of JSON),
`weather_observed`, `weather_historical_forecast`, `neso_wind_forecast`, `neso_embedded_forecast`
(every forecast vintage from 2022; the embedded one is ~6M rows).

## Engineering notes

- **Idempotent by design:** loads upsert on natural keys inside a transaction; an empty or partial
  API response can never delete history. Running any command twice changes nothing.
- **Late-arriving data:** `actual` intensity is published after the fact, so every incremental run
  re-fetches the last 3 days. The window anchors on the latest loaded row, so the pipeline catches
  up on its own after an outage.
- **Fail loudly:** every API response is validated with pydantic (30-minute periods, valid index
  values, 0–100 % fuel shares, UTC-only weather). Invalid data stops the run; it is never dropped.
- **Transient vs permanent errors:** 429/5xx/timeouts retry with exponential backoff; 4xx fail
  immediately.
- **Observability:** every run is recorded in `meta.pipeline_runs` (status, rows, error) and every
  loaded window in `meta.load_log`.
- **Tests run offline:** recorded real API responses (`tests/fixtures/`, refreshed by
  `scripts/record_fixtures.py`) plus an in-memory DuckDB.

## Data sources & licences

- Carbon Intensity API, National Energy System Operator (NESO): CC BY 4.0.
- Weather data by [Open-Meteo.com](https://open-meteo.com/), CC BY 4.0 (non-commercial use).
- Wind and solar forecasts from the [NESO Data Portal](https://www.neso.energy/data-portal):
  NESO Open Data Licence.

See [`docs/data_dictionary.md`](docs/data_dictionary.md) for every field, limit and quirk.
