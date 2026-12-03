"""DM page: availability heat map, sessions, roster, settings."""

import json
import re
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session

from app.db import commit_with_retry, get_session
from app.deps import ordered_players, require_admin, touch
from app.models import Campaign, DaySlot, GameSession, SessionStatus
from app.routes.calendar import feed_url
from app.services.availability import load_availability
from app.services.campaign_io import (
    CampaignError,
    add_player,
    clean_name,
    delete_campaign,
    delete_player,
    export_campaign,
)
from app.services.grid import GridContext, dm_grid, suggest_patterns
from app.services.sessions import (
    MAX_HOURS,
    MIN_HOURS,
    check_session_day,
    describe_session,
    sessions_in_range,
    suggested_start,
    upcoming_sessions,
    upsert_session,
)
from app.services.slots import (
    MAX_SLOTS,
    SlotError,
    add_slot,
    campaign_slots,
    get_slot,
    remove_slot,
    span_text,
    update_slot,
)
from app.services.timeutil import is_valid_timezone, today_in
from app.templates_setup import templates
from app.viewing import grid_start, paging, viewer_timezone

router = APIRouter(prefix="/c/{public_id}/admin/{key}")


def _base(campaign: Campaign) -> str:
    return f"/c/{campaign.public_id}/admin/{campaign.admin_key}"


def _back(campaign: Campaign, start: str | None = None, anchor: str = "") -> RedirectResponse:
    suffix = f"?start={start}" if start else ""
    return RedirectResponse(_base(campaign) + suffix + anchor, status_code=303)


def _parse_cell(session: Session, campaign: Campaign, day: str, slot: str) -> tuple[date, DaySlot]:
    try:
        the_day, slot_id = date.fromisoformat(day), int(slot)
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad day or time slot") from None
    the_slot = get_slot(session, campaign, slot_id)
    if the_slot is None:
        raise HTTPException(status_code=400, detail="Bad day or time slot")
    return the_day, the_slot


def _guide_cookie(campaign: Campaign) -> str:
    return f"whendoweroll_guide_{campaign.public_id}"


def _guide_open(request: Request, campaign: Campaign, *, first_visit: bool) -> bool:
    """Open on a brand-new or restored campaign; after that, whatever the DM last left it as."""
    remembered = request.cookies.get(_guide_cookie(campaign))
    if remembered in ("open", "closed"):
        return remembered == "open"
    return first_visit


@router.get("", response_class=HTMLResponse)
def admin_page(
    public_id: str,
    key: str,
    request: Request,
    start: str | None = None,
    new: str | None = None,
    restored: str | None = None,
    session: Session = Depends(get_session),
) -> HTMLResponse:
    campaign = require_admin(session, public_id, key)
    if touch(campaign):
        session.add(campaign)
        session.commit()
    today = today_in(campaign.timezone)
    grid_from = grid_start(start, today)
    page = paging(grid_from, today)
    players = ordered_players(session, campaign)
    avail = load_availability(session, [p.id for p in players])  # type: ignore[misc]
    sessions = sessions_in_range(session, campaign, page["start"], page["end"])
    viewer_tz = viewer_timezone(request)
    base_url = str(request.base_url).rstrip("/")
    slots = campaign_slots(session, campaign)
    slot_by_id = {sl.id: sl for sl in slots}

    upcoming: list[dict[str, Any]] = []
    responded = [p for p in players if p.first_saved_at]
    for gs in upcoming_sessions(session, campaign, today, limit=6):
        out = [p.name for p in responded if avail[p.id].is_blocked(gs.day, gs.slot_id)]  # type: ignore[index]
        upcoming.append(
            {
                "session": gs,
                "when": describe_session(gs, campaign.timezone, viewer_tz),
                "slot": slot_by_id[gs.slot_id].label,
                "out": out,
            }
        )

    ctx: dict[str, Any] = {
        "campaign": campaign,
        "base": _base(campaign),
        "base_url": base_url,
        "ics_url": feed_url(request, campaign),
        "page": page,
        "weeks": dm_grid(GridContext(grid_from, today, slots, campaign.timezone, viewer_tz), players, avail, sessions),
        "slots": slots,
        "slot_spans": [(sl, span_text(sl, today, campaign.timezone, viewer_tz)) for sl in slots],
        "max_slots": MAX_SLOTS,
        "players": players,
        "responded_count": len(responded),
        "patterns": suggest_patterns(players, avail, slots, today),
        "upcoming": upcoming,
        "viewer_tz": viewer_tz,
        "just_created": bool(new),
        "just_restored": bool(restored),
        "guide_open": _guide_open(request, campaign, first_visit=bool(new or restored)),
        "guide_cookie": _guide_cookie(campaign),
        "min_hours": MIN_HOURS,
        "max_hours": MAX_HOURS,
    }
    return templates.TemplateResponse(request, "admin.html", ctx)


@router.get("/cell", response_class=HTMLResponse)
def cell_detail(
    public_id: str,
    key: str,
    request: Request,
    day: str,
    slot: str,
    start: str | None = None,
    session: Session = Depends(get_session),
) -> HTMLResponse:
    """Dialog body: who's out for one slot, plus pencil-in / lock-in controls."""
    campaign = require_admin(session, public_id, key)
    the_day, the_slot = _parse_cell(session, campaign, day, slot)
    players = ordered_players(session, campaign)
    avail = load_availability(session, [p.id for p in players])  # type: ignore[misc]
    responded = [p for p in players if p.first_saved_at]
    out_players = [p for p in responded if avail[p.id].is_blocked(the_day, the_slot.id)]  # type: ignore[index]
    out = [p.name for p in out_players]
    out_labels = [f"{p.name} (away)" if avail[p.id].is_away(the_day) else p.name for p in out_players]  # type: ignore[index]
    out_ids = {p.id for p in out_players}
    free = [p.name for p in responded if p.id not in out_ids]
    waiting = [p.name for p in players if not p.first_saved_at]
    existing = sessions_in_range(session, campaign, the_day, the_day).get((the_day, the_slot.id))
    return templates.TemplateResponse(
        request,
        "fragments/admin_cell.html",
        {
            "campaign": campaign,
            "base": _base(campaign),
            "day": the_day,
            "slot": the_slot,
            "span": span_text(the_slot, the_day, campaign.timezone, viewer_timezone(request)),
            "start": start,
            "out": out_labels,
            "free": free,
            "waiting": waiting,
            "existing": existing,
            "is_past": the_day < today_in(campaign.timezone),
            "start_local": existing.start_local if existing else suggested_start(session, campaign, the_slot),
            "duration_hours": existing.duration_hours if existing else campaign.default_session_hours,
            "note": existing.note if existing else _default_note(out),
            "min_hours": MIN_HOURS,
            "max_hours": MAX_HOURS,
        },
    )


def _default_note(out: list[str]) -> str:
    """Prefill for the session note when someone will be missing."""
    if not out:
        return ""
    names = " & ".join(out) if len(out) <= 2 else ", ".join(out[:-1]) + " & " + out[-1]
    return f"OK that {names} {'is' if len(out) == 1 else 'are'} out"


@router.post("/sessions", response_class=RedirectResponse)
def save_session(
    public_id: str,
    key: str,
    day: str = Form(...),
    slot: str = Form(...),
    start_local: str = Form(...),
    duration_hours: float = Form(...),
    status: str = Form(...),
    note: str = Form(""),
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    the_day, the_slot = _parse_cell(session, campaign, day, slot)
    try:
        check_session_day(the_day, today_in(campaign.timezone))
        the_status = SessionStatus(status)
        commit_with_retry(
            session,
            lambda: upsert_session(
                session,
                campaign,
                day=the_day,
                slot=the_slot,
                start_local=start_local,
                duration_hours=duration_hours,
                status=the_status,
                note=note,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _back(campaign, start, "#sessions")


@router.post("/sessions/{session_id}/delete", response_class=RedirectResponse)
def delete_session(
    public_id: str,
    key: str,
    session_id: int,
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    gs = session.get(GameSession, session_id)
    if gs is None or gs.campaign_id != campaign.id:
        raise HTTPException(status_code=404, detail="Session not found")
    session.delete(gs)
    session.commit()
    return _back(campaign, start, "#sessions")


@router.post("/slots", response_class=RedirectResponse)
def add_slot_route(
    public_id: str,
    key: str,
    label: str = Form(""),
    start_local: str = Form(...),
    end_local: str = Form(...),
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    try:
        add_slot(session, campaign, label, start_local, end_local)
    except SlotError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    return _back(campaign, anchor="#times")


def _slot_or_404(session: Session, campaign: Campaign, slot_id: int) -> DaySlot:
    slot = get_slot(session, campaign, slot_id)
    if slot is None:
        raise HTTPException(status_code=404, detail="Time of day not found")
    return slot


@router.post("/slots/{slot_id}", response_class=RedirectResponse)
def update_slot_route(
    public_id: str,
    key: str,
    slot_id: int,
    label: str = Form(""),
    start_local: str = Form(...),
    end_local: str = Form(...),
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    try:
        update_slot(session, campaign, _slot_or_404(session, campaign, slot_id), label, start_local, end_local)
    except SlotError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    return _back(campaign, anchor="#times")


@router.post("/slots/{slot_id}/delete", response_class=RedirectResponse)
def remove_slot_route(
    public_id: str,
    key: str,
    slot_id: int,
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    try:
        remove_slot(session, campaign, _slot_or_404(session, campaign, slot_id), today_in(campaign.timezone))
    except SlotError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    return _back(campaign, anchor="#times")


@router.post("/players", response_class=RedirectResponse)
def add_player_route(
    public_id: str,
    key: str,
    name: str = Form(...),
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    try:
        add_player(session, campaign, name)
    except CampaignError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    return _back(campaign, anchor="#players")


@router.post("/players/{player_id}/delete", response_class=RedirectResponse)
def delete_player_route(
    public_id: str,
    key: str,
    player_id: int,
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    player = next((p for p in ordered_players(session, campaign) if p.id == player_id), None)
    if player is None:
        raise HTTPException(status_code=404, detail="Player not found")
    delete_player(session, player)
    session.commit()
    return _back(campaign, anchor="#players")


@router.post("/settings", response_class=RedirectResponse)
def save_settings(
    public_id: str,
    key: str,
    name: str = Form(...),
    timezone: str = Form(...),
    default_session_hours: float = Form(...),
    session: Session = Depends(get_session),
) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    if not is_valid_timezone(timezone.strip()):
        raise HTTPException(status_code=400, detail="Unknown timezone")
    if not (MIN_HOURS <= default_session_hours <= MAX_HOURS):
        raise HTTPException(status_code=400, detail="Session length out of range")
    try:
        campaign.name = clean_name(name, "Campaign name")
    except CampaignError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    campaign.timezone = timezone.strip()
    campaign.default_session_hours = default_session_hours
    session.add(campaign)
    session.commit()
    return _back(campaign, anchor="#settings")


@router.get("/export.json")
def export_route(public_id: str, key: str, session: Session = Depends(get_session)) -> Response:
    campaign = require_admin(session, public_id, key)
    stub = re.sub(r"[^a-z0-9]+", "-", campaign.name.lower()).strip("-")[:40] or "campaign"
    return Response(
        content=json.dumps(export_campaign(session, campaign), indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="whendoweroll-{stub}.json"'},
    )


@router.post("/delete", response_class=RedirectResponse)
def delete_campaign_route(public_id: str, key: str, session: Session = Depends(get_session)) -> RedirectResponse:
    campaign = require_admin(session, public_id, key)
    delete_campaign(session, campaign)
    session.commit()
    return RedirectResponse("/", status_code=303)
