"""The HTTP API, the contract is specs/openapi/predictor.yml."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Protocol

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from pociag_predictor.ml import DelayModel
from pociag_predictor.model import RANGES
from pociag_predictor.predictor import ModelInputs, predict
from pociag_predictor.tracing import get_tracer

logger = logging.getLogger("pociag.predictor")


class Store(ModelInputs, Protocol):
    def ping(self) -> None: ...

    def close(self) -> None: ...


class PredictRequest(BaseModel):
    train_id: int = Field(ge=1)
    to_station_id: int = Field(ge=1)
    # "date" on the wire; the attribute cannot share its type's name.
    operating_date: date = Field(alias="date")


class RangeProbability(BaseModel):
    range: str
    probability: float


class PredictResponse(BaseModel):
    buckets: list[RangeProbability]
    model_version: str
    is_mock: bool
    # The optional fields are omitted from the answer when None.
    expected_delay_min: float | None = None
    classification_model: str | None = None
    regression_model: str | None = None
    classification_trained_on: date | None = None
    regression_trained_on: date | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def create_app(
    store: Store, clock: Callable[[], datetime] = _utcnow, model: DelayModel | None = None
) -> FastAPI:
    """Without a ``model`` every prediction comes from the delay history."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        store.close()

    app = FastAPI(title="pociag predictor", lifespan=lifespan)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> dict[str, str]:
        try:
            store.ping()
        except Exception:
            logger.warning("not ready: database ping failed", exc_info=True)
            raise HTTPException(status_code=503, detail="database unreachable") from None
        return {"status": "ready"}

    # A plain def: FastAPI runs it in a worker thread, where the blocking query belongs.
    @app.post("/v1/predict-delay", response_model_exclude_none=True)
    def predict_delay(request: PredictRequest) -> PredictResponse:
        with get_tracer().start_as_current_span("delay.predict"):
            prediction = predict(
                store,
                model,
                request.train_id,
                request.to_station_id,
                request.operating_date,
                clock(),
            )
        return PredictResponse(
            buckets=[
                RangeProbability(range=name, probability=p)
                for name, p in zip(RANGES, prediction.probabilities, strict=True)
            ],
            model_version=prediction.model_version,
            is_mock=prediction.is_mock,
            expected_delay_min=prediction.expected_delay_min,
            classification_model=prediction.classification_model,
            regression_model=prediction.regression_model,
            classification_trained_on=prediction.classification_trained_on,
            regression_trained_on=prediction.regression_trained_on,
        )

    return app
