"""Player page: block the times that never work, then fine-tune single days."""

from collections.abc import Callable
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session, select

from app.db import commit_with_retry, get_session
from app.deps import require_player, touch
from app.models import AwayRange, BlockRule, Campaign, Player
from app.routes.calendar import feed_url
from app.services.availability import (
    AwayError,
    RuleSpec,
    add_away,
    add_rule,
    describe_away,
    load_availability,
    mark_responded,
    presets,
    toggle_cell,
)
from app.services.grid import GridContext, player_cell, player_grid
from app.services.sessions import describe_session, sessions_in_range, upcoming_sessions
from app.services.slots import campaign_slots, get_slot, span_text
from app.services.timeutil import today_in
from app.templates_setup import templates
from app.viewing import grid_start, paging, viewer_timezone

router = APIRouter(prefix="/c/{public_id}/p/{token}")


def _base(public_id: str, token: str) -> str:
    return f"/c/{public_id}/p/{token}"


def _upcoming(session, campaign, today, avail, slots, viewer_tz) -> list[dict[str, Any]]:
    """The player's "On the calendar" list, flagging sessions they've blocked."""
    slot_by_id = {sl.id: sl for sl in slots}
    return [
        {
            "session": gs,
            "when": describe_session(gs, campaign.timezone, viewer_tz),
            "slot": slot_by_id[gs.slot_id].label,
            "blocked": avail.is_blocked(gs.day, gs.slot_id),
        }
        for gs in upcoming_sessions(session, campaign, today, limit=4)
    ]


def _planner_context(
    request: Request, session: Session, campaign: Campaign, player: Player, start_raw: str | None
) -> dict[str, Any]:
    today = today_in(campaign.timezone)
    start = grid_start(start_raw, today)
    page = paging(start, today)
    avail = load_availability(session, [player.id])[player.id]  # type: ignore[index]
    sessions = sessions_in_range(session, campaign, page["start"], page["end"])
    rules = session.exec(select(BlockRule).where(BlockRule.player_id == player.id).order_by(BlockRule.id)).all()
    aways = session.exec(
        select(AwayRange)
        .where(AwayRange.player_id == player.id, AwayRange.end >= today)
        .order_by(AwayRange.start, AwayRange.id)
    ).all()
    viewer_tz = viewer_timezone(request)
    slots = campaign_slots(session, campaign)
    upcoming = _upcoming(session, campaign, today, avail, slots, viewer_tz)
    active_specs = {RuleSpec.from_row(r) for r in rules}
    return {
        "campaign": campaign,
        "player": player,
        "base": _base(campaign.public_id, player.token),
        "ics_url": feed_url(request, campaign),
        "page": page,
        "weeks": player_grid(GridContext(start, today, slots, campaign.timezone, viewer_tz), avail, sessions),
        "slots": slots,
        "slot_spans": [(sl, span_text(sl, today, campaign.timezone, viewer_tz)) for sl in slots],
        "rules": [(r.id, RuleSpec.from_row(r).describe(slots)) for r in rules],
        "aways": [(a.id, describe_away(a)) for a in aways],
        "today": today,
        # Hide quick picks the player already has as a rule; they come back once it's cancelled.
        "presets": [(key, label) for key, (label, spec) in presets(slots).items() if spec not in active_specs],
        "upcoming": upcoming,
        "viewer_tz": viewer_tz,
    }


def _render_planner(request: Request, ctx: dict[str, Any]) -> HTMLResponse:
    return templates.TemplateResponse(request, "fragments/player_planner.html", ctx)


def _after_change(
    request: Request,
    session: Session,
    campaign: Campaign,
    player: Player,
    start_raw: str | None,
    mutate: Callable[[], object],
) -> Response:
    commit_with_retry(session, mutate)
    session.refresh(player)
    if request.headers.get("HX-Request"):
        ctx = _planner_context(request, session, campaign, player, start_raw)
        ctx["refresh_upcoming"] = True  # the "On the calendar" warnings may have changed too
        return _render_planner(request, ctx)
    suffix = f"?start={start_raw}" if start_raw else ""
    return RedirectResponse(_base(campaign.public_id, player.token) + suffix, status_code=303)


@router.get("", response_class=HTMLResponse)
def player_page(
    public_id: str,
    token: str,
    request: Request,
    start: str | None = None,
    session: Session = Depends(get_session),
) -> HTMLResponse:
    campaign, player = require_player(session, public_id, token)
    if touch(player) | touch(campaign):
        session.add(player)
        session.add(campaign)
        session.commit()
    return templates.TemplateResponse(
        request, "player.html", _planner_context(request, session, campaign, player, start)
    )


@router.post("/cell", response_model=None)
def toggle_cell_route(
    public_id: str,
    token: str,
    request: Request,
    cell: str = Form(...),
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> Response:
    """Flip one slot. ``cell`` is ``YYYY-MM-DD|<slot id>`` (the clicked grid button's value)."""
    campaign, player = require_player(session, public_id, token)
    day_s, _, slot_s = cell.partition("|")
    try:
        the_day = date.fromisoformat(day_s)
        slot_id = int(slot_s)
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad day or time slot") from None
    slot = get_slot(session, campaign, slot_id)
    if slot is None:
        raise HTTPException(status_code=400, detail="Bad day or time slot")
    if the_day < today_in(campaign.timezone):
        raise HTTPException(status_code=400, detail="That day has already passed")
    if not request.headers.get("HX-Request"):
        return _after_change(
            request, session, campaign, player, start, lambda: toggle_cell(session, player, the_day, slot_id)
        )

    # htmx: send back just the tapped button (~1 KB) instead of the whole planner.
    first_response = player.first_saved_at is None
    commit_with_retry(session, lambda: toggle_cell(session, player, the_day, slot_id))
    avail = load_availability(session, [player.id])[player.id]  # type: ignore[index]
    gs = sessions_in_range(session, campaign, the_day, the_day).get((the_day, slot_id))
    cell_vm = player_cell(the_day, slot, avail, gs)
    viewer_tz = viewer_timezone(request)
    cell_vm.span = span_text(slot, the_day, campaign.timezone, viewer_tz)
    today = today_in(campaign.timezone)
    upcoming = _upcoming(session, campaign, today, avail, campaign_slots(session, campaign), viewer_tz)
    return templates.TemplateResponse(
        request,
        "fragments/player_cell.html",
        {
            "cell": cell_vm,
            "base": _base(campaign.public_id, player.token),
            "first_response": first_response,
            "upcoming": upcoming,
        },
    )


@router.post("/rules", response_model=None)
def add_rule_route(
    public_id: str,
    token: str,
    request: Request,
    preset: str = Form(""),
    weekdays: list[str] = Form([]),
    weeks: list[str] = Form([]),
    slots: list[str] = Form([]),
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> Response:
    campaign, player = require_player(session, public_id, token)
    campaign_slot_ids = [sl.id for sl in campaign_slots(session, campaign)]
    if preset:
        quick = presets(campaign_slots(session, campaign))
        if preset not in quick:
            raise HTTPException(status_code=400, detail="Unknown preset")
        spec = quick[preset][1]
    else:
        spec = RuleSpec.from_values(weekdays, weeks, slots, campaign_slot_ids)
        if len(spec.slots) == len(campaign_slot_ids):
            spec = RuleSpec(weekdays=spec.weekdays, weeks=spec.weeks)
            if spec.is_empty:
                raise HTTPException(
                    status_code=400,
                    detail="That would block every time on every day. Add days or weeks to narrow it down.",
                )
    if spec.is_empty:
        raise HTTPException(status_code=400, detail="Pick at least one day, week, or time of day")
    return _after_change(request, session, campaign, player, start, lambda: add_rule(session, player, spec))


@router.post("/rules/{rule_id}/delete", response_model=None)
def delete_rule_route(
    public_id: str,
    token: str,
    rule_id: int,
    request: Request,
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> Response:
    campaign, player = require_player(session, public_id, token)
    rule = session.get(BlockRule, rule_id)
    if rule is None or rule.player_id != player.id:
        raise HTTPException(status_code=404, detail="Rule not found")
    return _after_change(request, session, campaign, player, start, lambda: session.delete(rule))


@router.post("/away", response_model=None)
def add_away_route(
    public_id: str,
    token: str,
    request: Request,
    away_start: str = Form(""),
    away_end: str = Form(""),
    note: str = Form(""),
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> Response:
    """ "I'm away": block every slot from ``away_start`` to ``away_end`` inclusive."""
    campaign, player = require_player(session, public_id, token)
    try:
        first = date.fromisoformat(away_start)
        last = date.fromisoformat(away_end) if away_end else first
    except ValueError:
        raise HTTPException(status_code=400, detail="Pick the dates you're away") from None
    today = today_in(campaign.timezone)
    try:
        return _after_change(
            request,
            session,
            campaign,
            player,
            start,
            lambda: add_away(session, player, first, last, note, today),
        )
    except AwayError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/away/{away_id}/delete", response_model=None)
def delete_away_route(
    public_id: str,
    token: str,
    away_id: int,
    request: Request,
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> Response:
    campaign, player = require_player(session, public_id, token)
    away = session.get(AwayRange, away_id)
    if away is None or away.player_id != player.id:
        raise HTTPException(status_code=404, detail="Not found")
    return _after_change(request, session, campaign, player, start, lambda: session.delete(away))


@router.post("/done", response_model=None)
def mark_done_route(
    public_id: str,
    token: str,
    request: Request,
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> Response:
    """For players who are free whenever: counts them as responded without blocking anything."""
    campaign, player = require_player(session, public_id, token)

    def mutate() -> None:
        mark_responded(player)
        session.add(player)

    return _after_change(request, session, campaign, player, start, mutate)
