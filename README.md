# When Do We Roll

A lightweight Python web app for finding when your tabletop group can play.
No accounts: the DM gets one link, each player gets a short link of their own.

## AI disclosure

Note, this was a AI authored product.

I work in software engineering and I find the quality of AI code to be quite good at this point. At least I am not overly concerned with it at projects of this level. But I do want to disclose it because I know people have strong feelings.

Please note, none of the art assets are AI generated. Only the code is.

## What it does

It works the way most groups already organize: everyone says when they
*can't* play, and the DM picks a night that works.

1. **The DM creates a campaign** with a name, a timezone (picked up from the
   browser), and the player roster. They land on the DM page, whose URL is
   their DM link.
2. **Players get plain, short links** listed on the DM page. Each link opens a
   six-week Sun–Sat calendar (page forward as far as you like). Every day is
   split into the campaign's times of day — Morning (9 AM–noon), Afternoon
   (noon–3 PM), Late day (3–6 PM), Evening (6–10 PM), and Night
   (10 PM–midnight) by default. The DM
   can rename them, adjust their rough spans, or add and remove them (one to
   six). Hovering a slot shows its span with the timezone, e.g.
   `Tue Dec 8 · Evening · 6–10 PM EST`, plus the viewer's local hours when
   their zone differs.
3. **Players block what never works** with plain-language rules ("No
   weekdays", "No Thursdays", "No weekday mornings in the 2nd week of the
   month") and cancel them with one click. An **I'm away** range (start and
   end date, optional note) blocks every slot for a vacation or holiday. Then they tap single slots to
   fine-tune ("no Thursdays, but next Thursday works"). Players who are
   free whenever can just say so.
4. **The DM sees a heat map** of how many responders are free for each slot,
   plus a short list of patterns that keep working ("Tuesday evenings:
   everyone free 5 of 6 weeks"). Tapping a slot shows who's out and who
   hasn't responded yet.
5. **Pencil in, then lock in.** The DM gives a start time and length and
   marks the session tentative or locked, optionally noting "OK that Becky
   is out". Players can still block a session's slot afterward; both the DM
   and that player see it flagged.

Also:

- **Calendar feed** at `/c/{public_id}/calendar.ics`: every upcoming
  session, tentative ones marked `STATUS:TENTATIVE`. The DM and player pages
  both offer it as "Add it to your calendar" (a `webcal://` link plus Copy
  link for Google Calendar).
- **JSON backup**: download from the DM page, restore from the home page
  into a brand-new campaign with fresh links. The original campaign is left
  alone.
- **Timezones**: the campaign timezone defines the days and anchors session
  times. Each viewer's timezone is detected from the browser (and can be
  changed by hand); when it differs from the campaign's, the page says so
  and session times show the viewer's local clock too.
- **Last used**: campaigns and players record when they were last opened
  (at most hourly) for spam and orphan cleanup in the operator page.

### How a slot gets blocked

Each player has standing **rules** (sets of weekdays × weeks of the month ×
times of day; an empty set means "any"), **away ranges** (every slot between
two dates, inclusive), and one-off **overrides** for a single day and slot. An
override wins; otherwise the slot is blocked if any rule or away range matches. Overrides are only stored when they disagree with the rules, so
cancelling a rule never leaves stale rows behind.

Removing a time of day deletes players' one-off blocks for it and drops it
from their rules (a rule that only covered that slot goes away). It's refused
while an upcoming session sits in that slot.

"Week of the month" is the visual row of a Sun–Sat month calendar: if the
1st is a Tuesday, the 6th–12th are week 2. Some months have a sixth row.

A player counts as **not responded** until they save something. The heat map
and patterns only count responders.

## Run it

You need **[uv](https://docs.astral.sh/uv/getting-started/installation/)** (Python) and **[Node.js](https://nodejs.org/)** (npm) for local development — Node is only used to compile CSS, not at runtime.

```bash
npm ci && npm run build:css   # compile Tailwind → static/css/tailwind.css
uv sync --group dev
uv run uvicorn app.main:app --reload
```

Then open <http://127.0.0.1:8000> and create a campaign.

If styles look unstyled or layout is broken, run `npm run build:css` again (see [Frontend (Tailwind CSS)](#frontend-tailwind-css)).

To skip the by-hand setup on a fresh dev DB,
[`test-campaign-export.json`](test-campaign-export.json) is a checked-in
backup with a few players, rules, and sessions. Upload it via **Restore
Campaign** on the home page and you'll land on its DM page with fresh links.

Upgrading from v1: on startup the app drops the v1 tables (`campaign`,
`player`, `slot`, `availability`, `occurrence_opt_out`) if it finds them.
v1 campaigns and v1 backups are not carried over.

Deploying this over v1 deletes every existing campaign on first start, so
snapshot the Fly volume first (`fly volumes snapshots create <volume-id>`).
Any later schema change needs a real migration; the reset only recognises v1.

## Frontend (Tailwind CSS)

Templates use **Tailwind CSS v4** utility classes. Utilities are **compiled at build time** with `@tailwindcss/cli` and served from [`static/css/tailwind.css`](static/css/tailwind.css) (linked in [`templates/base.html`](templates/base.html) before [`app.css`](static/css/app.css)). **Do not edit `tailwind.css` by hand.**

Shared component styling and theme tokens live in [`static/css/app.css`](static/css/app.css) (plain CSS variables — not `@apply`). [`tailwind.config.js`](tailwind.config.js) maps semantic color names to those variables and sets `content` paths; [`static/css/tailwind-src.css`](static/css/tailwind-src.css) is the CLI entry (`@import "tailwindcss"`, `@config`, and `@source inline(...)` safelist entries for classes built dynamically in templates).

| File | What it does |
| --- | --- |
| [app/main.py](app/main.py) | FastAPI app + lifespan that creates tables on boot. |
| [app/db.py](app/db.py) | Engine, session factory, and the one-time v1 schema reset. |
| [app/models.py](app/models.py) | Campaigns, players, block rules, cell overrides, game sessions. |
| [app/deps.py](app/deps.py) | Link lookups, short id generation, throttled last-used tracking. |
| [app/viewing.py](app/viewing.py) | Viewer timezone cookie and grid paging. |
| [app/services/availability.py](app/services/availability.py) | Rules, overrides, presets, and "is this slot blocked?". |
| [app/services/grid.py](app/services/grid.py) | Calendar view-models for players and the DM, plus pattern hints. |
| [app/services/sessions.py](app/services/sessions.py) | Penciled-in and locked sessions. |
| [app/services/slots.py](app/services/slots.py) | A campaign's times of day: defaults, editing, ordering, span text. |
| [app/services/campaign_io.py](app/services/campaign_io.py) | Create, export, import, delete. |
| [app/services/ical.py](app/services/ical.py) | Minimal RFC 5545 calendar builder. |
| [app/services/spam_campaigns.py](app/services/spam_campaigns.py) | Spam heuristic for the operator page. |
| [app/routes/](app/routes) | Home, DM, player, calendar feed, and operator routes. |
| [templates/](templates) | Jinja templates + htmx partials. |
| [static/css/app.css](static/css/app.css) | Theme tokens and component classes, including the calendar grid. |
| [static/js/page-helpers.js](static/js/page-helpers.js) | Timezone detection, copy buttons, DM slot dialog. |

## Security model

Links are the credential, and they're deliberately low-ceremony: this is a
game scheduler. Player links are short, stored in plain text, and shown on
the DM page so the DM can resend them. The admin key is the only thing worth
guarding; anyone with it can run the campaign. Use HTTPS in production.

## Environment variables

| Variable                                 | Purpose                                                                                          |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `WHENDOWEROLL_DB_URL`                    | SQLAlchemy database URL (default: file-backed SQLite).                                           |
| `WHENDOWEROLL_DISABLE_NEW_CAMPAIGNS`     | When set, home-page create/import returns 403.                                                   |
| `WHENDOWEROLL_SUPER_ADMIN_PASSWORD`      | Operator password for `/internal/super-admin` (see [deploy/fly.md](deploy/fly.md)).              |
| `WHENDOWEROLL_SUPER_ADMIN_COOKIE_SECRET` | Signs the super-admin session cookie (long random string).                                       |
| `WHENDOWEROLL_STATIC_VERSION`            | Optional override for cache-busting query params on `/static` CSS/JS (otherwise a content hash). |

## License

MIT — see [LICENSE](LICENSE).

## Hosting notes

SQLite + a single uvicorn worker is enough for a few campaigns and
players. If you ever want multiple workers, point `WHENDOWEROLL_DB_URL`
at Postgres and you're done — there is no SQLite-specific code in the
services.
