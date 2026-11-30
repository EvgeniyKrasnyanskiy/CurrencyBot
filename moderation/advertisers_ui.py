"""
Admin DM interface (/ads) and hourly expiration notifications for advertisers.
Built for python-telegram-bot 13.15 (synchronous Updater/Dispatcher).
"""
import html
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, ParseMode, Update
from telegram.ext import (
    CallbackContext,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    Dispatcher,
    Filters,
    MessageHandler,
)

from .storage import ModerationStorage, _parse_iso_utc, _utc_now

logger = logging.getLogger("Moderation")

# ConversationHandler states
ADD_TARGET, ADD_DAYS, ADD_NOTE = range(3)

RE_USERNAME = re.compile(r"^@?[a-zA-Z0-9_]{3,64}$")


def format_adv_label(adv: Dict[str, Any]) -> str:
    """Human-readable identifier for an advertiser."""
    username = adv.get("username")
    user_id = adv.get("user_id")
    if username and user_id is not None:
        return f"@{username} ({user_id})"
    if username:
        return f"@{username}"
    if user_id is not None:
        return f"ID:{user_id}"
    return f"#{adv.get('id', '?')}"


def format_adv_short(adv: Dict[str, Any]) -> str:
    """Short label for inline keyboard buttons."""
    username = adv.get("username")
    if username:
        return f"@{username}"
    user_id = adv.get("user_id")
    if user_id is not None:
        return f"ID:{user_id}"
    return f"#{adv.get('id', '?')}"


def format_expiry_date(expires_at: Optional[str], fmt: str = "%d.%m.%Y") -> str:
    """Format ISO expiration timestamp or return 'Бессрочно'."""
    if not expires_at:
        return "Бессрочно"
    dt = _parse_iso_utc(expires_at)
    return dt.strftime(fmt) if dt else "—"


def parse_target_input(raw: str) -> Tuple[Optional[int], Optional[str], Optional[str]]:
    """Parse admin input into (user_id, username, error_message)."""
    token = (raw or "").strip()
    if not token:
        return None, None, "Введите @username или числовой user_id."
    if token.isdigit():
        return int(token), None, None
    if RE_USERNAME.match(token):
        return None, token.lstrip("@").lower(), None
    return None, None, "Неверный формат. Отправьте @username (латиница/цифры/_) или числовой user_id."


class AdvertisersUI:
    """Manages /ads admin DM menus, add-advertiser dialog, and hourly expiration checks."""

    def __init__(self, storage: ModerationStorage, admin_ids: List[int]):
        self.storage = storage
        self.admin_ids = [int(a) for a in (admin_ids or [])]

    def _is_admin(self, update: Update) -> bool:
        user = update.effective_user
        chat = update.effective_chat
        if not user or not chat:
            return False
        return chat.type == "private" and user.id in self.admin_ids

    # --- Views ---
    def _build_list_view(self) -> Tuple[str, InlineKeyboardMarkup]:
        advs = self.storage.list_advertisers()
        now = _utc_now()
        buttons: List[List[InlineKeyboardButton]] = []

        if not advs:
            text = (
                "📢 <b>Управление рекламодателями</b>\n\n"
                "Список пока пуст. Нажмите «➕ Добавить рекламодателя», чтобы выдать доступ."
            )
        else:
            active_count = sum(1 for a in advs if a.get("status") == "active")
            text = (
                f"📢 <b>Управление рекламодателями</b>\n"
                f"Всего: <b>{len(advs)}</b> | Активных: <b>{active_count}</b>\n\n"
                f"Нажмите на запись для управления:"
            )
            for adv in advs:
                adv_id = adv["id"]
                is_active = adv.get("status") == "active"
                exp_dt = _parse_iso_utc(adv.get("expires_at"))
                is_expired = exp_dt is not None and now >= exp_dt
                icon = "🟢" if (is_active and not is_expired) else "⏸"
                short = format_adv_short(adv)
                if adv.get("expires_at"):
                    suffix = f"до {format_expiry_date(adv['expires_at'])}"
                else:
                    suffix = "бессрочно"
                btn_text = f"{icon} {short} · {suffix}"
                buttons.append([InlineKeyboardButton(btn_text, callback_data=f"adv:view:{adv_id}")])

        buttons.append([InlineKeyboardButton("➕ Добавить рекламодателя", callback_data="adv:add")])
        return text, InlineKeyboardMarkup(buttons)

    def _build_card_view(self, adv: Dict[str, Any]) -> Tuple[str, InlineKeyboardMarkup]:
        adv_id = adv["id"]
        now = _utc_now()
        is_active = adv.get("status") == "active"
        exp_dt = _parse_iso_utc(adv.get("expires_at"))
        is_expired = exp_dt is not None and now >= exp_dt

        if is_active and not is_expired:
            status_str = "🟢 Активен"
            toggle_label = "⏸ Поставить на паузу"
        else:
            status_str = "⏸ На паузе" + (" (срок истёк)" if is_expired else "")
            toggle_label = "▶️ Активировать"

        uname_str = f"@{html.escape(adv['username'])}" if adv.get("username") else "<i>не указан</i>"
        uid_str = f"<code>{adv['user_id']}</code>" if adv.get("user_id") is not None else "<i>привяжется при первом посте</i>"
        exp_str = format_expiry_date(adv.get("expires_at"))
        note_str = html.escape(adv.get("note") or "—")

        text = (
            f"📢 <b>Рекламодатель #{adv_id}</b>\n\n"
            f"👤 <b>Username:</b> {uname_str}\n"
            f"🆔 <b>User ID:</b> {uid_str}\n"
            f"📌 <b>Статус:</b> {status_str}\n"
            f"📅 <b>Действует до:</b> <code>{exp_str}</code>\n"
            f"📝 <b>Заметка:</b> {note_str}"
        )

        keyboard = [
            [InlineKeyboardButton(toggle_label, callback_data=f"adv:toggle:{adv_id}")],
            [
                InlineKeyboardButton("⏳ +7 дн.", callback_data=f"adv:ext:{adv_id}:7"),
                InlineKeyboardButton("⏳ +14 дн.", callback_data=f"adv:ext:{adv_id}:14"),
                InlineKeyboardButton("⏳ +30 дн.", callback_data=f"adv:ext:{adv_id}:30"),
            ],
            [InlineKeyboardButton("🗑 Удалить", callback_data=f"adv:del:{adv_id}")],
            [InlineKeyboardButton("⬅️ К списку", callback_data="adv:list")],
        ]
        return text, InlineKeyboardMarkup(keyboard)

    # --- Entry command ---
    def cmd_ads(self, update: Update, context: CallbackContext):
        if not self._is_admin(update):
            return
        text, markup = self._build_list_view()
        update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)

    # --- Add ConversationHandler ---
    def start_add(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        query = update.callback_query
        if query:
            query.answer()
        context.user_data.pop("adv_draft", None)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="adv:cancel")]])
        prompt = (
            "➕ <b>Добавление рекламодателя (шаг 1/3)</b>\n\n"
            "Отправьте <code>@username</code> или числовой <code>user_id</code>:"
        )
        if query:
            query.edit_message_text(prompt, parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            update.effective_message.reply_text(prompt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return ADD_TARGET

    def receive_target(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        raw = update.effective_message.text or ""
        user_id, username, err = parse_target_input(raw)
        if err:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="adv:cancel")]])
            update.effective_message.reply_text(f"⚠️ {err}", reply_markup=kb)
            return ADD_TARGET

        context.user_data["adv_draft"] = {"user_id": user_id, "username": username}
        target_label = f"@{username}" if username else f"ID:{user_id}"
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("7 дней", callback_data="adv:days:7"),
                InlineKeyboardButton("14 дней", callback_data="adv:days:14"),
                InlineKeyboardButton("30 дней", callback_data="adv:days:30"),
            ],
            [InlineKeyboardButton("♾ Бессрочно", callback_data="adv:days:0")],
            [InlineKeyboardButton("❌ Отмена", callback_data="adv:cancel")],
        ])
        update.effective_message.reply_text(
            f"➕ <b>Добавление {html.escape(target_label)} (шаг 2/3)</b>\n\n"
            f"Выберите срок действия или введите количество дней числом:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return ADD_DAYS

    def receive_days_callback(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        query = update.callback_query
        query.answer()
        raw_days = query.data.split(":")[-1]
        days = None if raw_days == "0" else int(raw_days)
        return self._prompt_note(update, context, days, via_query=True)

    def receive_days_text(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        raw = (update.effective_message.text or "").strip()
        if not raw.isdigit() or int(raw) <= 0 or int(raw) > 3650:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="adv:cancel")]])
            update.effective_message.reply_text(
                "⚠️ Введите целое число дней от 1 до 3650 или нажмите кнопку выше.",
                reply_markup=kb,
            )
            return ADD_DAYS
        return self._prompt_note(update, context, int(raw), via_query=False)

    def _prompt_note(
        self,
        update: Update,
        context: CallbackContext,
        days: Optional[int],
        via_query: bool,
    ) -> int:
        draft = context.user_data.setdefault("adv_draft", {})
        draft["days"] = days
        days_str = f"{days} дн." if days is not None else "Бессрочно"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("⏭ Пропустить", callback_data="adv:note:skip")],
            [InlineKeyboardButton("❌ Отмена", callback_data="adv:cancel")],
        ])
        text = (
            f"➕ <b>Добавление рекламодателя (шаг 3/3)</b>\n"
            f"Срок: <b>{days_str}</b>\n\n"
            f"Введите короткую заметку (тариф/условия) или нажмите «Пропустить»:"
        )
        if via_query and update.callback_query:
            update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return ADD_NOTE

    def receive_note_callback(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        update.callback_query.answer()
        return self._finalize_add(update, context, note="", via_query=True)

    def receive_note_text(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        note = (update.effective_message.text or "").strip()[:200]
        return self._finalize_add(update, context, note=note, via_query=False)

    def _finalize_add(
        self,
        update: Update,
        context: CallbackContext,
        note: str,
        via_query: bool,
    ) -> int:
        draft = context.user_data.pop("adv_draft", {})
        try:
            adv = self.storage.add_advertiser(
                user_id=draft.get("user_id"),
                username=draft.get("username"),
                days=draft.get("days"),
                note=note,
            )
            logger.info(
                f"ADVERTISER ADDED | ID: #{adv['id']} | User: {format_adv_label(adv)} | "
                f"Expires: {adv.get('expires_at') or 'permanent'}"
            )
            card_text, card_kb = self._build_card_view(adv)
            text = f"✅ Рекламодатель добавлен.\n\n{card_text}"
            markup = card_kb
        except ValueError as e:
            list_text, list_kb = self._build_list_view()
            text = f"⚠️ {html.escape(str(e))}\n\n{list_text}"
            markup = list_kb

        if via_query and update.callback_query:
            update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        else:
            update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        return ConversationHandler.END

    def cancel_add(self, update: Update, context: CallbackContext) -> int:
        context.user_data.pop("adv_draft", None)
        text, markup = self._build_list_view()
        if update.callback_query:
            update.callback_query.answer("Отменено")
            update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        elif update.effective_message:
            update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        return ConversationHandler.END

    # --- Callback actions (list, card, notifications) ---
    def handle_callback(self, update: Update, context: CallbackContext):
        if not self._is_admin(update):
            if update.callback_query:
                update.callback_query.answer("Нет доступа", show_alert=True)
            return

        query = update.callback_query
        data = query.data or ""
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""

        if action == "list":
            query.answer()
            text, markup = self._build_list_view()
            query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
            return

        if action == "view" and len(parts) == 3:
            adv = self.storage.get_advertiser(int(parts[2]))
            if not adv:
                query.answer("Запись не найдена", show_alert=True)
                text, markup = self._build_list_view()
                query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
                return
            query.answer()
            text, markup = self._build_card_view(adv)
            query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
            return

        if action == "toggle" and len(parts) == 3:
            adv_id = int(parts[2])
            try:
                adv = self.storage.toggle_advertiser_status(adv_id)
            except ValueError as e:
                query.answer(str(e), show_alert=True)
                return
            if not adv:
                query.answer("Запись не найдена", show_alert=True)
                return
            status_label = "Активирован" if adv["status"] == "active" else "Поставлен на паузу"
            logger.info(f"ADVERTISER TOGGLE | ID: #{adv_id} | Status: {adv['status']}")
            query.answer(status_label)
            text, markup = self._build_card_view(adv)
            query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
            return

        if action == "ext" and len(parts) == 4:
            adv_id = int(parts[2])
            days = int(parts[3])
            adv = self.storage.extend_advertiser(adv_id, days=days)
            if not adv:
                query.answer("Запись не найдена", show_alert=True)
                return
            logger.info(
                f"ADVERTISER EXTENDED | ID: #{adv_id} | +{days}d | New expires: {adv.get('expires_at')}"
            )
            query.answer(f"Продлено на {days} дн.")
            text, markup = self._build_card_view(adv)
            query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
            return

        if action == "del" and len(parts) == 3:
            adv_id = int(parts[2])
            removed = self.storage.delete_advertiser(adv_id)
            if not removed:
                query.answer("Запись уже удалена", show_alert=True)
            else:
                logger.info(f"ADVERTISER DELETED | ID: #{adv_id} | User: {format_adv_label(removed)}")
                query.answer("Удалено")
            text, markup = self._build_list_view()
            query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
            return

        query.answer()

    # --- Hourly expiration check & DM notifications ---
    def check_and_notify_expirations(self, bot: Bot, now: Optional[datetime] = None) -> Dict[str, List[Dict[str, Any]]]:
        """Run expiration check and notify all configured admins via DM."""
        result = self.storage.process_advertiser_expirations(now=now)
        if not self.admin_ids:
            return result

        for adv in result["warn_3d"]:
            label = html.escape(format_adv_label(adv))
            date_str = format_expiry_date(adv.get("expires_at"), fmt="%d.%m")
            note_part = f" ({html.escape(adv['note'])})" if adv.get("note") else ""
            text = f"⚠️ Через 3 дня ({date_str}) заканчивается размещение у <b>{label}</b>{note_part}."
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("⏳ Продлить на 30 дн.", callback_data=f"adv:ext:{adv['id']}:30")
            ]])
            self._notify_admins(bot, text, kb)

        for adv in result["expired"]:
            label = html.escape(format_adv_label(adv))
            text = (
                f"⛔️ Срок размещения у <b>{label}</b> истёк.\n"
                f"Доступ к ссылкам автоматически поставлен на паузу."
            )
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("▶️ Продлить на 30 дн.", callback_data=f"adv:ext:{adv['id']}:30"),
                InlineKeyboardButton("🗑 Удалить из базы", callback_data=f"adv:del:{adv['id']}"),
            ]])
            self._notify_admins(bot, text, kb)

        return result

    def _notify_admins(self, bot: Bot, text: str, reply_markup: InlineKeyboardMarkup):
        for admin_id in self.admin_ids:
            try:
                bot.send_message(
                    chat_id=admin_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
            except Exception as e:
                logger.warning(f"Failed to send advertiser notification to admin {admin_id}: {e}")

    # --- Dispatcher registration ---
    def register_handlers(self, dispatcher: Dispatcher):
        if not self.admin_ids:
            return
        private_admin = Filters.chat_type.private & Filters.user(user_id=self.admin_ids)

        dispatcher.add_handler(CommandHandler("ads", self.cmd_ads, filters=private_admin))

        add_conv = ConversationHandler(
            entry_points=[CallbackQueryHandler(self.start_add, pattern=r"^adv:add$")],
            states={
                ADD_TARGET: [
                    MessageHandler(private_admin & Filters.text & ~Filters.command, self.receive_target),
                ],
                ADD_DAYS: [
                    CallbackQueryHandler(self.receive_days_callback, pattern=r"^adv:days:\d+$"),
                    MessageHandler(private_admin & Filters.text & ~Filters.command, self.receive_days_text),
                ],
                ADD_NOTE: [
                    CallbackQueryHandler(self.receive_note_callback, pattern=r"^adv:note:skip$"),
                    MessageHandler(private_admin & Filters.text & ~Filters.command, self.receive_note_text),
                ],
            },
            fallbacks=[
                CallbackQueryHandler(self.cancel_add, pattern=r"^adv:cancel$"),
                CommandHandler("cancel", self.cancel_add, filters=private_admin),
                CommandHandler("ads", self.cancel_add, filters=private_admin),
            ],
            allow_reentry=True,
            per_message=False,
        )
        dispatcher.add_handler(add_conv)
        dispatcher.add_handler(
            CallbackQueryHandler(self.handle_callback, pattern=r"^adv:(list|view|toggle|ext|del)(:|$)")
        )
