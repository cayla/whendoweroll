"""Player page: block the times that never work, then fine-tune single days."""

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session, select

from app.db import get_session
from app.deps import require_player, touch
from app.models import TIME_SLOTS, BlockRule, Campaign, Player, TimeSlot
from app.services.availability import PRESETS, RuleSpec, add_rule, load_availability, mark_responded, toggle_cell
from app.services.grid import player_grid
from app.services.sessions import describe_session, sessions_in_range, slot_label, upcoming_sessions
from app.services.timeutil import today_in
from app.templates_setup import templates, timezone_select_options
from app.viewing import grid_start, paging, viewer_timezone

router = APIRouter(prefix="/c/{public_id}/p/{token}")


def _base(public_id: str, token: str) -> str:
    return f"/c/{public_id}/p/{token}"


def _planner_context(
    request: Request, session: Session, campaign: Campaign, player: Player, start_raw: str | None
) -> dict[str, Any]:
    today = today_in(campaign.timezone)
    start = grid_start(start_raw, today)
    page = paging(start, today)
    avail = load_availability(session, [player.id])[player.id]  # type: ignore[index]
    sessions = sessions_in_range(session, campaign, page["start"], page["end"])
    rules = session.exec(select(BlockRule).where(BlockRule.player_id == player.id).order_by(BlockRule.id)).all()
    viewer_tz = viewer_timezone(request)
    upcoming = [
        {
            "session": gs,
            "when": describe_session(gs, campaign.timezone, viewer_tz),
            "slot": slot_label(gs.slot),
            "blocked": avail.is_blocked(gs.day, TimeSlot(gs.slot)),
        }
        for gs in upcoming_sessions(session, campaign, today, limit=4)
    ]
    return {
        "campaign": campaign,
        "player": player,
        "base": _base(campaign.public_id, player.token),
        "page": page,
        "weeks": player_grid(start, today, avail, sessions),
        "rules": [(r.id, RuleSpec.from_row(r).describe()) for r in rules],
        "presets": [(key, label) for key, (label, _spec) in PRESETS.items()],
        "upcoming": upcoming,
        "viewer_tz": viewer_tz,
    }


def _render_planner(request: Request, ctx: dict[str, Any]) -> HTMLResponse:
    return templates.TemplateResponse(request, "fragments/player_planner.html", ctx)


def _after_change(
    request: Request, session: Session, campaign: Campaign, player: Player, start_raw: str | None
) -> Response:
    session.commit()
    session.refresh(player)
    if request.headers.get("HX-Request"):
        return _render_planner(request, _planner_context(request, session, campaign, player, start_raw))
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
    ctx = _planner_context(request, session, campaign, player, start)
    ctx["timezone_options"] = timezone_select_options()
    return templates.TemplateResponse(request, "player.html", ctx)


@router.post("/cell", response_model=None)
def toggle_cell_route(
    public_id: str,
    token: str,
    request: Request,
    cell: str = Form(...),
    start: str | None = Form(None),
    session: Session = Depends(get_session),
) -> Response:
    """Flip one slot. ``cell`` is ``YYYY-MM-DD|slot`` (the clicked grid button's value)."""
    campaign, player = require_player(session, public_id, token)
    day_s, _, slot_s = cell.partition("|")
    try:
        the_day = date.fromisoformat(day_s)
        the_slot = TimeSlot(slot_s)
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad day or time slot") from None
    if the_day < today_in(campaign.timezone):
        raise HTTPException(status_code=400, detail="That day has already passed")
    toggle_cell(session, player, the_day, the_slot)
    return _after_change(request, session, campaign, player, start)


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
    if preset:
        if preset not in PRESETS:
            raise HTTPException(status_code=400, detail="Unknown preset")
        spec = PRESETS[preset][1]
    else:
        spec = RuleSpec.from_values(weekdays, weeks, slots)
        if len(spec.slots) == len(TIME_SLOTS):
            spec = RuleSpec(weekdays=spec.weekdays, weeks=spec.weeks)
    if spec.is_empty:
        raise HTTPException(status_code=400, detail="Pick at least one day, week, or time of day")
    add_rule(session, player, spec)
    return _after_change(request, session, campaign, player, start)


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
    session.delete(rule)
    return _after_change(request, session, campaign, player, start)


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
    mark_responded(player)
    session.add(player)
    return _after_change(request, session, campaign, player, start)
