"""Shared helpers for route/integration tests."""

import re
from typing import NamedTuple

from httpx import Response


class CreatedCampaign(NamedTuple):
    public_id: str
    admin_key: str
    player_tokens: list[str]
    slots: dict[str, int]  # lower-cased label -> DaySlot id

    def slot(self, label: str) -> int:
        return self.slots[label.lower()]

    @property
    def admin(self) -> str:
        return f"/c/{self.public_id}/admin/{self.admin_key}"

    def player(self, i: int = 0) -> str:
        return f"/c/{self.public_id}/p/{self.player_tokens[i]}"


def post_create_campaign(
    client,
    *,
    name: str = "Test",
    timezone: str = "America/New_York",
    player_names: str | list[str] = "Alice\nBob",
) -> Response:
    if isinstance(player_names, list):
        player_names = "\n".join(player_names)
    return client.post(
        "/",
        data={"name": name, "timezone": timezone, "player_names": player_names},
        follow_redirects=False,
    )


def create_campaign_via_form(client, **kwargs) -> CreatedCampaign:
    """Create a campaign and read the DM + player links off the DM page."""
    r = post_create_campaign(client, **kwargs)
    assert r.status_code == 303, r.text
    m = re.match(r"/c/(\w+)/admin/(\w+)", r.headers["location"])
    assert m
    public_id, key = m.group(1), m.group(2)
    page = client.get(r.headers["location"])
    assert page.status_code == 200
    tokens = list(dict.fromkeys(re.findall(rf"/c/{public_id}/p/(\w+)", page.text)))
    return CreatedCampaign(public_id, key, tokens, slots_on_page(page.text))


def slots_on_page(admin_html: str) -> dict[str, int]:
    return {
        label.lower(): int(i) for i, label in re.findall(r'data-slot-id="(\d+)" data-slot-label="([^"]+)"', admin_html)
    }


HX = {"HX-Request": "true"}
