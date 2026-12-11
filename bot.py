import asyncio
import os
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from telegram import (
    InlineQueryResultMpeg4Gif,
    InlineQueryResultVideo,
    Update,
)
from telegram.ext import (
    Application, CommandHandler, ContextTypes, InlineQueryHandler,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("redgifs-inline")

BOT_TOKEN = os.environ["BOT_TOKEN"]
PORT = int(os.environ.get("PORT", 10000))
# Comma-separated Telegram user IDs. If empty, EVERYONE can use the bot.
ALLOWED = {int(x) for x in os.environ.get("ALLOWED_USERS", "").split(",") if x.strip()}
# "gallery" (grid of previews) or "list" (title + video rows)
DEFAULT_VIEW = os.environ.get("DEFAULT_VIEW", "gallery").lower()
if DEFAULT_VIEW not in ("gallery", "list"):
    DEFAULT_VIEW = "gallery"

PAGE_SIZE = 40  # Telegram allows max 50 results per answer
API = "https://api.redgifs.com/v2"
user_views: dict[int, str] = {}  # per-user override, resets on restart

if not ALLOWED:
    log.warning("ALLOWED_USERS is empty: the bot is open to everyone")


# ---- tiny health server so Render sees an open port / uptime pings work ----
class Health(BaseHTTPRequestHandler):
    def _ok(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        self._ok()
        self.wfile.write(b"ok")

    def do_HEAD(self):
        self._ok()

    def log_message(self, *args):
        pass


def serve_health():
    HTTPServer(("0.0.0.0", PORT), Health).serve_forever()


# ---- RedGifs client ----
class RedGifs:
    def __init__(self):
        self.token = None
        self.client = httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0"}, timeout=15, follow_redirects=True
        )

    async def _auth(self):
        r = await self.client.get(f"{API}/auth/temporary")
        r.raise_for_status()
        self.token = r.json()["token"]

    async def search(self, text: str, page: int) -> dict:
        for _ in range(2):
            if not self.token:
                await self._auth()
            r = await self.client.get(
                f"{API}/gifs/search",
                params={
                    "search_text": text,
                    "type": "g",  # gifs; without it the API may ignore the search term
                    "order": "trending",
                    "count": PAGE_SIZE,
                    "page": page,
                },
                headers={"Authorization": f"Bearer {self.token}"},
            )
            if r.status_code == 401:  # token expired, refresh and retry
                self.token = None
                continue
            r.raise_for_status()
            return r.json()
        return {"gifs": [], "pages": 0}


rg = RedGifs()


# ---- helpers ----
def is_allowed(user_id: int) -> bool:
    return not ALLOWED or user_id in ALLOWED


def parse_query(user_id: int, text: str):
    """'!l cats' -> list view, '!g cats' -> gallery view, else saved/default view."""
    low = text.lower()
    if low.startswith("!l "):
        return "list", text[3:].strip()
    if low.startswith("!g "):
        return "gallery", text[3:].strip()
    return user_views.get(user_id, DEFAULT_VIEW), text


def build_result(g: dict, view: str):
    urls = g.get("urls") or {}
    video = urls.get("sd") or urls.get("hd")
    thumb = urls.get("poster") or urls.get("thumbnail")
    if not video or not thumb:
        return None
    if view == "list":
        tags = g.get("tags") or []
        user = g.get("userName")
        return InlineQueryResultVideo(
            id=g["id"],
            video_url=video,
            mime_type="video/mp4",
            thumbnail_url=thumb,
            title=", ".join(tags[:3]) or user or "RedGif",
            description=f"by {user}" if user else None,
        )
    return InlineQueryResultMpeg4Gif(
        id=g["id"],
        mpeg4_url=video,
        thumbnail_url=thumb,
        thumbnail_mime_type="image/jpeg",
    )


# ---- handlers ----
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id):
        return
    me = await ctx.bot.get_me()
    await update.effective_message.reply_text(
        f"Use me inline: type @{me.username} <search terms> in any chat.\n\n"
        "/view gallery or /view list - choose the result layout\n"
        "In a query, start with '!l ' (list) or '!g ' (gallery) to switch just that search.\n"
        "/id - show your Telegram user ID"
    )


async def my_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    # Open to everyone on purpose: you need it to fill in ALLOWED_USERS
    await update.effective_message.reply_text(f"Your user ID: {update.effective_user.id}")


async def view_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid):
        return
    arg = (ctx.args[0].lower() if ctx.args else "")
    if arg in ("gallery", "list"):
        user_views[uid] = arg
        await update.effective_message.reply_text(f"View set to {arg}.")
    else:
        cur = user_views.get(uid, DEFAULT_VIEW)
        await update.effective_message.reply_text(
            f"Current view: {cur}\nUse /view gallery or /view list"
        )


async def inline(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.inline_query
    uid = q.from_user.id
    if not is_allowed(uid):
        await q.answer([], cache_time=0)
        return

    view, text = parse_query(uid, q.query.strip())
    if not text:
        await q.answer([], cache_time=0)
        return

    page = int(q.offset) if q.offset.isdigit() else 1
    try:
        data = await rg.search(text, page)
    except Exception:
        log.exception("search failed")
        await q.answer([], cache_time=0)
        return

    gifs = data.get("gifs", [])
    log.info("search %r page=%s total=%s first=%s", text, page, data.get("total"),
             gifs[0]["id"] if gifs else None)
    results = [r for r in (build_result(g, view) for g in data.get("gifs", [])) if r]
    # Telegram calls us again with next_offset when the user scrolls to the end
    next_offset = str(page + 1) if page < data.get("pages", 0) else ""
    await q.answer(results, cache_time=30, is_personal=True, next_offset=next_offset)


def main():
    # Python 3.14 no longer creates an event loop implicitly
    asyncio.set_event_loop(asyncio.new_event_loop())
    threading.Thread(target=serve_health, daemon=True).start()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("id", my_id))
    app.add_handler(CommandHandler("view", view_cmd))
    app.add_handler(InlineQueryHandler(inline))
    app.run_polling(allowed_updates=["message", "inline_query"])


if __name__ == "__main__":
    main()
