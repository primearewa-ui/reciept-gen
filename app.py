import io, os, time, html, random, asyncio, logging
import httpx
from fastapi import FastAPI, Request, HTTPException
from PIL import Image, ImageDraw, ImageFont, ImageOps

TOKEN, SECRET = os.environ["BOT_TOKEN"], os.environ["WEBHOOK_SECRET"]
ADMIN = int(os.getenv("ADMIN_ID", "0"))
R_URL = os.getenv("KV_REST_API_URL") or os.environ["UPSTASH_REDIS_REST_URL"]
R_TOKEN = os.getenv("KV_REST_API_TOKEN") or os.environ["UPSTASH_REDIS_REST_TOKEN"]
PRICE, FREE_DAILY = 100, 3
FX = {"party": "5046509860389126442", "fire": "5104841245755180586", "love": "5159385139981059251"}
app, http = FastAPI(), httpx.AsyncClient(timeout=30)

# name, welcome, new, business, premium, language, help, saved, limit
L = {
 "en": ("English", "Create clean receipts in seconds.", "🧾 New Receipt", "🏪 My Business", "⭐ Premium", "🌍 Language", "❓ Help", "✅ Saved.", "Today's free receipts are used."),
 "ha": ("Hausa", "Yi rasit mai kyau cikin sauƙi.", "🧾 Sabon Rasit", "🏪 Kasuwancina", "⭐ Premium", "🌍 Harshe", "❓ Taimako", "✅ An adana.", "Rasit na kyauta na yau sun ƙare."),
 "fr": ("Français", "Créez des reçus en quelques secondes.", "🧾 Nouveau reçu", "🏪 Mon commerce", "⭐ Premium", "🌍 Langue", "❓ Aide", "✅ Enregistré.", "Reçus gratuits du jour épuisés."),
 "ar": ("العربية", "أنشئ إيصالات أنيقة في ثوانٍ.", "🧾 إيصال جديد", "🏪 متجري", "⭐ بريميوم", "🌍 اللغة", "❓ مساعدة", "✅ تم الحفظ.", "انتهت إيصالات اليوم المجانية."),
 "pt": ("Português", "Crie recibos em segundos.", "🧾 Novo recibo", "🏪 Meu negócio", "⭐ Premium", "🌍 Idioma", "❓ Ajuda", "✅ Salvo.", "Os recibos grátis de hoje acabaram."),
 "sw": ("Kiswahili", "Tengeneza risiti kwa sekunde.", "🧾 Risiti mpya", "🏪 Biashara yangu", "⭐ Premium", "🌍 Lugha", "❓ Msaada", "✅ Imehifadhiwa.", "Risiti za bure za leo zimeisha."),
}
EXAMPLE = "<code>Amina\nShoes 2 15000\nBag 1 8000</code>"

async def redis(*cmd):
    r = await http.post(R_URL, json=[str(c) for c in cmd], headers={"Authorization": f"Bearer {R_TOKEN}"})
    r.raise_for_status()
    return r.json()["result"]

async def tg(method, data, files=None):
    kw = {"data": data, "files": files} if files else {"json": data}
    r = (await http.post(f"https://api.telegram.org/bot{TOKEN}/{method}", **kw)).json()
    if not r.get("ok"):
        logging.warning("%s: %s", method, r.get("description"))
    return r

async def say(chat, text, inline=None, keys=None, fx="love"):
    d = {"chat_id": chat, "text": text, "parse_mode": "HTML", "message_effect_id": FX[fx]}
    if inline:
        d["reply_markup"] = {"inline_keyboard": inline}
    if keys:
        d["reply_markup"] = {"keyboard": keys, "resize_keyboard": True, "is_persistent": False}
    if not (await tg("sendMessage", d))["ok"]:
        del d["message_effect_id"]
        await tg("sendMessage", d)

def btn(text, data):
    return {"text": text, "callback_data": data}

async def welcome(chat, t):
    await say(chat, f"💎 <b>{t[1]}</b>", keys=[[t[2], t[3]], ["🎨 Designs", "👤 Profile"], [t[4], t[5]], [t[6]]], fx="party")

COLORS = [("Violet", (91, 33, 182)), ("Ocean", (3, 105, 161)), ("Emerald", (4, 120, 87)), ("Ruby", (159, 18, 57)),
          ("Sunset", (194, 65, 12)), ("Slate", (51, 65, 85)), ("Gold", (146, 104, 14)), ("Rose", (190, 24, 93))]
LAYOUTS = ["Classic", "Minimal", "Night"]
FREE_STYLES = 6

def style_name(n):
    return f"{COLORS[n % 8][0]} {LAYOUTS[n // 8]}"

def draw_receipt(business, customer, items, number, pro, style=0, banner=None):
    W, H = 800, 560 + 70 * len(items)
    layout, brand = style // 8, COLORS[style % 8][1]
    paper, ink = ((17, 24, 39), (243, 244, 246)) if layout == 2 else ((255, 255, 255), (31, 41, 55))
    img = Image.new("RGB", (W, H), paper)
    d = ImageDraw.Draw(img)
    def text(x, y, s, size=30, fill=None, anchor="la"):
        d.text((x, y), s, font=ImageFont.load_default(size), fill=fill or ink, anchor=anchor)
    head = "white"
    if banner:
        img.paste(ImageOps.fit(banner.convert("RGB"), (800, 170)), (0, 0))
        d.rectangle((0, 170, W, 182), fill=brand)
    elif layout == 1:
        d.rectangle((0, 0, W, 18), fill=brand)
        head = brand
    else:
        d.rectangle((0, 0, W, 170), fill=brand)
    if not banner:
        text(50, 45, business[:30], 50, head)
        text(50, 115, "OFFICIAL SELLER COPY", 24, head)
    stamp = time.strftime("%d %b %Y", time.gmtime(time.time() + 3600))
    text(50, 200, f"RECEIPT #{number}  ·  {stamp}", 24)
    text(50, 235, f"Customer: {customer[:35]}", 30)
    y, total = 300, 0
    for name, qty, price in items:
        total += qty * price
        text(50, y, f"{name[:24]}  x{qty}")
        text(750, y, f"{qty * price:,.2f}", anchor="ra")
        y += 70
    d.line((50, y, 750, y), fill=brand, width=4)
    text(50, y + 30, "TOTAL", 44)
    text(750, y + 30, f"{total:,.2f}", 44, ink if layout == 2 else brand, "ra")
    text(400, y + 140, "Issued by the seller. Not a bank payment confirmation.", 22, (107, 114, 128), "ma")
    if not pro:
        text(400, y + 200, "Made with our Telegram receipt bot", 24, brand, "ma")
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()

def parse(text):
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    items = []
    for line in lines[1:]:
        p = line.replace(",", "").rsplit(maxsplit=2)
        qty = 1
        if len(p) == 3 and p[1].isdigit():
            name, qty, price = p[0], int(p[1]), float(p[2])
        else:
            name, price = line.replace(",", "").rsplit(maxsplit=1)
            price = float(price)
        if not (0 < qty <= 100000 and 0 <= price < 1e10):
            raise ValueError
        items.append((name, qty, price))
    if not 0 < len(items) <= 15:
        raise ValueError
    return lines[0], items

async def download(file_id):
    info = (await tg("getFile", {"file_id": file_id}))["result"]
    return (await http.get(f"https://api.telegram.org/file/bot{TOKEN}/{info['file_path']}")).content

async def get_style(uid):
    style = await redis("GET", f"r:style:{uid}")
    if style is None:
        style = random.randrange(FREE_STYLES)
        await redis("SET", f"r:style:{uid}", style)
    return int(style)

async def is_pro(uid):
    return uid == ADMIN or await redis("EXISTS", f"r:pro:{uid}")

async def designs(chat, uid, page):
    start, pro = page * 8, await is_pro(uid)
    rows = [[btn(("" if n < FREE_STYLES or pro else "🔒 ") + style_name(n), f"pick:{n}") for n in (i, i + 1)]
            for i in range(start, start + 8, 2)]
    rows.append([btn(("• " if p == page else "") + LAYOUTS[p], f"page:{p}") for p in range(3)])
    if pro:
        rows.append([btn("🖌 My personal design", "custom")])
    await say(chat, f"🎨 <b>24 designs</b>\nYours: {style_name(await get_style(uid))}", rows, fx="fire")

async def pick(chat, uid, n):
    if n >= FREE_STYLES and not await is_pro(uid):
        return await buy(chat)
    await redis("SET", f"r:style:{uid}", n)
    png = draw_receipt("Your Business", "Customer", [("Sample item", 2, 1500)], 1, await is_pro(uid), n)
    await tg("sendPhoto", {"chat_id": chat, "caption": f"✅ {style_name(n)} selected", "message_effect_id": FX["love"]},
             {"photo": ("preview.png", png, "image/png")})

async def make(chat, uid, text, t):
    try:
        customer, items = parse(text)
    except ValueError:
        return await say(chat, f"🧾\n{EXAMPLE}")
    pro = uid == ADMIN or await redis("EXISTS", f"r:pro:{uid}")
    day = f"r:day:{uid}:{int(time.time() + 3600) // 86400}"
    used = await redis("INCR", day)
    await redis("EXPIRE", day, 172800)
    if not pro and used > FREE_DAILY:
        await say(chat, t[8])
        return await buy(chat)
    business = await redis("GET", f"r:biz:{uid}") or "My Business"
    number = await redis("INCR", f"r:num:{uid}")
    style = await get_style(uid)
    if not pro:
        style %= FREE_STYLES
    banner, design = None, await redis("GET", f"r:design:{uid}")
    if pro and design:
        banner = Image.open(io.BytesIO(await download(design)))
    png = draw_receipt(business, customer, items, number, pro, style, banner)
    await tg("sendPhoto", {"chat_id": chat, "message_effect_id": FX["party"]}, {"photo": ("receipt.png", png, "image/png")})
    await redis("INCR", "r:made")

async def buy(chat):
    r = await tg("createInvoiceLink", {"title": "Premium", "payload": "pro", "currency": "XTR",
        "description": "Unlimited receipts, 24 designs and a personal header",
        "subscription_period": 2592000, "prices": [{"label": "Premium", "amount": PRICE}]})
    await say(chat, "⭐ <b>PREMIUM</b>\n✅ Unlimited receipts\n✅ No bot mark\n✅ All 24 designs\n✅ Personal header designed for you\nRenews every 30 days until cancelled.",
              [[{"text": f"Pay {PRICE} Stars / month", "url": r["result"]}]], fx="fire")

async def broadcast(msg_id, cursor):
    cursor, ids = await redis("SSCAN", "r:users", cursor, "COUNT", 100)
    for u in ids:
        await tg("copyMessage", {"chat_id": u, "from_chat_id": ADMIN, "message_id": msg_id})
        await asyncio.sleep(0.05)
    done = str(cursor) == "0"
    await say(ADMIN, "✅ Broadcast finished." if done else "Batch sent.",
              None if done else [[btn("▶️ Next batch", f"bc:{msg_id}:{cursor}")]])

async def admin(m, parts):
    cmd = parts[0]
    if cmd == "/admin":
        await say(ADMIN, f"🛠 <b>ADMIN</b>\n👥 Users: {await redis('SCARD', 'r:users')}\n🧾 Receipts: {await redis('GET', 'r:made') or 0}\n"
                         "/give ID DAYS\n/remove ID\n/undesign ID\nPhoto with caption: /design ID",
                  [[btn("👥 Users", "a:users"), btn("📢 Broadcast", "a:bc")]], fx="fire")
    elif cmd == "/design" and len(parts) == 2 and parts[1].isdigit() and m.get("photo"):
        await redis("SET", f"r:design:{parts[1]}", m["photo"][-1]["file_id"])
        await say(ADMIN, "✅ Design saved.")
        await say(int(parts[1]), "🖌 Your personal design is ready. Make a receipt to see it!", fx="party")
    elif cmd == "/undesign" and len(parts) == 2:
        await redis("DEL", f"r:design:{parts[1]}")
        await say(ADMIN, "✅ Design removed.")
    elif cmd == "/users":
        ids = await redis("ZREVRANGE", "r:seen", 0, 29)
        names = await redis("HMGET", "r:names", *ids) if ids else []
        await say(ADMIN, "\n".join(f"{html.escape(n or '?')} · <code>{u}</code>" for u, n in zip(ids, names)) or "No users.")
    elif cmd == "/give" and len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit() and int(parts[2]):
        await redis("SET", f"r:pro:{parts[1]}", 1, "EX", int(parts[2]) * 86400)
        await say(ADMIN, "✅ Premium given.")
    elif cmd == "/remove" and len(parts) == 2:
        await redis("DEL", f"r:pro:{parts[1]}")
        await say(ADMIN, "✅ Removed. This does not cancel a paid subscription.")
    elif cmd == "/broadcast" and m.get("reply_to_message"):
        await say(ADMIN, "Send to all users?", [[btn("✅ Send", f"bc:{m['reply_to_message']['message_id']}:0")]])
    else:
        return False
    return True

async def on_message(m):
    chat, uid = m["chat"]["id"], m["from"]["id"]
    text = (m.get("text") or m.get("caption") or "").strip()
    await redis("SADD", "r:users", uid)
    await redis("ZADD", "r:seen", int(time.time()), uid)
    u = m["from"]
    await redis("HSET", "r:names", uid, "@" + u["username"] if u.get("username") else u.get("first_name", "?"))
    t = L[await redis("GET", f"r:lang:{uid}") or "en"]
    parts = text.split()
    if uid == ADMIN and parts and await admin(m, parts):
        return
    state = f"r:state:{uid}"
    if m.get("photo"):
        if await is_pro(uid) and await redis("GET", state) == "custom":
            await tg("forwardMessage", {"chat_id": ADMIN, "from_chat_id": chat, "message_id": m["message_id"]})
            await say(ADMIN, f"🖌 Design request from <code>{uid}</code>")
            await redis("DEL", state)
            return await say(chat, "✅ Sent. We'll prepare your design.")
        return await welcome(chat, t)
    if text == "🎨 Designs":
        await designs(chat, uid, 0)
    elif text == "👤 Profile":
        plan = "⭐ Premium" if await is_pro(uid) else "🆓 Free"
        await say(chat, f"👤 {plan}\n🧾 {await redis('GET', f'r:num:{uid}') or 0}\n🎨 {style_name(await get_style(uid))}")
    elif text == t[2]:
        await redis("DEL", state)
        await say(chat, f"🧾\n{EXAMPLE}")
    elif text == t[3]:
        await redis("SET", state, "biz", "EX", 600)
        await say(chat, "🏪 ✍️ ?")
    elif text in (t[4], "/premium"):
        await buy(chat)
    elif text in (t[5], "/language"):
        await say(chat, "🌍", [[btn(v[0], f"lang:{k}")] for k, v in L.items()])
    elif text in (t[6], "/help"):
        await say(chat, f"{t[2]}:\n{EXAMPLE}\n\n/paysupport · /terms")
    elif text == "/paysupport":
        await say(chat, f"Payment help: {os.getenv('SUPPORT_CONTACT', 'the bot owner')}")
    elif text == "/terms":
        await say(chat, "Only issue receipts for your own real sales. We store your ID, name, business name and usage counts.")
    elif not text or text.startswith("/"):
        await welcome(chat, t)
    elif await redis("GET", state) == "biz":
        await redis("SET", f"r:biz:{uid}", text[:30])
        await redis("DEL", state)
        await say(chat, t[7])
    else:
        await make(chat, uid, text, t)

@app.post("/webhook")
async def webhook(req: Request):
    if req.headers.get("x-telegram-bot-api-secret-token") != SECRET:
        raise HTTPException(403)
    u = await req.json()
    if q := u.get("pre_checkout_query"):
        await tg("answerPreCheckoutQuery", {"pre_checkout_query_id": q["id"], "ok": True})
        return {}
    m = u.get("message")
    if m and (p := m.get("successful_payment")):
        await redis("SET", f"r:pro:{m['from']['id']}", 1, "EXAT", p["subscription_expiration_date"])
        await say(m["chat"]["id"], "✅ ⭐ Premium", fx="party")
        if ADMIN:
            await say(ADMIN, f"💰 New Premium payment from <code>{m['from']['id']}</code>", fx="party")
        return {}
    if not await redis("SET", f"r:upd:{u['update_id']}", 1, "NX", "EX", 86400):
        return {}
    try:
        if c := u.get("callback_query"):
            await tg("answerCallbackQuery", {"callback_query_id": c["id"]})
            uid, data = c["from"]["id"], c["data"]
            chat = c["message"]["chat"]["id"]
            if data.startswith("page:"):
                await designs(chat, uid, int(data[5:]) % 3)
            elif data.startswith("pick:"):
                await pick(chat, uid, int(data[5:]) % 24)
            elif data == "custom" and await is_pro(uid):
                await redis("SET", f"r:state:{uid}", "custom", "EX", 600)
                await say(chat, "🖌 Send your logo or a wide picture of your brand as a photo.")
            elif data == "a:users" and uid == ADMIN:
                await admin({}, ["/users"])
            elif data == "a:bc" and uid == ADMIN:
                await say(chat, "📢 Send your message here, reply to it with /broadcast, then confirm.")
            elif data.startswith("lang:") and data[5:] in L:
                await redis("SET", f"r:lang:{uid}", data[5:])
                await welcome(c["message"]["chat"]["id"], L[data[5:]])
            elif data.startswith("bc:") and uid == ADMIN:
                _, msg_id, cursor = data.split(":")
                await broadcast(int(msg_id), cursor)
        elif m and m["chat"]["type"] == "private":
            await on_message(m)
    except Exception:
        logging.exception("update failed")
    return {}
