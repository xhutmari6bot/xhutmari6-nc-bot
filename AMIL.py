import logging
import asyncio
import random
import os
import threading
import time
import datetime
import psutil 
import gc 
import ctypes 
import shutil 
import json
import html as html_lib
from flask import Flask, Response, request
from telegram import Update
from telegram.error import RetryAfter, Forbidden
from telegram.ext import Application, MessageHandler, ChatMemberHandler, ContextTypes, filters

# ─── LOGGING FIX ───
logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.ERROR)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.ERROR)
logging.getLogger("werkzeug").setLevel(logging.ERROR) 

gc.set_threshold(700, 10, 10)

# ─── GLOBAL VARIABLES ───
bot_loop = None
bots = []
NC_STATES = {} 

# ─── FLASK WEB SERVER & WEBHOOK ───
web_app = Flask(__name__)

@web_app.route('/')
def home(): return Response("ALIVE", status=200, mimetype='text/plain')

# 🟢 WEBHOOK ENDPOINT (Yahan Telegram message bhejega)
@web_app.route('/webhook', methods=['POST'])
def webhook():
    if not bots or not bot_loop:
        return Response("Bot not ready", status=503)
    try:
        data = request.get_json(force=True)
        update = Update.de_json(data, bots[0]['bot'])
        # Message ko bot ke asyncio loop me bhejna
        asyncio.run_coroutine_threadsafe(bots[0]['app'].update_queue.put(update), bot_loop)
        return Response("OK", status=200)
    except Exception as e:
        print(f"Webhook error: {e}")
        return Response("Error", status=500)

def run_web(): 
    port = int(os.environ.get("PORT", 10000))
    web_app.run(host="0.0.0.0", port=port, threaded=True)

# ─── CONFIGURATION ───
OWNER_ID = int(os.environ.get("OWNER_ID", "0")) 
DELAY = 2.0  # Default delay (seconds)
DELAY_MIN = 1.0
DELAY_MAX = 20.0
SETTINGS_FILE = "settings.json"
EMOJIS = ["🔥", "⚡", "💀", "🚀", "🌞", "✅", "💋", "😝"]

# ─── GROUP TRACKER + PERSISTENT STATE ───
GROUPS_FILE = "known_groups.json"
STATE_MARKER = "AMILXGOD_STATE:"
KNOWN_GROUPS = {}   # {chat_id: {"title": str, "type": str, "saved_at": str}}
_state_message_id = None
_state_lock = None


def _norm_group(title="", gtype="group", saved_at=""):
    return {
        "title": str(title or "")[:120],
        "type": str(gtype or "group"),
        "saved_at": str(saved_at or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")),
    }


def load_groups_file():
    """known_groups.json load karo (naya dict format + purana list format dono)."""
    data = {}
    if not os.path.exists(GROUPS_FILE):
        return data
    try:
        with open(GROUPS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict) and "groups" not in raw:
            items = [{"id": k, "title": v if isinstance(v, str) else ""} for k, v in raw.items()]
        elif isinstance(raw, dict):
            items = raw.get("groups", [])
        else:
            items = raw
        for x in (items or []):
            if isinstance(x, int):
                data[int(x)] = _norm_group()
            elif isinstance(x, str) and x.lstrip("-").isdigit():
                data[int(x)] = _norm_group()
            elif isinstance(x, dict) and str(x.get("id", "")).lstrip("-").isdigit():
                gid = int(x["id"])
                data[gid] = _norm_group(x.get("title", ""), x.get("type", "group"), x.get("saved_at", ""))
    except Exception:
        pass
    return data


KNOWN_GROUPS = load_groups_file()


def save_groups():
    try:
        payload = []
        for gid, info in sorted(KNOWN_GROUPS.items()):
            item = {"id": gid}
            item.update(_norm_group(info.get("title", ""), info.get("type", "group"), info.get("saved_at", "")))
            payload.append(item)
        with open(GROUPS_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception:
        pass


def track_group(chat_id, title=None, chat_type="group"):
    """Group ko auto-detect karke ID + naam save karo."""
    if chat_id >= 0:
        return False
    info = KNOWN_GROUPS.get(chat_id)
    title = (title or "").strip()
    changed = False
    if info is None:
        KNOWN_GROUPS[chat_id] = _norm_group(title, chat_type)
        changed = True
    else:
        if chat_type and info.get("type") != chat_type:
            info["type"] = chat_type
            changed = True
        # NC chal raha ho to title har 2s badalta hai — tab naam update mat karo
        if title and info.get("title") != title and chat_id not in ctrl.active:
            info["title"] = title[:120]
            info["saved_at"] = _norm_group()["saved_at"]
            changed = True
    if changed:
        save_groups()
    return changed


def load_settings():
    global DELAY
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            d = float(data.get("delay", DELAY))
            if DELAY_MIN <= d <= DELAY_MAX:
                DELAY = round(d, 1)
    except Exception:
        pass


def save_settings():
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"delay": DELAY}, f)
    except Exception:
        pass


load_settings()


# ─── CLOUD BACKUP (Owner DM ke pinned message me state) ───
def state_payload():
    return {
        "delay": DELAY,
        "nc": {str(k): v for k, v in NC_STATES.items()},
        "groups": [
            {"id": gid, "title": info.get("title", ""), "type": info.get("type", "group")}
            for gid, info in sorted(KNOWN_GROUPS.items())
        ],
    }


def _build_state_text():
    payload = state_payload()
    text = STATE_MARKER + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 3800:
        payload["groups"] = [g["id"] for g in payload["groups"]]
        text = STATE_MARKER + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 3800:
        return None
    return "🔒 AMIL-X-GOD STATE (auto-backup — is message ko delete mat karo)\n" + text


def _parse_state_text(raw):
    if not raw:
        return None
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith(STATE_MARKER):
            try:
                return json.loads(line[len(STATE_MARKER):])
            except Exception:
                return None
    return None


async def load_cloud_state(bot):
    """Startup par owner DM ke pinned state message se groups / delay / NC wapas lao."""
    global DELAY, _state_message_id
    if not OWNER_ID:
        return False
    try:
        chat = await bot.get_chat(OWNER_ID)
        pinned = getattr(chat, "pinned_message", None)
        payload = _parse_state_text(getattr(pinned, "text", None))
        if not payload:
            return False
        _state_message_id = getattr(pinned, "message_id", None)
        loaded = 0
        for g in payload.get("groups", []) or []:
            if isinstance(g, dict) and str(g.get("id", "")).lstrip("-").isdigit():
                gid = int(g["id"])
                title = str(g.get("title", "") or "")
                if gid < 0 and gid not in KNOWN_GROUPS:
                    KNOWN_GROUPS[gid] = _norm_group(title, g.get("type", "group"))
                    loaded += 1
                elif gid < 0 and title and not KNOWN_GROUPS[gid].get("title"):
                    KNOWN_GROUPS[gid]["title"] = title[:120]
            elif isinstance(g, int) and g < 0 and g not in KNOWN_GROUPS:
                KNOWN_GROUPS[g] = _norm_group()
                loaded += 1
        try:
            d = float(payload.get("delay"))
            if DELAY_MIN <= d <= DELAY_MAX:
                DELAY = round(d, 1)
        except Exception:
            pass
        nc = payload.get("nc") or {}
        if isinstance(nc, dict):
            for k, v in nc.items():
                try:
                    cid = int(k)
                except Exception:
                    continue
                if cid < 0 and isinstance(v, str) and v.strip():
                    NC_STATES[cid] = v.strip()
        save_groups()
        save_settings()
        print(f"☁️ State restored: {len(KNOWN_GROUPS)} groups (new {loaded}), delay {DELAY:.1f}s, NC {len(NC_STATES)}")
        return True
    except Exception as e:
        print(f"⚠️ State load skip: {e}")
        return False


async def _cloud_save_state():
    global _state_message_id
    if not OWNER_ID or not bots:
        return False
    bot = bots[0]["bot"]
    text = _build_state_text()
    if not text:
        return False
    try:
        if _state_message_id is None:
            try:
                chat = await bot.get_chat(OWNER_ID)
                pinned = getattr(chat, "pinned_message", None)
                if getattr(pinned, "text", "") and STATE_MARKER in (pinned.text or ""):
                    _state_message_id = pinned.message_id
            except Exception:
                pass
        if _state_message_id is not None:
            try:
                await bot.edit_message_text(chat_id=OWNER_ID, message_id=_state_message_id, text=text)
                return True
            except Exception as e:
                if "not modified" in str(e).lower():
                    return True
                _state_message_id = None
        sent = await bot.send_message(OWNER_ID, text, disable_notification=True)
        _state_message_id = sent.message_id
        try:
            await bot.pin_chat_message(OWNER_ID, sent.message_id, disable_notification=True)
        except Exception:
            pass
        return True
    except Exception as e:
        logger.error(f"State save err: {e}")
        return False


async def cloud_save_state():
    global _state_lock
    if _state_lock is None:
        _state_lock = asyncio.Lock()
    async with _state_lock:
        return await _cloud_save_state()

# ─── STATUS VARIABLES ───
START_TIME = time.time()
TOTAL_NC_RENAMES = 0
LAST_PURGE_SLOT = None 
MAX_RAM = 512.0 
MAX_DISK = 5120.0 

class Controller:
    def __init__(self):
        self.active = {}

    def stop_chat(self, chat_id):
        if chat_id in self.active:
            tasks = self.active.pop(chat_id)
            for task in tasks:
                if not task.done():
                    task.cancel()
                    try: del task
                    except: pass

    def stop_all(self):
        for cid in list(self.active.keys()):
            self.stop_chat(cid)

ctrl = Controller()

# ─── NC LOOP ───
async def nc_loop(bot, chat_id, text):
    global TOTAL_NC_RENAMES
    while True:
        try:
            e = random.choice(EMOJIS)
            title = f"{e}{text}{e}"[:255]
            await bot.set_chat_title(chat_id=chat_id, title=title)
            TOTAL_NC_RENAMES += 1 
            await asyncio.sleep(DELAY)
        except asyncio.CancelledError: break 
        except RetryAfter as e: await asyncio.sleep(e.retry_after + 1) 
        except Forbidden: break 
        except Exception: await asyncio.sleep(2) 

# ─── ULTIMATE NUCLEAR CLEANER ───
def get_folder_size(folder):
    total_size = 0
    for dirpath, _, filenames in os.walk(folder):
        for f in filenames:
            fp = os.path.join(dirpath, f)
            if not os.path.islink(fp): total_size += os.path.getsize(fp)
    return total_size / (1024 * 1024) 

def nuclear_disk_clean():
    try:
        for root, dirs, files in os.walk(".", topdown=False):
            for name in dirs:
                if name == "__pycache__": 
                    shutil.rmtree(os.path.join(root, name), ignore_errors=True)
            for file in files:
                if file.endswith((".log", ".tmp", ".pyc", ".pyo")):
                    try: os.remove(os.path.join(root, file))
                    except: pass
                    
        if os.path.exists("/tmp"):
            for item in os.listdir("/tmp"):
                item_path = os.path.join("/tmp", item)
                try:
                    if os.path.isdir(item_path): shutil.rmtree(item_path, ignore_errors=True)
                    else: os.remove(item_path)
                except: pass
                
        pip_cache = os.path.expanduser("~/.cache/pip")
        if os.path.exists(pip_cache):
            shutil.rmtree(pip_cache, ignore_errors=True)
    except Exception as e:
        logger.error(f"Disk Clean Error: {e}")

def ultimate_deep_clean():
    for _ in range(3): gc.collect()
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim(0)
    except Exception: pass
    nuclear_disk_clean()

# ─── SMART AUTO PURGE SCHEDULER ───
async def smart_purge_scheduler():
    global LAST_PURGE_SLOT
    while True:
        await asyncio.sleep(60) 
        ist_tz = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        now_ist = datetime.datetime.now(ist_tz)
        
        process = psutil.Process(os.getpid())
        current_ram = process.memory_info().rss / (1024 * 1024)
        
        emergency_purge = current_ram > 400.0
        current_slot = f"{now_ist.date()}_{now_ist.hour}"
        time_purge = (now_ist.hour in [7, 19]) and (LAST_PURGE_SLOT != current_slot)

        if emergency_purge or time_purge:
            ctrl.stop_all()
            ctrl.active.clear()
            ultimate_deep_clean()
            
            for chat_id, text in NC_STATES.items():
                ctrl.active[chat_id] = []
                for b in bots:
                    task = asyncio.create_task(nc_loop(b['bot'], chat_id, text))
                    ctrl.active[chat_id].append(task)
            
            if time_purge: LAST_PURGE_SLOT = current_slot
                
            try:
                if bots:
                    await bots[0]['bot'].send_message(OWNER_ID, "ALIVE")
            except: pass

# ─── COMMAND ROUTER ───
def menu_text():
    return (
        "╭─────────────────────\n"
        "│ 🤖 <b>AMIL-X-GOD</b>\n"
        "├─────────────────────\n"
        "│ ▸ <code>.nc &lt;text&gt;</code>\n"
        "│ ▸ <code>.ncall &lt;text&gt;</code>\n"
        "│ ▸ <code>.ALLstop</code>\n"
        "│ ▸ <code>.delay &lt;1-20&gt;</code>\n"
        "│ ▸ <code>.live</code>\n"
        "│ ▸ <code>.status</code>\n"
        "│ ▸ <code>.groups</code>\n"
        "╰─────────────────────\n"
        f"⚡ <b>Delay:</b> {DELAY:.1f}s | 🏘️ <b>Groups:</b> {len(KNOWN_GROUPS)} | 🔄 <b>Active:</b> {len(ctrl.active)}"
    )

async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cm = update.my_chat_member
    if not cm: return
    chat = cm.chat
    if chat.type not in ("group", "supergroup"):
        return
    status = cm.new_chat_member.status
    if status in ("member", "administrator", "creator", "restricted"):
        if track_group(chat.id, chat.title, chat.type) and bots:
            await cloud_save_state()
    elif status in ("left", "kicked"):
        if chat.id in KNOWN_GROUPS:
            KNOWN_GROUPS.pop(chat.id, None)
            save_groups()
            NC_STATES.pop(chat.id, None)
            ctrl.stop_chat(chat.id)
            if bots:
                await cloud_save_state()

async def router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global DELAY
    msg = update.message
    if not msg: return
    chat_id = msg.chat_id

    chat = msg.chat
    # Auto-detect: group me koi bhi update aaye to GC ka ID + naam save karo
    if chat_id < 0:
        changed = track_group(chat_id, getattr(chat, "title", None), getattr(chat, "type", "group"))
        if changed and bots:
            asyncio.create_task(cloud_save_state())

    text = msg.text or ""
    user = update.effective_user

    if not user or user.is_bot: return
    if not text: return

    # ".command", "/command" aur "•command" — teeno prefixes support hain
    if text.startswith((".", "/")):
        first = text[1:].split(maxsplit=1)[0].split("@")[0].lower() if len(text) > 1 else ""
        if first in ("ncall", "nc", "stop", "allstop", "live", "status", "delay", "groups", "menu", "start", "help"):
            text = "•" + text[1:]

    if text.startswith("•"):
        parts = text.split(maxsplit=1)
        cmd = parts[0][1:].split("@")[0].lower() 
        args = parts[1].split() if len(parts) > 1 else []

        if cmd in ("start", "help", "menu"):
            if user.id == OWNER_ID:
                await msg.reply_text(menu_text(), parse_mode='HTML')
            elif chat_id > 0:
                await msg.reply_text("🤖 AMIL-X-GOD\nYe owner-only bot hai.")
            return

        if not user or user.id != OWNER_ID: return 

        if cmd == "ncall":
            if not args: return await msg.reply_text("Usage:\n•ncall <text> (All groups)\n•ncall <id1> <id2> ... <text> (Specific groups)")
            
            target_groups = []
            text_parts = []
            
            for i, arg in enumerate(args):
                if arg.startswith("-") and arg[1:].isdigit():
                    target_groups.append(int(arg))
                else:
                    text_parts = args[i:]
                    break
            
            target_text = ' '.join(text_parts)
            
            if not target_groups: target_groups = list(KNOWN_GROUPS)
            if not target_text: return await msg.reply_text("❌ Please provide text for NC.")
            if not target_groups: return await msg.reply_text("⚠️ Bot abhi kisi group me nahi hai.")
            
            status_msg = await msg.reply_text(f"⏳ Checking Admin rights in {len(target_groups)} groups...")
            success_count = 0
            fail_count = 0
            
            for gid in target_groups:
                try:
                    member = await bots[0]['bot'].get_chat_member(gid, bots[0]['id'])
                    if member.status in ['administrator', 'creator']:
                        ctrl.stop_chat(gid)
                        ctrl.active[gid] = []
                        NC_STATES[gid] = target_text
                        for b in bots:
                            task = asyncio.create_task(nc_loop(b['bot'], gid, target_text))
                            ctrl.active[gid].append(task)
                        success_count += 1
                    else: fail_count += 1
                except Exception: fail_count += 1
                await asyncio.sleep(0.5)
                
            await status_msg.edit_text(f"✅ NC Started in {success_count} groups\n❌ Failed / Not Admin in {fail_count} groups")
            await cloud_save_state()
            return

        elif cmd == "nc":
            if not args: return await msg.reply_text("Usage: •nc <text>")
            target = ' '.join(args)
            ctrl.stop_chat(chat_id)
            ctrl.active[chat_id] = []
            NC_STATES[chat_id] = target
            for b in bots:
                task = asyncio.create_task(nc_loop(b['bot'], chat_id, target))
                ctrl.active[chat_id].append(task)
            await cloud_save_state()
            await msg.reply_text(f"✅ NC STARTED: {target}\n⚡ Speed: {DELAY:.1f}s")

        elif cmd == "delay":
            if not args:
                return await msg.reply_text(
                    f"⚡ <b>Delay Setting</b>\n\n"
                    f"Current: <code>{DELAY:.1f}s</code>\n"
                    f"Allowed: <code>{DELAY_MIN:.1f}s</code> – <code>{DELAY_MAX:.1f}s</code>\n\n"
                    f"Usage: <code>.delay 5</code>",
                    parse_mode='HTML'
                )
            try:
                val = float(args[0])
                if not (DELAY_MIN <= val <= DELAY_MAX):
                    raise ValueError
            except:
                return await msg.reply_text(
                    f"❌ Delay <b>{DELAY_MIN:.1f}s</b> se <b>{DELAY_MAX:.1f}s</b> ke beech hona chahiye.\n"
                    f"Example: <code>.delay 5</code>",
                    parse_mode='HTML'
                )
            DELAY = round(val, 1)
            save_settings()
            await cloud_save_state()
            await msg.reply_text(
                f"✅ <b>Delay set:</b> <code>{DELAY:.1f}s</code>\n"
                f"⚡ Ab NC is speed se chalega.",
                parse_mode='HTML'
            )

        elif cmd == "groups":
            if chat_id < 0:
                refreshed = track_group(chat_id, getattr(msg.chat, "title", None), getattr(msg.chat, "type", "group"))
                if refreshed and bots:
                    await cloud_save_state()
            if not KNOWN_GROUPS:
                return await msg.reply_text(
                    "🏘️ <b>Saved Groups:</b> 0\n\n"
                    "Abhi koi GC save nahi hua.\n"
                    "Jis GC me bot ko add karoge ya jahan se koi message/command aayega, wo ID + naam ke saath auto-save ho jayega.",
                    parse_mode='HTML'
                )
            ids = sorted(KNOWN_GROUPS.keys())
            lines = []
            for gid in ids[:60]:
                gtitle = (KNOWN_GROUPS.get(gid) or {}).get("title", "")
                safe_title = html_lib.escape(gtitle) if gtitle else "<i>No name</i>"
                lines.append(f"• <code>{gid}</code> — {safe_title}")
            listing = "\n".join(lines)
            more = f"\n… +{len(ids) - 60} aur" if len(ids) > 60 else ""
            act = [gid for gid in ids if gid in ctrl.active]
            await msg.reply_text(
                f"🏘️ <b>Saved Groups ({len(ids)})</b>\n\n{listing}{more}\n\n"
                f"🔄 <b>Active NC:</b> {len(act)}",
                parse_mode='HTML'
            )

        elif cmd == "allstop":
            count = len(ctrl.active)
            if count:
                ctrl.stop_all()
                ctrl.active.clear()
                NC_STATES.clear()
                await cloud_save_state()
                await msg.reply_text(f"🛑 ALL NC STOPPED\n⚡ Stopped in {count} groups.")
            else:
                await msg.reply_text("⚠️ NO ACTIVE NC")

        elif cmd == "stop":
            if ctrl.active.get(chat_id):
                ctrl.stop_chat(chat_id)
                NC_STATES.pop(chat_id, None) 
                await cloud_save_state()
                await msg.reply_text("🛑 NC STOPPED")
            else: await msg.reply_text("⚠️ NO ACTIVE NC")

        elif cmd == "live":
            uptime = int(time.time() - START_TIME)
            d, rem = divmod(uptime, 86400)
            h, rem = divmod(rem, 3600)
            m, s = divmod(rem, 60)
            live_text = (
                f"<b>AMIL-X-GOD</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🟢 <b>Status:</b> Online & Working\n\n"
                f"🏘️ <b>Active GCs:</b> <b>{len(ctrl.active)}</b> Groups\n"
                f"⏱️ <b>Uptime:</b> <b>{d}d {h}h {m}m {s}s</b>\n"
                f"🔄 <b>Total Renames:</b> <b>{TOTAL_NC_RENAMES}</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━"
            )
            await msg.reply_text(live_text, parse_mode='HTML')

        elif cmd == "status":
            process = psutil.Process(os.getpid())
            bot_ram = process.memory_info().rss / (1024 * 1024)
            ram_percent = (bot_ram / MAX_RAM) * 100
            current_disk = get_folder_size(".")
            disk_percent = (current_disk / MAX_DISK) * 100 

            r_fill = int(ram_percent / 10)
            if r_fill > 10: r_fill = 10
            r_meter = "■" * r_fill + "□" * (10 - r_fill)

            d_fill = int(disk_percent / 10)
            if d_fill > 10: d_fill = 10
            if d_fill == 0 and current_disk > 0: d_fill = 1
            d_meter = "■" * d_fill + "□" * (10 - d_fill)

            status_text = (
                f"💾 <b>RAM :</b> [{r_meter}] {ram_percent:.1f}%\n\n"
                f"🗄️ <b>DISK:</b> [{d_meter}] {disk_percent:.4f}%"
            )
            await msg.reply_text(status_text, parse_mode='HTML')

        return 

# ─── MAIN RUNNER (Webhook Setup) ───
async def run_bot(tok):
    global bot_loop
    bot_loop = asyncio.get_running_loop()
    print(f"⚡ Delay loaded: {DELAY:.1f}s | Known groups: {len(KNOWN_GROUPS)}")
    
    try:
        app = Application.builder().token(tok).connect_timeout(10).read_timeout(30).build()
        me = await app.bot.get_me()
        app.add_handler(MessageHandler(filters.ALL, router))
        app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
        
        await app.initialize()
        await app.start()
        
        bots.append({'id': me.id, 'bot': app.bot, 'app': app})
        
        # ☁️ Saved state (GC names + delay + NC) wapas lao
        await load_cloud_state(app.bot)

        # ♻️ Saved NC states auto-resume karo (name save rehta hai restart ke baad bhi)
        for cid, nc_text in list(NC_STATES.items()):
            if ctrl.active.get(cid):
                continue
            ctrl.active[cid] = []
            for b in bots:
                task = asyncio.create_task(nc_loop(b['bot'], cid, nc_text))
                ctrl.active[cid].append(task)
        if NC_STATES:
            print(f"♻️ Resumed NC in {len(NC_STATES)} groups")

        # 🟢 WEBHOOK SETUP (Render URL detect karega)
        render_url = os.environ.get("RENDER_EXTERNAL_URL")
        if render_url:
            webhook_url = f"{render_url}/webhook"
            await app.bot.set_webhook(url=webhook_url, drop_pending_updates=True)
            print(f"✅ Webhook set to: {webhook_url}")
        else:
            # Fallback for local testing
            await app.updater.start_polling(drop_pending_updates=True)
            print("⚠️ Running in Polling mode (RENDER_EXTERNAL_URL not found)")
            
        await asyncio.Event().wait() 
    except Exception as e:
        print(f"❌ Fail: {e}")

async def main():
    threading.Thread(target=run_web, daemon=True).start()
    tok = os.environ.get("BOT_TOKEN")
    if not tok: return
    asyncio.create_task(smart_purge_scheduler())
    await run_bot(tok.strip())

if __name__ == "__main__":
    asyncio.run(main())