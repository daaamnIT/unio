import asyncio
import html
import importlib.util
import json
import logging
import os
import sys
import uuid

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

from yookassa import Configuration, Payment as YooKassaPayment

from database import (
    add_like, add_likes, create_payment_record, get_next_profile,
    get_payment_record, get_user, init_db, mark_payment_succeeded,
    mark_seen, reset_feed, save_user,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ── Load credentials via importlib to avoid name conflicts ─────────────────────
def _load_module(name: str, filepath: str):
    spec = importlib.util.spec_from_file_location(name, filepath)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    TOKEN = _load_module("bot_token_mod", os.path.join(_parent, "bot_token.py")).token
except Exception:
    TOKEN = os.environ.get("BOT_TOKEN", "")

try:
    _yk = _load_module("yk_creds_mod", os.path.join(_parent, "yookassa.py"))
    Configuration.account_id = _yk.id
    Configuration.secret_key = _yk.token
    logger.info("YooKassa configured (shop %s)", Configuration.account_id)
except Exception:
    logger.warning("YooKassa credentials not loaded")

BOT_USERNAME = ""  # Set during startup


# ── Conversation states ───────────────────────────────────────────────────────
(
    CHOOSE_TYPE,
    C_SPEC, C_NAME, C_PHOTO, C_ABOUT, C_REQUEST, C_COLLAB_TARGET, C_TAGS,
    B_SPHERE, B_COMPANY_NAME, B_LOGO, B_ABOUT, B_REQUEST, B_COLLAB_TARGET, B_COLLAB_FORMAT,
) = range(15)

# ── Static data ───────────────────────────────────────────────────────────────
CREATOR_SPECS = [
    ("spec_photo",  "📷 Фотограф"),
    ("spec_design", "🎨 Дизайнер"),
    ("spec_video",  "🎬 Видеограф"),
    ("spec_smm",    "📱 SMM"),
    ("spec_illust", "✏️ Иллюстратор"),
    ("spec_other",  "💡 Другое"),
]

BUSINESS_SPHERES = [
    ("sph_fashion", "👗 Мода и одежда"),
    ("sph_beauty",  "💄 Красота и уход"),
    ("sph_food",    "🍕 Еда и рестораны"),
    ("sph_events",  "🎪 Мероприятия"),
    ("sph_tech",    "💻 Технологии"),
    ("sph_other",   "🔷 Другое"),
]

CREATOR_TAGS = [
    "#мода", "#портрет", "#lifestyle", "#бьюти",
    "#контент", "#fashion", "#фуд", "#архитектура", "#стрит",
]

COLLAB_FORMATS = [
    ("fmt_barter",  "🔄 Бартер"),
    ("fmt_paid",    "💰 Оплата"),
    ("fmt_promo",   "📢 Взаимный пиар"),
    ("fmt_discuss", "💬 Обсуждаем"),
]

COLLAB_TARGET_LABELS = {
    "collab_creator":  ("creator",  "С креатором 🎨"),
    "collab_business": ("business", "С бизнесом 🏢"),
    "collab_both":     ("both",     "Оба варианта 🌟"),
}

BUY_PACKAGES = [
    ("buy|10|390",   "10 лайков — 390 ₽"),
    ("buy|30|990",   "30 лайков — 990 ₽  ⭐ хит"),
    ("buy|100|2490", "100 лайков — 2 490 ₽"),
]


# ── Keyboard builders ─────────────────────────────────────────────────────────
def _kb(items: list[tuple[str, str]], cols: int = 2) -> InlineKeyboardMarkup:
    keyboard, row = [], []
    for i, (cb, lbl) in enumerate(items):
        row.append(InlineKeyboardButton(lbl, callback_data=cb))
        if (i + 1) % cols == 0:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    return InlineKeyboardMarkup(keyboard)


def _tags_kb(selected: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for tag in CREATOR_TAGS:
        label = f"✓ {tag}" if tag in selected else tag
        rows.append([InlineKeyboardButton(label, callback_data=f"tag|{tag}")])
    rows.append([InlineKeyboardButton(f"✅ Готово  ({len(selected)} выбрано)", callback_data="tags_done")])
    return InlineKeyboardMarkup(rows)


def _formats_kb(selected: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for _, flabel in COLLAB_FORMATS:
        label = f"✓ {flabel}" if flabel in selected else flabel
        rows.append([InlineKeyboardButton(label, callback_data=f"fmt|{flabel}")])
    rows.append([InlineKeyboardButton(f"✅ Готово  ({len(selected)} выбрано)", callback_data="fmt_done")])
    return InlineKeyboardMarkup(rows)


def _buy_kb() -> InlineKeyboardMarkup:
    return _kb(BUY_PACKAGES, cols=1)


def _collab_target_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎨 С креатором", callback_data="collab_creator")],
        [InlineKeyboardButton("🏢 С бизнесом",  callback_data="collab_business")],
        [InlineKeyboardButton("🌟 Оба варианта", callback_data="collab_both")],
    ])


def _kv_label(items: list[tuple[str, str]], key: str) -> str:
    return next((lbl for k, lbl in items if k == key), key)


# ── Card formatter ────────────────────────────────────────────────────────────
def format_card(profile: dict, likes_left: int) -> str:
    utype = profile["user_type"]
    emoji = "🎨" if utype == "creator" else "🏢"
    role = profile.get("specialization") or profile.get("sphere") or ""

    try:
        tags = json.loads(profile.get("tags") or "[]")
    except Exception:
        tags = []
    try:
        formats = json.loads(profile.get("collab_formats") or "[]")
    except Exception:
        formats = []

    parts = [f"{emoji} *{profile['display_name']}*"]
    if role:
        parts.append(f"_{role}_")
    parts += ["", f"📝 {profile.get('about', '')}", "", f"💬 _{profile.get('request', '')}_"]

    if utype == "creator" and tags:
        parts += ["", "  ".join(tags[:5])]
    if formats:
        parts.append(f"💼 _{' · '.join(formats)}_")

    parts += ["", f"❤️ _Лайков осталось: {likes_left}_"]
    return "\n".join(parts)


# ── Feed helpers ──────────────────────────────────────────────────────────────
async def _show_card(message, user: dict):
    uid = user["telegram_id"]
    profile = await get_next_profile(uid, user["user_type"], user.get("collab_target", "both"))

    if not profile:
        await message.reply_text(
            "😔 Новых анкет пока нет.\n"
            "Возвращайся позже — каждый день появляются новые участники!"
        )
        return

    likes_left = user.get("likes_remaining", 0)
    card = format_card(profile, likes_left)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✕ Пропустить", callback_data=f"skip|{profile['telegram_id']}"),
        InlineKeyboardButton("❤️ Лайк!",     callback_data=f"like|{profile['telegram_id']}"),
    ]])

    if profile.get("photo_file_id"):
        await message.reply_photo(
            photo=profile["photo_file_id"],
            caption=card,
            parse_mode="Markdown",
            reply_markup=kb,
        )
    else:
        await message.reply_text(card, parse_mode="Markdown", reply_markup=kb)


async def _notify_match(context, user: dict, matched: dict):
    if not user or not matched:
        return
    emoji = "🎨" if matched["user_type"] == "creator" else "🏢"
    display = html.escape(matched["display_name"] or "")
    uname = (
        f"@{html.escape(matched['username'])}"
        if matched.get("username")
        else "<i>(нет username — напишите через поиск)</i>"
    )
    text = (
        f"🎉 <b>Это мэтч!</b>\n\n"
        f"{emoji} <b>{display}</b> тоже поставил(а) тебе лайк!\n\n"
        f"Telegram: {uname}\n\n"
        f"Напиши первым и запускайте коллаборацию! 🚀"
    )
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("💫 Продолжить в ленте", callback_data="go_feed")]])
    try:
        await context.bot.send_message(
            chat_id=user["telegram_id"],
            text=text,
            parse_mode="HTML",
            reply_markup=kb,
        )
    except Exception as e:
        logger.warning("Could not notify %s: %s", user["telegram_id"], e)


# ── /start ────────────────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    existing = await get_user(update.effective_user.id)
    if existing:
        await update.message.reply_text(
            f"С возвращением, *{existing['display_name']}*! 👋\n\n"
            "/feed — смотреть анкеты\n"
            "/profile — мой профиль\n"
            "/buy — купить лайки",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    await update.message.reply_text(
        "👋 Привет! Я *Unio* — помогаю находить партнёров для коллабораций.\n\n"
        "Здесь встречаются *креаторы* и *бизнес* для совместных творческих проектов.\n\n"
        "Ты регистрируешься как:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🎨 Креатор", callback_data="type_creator"),
            InlineKeyboardButton("🏢 Бизнес",  callback_data="type_business"),
        ]]),
    )
    return CHOOSE_TYPE


# ── Type selection ────────────────────────────────────────────────────────────
async def choose_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    if q.data == "type_creator":
        context.user_data["user_type"] = "creator"
        await q.edit_message_text("🎨 Отлично! Выбери специализацию:", reply_markup=_kb(CREATOR_SPECS))
        return C_SPEC
    else:
        context.user_data["user_type"] = "business"
        await q.edit_message_text("🏢 Отлично! В какой сфере работает ваш бизнес?", reply_markup=_kb(BUSINESS_SPHERES))
        return B_SPHERE


# ── Creator flow ──────────────────────────────────────────────────────────────
async def c_spec(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()
    context.user_data["specialization"] = _kv_label(CREATOR_SPECS, q.data)
    await q.edit_message_text(
        f"✅ Специализация: *{context.user_data['specialization']}*\n\nКак тебя зовут? (имя или ник)",
        parse_mode="Markdown",
    )
    return C_NAME


async def c_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    name = update.message.text.strip()
    if not 2 <= len(name) <= 50:
        await update.message.reply_text("Введи имя от 2 до 50 символов.")
        return C_NAME
    context.user_data["display_name"] = name
    await update.message.reply_text(
        f"Привет, *{name}*! 📸\n\nЗагрузи фото профиля — или нажми /skip.",
        parse_mode="Markdown",
    )
    return C_PHOTO


async def c_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["photo_file_id"] = (
        update.message.photo[-1].file_id if update.message.photo else None
    )
    await update.message.reply_text(
        "✍️ Расскажи о себе коротко — проекты, стиль, опыт (до 300 символов):"
    )
    return C_ABOUT


async def c_about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    about = update.message.text.strip()
    if not 10 <= len(about) <= 300:
        await update.message.reply_text("Немного подробнее (10–300 символов).")
        return C_ABOUT
    context.user_data["about"] = about
    await update.message.reply_text("💬 Кого ищешь для коллаборации? Опиши свой запрос (до 200 символов):")
    return C_REQUEST


async def c_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    req = update.message.text.strip()
    if not 5 <= len(req) <= 200:
        await update.message.reply_text("Опиши запрос (5–200 символов).")
        return C_REQUEST
    context.user_data["request"] = req
    await update.message.reply_text(
        "🤝 С кем хочешь организовать коллаборацию?",
        reply_markup=_collab_target_kb(),
    )
    return C_COLLAB_TARGET


async def c_collab_target(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()
    target, label = COLLAB_TARGET_LABELS[q.data]
    context.user_data["collab_target"] = target
    context.user_data["selected_tags"] = []
    await q.edit_message_text(
        f"✅ {label}\n\n🏷 Выбери теги, которые описывают твоё творчество (можно несколько):",
        reply_markup=_tags_kb([]),
    )
    return C_TAGS


async def c_tags(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()
    selected: list = context.user_data.setdefault("selected_tags", [])

    if q.data == "tags_done":
        return await _finish_creator(q, context)

    tag = q.data.split("|", 1)[1]
    if tag in selected:
        selected.remove(tag)
    else:
        selected.append(tag)
    await q.edit_message_reply_markup(reply_markup=_tags_kb(selected))
    return C_TAGS


async def _finish_creator(q, context: ContextTypes.DEFAULT_TYPE) -> int:
    data = dict(context.user_data)
    data["tags"] = data.pop("selected_tags", [])
    await save_user(q.from_user.id, q.from_user.username, data)
    await q.message.reply_text(
        "🎉 *Профиль создан!* Добро пожаловать в Unio!\n\n"
        "У тебя есть *5 бесплатных лайков* для старта.\n\n"
        "Нажми /feed чтобы начать смотреть анкеты.",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ── Business flow ─────────────────────────────────────────────────────────────
async def b_sphere(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()
    context.user_data["sphere"] = _kv_label(BUSINESS_SPHERES, q.data)
    await q.edit_message_text(
        f"✅ Сфера: *{context.user_data['sphere']}*\n\nКак называется компания или бренд?",
        parse_mode="Markdown",
    )
    return B_COMPANY_NAME


async def b_company_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    name = update.message.text.strip()
    if not 2 <= len(name) <= 80:
        await update.message.reply_text("Введи название от 2 до 80 символов.")
        return B_COMPANY_NAME
    context.user_data["display_name"] = name
    await update.message.reply_text(
        f"Отлично, *{name}*! 🖼\n\nЗагрузите логотип или фото бренда — или /skip.",
        parse_mode="Markdown",
    )
    return B_LOGO


async def b_logo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["photo_file_id"] = (
        update.message.photo[-1].file_id if update.message.photo else None
    )
    await update.message.reply_text(
        "✍️ Расскажите о компании — чем занимаетесь и какие проекты реализуете (до 300 символов):"
    )
    return B_ABOUT


async def b_about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    about = update.message.text.strip()
    if not 10 <= len(about) <= 300:
        await update.message.reply_text("Расскажите подробнее (10–300 символов).")
        return B_ABOUT
    context.user_data["about"] = about
    await update.message.reply_text("💬 Кого ищете для коллаборации? Опишите запрос (до 200 символов):")
    return B_REQUEST


async def b_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    req = update.message.text.strip()
    if not 5 <= len(req) <= 200:
        await update.message.reply_text("Опишите запрос (5–200 символов).")
        return B_REQUEST
    context.user_data["request"] = req
    await update.message.reply_text(
        "🤝 С кем хотите организовать коллаборацию?",
        reply_markup=_collab_target_kb(),
    )
    return B_COLLAB_TARGET


async def b_collab_target(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()
    target, label = COLLAB_TARGET_LABELS[q.data]
    context.user_data["collab_target"] = target
    context.user_data["selected_formats"] = []
    await q.edit_message_text(
        f"✅ {label}\n\n💼 Что готовы предложить партнёру? (можно несколько)",
        reply_markup=_formats_kb([]),
    )
    return B_COLLAB_FORMAT


async def b_collab_format(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()
    selected: list = context.user_data.setdefault("selected_formats", [])

    if q.data == "fmt_done":
        return await _finish_business(q, context)

    fmt = q.data.split("|", 1)[1]
    if fmt in selected:
        selected.remove(fmt)
    else:
        selected.append(fmt)
    await q.edit_message_reply_markup(reply_markup=_formats_kb(selected))
    return B_COLLAB_FORMAT


async def _finish_business(q, context: ContextTypes.DEFAULT_TYPE) -> int:
    data = dict(context.user_data)
    data["collab_formats"] = data.pop("selected_formats", [])
    await save_user(q.from_user.id, q.from_user.username, data)
    await q.message.reply_text(
        "🎉 *Профиль компании создан!* Добро пожаловать в Unio!\n\n"
        "У вас есть *5 бесплатных лайков* для старта.\n\n"
        "Нажмите /feed чтобы начать смотреть анкеты.",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ── /feed ─────────────────────────────────────────────────────────────────────
async def feed_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = await get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text("Сначала пройди регистрацию: /start")
        return
    await _show_card(update.message, user)


async def handle_swipe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    user = await get_user(uid)
    if not user:
        return

    action, target_str = q.data.split("|", 1)
    target_id = int(target_str)

    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass

    if action == "skip":
        await mark_seen(uid, target_id)
        fresh = await get_user(uid)
        await _show_card(q.message, fresh)

    elif action == "like":
        if user.get("likes_remaining", 0) <= 0:
            await q.message.reply_text(
                "💙 *Лайки закончились.* Купи ещё:",
                parse_mode="Markdown",
                reply_markup=_buy_kb(),
            )
            return

        is_match = await add_like(uid, target_id)
        await mark_seen(uid, target_id)

        if is_match:
            me = await get_user(uid)
            them = await get_user(target_id)
            await _notify_match(context, me, them)
            await _notify_match(context, them, me)
        else:
            await q.message.reply_text("❤️ Лайк отправлен!")
            fresh = await get_user(uid)
            await _show_card(q.message, fresh)


async def handle_go_feed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user = await get_user(q.from_user.id)
    if user:
        await _show_card(q.message, user)


# ── /profile ──────────────────────────────────────────────────────────────────
async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = await get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text("Сначала пройди регистрацию: /start")
        return

    emoji = "🎨" if user["user_type"] == "creator" else "🏢"
    role = user.get("specialization") or user.get("sphere") or "—"
    target_label = {"creator": "С креатором 🎨", "business": "С бизнесом 🏢", "both": "Оба варианта 🌟"}.get(
        user.get("collab_target", "both"), "—"
    )

    try:
        tags = json.loads(user.get("tags") or "[]")
    except Exception:
        tags = []
    try:
        formats = json.loads(user.get("collab_formats") or "[]")
    except Exception:
        formats = []

    parts = [
        f"{emoji} *Мой профиль*", "",
        f"*{user['display_name']}* — _{role}_", "",
        f"📝 {user.get('about', '—')}", "",
        f"💬 _{user.get('request', '—')}_", "",
        f"🤝 Ищу: {target_label}",
    ]
    if tags:
        parts.append(f"🏷 {'  '.join(tags)}")
    if formats:
        parts.append(f"💼 {' · '.join(formats)}")
    parts += ["", f"❤️ Лайков осталось: *{user.get('likes_remaining', 0)}*"]

    await update.message.reply_text("\n".join(parts), parse_mode="Markdown")


# ── /buy ──────────────────────────────────────────────────────────────────────
async def buy_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "💙 *Купить лайки*\n\nВыбери пакет:",
        parse_mode="Markdown",
        reply_markup=_buy_kb(),
    )


async def handle_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    _, amount_str, price_str = q.data.split("|")
    amount = int(amount_str)
    price = int(price_str)

    try:
        loop = asyncio.get_event_loop()
        payment = await loop.run_in_executor(None, lambda: YooKassaPayment.create(
            {
                "amount": {"value": f"{price}.00", "currency": "RUB"},
                "confirmation": {
                    "type": "redirect",
                    "return_url": f"https://t.me/{BOT_USERNAME}",
                },
                "capture": True,
                "description": f"{amount} лайков в Unio",
                "metadata": {
                    "telegram_id": str(q.from_user.id),
                    "likes_amount": str(amount),
                },
            },
            str(uuid.uuid4()),
        ))
    except Exception as e:
        logger.error("YooKassa payment creation failed: %s", e)
        await q.edit_message_text(
            "❌ Не удалось создать платёж. Попробуй позже или напиши поддержке.",
        )
        return

    await create_payment_record(payment.id, q.from_user.id, amount, price)
    pay_url = payment.confirmation.confirmation_url

    await q.edit_message_text(
        f"💳 <b>Оплата {price} ₽ — {amount} лайков</b>\n\n"
        f"Нажми кнопку ниже, чтобы перейти к оплате.\n"
        f"После оплаты вернись и нажми «✅ Я оплатил».",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Оплатить", url=pay_url)],
            [InlineKeyboardButton("✅ Я оплатил", callback_data=f"check_pay|{payment.id}|{amount}")],
        ]),
    )


async def handle_check_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("|", 2)
    payment_id = parts[1]
    likes_amount = int(parts[2])

    try:
        loop = asyncio.get_event_loop()
        payment = await loop.run_in_executor(None, lambda: YooKassaPayment.find_one(payment_id))
    except Exception as e:
        logger.error("YooKassa payment lookup failed: %s", e)
        await q.answer("Ошибка при проверке платежа. Попробуй позже.", show_alert=True)
        return

    if payment.status == "succeeded":
        newly_processed = await mark_payment_succeeded(payment_id, q.from_user.id, likes_amount)
        if newly_processed:
            user = await get_user(q.from_user.id)
            await q.edit_message_text(
                f"✅ <b>{likes_amount} лайков добавлено!</b>\n\n"
                f"У тебя теперь {user['likes_remaining']} лайков.\n\n"
                "Нажми /feed чтобы продолжить.",
                parse_mode="HTML",
            )
        else:
            await q.edit_message_text("✅ Лайки уже начислены! Нажми /feed чтобы продолжить.")

    elif payment.status == "pending":
        await q.answer("⏳ Оплата ещё не прошла. Подожди немного и попробуй снова.", show_alert=True)

    elif payment.status in ("canceled", "failed"):
        await q.edit_message_text(
            "❌ Платёж отменён или не прошёл.\n\nПопробуй снова: /buy",
        )
    else:
        await q.answer(f"Статус платежа: {payment.status}. Попробуй позже.", show_alert=True)


# ── /dev_reset_feed ───────────────────────────────────────────────────────────
async def dev_reset_feed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = await get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text("Сначала пройди регистрацию: /start")
        return
    await reset_feed(update.effective_user.id)
    await update.message.reply_text(
        "🔧 <b>[DEV] Лента сброшена</b>\n\n"
        "Удалены: все твои лайки (отправленные и полученные), все просмотренные анкеты.\n"
        "Профиль сохранён.\n\n"
        "Нажми /feed чтобы начать заново.",
        parse_mode="HTML",
    )


# ── /help & /cancel ───────────────────────────────────────────────────────────
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "*Unio* — Tinder для коллабораций 🤝\n\n"
        "Команды:\n"
        "/start — зарегистрироваться\n"
        "/feed — смотреть анкеты\n"
        "/profile — мой профиль\n"
        "/buy — купить лайки\n"
        "/help — эта справка",
        parse_mode="Markdown",
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("Регистрация отменена. Нажми /start чтобы начать заново.")
    return ConversationHandler.END


# ── App setup ─────────────────────────────────────────────────────────────────
async def on_startup(app: Application):
    global BOT_USERNAME
    await init_db()
    bot_info = await app.bot.get_me()
    BOT_USERNAME = bot_info.username
    logger.info("Database initialised. Bot: @%s", BOT_USERNAME)


def main():
    if not TOKEN:
        raise RuntimeError("Нет токена. Добавь BOT_TOKEN в переменные окружения или bot_token.py.")

    app = Application.builder().token(TOKEN).post_init(on_startup).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            CHOOSE_TYPE:      [CallbackQueryHandler(choose_type, pattern=r"^type_")],
            C_SPEC:           [CallbackQueryHandler(c_spec, pattern=r"^spec_")],
            C_NAME:           [MessageHandler(filters.TEXT & ~filters.COMMAND, c_name)],
            C_PHOTO:          [MessageHandler(filters.PHOTO, c_photo), CommandHandler("skip", c_photo)],
            C_ABOUT:          [MessageHandler(filters.TEXT & ~filters.COMMAND, c_about)],
            C_REQUEST:        [MessageHandler(filters.TEXT & ~filters.COMMAND, c_request)],
            C_COLLAB_TARGET:  [CallbackQueryHandler(c_collab_target, pattern=r"^collab_")],
            C_TAGS:           [CallbackQueryHandler(c_tags, pattern=r"^(tag\||tags_done)")],
            B_SPHERE:         [CallbackQueryHandler(b_sphere, pattern=r"^sph_")],
            B_COMPANY_NAME:   [MessageHandler(filters.TEXT & ~filters.COMMAND, b_company_name)],
            B_LOGO:           [MessageHandler(filters.PHOTO, b_logo), CommandHandler("skip", b_logo)],
            B_ABOUT:          [MessageHandler(filters.TEXT & ~filters.COMMAND, b_about)],
            B_REQUEST:        [MessageHandler(filters.TEXT & ~filters.COMMAND, b_request)],
            B_COLLAB_TARGET:  [CallbackQueryHandler(b_collab_target, pattern=r"^collab_")],
            B_COLLAB_FORMAT:  [CallbackQueryHandler(b_collab_format, pattern=r"^(fmt\||fmt_done)")],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    app.add_handler(conv)
    app.add_handler(CommandHandler("feed",           feed_command))
    app.add_handler(CommandHandler("profile",        profile_command))
    app.add_handler(CommandHandler("buy",            buy_command))
    app.add_handler(CommandHandler("help",           help_command))
    app.add_handler(CommandHandler("dev_reset_feed", dev_reset_feed))
    app.add_handler(CallbackQueryHandler(handle_swipe,         pattern=r"^(like|skip)\|"))
    app.add_handler(CallbackQueryHandler(handle_buy,           pattern=r"^buy\|"))
    app.add_handler(CallbackQueryHandler(handle_check_payment, pattern=r"^check_pay\|"))
    app.add_handler(CallbackQueryHandler(handle_go_feed,       pattern=r"^go_feed$"))

    logger.info("Unio Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
