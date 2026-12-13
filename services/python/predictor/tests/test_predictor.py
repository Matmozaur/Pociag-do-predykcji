from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl
import pytest
from fakes import STOPS, FakeStore

from pociag_predictor.features import CLASS_EDGES
from pociag_predictor.main import load_model
from pociag_predictor.ml import DelayModel, undo_undersampling
from pociag_predictor.model import RANGES
from pociag_predictor.predictor import StopRow, Train, predict, request_row, target_stop

MODEL_DIR = Path(__file__).resolve().parents[1] / "model"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
TODAY = date(2026, 11, 29)


@pytest.fixture(scope="module")
def model() -> DelayModel:
    """The artifact the image ships: it must load and fit the code that serves it."""
    return DelayModel.load(MODEL_DIR)


def test_target_stop_describes_the_arrival() -> None:
    stop = target_stop(STOPS, 300)

    assert stop is not None
    assert (stop.station, stop.origin, stop.destination) == ("End", "Origin", "End")
    assert (stop.stop_order, stop.run_stops, stop.minutes_into_run) == (2, 2, 120)


def test_target_stop_rounds_the_minutes_like_the_training_data() -> None:
    half = [STOPS[0], StopRow(4900, "Middle", timedelta(hours=11, seconds=30), None)]

    stop = target_stop(half, 4900)

    assert stop is not None and stop.minutes_into_run == 61


@pytest.mark.parametrize("station_id", [100, 999])  # the origin has no arrival; 999 is not on it
def test_target_stop_without_an_arrival(station_id: int) -> None:
    assert target_stop(STOPS, station_id) is None


@pytest.mark.parametrize(
    ("days_from_today", "horizon", "asof_from_today"),
    [
        (0, 1, -1),  # today, with delays known up to yesterday
        (1, 2, -1),
        (6, 7, -1),
        (14, 7, -1),  # farther than the model was trained for
        (-3, 1, -4),  # never uses delays of the predicted day or later
    ],
)
def test_request_row_horizon(days_from_today: int, horizon: int, asof_from_today: int) -> None:
    stop = target_stop(STOPS, 4900)
    assert stop is not None

    row = request_row(
        Train("IC", "1234", "IC"), stop, TODAY + timedelta(days=days_from_today), TODAY
    )

    assert row["horizon_days"].item() == horizon
    assert row["asof_date"].item() == TODAY + timedelta(days=asof_from_today)
    assert row["service_key"].item() == "IC|1234"
    assert row["route"].item() == "Origin>End"


def test_request_row_of_an_overnight_arrival_uses_the_arrival_date() -> None:
    late = [STOPS[0], StopRow(4900, "Middle", timedelta(days=1, hours=1), None)]
    stop = target_stop(late, 4900)
    assert stop is not None

    row = request_row(Train(None, None, None), stop, TODAY, TODAY)

    assert row["arrival_date"].item() == TODAY + timedelta(days=1)
    assert row["horizon_days"].item() == 2
    assert row["carrier"].item() == "unknown"
    assert row["service_key"].item() == "unknown|Origin>Middle@10:00"


def test_the_model_predicts(model: DelayModel) -> None:
    store = FakeStore(delays=[30])

    prediction = predict(store, model, 3, 4900, TODAY, NOW)

    assert prediction.model_version.startswith("lgbm-")
    assert not prediction.is_mock
    assert len(prediction.probabilities) == len(RANGES)
    assert math.isclose(sum(prediction.probabilities), 1, abs_tol=1e-9)
    assert all(0 <= p <= 1 for p in prediction.probabilities)
    # Delays of the last 28 days up to yesterday; the fallback is not consulted.
    assert store.history_range == (date(2026, 11, 1), date(2026, 11, 28))
    assert store.asked is None
    assert (store.weather_asked is not None) == model.uses_weather
    # The minutes estimate comes with the artifact's regression part.
    metadata = json.loads((MODEL_DIR / "metadata.json").read_text(encoding="utf-8"))
    assert (prediction.expected_delay_min is not None) == ("regression" in metadata)
    # Each answer names the model that gave it.
    assert prediction.classification_model == metadata["classifier"]["name"]
    assert prediction.regression_model == metadata["regression"]["name"]
    # The training date, not the last day of the training data.
    assert str(prediction.classification_trained_on) == metadata["classifier"]["trained_on"]
    assert str(prediction.regression_trained_on) == metadata["regression"]["trained_on"]


@pytest.mark.parametrize("missing", ["train", "stop"])
def test_an_unknown_train_or_stop_is_a_placeholder(model: DelayModel, missing: str) -> None:
    store = FakeStore()
    if missing == "train":
        store.train_row = None
    else:
        store.stop_rows = []

    assert predict(store, model, 3, 4900, TODAY, NOW).is_mock


def test_a_failing_model_falls_back_to_the_history(
    model: DelayModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise TimeoutError("statement timeout")

    store = FakeStore(delays=[0, 30])
    monkeypatch.setattr(store, "station_arrivals", fail)

    prediction = predict(store, model, 3, 4900, TODAY, NOW)

    assert prediction.model_version == "history-7d"
    assert prediction.classification_model is None
    assert prediction.regression_model is None
    assert prediction.classification_trained_on is None
    assert prediction.regression_trained_on is None
    assert prediction.probabilities[RANGES.index("20-40")] == 0.5


def test_an_unusable_artifact_loads_as_no_model(tmp_path: Path) -> None:
    assert load_model(tmp_path) is None


def test_a_model_with_a_regression_part_estimates_minutes(tmp_path: Path) -> None:
    features = ["minutes_into_run", "hour"]
    rng = np.random.default_rng(0)
    x = rng.uniform(0, 100, size=(400, 2))
    delay = x[:, 0] / 2  # 0..50 minutes, growing with the minutes into the run
    params = {"verbosity": -1, "num_leaves": 4, "min_data_in_leaf": 5}

    def train(label: np.ndarray, objective: str) -> lgb.Booster:
        data = lgb.Dataset(x, label=label, feature_name=features)
        return lgb.train({**params, "objective": objective}, data, num_boost_round=20)

    for i, edge in enumerate(CLASS_EDGES):
        train((delay > edge).astype(int), "binary").save_model(tmp_path / f"booster_{i}.txt")
    train(delay, "l1").save_model(tmp_path / "regression.txt")
    classifier = {
        "name": "test classifier",
        "trained_on": "2026-10-02",
        "kind": "ordinal",
        "files": [f"booster_{i}.txt" for i in range(len(CLASS_EDGES))],
    }
    metadata = {
        "version": "lgbm-test",
        "edges": list(CLASS_EDGES),
        "features": features,
        "categories": {},
        "classifier": classifier,
        "regression": {
            "name": "test regression",
            "trained_on": "2026-10-03",
            "file": "regression.txt",
        },
    }
    (tmp_path / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")

    model = DelayModel.load(tmp_path)
    assert (model.classifier_name, model.regression_name) == ("test classifier", "test regression")
    assert model.classifier_trained_on == date(2026, 10, 2)
    assert model.regression_trained_on == date(2026, 10, 3)
    probs, minutes = model.predict(pl.DataFrame({"minutes_into_run": [10.0, 90.0], "hour": [8, 8]}))

    assert probs.shape == (2, len(RANGES))
    assert minutes is not None
    assert minutes[0] < 15
    assert minutes[1] > 35

    # With a quarter of the on-time rows in training, the answer is for the real mix.
    (tmp_path / "metadata.json").write_text(
        json.dumps({**metadata, "classifier": {**classifier, "on_time_kept": 0.25}}),
        encoding="utf-8",
    )
    real, _ = DelayModel.load(tmp_path).predict(
        pl.DataFrame({"minutes_into_run": [10.0, 90.0], "hour": [8, 8]})
    )
    np.testing.assert_allclose(real, undo_undersampling(probs, 0.25))

    # A model without its training day is not loaded.
    undated = {k: v for k, v in classifier.items() if k != "trained_on"}
    (tmp_path / "metadata.json").write_text(
        json.dumps({**metadata, "classifier": undated}), encoding="utf-8"
    )
    assert load_model(tmp_path) is None


def test_undo_undersampling_restores_the_real_shares() -> None:
    # 80 on-time and 20 delayed rows; a quarter of the on-time ones kept: 20 and 20.
    real = undo_undersampling(np.array([[0.5, 0.3, 0.2, 0, 0, 0, 0]]), 0.25)

    np.testing.assert_allclose(real, [[0.8, 0.12, 0.08, 0, 0, 0, 0]])
