"""Public campaign page and the calendar feed."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlmodel import Session

from app.db import get_session
from app.deps import get_campaign_or_404
from app.models import SessionStatus
from app.services.ical import IcsEvent, build_ics, placeholder_event
from app.services.sessions import describe_session, session_end, session_start, slot_label, upcoming_sessions
from app.services.timeutil import today_in
from app.templates_setup import templates
from app.viewing import viewer_timezone

router = APIRouter()


@router.get("/c/{public_id}", response_class=HTMLResponse)
def public_home(public_id: str, request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    campaign = get_campaign_or_404(session, public_id)
    viewer_tz = viewer_timezone(request)
    upcoming = [
        {"session": gs, "when": describe_session(gs, campaign.timezone, viewer_tz), "slot": slot_label(gs.slot)}
        for gs in upcoming_sessions(session, campaign, today_in(campaign.timezone), limit=4)
    ]
    return templates.TemplateResponse(
        request,
        "public.html",
        {
            "campaign": campaign,
            "next": upcoming[0] if upcoming else None,
            "later": upcoming[1:],
            "ics_url": f"{str(request.base_url).rstrip('/')}/c/{campaign.public_id}/calendar.ics",
            "viewer_tz": viewer_tz,
        },
    )


@router.get("/c/{public_id}/calendar.ics")
def calendar_feed(public_id: str, session: Session = Depends(get_session)) -> Response:
    """Every upcoming penciled-in (TENTATIVE) and locked (CONFIRMED) session."""
    campaign = get_campaign_or_404(session, public_id)
    events = [
        IcsEvent(
            uid=f"{campaign.public_id}-{gs.id}@whendoweroll.com",
            start=session_start(gs, campaign.timezone),
            end=session_end(gs, campaign.timezone),
            summary=campaign.name if gs.status == SessionStatus.locked else f"{campaign.name} (tentative)",
            description=gs.note,
            status="CONFIRMED" if gs.status == SessionStatus.locked else "TENTATIVE",
        )
        for gs in upcoming_sessions(session, campaign, today_in(campaign.timezone))
    ]
    body = build_ics(events or [placeholder_event(campaign.public_id, campaign.name)])
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="calendar.ics"'},
    )
