import asyncio
import html
import io
import json
import logging
import os
import random
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from PIL import Image, ImageDraw, ImageFont, ImageOps
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader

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


def decimal_amount(value) -> Decimal:
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("Amount must be a finite number.")
    return amount


def money(value, currency=None) -> str:
    return f"{currency or CURRENCY} {decimal_amount(value):,.2f}"


async def welcome(chat: int, language: tuple) -> None:
    await say(
        chat,
        f"💎 <b>{html.escape(language[1])}</b>\n\n"
        "🧾 New Receipt: record a sale and get a PNG and PDF.\n"
        "🎨 Designs: choose your receipt style.\n"
        "📦 Orders: mark payment status and prepare reminders.\n"
        "Statuses are set by you; bank payments are not checked.",
        keys=[
            [language[2], language[3]],
            ["🎨 Designs", "🖼 My Logo"],
            ["📦 Orders", "👤 Profile"],
            ["📊 Sales History", "📈 Sales Summary"],
            [language[4], language[5]],
            [language[6]],
        ],
        fx="party",
    )


def style_name(number: int) -> str:
    return f"{COLORS[number % 8][0]} {LAYOUTS[number // 8]}"


def draw_receipt(business: dict, customer: str, items: list, number: int,
                 pro: bool, style: int = 0, banner=None, logo_image=None) -> bytes:
    """Render one of 24 combinations of layout and colour."""
    width = 900
    height = 650 + 76 * len(items)
    layout, brand = style // 8, COLORS[style % 8][1]
    paper, ink = ((17, 24, 39), (243, 244, 246)) if layout == 2 else ((255, 255, 255), (31, 41, 55))
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)

    def put(x, y, value, size=30, fill=None, anchor="la", max_width=None):
        value = str(value)
        font = ImageFont.load_default(size=size)
        while max_width and draw.textlength(value, font=font) > max_width and size > 13:
            size -= 1
            font = ImageFont.load_default(size=size)
        while max_width and value and draw.textlength(value, font=font) > max_width:
            value = value[:-2]
        draw.text((x, y), value, font=font, fill=fill or ink, anchor=anchor)

    if banner is not None:
        image.paste(ImageOps.fit(banner.convert("RGB"), (900, 180)), (0, 0))
        draw.rectangle((0, 180, width, 192), fill=brand)
    else:
        if layout == 1:
            draw.rectangle((0, 0, width, 18), fill=brand)
        else:
            draw.rectangle((0, 0, width, 180), fill=brand)
        header_fill = "white" if layout != 1 else brand
        put(55, 48, business.get("name", "My Business"), 52, header_fill, max_width=620 if logo_image else 790)
        if business.get("phone"):
            put(55, 112, business["phone"], 25, header_fill, max_width=620 if logo_image else 790)
        if business.get("address"):
            put(55, 148, business["address"], 20, header_fill, max_width=620 if logo_image else 790)
    if logo_image is not None:
        logo = ImageOps.contain(logo_image.convert("RGB"), (125, 125))
        image.paste(logo, (width - 155 + (125 - logo.width) // 2, 28 + (125 - logo.height) // 2))

    stamp = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    put(55, 218, f"RECEIPT #{number}", 28, brand if layout != 2 else ink)
    put(845, 218, stamp, 22, ink, "ra", 330)
    put(55, 270, f"Customer: {customer}", 29, ink, max_width=790)
    put(55, 315, "ITEM", 19, ink)
    put(455, 315, "QTY", 19, ink, "ma")
    put(640, 315, "UNIT", 19, ink, "ra")
    put(845, 315, "AMOUNT", 19, ink, "ra")
    y = 355
    total = Decimal("0")
    for index, (name, quantity, unit_price) in enumerate(items):
        line_total = quantity * decimal_amount(unit_price)
        total += line_total
        if index % 2 == 0 and layout != 2:
            draw.rounded_rectangle((42, y - 8, 858, y + 55), radius=12, fill=(247, 248, 252))
        put(55, y, name, 27, ink, max_width=340)
        put(455, y, str(quantity), 24, ink, "ma", 85)
        put(640, y, f"{decimal_amount(unit_price):,.2f}", 23, ink, "ra", 170)
        put(845, y, f"{line_total:,.2f}", 27, ink, "ra", 190)
        y += 76
    draw.line((55, y, 845, y), fill=brand, width=4)
    put(55, y + 35, "TOTAL", 40, ink)
    put(845, y + 35, money(total), 40, ink if layout == 2 else brand, "ra", 510)
    disclaimer_color = (195, 200, 210) if layout == 2 else (105, 105, 105)
    put(450, y + 135, "Issued by the seller. Not a bank payment confirmation.", 22, disclaimer_color, "ma", 790)
    if not pro:
        put(450, y + 190, "Made with ReceiptGen", 24, brand, "ma")

    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def make_pdf(business: dict, customer: str, items: list, number: int, total,
             style: int = 0, pro: bool = False, logo_image=None, banner=None) -> bytes:
    """Vector PDF: the chosen colour and branding match the PNG receipt."""
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    page_width, page_height = A4
    x = 48
    y = page_height - 55
    color = COLORS[style % 8][1]
    layout = style // 8
    pdf.setTitle(f"Receipt {number}")
    pdf.setFillColorRGB(*(channel / 255 for channel in color))
    pdf.rect(0, page_height - 15, page_width, 15, fill=1, stroke=0)
    if banner is None and layout in (0, 2):
        pdf.setFillColorRGB(*(channel / 255 for channel in color) if layout == 0 else (0.07, 0.09, 0.15))
        pdf.rect(0, page_height - 120, page_width, 105, fill=1, stroke=0)
    if banner is not None:
        banner_buffer = io.BytesIO()
        ImageOps.fit(banner.convert("RGB"), (900, 180)).save(banner_buffer, format="PNG")
        banner_buffer.seek(0)
        pdf.drawImage(ImageReader(banner_buffer), x, y - 70, width=page_width - 2*x, height=75)
        y -= 92
    if logo_image is not None:
        logo_buffer = io.BytesIO()
        ImageOps.contain(logo_image.convert("RGB"), (200, 200)).save(logo_buffer, format="PNG")
        logo_buffer.seek(0)
        pdf.drawImage(ImageReader(logo_buffer), page_width - x - 65, y - 50, width=65, height=50, preserveAspectRatio=True, anchor="c")
    if banner is None and layout in (0, 2):
        pdf.setFillColorRGB(1, 1, 1)
    else:
        pdf.setFillColorRGB(*(channel / 255 for channel in color))
    pdf.setFont("Helvetica-Bold", 19)
    pdf.drawString(x, y, business.get("name", "My Business")[:38])
    y -= 23
    pdf.setFont("Helvetica", 9)
    for detail in (business.get("phone", ""), business.get("address", "")):
        if detail:
            pdf.drawString(x, y, detail[:70])
            y -= 14
    y -= 25
    pdf.setFillColorRGB(0.2, 0.2, 0.24)
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawString(x, y, f"RECEIPT #{number}")
    y -= 20
    pdf.setFont("Helvetica", 10)
    pdf.drawString(x, y, f"Date: {datetime.now(timezone.utc).strftime('%d %b %Y %H:%M UTC')}")
    y -= 18
    pdf.drawString(x, y, f"Customer: {customer[:60]}")
    y -= 28
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(x, y, "Item")
    pdf.drawRightString(page_width - x - 225, y, "Qty")
    pdf.drawRightString(page_width - x - 125, y, "Unit price")
    pdf.drawRightString(page_width - x, y, "Amount")
    y -= 12
    pdf.line(x, y, page_width - x, y)
    y -= 20
    pdf.setFont("Helvetica", 10)
    for name, quantity, unit_price in items:
        if y < 130:
            pdf.showPage()
            y = page_height - 55
            pdf.setFont("Helvetica", 10)
        pdf.drawString(x, y, name[:35])
        pdf.drawRightString(page_width - x - 225, y, str(quantity))
        pdf.drawRightString(page_width - x - 125, y, f"{decimal_amount(unit_price):,.2f}")
        pdf.drawRightString(page_width - x, y, f"{quantity * decimal_amount(unit_price):,.2f}")
        y -= 19
    if y < 115:
        pdf.showPage()
        y = page_height - 55
    y -= 8
    pdf.line(x, y, page_width - x, y)
    y -= 25
    pdf.setFillColorRGB(*(channel / 255 for channel in color))
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawRightString(page_width - x, y, f"TOTAL: {money(total)}")
    y -= 36
    pdf.setFillColorRGB(0.4, 0.4, 0.4)
    pdf.setFont("Helvetica", 8)
    pdf.drawCentredString(page_width / 2, y, "Issued by the seller. Not a bank payment confirmation.")
    if not pro:
        pdf.drawCentredString(page_width / 2, y - 16, "Made with ReceiptGen")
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
            unit_price = decimal_amount(price_text)
        except (ValueError, InvalidOperation):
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
        rows.append([btn("🖼 Upload logo", "logo"), btn("🗑 Remove logo", "logo:remove")])
        rows.append([btn("🖌 Request custom banner", "custom")])
    await say(chat, f"🎨 <b>24 designs</b>\nYours: {style_name(await get_style(uid))}", rows, fx="fire")


async def pick(chat: int, uid: int, number: int) -> None:
    if number >= FREE_STYLES and not await is_pro(uid):
        await buy(chat)
        return
    await redis("SET", f"r:style:{uid}", number)
    business = await get_business(uid)
    preview = draw_receipt(business, "Sample customer", [("Sample item", 2, 1500)], 1, await is_pro(uid), number)
    await tg("sendPhoto", {"chat_id": chat, "caption": f"✅ {style_name(number)} selected"}, {"photo": ("preview.png", preview, "image/png")})


RECORD_SALE = """
redis.call('LPUSH', KEYS[1], ARGV[1])
local old = redis.call('LRANGE', KEYS[1], 100, -1)
redis.call('LTRIM', KEYS[1], 0, 99)
for _, raw in ipairs(old) do
    local ok, sale = pcall(cjson.decode, raw)
    if ok and type(sale) == 'table' and sale.number then
        redis.call('HDEL', KEYS[2], tostring(sale.number))
    end
end
return 1
"""


async def record_sale(uid: int, record: dict) -> None:
    await redis("EVAL", RECORD_SALE, 2, f"r:sales:{uid}", f"r:status:{uid}",
                json.dumps(record, ensure_ascii=False, default=str))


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

    logo_image = await get_logo(uid) if pro else None
    total = sum((quantity * decimal_amount(price) for _, quantity, price in items), Decimal("0"))
    png = draw_receipt(business, customer, items, number, pro, style, banner, logo_image)
    pdf_bytes = make_pdf(business, customer, items, number, total, style, pro, logo_image, banner)

    try:
        photo_result = await tg("sendPhoto", {"chat_id": chat, "caption": f"🧾 Receipt #{number} · {money(total)}"}, {"photo": ("receipt.png", png, "image/png")})
    except httpx.HTTPStatusError as error:
        if 400 <= error.response.status_code < 500:
            await redis("DECR", daily_key)
        raise
    if not photo_result.get("ok"):
        await redis("DECR", daily_key)
        raise RuntimeError("Receipt image could not be delivered")
    pdf_delivered = False
    try:
        pdf_result = await tg("sendDocument", {"chat_id": chat, "caption": f"📄 PDF copy · Receipt #{number}"}, {"document": ("receipt.pdf", pdf_bytes, "application/pdf")})
        pdf_delivered = bool(pdf_result.get("ok"))
    except httpx.HTTPError:
        log.warning("Receipt PDF delivery failed for receipt %s", number)
    if not pdf_delivered:
        log.warning("Receipt PDF could not be delivered for receipt %s", number)

    await record_sale(uid, {
        "number": number,
        "date": datetime.now(timezone.utc).isoformat(),
        "customer": customer,
        "items": items,
        "total": total,
        "currency": CURRENCY,
    })
    await redis("INCR", "r:made")
    pdf_notice = "" if pdf_delivered else "The PDF could not be delivered; the receipt image was sent.\n\n"
    await say(chat, f"{pdf_notice}📦 <b>Order #{number}</b> is saved. Mark its payment status when you know it. "
                    "The bot does not check bank payments.",
              [[btn("Mark unpaid", f"status:unpaid:{number}"), btn("Mark paid", f"status:paid:{number}")],
               [btn("View order", f"order:{number}")]])


async def get_logo(uid: int):
    file_id = await redis("GET", f"r:logo:{uid}")
    if not file_id:
        return None
    try:
        raw = await download_telegram_file(str(file_id))
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > 16_000_000:
                raise ValueError("Logo dimensions are too large")
            image.load()
            return ImageOps.exif_transpose(image).convert("RGB")
    except Exception as error:
        log.warning("Could not load business logo: %s", type(error).__name__)
        return None


async def download_telegram_file(file_id: str) -> bytes:
    result = await tg("getFile", {"file_id": file_id})
    if not result.get("ok"):
        raise RuntimeError("Telegram could not find the file.")
    file_path = result["result"]["file_path"]
    response = await http.get(f"https://api.telegram.org/file/bot{TOKEN}/{file_path}")
    response.raise_for_status()
    if len(response.content) > 5_000_000:
        raise ValueError("Image is too large; use a photo under 5 MB.")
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


async def get_sales(uid: int, limit: int = 100) -> list:
    records = await redis("LRANGE", f"r:sales:{uid}", 0, limit - 1) or []
    sales = []
    for raw in records:
        try:
            sale = json.loads(raw)
            if isinstance(sale, dict) and int(sale["number"]) > 0:
                decimal_amount(sale.get("total", 0))
                sales.append(sale)
        except (ValueError, InvalidOperation, TypeError, KeyError):
            log.warning("Ignoring an invalid saved order")
    return sales


async def find_sale(uid: int, number: int):
    return next((sale for sale in await get_sales(uid) if int(sale["number"]) == number), None)


async def sales_history(chat: int, uid: int, page: int = 0) -> None:
    sales = await get_sales(uid)
    if not sales:
        return await say(chat, "📊 No saved sales yet. Create a receipt to start your history.")
    page = max(0, min(page, (len(sales) - 1) // 10))
    lines = [f"📊 <b>Receipt history · page {page + 1}</b>"]
    rows = []
    for sale in sales[page * 10:(page + 1) * 10]:
        number = int(sale["number"])
        lines.append(f"#{number} · {html.escape(str(sale.get('customer', 'Customer')))} · "
                     f"<b>{html.escape(money(sale.get('total', 0), sale.get('currency')))}</b>")
        rows.append([btn(f"View order #{number}", f"order:{number}")])
    navigation = []
    if page > 0:
        navigation.append(btn("◀ Previous", f"historypage:{page - 1}"))
    if (page + 1) * 10 < len(sales):
        navigation.append(btn("Next ▶", f"historypage:{page + 1}"))
    if navigation:
        rows.append(navigation)
    lines.append("\nOpen an order to mark its status. Only your latest 100 are kept.")
    await say(chat, "\n".join(lines), rows)


async def orders(chat: int, uid: int, page: int = 0) -> None:
    sales = await get_sales(uid)
    if not sales:
        return await say(chat, "📦 No orders yet. Create a receipt to add your first order.")
    statuses = await redis("HMGET", f"r:status:{uid}", *(str(sale["number"]) for sale in sales))
    outstanding = [(sale, status) for sale, status in zip(sales, statuses or []) if status == "unpaid"]
    unmarked = sum(status not in ("paid", "unpaid") for status in statuses or [])
    page = max(0, min(page, (len(outstanding) - 1) // 8)) if outstanding else 0
    lines = ["📦 <b>Your orders</b>", f"Unpaid: <b>{len(outstanding)}</b> · Not marked: <b>{unmarked}</b>"]
    rows = []
    for sale, _ in outstanding[page * 8:(page + 1) * 8]:
        number = int(sale["number"])
        lines.append(f"#{number} · {html.escape(str(sale.get('customer', 'Customer')))} · "
                     f"{html.escape(money(sale.get('total', 0), sale.get('currency')))}")
        rows.append([btn(f"Open unpaid order #{number}", f"order:{number}")])
    navigation = []
    if page > 0:
        navigation.append(btn("◀ Previous", f"orderpage:{page - 1}"))
    if (page + 1) * 8 < len(outstanding):
        navigation.append(btn("Next ▶", f"orderpage:{page + 1}"))
    if navigation:
        rows.append(navigation)
    lines.append("\nSee Sales History to open other orders. Only the latest 100 receipts are kept. "
                 "Statuses are set by you; payments are not verified by the bot.")
    await say(chat, "\n".join(lines), rows or None)


async def show_order(chat: int, uid: int, number: int) -> None:
    sale = await find_sale(uid, number)
    if not sale:
        return await say(chat, "This order was not found in your latest 100 receipts.")
    status = await redis("HGET", f"r:status:{uid}", number)
    status_text = {"paid": "Paid (you marked it)", "unpaid": "Unpaid (you marked it)"}.get(status, "Not marked")
    lines = [f"📦 <b>Order #{number}</b>", f"Customer: {html.escape(str(sale.get('customer', 'Customer')))}"]
    for item in sale.get("items", []):
        try:
            name, quantity, unit = item
            lines.append(f"• {html.escape(str(name))} × {int(quantity)} · "
                         f"{html.escape(money(int(quantity) * decimal_amount(unit), sale.get('currency')))}")
        except (ValueError, InvalidOperation, TypeError):
            continue
    lines.extend([f"\nTotal: <b>{html.escape(money(sale.get('total', 0), sale.get('currency')))}</b>",
                  f"Status: <b>{status_text}</b>", "This status is not a bank payment confirmation."])
    rows = [[btn("Mark unpaid", f"status:unpaid:{number}"), btn("Mark paid", f"status:paid:{number}")]]
    if status == "unpaid":
        rows.append([btn("💬 Prepare reminder", f"remind:{number}")])
    await say(chat, "\n".join(lines), rows)


async def mark_order(chat: int, uid: int, number: int, status: str) -> None:
    if status not in ("paid", "unpaid") or not await find_sale(uid, number):
        return await say(chat, "This order was not found in your latest 100 receipts.")
    await redis("HSET", f"r:status:{uid}", number, status)
    await show_order(chat, uid, number)


async def prepare_reminder(chat: int, uid: int, number: int) -> None:
    sale = await find_sale(uid, number)
    if not sale or await redis("HGET", f"r:status:{uid}", number) != "unpaid":
        return await say(chat, "Mark an order as unpaid before preparing a reminder.")
    name = html.escape(str(sale.get("customer", "Customer")))
    total = html.escape(money(sale.get("total", 0), sale.get("currency")))
    business = html.escape(str((await get_business(uid)).get("name", "My Business")))
    await say(chat, f"💬 <b>Reminder ready to copy and send</b>\n\n"
                    f"Hello {name}, this is a reminder about order #{number} from {business}. "
                    f"The order total is {total}. Please contact us when you have made payment. Thank you!\n\n"
                    "Send this message to your customer yourself.")


async def sales_summary(chat: int, uid: int) -> None:
    records = await redis("LRANGE", f"r:sales:{uid}", 0, 99) or []
    today = datetime.now(timezone.utc).astimezone().date()
    today_total = Decimal("0")
    all_total = Decimal("0")
    today_count = 0
    for raw in records:
        try:
            sale = json.loads(raw)
            amount = decimal_amount(sale.get("total", 0))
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


async def logo_menu(chat: int, uid: int) -> None:
    if not await is_pro(uid):
        await say(chat, "🖼 Custom logos are part of Premium. Choose Premium to see the price.")
        return
    await say(chat, "🖼 <b>Your logo</b>\nUpload a photo under 5 MB. It will appear on your premium receipts.",
              [[btn("Upload logo", "logo"), btn("Remove logo", "logo:remove")]])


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
        if state == "logo" and await is_pro(user_id):
            photo = message["photo"][-1]
            if photo.get("file_size", 0) > 5_000_000:
                return await say(chat, "Please send a photo under 5 MB, or /cancel.")
            try:
                raw = await download_telegram_file(photo["file_id"])
                with Image.open(io.BytesIO(raw)) as image:
                    if image.width * image.height > 16_000_000:
                        raise ValueError("Logo dimensions are too large")
                    image.verify()
            except (ValueError, OSError):
                return await say(chat, "I couldn't read that image. Send a photo under 5 MB, or /cancel.")
            await redis("SET", f"r:logo:{user_id}", photo["file_id"])
            await redis("DEL", state_key)
            await say(chat, "✅ Logo saved. It will appear on your premium receipts.")
        elif await is_pro(user_id) and state == "custom":
            await tg("forwardMessage", {"chat_id": ADMIN, "from_chat_id": chat, "message_id": message["message_id"]})
            await say(ADMIN, f"🖌 Design request from <code>{user_id}</code>")
            await redis("DEL", state_key)
            await say(chat, "✅ Your design request has been sent.")
        else:
            await welcome(chat, language)
        return

    if text == "🎨 Designs" or text == "/designs":
        await designs(chat, user_id, 0)
    elif text == "🖼 My Logo" or text == "/logo":
        await logo_menu(chat, user_id)
    elif text == "📦 Orders" or text == "/orders":
        await orders(chat, user_id)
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
        await say(chat, f"<b>How to create a receipt</b>\nSend the customer's name, then each item on a new line.\n\n{EXAMPLE}\n\nChoose 🎨 Designs to preview 24 styles. Open 📦 Orders to mark payment status and prepare reminders.\n\nCommands: /new /business /designs /logo /orders /history /summary /premium /terms")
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

    if message.get("chat", {}).get("type") != "private" or chat != user_id:
        return
    if data.startswith("historypage:"):
        value = data.partition(":")[2]
        if value.isdigit():
            await sales_history(chat, user_id, int(value))
    elif data.startswith("orderpage:"):
        value = data.partition(":")[2]
        if value.isdigit():
            await orders(chat, user_id, int(value))
    elif data.startswith("order:"):
        value = data.partition(":")[2]
        if value.isdigit():
            await show_order(chat, user_id, int(value))
    elif data.startswith("status:"):
        parts = data.split(":")
        if len(parts) == 3 and parts[2].isdigit():
            await mark_order(chat, user_id, int(parts[2]), parts[1])
    elif data.startswith("remind:"):
        value = data.partition(":")[2]
        if value.isdigit():
            await prepare_reminder(chat, user_id, int(value))
    elif data == "logo" and await is_pro(user_id):
        await redis("SET", f"r:state:{user_id}", "logo", "EX", 600)
        await say(chat, "🖼 Send your logo as a photo under 5 MB, or /cancel.")
    elif data == "logo:remove" and await is_pro(user_id):
        await redis("DEL", f"r:logo:{user_id}")
        await say(chat, "✅ Logo removed from future receipts.")
    elif data.startswith("page:"):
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
