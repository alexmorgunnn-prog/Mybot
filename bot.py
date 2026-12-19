import asyncio
import html
import logging
import os
import sqlite3
import time
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

# ---------------------------------------------------------------- config
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
DB_PATH = os.getenv("DB_PATH", "bot.db")
BOT_USERNAME = ""

# ---------------------------------------------------------------- defaults (everything is editable in /admin)
DEFAULTS = {
    "text_welcome": "👋 Привет, <b>{name}</b>!\n\nПодпишитесь на каналы ниже и получите бонус <b>+{start_bonus} ⭐</b> за вступление 👇",
    "text_menu": "🤖 <b>Главное меню</b>\n\nБаланс: <b>{balance}</b> ⭐\nВы пригласили: <b>{invited}</b> 👥\n\nПриглашайте друзей по своей ссылке и получайте по <b>{ref_reward} ⭐</b> за каждого 👇\n\n<code>{link}</code>",
    "text_profile": "👤 <b>Профиль</b>\n\nИмя: {name}\nID: <code>{id}</code>\nБаланс: <b>{balance}</b> ⭐\nПриглашено друзей: <b>{invited}</b>\n\nВаша ссылка:\n<code>{link}</code>",
    "text_daily": "🎁 Ежедневный бонус получен: <b>+{daily_bonus} ⭐</b>\nБаланс: <b>{balance}</b> ⭐\n\nВозвращайтесь за новым бонусом!",
    "text_daily_wait": "⏳ Бонус уже получен. Следующий можно забрать через <b>{left}</b>.",
    "text_big": "🌟 <b>Как получить 1000 ⭐</b>\n\nПригласите <b>{milestone_count} друзей</b>:\n{milestone_count} × {ref_reward} = {total_refs} ⭐ за приглашения\n+ {milestone_bonus} ⭐ в подарок\n\nВаш прогресс: <b>{invited}</b> из {milestone_count}\n\n<code>{link}</code>",
    "text_share": "Залетай в бота и получай бонусы 🎁",
    "start_bonus": "2",
    "ref_reward": "2",
    "daily_bonus": "2",
    "daily_hours": "24",
    "milestone_count": "400",
    "milestone_bonus": "200",
}

SECTIONS = [
    ("welcome", "👋 Приветствие после /start"),
    ("menu", "🏠 Главное меню"),
    ("profile", "👤 Профиль"),
    ("daily", "🎁 Ежедневный бонус (получен)"),
    ("daily_wait", "⏳ Ежедневный бонус (ещё рано)"),
    ("big", "🌟 Кнопка «+1000»"),
    ("share", "📨 Текст при отправке ссылки (без фото)"),
]
NUMBERS = [
    ("start_bonus", "Бонус за вступление"),
    ("ref_reward", "Награда за друга"),
    ("daily_bonus", "Ежедневный бонус"),
    ("daily_hours", "Часов между бонусами"),
    ("milestone_count", "Друзей для подарка"),
    ("milestone_bonus", "Подарок за цель"),
]
PLACEHOLDERS = "{name} {balance} {invited} {id} {link} {start_bonus} {ref_reward} {daily_bonus} {milestone_count} {milestone_bonus} {total_refs}"

# ---------------------------------------------------------------- database
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript(
    """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, name TEXT, balance INTEGER DEFAULT 0, invited INTEGER DEFAULT 0,
    ref INTEGER, verified INTEGER DEFAULT 0, last_bonus INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS channels(
    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, title TEXT, url TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""
)
db.commit()


def run(sql, args=()):
    cur = db.execute(sql, args)
    db.commit()
    return cur


def one(sql, args=()):
    return db.execute(sql, args).fetchone()


def many(sql, args=()):
    return db.execute(sql, args).fetchall()


def get_setting(key):
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else DEFAULTS.get(key, "")


def set_setting(key, value):
    run("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def del_setting(key):
    run("DELETE FROM settings WHERE key=?", (key,))


def num(key):
    try:
        return int(get_setting(key))
    except ValueError:
        return int(DEFAULTS[key])


def get_user(uid):
    return one("SELECT * FROM users WHERE id=?", (uid,))


# ---------------------------------------------------------------- helpers
def ref_link(uid):
    return f"https://t.me/{BOT_USERNAME}?start={uid}"


def render(text, u, extra=None):
    values = {
        "name": html.escape(u["name"] or "друг"),
        "balance": u["balance"],
        "invited": u["invited"],
        "id": u["id"],
        "link": ref_link(u["id"]),
        "start_bonus": num("start_bonus"),
        "ref_reward": num("ref_reward"),
        "daily_bonus": num("daily_bonus"),
        "milestone_count": num("milestone_count"),
        "milestone_bonus": num("milestone_bonus"),
        "total_refs": num("milestone_count") * num("ref_reward"),
    }
    values.update(extra or {})
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def share_url(u):
    text = render(get_setting("text_share"), u)
    return f"https://t.me/share/url?url={quote(ref_link(u['id']))}&text={quote(text)}"


async def send_section(bot, chat_id, key, u, kb, extra=None):
    text = render(get_setting("text_" + key), u, extra)
    photo = get_setting("photo_" + key)
    if photo:
        try:
            if len(text) <= 1000:
                await bot.send_photo(chat_id, photo, caption=text, reply_markup=kb)
                return
            await bot.send_photo(chat_id, photo)
        except Exception:
            log.exception("send_photo failed")
    await bot.send_message(chat_id, text, reply_markup=kb)


def kb_menu(u):
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📨 Пригласить", url=share_url(u)))
    b.row(InlineKeyboardButton(text="🎁 Ежедневный бонус", callback_data="daily"))
    b.row(InlineKeyboardButton(text="👤 Профиль", callback_data="profile"))
    b.row(InlineKeyboardButton(text="⭐ +1000", callback_data="big"))
    return b.as_markup()


def kb_back(u=None, share=False):
    b = InlineKeyboardBuilder()
    if share and u:
        b.row(InlineKeyboardButton(text="📨 Пригласить", url=share_url(u)))
    b.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="menu"))
    return b.as_markup()


def kb_subscribe():
    b = InlineKeyboardBuilder()
    for ch in many("SELECT * FROM channels ORDER BY id"):
        b.row(InlineKeyboardButton(text=f"⭐ +1 Подписка: {ch['title']}", url=ch["url"]))
    b.row(InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub"))
    return b.as_markup()


async def missing_channels(bot, uid):
    missing = []
    for ch in many("SELECT * FROM channels"):
        try:
            m = await bot.get_chat_member(ch["chat_id"], uid)
            status = str(getattr(m.status, "value", m.status))
            if status in ("left", "kicked") or (status == "restricted" and not getattr(m, "is_member", True)):
                missing.append(ch)
        except Exception:
            log.warning("Не удалось проверить канал %s (бот должен быть админом)", ch["title"])
    return missing


async def verify(bot, uid):
    """Первая успешная подписка: бонус пользователю и награда пригласившему."""
    u = get_user(uid)
    if u["verified"]:
        return
    run("UPDATE users SET verified=1, balance=balance+? WHERE id=?", (num("start_bonus"), uid))
    if u["ref"]:
        run("UPDATE users SET balance=balance+?, invited=invited+1 WHERE id=?", (num("ref_reward"), u["ref"]))
        r = get_user(u["ref"])
        note = f"👥 По вашей ссылке пришёл друг: +{num('ref_reward')} ⭐"
        if r["invited"] == num("milestone_count") and num("milestone_bonus") > 0:
            run("UPDATE users SET balance=balance+? WHERE id=?", (num("milestone_bonus"), r["id"]))
            note += f"\n🎉 Цель достигнута! Подарок: +{num('milestone_bonus')} ⭐"
        try:
            await bot.send_message(u["ref"], note)
        except Exception:
            pass


async def show_menu(bot, chat_id, uid):
    u = get_user(uid)
    await send_section(bot, chat_id, "menu", u, kb_menu(u))


async def entry(bot, uid, chat_id):
    u = get_user(uid)
    if u["verified"]:
        await show_menu(bot, chat_id, uid)
    elif not many("SELECT id FROM channels"):
        await verify(bot, uid)
        await show_menu(bot, chat_id, uid)
    else:
        await send_section(bot, chat_id, "welcome", u, kb_subscribe())


# ---------------------------------------------------------------- user router
user = Router()


@user.message(CommandStart())
async def cmd_start(m: Message, command: CommandObject):
    uid = m.from_user.id
    if not get_user(uid):
        ref = None
        if command.args and command.args.isdigit():
            r = int(command.args)
            if r != uid and get_user(r):
                ref = r
        run(
            "INSERT INTO users(id,name,ref,created) VALUES(?,?,?,?)",
            (uid, m.from_user.first_name, ref, int(time.time())),
        )
    await entry(m.bot, uid, m.chat.id)


async def go(cb: CallbackQuery, key, kb_factory, extra=None):
    u = get_user(cb.from_user.id)
    if not u or not u["verified"]:
        await cb.answer()
        await entry(cb.bot, cb.from_user.id, cb.message.chat.id)
        return
    try:
        await cb.message.delete()
    except Exception:
        pass
    await send_section(cb.bot, cb.message.chat.id, key, u, kb_factory(u), extra)
    await cb.answer()


@user.callback_query(F.data == "check_sub")
async def cb_check(cb: CallbackQuery):
    uid = cb.from_user.id
    if not get_user(uid):
        run("INSERT INTO users(id,name,created) VALUES(?,?,?)", (uid, cb.from_user.first_name, int(time.time())))
    if await missing_channels(cb.bot, uid):
        await cb.answer("❗ Вы подписались не на все каналы", show_alert=True)
        return
    await verify(cb.bot, uid)
    try:
        await cb.message.delete()
    except Exception:
        pass
    await show_menu(cb.bot, cb.message.chat.id, uid)
    await cb.answer()


@user.callback_query(F.data == "menu")
async def cb_menu(cb: CallbackQuery):
    await go(cb, "menu", kb_menu)


@user.callback_query(F.data == "profile")
async def cb_profile(cb: CallbackQuery):
    await go(cb, "profile", lambda u: kb_back(u, share=True))


@user.callback_query(F.data == "big")
async def cb_big(cb: CallbackQuery):
    await go(cb, "big", lambda u: kb_back(u, share=True))


@user.callback_query(F.data == "daily")
async def cb_daily(cb: CallbackQuery):
    u = get_user(cb.from_user.id)
    if not u or not u["verified"]:
        await cb.answer()
        await entry(cb.bot, cb.from_user.id, cb.message.chat.id)
        return
    wait = num("daily_hours") * 3600 - (int(time.time()) - u["last_bonus"])
    if wait > 0:
        left = f"{wait // 3600} ч {wait % 3600 // 60} мин"
        await go(cb, "daily_wait", lambda _u: kb_back(), {"left": left})
        return
    run(
        "UPDATE users SET balance=balance+?, last_bonus=? WHERE id=?",
        (num("daily_bonus"), int(time.time()), u["id"]),
    )
    await go(cb, "daily", lambda _u: kb_back())


# ---------------------------------------------------------------- admin router
admin = Router()
admin.message.filter(F.from_user.id.in_(ADMIN_IDS))
admin.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))


class Adm(StatesGroup):
    add_channel = State()
    edit_text = State()
    edit_photo = State()
    edit_num = State()


def kb_admin():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📢 Каналы (обязательная подписка)", callback_data="adm:ch"))
    b.row(InlineKeyboardButton(text="✏️ Тексты и фото", callback_data="adm:tx"))
    b.row(InlineKeyboardButton(text="🔢 Числа (награды)", callback_data="adm:nm"))
    b.row(InlineKeyboardButton(text="📊 Статистика", callback_data="adm:st"))
    return b.as_markup()


def kb_to_admin():
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ В админку", callback_data="adm:home")]])


async def edit(cb: CallbackQuery, text, kb):
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except Exception:
        await cb.message.answer(text, reply_markup=kb)


@admin.message(Command("admin"))
async def cmd_admin(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("⚙️ <b>Админ-панель</b>", reply_markup=kb_admin())


@admin.message(Command("cancel"))
async def cmd_cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Отменено.", reply_markup=kb_admin())


@admin.callback_query(F.data == "adm:home")
async def adm_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await edit(cb, "⚙️ <b>Админ-панель</b>", kb_admin())
    await cb.answer()


# ---- channels
def channels_view():
    b = InlineKeyboardBuilder()
    rows = many("SELECT * FROM channels ORDER BY id")
    for ch in rows:
        b.row(InlineKeyboardButton(text=f"🗑 {ch['title']}", callback_data=f"adm:chdel:{ch['id']}"))
    b.row(InlineKeyboardButton(text="➕ Добавить канал", callback_data="adm:chadd"))
    b.row(InlineKeyboardButton(text="⬅️ В админку", callback_data="adm:home"))
    text = "📢 <b>Каналы для обязательной подписки</b>\n\n"
    text += "\n".join(f"• {html.escape(c['title'])}" for c in rows) if rows else "Пока пусто: подписка не требуется."
    text += "\n\nНажмите на канал, чтобы удалить его."
    return text, b.as_markup()


@admin.callback_query(F.data == "adm:ch")
async def adm_ch(cb: CallbackQuery):
    text, kb = channels_view()
    await edit(cb, text, kb)
    await cb.answer()


@admin.callback_query(F.data.startswith("adm:chdel:"))
async def adm_chdel(cb: CallbackQuery):
    run("DELETE FROM channels WHERE id=?", (int(cb.data.split(":")[2]),))
    text, kb = channels_view()
    await edit(cb, text, kb)
    await cb.answer("Удалено")


@admin.callback_query(F.data == "adm:chadd")
async def adm_chadd(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.add_channel)
    await edit(
        cb,
        "Сначала добавьте бота <b>администратором</b> в канал.\n\n"
        "Потом отправьте <b>@username</b> канала, ссылку t.me/... или перешлите сюда любое сообщение из канала.\n"
        "Отмена: /cancel",
        kb_to_admin(),
    )
    await cb.answer()


@admin.message(Adm.add_channel)
async def adm_chadd_got(m: Message, state: FSMContext):
    ref = None
    origin = getattr(m, "forward_origin", None)
    if origin is not None and getattr(origin, "chat", None) is not None:
        ref = origin.chat.id
    elif m.text:
        t = m.text.strip()
        for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
            if t.startswith(prefix):
                t = t[len(prefix):].split("/")[0].split("?")[0]
                break
        t = t.lstrip("@")
        ref = int(t) if t.lstrip("-").isdigit() else "@" + t
    if ref is None:
        await m.answer("Не понял. Отправьте @username или перешлите сообщение из канала.")
        return
    try:
        chat = await m.bot.get_chat(ref)
        me = await m.bot.get_chat_member(chat.id, m.bot.id)
        if str(getattr(me.status, "value", me.status)) not in ("administrator", "creator"):
            await m.answer("Бот не администратор в этом канале. Сделайте его админом и отправьте ещё раз.")
            return
        url = f"https://t.me/{chat.username}" if chat.username else None
        if not url:
            link = await m.bot.create_chat_invite_link(chat.id)
            url = link.invite_link
    except Exception as e:
        await m.answer(f"Не получилось: {html.escape(str(e))}")
        return
    run("INSERT INTO channels(chat_id,title,url) VALUES(?,?,?)", (chat.id, chat.title or str(chat.id), url))
    await state.clear()
    text, kb = channels_view()
    await m.answer("✅ Канал добавлен.\n\n" + text, reply_markup=kb)


# ---- texts and photos
@admin.callback_query(F.data == "adm:tx")
async def adm_tx(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    b = InlineKeyboardBuilder()
    for key, label in SECTIONS:
        b.row(InlineKeyboardButton(text=label, callback_data=f"adm:ts:{key}"))
    b.row(InlineKeyboardButton(text="⬅️ В админку", callback_data="adm:home"))
    await edit(cb, "✏️ <b>Выберите раздел</b>", b.as_markup())
    await cb.answer()


@admin.callback_query(F.data.startswith("adm:ts:"))
async def adm_ts(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    key = cb.data.split(":")[2]
    cur = html.escape(get_setting("text_" + key))[:2500]
    has_photo = "есть" if get_setting("photo_" + key) else "нет"
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="✏️ Изменить текст", callback_data=f"adm:te:{key}"))
    if key != "share":
        b.row(InlineKeyboardButton(text="🖼 Загрузить фото", callback_data=f"adm:tp:{key}"))
        b.row(InlineKeyboardButton(text="🗑 Убрать фото", callback_data=f"adm:td:{key}"))
    b.row(InlineKeyboardButton(text="↩️ Вернуть текст по умолчанию", callback_data=f"adm:tr:{key}"))
    b.row(InlineKeyboardButton(text="⬅️ К разделам", callback_data="adm:tx"))
    await edit(
        cb,
        f"<b>Текущий текст</b> (фото: {has_photo}):\n\n<pre>{cur}</pre>\n\n"
        f"Можно использовать: <code>{PLACEHOLDERS}</code>",
        b.as_markup(),
    )
    await cb.answer()


@admin.callback_query(F.data.startswith("adm:te:"))
async def adm_te(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.edit_text)
    await state.update_data(key=cb.data.split(":")[2])
    await edit(cb, "Отправьте новый текст. Форматирование Telegram (жирный, курсив) сохранится.\nОтмена: /cancel", kb_to_admin())
    await cb.answer()


@admin.message(Adm.edit_text)
async def adm_te_got(m: Message, state: FSMContext):
    if not m.text:
        await m.answer("Нужен именно текст.")
        return
    key = (await state.get_data())["key"]
    set_setting("text_" + key, m.html_text)
    await state.clear()
    await m.answer("✅ Текст сохранён.", reply_markup=kb_admin())


@admin.callback_query(F.data.startswith("adm:tp:"))
async def adm_tp(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.edit_photo)
    await state.update_data(key=cb.data.split(":")[2])
    await edit(cb, "Отправьте фото (как картинку, не файлом).\nОтмена: /cancel", kb_to_admin())
    await cb.answer()


@admin.message(Adm.edit_photo)
async def adm_tp_got(m: Message, state: FSMContext):
    if not m.photo:
        await m.answer("Нужна фотография.")
        return
    key = (await state.get_data())["key"]
    set_setting("photo_" + key, m.photo[-1].file_id)
    await state.clear()
    await m.answer("✅ Фото сохранено.", reply_markup=kb_admin())


@admin.callback_query(F.data.startswith("adm:td:"))
async def adm_td(cb: CallbackQuery):
    del_setting("photo_" + cb.data.split(":")[2])
    await cb.answer("Фото убрано")


@admin.callback_query(F.data.startswith("adm:tr:"))
async def adm_tr(cb: CallbackQuery):
    del_setting("text_" + cb.data.split(":")[2])
    await cb.answer("Текст сброшен")


# ---- numbers
@admin.callback_query(F.data == "adm:nm")
async def adm_nm(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    b = InlineKeyboardBuilder()
    for key, label in NUMBERS:
        b.row(InlineKeyboardButton(text=f"{label}: {get_setting(key)}", callback_data=f"adm:ne:{key}"))
    b.row(InlineKeyboardButton(text="⬅️ В админку", callback_data="adm:home"))
    await edit(cb, "🔢 <b>Числа</b>\nНажмите, чтобы изменить.", b.as_markup())
    await cb.answer()


@admin.callback_query(F.data.startswith("adm:ne:"))
async def adm_ne(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.edit_num)
    await state.update_data(key=cb.data.split(":")[2])
    await edit(cb, "Отправьте новое число.\nОтмена: /cancel", kb_to_admin())
    await cb.answer()


@admin.message(Adm.edit_num)
async def adm_ne_got(m: Message, state: FSMContext):
    if not (m.text and m.text.strip().isdigit()):
        await m.answer("Нужно целое число, например 5.")
        return
    key = (await state.get_data())["key"]
    set_setting(key, m.text.strip())
    await state.clear()
    await m.answer("✅ Сохранено.", reply_markup=kb_admin())


# ---- stats
@admin.callback_query(F.data == "adm:st")
async def adm_st(cb: CallbackQuery):
    total = one("SELECT COUNT(*) c FROM users")["c"]
    ok = one("SELECT COUNT(*) c FROM users WHERE verified=1")["c"]
    refs = one("SELECT COALESCE(SUM(invited),0) c FROM users")["c"]
    await edit(
        cb,
        f"📊 <b>Статистика</b>\n\nВсего пользователей: {total}\nПодписались на каналы: {ok}\nЗасчитано приглашений: {refs}",
        kb_to_admin(),
    )
    await cb.answer()


# ---------------------------------------------------------------- main
async def main():
    global BOT_USERNAME
    if not BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN")
    if not ADMIN_IDS:
        raise SystemExit("Не задан ADMIN_IDS (ваш Telegram ID)")
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    BOT_USERNAME = (await bot.get_me()).username
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(admin)
    dp.include_router(user)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
