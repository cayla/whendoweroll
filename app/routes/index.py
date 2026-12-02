"""Landing page, campaign creation, restore, and the viewer-timezone override."""

import json
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session

from app.db import get_session
from app.services.campaign_io import CampaignError, create_campaign, import_campaign, parse_player_names
from app.services.timeutil import is_valid_timezone
from app.settings import new_campaigns_disabled
from app.templates_setup import templates, timezone_select_options
from app.viewing import AUTO, safe_next, set_viewer_timezone, use_browser_timezone

router = APIRouter()

_MAX_IMPORT_BYTES = 2 * 1024 * 1024
_FALLBACK_TZ = "America/New_York"


def _landing_context(*, disabled: bool) -> dict[str, Any]:
    return {
        "timezone_options": timezone_select_options(),
        "default_tz": _FALLBACK_TZ,
        "new_campaigns_disabled": disabled,
    }


def _blocked(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html", _landing_context(disabled=True), status_code=403)


def _admin_redirect(public_id: str, admin_key: str, flag: str) -> RedirectResponse:
    return RedirectResponse(f"/c/{public_id}/admin/{admin_key}?{flag}=1", status_code=303)


@router.get("/", response_class=HTMLResponse)
def landing(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html", _landing_context(disabled=new_campaigns_disabled()))


@router.post("/", response_model=None)
def create_campaign_route(
    request: Request,
    name: str = Form(...),
    timezone: str = Form(...),
    player_names: str = Form(""),
    session: Session = Depends(get_session),
) -> HTMLResponse | RedirectResponse:
    if new_campaigns_disabled():
        return _blocked(request)
    try:
        campaign = create_campaign(
            session, name=name, timezone=timezone.strip(), player_names=parse_player_names(player_names)
        )
    except CampaignError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    return _admin_redirect(campaign.public_id, campaign.admin_key, "new")


@router.post("/import", response_model=None)
async def import_campaign_route(
    request: Request,
    backup: UploadFile = File(...),
    session: Session = Depends(get_session),
) -> HTMLResponse | RedirectResponse:
    """Restore an exported JSON file into a brand-new campaign with fresh links."""
    if new_campaigns_disabled():
        return _blocked(request)
    raw = await backup.read(_MAX_IMPORT_BYTES + 1)
    if not raw:
        raise HTTPException(status_code=400, detail="No file uploaded")
    if len(raw) > _MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="Backup file is too large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Backup must be a JSON file") from None
    try:
        campaign = import_campaign(session, payload)
    except CampaignError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    return _admin_redirect(campaign.public_id, campaign.admin_key, "restored")


@router.post("/viewer-timezone", response_class=RedirectResponse)
def set_viewer_timezone_route(timezone: str = Form(...), next: str = Form("/")) -> RedirectResponse:
    tz = timezone.strip()
    resp = RedirectResponse(safe_next(next), status_code=303)
    if tz == AUTO:
        use_browser_timezone(resp)
        return resp
    if not is_valid_timezone(tz):
        raise HTTPException(status_code=400, detail="Unknown timezone")
    set_viewer_timezone(resp, tz)
    return resp
