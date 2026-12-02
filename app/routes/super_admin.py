"""Instance operator UI: list/delete campaigns, toggle new-campaign creation."""

from dataclasses import dataclass
from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session, col, func, select

from app import settings as settings_module
from app.db import get_session
from app.models import Campaign, Player
from app.services.campaign_io import delete_campaign
from app.services.spam_campaigns import list_spam_candidates
from app.services.timeutil import ensure_utc
from app.super_admin_auth import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    issue_session_token,
    verify_challenge,
    verify_session_token,
)
from app.templates_setup import templates

router = APIRouter(prefix="/internal/super-admin", tags=["super-admin"])


@dataclass(frozen=True)
class SuperAdminCampaignRow:
    """One row for the super-admin campaign table (denormalised for the template)."""

    name: str
    public_id: str
    created_at: datetime
    player_count: int
    responded_count: int
    last_used_at: datetime


def _super_admin_campaign_rows(session: Session) -> list[SuperAdminCampaignRow]:
    """Campaigns with roster counts; ``last_used_at`` falls back to creation time."""
    campaigns = session.exec(select(Campaign).order_by(col(Campaign.created_at).desc())).all()
    counts = {
        int(cid): (int(n), int(r or 0))
        for cid, n, r in session.exec(
            select(Player.campaign_id, func.count(Player.id), func.count(Player.first_saved_at)).group_by(
                Player.campaign_id
            )
        ).all()
    }
    rows: list[SuperAdminCampaignRow] = []
    for c in campaigns:
        if c.id is None:
            continue
        n, responded = counts.get(c.id, (0, 0))
        rows.append(
            SuperAdminCampaignRow(
                name=c.name,
                public_id=c.public_id,
                created_at=c.created_at,
                player_count=n,
                responded_count=responded,
                last_used_at=ensure_utc(c.last_used_at or c.created_at),
            )
        )
    return rows


def _cookie_flags(request: Request) -> dict:
    return {
        "httponly": True,
        "samesite": "lax",
        "secure": request.url.scheme == "https",
        "max_age": SESSION_MAX_AGE_SECONDS,
        "path": "/",
    }


def _redirect_unless_session(request: Request) -> RedirectResponse | None:
    if not verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
        return RedirectResponse(url="/internal/super-admin", status_code=303)
    return None


@router.get("", response_class=HTMLResponse)
def super_admin_page(
    request: Request,
    session: Session = Depends(get_session),
) -> HTMLResponse:
    if not verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
        return templates.TemplateResponse(request, "super_admin_login.html", {"error": None})
    campaigns = _super_admin_campaign_rows(session)
    spam_candidates = list_spam_candidates(session)
    return templates.TemplateResponse(
        request,
        "super_admin.html",
        {
            "campaigns": campaigns,
            "spam_candidates": spam_candidates,
            "new_campaigns_disabled": settings_module.new_campaigns_disabled(),
            "new_campaigns_override": settings_module.new_campaigns_override(),
        },
    )


@router.post("/login", response_class=HTMLResponse, response_model=None)
def super_admin_login(
    request: Request,
    password: str = Form(""),
) -> HTMLResponse | RedirectResponse:
    if verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
        return RedirectResponse(url="/internal/super-admin", status_code=303)
    if not verify_challenge(password):
        return templates.TemplateResponse(
            request,
            "super_admin_login.html",
            {"error": "Incorrect password."},
            status_code=401,
        )
    out = RedirectResponse(url="/internal/super-admin", status_code=303)
    out.set_cookie(SESSION_COOKIE_NAME, issue_session_token(), **_cookie_flags(request))
    return out


@router.post("/logout", response_class=RedirectResponse)
def super_admin_logout() -> RedirectResponse:
    out = RedirectResponse(url="/internal/super-admin", status_code=303)
    out.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return out


@router.post("/campaigns/{public_id}/delete", response_class=RedirectResponse)
def super_admin_delete_campaign(
    public_id: str,
    request: Request,
    session: Session = Depends(get_session),
) -> RedirectResponse:
    guard = _redirect_unless_session(request)
    if guard is not None:
        return guard
    campaign = session.exec(select(Campaign).where(Campaign.public_id == public_id)).first()
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    delete_campaign(session, campaign)
    session.commit()
    return RedirectResponse(url="/internal/super-admin", status_code=303)


@router.post("/cleanup-spam", response_class=RedirectResponse)
def super_admin_cleanup_spam(
    request: Request,
    session: Session = Depends(get_session),
) -> RedirectResponse:
    """Delete campaigns that currently match the spam heuristic (re-queried server-side)."""
    guard = _redirect_unless_session(request)
    if guard is not None:
        return guard
    for candidate in list_spam_candidates(session):
        campaign = session.exec(select(Campaign).where(Campaign.public_id == candidate.public_id)).first()
        if campaign is not None:
            delete_campaign(session, campaign)
    session.commit()
    return RedirectResponse(url="/internal/super-admin", status_code=303)


@router.post("/new-campaigns-override", response_class=RedirectResponse)
def super_admin_set_new_campaigns_override(
    request: Request,
    mode: str = Form(...),
) -> RedirectResponse:
    guard = _redirect_unless_session(request)
    if guard is not None:
        return guard
    raw = (mode or "").strip().lower()
    if raw == "env":
        settings_module.set_new_campaigns_override(None)
    elif raw in ("allow", "enable"):
        settings_module.set_new_campaigns_override(False)
    elif raw in ("block", "disable"):
        settings_module.set_new_campaigns_override(True)
    else:
        raise HTTPException(status_code=400, detail="Invalid mode")
    return RedirectResponse(url="/internal/super-admin", status_code=303)
