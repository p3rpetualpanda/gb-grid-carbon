from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from gridcarbon import pipeline
from gridcarbon.load import DuplicateKeyError, upsert
from gridcarbon.timeutils import HALF_HOUR, floor_half_hour

NOW = datetime(2024, 6, 1, 12, 47, tzinfo=UTC)
INTENSITY = pipeline.DATASETS["intensity"]


def one_period(start: datetime) -> pd.DataFrame:
    return pd.DataFrame({
        "period_from": pd.to_datetime([start], utc=True),
        "period_to": pd.to_datetime([start + HALF_HOUR], utc=True),
        "forecast": [100], "actual": [100], "intensity_index": ["moderate"],
    })  # fmt: skip


def test_incremental_window_on_empty_table(con):
    start, end = pipeline.incremental_window(con, INTENSITY, NOW, lookback_days=3)
    assert start == datetime(2024, 5, 29, 12, 30, tzinfo=UTC)
    assert end == datetime(2024, 6, 1, 13, 0, tzinfo=UTC)  # includes the current half-hour


def test_incremental_window_anchors_on_latest_loaded_row(con):
    latest = datetime(2024, 4, 1, tzinfo=UTC)  # pipeline was down for two months
    upsert(con, INTENSITY.table, one_period(latest), INTENSITY.key_cols, "r1")
    start, _ = pipeline.incremental_window(con, INTENSITY, NOW, lookback_days=3)
    assert start == latest - timedelta(days=3)


def test_incremental_window_never_before_earliest(con):
    early = INTENSITY.earliest + timedelta(days=1)
    upsert(con, INTENSITY.table, one_period(early), INTENSITY.key_cols, "r1")
    start, _ = pipeline.incremental_window(con, INTENSITY, NOW, lookback_days=30)
    assert start == INTENSITY.earliest


def test_backfill_resumes_without_refetching(con):
    calls = []

    def fake_fetch(client, a, b):
        calls.append((a, b))
        return one_period(a)

    ds = replace(INTENSITY, fetch=fake_fetch, chunk_days=1)
    start = datetime(2024, 1, 1, tzinfo=UTC)
    run = {"run_id": "r1", "rows_loaded": 0}
    pipeline.load_range(con, None, ds, start, start + timedelta(days=3), run, skip_loaded=True)
    assert len(calls) == 3 and run["rows_loaded"] == 3

    pipeline.load_range(con, None, ds, start, start + timedelta(days=4), run, skip_loaded=True)
    assert len(calls) == 4  # only the new day was fetched
    assert con.execute(f"SELECT count(*) FROM {ds.table}").fetchone()[0] == 4


def weather_snapshot(issued: datetime) -> pd.DataFrame:
    return pd.DataFrame({
        "issued_at": pd.to_datetime([issued], utc=True), "time": pd.to_datetime([issued], utc=True),
        "point_id": ["london"], "latitude": [51.5], "longitude": [-0.1], "temperature_2m": [10.0],
        "wind_speed_100m": [20.0], "shortwave_radiation": [0.0], "cloud_cover": [50.0],
    })  # fmt: skip


def test_snapshot_forecasts_appends_by_issue_time(con, monkeypatch):
    issued = datetime(2024, 6, 1, 12, 30, tzinfo=UTC)
    official = pd.DataFrame({
        "issued_at": pd.to_datetime([issued] * 2, utc=True),
        "period_from": pd.to_datetime([issued, issued + HALF_HOUR], utc=True),
        "period_to": pd.to_datetime([issued + HALF_HOUR, issued + 2 * HALF_HOUR], utc=True),
        "forecast": [120, 110], "intensity_index": ["moderate", "moderate"],
    })  # fmt: skip
    monkeypatch.setattr(pipeline.ci, "fetch_official_forecast", lambda c, now: official)
    monkeypatch.setattr(pipeline.wx, "fetch_weather_forecast", lambda c, now: weather_snapshot(NOW))
    wind = pd.DataFrame({
        "issued_at": pd.to_datetime([issued], utc=True),
        "period_from": pd.to_datetime([issued], utc=True),
        "forecast_mw": [9000.0], "capacity_mw": [25502.0],
    })  # fmt: skip
    monkeypatch.setattr(pipeline.neso, "fetch_wind_14d_forecast", lambda c: wind)
    run = {"run_id": "r1", "rows_loaded": 0}
    pipeline.snapshot_forecasts(con, None, NOW, run)
    pipeline.snapshot_forecasts(con, None, NOW, run)  # same issue time: replaced, not duplicated
    n = con.execute("SELECT count(*) FROM raw.official_forecast_snapshots").fetchone()[0]
    assert n == 2
    assert con.execute("SELECT count(*) FROM raw.neso_wind_14d_snapshots").fetchone()[0] == 1


def test_backfill_retries_a_window_that_came_back_empty(con):
    calls = []

    def fake_fetch(client, a, b):
        calls.append((a, b))
        return one_period(a) if len(calls) > 1 else one_period(a).iloc[0:0]

    ds = replace(INTENSITY, fetch=fake_fetch, chunk_days=1)
    start = datetime(2024, 1, 1, tzinfo=UTC)
    run = {"run_id": "r1", "rows_loaded": 0}
    pipeline.load_range(con, None, ds, start, start + timedelta(days=1), run, skip_loaded=True)
    pipeline.load_range(con, None, ds, start, start + timedelta(days=1), run, skip_loaded=True)
    assert len(calls) == 2  # an empty response is not "loaded": resume fetches it again
    assert con.execute(f"SELECT count(*) FROM {ds.table}").fetchone()[0] == 1


def test_optional_dataset_failure_is_recorded_not_raised(con):
    def down(client, a, b):
        raise RuntimeError("NESO portal down")

    run = {"run_id": "r1", "rows_loaded": 0}
    ds = replace(pipeline.DATASETS["neso_embedded_forecast"], fetch=down)
    assert pipeline.load_incremental(con, None, ds, NOW, 3, run) == 0
    assert "neso_embedded_forecast" in run["warnings"][0]
    with pytest.raises(RuntimeError):  # core datasets still fail the run
        pipeline.load_incremental(con, None, replace(INTENSITY, fetch=down), NOW, 3, run)


def test_optional_dataset_does_not_swallow_a_warehouse_error(con):
    # Only a fetch or parse failure is a skipped dataset; a duplicate-key refusal fails the run.
    row = pd.DataFrame({
        "issued_at": pd.to_datetime([NOW], utc=True),
        "period_from": pd.to_datetime([NOW], utc=True),
        "wind_mw": [1.0], "wind_capacity_mw": [2.0], "solar_mw": [0.0], "solar_capacity_mw": [3.0],
    })  # fmt: skip
    table = "raw.neso_embedded_forecast"
    upsert(con, table, row, ("issued_at", "period_from"), "r0")
    con.execute(f"INSERT INTO {table} SELECT * FROM {table}")  # a past bug left two rows per key
    ds = replace(
        pipeline.DATASETS["neso_embedded_forecast"], fetch=lambda c, a, b: row.assign(wind_mw=9.0)
    )
    run = {"run_id": "r1", "rows_loaded": 0}
    with pytest.raises(DuplicateKeyError):
        pipeline.load_incremental(con, None, ds, NOW, 3, run)


@pytest.mark.parametrize("empty", ["weather"])
def test_snapshot_forecasts_refuse_an_empty_response(con, monkeypatch, empty):
    # Weather is a model input: an empty snapshot must fail the run, not pass quietly.
    # (An empty NESO snapshot is a warning instead: see the test below.)
    official = pd.DataFrame({
        "issued_at": pd.to_datetime([NOW], utc=True),
        "period_from": pd.to_datetime([NOW], utc=True),
        "period_to": pd.to_datetime([NOW + HALF_HOUR], utc=True),
        "forecast": [120], "intensity_index": ["moderate"],
    })  # fmt: skip
    weather = weather_snapshot(NOW)
    monkeypatch.setattr(
        pipeline.ci, "fetch_official_forecast",
        lambda c, now: official.iloc[0:0] if empty == "official" else official,
    )  # fmt: skip
    monkeypatch.setattr(
        pipeline.wx, "fetch_weather_forecast",
        lambda c, now: weather.iloc[0:0] if empty == "weather" else weather,
    )  # fmt: skip
    with pytest.raises(ValueError, match="empty"):
        pipeline.snapshot_forecasts(con, None, NOW, {"run_id": "r1", "rows_loaded": 0})


def test_snapshots_survive_a_neso_failure(con, monkeypatch):
    official = pd.DataFrame({
        "issued_at": pd.to_datetime([NOW], utc=True),
        "period_from": pd.to_datetime([NOW], utc=True),
        "period_to": pd.to_datetime([NOW + HALF_HOUR], utc=True),
        "forecast": [120], "intensity_index": ["moderate"],
    })  # fmt: skip
    monkeypatch.setattr(pipeline.ci, "fetch_official_forecast", lambda c, now: official)
    monkeypatch.setattr(pipeline.wx, "fetch_weather_forecast", lambda c, now: weather_snapshot(NOW))

    def down(client):
        raise RuntimeError("NESO portal down")

    monkeypatch.setattr(pipeline.neso, "fetch_wind_14d_forecast", down)
    run = {"run_id": "r1", "rows_loaded": 0}
    assert pipeline.snapshot_forecasts(con, None, NOW, run) == 2  # official + weather
    assert any("neso_wind_14d" in w for w in run["warnings"])


def official_snapshot(issued: datetime, hours: float) -> pd.DataFrame:
    periods = pd.date_range(issued, periods=int(hours * 2), freq="30min", tz="UTC")
    return pd.DataFrame({
        "issued_at": pd.Timestamp(issued), "period_from": periods,
        "period_to": periods + HALF_HOUR, "forecast": 120, "intensity_index": "moderate",
    })  # fmt: skip


@pytest.mark.parametrize(("hours", "short"), [(6, True), (23.5, True), (24, False), (48, False)])
def test_snapshot_forecasts_flag_a_short_official_forecast(con, monkeypatch, hours, short):
    # NESO published only ~6 h on 19 Dec 2026: load what came, but say so (check-warnings sees it).
    issued = floor = datetime(2024, 6, 1, 12, 30, tzinfo=UTC)
    monkeypatch.setattr(
        pipeline.ci, "fetch_official_forecast", lambda c, now: official_snapshot(floor, hours)
    )
    monkeypatch.setattr(pipeline.wx, "fetch_weather_forecast", lambda c, now: weather_snapshot(NOW))
    monkeypatch.setattr(pipeline.neso, "fetch_wind_14d_forecast", lambda c: pd.DataFrame())
    run = {"run_id": "r1", "rows_loaded": 0}
    pipeline.snapshot_forecasts(con, None, NOW, run)
    n = con.execute("SELECT count(*) FROM raw.official_forecast_snapshots").fetchone()[0]
    assert n == hours * 2  # loaded either way
    flagged = [w for w in run.get("warnings", []) if w.startswith("official_forecast_short:")]
    assert bool(flagged) == short
    if short:
        assert f"{hours:g} h" in flagged[0] and issued.isoformat()[:10] in flagged[0]


def test_empty_official_forecast_is_a_warning_and_the_run_goes_on(con, monkeypatch):
    # 19 Dec 2026: NESO's fw48h went from ~6 h to empty and every run failed before dbt and the
    # forecast. NESO is only our benchmark, so record it (check-warnings fails if it repeats).
    monkeypatch.setattr(
        pipeline.ci, "fetch_official_forecast", lambda c, now: official_snapshot(NOW, 1).iloc[0:0]
    )
    monkeypatch.setattr(pipeline.wx, "fetch_weather_forecast", lambda c, now: weather_snapshot(NOW))
    monkeypatch.setattr(pipeline.neso, "fetch_wind_14d_forecast", lambda c: pd.DataFrame())
    run = {"run_id": "r1", "rows_loaded": 0}
    pipeline.snapshot_forecasts(con, None, NOW, run)
    assert con.execute("SELECT count(*) FROM raw.official_forecast_snapshots").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM raw.weather_forecast_snapshots").fetchone()[0] == 1
    assert any(w.startswith("official_forecast_short:") and "empty" in w for w in run["warnings"])


@pytest.mark.parametrize(("age_h", "stale"), [(2, False), (6, False), (6.5, True), (50, True)])
def test_stale_national_actuals_are_a_warning(con, age_h, stale):
    # NESO's Carbon Intensity API froze from 19 Dec 2026 18:00 UTC; the run goes on (the forecast
    # drops its actual inputs) but check-warnings turns it red if it lasts.
    last = floor_half_hour(NOW) - pd.Timedelta(hours=age_h)
    upsert(con, "raw.intensity_national", one_period(last), ("period_from",), "r0")
    run = {"run_id": "r1", "rows_loaded": 0}
    pipeline.flag_stale_actuals(con, NOW, run)
    flagged = [w for w in run.get("warnings", []) if w.startswith("actuals_stale:")]
    assert bool(flagged) == stale


def test_no_national_actuals_at_all_is_stale(con):
    run = {"run_id": "r1", "rows_loaded": 0}
    pipeline.flag_stale_actuals(con, NOW, run)
    assert run["warnings"][0].startswith("actuals_stale:")
