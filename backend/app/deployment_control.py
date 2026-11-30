"""Operator-controlled drain gate; no public API can toggle this file."""

import logging
import os
from pathlib import Path

from fastapi import HTTPException

from app.job_store import PERSIST_PATH

logger = logging.getLogger(__name__)


def require_deployments_open() -> None:
    marker = Path(os.environ.get("DEPLOYMENT_DRAIN_FILE", str(PERSIST_PATH.parent / "deployments-paused")))
    try:
        marker.stat()
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.error("Could not check deployment maintenance state: %s", type(exc).__name__)
        raise HTTPException(503, "Deployment availability cannot be checked. No deployment was started.") from None
    raise HTTPException(
        503,
        "New deployments are temporarily paused for maintenance. Existing deployments continue; please try again later.",
        headers={"Retry-After": "60"},
    )
