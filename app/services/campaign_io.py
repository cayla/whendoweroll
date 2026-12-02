"""Create, export, import, and delete campaigns."""

from datetime import date, datetime
from typing import Any

from sqlmodel import Session, select

from app.deps import ADMIN_KEY_LEN, new_player_token, new_public_id, ordered_players, short_id
from app.models import BlockRule, Campaign, CellOverride, GameSession, Player, SessionStatus, TimeSlot, utcnow
from app.services.availability import RuleSpec, delete_player_data
from app.services.timeutil import is_valid_timezone, parse_hhmm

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
    count = len(ordered_players(session, campaign))
    if count >= MAX_PLAYERS:
        raise CampaignError(f"At most {MAX_PLAYERS} players")
    player = Player(
        campaign_id=campaign.id,  # type: ignore[arg-type]
        name=clean_name(name, "Player name"),
        token=new_player_token(session, campaign.id),  # type: ignore[arg-type]
        sort_order=count,
    )
    session.add(player)
    session.flush()
    return player


def create_campaign(session: Session, *, name: str, timezone: str, player_names: list[str]) -> Campaign:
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
    session.delete(campaign)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def export_campaign(session: Session, campaign: Campaign) -> dict[str, Any]:
    """Everything needed to rebuild the campaign. Links are not included."""
    players_out = []
    for p in ordered_players(session, campaign):
        rules = session.exec(select(BlockRule).where(BlockRule.player_id == p.id).order_by(BlockRule.id)).all()
        overrides = session.exec(
            select(CellOverride).where(CellOverride.player_id == p.id).order_by(CellOverride.day, CellOverride.slot)
        ).all()
        players_out.append(
            {
                "name": p.name,
                "responded_at": _iso(p.first_saved_at),
                "rules": [
                    {
                        "weekdays": sorted(spec.weekdays),
                        "weeks": sorted(spec.weeks),
                        "slots": [s.value for s in spec.slots],
                    }
                    for spec in (RuleSpec.from_row(r) for r in rules)
                ],
                "overrides": [{"day": o.day.isoformat(), "slot": o.slot, "blocked": o.blocked} for o in overrides],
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
        "players": players_out,
        "sessions": [
            {
                "day": s.day.isoformat(),
                "slot": s.slot,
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


def _slot(value: Any) -> TimeSlot:
    try:
        return TimeSlot(value)
    except ValueError as exc:
        raise CampaignError(f"Unknown time slot: {value!r}") from exc


def _day(value: Any) -> date:
    try:
        return date.fromisoformat(value)
    except TypeError, ValueError:
        raise CampaignError(f"Bad date: {value!r}") from None


def import_campaign(session: Session, payload: Any) -> Campaign:
    """Build a brand-new campaign (fresh links) from an export payload.

    Never touches the campaign the file came from: the public id is shared with
    every player, so it is not proof of ownership.
    """
    if not isinstance(payload, dict) or payload.get("format") != EXPORT_FORMAT:
        raise CampaignError("Not a When Do We Roll backup")
    if payload.get("version") != EXPORT_VERSION:
        raise CampaignError("This backup is from an older version of When Do We Roll and can't be restored")
    c = _req(payload, "campaign", dict, "backup")
    players = _req(payload, "players", list, "backup")
    if len(players) > MAX_PLAYERS:
        raise CampaignError(f"At most {MAX_PLAYERS} players")
    campaign = create_campaign(
        session,
        name=_req(c, "name", str, "campaign"),
        timezone=_req(c, "timezone", str, "campaign"),
        player_names=[],
    )
    hours = c.get("default_session_hours")
    if isinstance(hours, int | float) and 0.5 <= hours <= 16:
        campaign.default_session_hours = float(hours)

    for raw in players:
        player = add_player(session, campaign, _req(raw, "name", str, "player"))
        if isinstance(raw.get("responded_at"), str):
            try:
                player.first_saved_at = datetime.fromisoformat(raw["responded_at"])
            except ValueError:
                player.first_saved_at = utcnow()
        for r in raw.get("rules") or []:
            if not isinstance(r, dict):
                continue
            spec = RuleSpec.from_values(r.get("weekdays") or [], r.get("weeks") or [], r.get("slots") or [])
            if not spec.is_empty:
                session.add(BlockRule(player_id=player.id, **spec.to_columns()))  # type: ignore[arg-type]
        seen: set[tuple[date, TimeSlot]] = set()
        for o in raw.get("overrides") or []:
            key = (_day(_req(o, "day", str, "override")), _slot(o.get("slot")))
            if key in seen:
                continue
            seen.add(key)
            session.add(CellOverride(player_id=player.id, day=key[0], slot=key[1], blocked=bool(o.get("blocked"))))  # type: ignore[arg-type]

    seen_sessions: set[tuple[date, TimeSlot]] = set()
    for s in payload.get("sessions") or []:
        key = (_day(_req(s, "day", str, "session")), _slot(s.get("slot")))
        if key in seen_sessions:
            continue
        seen_sessions.add(key)
        status = SessionStatus.locked if s.get("status") == SessionStatus.locked else SessionStatus.tentative
        hours = s.get("duration_hours")
        hm = parse_hhmm(str(s.get("start_local") or "")) or (18, 0)
        session.add(
            GameSession(
                campaign_id=campaign.id,  # type: ignore[arg-type]
                day=key[0],
                slot=key[1],
                start_local=f"{hm[0]:02d}:{hm[1]:02d}",
                duration_hours=float(hours) if isinstance(hours, int | float) else campaign.default_session_hours,
                status=status,
                note=str(s.get("note") or "")[:200],
            )
        )
    session.add(campaign)
    return campaign
