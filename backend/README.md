# Shopzzy onboarding backend (rule-based v1)

The chat onboarding from the storyboard, with no AI: fixed questions, keyword and fuzzy matching, and validation in code.

## Run it

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:SHOPZZY_DEV = "1"   # prints OTP codes to the server log instead of sending SMS
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Chat UI: http://127.0.0.1:8000/ (in dev mode it shows the OTP on screen). Interactive API docs: http://127.0.0.1:8000/docs. Tests: `.\.venv\Scripts\python.exe -m pytest`

| Env var | Default | Meaning |
|---|---|---|
| `SHOPZZY_DEV` | unset | `1` logs OTPs instead of sending SMS. Without it, sending fails until an SMS provider is connected. |
| `SHOPZZY_DB` | `shopzzy.db` | SQLite file (tokens, OTPs, pincode cache) |
| `SHOPZZY_DATA` | `seller_data` | Base directory for `sellers.json` and `images/` |
| `SHOPZZY_ONBOARDING_STORE` | `seller_data/sellers.json` | Atomic JSON persistence file keyed by phone number |
| `SHOPZZY_UPLOADS` | `seller_data/images` | Folder for uploaded images |
| `SHOPZZY_SECRET` | `dev` | Salt for OTP hashes. Set a long random value in production. |
| `SHOPZZY_CORS` | `*` | Allowed UI origins, comma-separated |
| `SHOPZZY_STORE_BASE_URL` | `https://shopzzy-placeholder.invalid/` | Prefix for store links. A placeholder that never opens: no real store page exists until `create_store` calls Shopzzy's API. |
| `SHOPZZY_PINCODES` | `app/data/pincodes.csv` | Local pincode file (columns `pincode,city,state,area`) |
| `SHOPZZY_PINCODE_API` | `https://api.zippopotam.us/in/{pin}` | Online fallback for pincodes not in the file. Empty = offline only. |

**Pincode lookup** tries the local file, then earlier online answers cached in the database, then the online API.
If all miss, the seller is asked for city and state, so a lookup never blocks them. To load the full offline list,
download `IN.zip` from https://download.geonames.org/export/zip/ (GeoNames, CC BY 4.0: credit GeoNames), unzip it and run
`.\.venv\Scripts\python.exe scripts\import_geonames.py path\to\IN.txt`.

## For the UI developer

1. `POST /auth/otp/send` `{"phone": "9876543210"}`
2. `POST /auth/otp/verify` `{"phone", "otp", "language"?: "en", "referral_code"?}` → `{"token", "turn"}`.
   Send `Authorization: Bearer <token>` on every call below. Signing in again resumes where the seller left off.
3. Show the **turn**, send the seller's answer to `POST /onboarding/reply` `{"text": "..."}` or `{"chips": ["id", ...]}`, show the turn it returns. Repeat.

Every `/onboarding` call returns a turn:

```json
{
  "step": "categories",
  "messages": ["I've picked these categories for you. Tap to change, up to 4."],
  "chips": [{"id": "food", "label": "Food", "selected": true}],
  "multi": true,
  "card": null,
  "input": "chips_or_text",
  "progress": {"done": 2, "total": 11},
  "fields": {"full_name": "Sai Vamsi Rao"},
  "store": null
}
```

- **messages**: chat bubbles from the assistant, in order. When `error` is true, the first one is the error message.
- **chips**: quick replies. Send the chip `id`s. With `multi: true` the seller can select several (send all selected ids).
- **input**: what to show for typing: `text`, `number`, `email`, `chips_or_text`, `chips_or_upload`, `text_or_upload`, `create_store` (review screen), or `null` (nothing to type).
- **card**: extra block to draw: `logo_preview` (`initials`), `review` (`rows`: `field`, `value`, `edit_step`), `store_link` (`link`, `name`).

Other calls:

| Call | When |
|---|---|
| `GET /onboarding` | Reload the current turn (page refresh) |
| `POST /onboarding/edit/{edit_step}` | "Edit" on a review row: jumps back to that question. Answering it returns to review. |
| `POST /onboarding/uploads/logo` (multipart `file`) | Logo at the logo step. JPG, PNG or WebP, up to 5 MB. |
| `POST /onboarding/create-store` `{"accept_terms": true}` | The review screen's button. Refused without `accept_terms`. |
| `POST /onboarding/reset` | Clears all onboarding answers, uploaded files, and created store state for the authenticated phone while staying signed in; returns a fresh turn at step 1 (`full_name`). |

Errors: `401` sign in again, `409` action not allowed at this point, `413`/`415` bad upload, `422` bad input, `429` OTP asked too soon.

## Steps

full name → what you sell → categories → store name → logo → pincode → (city, or city and state, if the lookup didn't find them) → (area, picked from the pincode's areas) → shop number → street and area → delivery mode → (radius, only for delivery) → email → referral → (code, only if referred) → **review + Terms** → store created → done.

To change the wording or add a language, edit or copy `app/text/en.json`. Missing keys fall back to English.

## Before launch (known shortcuts)

- `app/shopzzy.py` saves stores, products and OTPs locally. Point each function at Shopzzy's real APIs and SMS service.
- `app/data/pincodes.csv` is the GeoNames India file (19,238 pincodes, 155,570 areas, downloaded 2026-12-17). It's CC BY 4.0: credit "Pincode data © GeoNames" somewhere public (for example the site's credits or terms page). Re-run the import to refresh it.
- Its area names are post office names, so some are offices rather than neighbourhoods ("Parliament House", "N.S.Building"). Sellers can always type their own.
- It still lists Ladakh under Jammu and Kashmir; `app/pincode.py` corrects that from the pincode prefix (as it does for Telangana in online answers).
- `app/data/categories.json` is the list visible in the video. Replace it with Shopzzy's real list, and extend the keywords.
- SQLite and local uploads work for one server. Move to PostgreSQL and cloud storage before running several.
