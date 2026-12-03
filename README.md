# 🎉 PartyManager

A self-hosted, real-time dashboard for running a house party: a collaborative Spotify jukebox, a live bar ordering system, and an admin panel to run the night - all synced instantly across every connected device via Socket.IO.

## Features

**Jukebox**
- Guests search Spotify and queue tracks straight from their phone
- Live "now playing" card, updated in real time
- Per-browser recap of the tracks you personally added, with their position in the queue

**Bar**
- Order cocktails by name, with an optional note ("no ice", "less sugar"...)
- Cocktails are grouped into tags/categories, in an order you fully control
- A "🔥 Popular" badge is computed automatically from the night's actual orders (and can also be pinned manually)
- Guests can submit their own cocktail creations, built from existing ingredients, published instantly in their own dedicated section
- Guests can flag allergens to avoid (per browser, no login) - matching cocktails get a visible warning instead of being hidden outright
- A banner reminds guests to order shooters/specials directly at the bar, and to mention dietary variants (virgin, gluten-free...) as an order note

**Ingredient-driven availability**
- Cocktail availability is derived from ingredient stock, not set by hand
- Toggle an ingredient off and every cocktail that needs it goes out of stock automatically - toggle it back on and they return, in real time
- Allergens are tagged per ingredient and a cocktail's allergens are derived the same way, from whatever it's made of

**Non-profit vs official mode**
- Set once in `menu.json` → `settings.mode`: `"nonprofit"` (private party, nothing is sold) or `"official"` (prices and revenue)
- Non-profit: no prices anywhere (bar and admin), no revenue stat, orders are tracked as "À préparer / Servies" instead of "En attente / Réglées". Stored prices are kept, so switching back loses nothing
- The active mode is shown as a badge on every admin page. It's config-only on purpose (it can't be flipped from the UI mid-party) and is hot-reloaded when `menu.json` changes

**Admin panel**
- Order tracking (pending / settled), with per-order notes, ingredients, and the recipe (private, never shown to guests)
- Full CRUD for cocktails and ingredients, including allergen tags
- One-tap availability toggling, meant to be used mid-party without friction
- Spotify playback queue control
- Optional phone push notification (via ntfy.sh) on every new order

## Tech stack

Python, Flask, Flask-SocketIO, the Spotify Web API. State is kept in flat JSON files (`menu.json`, `ingredients.json`) - no database, by design: this is built to run locally for the duration of one party, not as a production service.

## Getting started

### Prerequisites

- Python 3.10+
- A [Spotify Developer](https://developer.spotify.com/dashboard) app (free) for the Client ID / Secret

### Installation

```bash
git clone https://github.com/Kerolite/PartyManager.git
cd PartyManager
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env` with your Spotify app credentials:

```
SPOTIFY_CLIENT_ID=your_client_id
SPOTIFY_CLIENT_SECRET=your_client_secret
```

In your Spotify app settings, add `http://127.0.0.1:5000/callback` as a Redirect URI.

**Optional: phone notifications on new orders.** Install the [ntfy](https://ntfy.sh) app (iOS/Android), pick a hard-to-guess topic name, subscribe to it in the app, then set `NTFY_TOPIC=your_topic_name` in `.env`. Every order will now push a notification to your phone, even locked/in the background.

`menu.json` and `ingredients.json` ship with this project's actual party menu. To start from a blank slate instead, replace them with the provided templates:

```bash
cp menu.example.json menu.json
cp ingredients.example.json ingredients.json
```

### Running

```bash
python main.py
```

| Page  | URL |
|-------|-----|
| Admin | `http://127.0.0.1:5000/admin` |
| Jukebox | `http://<your-local-ip>:5000/` |
| Bar | `http://<your-local-ip>:5000/bar` |

Log in with Spotify from `/admin` before the party starts to enable search and queueing.

## Project structure

```
main.py                    Flask app, Socket.IO events, all routes
menu.json                  Cocktails (persisted, hot-reloaded on change)
ingredients.json           Ingredient stock (persisted, hot-reloaded on change)
menu.example.json          Blank-slate template for menu.json
ingredients.example.json   Blank-slate template for ingredients.json
templates/
  jukebox.html              Guest-facing music search & queue
  bar.html                  Guest-facing menu, ordering, and cocktail creation
  admin.html                 Orders + quick availability toggles
  admin_cocktails.html       Full cocktail management
  admin_ingredients.html     Full ingredient management
```

## License

Personal project, shared as-is for reference. No license file yet - ask before reusing in anything beyond a fork.
