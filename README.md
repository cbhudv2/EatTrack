# EatTrack

A single-user Telegram nutrition journal. Send “had 3 eggs and toast for breakfast”;
the bot estimates ordinary portions, saves immediately, and replies with a short total.
No calorie targets, portion interrogation, or approval step.

Deploy it as one Docker Compose app on your existing VPS. Compose starts two containers
automatically: the Telegram bot and MongoDB. There is no Atlas account or database secret
to configure. Database files live in the persistent `eattrack-mongodb-data` Docker volume.

For GitHub setup, use a **public repository**, open **Settings → Environments**, create
**production**, and enter the eight secrets listed under deployment below. You can do all
of this in the browser. No GitHub variables are required for the default model and schedule.

## Run locally

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync --locked
Copy-Item .env.example .env
# Fill in the four Telegram/Cloudflare values in .env.
# When running Python directly, a local MongoDB server must already be available:
uv run python -m app.main
```

This Windows workspace already has a local environment. After filling `.env`, you can
also use `.\.venv\Scripts\python.exe -m app.main`. Only run one poller for the token;
stop the local bot before starting its VPS container.
Open the new bot in Telegram and press Start before it can send you scheduled nudges.

Required settings:

| Setting | Value |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | A separate EatTrack bot token from BotFather |
| `TELEGRAM_USER_ID` | Your numeric Telegram user ID; the private chat ID must match |
| `CLOUDFLARE_API_KEY` | Workers AI Bearer token |
| `CLOUDFLARE_ACCOUNT_ID` | Your 32-character Cloudflare account ID |

Defaults: `CLOUDFLARE_MODEL=@cf/zai-org/glm-4.7-flash`, thinking disabled,
temperature `0.2`, `MONGODB_DATABASE=eattrack`, `TIMEZONE=Europe/Budapest`, and
`NUDGE_TIMES=14:00,21:00`. Timezone and both times are configurable; DST follows the
IANA timezone. Compose supplies `mongodb://mongodb:27017` automatically. Running Python
directly defaults to `mongodb://localhost:27017`; an explicit `MONGODB_URI` can override
that for development.

To run both containers on a machine with Docker instead:

```powershell
docker build -t eattrack:local .
$env:APP_IMAGE = 'eattrack:local'
docker compose up -d
```

The MongoDB port is not published. Its separate internal Docker network is shared only
with EatTrack, so no MongoDB password is needed for this isolated personal deployment.

The bot accepts only messages and callbacks from the configured user in their matching
private chat. Unauthorized requests never reach storage or Cloudflare. `.env` is ignored;
application logs exclude food text and credentials. Messages still pass through Telegram
and Cloudflare; journal records live on your VPS.

## Daily use

- Send food spontaneously, or respond to a nudge. New messages always add intake.
- One message can contain several meals and dates. Unknown portions get typical estimates;
  an unclear meal slot stays `unknown`.
- Write food messages in any language. The LLM first translates them into English, then a
  separate estimation request receives only the English description. The original wording
  and the exact translation are both preserved. Commands such as `/today` remain local.
- Approximate consumption time is `morning`, `midday`, `afternoon`, `evening`, `late_night`,
  or `unknown`. Explicit timing wins; otherwise breakfast means morning, lunch midday, and
  dinner evening. Snacks stay unknown unless you describe a time. Send time is never used.
- Unspecified coffee uses your usual small half-filled espresso cup as a default: roughly
  one 30ml shot, about 63mg caffeine. This is recorded as an assumption, not a measured fact;
  explicit shot counts, amounts, coffee types, decaf or label values override it. The reference
  serving comes from [Mayo Clinic's caffeine table](https://www.mayoclinic.org/healthy-lifestyle/nutrition-and-healthy-eating/in-depth/caffeine/art-20049372).
- Likely cooking oil, butter, sauces and dressings are included where appropriate, with
  approximate amounts recorded in assumptions. Separately inferred ingredients carry
  `is_assumed: true`. Explicit exclusions win, and composite dishes aren't counted again
  as separate ingredients. Plain coffee doesn't automatically acquire milk or sugar.
- Explicit dates win. Otherwise a **direct reply** to a nudge uses that nudge's date;
  all other logs use the message's local calendar date, including after midnight.
- Nudges ask for food **not yet logged**. Ignoring them causes no follow-up; missed nudges
  are not sent on restart. If delivery is uncertain, it is not retried automatically.
- **Undo** removes the whole submission from summaries/exports immediately. It is a soft delete.
- **Fix** asks for a complete replacement of every meal in that submission. The next
  non-command food text replaces it. The original date context is retained, including
  the original reference for “today” and “yesterday”; this context is shown in the Fix prompt.
  Include explicit dates for meals spanning different days. Fix mode expires in 15 minutes.
- Telegram's built-in message edits/deletions do not modify journal records. Use the buttons.
- A failed estimate retains the raw text and offers Retry/Undo. A failed replacement keeps
  the previous estimate active; it never clears a valid meal. Pending work resumes on restart.

Commands:

```text
/start                              Introduction and examples
/help                               Usage
/today                              Estimated reported intake so far
/export 2026-12-01 2026-12-13         Inclusive date-range JSON attachment
/cancel                             Exit Fix mode
```

“Today so far” and similar summary requests are supported too. Commands don't consume
Fix mode or require the LLM. Text only in v1; a second similar meal is not automatically
deduplicated. Telegram redelivery of the same message is deduplicated.

## Storage and export contract

The application is a small Python/aiogram monolith with HTTPX, Pydantic, PyMongo's async
client, and APScheduler. There is no public HTTP endpoint. MongoDB runs in a separate
container with its data stored in the named `eattrack-mongodb-data` volume.

`nutrition_logs` stores **one document per original food message**, containing multiple
meal segments when needed. All changes to a submission are single-document atomic writes.
The LLM has no database tools. Python resolves date/time defaults, validates nutrients,
calculates totals, and formats confirmations. Translation and estimation share a 30-second
overall deadline; each stage may retry once within it. Translation is saved before estimation
and reused on Retry or restart. No chat history is sent. Both stages use the same configured
Cloudflare model; no additional API keys or GitHub settings are needed.

Document fields:

| Field | Contract |
| --- | --- |
| `_id`, `schema_version` | MongoDB ObjectId; new/updated estimates use schema version `2` |
| `user_id`, `chat_id` | Authorized Telegram IDs |
| `source_message_ids` | Original message and replacement message IDs; deduplication keys |
| `confirmation_message_id` | Latest confirmation/failure message ID, or null |
| `status` | `pending`, `logged`, `failed`, `ignored`, or `deleted` |
| `revision` | Incremented on successful replacement, initial commit, or deletion |
| `original_text`, `current_text` | Original submission and latest successful description |
| `original_description`, `english_description` | Latest successful user wording and the English translation used for estimation |
| `translator` | Translation provider, model and prompt version; nullable before translation |
| `received_at`, `updated_at`, `deleted_at` | UTC BSON dates; deletion date nullable |
| `timezone` | IANA timezone at ingestion |
| `date_context` | `reference_date`, `default_date`, nullable `replied_nudge_message_id` |
| `estimator` | `provider`, `model`, `prompt_version`, `tag_schema_version` for the active estimate |
| `meals` | Meal segments described below; empty until a successful food estimate |
| `operation` | Nullable pending/failed parse: `message_id`, raw `text`, cached `english_description`, translation metadata, `expected_revision`, `status` |
| `last_error_code` | Nullable safe code without provider response bodies |

Each meal segment has `date` (`YYYY-MM-DD`), `date_basis` (`explicit`, `nudge`, `local_date`),
`meal_slot` (`breakfast`, `lunch`, `dinner`, `snack`, `unknown`), `meal_slot_basis`
(`explicit`, `inferred`, `unknown`), `consumption_time`, `consumption_time_basis`
(`explicit`, `meal_slot`, `unknown`), `confidence`, `tags`, `assumptions`, and `items`.
Explicit clock times map to morning 05:00–10:59, midday 11:00–13:59, afternoon 14:00–17:59,
evening 18:00–21:59, and late night 22:00–04:59. No precise eating timestamp is stored.

Each item has English `name`, human-readable `portion`, `tags`, `is_assumed`, and confidence
(`low`, `medium`, `high`). Nutrients are **per consumed portion**, including assumed ingredients:

| Field | Stored unit |
| --- | --- |
| `kcal` | Integer calories |
| `protein_g`, `carbs_g`, `fat_g` | Grams, one decimal |
| `fiber_g`, `sugar_g`, `saturated_fat_g` | Grams, one decimal; sugar means total sugar |
| `sodium_mg`, `caffeine_mg` | Integer milligrams; sodium is not salt mass |

Meal confidence is the lowest item confidence. Totals are calculated, not redundantly stored.
Confirmations include caffeine when present; `/today` shows all nine nutrient totals.

Standardized tag vocabulary (version 2), shared by item/meal records:

- Context: `homemade`, `restaurant`, `fast_food` (require evidence of origin).
- Food groups: `fruit`, `vegetables`, `whole_grains`, `refined_grains`, `legumes`,
  `nuts_seeds`, `dairy`, `eggs`, `poultry`, `red_meat`, `processed_meat`, `fish_seafood`.
- Products/preparation: `coffee`, `tea`, `energy_drink`, `sugary_drink`, `sweets`, `fried_food`.
- Correlation: `caffeine`, `alcohol`, `high_sugar`, `late_meal`.

Meal tags include the union of item tags. The backend derives `caffeine` from a positive
caffeine estimate and `late_meal` from `late_night` consumption time. Plain dinner implies
evening and does not create `late_meal`. Tags remain estimates; absence doesn't prove absence.

Indexes are created idempotently at startup:

```javascript
// Each collection also has MongoDB's automatic unique _id index.
nutrition_logs.createIndex({user_id: 1, source_message_ids: 1}, {unique: true})
nutrition_logs.createIndex({user_id: 1, status: 1, "meals.date": 1})
```

Two small supporting collections:

- `nudge_deliveries`: `_id=user_id:date:slot`, `user_id`, `date`, `slot`, `status`
  (`attempted`, `sent`, `failed`), `attempted_at`, nullable `sent_at` and `message_id`.
- `bot_state`: `_id=user_id`, nullable `edit` with `target_log_id`, `target_revision`,
  and `expires_at`. Button revisions reject stale actions.

Existing v1 logs are preserved and need no migration or bulk LLM calls. New fields missing in
old records export as null (nutrients/translation) or unknown (time). If any included item lacks
a nutrient estimate, that daily nutrient total is null rather than a misleading partial sum.
The original four nutrient totals still work. Use Fix on an older log to re-estimate it with
the new fields. A successful Fix replaces its original/English description pair atomically;
a failed Fix keeps the previous meals and description pair active. `original_text` continues
to preserve the first submission even after Fix.

Exports are ordinary UTF-8 JSON with no MongoDB extended-JSON wrappers:

```json
{
  "schema_version": 2,
  "tag_schema_version": 2,
  "exported_at": "2026-12-13T18:00:00+00:00",
  "timezone": "Europe/Budapest",
  "date_from": "2026-12-13",
  "date_to": "2026-12-13",
  "days": [
    {
      "date": "2026-12-13",
      "has_logs": false,
      "completeness": "unknown",
      "totals": null,
      "tags": [],
      "meals": []
    }
  ]
}
```

Logged days contain calculated totals and the matching meal segments, enriched with `log_id`,
`description` (legacy alias for user wording), `original_description`, `english_description`,
`received_at`, `timezone`, `estimator`, `translator`, and `source_schema_version`.
A submission spanning several days
contributes only the segments inside the requested range. Deleted/failed/ignored entries are
excluded. Large exports split by month; ranges are limited to ten years per request.

Join other health datasets on `days[].date`. A missing log is **not zero intake**, and even
a logged day has unknown completeness. Keep the sleep export's date convention in mind when
reviewing the preceding day's food against the following night's sleep. Raw exports are useful
independent copies; no automated backup service is included.

## VPS and GitHub deployment

Deployment is adapted from `personal-finance-assistant`: push to `main` builds the exact
commit, publishes a digest-pinned `ghcr.io/<owner>/eattrack` image, uploads a protected
environment and Compose file, then calls:

```sh
/home/deploy/bin/deploy-app eattrack deploy
```

It uses `/srv/apps/eattrack`, Compose project/container `eattrack`, the existing deployment
user's rootless Docker socket, and separate deployment locks. Ensure the helper permits the
`eattrack` app and its directory is writable by the deployment user. No ports or reverse-proxy
changes are needed. Linux amd64 and Docker Compose 2.30+ are expected, matching the reference app.

Use a public GitHub repository. In the browser, open **Settings → Environments →
New environment**, enter **production**, then use **Add environment secret** for each
of these eight secrets. Keep `environment: production` in the deployment workflow.

| Secret | Purpose |
| --- | --- |
| `VPS_HOST` | Existing VPS host |
| `VPS_USER` | Existing SSH deployment account (`VPS_USERNAME` is also supported) |
| `VPS_SSH_PRIVATE_KEY` | Its SSH key |
| `VPS_KNOWN_HOSTS` | Verified VPS SSH host-key line |
| `TELEGRAM_BOT_TOKEN` | Separate EatTrack bot token from BotFather |
| `TELEGRAM_USER_ID` | Your numeric ID; the finance app's `TELEGRAM_CHAT_ID` has the same value |
| `CLOUDFLARE_API_KEY` | Existing Workers AI token |
| `CLOUDFLARE_ACCOUNT_ID` | Existing Cloudflare account ID |

Optional secrets/variables: `VPS_PORT` (default `22`), `CLOUDFLARE_MODEL` (default GLM above).
Optional variables: `MONGODB_DATABASE`, `TIMEZONE`, `NUDGE_TIMES`. `GITHUB_TOKEN` is automatic.
None of these variables are required when using the defaults. Do not add `MONGODB_URI`
as a GitHub secret: production uses the bundled MongoDB container automatically.
`TELEGRAM_USER_ID` and `CLOUDFLARE_ACCOUNT_ID` also work as environment variables;
the bot/API tokens must be secrets. Deployment validation names a missing or malformed
setting without printing its value and trims accidental surrounding whitespace.
The pipeline doesn't copy secrets from the reference repo; configure them in this repo's
production environment. Restrict that environment to `main` and give the repo GHCR package access.

The non-root container has a read-only root filesystem, temporary `/tmp`, dropped capabilities,
rotating logs, and a local readiness heartbeat. Compose starts MongoDB first and waits for
its health check before starting the bot. Deployment verifies both containers' health.
Cloudflare availability does not determine readiness.
If a new container fails, the adapter stops that failed replacement and reports the failure;
it doesn't downgrade data or automatically roll back. Stopping/replacing the containers
preserves the database volume. Never use `docker compose down -v` or delete
`eattrack-mongodb-data`: those actions erase your journal. `release.env` records the last
healthy app image. Keep downloaded JSON exports as independent copies; the volume does
not protect against losing the VPS disk.

GitHub Actions builds/publishes/deploys only: no hosted test, type, or lint gates.
Useful VPS commands:

```sh
/home/deploy/bin/deploy-app eattrack status
/home/deploy/bin/deploy-app eattrack logs
```

## Small local checks

```sh
uv run pytest
uv run ruff check app scripts tests
uv run ruff format --check app scripts tests
```

The focused tests use synthetic data and make no external requests. After configuring your
services, do a short manual pass: send a multi-meal log, use Fix/Undo, reply to yesterday's
nudge, check `/today`, and download an export. Confirm another Telegram user receives no
access. Live provider behavior, container startup, and the VPS image need that configured run.
