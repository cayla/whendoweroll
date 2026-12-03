"""The campaign's calendar feed."""

from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlmodel import Session

from app.db import get_session
from app.deps import get_campaign_or_404
from app.models import Campaign, SessionStatus
from app.services.ical import IcsEvent, build_ics, placeholder_event
from app.services.sessions import session_end, session_start, upcoming_sessions
from app.services.timeutil import today_in

router = APIRouter()

FEED_HISTORY = timedelta(days=90)


def feed_url(request: Request, campaign: Campaign) -> str:
    """Absolute URL of the campaign's feed, for the "Add it to your calendar" block."""
    return f"{str(request.base_url).rstrip('/')}/c/{campaign.public_id}/calendar.ics"


@router.get("/c/{public_id}/calendar.ics")
def calendar_feed(public_id: str, session: Session = Depends(get_session)) -> Response:
    """Penciled-in (TENTATIVE) and locked (CONFIRMED) sessions, upcoming plus the last ~90 days.

    Past sessions stay in the feed so subscribed calendars keep the history instead of
    deleting events once their day passes.
    """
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
        for gs in upcoming_sessions(session, campaign, today_in(campaign.timezone) - FEED_HISTORY)
    ]
    body = build_ics(events or [placeholder_event(campaign.public_id, campaign.name)])
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="calendar.ics"'},
    )
