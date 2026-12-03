import os, json, re, time, threading, secrets, unicodedata
from collections import Counter
from flask import Flask, render_template, request, jsonify, redirect, session, url_for
from flask_socketio import SocketIO, emit
from dotenv import load_dotenv
import requests as req

load_dotenv()

app = Flask(__name__)
app.secret_key = secrets.token_hex(16)
socketio = SocketIO(app, cors_allowed_origins="*")

# ── Config Spotify ──────────────────────────────────────────────────────────
CLIENT_ID     = os.getenv("SPOTIFY_CLIENT_ID")
CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET")
REDIRECT_URI  = "http://127.0.0.1:5000/callback"
SCOPE         = "user-read-playback-state user-modify-playback-state streaming"

if not CLIENT_ID or not CLIENT_SECRET:
    print("⚠️  SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET manquants - copie .env.example en .env et renseigne-les.")

# ── Config notifications (ntfy.sh) ──────────────────────────────────────────
NTFY_TOPIC = os.getenv("NTFY_TOPIC")

def notify_new_order(order_obj):
    if not NTFY_TOPIC:
        return
    def _send():
        try:
            req.post(
                f"https://ntfy.sh/{NTFY_TOPIC}",
                data=f"{order_obj['pseudo']} - {order_obj['name']}{' (' + order_obj['comment'] + ')' if order_obj['comment'] else ''}".encode("utf-8"),
                headers={
                    "Title": "Nouvelle commande !",
                    "Tags": "cocktail",
                    "Priority": "high",
                },
                timeout=5,
            )
        except Exception:
            pass
    threading.Thread(target=_send, daemon=True).start()

# ── State global ────────────────────────────────────────────────────────────
state = {
    "access_token":  None,
    "refresh_token": None,
    "token_expiry":  0,
    "device_id":     None,
    "queue":         [],
    "now_playing":   None,
}

MENU_FILE        = os.path.join(os.path.dirname(os.path.abspath(__file__)), "menu.json")
INGREDIENTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ingredients.json")

MODES = ("nonprofit", "official")

def normalize_mode(menu):
    """Ensure settings.mode is 'nonprofit' or 'official'. Falls back on the legacy show_prices flag.
    The mode is config-only: set it in menu.json, it can't be changed from the admin UI."""
    settings = menu.setdefault("settings", {})
    mode = settings.get("mode")
    if mode not in MODES:
        mode = "nonprofit" if settings.get("show_prices") is False else "official"
    settings["mode"] = mode
    settings.pop("show_prices", None)
    return menu

def get_mode():
    return bar_menu.get("settings", {}).get("mode", "official")

def load_menu():
    with open(MENU_FILE, "r", encoding="utf-8") as f:
        return normalize_mode(json.load(f))

def load_ingredients():
    if not os.path.exists(INGREDIENTS_FILE):
        return {}
    with open(INGREDIENTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

bar_menu = load_menu()
ingredients = load_ingredients()
_menu_mtime = os.path.getmtime(MENU_FILE)
_ingredients_mtime = os.path.getmtime(INGREDIENTS_FILE) if os.path.exists(INGREDIENTS_FILE) else 0

def save_menu():
    global _menu_mtime
    with open(MENU_FILE, "w", encoding="utf-8") as f:
        json.dump(bar_menu, f, ensure_ascii=False, indent=2)
    _menu_mtime = os.path.getmtime(MENU_FILE)

def save_ingredients():
    global _ingredients_mtime
    with open(INGREDIENTS_FILE, "w", encoding="utf-8") as f:
        json.dump(ingredients, f, ensure_ascii=False, indent=2)
    _ingredients_mtime = os.path.getmtime(INGREDIENTS_FILE)

def normalize_tags(tags):
    seen = []
    if isinstance(tags, list):
        for t in tags:
            if isinstance(t, str):
                tag = t.strip().lower()
                if tag and tag not in seen:
                    seen.append(tag)
    return seen

def normalize_ingredient_ids(ids):
    seen = []
    if isinstance(ids, list):
        for i in ids:
            if isinstance(i, str) and i in ingredients and i not in seen:
                seen.append(i)
    return seen

def cocktail_is_available(item):
    ids = item.get("ingredient_ids") or []
    if not ids:
        return True
    return all(ingredients.get(i, {}).get("available", False) for i in ids)

def recompute_availability():
    """Recompute every cocktail's derived 'available' flag from its ingredients. Returns True if anything changed."""
    changed = False
    for item_id, item in bar_menu.items():
        if item_id == "settings":
            continue
        new_available = cocktail_is_available(item)
        if item.get("available") != new_available:
            item["available"] = new_available
            changed = True
    return changed

def slugify_ingredient(name):
    slug = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", slug).strip("_").lower() or "ingredient"
    base, i, candidate = slug, 2, slug
    while candidate in ingredients:
        candidate = f"{base}_{i}"
        i += 1
    return candidate

def slugify(name):
    slug = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", slug).strip("_").lower() or "cocktail"
    base, i, candidate = slug, 2, slug
    while candidate in bar_menu:
        candidate = f"{base}_{i}"
        i += 1
    return candidate

recompute_availability()

orders = []
_order_seq = 0

TRENDING_TOP_N     = 3
TRENDING_MIN_COUNT = 2

def compute_trending():
    counts = Counter(o["id"] for o in orders)
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])[:TRENDING_TOP_N]
    return [cocktail_id for cocktail_id, count in ranked if count >= TRENDING_MIN_COUNT]

def broadcast_trending():
    socketio.emit("trending_update", compute_trending())


# ── Spotify helpers ──────────────────────────────────────────────────────────
def get_token():
    if state["access_token"] and time.time() < state["token_expiry"] - 60:
        return state["access_token"]
    if state["refresh_token"]:
        r = req.post("https://accounts.spotify.com/api/token", data={
            "grant_type":    "refresh_token",
            "refresh_token": state["refresh_token"],
            "client_id":     CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        })
        if r.ok:
            d = r.json()
            state["access_token"] = d["access_token"]
            state["token_expiry"]  = time.time() + d["expires_in"]
            if "refresh_token" in d:
                state["refresh_token"] = d["refresh_token"]
            return state["access_token"]
    return None

def spotify_headers():
    return {"Authorization": f"Bearer {get_token()}", "Content-Type": "application/json"}

def get_devices():
    r = req.get("https://api.spotify.com/v1/me/player/devices", headers=spotify_headers())
    return r.json().get("devices", []) if r.ok else []

def pick_device():
    devices = get_devices()
    if not devices:
        return None
    active = next((d for d in devices if d["is_active"]), None)
    return (active or devices[0])["id"]

def fetch_now_playing():
    if not get_token():
        return None
    r = req.get("https://api.spotify.com/v1/me/player/currently-playing", headers=spotify_headers())
    if r.status_code != 200 or not r.text:
        return None
    d = r.json()
    item = d.get("item")
    if not item:
        return None
    return {
        "uri":        item["uri"],
        "name":       item["name"],
        "artist":     ", ".join(a["name"] for a in item["artists"]),
        "cover":      item["album"]["images"][1]["url"] if len(item["album"]["images"]) > 1
                      else (item["album"]["images"][0]["url"] if item["album"]["images"] else ""),
        "is_playing": d.get("is_playing", False),
    }

def dequeue_played(uri):
    """Drop everything up to and including `uri` from our pending queue - it has started playing."""
    idx = next((i for i, t in enumerate(state["queue"]) if t.get("uri") == uri), None)
    if idx is not None:
        del state["queue"][:idx + 1]
        socketio.emit("queue_update", state["queue"])

def watch_now_playing():
    last_uri = None
    while True:
        try:
            np = fetch_now_playing()
            if np != state["now_playing"]:
                state["now_playing"] = np
                socketio.emit("now_playing", np)

            new_uri = np.get("uri") if np else None
            if new_uri and new_uri != last_uri:
                dequeue_played(new_uri)
            last_uri = new_uri
        except Exception as e:
            print("Erreur now_playing:", e)
        time.sleep(3)


# ── Routes auth ──────────────────────────────────────────────────────────────
@app.route("/login")
def login():
    params = {
        "client_id":     CLIENT_ID,
        "response_type": "code",
        "redirect_uri":  REDIRECT_URI,
        "scope":         SCOPE,
        "show_dialog":   "true",
    }
    url = "https://accounts.spotify.com/authorize?" + "&".join(f"{k}={v}" for k, v in params.items())
    return redirect(url)

@app.route("/callback")
def callback():
    code = request.args.get("code")
    r = req.post("https://accounts.spotify.com/api/token", data={
        "grant_type":   "authorization_code",
        "code":         code,
        "redirect_uri": REDIRECT_URI,
        "client_id":     CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    })
    if r.ok:
        d = r.json()
        state["access_token"]  = d["access_token"]
        state["refresh_token"] = d["refresh_token"]
        state["token_expiry"]  = time.time() + d["expires_in"]
        state["device_id"]     = pick_device()
        return redirect("/admin")
    return f"Erreur auth Spotify : {r.text}", 400


# ── Jukebox ──────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("jukebox.html")

@app.route("/search")
def search():
    q = request.args.get("q", "")
    token = get_token()

    print("Recherche:", q)
    print("Token présent:", bool(token))
    if not q or not get_token():
        return jsonify([])
    r = req.get("https://api.spotify.com/v1/search",
                params={"q": q, "type": "track", "limit": 8},
                headers=spotify_headers())
    if not r.ok:
        return jsonify([])
    tracks = r.json()["tracks"]["items"]
    return jsonify([{
        "id":     t["id"],
        "name":   t["name"],
        "artist": ", ".join(a["name"] for a in t["artists"]),
        "album":  t["album"]["name"],
        "cover":  t["album"]["images"][1]["url"] if len(t["album"]["images"]) > 1 else "",
        "uri":    t["uri"],
    } for t in tracks])

@app.route("/add", methods=["POST"])
def add_to_queue():
    data = request.get_json()
    uri  = data.get("uri")
    token = get_token()
    if not uri or not token:
        return jsonify({"ok": False, "error": "Non connecté à Spotify"}), 400

    device_id = state["device_id"] or pick_device()
    params = {"device_id": device_id} if device_id else {}
    r = req.post(f"https://api.spotify.com/v1/me/player/queue?uri={uri}",
                 headers=spotify_headers(), params=params)
    if r.ok or r.status_code == 204:
        track_info = {
            "uri":    uri,
            "name":   data.get("name"),
            "artist": data.get("artist"),
            "cover":  data.get("cover"),
            "added":  time.strftime("%H:%M"),
        }
        state["queue"].append(track_info)
        socketio.emit("queue_update", state["queue"])
        return jsonify({"ok": True, "position": len(state["queue"])})
    return jsonify({"ok": False, "error": r.text}), 400


# ── Carte du bar ─────────────────────────────────────────────────────────────
@app.route("/bar")
def bar():
    return render_template("bar.html")

@app.route("/api/menu")
def api_menu():
    return jsonify(bar_menu)

@app.route("/api/menu/propose", methods=["POST"])
def propose_cocktail():
    data   = request.get_json() or {}
    name   = (data.get("name") or "").strip()[:40]
    pseudo = (data.get("pseudo") or "").strip()[:20]
    if not name:
        return jsonify({"ok": False, "error": "Un nom, quand même"}), 400
    if not pseudo:
        return jsonify({"ok": False, "error": "Signe ta création"}), 400

    item_id = slugify(name)
    item = {
        "name":           name,
        "price":          0,
        "emoji":          (data.get("emoji") or "🧪").strip()[:4] or "🧪",
        "description":    (data.get("description") or "").strip()[:150],
        "recipe":         (data.get("recipe") or "").strip()[:300],
        "tags":           [],
        "ingredient_ids": normalize_ingredient_ids(data.get("ingredient_ids")),
        "user_created":   True,
        "proposed_by":    pseudo,
    }
    item["available"] = cocktail_is_available(item)
    bar_menu[item_id] = item
    save_menu()
    socketio.emit("menu_update", bar_menu)
    return jsonify({"ok": True, "id": item_id})


@app.route("/order", methods=["POST"])
def order():
    global _order_seq
    data    = request.get_json()
    item    = bar_menu.get(data.get("id"))
    pseudo  = (data.get("pseudo") or "").strip()[:20]
    comment = (data.get("comment") or "").strip()[:100]
    if not item or not item["available"]:
        return jsonify({"ok": False}), 400
    if not pseudo:
        return jsonify({"ok": False, "error": "Pseudo requis"}), 400
    _order_seq += 1
    ingredient_names = [ingredients.get(iid, {}).get("name", iid) for iid in item.get("ingredient_ids") or []]
    order_obj = {
        "order_id":         _order_seq,
        "id":               data["id"],
        "name":             item["name"],
        "emoji":            item["emoji"],
        "pseudo":           pseudo,
        "comment":          comment,
        "time":             time.strftime("%H:%M"),
        "paid":             False,
        "user_created":     bool(item.get("user_created")),
        "ingredient_names": ingredient_names,
        "description":      item.get("description", ""),
        "recipe":           item.get("recipe", ""),
    }
    orders.append(order_obj)
    socketio.emit("new_order", order_obj)
    notify_new_order(order_obj)
    broadcast_trending()
    return jsonify({"ok": True})


# ── Admin ─────────────────────────────────────────────────────────────────────
@app.route("/admin")
def admin():
    return render_template("admin.html",
                           authenticated=bool(get_token()),
                           devices=get_devices() if get_token() else [])

@app.route("/admin/cocktails")
def admin_cocktails():
    return render_template("admin_cocktails.html")

@app.route("/api/admin/menu", methods=["POST"])
def update_menu():
    data = request.get_json()
    item_id = data.get("id")
    if item_id in bar_menu and item_id != "settings":
        item = bar_menu[item_id]
        if "price" in data:
            try:
                item["price"] = float(data["price"])
            except (TypeError, ValueError):
                pass
        if "name" in data:
            item["name"] = data["name"].strip() or item["name"]
        if "emoji" in data:
            item["emoji"] = data["emoji"].strip() or item["emoji"]
        if "description" in data:
            item["description"] = data["description"].strip()
        if "recipe" in data:
            item["recipe"] = data["recipe"].strip()
        if "tags" in data:
            item["tags"] = normalize_tags(data["tags"])
        if "ingredient_ids" in data:
            item["ingredient_ids"] = normalize_ingredient_ids(data["ingredient_ids"])
        item["available"] = cocktail_is_available(item)
        save_menu()
        socketio.emit("menu_update", bar_menu)
        return jsonify({"ok": True})
    return jsonify({"ok": False}), 404

@app.route("/api/admin/menu/create", methods=["POST"])
def create_menu_item():
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Nom requis"}), 400

    try:
        price = float(data.get("price", 0))
    except (TypeError, ValueError):
        price = 0

    item_id = slugify(name)
    item = {
        "name":           name,
        "price":          price,
        "emoji":          (data.get("emoji") or "🍹").strip() or "🍹",
        "description":    (data.get("description") or "").strip(),
        "recipe":         (data.get("recipe") or "").strip(),
        "tags":           normalize_tags(data.get("tags")),
        "ingredient_ids": normalize_ingredient_ids(data.get("ingredient_ids")),
    }
    item["available"] = cocktail_is_available(item)
    bar_menu[item_id] = item
    save_menu()
    socketio.emit("menu_update", bar_menu)
    return jsonify({"ok": True, "id": item_id})

@app.route("/api/admin/settings", methods=["POST"])
def update_settings():
    data = request.get_json() or {}
    settings = bar_menu.setdefault("settings", {})
    if "category_order" in data and isinstance(data["category_order"], list):
        settings["category_order"] = [str(t).strip().lower() for t in data["category_order"] if str(t).strip()]
    save_menu()
    socketio.emit("menu_update", bar_menu)
    return jsonify({"ok": True})

@app.route("/api/admin/menu/delete", methods=["POST"])
def delete_menu_item():
    data = request.get_json() or {}
    item_id = data.get("id")
    if not item_id or item_id == "settings" or item_id not in bar_menu:
        return jsonify({"ok": False}), 404
    del bar_menu[item_id]
    save_menu()
    socketio.emit("menu_update", bar_menu)
    return jsonify({"ok": True})


# ── Ingrédients ─────────────────────────────────────────────────────────────
@app.route("/admin/ingredients")
def admin_ingredients():
    return render_template("admin_ingredients.html")

@app.route("/api/ingredients")
def api_ingredients():
    return jsonify(ingredients)

@app.route("/api/admin/ingredients/create", methods=["POST"])
def create_ingredient():
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()[:30]
    if not name:
        return jsonify({"ok": False, "error": "Nom requis"}), 400
    ing_id = slugify_ingredient(name)
    ingredients[ing_id] = {"name": name, "available": True, "allergens": normalize_tags(data.get("allergens"))}
    save_ingredients()
    socketio.emit("ingredients_update", ingredients)
    return jsonify({"ok": True, "id": ing_id})

@app.route("/api/admin/ingredients", methods=["POST"])
def update_ingredient():
    data = request.get_json() or {}
    ing_id = data.get("id")
    if ing_id not in ingredients:
        return jsonify({"ok": False}), 404
    if "name" in data:
        ingredients[ing_id]["name"] = data["name"].strip() or ingredients[ing_id]["name"]
    if "available" in data:
        ingredients[ing_id]["available"] = bool(data["available"])
    if "allergens" in data:
        ingredients[ing_id]["allergens"] = normalize_tags(data["allergens"])
    save_ingredients()
    changed = recompute_availability()
    if changed:
        save_menu()
        socketio.emit("menu_update", bar_menu)
    socketio.emit("ingredients_update", ingredients)
    return jsonify({"ok": True})

@app.route("/api/admin/ingredients/delete", methods=["POST"])
def delete_ingredient():
    data = request.get_json() or {}
    ing_id = data.get("id")
    if ing_id not in ingredients:
        return jsonify({"ok": False}), 404
    del ingredients[ing_id]
    save_ingredients()
    for item_id, item in bar_menu.items():
        if item_id == "settings":
            continue
        ids = item.get("ingredient_ids")
        if ids and ing_id in ids:
            ids.remove(ing_id)
    recompute_availability()
    save_menu()
    socketio.emit("menu_update", bar_menu)
    socketio.emit("ingredients_update", ingredients)
    return jsonify({"ok": True})

@app.route("/api/admin/orders")
def get_orders():
    return jsonify(orders)

@app.route("/api/admin/queue")
def get_queue():
    return jsonify(state["queue"])

@app.route("/api/admin/device", methods=["POST"])
def set_device():
    data = request.get_json()
    state["device_id"] = data.get("device_id")
    return jsonify({"ok": True})

@app.route("/api/admin/clear_orders", methods=["POST"])
def clear_orders():
    orders.clear()
    socketio.emit("orders_cleared")
    broadcast_trending()
    return jsonify({"ok": True})

@app.route("/api/admin/orders/mark_paid", methods=["POST"])
def mark_order_paid():
    data = request.get_json() or {}
    order_id = data.get("order_id")
    order_obj = next((o for o in orders if o["order_id"] == order_id), None)
    if not order_obj:
        return jsonify({"ok": False}), 404
    order_obj["paid"] = bool(data.get("paid", True))
    socketio.emit("order_updated", order_obj)
    return jsonify({"ok": True})

@app.route("/api/admin/orders/delete", methods=["POST"])
def delete_order():
    data = request.get_json() or {}
    order_id = data.get("order_id")
    order_obj = next((o for o in orders if o["order_id"] == order_id), None)
    if not order_obj:
        return jsonify({"ok": False}), 404
    orders.remove(order_obj)
    socketio.emit("order_deleted", {"order_id": order_id})
    broadcast_trending()
    return jsonify({"ok": True})

@app.route("/api/trending")
def get_trending():
    return jsonify(compute_trending())


# ── SocketIO ──────────────────────────────────────────────────────────────────
@socketio.on("connect")
def on_connect():
    emit("queue_update",       state["queue"])
    emit("menu_update",        bar_menu)
    emit("ingredients_update", ingredients)
    emit("now_playing",        state["now_playing"])
    emit("trending_update",    compute_trending())

def watch_menu():
    global bar_menu, _menu_mtime

    while True:
        try:
            current_mtime = os.path.getmtime(MENU_FILE)

            if current_mtime != _menu_mtime:
                _menu_mtime = current_mtime

                bar_menu = load_menu()

                print("📋 Menu rechargé")

                socketio.emit("menu_update", bar_menu)

        except Exception as e:
            print("Erreur menu:", e)

        time.sleep(1)

def watch_ingredients():
    global ingredients, _ingredients_mtime

    while True:
        try:
            if os.path.exists(INGREDIENTS_FILE):
                current_mtime = os.path.getmtime(INGREDIENTS_FILE)

                if current_mtime != _ingredients_mtime:
                    _ingredients_mtime = current_mtime

                    ingredients = load_ingredients()

                    print("🧪 Ingrédients rechargés")

                    if recompute_availability():
                        save_menu()
                        socketio.emit("menu_update", bar_menu)

                    socketio.emit("ingredients_update", ingredients)

        except Exception as e:
            print("Erreur ingredients:", e)

        time.sleep(1)

if __name__ == "__main__":
    import socket
    ip = socket.gethostbyname(socket.gethostname())
    print(f"\n─ 🎉 PartyManager Dashboard ─")
    print(f"   Admin    → http://127.0.0.1:5000/admin")
    print(f"   Jukebox  → http://{ip}:5000/")
    print(f"   Bar      → http://{ip}:5000/bar")
    print(f"\n   IP   : {ip}")
    print(f"   Mode : {'🤝 Non lucratif' if get_mode() == 'nonprofit' else '💶 Officiel'} (menu.json → settings.mode)\n")
    threading.Thread(
    target=watch_menu,
    daemon=True
        ).start()
    threading.Thread(
    target=watch_ingredients,
    daemon=True
        ).start()
    threading.Thread(
    target=watch_now_playing,
    daemon=True
        ).start()
    socketio.run(app, host="0.0.0.0", port=5000, debug=False)