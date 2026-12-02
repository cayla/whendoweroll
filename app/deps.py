"""Resolve link segments to rows, mint short link ids, and track last use.

Links are the only credential. Player links are shown in plain text on the DM
page; the admin key is the one thing a DM should keep to themselves.
"""

import secrets
from datetime import timedelta

from fastapi import HTTPException
from sqlmodel import Session, select

from app.models import Campaign, Player, utcnow
from app.services.timeutil import ensure_utc

_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o/1/l/i
PUBLIC_ID_LEN = 10
ADMIN_KEY_LEN = 12
PLAYER_TOKEN_LEN = 8
TOUCH_INTERVAL = timedelta(hours=1)


def short_id(length: int) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def new_public_id(session: Session) -> str:
    while True:
        candidate = short_id(PUBLIC_ID_LEN)
        if session.exec(select(Campaign.id).where(Campaign.public_id == candidate)).first() is None:
            return candidate


def new_player_token(session: Session, campaign_id: int) -> str:
    while True:
        candidate = short_id(PLAYER_TOKEN_LEN)
        clash = session.exec(
            select(Player.id).where(Player.campaign_id == campaign_id, Player.token == candidate)
        ).first()
        if clash is None:
            return candidate


def touch(row: Campaign | Player) -> bool:
    """Bump ``last_used_at`` at most once per ``TOUCH_INTERVAL``. Returns True if changed."""
    now = utcnow()
    if row.last_used_at is not None and now - ensure_utc(row.last_used_at) < TOUCH_INTERVAL:
        return False
    row.last_used_at = now
    return True


def get_campaign_or_404(session: Session, public_id: str) -> Campaign:
    campaign = session.exec(select(Campaign).where(Campaign.public_id == public_id)).first()
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return campaign


def require_admin(session: Session, public_id: str, key: str) -> Campaign:
    campaign = get_campaign_or_404(session, public_id)
    if not secrets.compare_digest(campaign.admin_key, key):
        raise HTTPException(status_code=404, detail="Campaign not found")
    return campaign


def require_player(session: Session, public_id: str, token: str) -> tuple[Campaign, Player]:
    campaign = get_campaign_or_404(session, public_id)
    player = session.exec(select(Player).where(Player.campaign_id == campaign.id, Player.token == token)).first()
    if player is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return campaign, player


def ordered_players(session: Session, campaign: Campaign) -> list[Player]:
    return list(
        session.exec(select(Player).where(Player.campaign_id == campaign.id).order_by(Player.sort_order, Player.id))
    )
