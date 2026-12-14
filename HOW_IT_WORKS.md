# How EatTrack works

EatTrack is a private Telegram nutrition journal for one user. Send a casual food description
in any language: the bot preserves your original text, translates it into English with
Cloudflare's GLM-4.7-Flash, then estimates nutrition from the English version without follow-up questions.

- **Food and nutrients:** saves individual items and estimated calories, protein, carbs, fat,
  fiber, total sugar, saturated fat, sodium (mg), and caffeine (mg).
- **Date and timing:** each meal uses a local `YYYY-MM-DD` date, a meal slot, and an approximate
  time of day. Explicit timing wins; breakfast defaults to morning, lunch to midday, and dinner
  to evening. A direct reply to a nudge uses its date unless you specify another date.
- **Assumptions and tags:** records confidence, assumed portions/ingredients (such as cooking
  oil), and standardized tags such as `homemade`, `fast_food`, `fruit`, and `caffeine`.
  Your usual unspecified coffee defaults to one ~30ml espresso, roughly 63mg caffeine.
- **Storage:** MongoDB on your VPS stores both the original description and English translation,
  grouped as one submission per food message. Its persistent Docker volume survives app updates.
- **Daily use:** two nudges at 14:00 and 21:00 Budapest time; spontaneous messages work anytime.
  New messages add food. Undo removes a submission from totals; Fix replaces it.
- **Review and export:** `/today` shows reported intake; `/export YYYY-MM-DD YYYY-MM-DD` sends
  daily JSON for joining with sleep and movement data. Missing logs or older unestimated
  nutrients remain unknown, rather than being treated as zero intake.

These are rough estimates of the food you report, not verified measurements or a complete daily intake record.
