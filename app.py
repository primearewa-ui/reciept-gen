import asyncio
import html
import io
import json
import logging
import os
import random
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from PIL import Image, ImageDraw, ImageFont, ImageOps
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("receiptgen")

# Configuration is read at request time so Vercel can import the module even
# when environment variables have not yet been configured.
TOKEN = os.getenv("BOT_TOKEN", "").strip()
SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
ADMIN = int(os.getenv("ADMIN_ID", "0") or "0")
R_URL = (os.getenv("KV_REST_API_URL") or os.getenv("UPSTASH_REDIS_REST_URL") or "").strip().rstrip("/")
R_TOKEN = (os.getenv("KV_REST_API_TOKEN") or os.getenv("UPSTASH_REDIS_REST_TOKEN") or "").strip()
PRICE = int(os.getenv("PREMIUM_PRICE_STARS", "100"))
FREE_DAILY = int(os.getenv("FREE_DAILY_RECEIPTS", "3"))
CURRENCY = os.getenv("BUSINESS_CURRENCY", "NGN").upper()
SUPPORT_CONTACT = os.getenv("SUPPORT_CONTACT", "the bot owner")

FX = {
    "party": "5046509860389126442",
    "fire": "5104841245755180586",
    "love": "5159385139981059251",
}

app = FastAPI(title="ReceiptGen Telegram Webhook", version="2.0.0")
http = httpx.AsyncClient(timeout=httpx.Timeout(35.0, connect=10.0))

LANGUAGES = {
    "en": ("English", "Create clean receipts in seconds.", "🧾 New Receipt", "🏪 My Business", "⭐ Premium", "🌍 Language", "❓ Help", "✅ Saved.", "Today's free receipts are used."),
    "ha": ("Hausa", "Yi rasit mai kyau cikin sauƙi.", "🧾 Sabon Rasit", "🏪 Kasuwancina", "⭐ Premium", "🌍 Harshe", "❓ Taimako", "✅ An adana.", "Rasit na kyauta na yau sun ƙare."),
    "fr": ("Français", "Créez des reçus en quelques secondes.", "🧾 Nouveau reçu", "🏪 Mon commerce", "⭐ Premium", "🌍 Langue", "❓ Aide", "✅ Enregistré.", "Reçus gratuits du jour épuisés."),
    "ar": ("العربية", "أنشئ إيصالات أنيقة في ثوانٍ.", "🧾 إيصال جديد", "🏪 متجري", "⭐ بريميوم", "🌍 اللغة", "❓ مساعدة", "✅ تم الحفظ.", "انتهت إيصالات اليوم المجانية."),
    "pt": ("Português", "Crie recibos em segundos.", "🧾 Novo recibo", "🏪 Meu negócio", "⭐ Premium", "🌍 Idioma", "❓ Ajuda", "✅ Salvo.", "Os recibos grátis de hoje acabaram."),
    "sw": ("Kiswahili", "Tengeneza risiti kwa sekunde.", "🧾 Risiti mpya", "🏪 Biashara yangu", "⭐ Premium", "🌍 Lugha", "❓ Msaada", "✅ Imehifadhiwa.", "Risiti za bure za leo zimeisha."),
}
EXAMPLE = "<code>Amina\nShoes 2 15000\nBag 1 8000</code>"

COLORS = [
    ("Violet", (91, 33, 182)), ("Ocean", (3, 105, 161)),
    ("Emerald", (4, 120, 87)), ("Ruby", (159, 18, 57)),
    ("Sunset", (194, 65, 12)), ("Slate", (51, 65, 85)),
    ("Gold", (146, 104, 14)), ("Rose", (190, 24, 93)),
]
LAYOUTS = ["Classic", "Minimal", "Night"]
FREE_STYLES = 6


def require_config() -> None:
    missing = []
    if not TOKEN:
        missing.append("BOT_TOKEN")
    if not SECRET:
        missing.append("WEBHOOK_SECRET")
    if not R_URL:
        missing.append("KV_REST_API_URL (or UPSTASH_REDIS_REST_URL)")
    if not R_TOKEN:
        missing.append("KV_REST_API_TOKEN (or UPSTASH_REDIS_REST_TOKEN)")
    if missing:
        raise HTTPException(status_code=503, detail="Missing environment configuration: " + ", ".join(missing))


async def redis(*cmd: Any) -> Any:
    require_redis_config()
    try:
        response = await http.post(
            R_URL,
            json=[str(part) for part in cmd],
            headers={"Authorization": f"Bearer {R_TOKEN}"},
        )
        response.raise_for_status()
        body = response.json()
        if body.get("error"):
            raise RuntimeError(body["error"])
        return body.get("result")
    except Exception:
        log.exception("Upstash Redis command failed: %s", cmd[0] if cmd else "unknown")
        raise


def require_redis_config() -> None:
    if not R_URL or not R_TOKEN:
        raise RuntimeError("Upstash Redis credentials are missing. Configure KV_REST_API_URL and KV_REST_API_TOKEN.")


async def tg(method: str, data: dict, files=None) -> dict:
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is not configured.")
    kwargs = {"data": data, "files": files} if files else {"json": data}
    response = await http.post(f"https://api.telegram.org/bot{TOKEN}/{method}", **kwargs)
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        log.warning("Telegram %s failed: %s", method, result.get("description"))
    return result


async def say(chat: int, message: str, inline=None, keys=None, fx="love") -> None:
    data = {"chat_id": chat, "text": message, "parse_mode": "HTML"}
    if fx in FX:
        data["message_effect_id"] = FX[fx]
    if inline:
        data["reply_markup"] = {"inline_keyboard": inline}
    if keys:
        data["reply_markup"] = {
            "keyboard": keys,
            "resize_keyboard": True,
            "is_persistent": False,
        }
    result = await tg("sendMessage", data)
    if not result.get("ok") and "message_effect_id" in data:
        data.pop("message_effect_id", None)
        await tg("sendMessage", data)


def btn(label: str, callback: str) -> dict:
    return {"text": label, "callback_data": callback}


def money(value: float) -> str:
    return f"{CURRENCY} {value:,.2f}"


async def welcome(chat: int, language: tuple) -> None:
    await say(
        chat,
        f"💎 <b>{html.escape(language[1])}</b>\n\nChoose an option below.",
        keys=[
            [language[2], language[3]],
            ["🎨 Designs", "👤 Profile"],
            ["📊 Sales History", "📈 Sales Summary"],
            [language[4], language[5]],
            [language[6]],
        ],
        fx="party",
    )


def style_name(number: int) -> str:
    return f"{COLORS[number % 8][0]} {LAYOUTS[number // 8]}"


def draw_receipt(business: dict, customer: str, items: list, number: int,
                 pro: bool, style: int = 0, banner=None) -> bytes:
    width = 900
    height = 650 + 76 * len(items)
    layout, brand = style // 8, COLORS[style % 8][1]
    paper, ink = ((17, 24, 39), (243, 244, 246)) if layout == 2 else ((255, 255, 255), (31, 41, 55))
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)

    def put(x, y, value, size=30, fill=None, anchor="la"):
        draw.text((x, y), str(value), font=ImageFont.load_default(size=size), fill=fill or ink, anchor=anchor)

    if banner is not None:
        image.paste(ImageOps.fit(banner.convert("RGB"), (900, 180)), (0, 0))
        draw.rectangle((0, 180, width, 192), fill=brand)
    elif layout == 1:
        draw.rectangle((0, 0, width, 18), fill=brand)
    else:
        draw.rectangle((0, 0, width, 180), fill=brand)

    if banner is None:
        header_fill = "white" if layout != 1 else brand
        put(55, 48, business.get("name", "My Business")[:38], 52, header_fill)
        if business.get("phone"):
            put(55, 115, business["phone"][:45], 25, header_fill)
        if business.get("address") and layout != 1:
            put(55, 148, business["address"][:55], 20, header_fill)

    stamp = datetime.now(timezone.utc).astimezone().strftime("%d %b %Y, %H:%M")
    put(55, 225, f"RECEIPT #{number}  ·  {stamp}", 25)
    put(55, 270, f"Customer: {customer[:45]}", 30)
    y = 345
    total = 0.0
    for name, quantity, unit_price in items:
        line_total = quantity * unit_price
        total += line_total
        put(55, y, f"{name[:30]}  x{quantity}", 27)
        put(845, y, f"{line_total:,.2f}", 27, anchor="ra")
        y += 76
    draw.line((55, y, 845, y), fill=brand, width=4)
    put(55, y + 35, "TOTAL", 45)
    put(845, y + 35, money(total), 45, ink if layout == 2 else brand, "ra")
    put(450, y + 135, "Issued by the seller. Not a bank payment confirmation.", 20, (130, 130, 130), "ma")
    if not pro:
        put(450, y + 190, "Made with ReceiptGen", 24, brand, "ma")

    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def make_pdf(business: dict, customer: str, items: list, number: int, total: float) -> bytes:
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    page_width, page_height = A4
    x = 48
    y = page_height - 55
    pdf.setTitle(f"Receipt {number}")
    pdf.setFont("Helvetica-Bold", 19)
    pdf.drawString(x, y, business.get("name", "My Business")[:55])
    y -= 23
    pdf.setFont("Helvetica", 9)
    for detail in (business.get("phone", ""), business.get("address", "")):
        if detail:
            pdf.drawString(x, y, detail[:95])
            y -= 14
    y -= 15
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawString(x, y, f"RECEIPT #{number}")
    y -= 20
    pdf.setFont("Helvetica", 10)
    pdf.drawString(x, y, f"Date: {datetime.now().astimezone().strftime('%d %b %Y %H:%M')}")
    y -= 18
    pdf.drawString(x, y, f"Customer: {customer[:80]}")
    y -= 28
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(x, y, "Item")
    pdf.drawRightString(page_width - x - 120, y, "Qty")
    pdf.drawRightString(page_width - x, y, "Amount")
    y -= 12
    pdf.line(x, y, page_width - x, y)
    y -= 20
    pdf.setFont("Helvetica", 10)
    for name, quantity, unit_price in items:
        if y < 90:
            pdf.showPage()
            y = page_height - 55
            pdf.setFont("Helvetica", 10)
        pdf.drawString(x, y, name[:55])
        pdf.drawRightString(page_width - x - 120, y, str(quantity))
        pdf.drawRightString(page_width - x, y, f"{quantity * unit_price:,.2f}")
        y -= 19
    y -= 8
    pdf.line(x, y, page_width - x, y)
    y -= 25
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawRightString(page_width - x, y, f"TOTAL: {money(total)}")
    y -= 45
    pdf.setFont("Helvetica", 8)
    pdf.drawCentredString(page_width / 2, y, "Issued by the seller. Not a bank payment confirmation.")
    pdf.save()
    return output.getvalue()


def parse_receipt(text: str):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ValueError("Please enter a customer name and at least one item.")
    customer = lines[0][:80]
    items = []
    for line in lines[1:]:
        parts = line.replace(",", "").rsplit(maxsplit=2)
        quantity = 1
        if len(parts) == 3 and parts[1].isdigit():
            name, quantity_text, price_text = parts
            quantity = int(quantity_text)
        else:
            try:
                name, price_text = line.replace(",", "").rsplit(maxsplit=1)
            except ValueError:
                raise ValueError("Each item needs a name and price.")
        try:
            unit_price = float(price_text)
        except ValueError:
            raise ValueError("Item prices must be numbers.")
        if not name or not (0 < quantity <= 100000 and 0 <= unit_price < 1e10):
            raise ValueError("Check the item quantity and price.")
        items.append((name[:60], quantity, unit_price))
    if not 0 < len(items) <= 15:
        raise ValueError("A receipt can contain between 1 and 15 items.")
    return customer, items


async def get_business(uid: int) -> dict:
    raw = await redis("GET", f"r:biz:{uid}")
    if not raw:
        return {"name": "My Business", "phone": "", "address": ""}
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (TypeError, json.JSONDecodeError):
        pass
    return {"name": str(raw), "phone": "", "address": ""}


async def get_style(uid: int) -> int:
    value = await redis("GET", f"r:style:{uid}")
    if value is None:
        value = random.randrange(FREE_STYLES)
        await redis("SET", f"r:style:{uid}", value)
    return int(value)


async def is_pro(uid: int) -> bool:
    if uid == ADMIN and ADMIN:
        return True
    return bool(await redis("EXISTS", f"r:pro:{uid}"))


async def designs(chat: int, uid: int, page: int) -> None:
    start = page * 8
    pro = await is_pro(uid)
    rows = []
    for offset in range(start, start + 8, 2):
        row = []
        for number in (offset, offset + 1):
            label = ("" if number < FREE_STYLES or pro else "🔒 ") + style_name(number)
            row.append(btn(label, f"pick:{number}"))
        rows.append(row)
    rows.append([btn(("• " if index == page else "") + LAYOUTS[index], f"page:{index}") for index in range(3)])
    if pro:
        rows.append([btn("🖌 My personal design", "custom")])
    await say(chat, f"🎨 <b>24 designs</b>\nYours: {style_name(await get_style(uid))}", rows, fx="fire")


async def pick(chat: int, uid: int, number: int) -> None:
    if number >= FREE_STYLES and not await is_pro(uid):
        await buy(chat)
        return
    await redis("SET", f"r:style:{uid}", number)
    business = await get_business(uid)
    preview = draw_receipt(business, "Sample customer", [("Sample item", 2, 1500)], 1, await is_pro(uid), number)
    await tg("sendPhoto", {"chat_id": chat, "caption": f"✅ {style_name(number)} selected"}, {"photo": ("preview.png", preview, "image/png")})


async def record_sale(uid: int, record: dict) -> None:
    key = f"r:sales:{uid}"
    await redis("LPUSH", key, json.dumps(record, ensure_ascii=False))
    await redis("LTRIM", key, 0, 99)


async def make_receipt(chat: int, uid: int, raw_text: str, language: tuple) -> None:
    try:
        customer, items = parse_receipt(raw_text)
    except ValueError as error:
        await say(chat, f"⚠️ {html.escape(str(error))}\n\n{EXAMPLE}")
        return

    pro = await is_pro(uid)
    day = datetime.now().astimezone().strftime("%Y%m%d")
    daily_key = f"r:day:{uid}:{day}"
    used = await redis("INCR", daily_key)
    await redis("EXPIRE", daily_key, 172800)
    if not pro and int(used) > FREE_DAILY:
        await say(chat, language[8])
        await buy(chat)
        return

    business = await get_business(uid)
    number = await redis("INCR", f"r:num:{uid}")
    number = int(number)
    style = await get_style(uid)
    if not pro:
        style %= FREE_STYLES

    banner = None
    design_id = await redis("GET", f"r:design:{uid}")
    if pro and design_id:
        try:
            file_bytes = await download_telegram_file(str(design_id))
            banner = Image.open(io.BytesIO(file_bytes)).convert("RGB")
        except Exception:
            log.exception("Could not load user's custom receipt banner")

    total = sum(quantity * price for _, quantity, price in items)
    png = draw_receipt(business, customer, items, number, pro, style, banner)
    pdf_bytes = make_pdf(business, customer, items, number, total)

    await tg("sendPhoto", {"chat_id": chat, "caption": f"🧾 Receipt #{number} · {money(total)}"}, {"photo": ("receipt.png", png, "image/png")})
    await tg("sendDocument", {"chat_id": chat, "caption": f"📄 PDF copy · Receipt #{number}"}, {"document": ("receipt.pdf", pdf_bytes, "application/pdf")})

    await record_sale(uid, {
        "number": number,
        "date": datetime.now(timezone.utc).isoformat(),
        "customer": customer,
        "items": items,
        "total": total,
        "currency": CURRENCY,
    })
    await redis("INCR", "r:made")


async def download_telegram_file(file_id: str) -> bytes:
    result = await tg("getFile", {"file_id": file_id})
    if not result.get("ok"):
        raise RuntimeError("Telegram could not find the file.")
    file_path = result["result"]["file_path"]
    response = await http.get(f"https://api.telegram.org/file/bot{TOKEN}/{file_path}")
    response.raise_for_status()
    return response.content


async def buy(chat: int) -> None:
    result = await tg("createInvoiceLink", {
        "title": "ReceiptGen Premium",
        "payload": "receiptgen_premium_monthly",
        "currency": "XTR",
        "description": "Unlimited receipts, all 24 designs and custom branding",
        "subscription_period": 2592000,
        "prices": [{"label": "Premium monthly", "amount": PRICE}],
    })
    if not result.get("ok"):
        await say(chat, "Sorry, I couldn't create the payment link right now. Please try again later.")
        return
    await say(
        chat,
        "⭐ <b>PREMIUM</b>\n\n✅ Unlimited receipts\n✅ No ReceiptGen mark\n✅ All 24 designs\n✅ Personal brand header\n\nRenews every 30 days until cancelled.",
        [[{"text": f"Pay {PRICE} Telegram Stars / month", "url": result["result"]}]],
        fx="fire",
    )


async def sales_history(chat: int, uid: int) -> None:
    records = await redis("LRANGE", f"r:sales:{uid}", 0, 9) or []
    if not records:
        await say(chat, "📊 You don't have any saved sales yet. Create your first receipt to start your history.")
        return
    lines = ["📊 <b>Your latest sales</b>"]
    for raw in records:
        try:
            sale = json.loads(raw)
            lines.append(f"#{sale['number']} · {html.escape(sale['customer'])} · <b>{money(float(sale['total']))}</b>")
        except Exception:
            continue
    await say(chat, "\n".join(lines))


async def sales_summary(chat: int, uid: int) -> None:
    records = await redis("LRANGE", f"r:sales:{uid}", 0, 99) or []
    today = datetime.now(timezone.utc).astimezone().date()
    today_total = 0.0
    all_total = 0.0
    today_count = 0
    for raw in records:
        try:
            sale = json.loads(raw)
            amount = float(sale.get("total", 0))
            all_total += amount
            sale_date = datetime.fromisoformat(sale["date"]).astimezone().date()
            if sale_date == today:
                today_total += amount
                today_count += 1
        except Exception:
            continue
    await say(
        chat,
        "📈 <b>Sales summary</b>\n\n"
        f"Today's receipts: <b>{today_count}</b>\n"
        f"Today's recorded sales: <b>{money(today_total)}</b>\n"
        f"Recorded sales (latest 100): <b>{money(all_total)}</b>\n\n"
        "Note: this summary includes receipts created with this bot, not independently verified payments.",
    )


async def set_business(chat: int, uid: int, value: str) -> None:
    state = await redis("GET", f"r:state:{uid}")
    business = await get_business(uid)
    if state == "biz_name":
        business["name"] = value[:60]
        await redis("SET", f"r:biz:{uid}", json.dumps(business, ensure_ascii=False))
        await redis("SET", f"r:state:{uid}", "biz_phone", "EX", 600)
        await say(chat, "📞 Send your business phone number, or type <code>skip</code>.")
    elif state == "biz_phone":
        business["phone"] = "" if value.lower() == "skip" else value[:35]
        await redis("SET", f"r:biz:{uid}", json.dumps(business, ensure_ascii=False))
        await redis("SET", f"r:state:{uid}", "biz_address", "EX", 600)
        await say(chat, "📍 Send your business address, or type <code>skip</code>.")
    elif state == "biz_address":
        business["address"] = "" if value.lower() == "skip" else value[:100]
        await redis("SET", f"r:biz:{uid}", json.dumps(business, ensure_ascii=False))
        await redis("DEL", f"r:state:{uid}")
        await say(chat, "✅ Your business profile has been saved.")
    else:
        await redis("DEL", f"r:state:{uid}")


async def admin_command(message: dict, parts: list) -> bool:
    command = parts[0].split("@")[0]
    if command == "/admin":
        users = await redis("SCARD", "r:users") or 0
        receipts = await redis("GET", "r:made") or 0
        await say(
            ADMIN,
            f"🛠 <b>ADMIN</b>\n👥 Users: {users}\n🧾 Receipts: {receipts}\n\n"
            "/users\n/give USER_ID DAYS\n/remove USER_ID\n"
            "Reply to a message with /broadcast to prepare a broadcast.",
            [[btn("👥 Users", "a:users"), btn("📢 Broadcast help", "a:bc")]],
            fx="fire",
        )
    elif command == "/users":
        ids = await redis("ZREVRANGE", "r:seen", 0, 29) or []
        names = await redis("HMGET", "r:names", *ids) if ids else []
        lines = [f"{html.escape(str(name or '?'))} · <code>{user_id}</code>" for user_id, name in zip(ids, names or [])]
        await say(ADMIN, "\n".join(lines) or "No users yet.")
    elif command == "/give" and len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit() and int(parts[2]) > 0:
        await redis("SET", f"r:pro:{parts[1]}", 1, "EX", int(parts[2]) * 86400)
        await say(ADMIN, "✅ Premium access granted.")
    elif command == "/remove" and len(parts) == 2 and parts[1].isdigit():
        await redis("DEL", f"r:pro:{parts[1]}")
        await say(ADMIN, "✅ Manual premium access removed. This does not cancel an active Telegram subscription.")
    elif command == "/broadcast" and message.get("reply_to_message"):
        reply_id = message["reply_to_message"]["message_id"]
        await say(ADMIN, "Send this message to all users?", [[btn("✅ Confirm broadcast", f"bc:{reply_id}:0")]])
    else:
        return False
    return True


async def broadcast(message_id: int, cursor: str) -> None:
    next_cursor, user_ids = await redis("SSCAN", "r:users", cursor, "COUNT", 100)
    sent = 0
    for user_id in user_ids or []:
        try:
            await tg("copyMessage", {"chat_id": user_id, "from_chat_id": ADMIN, "message_id": message_id})
            sent += 1
        except Exception:
            log.exception("Broadcast failed for user %s", user_id)
        await asyncio.sleep(0.06)
    done = str(next_cursor) == "0"
    await say(ADMIN, f"✅ Broadcast batch sent ({sent})." if done else f"Batch sent ({sent}). Continue?", None if done else [[btn("▶️ Next batch", f"bc:{message_id}:{next_cursor}")] ])


async def on_message(message: dict) -> None:
    chat = message["chat"]["id"]
    user_id = message["from"]["id"]
    text = (message.get("text") or message.get("caption") or "").strip()

    await redis("SADD", "r:users", user_id)
    await redis("ZADD", "r:seen", int(time.time()), user_id)
    user = message["from"]
    display_name = "@" + user["username"] if user.get("username") else user.get("first_name", "?")
    await redis("HSET", "r:names", user_id, display_name)

    language_code = await redis("GET", f"r:lang:{user_id}") or "en"
    language = LANGUAGES.get(language_code, LANGUAGES["en"])
    parts = text.split()

    if user_id == ADMIN and parts and await admin_command(message, parts):
        return

    state_key = f"r:state:{user_id}"
    state = await redis("GET", state_key)

    if message.get("photo"):
        if await is_pro(user_id) and state == "custom":
            await tg("forwardMessage", {"chat_id": ADMIN, "from_chat_id": chat, "message_id": message["message_id"]})
            await say(ADMIN, f"🖌 Design request from <code>{user_id}</code>")
            await redis("DEL", state_key)
            await say(chat, "✅ Your design request has been sent.")
        else:
            await welcome(chat, language)
        return

    if text == "🎨 Designs":
        await designs(chat, user_id, 0)
    elif text == "👤 Profile":
        premium = await is_pro(user_id)
        profile = await get_business(user_id)
        plan = "⭐ Premium" if premium else "🆓 Free"
        await say(chat, f"👤 <b>{plan}</b>\n🏪 {html.escape(profile.get('name', 'My Business'))}\n🧾 Receipts created: {await redis('GET', f'r:num:{user_id}') or 0}\n🎨 {style_name(await get_style(user_id))}")
    elif text == "📊 Sales History" or text == "/history":
        await sales_history(chat, user_id)
    elif text == "📈 Sales Summary" or text == "/summary":
        await sales_summary(chat, user_id)
    elif text == language[2] or text == "/new":
        await redis("DEL", state_key)
        await say(chat, f"🧾 Send the customer's name, then one item per line.\n\n{EXAMPLE}")
    elif text == language[3] or text == "/business":
        await redis("SET", state_key, "biz_name", "EX", 600)
        await say(chat, "🏪 What is your business name?")
    elif text in (language[4], "/premium"):
        await buy(chat)
    elif text in (language[5], "/language"):
        await say(chat, "🌍 Choose your language:", [[btn(value[0], f"lang:{key}")] for key, value in LANGUAGES.items()])
    elif text in (language[6], "/help"):
        await say(chat, f"<b>How to create a receipt</b>\nSend the customer's name, then each item on a new line.\n\n{EXAMPLE}\n\nCommands: /new /business /history /summary /premium /terms")
    elif text == "/paysupport":
        await say(chat, f"Payment help: {html.escape(SUPPORT_CONTACT)}")
    elif text == "/terms":
        await say(chat, "Receipts are records issued by the seller. They are not proof of bank settlement. We store Telegram ID, display name, business profile, receipt history and usage data.")
    elif text == "/cancel":
        await redis("DEL", state_key)
        await say(chat, "Cancelled. Use the menu whenever you're ready.")
    elif text.lower() == "skip" and state in ("biz_phone", "biz_address"):
        await set_business(chat, user_id, text)
    elif state in ("biz_name", "biz_phone", "biz_address"):
        await set_business(chat, user_id, text)
    elif not text or text.startswith("/"):
        await welcome(chat, language)
    else:
        await make_receipt(chat, user_id, text, language)


async def handle_callback(callback: dict) -> None:
    await tg("answerCallbackQuery", {"callback_query_id": callback["id"]})
    user_id = callback["from"]["id"]
    data = callback.get("data", "")
    message = callback.get("message") or {}
    chat = message.get("chat", {}).get("id", user_id)

    if data.startswith("page:"):
        await designs(chat, user_id, int(data[5:]) % 3)
    elif data.startswith("pick:"):
        await pick(chat, user_id, int(data[5:]) % 24)
    elif data == "custom" and await is_pro(user_id):
        await redis("SET", f"r:state:{user_id}", "custom", "EX", 600)
        await say(chat, "🖌 Send your logo or a wide picture of your brand.")
    elif data == "a:users" and user_id == ADMIN:
        await admin_command({}, ["/users"])
    elif data == "a:bc" and user_id == ADMIN:
        await say(chat, "📢 Reply to a message with /broadcast to prepare a broadcast.")
    elif data.startswith("lang:") and data[5:] in LANGUAGES:
        await redis("SET", f"r:lang:{user_id}", data[5:])
        await welcome(chat, LANGUAGES[data[5:]])
    elif data.startswith("bc:") and user_id == ADMIN:
        _, message_id, cursor = data.split(":", 2)
        await broadcast(int(message_id), cursor)


@app.get("/")
async def home():
    return {"name": "ReceiptGen Telegram Bot", "status": "ok", "webhook_path": "/webhook"}


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/webhook")
async def webhook(request: Request):
    require_config()
    if request.headers.get("x-telegram-bot-api-secret-token") != SECRET:
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    update = await request.json()
    update_id = update.get("update_id")
    if update_id is None:
        raise HTTPException(status_code=400, detail="Missing update_id")

    # Claim each update once. Remove the claim on processing failure so Telegram
    # can retry instead of permanently losing the update.
    dedupe_key = f"r:upd:{update_id}"
    claimed = await redis("SET", dedupe_key, "processing", "NX", "EX", 86400)
    if not claimed:
        return {"ok": True, "duplicate": True}

    try:
        if query := update.get("pre_checkout_query"):
            valid = query.get("currency") == "XTR" and int(query.get("total_amount", 0)) == PRICE and query.get("invoice_payload") == "receiptgen_premium_monthly"
            await tg("answerPreCheckoutQuery", {
                "pre_checkout_query_id": query["id"],
                "ok": valid,
                **({"error_message": "This invoice is no longer valid. Please create a new one."} if not valid else {}),
            })
        elif message := update.get("message"):
            payment = message.get("successful_payment")
            if payment:
                if payment.get("invoice_payload") != "receiptgen_premium_monthly" or payment.get("currency") != "XTR":
                    raise RuntimeError("Unexpected Telegram payment payload or currency.")
                user_id = message["from"]["id"]
                charge_id = payment.get("telegram_payment_charge_id", "")
                if charge_id:
                    await redis("SET", f"r:payment:{charge_id}", "1", "NX", "EX", 31536000)
                expiration = payment.get("subscription_expiration_date")
                if expiration:
                    await redis("SET", f"r:pro:{user_id}", "1", "EXAT", int(expiration))
                else:
                    await redis("SET", f"r:pro:{user_id}", "1", "EX", 2592000)
                await say(message["chat"]["id"], "✅ ⭐ Your Premium subscription is active. Thank you!", fx="party")
                if ADMIN:
                    await say(ADMIN, f"💰 New Premium payment from <code>{user_id}</code>", fx="party")
            elif message.get("chat", {}).get("type") == "private":
                await on_message(message)
        elif callback := update.get("callback_query"):
            await handle_callback(callback)

        await redis("SET", dedupe_key, "done", "EX", 86400)
        return {"ok": True}
    except Exception:
        await redis("DEL", dedupe_key)
        log.exception("Failed to process Telegram update %s", update_id)
        raise HTTPException(status_code=500, detail="Update processing failed; Telegram may retry.")


@app.on_event("shutdown")
async def close_http_client():
    await http.aclose()
