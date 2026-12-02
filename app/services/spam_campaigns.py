"""Detect SEO/outreach spam campaigns that abuse campaign create as a contact form."""

from dataclasses import dataclass
from datetime import datetime

from sqlmodel import Session, col, func, select

from app.models import Campaign, GameSession, Player

# Pitch text stuffed into player names; real names are short. Names are capped at 80
# characters on create, so anything past 40 is already suspicious.
_LONG_NAME_CHARS = 40
_PREVIEW_CHARS = 400


@dataclass(frozen=True)
class SpamCandidate:
    """One likely-spam campaign for the super-admin cleanup UI."""

    name: str
    public_id: str
    created_at: datetime
    player_count: int
    pitch_preview: str


def _pitch_preview(names: list[str]) -> str:
    joined = "\n".join(names)
    if len(joined) <= _PREVIEW_CHARS:
        return joined
    return joined[:_PREVIEW_CHARS].rstrip() + "…"


def list_spam_candidates(session: Session) -> list[SpamCandidate]:
    """Campaigns where nobody ever responded, nothing was scheduled, and a player name is a paragraph."""
    responded = select(Player.campaign_id).where(col(Player.first_saved_at).is_not(None)).distinct()
    scheduled = select(GameSession.campaign_id).distinct()
    long_names = select(Player.campaign_id).where(func.length(Player.name) > _LONG_NAME_CHARS).distinct()
    campaigns = session.exec(
        select(Campaign)
        .where(col(Campaign.id).not_in(responded))
        .where(col(Campaign.id).not_in(scheduled))
        .where(col(Campaign.id).in_(long_names))
        .order_by(col(Campaign.created_at).desc())
    ).all()

    out: list[SpamCandidate] = []
    for c in campaigns:
        players = session.exec(select(Player).where(Player.campaign_id == c.id).order_by(Player.sort_order)).all()
        out.append(
            SpamCandidate(
                name=c.name,
                public_id=c.public_id,
                created_at=c.created_at,
                player_count=len(players),
                pitch_preview=_pitch_preview([p.name for p in players]),
            )
        )
    return out
