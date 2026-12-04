"""Health check for uptime monitors and Fly's proxy."""

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy import text
from sqlmodel import Session

from app.db import get_session

router = APIRouter()


# HEAD is listed explicitly: FastAPI's @router.get doesn't answer HEAD, and some
# monitors (UptimeRobot's free plan) only send HEAD.
@router.api_route("/healthz", methods=["GET", "HEAD"], response_class=PlainTextResponse)
def healthz(session: Session = Depends(get_session)) -> str:
    session.exec(text("SELECT 1"))
    return "ok"
