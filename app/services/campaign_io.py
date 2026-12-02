"""Create, export, import, and delete campaigns."""

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.deps import ADMIN_KEY_LEN, new_player_token, new_public_id, ordered_players, short_id
from app.models import (
    AwayRange,
    BlockRule,
    Campaign,
    CellOverride,
    DaySlot,
    GameSession,
    Player,
    SessionStatus,
    utcnow,
)
from app.services.availability import RuleSpec, delete_player_data
from app.services.sessions import MAX_DAYS_AHEAD, MAX_HOURS, MIN_HOURS
from app.services.slots import SlotError, add_slot, campaign_slots, create_default_slots
from app.services.timeutil import ensure_utc, is_valid_timezone, parse_hhmm, today_in

EXPORT_FORMAT = "whendoweroll-campaign"
EXPORT_VERSION = 2
MAX_PLAYERS = 40
MAX_NAME = 80


class CampaignError(ValueError):
    """User-facing validation problem (rendered as a 400)."""


def clean_name(raw: str, what: str = "Name") -> str:
    name = " ".join((raw or "").split())
    if not name:
        raise CampaignError(f"{what} is required")
    if len(name) > MAX_NAME:
        raise CampaignError(f"{what} must be {MAX_NAME} characters or fewer")
    return name


def parse_player_names(raw: str) -> list[str]:
    names = [" ".join(line.split()) for line in (raw or "").splitlines()]
    names = [n for n in names if n]
    if len(names) > MAX_PLAYERS:
        raise CampaignError(f"At most {MAX_PLAYERS} players")
    for n in names:
        if len(n) > MAX_NAME:
            raise CampaignError(f"Player names must be {MAX_NAME} characters or fewer")
    return names


def add_player(session: Session, campaign: Campaign, name: str) -> Player:
    existing = ordered_players(session, campaign)
    if len(existing) >= MAX_PLAYERS:
        raise CampaignError(f"At most {MAX_PLAYERS} players")
    player = Player(
        campaign_id=campaign.id,  # type: ignore[arg-type]
        name=clean_name(name, "Player name"),
        token=new_player_token(session, campaign.id),  # type: ignore[arg-type]
        sort_order=max((p.sort_order for p in existing), default=-1) + 1,
    )
    session.add(player)
    session.flush()
    return player


def create_campaign(
    session: Session, *, name: str, timezone: str, player_names: list[str], default_slots: bool = True
) -> Campaign:
    if not is_valid_timezone(timezone):
        raise CampaignError("Unknown timezone")
    campaign = Campaign(
        public_id=new_public_id(session),
        admin_key=short_id(ADMIN_KEY_LEN),
        name=clean_name(name, "Campaign name"),
        timezone=timezone,
        last_used_at=utcnow(),
    )
    session.add(campaign)
    session.flush()
    if default_slots:
        create_default_slots(session, campaign)
    for n in player_names:
        add_player(session, campaign, n)
    return campaign


def delete_player(session: Session, player: Player) -> None:
    delete_player_data(session, player.id)  # type: ignore[arg-type]
    session.delete(player)


def delete_campaign(session: Session, campaign: Campaign) -> None:
    for player in ordered_players(session, campaign):
        delete_player(session, player)
    for gs in session.exec(select(GameSession).where(GameSession.campaign_id == campaign.id)):
        session.delete(gs)
    session.flush()
    for slot in session.exec(select(DaySlot).where(DaySlot.campaign_id == campaign.id)):
        session.delete(slot)
    session.delete(campaign)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def export_campaign(session: Session, campaign: Campaign) -> dict[str, Any]:
    """Everything needed to rebuild the campaign. Links are not included; slots are referenced by name."""
    slots = campaign_slots(session, campaign)
    name_of = {sl.id: sl.label for sl in slots}
    players_out = []
    for p in ordered_players(session, campaign):
        rules = session.exec(select(BlockRule).where(BlockRule.player_id == p.id).order_by(BlockRule.id)).all()
        overrides = session.exec(
            select(CellOverride).where(CellOverride.player_id == p.id).order_by(CellOverride.day, CellOverride.slot_id)
        ).all()
        aways = session.exec(select(AwayRange).where(AwayRange.player_id == p.id).order_by(AwayRange.start)).all()
        players_out.append(
            {
                "name": p.name,
                "responded_at": _iso(p.first_saved_at),
                "rules": [
                    {
                        "weekdays": sorted(spec.weekdays),
                        "weeks": sorted(spec.weeks),
                        "slots": [sl.label for sl in slots if sl.id in spec.slots],
                    }
                    for spec in (RuleSpec.from_row(r) for r in rules)
                ],
                "overrides": [
                    {"day": o.day.isoformat(), "slot": name_of[o.slot_id], "blocked": o.blocked}
                    for o in overrides
                    if o.slot_id in name_of
                ],
                "away": [{"start": a.start.isoformat(), "end": a.end.isoformat(), "note": a.note} for a in aways],
            }
        )
    sessions = session.exec(
        select(GameSession).where(GameSession.campaign_id == campaign.id).order_by(GameSession.day)
    ).all()
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": utcnow().isoformat(),
        "campaign": {
            "name": campaign.name,
            "timezone": campaign.timezone,
            "default_session_hours": campaign.default_session_hours,
        },
        "slots": [{"label": sl.label, "start": sl.start_local, "end": sl.end_local} for sl in slots],
        "players": players_out,
        "sessions": [
            {
                "day": s.day.isoformat(),
                "slot": name_of.get(s.slot_id),
                "start_local": s.start_local,
                "duration_hours": s.duration_hours,
                "status": s.status,
                "note": s.note,
            }
            for s in sessions
        ],
    }


def _req(obj: Any, key: str, kind: type, where: str) -> Any:
    if not isinstance(obj, dict) or not isinstance(obj.get(key), kind):
        raise CampaignError(f"Backup is missing {where}.{key}")
    return obj[key]


def _slot_id(by_name: dict[str, int], value: Any) -> int:
    if not isinstance(value, str) or value.lower() not in by_name:
        raise CampaignError(f"Unknown time of day: {value!r}")
    return by_name[value.lower()]


def _day(value: Any) -> date:
    try:
        return date.fromisoformat(value)
    except TypeError, ValueError:
        raise CampaignError(f"Bad date: {value!r}") from None


def _list(obj: dict, key: str, where: str) -> list:
    value = obj.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise CampaignError(f"Backup has a bad {where}.{key} (expected a list)")
    return value


def import_campaign(session: Session, payload: Any) -> Campaign:
    """Build a brand-new campaign (fresh links) from an export payload.

    Never touches the campaign the file came from: the public id is shared with
    every player, so it is not proof of ownership. Anything malformed becomes a
    ``CampaignError`` (a 400), never a crash.
    """
    try:
        return _import_campaign(session, payload)
    except CampaignError:
        raise
    except (TypeError, ValueError, AttributeError, OverflowError, IntegrityError) as exc:
        raise CampaignError(f"This backup file looks damaged or hand-edited ({exc})") from exc


def _import_campaign(session: Session, payload: Any) -> Campaign:
    if not isinstance(payload, dict) or payload.get("format") != EXPORT_FORMAT:
        raise CampaignError("Not a When Do We Roll backup")
    if payload.get("version") != EXPORT_VERSION:
        raise CampaignError("This backup is from an older version of When Do We Roll and can't be restored")
    c = _req(payload, "campaign", dict, "backup")
    players = _req(payload, "players", list, "backup")
    if len(players) > MAX_PLAYERS:
        raise CampaignError(f"At most {MAX_PLAYERS} players")
    raw_slots = payload.get("slots")
    campaign = create_campaign(
        session,
        name=_req(c, "name", str, "campaign"),
        timezone=_req(c, "timezone", str, "campaign"),
        player_names=[],
        default_slots=not raw_slots,
    )
    try:
        for rs in _list(payload, "slots", "backup"):
            add_slot(session, campaign, _req(rs, "label", str, "slot"), str(rs.get("start")), str(rs.get("end")))
    except SlotError as exc:
        raise CampaignError(str(exc)) from exc
    by_name = {sl.label.lower(): sl.id for sl in campaign_slots(session, campaign)}
    hours = c.get("default_session_hours")
    if isinstance(hours, int | float) and MIN_HOURS <= hours <= MAX_HOURS:
        campaign.default_session_hours = float(hours)

    for raw in players:
        player = add_player(session, campaign, _req(raw, "name", str, "player"))
        if isinstance(raw.get("responded_at"), str):
            try:
                player.first_saved_at = ensure_utc(datetime.fromisoformat(raw["responded_at"]))
            except ValueError:
                player.first_saved_at = utcnow()
        seen_rules: set[RuleSpec] = set()
        for r in _list(raw, "rules", "player"):
            if not isinstance(r, dict):
                continue
            slot_ids = [_slot_id(by_name, name) for name in _list(r, "slots", "rule")]
            spec = RuleSpec.from_values(
                _list(r, "weekdays", "rule"), _list(r, "weeks", "rule"), slot_ids, by_name.values()
            )
            if not spec.is_empty and spec not in seen_rules:  # hand-edited files can repeat a rule
                seen_rules.add(spec)
                session.add(BlockRule(player_id=player.id, **spec.to_columns()))  # type: ignore[arg-type]
        seen: set[tuple[date, int]] = set()
        for o in _list(raw, "overrides", "player"):
            key = (_day(_req(o, "day", str, "override")), _slot_id(by_name, o.get("slot")))
            if key in seen:
                continue
            seen.add(key)
            session.add(CellOverride(player_id=player.id, day=key[0], slot_id=key[1], blocked=bool(o.get("blocked"))))  # type: ignore[arg-type]
        for a in _list(raw, "away", "player"):
            first, last = _day(_req(a, "start", str, "away")), _day(_req(a, "end", str, "away"))
            if last < first:
                raise CampaignError(f"Away range ends before it starts: {first} – {last}")
            note = str(a.get("note") or "")[:60]
            session.add(AwayRange(player_id=player.id, start=first, end=last, note=note))  # type: ignore[arg-type]

    seen_sessions: set[tuple[date, int]] = set()
    latest = today_in(campaign.timezone) + timedelta(days=MAX_DAYS_AHEAD)
    for s in _list(payload, "sessions", "backup"):
        key = (_day(_req(s, "day", str, "session")), _slot_id(by_name, s.get("slot")))
        if key[0] > latest:
            raise CampaignError(f"Session on {key[0]} is more than two years out")
        if key in seen_sessions:
            continue
        seen_sessions.add(key)
        status = SessionStatus.locked if s.get("status") == SessionStatus.locked else SessionStatus.tentative
        hours = s.get("duration_hours")
        if not (isinstance(hours, int | float) and MIN_HOURS <= hours <= MAX_HOURS):
            hours = campaign.default_session_hours
        hm = parse_hhmm(str(s.get("start_local") or "")) or (18, 0)
        session.add(
            GameSession(
                campaign_id=campaign.id,  # type: ignore[arg-type]
                day=key[0],
                slot_id=key[1],
                start_local=f"{hm[0]:02d}:{hm[1]:02d}",
                duration_hours=float(hours),
                status=status,
                note=str(s.get("note") or "")[:200],
            )
        )
    session.add(campaign)
    return campaign
