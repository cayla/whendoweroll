"""Player page: block the times that never work, then fine-tune single days."""

from collections.abc import Callable
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session, select

from app.db import commit_with_retry, get_session
from app.deps import require_player, touch
from app.models import BlockRule, Campaign, Player
from app.services.availability import RuleSpec, add_rule, load_availability, mark_responded, presets, toggle_cell
from app.services.grid import GridContext, player_cell, player_grid
from app.services.sessions import describe_session, sessions_in_range, upcoming_sessions
from app.services.slots import campaign_slots, get_slot, span_text
from app.services.timeutil import today_in
from app.templates_setup import templates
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
    slots = campaign_slots(session, campaign)
    slot_by_id = {sl.id: sl for sl in slots}
    upcoming = [
        {
            "session": gs,
            "when": describe_session(gs, campaign.timezone, viewer_tz),
            "slot": slot_by_id[gs.slot_id].label,
            "blocked": avail.is_blocked(gs.day, gs.slot_id),
        }
        for gs in upcoming_sessions(session, campaign, today, limit=4)
    ]
    return {
        "campaign": campaign,
        "player": player,
        "base": _base(campaign.public_id, player.token),
        "page": page,
        "weeks": player_grid(GridContext(start, today, slots, campaign.timezone, viewer_tz), avail, sessions),
        "slots": slots,
        "slot_spans": [(sl, span_text(sl, today, campaign.timezone, viewer_tz)) for sl in slots],
        "rules": [(r.id, RuleSpec.from_row(r).describe(slots)) for r in rules],
        "presets": [(key, label) for key, (label, _spec) in presets(slots).items()],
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
    cell_vm.span = span_text(slot, the_day, campaign.timezone, viewer_timezone(request))
    return templates.TemplateResponse(
        request,
        "fragments/player_cell.html",
        {
            "cell": cell_vm,
            "base": _base(campaign.public_id, player.token),
            "first_response": first_response,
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
