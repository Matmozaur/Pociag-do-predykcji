"""The trained delay model: encoding its inputs and turning its output into class probabilities.

The artifact directory (exported by research/model_training.py) holds metadata.json and the
LightGBM text files it names. Two models on the same features have their own entry there:
"classifier" (the ranges) lists its files, six "delay over <edge>" boosters (kind "ordinal") or
one "multiclass" booster; the optional "regression" names one L1 regression booster, whose
output is the delay estimate in minutes. Both entries carry "trained_on", the day that model was
trained; an artifact without it is not loaded. The classifier's "on_time_kept" is the share of the
first range's rows it learned from, if it was undersampled: the probabilities are converted back
to the real mix with it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import numpy.typing as npt
import polars as pl

from pociag_predictor.features import CLASS_EDGES

Matrix = npt.NDArray[np.float64]
Categories = Mapping[str, Mapping[str, int]]
_MIN_PROBABILITY = 1e-6


def encode(
    frame: pl.DataFrame, columns: Sequence[str], categories: Categories
) -> npt.NDArray[np.float32]:
    """Float32 matrix; categories unseen in training and nulls become missing."""
    return frame.select(
        pl.col(c)
        .replace_strict(dict(categories[c]), default=None, return_dtype=pl.Int32)
        .cast(pl.Float32)
        if c in categories
        else pl.col(c).cast(pl.Float32)
        for c in columns
    ).to_numpy()


def class_probabilities(exceed: Matrix) -> Matrix:
    """(n, 6) probabilities of exceeding each edge -> (n, 7) class probabilities.

    The thresholds are forced to be non-increasing and every class keeps a tiny probability.
    """
    exceed = np.minimum.accumulate(np.clip(exceed, 0.0, 1.0), axis=1)
    full = np.column_stack([np.ones(len(exceed)), exceed, np.zeros(len(exceed))])
    probs = np.clip(full[:, :-1] - full[:, 1:], _MIN_PROBABILITY, None)
    return np.asarray(probs / probs.sum(axis=1, keepdims=True), dtype=np.float64)


def exceedance(probs: Matrix) -> Matrix:
    """(n, 7) class probabilities -> (n, 6) probabilities of exceeding each edge."""
    return np.asarray(np.cumsum(probs[:, ::-1], axis=1)[:, ::-1][:, 1:], dtype=np.float64)


def calibrate(probs: Matrix, calibration: Sequence[Mapping[str, Sequence[float]]]) -> Matrix:
    """Maps each threshold through its curve: points (x, y), linear in between, flat outside."""
    exceed = exceedance(probs)
    mapped = np.column_stack(
        [np.interp(exceed[:, k], curve["x"], curve["y"]) for k, curve in enumerate(calibration)]
    )
    return class_probabilities(mapped)


def undo_undersampling(probs: Matrix, kept: float) -> Matrix:
    """Probabilities for the real mix of delays, from a model that learned from only the share
    ``kept`` of the rows in the first range."""
    real = np.array(probs, dtype=np.float64)
    real[:, 0] /= kept
    return np.asarray(real / real.sum(axis=1, keepdims=True), dtype=np.float64)


def raw_probabilities(
    kind: str, boosters: Sequence[lgb.Booster], x: npt.NDArray[np.float32], threads: int = 0
) -> Matrix:
    """Class probabilities of the boosters, before calibration."""
    outputs = [np.asarray(b.predict(x, num_threads=threads), dtype=np.float64) for b in boosters]
    if kind == "multiclass":
        probs = np.clip(outputs[0], _MIN_PROBABILITY, None)
        return np.asarray(probs / probs.sum(axis=1, keepdims=True), dtype=np.float64)
    return class_probabilities(np.column_stack(outputs))


class DelayModel:
    """A saved model, ready to predict from the frame `features.build_features` returns."""

    def __init__(
        self,
        metadata: Mapping[str, Any],
        boosters: Sequence[lgb.Booster],
        regression: lgb.Booster | None = None,
    ) -> None:
        classifier = metadata["classifier"]
        self.version = str(metadata["version"])
        self.classifier_name = str(classifier["name"])
        self.regression_name = str(metadata["regression"]["name"]) if regression else None
        self.classifier_trained_on = date.fromisoformat(classifier["trained_on"])
        self.regression_trained_on = (
            date.fromisoformat(metadata["regression"]["trained_on"]) if regression else None
        )
        self.kind = str(classifier["kind"])
        self.features: list[str] = list(metadata["features"])
        self.categories: Categories = metadata["categories"]
        self.calibration: list[dict[str, list[float]]] | None = classifier.get("calibration")
        self.on_time_kept = float(classifier.get("on_time_kept", 1.0))
        if not 0 < self.on_time_kept <= 1:
            raise ValueError(f"on_time_kept {self.on_time_kept} is not a share of rows")
        expected = 1 if self.kind == "multiclass" else len(CLASS_EDGES)
        if list(metadata["edges"]) != list(CLASS_EDGES):
            raise ValueError(f"model edges {metadata['edges']} differ from {CLASS_EDGES}")
        if len(boosters) != expected:
            raise ValueError(f"{self.kind} model needs {expected} boosters, got {len(boosters)}")
        for booster in [*boosters, *([regression] if regression else [])]:
            if booster.feature_name() != self.features:
                raise ValueError("booster features differ from the metadata")
        self._boosters = list(boosters)
        self._regression = regression

    @classmethod
    def load(cls, directory: Path) -> DelayModel:
        metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
        files = [directory / name for name in metadata["classifier"]["files"]]
        regression = metadata.get("regression")
        return cls(
            metadata,
            [lgb.Booster(model_file=str(f)) for f in files],
            lgb.Booster(model_file=str(directory / regression["file"])) if regression else None,
        )

    @property
    def uses_weather(self) -> bool:
        return any(name.startswith("w_") for name in self.features)

    def predict(self, featured: pl.DataFrame) -> tuple[Matrix, npt.NDArray[np.float64] | None]:
        """(n, 7) class probabilities, and the (n,) delay estimates in minutes when the model has
        a regression part. A feature column that is absent counts as missing."""
        missing = [c for c in self.features if c not in featured.columns]
        if any(not c.startswith("w_") for c in missing):
            raise ValueError(f"missing features: {missing}")
        frame = featured.with_columns(pl.lit(None, dtype=pl.Float32).alias(c) for c in missing)
        x = encode(frame, self.features, self.categories)
        # One thread: a request predicts a single row, and requests already run in parallel.
        probs = raw_probabilities(self.kind, self._boosters, x, threads=1)
        if self.on_time_kept < 1:
            probs = undo_undersampling(probs, self.on_time_kept)
        if self.calibration:
            probs = calibrate(probs, self.calibration)
        if self._regression is None:
            return probs, None
        minutes = np.asarray(self._regression.predict(x, num_threads=1), dtype=np.float64)
        return probs, minutes
