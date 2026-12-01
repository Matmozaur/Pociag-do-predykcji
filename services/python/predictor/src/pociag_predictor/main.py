"""Entry point: ``uvicorn --factory pociag_predictor.main:build_app``."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI

from pociag_predictor.app import create_app
from pociag_predictor.ml import DelayModel
from pociag_predictor.repository import Repository
from pociag_predictor.tracing import setup_tracing

# model/ beside src/ in a checkout; the image sets MODEL_DIR because the package is installed.
_SOURCE_MODEL_DIR = Path(__file__).resolve().parents[2] / "model"

logger = logging.getLogger("pociag.predictor")


def load_model(directory: Path) -> DelayModel | None:
    """None, with the reason logged, when the artifact cannot be used."""
    try:
        model = DelayModel.load(directory)
    except Exception:
        logger.exception("no delay model, predicting from the delay history")
        return None
    logger.info("delay model %s loaded", model.version)
    return model


def build_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO)
    dsn = os.environ.get("DATABASE_DSN")
    if not dsn:
        raise RuntimeError("DATABASE_DSN is required")
    model = load_model(Path(os.environ.get("MODEL_DIR") or _SOURCE_MODEL_DIR))
    app = create_app(Repository(dsn), model=model)
    setup_tracing(app)
    return app
