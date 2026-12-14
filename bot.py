#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ربات کاروسل اسلایدی تلگرام — نسخه گروهی
---------------------------------------
هر کاروسل = یک پیام (یک عکس) که با دکمه‌های ◀ ▶ عکسش عوض می‌شود.
دقیقاً مثل اسلاید‌شو: نقطه‌های پایین نشان می‌دهند اسلاید چندم هستی.

قابلیت‌ها:
- ساخت کاروسل از ۱ تا ۲۰ عکس (اسلایدی، نه آلبوم)
- ناوبری با دکمه ◀ / ▶ و نقطه‌ها، بدون ارسال پیام جدید
- کپشن جدا برای هر اسلاید + ویرایش آن
- افزودن / حذف اسلاید
- انتشار در کانال یا گروه بدون دیده شدن نام فرستنده (ربات می‌فرستد)
- کار در گروه: هر عضو کاروسل خودش را می‌سازد

نکته برای گروه:
در BotFather دستور /setprivacy را روی Disable بگذار،
ربات را به گروه اضافه و ادمین کن، و ALLOWED_USER_ID را خالی بگذار.

اجرا:
    BOT_TOKEN=xxxx python bot.py
"""

import asyncio
import io
import json
import os
import re
import logging
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from dotenv import load_dotenv
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
)
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
# کانال/گروه پیش‌فرض برای انتشار (اختیاری) — مثال: -1001234567890 یا @mychannel
FORWARD_CHAT_ID = os.getenv("FORWARD_CHAT_ID", "").strip()
# فقط این کاربر اجازه ساخت دارد (اختیاری) — برای گروه خالی بگذار
ALLOWED_USER_ID = os.getenv("ALLOWED_USER_ID", "").strip()
# 🔒 مالک ربات: فقط این کاربر می‌تواند «انتشار در کانال» و «حذف» انجام دهد.
# برای گروه اکیداً پیشنهاد می‌شود این را پر کنی تا بقیه نتوانند در کانالت پست بگذارند.
OWNER_ID = os.getenv("OWNER_ID", "").strip()
# (اختیاری) چند ادمین اضافه که اجازهٔ انتشار داشته باشند — با کاما جدا شود
ADMIN_IDS = {x for x in os.getenv("ADMIN_IDS", "").replace(",", " ").split() if x}

# ---------------- ذخیره‌سازی دائمی ----------------
# کاروسل‌ها در یک فایل JSON نگه داشته می‌شوند تا بعد از ری‌استارت هم زنده بمانند.
STATE_FILE = os.getenv("STATE_FILE", "state.json").strip() or "state.json"
# file = فقط روی دیسک | git = روی دیسک + کامیت به ریپو (برای GitHub Actions)
STATE_PERSIST = os.getenv("STATE_PERSIST", "file").strip().lower()
# فاصله‌ی بررسی و کامیت خودکار (ثانیه)
PERSIST_INTERVAL = int(os.getenv("PERSIST_INTERVAL", "90"))
# سقف تعداد کاروسل‌های نگهداری‌شده (قدیمی‌ترها حذف می‌شوند)
MAX_STORED = 500

if not BOT_TOKEN:
    raise SystemExit("❌ BOT_TOKEN تنظیم نشده! فایل .env بسازید یا متغیر محیطی BOT_TOKEN را ست کنید.")

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("carousel-bot")

try:
    MAX_PHOTOS = max(2, min(50, int(os.getenv("MAX_PHOTOS", "20"))))
except ValueError:
    MAX_PHOTOS = 20

# تلگرام در آلبوم ساده حداکثر ۱۰ عکس قبول می‌کند → برای بیشتر، تکه‌تکه می‌فرستیم
ALBUM_CHUNK = 10
BOT_VERSION = "v14 — کپشن همیشه دیده بشه"
MAX_CAPTION = 4096      # سقف ذخیره‌سازی کپشن (پیام rich تا ۳۲٬۷۶۸ کاراکتر اجازه می‌دهد)
CAPTION_HARD = 1024     # سقف کپشن رسانه در تلگرام (برای حالت جایگزین)

# ---------------- کاروسل نیتیو تلگرام (Rich Messages) ----------------
# Bot API 10.1+ متد sendRichMessage را دارد و بلوک «slideshow» آن
# دقیقاً همان کاروسل با فلش ◀ ▶ و نقطه‌های پایین است که تلگرام خودش رندر می‌کند.
# auto = اول تلاش می‌کند نیتیو بفرستد، اگر نشد حالت دکمه‌ای | off = فقط حالت دکمه‌ای
RICH_MODE = os.getenv("RICH_CAROUSEL", "auto").strip().lower()
API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}/"
RTL_RE = re.compile(r"[\u0600-\u06FF]")
FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
LRM = "\u200e"   # علامت چپ‌به‌راست
RLM = "\u200f"   # علامت راست‌به‌چپ


def bidi_fix(text: str) -> str:
    """فیلد کپشن فارسی + کلمات انگلیسی را مرتب می‌کند.

    تلگرام برای متن دوزبانه، نقطه‌ویرگول و پرانتز را جابه‌جا می‌کند.
    گذاشتن یک علامت نامرئی RTL در ابتدای هر خط این مشکل را حل می‌کند.
    """
    if not text:
        return text
    out = []
    for line in text.split("\n"):
        if not line.strip():
            out.append(line)
        elif RTL_RE.search(line):
            out.append(RLM + line)
        else:
            out.append(line)
    return "\n".join(out)

ADMIN_HELP = (
    "❌ نشد در <b>{dest}</b> منتشر کنم.\n\n"
    "تلگرام اجازه نمی‌ده ربات در کانالی که ادمین نیست پیام بذاره. "
    "این کار <b>فقط یک بار</b> لازمه:\n\n"
    "1️⃣ کانال رو باز کن → اسم کانال (بالا) → <b>Manage Channel</b>\n"
    "2️⃣ <b>Administrators</b> → <b>Add Administrator</b>\n"
    "3️⃣ یوزرنیم ربات رو سرچ کن و انتخابش کن\n"
    "4️⃣ فقط گزینه <b>Post Messages</b> کافیه → <b>Save</b>\n\n"
    "بعدش دوباره «📤 انتشار» رو بزن — از این به بعد با یک کلیک می‌ره."
)


# ---------------------------------------------------------------- ابزارها

def is_allowed(user_id: int) -> bool:
    if not ALLOWED_USER_ID:
        return True
    return str(user_id) == ALLOWED_USER_ID


def is_owner(user_id: int) -> bool:
    """مالک ربات؟ (اگر OWNER_ID تنظیم نشده باشد، هیچ‌کس مالک نیست — امن‌تر است)"""
    if not OWNER_ID:
        return False
    return str(user_id) == OWNER_ID


def can_publish(user_id: int) -> bool:
    """انتشار در کانال/زمان‌بندی/مدیریت مقصد — فقط مالک (و ادمین‌های اضافه)."""
    if not OWNER_ID and not ADMIN_IDS:
        return False          # ⛔ fail-closed: بدون تنظیم، هیچ‌کس منتشر نمی‌کند
    return is_owner(user_id) or str(user_id) in ADMIN_IDS


OWNER_HINT = (
    "🔒 <b>انتشار در کانال غیرفعاله.</b>\n\n"
    "برای امنیت، فقط کسی می‌تونه در کانال منتشر کنه که آیدیش در "
    "<code>OWNER_ID</code> ثبت شده باشه.\n\n"
    "<b>مدیر ربات چطور تنظیمش کنه؟</b>\n"
    "۱) آیدی خودت رو از @userinfobot بگیر\n"
    "۲) برو Settings → Secrets and variables → Actions\n"
    "۳) New repository secret → Name: <code>OWNER_ID</code> → Value: آیدی عددی\n"
    "۴) ربات رو یک‌بار دوباره اجرا کن"
)


def publish_denied_text() -> str:
    return OWNER_HINT if not OWNER_ID else "🔒 فقط مدیر ربات می‌تونه در کانال منتشر کنه."


def fa(n) -> str:
    """عدد → رقم فارسی."""
    return str(n).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


async def ack(query, text: str = None, alert: bool = False):
    """پاسخ به callback بدون خطا (چندبار صدا زدن مشکلی ندارد)."""
    try:
        await query.answer(text=text, show_alert=alert)
    except Exception:
        pass


def store(context: ContextTypes.DEFAULT_TYPE) -> dict:
    return context.bot_data.setdefault("carousels", {})


# ------------------------------------------------ ذخیره/بازیابی روی دیسک

def load_state(context: ContextTypes.DEFAULT_TYPE):
    path = Path(STATE_FILE)
    if not path.exists():
        logger.info("state file not found — starting fresh (%s)", STATE_FILE)
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("state file unreadable, starting fresh: %s", e)
        return
    carousels = {}
    for k, v in (raw.get("carousels") or {}).items():
        try:
            carousels[int(k)] = v
        except (TypeError, ValueError):
            continue
    context.bot_data["carousels"] = carousels
    context.bot_data["next_cid"] = int(raw.get("next_cid") or 1)
    context.bot_data["destinations"] = raw.get("destinations") or []
    context.bot_data["scheduled"] = raw.get("scheduled") or []
    logger.info("✅ %d کاروسل از فایل state بازیابی شد", len(carousels))


def save_state(context: ContextTypes.DEFAULT_TYPE):
    """نوشتن اتمیک روی دیسک. هر تغییری در کاروسل‌ها این را صدا می‌زند."""
    d = store(context)
    if len(d) > MAX_STORED:
        for k in sorted(d)[: len(d) - MAX_STORED]:
            d.pop(k, None)
    payload = {
        "next_cid": context.bot_data.get("next_cid", 1),
        "carousels": {str(k): v for k, v in d.items()},
        "destinations": context.bot_data.get("destinations", []),
        "scheduled": context.bot_data.get("scheduled", []),
    }
    try:
        path = Path(STATE_FILE)
        if path.parent and str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        logger.warning("save_state failed: %s", e)


def _git_push_state() -> bool:
    """کامیت و پوش state.json به ریپو (فقط حالت STATE_PERSIST=git)."""
    def run(*args, timeout=60):
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)

    if not Path(STATE_FILE).exists():
        return False
    try:
        run("git", "add", STATE_FILE)
        if run("git", "diff", "--cached", "--quiet").returncode == 0:
            return False  # تغییری نیست
        run(
            "git", "-c", "user.name=carousel-bot",
            "-c", "user.email=carousel-bot@users.noreply.github.com",
            "commit", "-m", "chore: state [skip ci]",
        )
        push = run("git", "push", "origin", "HEAD:main", timeout=90)
        if push.returncode != 0:
            # احتمالاً اجرای دیگری زودتر پوش کرده — یک‌بار ری‌بیس و تلاش دوباره
            logger.info("git push retry after rebase...")
            run("git", "pull", "--rebase", "origin", "main", timeout=90)
            push = run("git", "push", "origin", "HEAD:main", timeout=90)
        if push.returncode != 0:
            logger.warning("git push failed: %s", (push.stderr or "").strip()[:300])
            return False
        logger.info("💾 state در ریپو ذخیره شد")
        return True
    except Exception as e:
        logger.warning("git persistence failed: %s", e)
        return False


async def persist_loop(app: Application):
    """هر چند ثانیه اگر تغییری بوده، state را در ریپو کامیت می‌کند."""
    while True:
        await asyncio.sleep(max(20, PERSIST_INTERVAL))
        if STATE_PERSIST != "git":
            continue
        try:
            await asyncio.to_thread(_git_push_state)
        except Exception as e:
            logger.warning("persist loop error: %s", e)


async def post_shutdown(app: Application):
    """قبل از خاموش شدن (پایان اجرای Actions) وضعیت را ذخیره و پوش می‌کند."""
    try:
        save_state(app)
    except Exception as e:
        logger.warning("shutdown save failed: %s", e)
    if STATE_PERSIST == "git":
        try:
            await asyncio.to_thread(_git_push_state)
            logger.info("💾 وضعیت پیش از خاموش شدن ذخیره شد")
        except Exception as e:
            logger.warning("shutdown push failed: %s", e)


def _latest_commit_sha(repo: str, token: str):
    url = f"https://api.github.com/repos/{repo}/commits/main"
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return (json.loads(r.read().decode("utf-8")) or {}).get("sha")
    except Exception as e:
        logger.warning("update check failed: %s", e)
        return None


async def update_watch(app: Application):
    """اگر در ریپو کد تازه‌تری آپلود شد، ربات خودش را ری‌استارت می‌کند."""
    sha = os.getenv("GITHUB_SHA", "").strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if not (sha and repo):
        return  # فقط روی GitHub Actions
    token = os.getenv("GH_TOKEN", os.getenv("GITHUB_TOKEN", "")).strip()
    await asyncio.sleep(60)
    while True:
        latest = await asyncio.to_thread(_latest_commit_sha, repo, token)
        if latest and latest != sha:
            logger.info("🔄 کد تازه‌تری در ریپو هست (%s → %s) — ری‌استارت خودکار",
                        sha[:7], latest[:7])
            try:
                save_state(app)
                if STATE_PERSIST == "git":
                    await asyncio.to_thread(_git_push_state)
            except Exception:
                pass
            app.stop_running()
            return
        await asyncio.sleep(180)


async def post_init(app: Application):
    load_state(app)
    app.create_task(scheduler_loop(app))
    app.create_task(update_watch(app))
    if STATE_PERSIST == "git":
        app.create_task(persist_loop(app))
        logger.info("💾 ذخیره‌سازی دائمی روی گیت فعال است")
    else:
        logger.info("💾 ذخیره‌سازی دائمی روی فایل: %s", STATE_FILE)


def create_carousel(context, photos, captions=None, entities=None, creator_id=None,
                    global_caption=None, slide_captions=None, slide_entities=None) -> int:
    """کاروسل جدید: کپشن کلی (زیر کاروسل) + کپشن اختیاری برای هر اسلاید."""
    d = store(context)
    cid = context.bot_data.get("next_cid", 1)
    context.bot_data["next_cid"] = cid + 1
    n = len(photos)
    slides = list(slide_captions if slide_captions is not None else (captions or []))
    while len(slides) < n:
        slides.append("")
    ents_slides = list(slide_entities or [])
    while len(ents_slides) < n:
        ents_slides.append([])
    d[cid] = {
        "photos": list(photos),
        "captions": slides[:n],
        "slide_entities": ents_slides[:n],
        "global_caption": global_caption or "",
        "global_entities": list(entities or []),
        "caption_entities": list(entities or []),
        "owner_id": creator_id,
        "idx": 0,
        "chat_id": None,
        "message_id": None,
    }
    return cid


def global_caption_of(d: dict):
    """(متن، entity) کپشن کلی — با مهاجرت خودکار از ساختار قدیمی."""
    if "global_caption" in d:
        return (d.get("global_caption") or "",
                d.get("global_entities") or d.get("caption_entities") or [])
    caps = [c for c in (d.get("captions") or []) if c and c.strip()]
    if len(set(caps)) == 1:
        return caps[0], d.get("caption_entities") or []
    return "", []


def slide_caption_of(d: dict, idx: int):
    """(متن، entity) کپشن مخصوص یک اسلاید."""
    if "global_caption" not in d:
        caps = d.get("captions") or []
        if len({c for c in caps if c and c.strip()}) == 1:
            return "", []          # ساختار قدیمی: کپشن مشترک
    caps = d.get("captions") or []
    if 0 <= idx < len(caps) and caps[idx] and caps[idx].strip():
        ents = d.get("slide_entities") or []
        return caps[idx], (ents[idx] if idx < len(ents) else [])
    return "", []


def get_session(context: ContextTypes.DEFAULT_TYPE) -> dict:
    """سشن هر کاربر (در گروه هر عضو سشن جدای خودش را دارد)."""
    if "session" not in context.user_data:
        context.user_data["session"] = {
            "photos": [],
            "captions": [],
            "caption_entities": [],
            "global_caption": "",
            "global_entities": [],
            "state": "idle",   # idle | collecting | awaiting_text
            "cid": None,
            "pending": None,   # {"action": "add"|"cap"|"pub", "cid": int}
            "sched_dest": None,
            "status_chat_id": None,   # پیام وضعیتی که ویرایش می‌شود
            "status_message_id": None,
        }
    return context.user_data["session"]


def reset_session(s: dict):
    s["photos"] = []
    s["captions"] = []
    s["caption_entities"] = []
    s["global_caption"] = ""
    s["global_entities"] = []
    s["slide_entities"] = []
    s["state"] = "collecting"
    s["cid"] = None
    s["pending"] = None
    s["status_chat_id"] = None
    s["status_message_id"] = None


async def update_status(context, chat_id: int, text: str, kb=None):
    """یک پیام وضعیت ثابت که با هر عکس ویرایش می‌شود (نه پیام جدید)."""
    s = get_session(context)
    mid = s.get("status_message_id")
    if mid and s.get("status_chat_id") == chat_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id, message_id=mid, text=text, reply_markup=kb
            )
            return
        except BadRequest as e:
            if "not modified" in str(e).lower():
                return
        except Exception:
            pass
    try:
        msg = await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)
        s["status_chat_id"] = chat_id
        s["status_message_id"] = msg.message_id
    except Exception as e:
        logger.warning("update_status failed: %s", e)


# ---------------------------------------------------------------- کیبوردها

def collect_kb(s: dict) -> InlineKeyboardMarkup:
    n = len(s["photos"])
    rows = []
    if n:
        rows.append([InlineKeyboardButton(f"🎬 ساخت کاروسل ({n} عکس)", callback_data="build")])
        rows.append([
            InlineKeyboardButton("✏️ کپشن کلی", callback_data="cap_all"),
            InlineKeyboardButton("🗑 حذف آخرین عکس", callback_data="rm_last"),
        ])
        rows.append([InlineKeyboardButton("🖼 ارسال به صورت آلبوم", callback_data="send_album")])
    rows.append([InlineKeyboardButton("❌ پاک کردن و شروع دوباره", callback_data="cancel")])
    return InlineKeyboardMarkup(rows)


def carousel_kb(cid: int, idx: int, n: int, mode: str = "media") -> InlineKeyboardMarkup:
    """در حالت نیتیو فقط ⚙️؛ در حالت جایگزین ردیف باریک ◀ ⚙️ ▶."""
    if mode == "rich":
        return InlineKeyboardMarkup([[InlineKeyboardButton("⚙️", callback_data=f"c|{cid}|menu")]])
    row = []
    if n > 1:
        row.append(InlineKeyboardButton("◀️", callback_data=f"c|{cid}|p"))
    row.append(InlineKeyboardButton("⚙️", callback_data=f"c|{cid}|menu"))
    if n > 1:
        row.append(InlineKeyboardButton("▶️", callback_data=f"c|{cid}|n"))
    return InlineKeyboardMarkup([row])


def menu_kb(cid: int, idx: int, n: int, mode: str = "media", user_id=None,
            creator_id=None) -> InlineKeyboardMarkup:
    """منوی ⚙️ — دکمه‌های انتشار فقط برای مالک ربات دیده می‌شوند."""
    rows = [
        [InlineKeyboardButton("✏️ کپشن کلی (زیر کاروسل)", callback_data=f"c|{cid}|cap")],
        [InlineKeyboardButton("✏️ کپشن هر اسلاید", callback_data=f"c|{cid}|pcap")],
        [
            InlineKeyboardButton("➕ عکس", callback_data=f"c|{cid}|add"),
            InlineKeyboardButton("➖ حذف این اسلاید", callback_data=f"c|{cid}|rem"),
        ],
    ]
    rows.append([InlineKeyboardButton("👁 پیش‌نمایش قبل از انتشار", callback_data=f"c|{cid}|prev")])
    rows.append([InlineKeyboardButton("🧩 چیدمان کپشن اسلایدها", callback_data=f"c|{cid}|lay")])
    if user_id is not None and can_publish(user_id):
        rows.append([InlineKeyboardButton("📤 انتشار فوری", callback_data=f"c|{cid}|pub")])
        rows.append([InlineKeyboardButton("⏰ زمان‌بندی انتشار", callback_data=f"c|{cid}|sched")])
        rows.append([InlineKeyboardButton("🗑 پاک کردن کاروسل", callback_data=f"c|{cid}|del")])
    elif creator_id is not None and str(creator_id) == str(user_id):
        rows.append([InlineKeyboardButton("🗑 پاک کردن کاروسل", callback_data=f"c|{cid}|del")])
    rows.append([InlineKeyboardButton("✖️ بستن", callback_data=f"c|{cid}|close")])
    return InlineKeyboardMarkup(rows)


# ---------------------------------------------------------------- کاروسل نیتیو

def _api_sync(method: str, payload: dict) -> dict:
    """فراخوانی مستقیم Bot API (برای متدهایی که کتابخانه هنوز ندارد)."""
    req = urllib.request.Request(
        API_BASE + method,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except Exception:
            raise RuntimeError(f"HTTP {e.code}: {raw[:200]}")
    if not body.get("ok"):
        raise RuntimeError(body.get("description") or str(body)[:200])
    return body.get("result") or {}


async def tg_api(method: str, payload: dict) -> dict:
    return await asyncio.to_thread(_api_sync, method, payload)


def carousel_caption(d: dict) -> str:
    """کپشن کلی کاروسل (متنی که یک‌بار زیر اسلایدشو می‌آید)."""
    cap, _ = global_caption_of(d)
    return (cap or "")[:MAX_CAPTION]


def slides_of(d: dict) -> list:
    """فهرست (متن، entity) کپشن هر اسلاید."""
    return [slide_caption_of(d, i) for i in range(len(d.get("photos") or []))]



# ---------------------------------------------------------------- کپشن هوشمند
# کپشن به RichText واقعی تلگرام تبدیل می‌شود: لینک، اسپویلر، بولد، ایتالیک،
# کد، نقل‌قول، لیست، تیتر و ... — نه متن ساده.

# هر مدل لینکی: با پروتکل، بدون پروتکل، www، آی‌پی، ایمیل، تلگرام، تل، …
LINK_RE = r"""(?:[A-Za-z][A-Za-z0-9+.\-]{1,15}://|mailto:|tel:)[^\s<>"'`]{2,}"""

MD_INLINE = re.compile(
    r"(?P<code>`[^`\n]+`)"
    r"|(?P<link>\[[^\]\n]+\]\([^)\s]+\))"
    r"|(?P<angle><[^\s<>]+>)"
    r"|(?P<bold>\*\*[^\n]+?\*\*|__[^\n]+?__)"
    r"|(?P<strike>~~[^\n]+?~~)"
    r"|(?P<spoiler>\|\|[^\n]+?\|\|)"
    r"|(?P<marked>==[^\n]+?==)"
    r"|(?P<italic>\*[^*\n]+?\*|_[^_\n]+?_)"
    r"|(?P<scheme>" + LINK_RE + r")"
    r"|(?P<email>(?<![\w.@])[\w.+\-]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,24})"
    r"|(?P<ip>(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?:[/?#][^\s<>\"'`]*)?)"
    r"|(?P<www>(?<![\w@./:\-])www\.[^\s<>\"'`]+)"
    r"|(?P<domain>(?<![\w@./:\-])(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:[A-Za-z]{2,24}|ایران)(?::\d{1,5})?(?:[/?#][^\s<>\"'`]*)?)"
    r"|(?P<mention>@[A-Za-z0-9_]{4,32})"
    r"|(?P<hashtag>#[^\s#@*_`]+)"
)

_BULLET = re.compile(r"^(?:[-*+]|\d{1,3}[.)])\s+(.*)$")

# نویسه‌هایی که آخر لینک می‌آیند ولی جزو لینک نیستند
_URL_TRIM = ".,;:!?؟،؛…»«\"'”’*_~|"


def _trim_url(u: str) -> str:
    u = (u or "").strip()
    while u and u[-1] in _URL_TRIM:
        u = u[:-1]
    for a, b in (("(", ")"), ("[", "]"), ("{", "}")):
        while u.endswith(b) and u.count(b) > u.count(a):
            u = u[:-1]
    while u and u[-1] in _URL_TRIM:
        u = u[:-1]
    return u


def url_entity(raw: str, display: str = None):
    """هر شکل لینکی → entity درست تلگرام (url / ایمیل / تلفن)."""
    core = _trim_url(raw)
    if core.startswith("<") and core.endswith(">"):
        core = _trim_url(core[1:-1])
    if not core:
        return display or raw
    show = display if display is not None else core
    low = core.lower()
    if low.startswith("mailto:"):
        return {"type": "email_address", "text": show, "email_address": core[7:]}
    if low.startswith("tel:"):
        return {"type": "phone_number", "text": show, "phone_number": core[4:]}
    if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?:[/?#].*)?", core):
        return {"type": "url", "text": show, "url": "http://" + core}
    if "://" not in core:
        core = "https://" + core.lstrip("/")
    return {"type": "url", "text": show, "url": core}


def _collapse(parts):
    """لیست تکه‌ها → شکل معتبر RichText (رشته یا آرایه)."""
    merged = []
    for x in parts:
        if isinstance(x, str):
            if not x:
                continue
            if merged and isinstance(merged[-1], str):
                merged[-1] += x
                continue
        merged.append(x)
    if not merged:
        return ""
    return merged[0] if len(merged) == 1 else merged


def md_inline(text: str):
    """مارک‌داون درون‌خطی → RichText (لینک، اسپویلر، بولد، کد، …)."""
    if not text:
        return ""
    out, pos = [], 0
    for m in MD_INLINE.finditer(text):
        if m.start() > pos:
            out.append(text[pos:m.start()])
        kind, v = m.lastgroup, m.group(0)
        if kind == "code":
            out.append({"type": "code", "text": v[1:-1]})
        elif kind == "link":
            mm = re.match(r"\[([^\]]+)\]\(([^)\s]+)\)", v)
            out.append(url_entity(mm.group(2), mm.group(1)))
        elif kind in ("bold", "strike", "spoiler", "marked"):
            typ = {"bold": "bold", "strike": "strikethrough",
                   "spoiler": "spoiler", "marked": "marked"}[kind]
            out.append({"type": typ, "text": md_inline(v[2:-2])})
        elif kind == "italic":
            out.append({"type": "italic", "text": md_inline(v[1:-1])})
        elif kind in ("scheme", "www", "domain", "ip"):
            out.append(url_entity(v))
        elif kind == "angle":
            out.append(url_entity(v))
        elif kind == "email":
            out.append({"type": "email_address", "text": v, "email_address": v})
        elif kind == "mention":
            out.append({"type": "mention", "text": v, "username": v[1:]})
        elif kind == "hashtag":
            out.append({"type": "hashtag", "text": v, "hashtag": v[1:]})
        pos = m.end()
    if pos < len(text):
        out.append(text[pos:])
    return _collapse(out)


def _blocks_plain(text: str):
    return md_blocks(text)


def md_blocks(text: str):
    """مارک‌داون بلوکی → فهرست بلوک‌های rich (پاراگراف، تیتر، لیست، نقل‌قول، کد)."""
    lines = text.split("\n")
    blocks, para, i = [], [], 0

    def flush():
        nonlocal para
        if para:
            blocks.append({"type": "paragraph", "text": md_inline("\n".join(para))})
            para = []

    while i < len(lines):
        raw = lines[i]
        s = raw.strip()

        # بلوک کد
        if s.startswith("```"):
            flush()
            lang = s[3:].strip()
            body, i = [], i + 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1
            b = {"type": "pre", "text": "\n".join(body)}
            if lang:
                b["language"] = lang
            blocks.append(b)
            continue

        if not s:
            flush()
            i += 1
            continue

        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            flush()
            blocks.append({"type": "heading", "text": md_inline(m.group(2)),
                           "size": len(m.group(1))})
            i += 1
            continue

        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s):
            flush()
            blocks.append({"type": "divider"})
            i += 1
            continue

        if s.startswith(">"):
            flush()
            body = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                body.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            blocks.append({"type": "blockquote",
                           "blocks": [{"type": "paragraph", "text": md_inline("\n".join(body))}]})
            continue

        if _BULLET.match(s):
            flush()
            items = []
            while i < len(lines):
                mm = _BULLET.match(lines[i].strip())
                if not mm:
                    break
                items.append({"blocks": [{"type": "paragraph", "text": md_inline(mm.group(1))}]})
                i += 1
            blocks.append({"type": "list", "items": items})
            continue

        para.append(raw)
        i += 1

    flush()
    return blocks


# ---------- تبدیل entity های تلگرام (بولد/لینک/اسپویلری که با اپ زده شده) ----------

_ENT_MAP = {
    "bold": "bold", "italic": "italic", "underline": "underline",
    "strikethrough": "strikethrough", "spoiler": "spoiler", "marked": "marked",
    "code": "code", "pre": "code",
}


def _u16_index(text: str):
    """نقشهٔ offset یوانیکد UTF-16 → ایندکس پایتون."""
    idx, c = {}, 0
    for i, ch in enumerate(text):
        idx[c] = i
        c += 2 if ord(ch) > 0xFFFF else 1
    idx[c] = len(text)
    return idx


def normalize_entities(text: str, ents) -> list:
    """entity های تلگرام → بازه‌های ایندکس پایتون."""
    if not ents:
        return []
    umap = _u16_index(text)

    def conv(off):
        while off > 0 and off not in umap:
            off -= 1
        return umap.get(off, 0)

    out = []
    for e in ents:
        typ = e.get("type")
        s, ln = e.get("offset", 0), e.get("length", 0)
        if not ln:
            continue
        a, b = conv(s), conv(s + ln)
        if b <= a:
            continue
        out.append({"s": a, "e": b, "type": typ,
                    "url": e.get("url"),
                    "custom_emoji_id": e.get("custom_emoji_id")})
    out.sort(key=lambda x: (x["s"], -x["e"]))
    return out


def _wrap(e, child, text):
    typ = e["type"]
    if typ in _ENT_MAP:
        return {"type": _ENT_MAP[typ], "text": child}
    if typ in ("text_link", "url"):
        u = (e.get("url") or text).strip()
        if u and not re.match(r"^(https?://|tg://|mailto:|tel:)", u):
            u = "https://" + u
        return {"type": "url", "text": child, "url": u}
    if typ == "email":
        return {"type": "email_address", "text": child, "email_address": text}
    if typ == "phone_number":
        return {"type": "phone_number", "text": child, "phone_number": text}
    if typ == "mention":
        return {"type": "mention", "text": child, "username": text.lstrip("@")}
    if typ == "hashtag":
        return {"type": "hashtag", "text": child, "hashtag": text.lstrip("#")}
    if typ == "custom_emoji" and e.get("custom_emoji_id"):
        return {"type": "custom_emoji", "custom_emoji_id": e["custom_emoji_id"],
                "alternative_text": text}
    return child  # text_mention و بقیه: متن ساده می‌ماند


def _nest(text: str, ents: list):
    """entity های تودرتو → RichText."""
    out, pos, i = [], 0, 0
    while i < len(ents):
        e = ents[i]
        if e["s"] < pos:
            i += 1
            continue
        if e["s"] > pos:
            out.append(text[pos:e["s"]])
        inner = [x for x in ents[i + 1:] if x["s"] >= e["s"] and x["e"] <= e["e"]]
        body = text[e["s"]:e["e"]]
        child = _nest(body, [{"s": x["s"] - e["s"], "e": x["e"] - e["s"],
                              "type": x["type"], "url": x["url"],
                              "custom_emoji_id": x["custom_emoji_id"]} for x in inner])
        out.append(_wrap(e, child if child else body, body))
        pos = e["e"]
        i += 1 + len(inner)
    if pos < len(text):
        out.append(text[pos:])
    return _collapse(out)


def caption_to_blocks(text: str, ents=None) -> list:
    """کپشن کاربر → بلوک‌های rich.

    اول entity های خود تلگرام (چیزی که با دکمه‌های اپ فرمت کرده)،
    بعد مارک‌داون دستی. لینک‌ها در هر دو حالت واقعاً کلیک‌پذیر می‌شوند.
    """
    text = text or ""
    if not text.strip():
        return []

    # تلگرام خودش آدرس‌ها را entity می‌کند؛ اگر فقط همین‌ها باشند و کاربر
    # مارک‌داون نوشته باشد، باید مارک‌داون را جدی گرفت (وگرنه لینک‌ها می‌پرند).
    AUTO_TYPES = {"url", "email", "phone_number", "mention", "hashtag",
                  "bot_command", "cashtag"}
    manual = [e for e in (ents or []) if (e or {}).get("type") not in AUTO_TYPES]
    has_text_link = any((e or {}).get("type") == "text_link" for e in (ents or []))
    has_md = bool(re.search(r"\[[^\]\n]+\]\([^)\s]+\)|\*\*|__|~~|\|\||`", text))

    if has_md and not has_text_link:
        return md_blocks(text)          # مارک‌داون کاربر اولویت دارد

    ranges = normalize_entities(text, ents) if ents else []
    if not ranges:
        return md_blocks(text)

    # داخل تکه‌های ساده هم مارک‌داون را اجرا کن
    def _fix(node):
        if isinstance(node, str):
            return md_inline(node)
        if isinstance(node, list):
            return [_fix(x) for x in node]
        if isinstance(node, dict):
            if node.get("type") in ("url", "email_address", "phone_number",
                                    "mention", "hashtag", "code", "pre", "custom_emoji"):
                return node
            n = dict(node)
            if "text" in n:
                n["text"] = _fix(n["text"])
            return n
        return node

    def _seg(start: int, end: int):
        """یک تکهٔ ساده را با entity های خودش به پاراگراف تبدیل می‌کند."""
        seg = text[start:end]
        if not seg.strip():
            return None
        inner = [{"s": x["s"] - start, "e": x["e"] - start, "type": x["type"],
                  "url": x["url"], "custom_emoji_id": x["custom_emoji_id"]}
                 for x in ranges
                 if x["type"] not in ("blockquote", "expandable_blockquote")
                 and x["s"] >= start and x["e"] <= end]
        body = _fix(_nest(seg, inner)) if inner else _fix(seg)
        body = _collapse(flatten_parts(body))
        return {"type": "paragraph", "text": body} if body else None

    if ranges:
        quotes = [r for r in ranges if r["type"] in ("blockquote", "expandable_blockquote")]
        if quotes:
            blocks, pos = [], 0
            for q in sorted(quotes, key=lambda x: x["s"]):
                if q["s"] > pos:
                    seg = _seg(pos, q["s"])
                    if seg:
                        blocks.append(seg)
                inner = [{"s": x["s"] - q["s"], "e": x["e"] - q["s"], "type": x["type"],
                          "url": x["url"], "custom_emoji_id": x["custom_emoji_id"]}
                         for x in ranges
                         if x is not q and x["s"] >= q["s"] and x["e"] <= q["e"]
                         and x["type"] not in ("blockquote", "expandable_blockquote")]
                body = text[q["s"]:q["e"]]
                kind = "expandable_blockquote" if q["type"] == "expandable_blockquote" else "blockquote"
                blocks.append({"type": kind, "blocks": [
                    {"type": "paragraph", "text": _collapse(flatten_parts(_fix(_nest(body, inner) or body)))}]})
                pos = q["e"]
            if pos < len(text):
                seg = _seg(pos, len(text))
                if seg:
                    blocks.append(seg)
            return blocks

        return [{"type": "paragraph",
                 "text": _collapse(flatten_parts(_fix(_nest(text, ranges) or text)))}]

    return md_blocks(text)


def flatten_parts(parts):
    """آرایه‌های تودرتوی RichText را به یک لیست تخت تبدیل می‌کند."""
    out = []
    if isinstance(parts, list):
        for x in parts:
            if isinstance(x, list):
                out.extend(flatten_parts(x))
            else:
                out.append(x)
    else:
        out.append(parts)
    return out


def flatten_blocks(blocks: list):
    """همهٔ بلوک‌ها را در یک متن یک‌پارچه (با فرمت درون‌خطی) جمع می‌کند.

    برای وقتی که تلگرام بلوک‌های پیچیده (لیست/تیتر/نقل‌قول) را قبول نکند،
    ولی لینک و اسپویلر و بولد باید سر جایشان بمانند.
    """
    out = []
    for b in blocks or []:
        typ = b.get("type")
        if typ in ("paragraph", "heading", "pullquote", "footer"):
            out.append(b.get("text", ""))
        elif typ == "pre":
            out.append({"type": "code", "text": b.get("text", "")})
        elif typ in ("blockquote", "expandable_blockquote"):
            for ib in b.get("blocks", []):
                out.append(ib.get("text", ""))
                out.append("\n")
        elif typ == "list":
            for it in b.get("items", []):
                out.append("• ")
                for ib in it.get("blocks", []):
                    out.append(ib.get("text", ""))
                out.append("\n")
        elif typ == "divider":
            out.append("\n")
        out.append("\n")
    # حذف خط‌های خالی اضافی از دو سر
    while out and isinstance(out[0], str) and not out[0].strip():
        out.pop(0)
    while out and isinstance(out[-1], str) and not out[-1].strip():
        out.pop()
    out = flatten_parts(out)
    return _collapse(out) if out else ""


def plain_caption(text: str) -> str:
    """کپشن را به متن ساده تبدیل می‌کند ولی آدرس‌ها را دست‌نخورده نگه می‌دارد.

    آخرین سنگر: حتی اگر تلگرام هیچ فرمتی قبول نکند، لینک‌ها به‌صورت
    آدرس کامل می‌مانند و خودِ تلگرام کلیک‌پذیرشان می‌کند.
    """
    if not text:
        return ""
    s = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", r"\1 — \2", text)
    urls = []

    def keep(m):
        urls.append(m.group(0))
        return "\x01%d\x01" % (len(urls) - 1)

    s = re.sub(r"(?:[A-Za-z][A-Za-z0-9+.\-]{1,15}://|www\.)[^\s<>\"'`\x01]+", keep, s)
    s = re.sub(r"\*\*|__|~~|\|\||==|`", "", s)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", s)
    s = re.sub(r"(?m)^\s*>\s?", "", s)
    s = re.sub(r"(?m)^#{1,6}\s*", "", s)
    s = re.sub(r"\x01(\d+)\x01", lambda m: urls[int(m.group(1))], s)
    return s.strip()


def rich_to_plain(node) -> str:
    """RichText/بلوک‌ها → متن ساده که آدرس‌ها در آن کامل و کلیک‌پذیر می‌مانند."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(rich_to_plain(x) for x in node)
    if isinstance(node, dict):
        typ = node.get("type")
        if typ == "url":
            show = rich_to_plain(node.get("text")) or node.get("url", "")
            url = node.get("url", "")
            return url if show.strip() == url.strip() else f"{show} ({url})"
        if typ == "email_address":
            return node.get("email_address", "")
        if typ == "phone_number":
            return node.get("phone_number", "")
        if "text" in node:
            return rich_to_plain(node["text"])
        if "blocks" in node:
            sep = "\n" if typ in ("blockquote", "expandable_blockquote", "collage") else ""
            return sep.join(rich_to_plain(x) for x in node["blocks"])
        if typ == "list":
            out = []
            for it in node.get("items", []):
                out.append("• " + rich_to_plain(it.get("blocks", [])))
            return "\n".join(out)
        return ""
    return ""


def caption_entities_of(message) -> list:
    """entity های کپشن/متن پیام کاربر را به dict ساده تبدیل می‌کند."""
    src = list(getattr(message, "caption_entities", None)
               or getattr(message, "entities", None) or [])
    out = []
    for e in src:
        out.append({
            "type": getattr(e, "type", None),
            "offset": getattr(e, "offset", 0),
            "length": getattr(e, "length", 0),
            "url": getattr(e, "url", None),
            "custom_emoji_id": getattr(e, "custom_emoji_id", None),
        })
    return out


def layout_of(d: dict) -> str:
    """چیدمان کپشن اسلایدها: list | native | both"""
    return d.get("slide_layout") or "list"


def build_rich_message(photos, caption: str, style: str = "block", entities=None,
                       slides=None, layout: str = "list") -> dict:
    """ساخت پیام rich.

    style="rich"    → کپشن با فرمت کامل تلگرام (لینک، اسپویلر، بولد، لیست، نقل‌قول)
    style="block"   → متن ساده زیر کاروسل (رنگ عادی، خوانا در تم تاریک)
    style="caption" → متن به‌عنوان کپشن خودِ اسلایدشو (رنگ کم‌رنگ تلگرام)
    """
    def _flat(item):
        if not item:
            return ""
        txt, ents = item if isinstance(item, (tuple, list)) else (item, None)
        if not txt or not txt.strip():
            return ""
        return flatten_blocks(caption_to_blocks(txt, ents))

    slide_blocks, list_blocks = [], []
    for i, fid in enumerate(photos):
        blk = {"type": "photo", "photo": {"type": "photo", "media": fid}}
        flat = _flat(slides[i]) if (slides and i < len(slides)) else ""
        if flat:
            if layout in ("native", "both"):
                blk["caption"] = {"text": flat}
            if layout in ("list", "both"):
                list_blocks.append({"type": "paragraph", "text": [
                    {"type": "bold", "text": fa(i + 1)}, "   ", flat]})
        slide_blocks.append(blk)
    show = {"type": "slideshow", "blocks": slide_blocks}
    text = bidi_fix(caption) if caption else ""

    if style == "rich":
        blocks = [show] + caption_to_blocks(caption, entities) + list_blocks
    elif style == "para":
        flat = flatten_blocks(caption_to_blocks(caption, entities))
        blocks = [show] + ([{"type": "paragraph", "text": flat}] if flat else []) + list_blocks
    elif style == "richcap":
        flat = flatten_blocks(caption_to_blocks(caption, entities))
        blocks = [show] + list_blocks
        if flat:
            show["caption"] = {"text": flat}
    elif style == "caption":
        blocks = [show]
        if text:
            show["caption"] = {"text": text[:CAPTION_HARD]}
    else:
        blocks = [show]
        if text:
            if entities:
                flat = rich_to_plain(caption_to_blocks(caption, entities)) or plain_caption(caption)
            else:
                flat = plain_caption(caption)
            blocks.append({"type": "paragraph", "text": flat})
            blocks.extend(list_blocks)

    rich = {"blocks": blocks}
    if RTL_RE.search(caption or ""):
        rich["is_rtl"] = True
    return rich


def rich_menu_markup(cid: int) -> dict:
    return {"inline_keyboard": [[{"text": "⚙️", "callback_data": f"c|{cid}|menu"}]]}


def get_destinations(context) -> list:
    return context.bot_data.setdefault("destinations", [])


def remember_destination(context, chat_id, title: str):
    lst = get_destinations(context)
    lst[:] = [x for x in lst if str(x.get("id")) != str(chat_id)]
    lst.insert(0, {"id": chat_id, "title": title or str(chat_id)})
    del lst[5:]
    save_state(context)


async def preview_carousel(context, cid: int, chat_id) -> bool:
    """یک نسخهٔ کامل از کاروسل را در همین چت می‌فرستد (بدون ساخت کاروسل جدید)."""
    d = store(context).get(cid)
    if not d or not d.get("photos"):
        return False
    caption = carousel_caption(d)
    ents = global_caption_of(d)[1]
    slides = slides_of(d)
    photos = d["photos"]

    if RICH_MODE != "off" and len(photos) >= 2:
        for style in (["rich", "para", "richcap", "block"] if caption else ["rich"]):
            try:
                await tg_api("sendRichMessage", {
                    "chat_id": chat_id,
                    "rich_message": build_rich_message(photos, caption, style, ents,
                                                       slides, layout_of(d)),
                })
                return True
            except Exception as e:
                logger.warning("preview (%s) failed: %s", style, e)

    # جایگزین: عکس‌ها + کپشن کلی
    try:
        if len(photos) == 1:
            await context.bot.send_photo(chat_id=chat_id, photo=photos[0],
                                         caption=plain_caption(caption)[:CAPTION_HARD] or None)
        else:
            for group in album_chunks(context.bot, chat_id, photos,
                                      captions=[slides[i][0] for i in range(len(photos))]):
                await context.bot.send_media_group(chat_id=chat_id, media=group)
            if caption:
                await context.bot.send_message(chat_id=chat_id,
                                               text=plain_caption(caption)[:CAPTION_HARD])
        return True
    except Exception as e:
        logger.warning("preview fallback failed: %s", e)
        return False


async def publish_carousel(context, cid: int, dest) -> tuple:
    """ارسال کاروسل به مقصد. (موفق؟, عنوان مقصد, متن خطا)"""
    d = store(context).get(cid)
    if not d:
        return False, None, "کاروسل پیدا نشد."
    try:
        dest_id = int(dest)
    except (TypeError, ValueError):
        dest_id = str(dest).strip()

    title = None
    try:
        chat = await context.bot.get_chat(dest_id)
        title = getattr(chat, "title", None) or getattr(chat, "username", None)
    except Exception:
        pass

    ok = await send_carousel(context, dest_id, d["photos"], d["captions"],
                             with_menu=False, entities=global_caption_of(d)[1])
    if ok:
        remember_destination(context, dest_id, title)
        return True, title, None
    return False, title, "send failed"


def parse_when(text: str):
    """«14:30» یا «+30» یا «30» → زمان دقیق. None اگر نامعتبر بود."""
    s = (text or "").translate(FA_DIGITS).strip().replace("：", ":").replace("٫", ":")
    if not s:
        return None
    if s.startswith("+"):
        s = s[1:].strip()
    m = re.fullmatch(r"(\d{1,3})\s*(m|min|دقیقه|د)?", s)
    if m and (s.endswith(("m", "د", "دقیقه")) or (len(s) <= 3 and int(m.group(1)) <= 600)):
        minutes = int(m.group(1))
        if 0 < minutes <= 600:
            return time.time() + minutes * 60
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", s)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh < 24 and 0 <= mm < 60:
            now = datetime.now()
            target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            return target.timestamp()
    return None


def fmt_when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y/%m/%d — %H:%M")


def get_scheduled(app) -> list:
    return app.bot_data.setdefault("scheduled", [])


async def send_rich_photos(bot, chat_id, photos, caption: str, entities=None,
                           slides=None, layout: str = "list") -> bool:
    """ارسال کاروسل نیتیو بدون نیاز به context (برای زمان‌بند)."""
    if len(photos) >= 2:
        for style in (["rich", "para", "richcap", "block"] if caption else ["block"]):
            try:
                await tg_api("sendRichMessage", {
                    "chat_id": chat_id,
                    "rich_message": build_rich_message(photos, caption, style, entities,
                                                       slides, layout),
                })
                return True
            except Exception as e:
                logger.warning("scheduled sendRichMessage (%s) failed: %s", style, e)
    try:
        if len(photos) == 1:
            await bot.send_photo(chat_id=chat_id, photo=photos[0], caption=caption or None)
        else:
            for group in album_chunks(bot, chat_id, photos, caption=caption):
                await bot.send_media_group(chat_id=chat_id, media=group)
        return True
    except Exception as e:
        logger.warning("scheduled fallback failed: %s", e)
        return False


async def scheduler_loop(app):
    """هر ۲۰ ثانیه پست‌های زمان‌بندی‌شده را بررسی می‌کند."""
    while True:
        try:
            jobs = get_scheduled(app)
            if jobs:
                now = time.time()
                due = [j for j in jobs if j.get("when", 0) <= now]
                for job in due:
                    if not can_publish(job.get("user_id")):
                        jobs.remove(job)
                        save_state(app)
                        logger.warning("scheduled job %s dropped (no permission)", job.get("id"))
                        continue
                    ok = await send_rich_photos(
                        app.bot, job["chat_id"], job["photos"],
                        job.get("caption", ""), job.get("entities"),
                        job.get("slides"), job.get("layout", "list"))
                    jobs.remove(job)
                    save_state(app)
                    try:
                        await app.bot.send_message(
                            chat_id=job["user_id"],
                            text=(f"⏰ زمان انتشار رسید! کاروسل در <b>{job.get('title') or job['chat_id']}</b> "
                                  + ("منتشر شد ✅" if ok else "منتشر نشد ❌ (ربات ادمین هست؟)")),
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass
        except Exception as e:
            logger.warning("scheduler loop error: %s", e)
        await asyncio.sleep(20)


def add_scheduled(context, cid: int, dest, when: float, user_id: int):
    d = store(context).get(cid)
    if not d:
        return None
    jobs = context.bot_data.setdefault("scheduled", [])
    job = {
        "id": int(time.time() * 1000) % 10_000_000,
        "chat_id": dest,
        "title": None,
        "photos": list(d["photos"]),
        "caption": carousel_caption(d),
        "entities": global_caption_of(d)[1],
        "slides": slides_of(d),
        "layout": layout_of(d),
        "when": when,
        "user_id": user_id,
    }
    jobs.append(job)
    save_state(context)
    return job


async def refresh_carousel(context, cid: int) -> bool:
    """بازسازی کامل پیام کاروسل پس از هر تغییر (کپشن/افزودن/حذف)."""
    d = store(context).get(cid)
    if not d or not d.get("photos"):
        return False
    if d.get("mode") == "rich":
        n = len(d["photos"])
        if n < 2:
            # تک‌عکس: کاروسل معنا ندارد → پیام را با عکس معمولی عوض کن
            try:
                await context.bot.delete_message(chat_id=d["chat_id"], message_id=d["message_id"])
            except Exception:
                pass
            return await send_carousel(context, d["chat_id"], d["photos"], d["captions"],
                                       entities=d.get("caption_entities"))
        payload = {
            "chat_id": d["chat_id"],
            "message_id": d["message_id"],
            "rich_message": build_rich_message(
                d["photos"], carousel_caption(d), d.get("caption_style", "rich"),
                global_caption_of(d)[1], slides_of(d), layout_of(d)),
            "reply_markup": rich_menu_markup(cid),
        }
        try:
            await tg_api("editMessageText", payload)
            save_state(context)
            return True
        except Exception as e:
            logger.warning("editMessageText(rich) failed: %s", e)
            return False
    return await render_slide(context, cid, d["chat_id"], d["message_id"])


# ---------------------------------------------------------------- پردازش عکس

# کش بایت‌های عکس اصلی: file_id → bytes
_RAW_CACHE: dict = {}
# کش عکس آماده‌شده: "file_id|idx|n" → file_id جدید تلگرام
RENDER_CACHE_KEY = "render_cache"


async def fetch_raw(context, file_id: str) -> bytes:
    if file_id in _RAW_CACHE:
        return _RAW_CACHE[file_id]
    f = await context.bot.get_file(file_id)
    data = bytes(await f.download_as_bytearray())
    if len(_RAW_CACHE) > 80:
        _RAW_CACHE.clear()
    _RAW_CACHE[file_id] = data
    return data


def draw_decor(img: Image.Image, idx: int, n: int) -> Image.Image:
    """فلش‌های چپ/راست روی لبه‌ها + نقطه‌های نشانگر پایین عکس — دقیقاً مثل نمونه."""
    base = img.convert("RGBA")
    W, H = base.size
    if n < 2:
        return base.convert("RGB")

    r = max(14, int(min(W, H) * 0.052))
    cy = H // 2
    margin = max(6, int(W * 0.018))

    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # ---- فلش‌ها ----
    for side in ("l", "r"):
        cx = margin + r if side == "l" else W - margin - r
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(0, 0, 0, 115),
                  outline=(255, 255, 255, 90), width=max(1, int(r * 0.06)))
        h = r * 0.40
        o = r * 0.26
        if side == "l":
            pts = [(cx + o, cy - h), (cx + o, cy + h), (cx - o * 1.7, cy)]
        else:
            pts = [(cx - o, cy - h), (cx - o, cy + h), (cx + o * 1.7, cy)]
        d.polygon(pts, fill=(255, 255, 255, 245))

    # ---- نقطه‌ها ----
    dot_r = max(3, int(min(W, H) * 0.012))
    gap = dot_r * 3.2
    y = H - max(12, int(H * 0.055))
    x0 = W / 2 - ((n - 1) * gap) / 2
    span = ((n - 1) * gap) / 2 + dot_r * 2

    # رنگ نقطه‌ها بر اساس روشنایی پس‌زمینه (روی هر عکسی دیده شود)
    y0, y1 = int(max(0, y - dot_r * 3)), int(min(H, y + dot_r * 3))
    xa, xb = int(max(0, W / 2 - span - 4)), int(min(W, W / 2 + span + 4))
    sample = base.crop((xa, y0, xb, y1)).convert("L")
    pixels = list(sample.getdata())
    avg = (sum(pixels) / len(pixels)) if pixels else 128
    light_bg = avg > 145
    col_active = (0, 0, 0, 225) if light_bg else (255, 255, 255, 250)
    col_idle = (0, 0, 0, 105) if light_bg else (255, 255, 255, 120)

    for i in range(n):
        x = x0 + i * gap
        d.ellipse([x - dot_r, y - dot_r, x + dot_r, y + dot_r],
                  fill=col_active if i == idx else col_idle)

    return Image.alpha_composite(base, layer).convert("RGB")


async def prepared_photo(context, file_id: str, idx: int, n: int):
    """file_id عکس آماده را برمی‌گرداند؛ اگر نبود، عکس را می‌سازد و آپلود می‌کند."""
    if n < 2:
        return file_id  # تزئین لازم نیست
    cache = context.bot_data.setdefault(RENDER_CACHE_KEY, {})
    key = f"{file_id}|{idx}|{n}"
    if key in cache:
        return cache[key]
    raw = await fetch_raw(context, file_id)
    img = Image.open(io.BytesIO(raw))
    out = draw_decor(img, idx, n)
    bio = io.BytesIO()
    out.save(bio, format="JPEG", quality=92)
    bio.seek(0)
    bio.name = "slide.jpg"
    return ("file", bio, key)


# ---------------------------------------------------------------- نمایش اسلاید

def slide_caption(d: dict, idx: int):
    txt, _ = slide_caption_of(d, idx)
    return bidi_fix(txt[:CAPTION_HARD]) if txt and txt.strip() else None


async def render_slide(context, cid: int, chat_id: int, message_id: int) -> bool:
    """همان پیام را به اسلاید جاری تغییر می‌دهد (فلش و نقطه روی عکس کشیده می‌شود)."""
    d = store(context).get(cid)
    if not d or not d["photos"]:
        return False
    idx = d["idx"]
    n = len(d["photos"])
    cap = slide_caption(d, idx)
    prepared = await prepared_photo(context, d["photos"][idx], idx, n)

    if isinstance(prepared, str):
        media = InputMediaPhoto(media=prepared, caption=cap)
    else:
        _, bio, _ = prepared
        media = InputMediaPhoto(media=bio, caption=cap)

    try:
        msg = await context.bot.edit_message_media(
            chat_id=chat_id,
            message_id=message_id,
            media=media,
            reply_markup=carousel_kb(cid, idx, n),
        )
    except BadRequest as e:
        m = str(e).lower()
        if "not modified" in m or "unchange" in m:
            try:
                await context.bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id,
                    reply_markup=carousel_kb(cid, idx, n),
                )
            except Exception:
                pass
            return True
        logger.warning("render_slide failed: %s", e)
        return False

    # ذخیره file_id عکس آماده برای دفعات بعد (بدون آپلود مجدد)
    if not isinstance(prepared, str) and getattr(msg, "photo", None):
        context.bot_data.setdefault(RENDER_CACHE_KEY, {})[prepared[2]] = msg.photo[-1].file_id
    return True


def count_links(node) -> int:
    """چند لینک/ایمیل/منشن در یک RichText هست؟"""
    if isinstance(node, list):
        return sum(count_links(x) for x in node)
    if isinstance(node, dict):
        n = 1 if node.get("type") in ("url", "email_address", "phone_number", "mention") else 0
        return n + count_links(node.get("text"))
    return 0


def _count_links(ents, caption: str) -> int:
    n = sum(1 for e in (ents or []) if (e or {}).get("type") in ("url", "text_link"))
    if caption:
        n = max(n, count_links(caption_to_blocks(caption, ents)))
    return n


async def send_carousel(context, chat_id, photos, captions, with_menu: bool = True,
                        entities=None, creator_id=None, global_caption=None,
                        slides=None) -> bool:
    """کاروسل می‌فرستد: ترجیحاً نیتیو تلگرام (rich slideshow)، وگرنه حالت دکمه‌ای."""
    s_texts, s_ents = [], []
    for item in (slides or []):
        if isinstance(item, (tuple, list)) and len(item) == 2:
            s_texts.append(item[0] or "")
            s_ents.append(item[1] or [])
        else:
            s_texts.append(item or "")
            s_ents.append([])
    cid = create_carousel(context, photos, s_texts or captions, entities, creator_id,
                          global_caption=global_caption,
                          slide_captions=s_texts if slides else None,
                          slide_entities=s_ents)
    d = store(context)[cid]
    n = len(d["photos"])
    caption = carousel_caption(d)

    # ---- ۱) تلاش برای کاروسل نیتیو ----
    if RICH_MODE != "off" and n >= 2:
        styles = (["rich", "para", "richcap", "block"] if caption else ["block"])
        for style in styles:
            payload = {
                "chat_id": chat_id,
                "rich_message": build_rich_message(
                    d["photos"], caption, style, global_caption_of(d)[1],
                    slides_of(d), layout_of(d)),
            }
            if with_menu:
                payload["reply_markup"] = rich_menu_markup(cid)
            try:
                res = await tg_api("sendRichMessage", payload)
                d["mode"] = "rich"
                d["caption_style"] = style
                d["chat_id"] = (res.get("chat") or {}).get("id", chat_id)
                d["message_id"] = res.get("message_id")
                save_state(context)
                n_links = _count_links(global_caption_of(d)[1], caption)
                logger.info("✅ کاروسل نیتیو ارسال شد (%s, style=%s, لینک‌ها=%s)",
                            d["message_id"], style, n_links)
                return True
            except Exception as e:
                logger.warning("sendRichMessage با style=%s نشد: %s", style, e)

    # ---- ۲) حالت جایگزین: یک عکس با دکمه‌ها ----
    d["mode"] = "media"
    prepared = await prepared_photo(context, d["photos"][0], 0, n)
    photo = prepared if isinstance(prepared, str) else prepared[1]
    try:
        msg = await context.bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=slide_caption(d, 0),
            reply_markup=carousel_kb(cid, 0, n, d["mode"]) if with_menu else None,
        )
    except Exception as e:
        logger.exception("send_carousel failed: %s", e)
        store(context).pop(cid, None)
        return False
    if not isinstance(prepared, str) and getattr(msg, "photo", None):
        context.bot_data.setdefault(RENDER_CACHE_KEY, {})[prepared[2]] = msg.photo[-1].file_id
    d["chat_id"] = msg.chat_id
    d["message_id"] = msg.message_id
    save_state(context)
    return True


def album_chunks(bot, chat_id, photos, caption: str = "", captions=None):
    """ساخت بسته‌های حداکثر ۱۰تایی برای send_media_group (سقف تلگرام)."""
    groups, cur = [], []
    for i, fid in enumerate(photos):
        cap = None
        if captions:
            if i < len(captions) and captions[i].strip():
                cap = captions[i][:CAPTION_HARD]
        elif caption and not any(groups):
            cap = caption[:CAPTION_HARD] if i == 0 else None
        cur.append(InputMediaPhoto(media=fid, caption=cap))
        if len(cur) == ALBUM_CHUNK:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


async def send_album(context, chat_id, photos, captions) -> bool:
    """ارسال آلبوم کلاسیک — برای بیش از ۱۰ عکس، چند آلبوم پشت‌سرهم."""
    ok = True
    for group in album_chunks(context.bot, chat_id, photos, captions=captions):
        try:
            await context.bot.send_media_group(chat_id=chat_id, media=group)
        except Exception as e:
            logger.exception("send_album chunk failed: %s", e)
            ok = False
    return ok


# ---------------------------------------------------------------- دستورات

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text("⛔ شما اجازه استفاده از این ربات را ندارید.")
        return
    s = get_session(context)
    reset_session(s)
    await update.message.reply_text(
        "👋 سلام! من <b>کاروسل‌ساز</b> هستم.\n\n"
        f"📸 تا <b>{MAX_PHOTOS} عکس</b> برام بفرست.\n"
        "بعد روی دکمه <b>«🎬 ساخت کاروسل»</b> بزن.\n\n"
        "نتیجه یک <b>کاروسل نیتیو تلگرام</b> می‌شه: فلش‌های ◀ ▶ روی لبه‌ها و "
        "نقطه‌های پایین — با انگشت یا موس ورق می‌خوره، درست مثل نمونه‌ای که دیدی.\n\n"
        "بعدش می‌تونی کپشن هر اسلاید رو عوض کنی یا کل کاروسل رو <b>بدون دیده شدن نامت</b> "
        "توی کانال/گروه منتشر کنی.\n\n"
        f"🔗 نسخه: <code>{BOT_VERSION}</code>\n\n"
        "👇 عکس اول رو بفرست:",
        parse_mode="HTML",
        reply_markup=collect_kb(s),
    )


async def version_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id):
        return
    await update.message.reply_text(
        f"🤖 <b>نسخه:</b> <code>{BOT_VERSION}</code>\n"
        f"🔒 <b>قفل مالک:</b> {'فعال ✅' if OWNER_ID else 'تنظیم نشده ⚠️'}\n"
        f"🔗 <b>کپشن هوشمند:</b> فعال ✅\n"
        f"📤 <b>مقصدهای ذخیره‌شده:</b> {len(get_destinations(context))}\n"
        f"📸 <b>سقف عکس:</b> {MAX_PHOTOS}\n"
        f"⏰ <b>زمان‌بندی:</b> {len(get_scheduled(context))} مورد در انتظار",
        parse_mode="HTML",
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>چطور کار می‌کنه؟</b>\n\n"
        f"1️⃣ عکس‌ها رو بفرست (تا {MAX_PHOTOS} تا)\n"
        "🔗 کپشن با لینک/اسپویلر/بولد پشتیبانی می‌شه — نسخه: <code>" + BOT_VERSION + "</code>\n"
        "2️⃣ دکمه «🎬 ساخت کاروسل» رو بزن\n"
        "3️⃣ خود تلگرام کاروسل رو می‌سازه — با فلش و نقطه ورق می‌خوره\n"
        "4️⃣ «✏️ کپشن کلی» = یک متن مشترک زیر کل کاروسل\n"
        "5️⃣ «✏️ کپشن هر اسلاید» = متن مخصوص همون عکس (اختیاری)\n"
        "6️⃣ «👁 پیش‌نمایش» = خروجی نهایی رو ببین، بعد منتشر کن\n"
        "7️⃣ «🧩 چیدمان کپشن» = کپشن اسلایدها زیر کاروسل دیده بشه یا روی خود عکس\n"
        "   هر دو با <b>لینک، اسپویلر، بولد</b> و بقیهٔ فرمت‌های تلگرام کار می‌کنن\n"
        "5️⃣ «📤 انتشار» برای فرستادن به کانال یا گروه (بدون نام تو)\n\n"
        "دستورها:\n"
        "/start — شروع\n"
        "/new — کاروسل جدید\n"
        "/cancel — لغو\n"
        "/help — راهنما",
        parse_mode="HTML",
    )


async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """اگر کسی دستور را اشتباه تایپ کرد، راهنمایی کن (فقط در چت خصوصی)."""
    chat_type = update.effective_chat.type if update.effective_chat else "private"
    if chat_type in ("group", "supergroup"):
        return
    await update.message.reply_text(
        "🤔 این دستور رو نمی‌شناسم.\n\n"
        "برای شروع بنویس:  /start\n"
        "راهنما:  /help",
        reply_markup=collect_kb(get_session(context)),
    )


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = get_session(context)
    reset_session(s)
    s["state"] = "idle"
    await update.message.reply_text(
        "❌ لغو شد. برای شروع دوباره /new رو بزن.",
        reply_markup=collect_kb(s),
    )


# ---------------------------------------------------------------- دریافت عکس

async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id):
        return
    s = get_session(context)
    chat_type = update.effective_chat.type if update.effective_chat else "private"

    # در گروه: تا وقتی /start نزده، به عکس‌های معمولی کاری نداشته باش
    if s["state"] == "idle" and not s["pending"] and chat_type in ("group", "supergroup"):
        return

    file_id = update.message.photo[-1].file_id
    raw_cap = update.message.caption or ""
    cap_ents = caption_entities_of(update.message) if raw_cap else []
    cap = raw_cap if cap_ents else raw_cap.strip()

    # --- افزودن عکس به کاروسل موجود ---
    if s["pending"] and s["pending"]["action"] == "add":
        cid = s["pending"]["cid"]
        s["pending"] = None
        d = store(context).get(cid)
        if not d:
            await update.message.reply_text("⚠️ این کاروسل منقضی شده. از اول بساز.")
            return
        if len(d["photos"]) >= MAX_PHOTOS:
            await update.message.reply_text(f"⚠️ حداکثر {MAX_PHOTOS} عکس.")
            return
        d["photos"].append(file_id)
        d["captions"].append(cap)
        d.setdefault("slide_entities", []).append(cap_ents if cap else [])
        d["idx"] = len(d["photos"]) - 1
        save_state(context)
        await refresh_carousel(context, cid)
        return

    # --- جمع‌آوری عکس ---
    if s["state"] == "idle":
        s["state"] = "collecting"

    if len(s["photos"]) >= MAX_PHOTOS:
        await update_status(
            context, update.effective_chat.id,
            f"⚠️ به حداکثر {MAX_PHOTOS} عکس رسیدی. روی «🎬 ساخت کاروسل» بزن.",
            collect_kb(s),
        )
        return

    s["photos"].append(file_id)
    s["captions"].append(cap)
    s.setdefault("slide_entities", []).append(cap_ents if cap else [])
    n = len(s["photos"])
    await update_status(
        context,
        update.effective_chat.id,
        f"📸 <b>{n}</b> عکس ذخیره شد."
        + ("  |  📝 کپشن این اسلاید ثبت شد" if cap else "")
        + "\n\nعکس بعدی رو بفرست، یا روی «🎬 ساخت کاروسل» بزن:",
        collect_kb(s),
    )



# ---------------------------------------------------------------- تست کپشن

def _test_image(n: int) -> io.BytesIO:
    img = Image.new("RGB", (320, 200), (30, 90 + n * 40, 140))
    d = ImageDraw.Draw(img)
    d.text((20, 90), f"TEST {n}", fill=(255, 255, 255))
    bio = io.BytesIO()
    img.save(bio, format="JPEG", quality=70)
    bio.seek(0)
    bio.name = f"t{n}.jpg"
    return bio


def analyze_caption(text: str, ents=None) -> dict:
    """اطلاعات تشخیصی: چه چیزی واقعاً به ربات رسیده است؟"""
    types = {}
    for e in (ents or []):
        ty = (e or {}).get("type") or "?"
        types[ty] = types.get(ty, 0) + 1
    md_links = len(re.findall(r"\[[^\]\n]+\]\([^)\s]+\)", text or ""))
    bare = len(re.findall(r"(?:https?://|tg://|www\.)", text or ""))
    blocks = caption_to_blocks(text, ents)
    return {
        "len": len(text or ""),
        "types": types,
        "md_links": md_links,
        "bare": bare,
        "links": count_links(blocks),
        "blocks": [b.get("type") for b in blocks],
    }


async def run_caption_test(context, chat_id: int, text: str, ents=None) -> str:
    """کپشن را با همهٔ سطوح امتحان می‌کند و می‌گوید کدام‌ها کار می‌کنند."""
    fids, helpers = [], []
    try:
        for n in (1, 2):
            msg = await context.bot.send_photo(chat_id=chat_id, photo=_test_image(n))
            helpers.append(msg.message_id)
            fids.append(msg.photo[-1].file_id)
    except Exception as e:
        return f"❌ ساخت عکس تست نشد: {str(e)[:120]}"

    rows = []
    names = {
        "rich": "۱) فرمت کامل (تیتر + نقل‌قول + لیست + لینک)",
        "para": "۲) یک پاراگراف (بولد، اسپویلر، لینک)",
        "richcap": "۳) لینک داخل کپشن اسلایدشو",
        "block": "۴) متن ساده (آدرس خالی)",
    }
    for style in ("rich", "para", "richcap", "block"):
        payload = {"chat_id": chat_id,
                   "rich_message": build_rich_message(fids, text, style, ents)}
        try:
            res = await tg_api("sendRichMessage", payload)
            rows.append(f"✅ {names[style]}")
            mid = (res or {}).get("message_id")
            if mid:
                try:
                    await context.bot.delete_message(chat_id=chat_id, message_id=mid)
                except Exception:
                    pass
        except Exception as e:
            rows.append(f"❌ {names[style]}\n     <code>{str(e)[:110]}</code>")

    for mid in helpers:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass

    info = analyze_caption(text, ents)
    ents_line = "، ".join(f"{k}={v}" for k, v in sorted(info["types"].items())) or "هیچ"
    sample = (text or "").strip().replace("<", "&lt;").replace(">", "&gt;")[:180]
    return (
        f"🧪 <b>تست کپشن</b> — نسخهٔ <code>{BOT_VERSION}</code>\n\n"
        f"📏 طول متن: <b>{info['len']}</b>\n"
        f"🏷 entity های تلگرام ({sum(info['types'].values())}): <code>{ents_line}</code>\n"
        f"🔗 لینک مارک‌داونی <code>[متن](آدرس)</code>: <b>{info['md_links']}</b>\n"
        f"🌐 آدرس خالی در متن: <b>{info['bare']}</b>\n"
        f"➡️ <b>لینک‌های شناسایی‌شده: {info['links']}</b>\n"
        f"🧱 بلوک‌ها: <code>{'، '.join(info['blocks'])[:120]}</code>\n\n"
        + "\n".join(rows)
        + f"\n\n🔍 نمونهٔ متنی که رسیده:\n<code>{sample}</code>"
        + ("\n\n💡 لینک مارک‌داونی صفر است ولی <code>text_link</code> زیاد داری — "
           "یعنی تلگرام موقع پیست، مارک‌داون را به لینک واقعی تبدیل کرده. مشکلی نیست، "
           "ربات همان لینک‌ها را نگه می‌دارد."
           if info["md_links"] == 0 and info["types"].get("text_link") else "")
    )


async def captest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id):
        return
    s = get_session(context)
    s["pending"] = {"action": "captest", "cid": None}
    s["state"] = "awaiting_text"
    await update.message.reply_text(
        "🧪 <b>تست کپشن</b>\n\n"
        "همون کپشنی که لینک‌هاش خراب می‌شه رو بفرست — "
        "ربات چهار روش را امتحان می‌کند و می‌گوید کدام کار کرد.",
        parse_mode="HTML",
    )


# ---------------------------------------------------------------- دریافت متن

async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id):
        return
    s = get_session(context)
    raw_text = update.message.text or ""
    ents = caption_entities_of(update.message)
    # اگر کاربر متن را فرمت کرده بود، فاصله‌ها را نگه می‌داریم تا offset ها جابه‌جا نشوند
    text = raw_text if (ents and any(e["type"] != "bot_command" for e in ents)) else raw_text.strip()
    pending = s["pending"]

    if not pending:
        chat_type = update.effective_chat.type if update.effective_chat else "private"
        if chat_type in ("group", "supergroup"):
            return
        await update.message.reply_text(
            "📸 برای ساخت کاروسل عکس بفرست. راهنما: /help",
            reply_markup=collect_kb(s),
        )
        return

    action = pending["action"]
    cid = pending["cid"]
    s["pending"] = None

    if action == "captest":
        s["state"] = "idle"
        note = await update.message.reply_text("⏳ دارم تست می‌کنم…")
        report = await run_caption_test(context, update.effective_chat.id, text, ents)
        try:
            await note.edit_text(report, parse_mode="HTML")
        except Exception:
            await update.message.reply_text(report, parse_mode="HTML")
        return

    # --- کپشن همه اسلایدها (قبل از ساخت — cid ندارد) ---
    if action == "cap_all":
        s["global_caption"] = text[:MAX_CAPTION]
        s["global_entities"] = ents if text.strip() else []
        s["state"] = "collecting"
        await update_status(
            context, update.effective_chat.id,
            f"📸 <b>{len(s['photos'])}</b> عکس  |  📝 کپشن: {text or '(خالی)'}\n\n"
            "عکس بعدی رو بفرست، یا روی «🎬 ساخت کاروسل» بزن:",
            collect_kb(s),
        )
        return

    # --- مقصد زمان‌بندی ---
    if action == "sched_dest":
        s["sched_dest"] = text
        s["state"] = "idle"
        await update.message.reply_text(
            "⏰ کِی منتشر بشه؟",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("۳۰ دقیقه دیگه", callback_data=f"c|{cid}|st|30"),
                 InlineKeyboardButton("۱ ساعت دیگه", callback_data=f"c|{cid}|st|60")],
                [InlineKeyboardButton("۳ ساعت دیگه", callback_data=f"c|{cid}|st|180"),
                 InlineKeyboardButton("۱ روز دیگه", callback_data=f"c|{cid}|st|1440")],
                [InlineKeyboardButton("🕐 ساعت دلخواه (مثلاً 14:30)", callback_data=f"c|{cid}|stc")],
            ]),
        )
        return

    # --- ساعت دلخواه ---
    if action == "sched_at":
        when = parse_when(text)
        if not when:
            s["pending"] = {"action": "sched_at", "cid": cid}
            await update.message.reply_text(
                "❌ متوجه نشدم. این‌طوری بفرست:\n<code>14:30</code>  یا  <code>+45</code>",
                parse_mode="HTML",
            )
            return
        dest = s.get("sched_dest")
        if not dest:
            await update.message.reply_text("❌ مقصد انتخاب نشده. از منو دوباره شروع کن.")
            return
        add_scheduled(context, cid, dest, when, update.effective_user.id)
        await update.message.reply_text(
            f"⏰ ثبت شد! کاروسل در <b>{fmt_when(when)}</b> در <code>{dest}</code> منتشر می‌شه.",
            parse_mode="HTML",
        )
        return

    d = store(context).get(cid)
    if not d:
        await update.message.reply_text("⚠️ این کاروسل منقضی شده. از اول بساز.")
        return

    # --- کپشن یک اسلاید ---
    if action == "pcap":
        idx = pending.get("idx", d.get("idx", 0))
        caps = d.setdefault("captions", [])
        while len(caps) < len(d["photos"]):
            caps.append("")
        ents_list = d.setdefault("slide_entities", [])
        while len(ents_list) < len(d["photos"]):
            ents_list.append([])
        val = "" if text.strip() in (".", "۰") else text[:MAX_CAPTION]
        caps[idx] = val
        ents_list[idx] = ents if val else []
        save_state(context)
        ok = await refresh_carousel(context, cid)
        await update.message.reply_text(
            (f"✅ کپشن اسلاید {fa(idx + 1)} ذخیره شد." if val else f"🧹 کپشن اسلاید {fa(idx + 1)} پاک شد.")
            + ("" if ok else "\n(برای دیدنش پیام را دوباره باز کن.)")
        )
        return

    # --- کپشن کلی ---
    if action == "cap":
        # کپشن کلی: یک متن مشترک زیر کاروسل
        d["global_caption"] = text[:MAX_CAPTION]
        d["global_entities"] = ents if text.strip() else []
        d["caption_entities"] = ents if text.strip() else []
        save_state(context)
        ok = await refresh_carousel(context, cid)
        await update.message.reply_text(
            "✅ کپشن کاروسل ذخیره شد." if ok else "✅ ذخیره شد (برای دیدنش پیام را دوباره باز کن)."
        )
        return

    # --- انتشار ---
    if action == "pub":
        if not can_publish(update.effective_user.id):
            await update.message.reply_text(publish_denied_text(), parse_mode="HTML")
            return
        dest = text
        ok, title, _ = await publish_carousel(context, cid, dest)
        if ok:
            await update.message.reply_text(
                f"✅ کاروسل در <b>{title or dest}</b> منتشر شد!\n"
                "🤫 نام تو دیده نمی‌شه.\n"
                "💾 مقصد ذخیره شد — دفعه بعد با یک کلیک می‌ره.",
                parse_mode="HTML",
            )
        else:
            await update.message.reply_text(ADMIN_HELP.format(dest=title or dest), parse_mode="HTML")
        return


# ---------------------------------------------------------------- دکمه‌ها

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""
    s = get_session(context)

    # ---------- دکمه‌های مرحله ساخت ----------
    if not data.startswith("c|"):
        await ack(query)

        if data == "build":
            if not is_allowed(update.effective_user.id):
                return
            if not s["photos"]:
                await ack(query, "هنوز عکسی نفرستادی!", True)
                return
            while len(s["captions"]) < len(s["photos"]):
                s["captions"].append("")
                s.setdefault("slide_entities", []).append([])
            se = s.get("slide_entities") or []
            ok = await send_carousel(
                context, query.message.chat_id, s["photos"], s["captions"],
                entities=s.get("global_entities") or s.get("caption_entities"),
                creator_id=update.effective_user.id,
                global_caption=s.get("global_caption", ""),
                slides=[(s["captions"][i] if i < len(s["captions"]) else "",
                         se[i] if i < len(se) else []) for i in range(len(s["photos"]))])
            if ok:
                # مجموعه قبلی پاک می‌شود تا کاروسل بعدی از صفر شروع شود
                s["photos"] = []
                s["captions"] = []
                s["caption_entities"] = []
                s["global_caption"] = ""
                s["global_entities"] = []
                s["slide_entities"] = []
                s["state"] = "idle"
                s["pending"] = None
                s["status_message_id"] = None
                s["status_chat_id"] = None
            else:
                await ack(query, "❌ ساخت کاروسل ناموفق بود.", True)
            return

        if data == "send_album":
            if not s["photos"]:
                await ack(query, "هنوز عکسی نفرستادی!", True)
                return
            await send_album(context, query.message.chat_id, s["photos"], s["captions"])
            return

        if data == "cap_all":
            if not s["photos"]:
                await ack(query, "اول عکس بفرست!", True)
                return
            s["pending"] = {"action": "cap_all", "cid": None}
            s["state"] = "awaiting_text"
            await query.message.reply_text(
                "✏️ متن کپشن رو بفرست.\n"
                "(این متن روی <b>همه</b> اسلایدها می‌شینه — بعداً می‌تونی هر اسلاید رو جدا عوض کنی)",
                parse_mode="HTML",
            )
            return

        if data == "rm_last":
            if s["photos"]:
                s["photos"].pop()
                if s["captions"]:
                    s["captions"].pop()
            await query.edit_message_text(
                f"🗑 حذف شد. الان {len(s['photos'])} عکس داری.",
                reply_markup=collect_kb(s),
            )
            return

        if data == "cancel":
            reset_session(s)
            s["state"] = "idle"
            await query.edit_message_text("❌ پاک شد. /new برای شروع دوباره.", reply_markup=collect_kb(s))
            return

        return

    # ---------- دکمه‌های کاروسل ----------
    extra = None
    try:
        parts = data.split("|", 3)
        cid = int(parts[1])
        act = parts[2]
        if len(parts) > 3:
            extra = parts[3]
    except (ValueError, IndexError):
        await ack(query)
        return

    d = store(context).get(cid)
    if not d:
        await ack(query, "⚠️ این کاروسل منقضی شده (ربات ری‌استارت شده). یکی جدید بساز.", True)
        return

    n = len(d["photos"])
    chat_id = d["chat_id"] or query.message.chat_id
    message_id = d["message_id"] or query.message.message_id

    # ورق زدن
    if act in ("p", "n"):
        if n < 2:
            await ack(query, "فقط یک اسلاید داری.")
            return
        d["idx"] = (d["idx"] - 1) % n if act == "p" else (d["idx"] + 1) % n
        save_state(context)
        await render_slide(context, cid, chat_id, message_id)
        await ack(query)
        return

    # پرش به اسلاید خاص
    if act.startswith("j"):
        try:
            target = int(act[1:])
        except ValueError:
            await ack(query)
            return
        if 0 <= target < n:
            d["idx"] = target
            save_state(context)
            await render_slide(context, cid, chat_id, message_id)
        await ack(query)
        return

    if act == "info":
        await ack(query, f"اسلاید {d['idx'] + 1} از {n}")
        return

    # منوی گزینه‌ها
    if act == "menu":
        await ack(query)
        await query.message.reply_text(
            f"⚙️ <b>گزینه‌های کاروسل</b> — اسلاید {d['idx'] + 1} از {n}",
            parse_mode="HTML",
            reply_markup=menu_kb(cid, d["idx"], n, d.get("mode", "media"),
                                 update.effective_user.id, d.get("owner_id")),
        )
        return

    if act == "close":
        await ack(query)
        try:
            await query.message.delete()
        except Exception:
            pass
        return

    # کپشن این اسلاید
    if act == "cap":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        s["pending"] = {"action": "cap", "cid": cid}
        s["state"] = "awaiting_text"
        cur = next((c for c in d["captions"] if c and c.strip()), "")
        await ack(query)
        await query.message.reply_text(
            "✏️ کپشن کاروسل رو بفرست (یک متن برای کل کاروسل):\n\n"
            "🔗 <b>لینک</b>  •  <code>||اسپویلر||</code>  •  <code>**بولد**</code>\n"
            "<code>*ایتالیک*</code>  •  <code>~~خط‌خورده~~</code>  •  <code>`کد`</code>\n"
            "<code>&gt; نقل‌قول</code>  •  <code>- لیست</code>  •  <code># تیتر</code>\n\n"
            f"متن فعلی: {cur or '(خالی)'}\n\n"
            "برای خالی کردن کپشن، یک نقطه (.) بفرست.",
        )
        return

    # چیدمان کپشن اسلایدها
    if act == "lay":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        cur = layout_of(d)
        cur_fa = {"list": "فهرست زیر کاروسل", "native": "زیر هر عکس", "both": "هر دو"}.get(cur, cur)
        await ack(query)
        await query.message.reply_text(
            "🧩 کپشن اسلایدها کجا دیده بشه؟\n\n"
            f"الان: <b>{cur_fa}</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📋 فهرست شماره‌دار زیر کاروسل",
                                      callback_data=f"c|{cid}|setlay|list")],
                [InlineKeyboardButton("🖼 زیر هر عکس (وقتی باز کنی)",
                                      callback_data=f"c|{cid}|setlay|native")],
                [InlineKeyboardButton("🔀 هر دو", callback_data=f"c|{cid}|setlay|both")],
                [InlineKeyboardButton("✖️ بستن", callback_data=f"c|{cid}|close")],
            ]),
        )
        return

    if act == "setlay":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        d["slide_layout"] = extra if extra in ("list", "native", "both") else "list"
        save_state(context)
        await ack(query, "✅ ذخیره شد")
        await refresh_carousel(context, cid)
        return

    # پیش‌نمایش نهایی در همین چت
    if act == "prev":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        await ack(query, "⏳ دارم پیش‌نمایش رو می‌سازم…")
        note = await query.message.reply_text("⏳ پیش‌نمایش…")
        ok = await preview_carousel(context, cid, query.message.chat_id)
        try:
            if ok:
                await note.edit_text(
                    "👁 <b>پیش‌نمایش بالا</b> — دقیقاً همونی که منتشر می‌شه.\n"
                    "اگه خوبه، روی پیام اصلی ⚙️ بزن و <b>📤 انتشار فوری</b> یا "
                    "<b>⏰ زمان‌بندی</b> رو انتخاب کن.",
                    parse_mode="HTML")
            else:
                await note.edit_text("❌ پیش‌نمایش ساخته نشد. یک‌بار دیگه امتحان کن.")
        except Exception:
            pass
        return

    # کپشن اسلاید: اول شمارهٔ اسلاید را انتخاب کن
    if act == "pcap":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        total = len(d["photos"])
        rows, row = [], []
        for i in range(total):
            txt, _ = slide_caption_of(d, i)
            row.append(InlineKeyboardButton(
                f"{'✅' if txt else ''}{fa(i + 1)}", callback_data=f"c|{cid}|pcs|{i}"))
            if len(row) == 5:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([InlineKeyboardButton("✖️ بستن", callback_data=f"c|{cid}|close")])
        await ack(query)
        await query.message.reply_text(
            "✏️ کپشن کدوم اسلاید؟\n"
            "<i>شماره‌اش رو بزن — ✅ یعنی از قبل کپشن داره.</i>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    # انتخاب شد → متن را بگیر
    if act == "pcs":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        try:
            idx = int(extra)
        except (TypeError, ValueError):
            idx = d.get("idx", 0)
        idx = max(0, min(idx, len(d["photos"]) - 1))
        s["pending"] = {"action": "pcap", "cid": cid, "idx": idx}
        s["state"] = "awaiting_text"
        cur, _ = slide_caption_of(d, idx)
        await ack(query)
        await query.message.reply_text(
            f"✏️ کپشن <b>اسلاید {fa(idx + 1)} از {fa(len(d['photos']))}</b> رو بفرست — "
            "فقط روی همین عکس دیده می‌شه:\n\n"
            "🔗 <b>لینک</b>  •  <code>||اسپویلر||</code>  •  <code>**بولد**</code>\n\n"
            f"متن فعلی: {cur or '(خالی)'}\n\n"
            "برای خالی کردن، یک نقطه (.) بفرست.",
            parse_mode="HTML",
        )
        return

    # افزودن عکس
    if act == "add":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        if n >= MAX_PHOTOS:
            await ack(query, f"حداکثر {MAX_PHOTOS} عکس!", True)
            return
        s["pending"] = {"action": "add", "cid": cid}
        s["state"] = "awaiting_text"
        await ack(query)
        await query.message.reply_text(f"➕ عکس جدید رو بفرست (الان {n} اسلاید داری):")
        return

    # حذف اسلاید جاری
    if act == "rem":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        if n <= 1:
            await ack(query, "حداقل یک اسلاید باید بمونه. برای حذف کل، «🗑 پاک کردن» رو بزن.", True)
            return
        i = d["idx"]
        d["photos"].pop(i)
        if i < len(d["captions"]):
            d["captions"].pop(i)
        if i < len(d.get("slide_entities") or []):
            d["slide_entities"].pop(i)
        d["idx"] = min(i, len(d["photos"]) - 1)
        save_state(context)
        if d.get("mode") == "rich" and len(d["photos"]) < 2:
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
            except Exception:
                pass
            store(context).pop(cid, None)
            await ack(query, "➖ حذف شد. برای ادامه یک کاروسل جدید بساز.")
            return
        await refresh_carousel(context, cid)
        await ack(query, "➖ اسلاید حذف شد.")
        return

    # پاک کردن کل کاروسل
    if act == "del":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        _d = store(context).get(cid) or {}
        _creator = _d.get("owner_id")
        if not (can_publish(update.effective_user.id)
                or ( _creator is not None and str(_creator) == str(update.effective_user.id))):
            await ack(query, "🔒 فقط مدیر ربات یا سازندهٔ همین کاروسل می‌تونه پاکش کنه.", True)
            return
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception:
            pass
        store(context).pop(cid, None)
        save_state(context)
        await ack(query, "🗑 پاک شد.")
        return

    # انتشار
    if act == "pub":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        if not can_publish(update.effective_user.id):
            await ack(query, "🔒 فقط مدیر ربات می‌تونه در کانال منتشر کنه.", True)
            return
        dests = get_destinations(context)
        rows = []
        if FORWARD_CHAT_ID:
            rows.append([InlineKeyboardButton(
                "📤 ارسال به کانال پیش‌فرض", callback_data=f"c|{cid}|topub|{FORWARD_CHAT_ID}")])
        for x in dests:
            rows.append([InlineKeyboardButton(
                f"📤 {x['title']}", callback_data=f"c|{cid}|topub|{x['id']}")])
        rows.append([InlineKeyboardButton("➕ مقصد جدید", callback_data=f"c|{cid}|newdest")])
        await ack(query)
        await query.message.reply_text(
            "📤 کجا منتشر بشه؟" if rows[:-1] else "📤 مقصد انتشار رو بفرست:",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    # ارسال سریع به مقصد ذخیره‌شده
    if act == "topub":
        if not is_allowed(update.effective_user.id):
            await ack(query, "⛔ اجازه نداری.", True)
            return
        if not can_publish(update.effective_user.id):
            await ack(query, "🔒 فقط مدیر ربات می‌تونه در کانال منتشر کنه.", True)
            return
        await ack(query, "⏳ در حال ارسال…")
        dest = extra
        notes = await query.message.reply_text(f"⏳ دارم به {dest} می‌فرستم…")
        ok, title, _ = await publish_carousel(context, cid, dest)
        try:
            await notes.delete()
        except Exception:
            pass
        if ok:
            await query.message.reply_text(
                f"✅ منتشر شد در <b>{title or dest}</b>\n"
                "🤫 نام تو دیده نمی‌شه — پیام از طرف کانال/رباته.",
                parse_mode="HTML",
            )
        else:
            await query.message.reply_text(ADMIN_HELP.format(dest=title or dest), parse_mode="HTML")
        return

    # ---- زمان‌بندی: انتخاب مقصد ----
    if act == "sched":
        if not can_publish(update.effective_user.id):
            await ack(query, "🔒 فقط مدیر ربات می‌تونه زمان‌بندی کنه.", True)
            return
        dests = get_destinations(context)
        rows = [[InlineKeyboardButton(f"📤 {x['title']}", callback_data=f"c|{cid}|sd|{x['id']}")]
                for x in dests]
        rows.append([InlineKeyboardButton("➕ مقصد جدید", callback_data=f"c|{cid}|snew")])
        await ack(query)
        await query.message.reply_text(
            "⏰ برای کدوم مقصد زمان‌بندی کنم؟" if dests else "⏰ اول مقصد رو بفرست:",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    if act == "snew":
        if not can_publish(update.effective_user.id):
            await ack(query, "🔒 اجازه نداری.", True)
            return
        s["pending"] = {"action": "sched_dest", "cid": cid}
        s["state"] = "awaiting_text"
        await ack(query)
        await query.message.reply_text(
            "⏰ مقصد رو بفرست:\n<code>@my_channel</code> یا <code>-1001234567890</code>",
            parse_mode="HTML",
        )
        return

    if act == "sd":
        if not can_publish(update.effective_user.id):
            await ack(query, "🔒 اجازه نداری.", True)
            return
        s["sched_dest"] = extra
        await ack(query)
        await query.message.reply_text(
            "⏰ کِی منتشر بشه؟",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("۳۰ دقیقه دیگه", callback_data=f"c|{cid}|st|30"),
                 InlineKeyboardButton("۱ ساعت دیگه", callback_data=f"c|{cid}|st|60")],
                [InlineKeyboardButton("۳ ساعت دیگه", callback_data=f"c|{cid}|st|180"),
                 InlineKeyboardButton("۱ روز دیگه", callback_data=f"c|{cid}|st|1440")],
                [InlineKeyboardButton("🕐 ساعت دلخواه (مثلاً 14:30)", callback_data=f"c|{cid}|stc")],
            ]),
        )
        return

    if act in ("st", "stc"):
        if not can_publish(update.effective_user.id):
            await ack(query, "🔒 اجازه نداری.", True)
            return
        dest = s.get("sched_dest")
        if not dest:
            await ack(query, "اول مقصد رو انتخاب کن.", True)
            return
        await ack(query)
        if act == "stc":
            s["pending"] = {"action": "sched_at", "cid": cid}
            await query.message.reply_text(
                "🕐 ساعت رو بفرست — مثلاً:\n<code>14:30</code> یعنی امروز ساعت ۱۴:۳۰ "
                "(اگه گذشته باشه، فردا)\n<code>+45</code> یعنی ۴۵ دقیقه دیگه",
                parse_mode="HTML",
            )
            return
        try:
            minutes = int(extra)
        except (TypeError, ValueError):
            minutes = 30
        when = time.time() + minutes * 60
        add_scheduled(context, cid, dest, when, update.effective_user.id)
        await query.message.reply_text(
            f"⏰ ثبت شد! کاروسل در <b>{fmt_when(when)}</b> در <code>{dest}</code> منتشر می‌شه.",
            parse_mode="HTML",
        )
        return

    if act == "newdest":
        if not can_publish(update.effective_user.id):
            await ack(query, "🔒 فقط مدیر ربات می‌تونه در کانال منتشر کنه.", True)
            return
        s["pending"] = {"action": "pub", "cid": cid}
        s["state"] = "awaiting_text"
        await ack(query)
        await query.message.reply_text(
            "📤 مقصد رو بفرست:\n"
            "• یوزرنیم کانال: <code>@mychannel</code>\n"
            "• یا آیدی عددی: <code>-1001234567890</code>\n\n"
            "⚠️ ربات باید در مقصد <b>ادمین</b> باشه (فقط یک بار).",
            parse_mode="HTML",
        )
        return

    await ack(query)


# ---------------------------------------------------------------- خطاها و اجرا

async def error_handler(update, context):
    logger.exception("Update %s caused error %s", update, context.error)


def main():
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("new", start))
    app.add_handler(CommandHandler("carousel", start))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CommandHandler("version", version_cmd))
    app.add_handler(CommandHandler("captest", captest_cmd))
    # ⚠️ باید بعد از همه‌ی CommandHandlerها باشد
    app.add_handler(MessageHandler(filters.COMMAND, unknown_command))

    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
    app.add_handler(CallbackQueryHandler(callback_handler))

    app.add_error_handler(error_handler)

    if OWNER_ID:
        logger.info("🔒 انتشار فقط برای مالک (OWNER_ID=%s) فعال است", OWNER_ID)
    else:
        logger.warning("⚠️ OWNER_ID تنظیم نشده — انتشار در کانال برای همه بسته است")
    logger.info("🤖 ربات کاروسل اسلایدی شروع به کار کرد... نسخهٔ %s", BOT_VERSION)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
