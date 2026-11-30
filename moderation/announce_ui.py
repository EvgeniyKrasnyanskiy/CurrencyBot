"""
Admin DM interface (/post) for publishing announcements on behalf of the bot
into any selected forum topic of the target group.
Built for python-telegram-bot 13.15.
"""
import html
import logging
import re
from typing import Callable, List, Optional, Tuple

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ParseMode, Update
from telegram.ext import (
    CallbackContext,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    Dispatcher,
    Filters,
    MessageHandler,
)

from .storage import ModerationStorage

logger = logging.getLogger("Moderation")

# ConversationHandler states
PICK_TOPIC, INPUT_TOPIC, INPUT_CONTENT, CONFIRM_POST = range(4)

# Matches:
#   https://t.me/c/1234567890/55
#   https://t.me/c/1234567890/55/999
#   https://t.me/groupname/55
#   https://t.me/groupname/55/999
RE_TG_TOPIC_LINK = re.compile(
    r"^(?:https?://)?t\.me/(?:c/\d+|[a-zA-Z0-9_]{3,})/(\d+)(?:/\d+)?(?:\?.*)?$"
)


def parse_topic_input(raw: str) -> Tuple[Optional[int], Optional[str], Optional[str]]:
    """
    Parse topic ID or Telegram message/topic link with optional label.
    Examples:
      '55' -> (55, None, None)
      '55 Новости' -> (55, 'Новости', None)
      'https://t.me/c/123456/55/999 Новости' -> (55, 'Новости', None)
    """
    cleaned = (raw or "").strip()
    if not cleaned:
        return None, None, "Введите ID топика (число) или ссылку на сообщение из топика."

    parts = cleaned.split(maxsplit=1)
    first = parts[0]
    label = parts[1].strip()[:40] if len(parts) > 1 and parts[1].strip() else None

    if first.isdigit():
        tid = int(first)
        if tid <= 0:
            return None, None, "ID топика должен быть положительным числом."
        return tid, label, None

    match = RE_TG_TOPIC_LINK.match(first)
    if match:
        tid = int(match.group(1))
        if tid <= 0:
            return None, None, "Не удалось извлечь корректный ID топика из ссылки."
        return tid, label, None

    return (
        None,
        None,
        "Не удалось распознать топик. Отправьте число (например <code>55</code>) "
        "или ссылку на сообщение в топике (например <code>https://t.me/c/.../55</code>). "
        "Через пробел можно добавить название для сохранения.",
    )


class AnnounceUI:
    """Admin DM wizard (/post) to publish announcements from the bot into a chosen topic."""

    def __init__(
        self,
        storage: ModerationStorage,
        target_chat_id: Optional[int],
        exchange_topic_id: Optional[int],
        admin_ids: List[int],
        log_callback: Optional[Callable[..., None]] = None,
    ):
        self.storage = storage
        self.target_chat_id = int(target_chat_id) if target_chat_id else None
        self.exchange_topic_id = int(exchange_topic_id) if exchange_topic_id else None
        self.admin_ids = [int(a) for a in (admin_ids or [])]
        self.log_callback = log_callback

    def _is_admin(self, update: Update) -> bool:
        user = update.effective_user
        chat = update.effective_chat
        if not user or not chat:
            return False
        return chat.type == "private" and user.id in self.admin_ids

    def _build_topic_keyboard(self) -> InlineKeyboardMarkup:
        buttons: List[List[InlineKeyboardButton]] = [
            [InlineKeyboardButton("💬 Общее (General)", callback_data="post:topic:general")]
        ]
        if self.exchange_topic_id is not None:
            buttons.append([
                InlineKeyboardButton(
                    f"💱 Обмен (#{self.exchange_topic_id})",
                    callback_data="post:topic:exchange",
                )
            ])

        for tid, title in sorted(self.storage.get_saved_topics().items()):
            if tid == self.exchange_topic_id:
                continue
            buttons.append([
                InlineKeyboardButton(f"📌 {title} (#{tid})", callback_data=f"post:topic:{tid}")
            ])

        buttons.append([InlineKeyboardButton("➕ Другой топик (ID / ссылка)", callback_data="post:topic:custom")])
        buttons.append([InlineKeyboardButton("❌ Отмена", callback_data="post:cancel")])
        return InlineKeyboardMarkup(buttons)

    # --- Step 1: /post ---
    def cmd_post(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        if not self.target_chat_id:
            update.effective_message.reply_text("⚠️ Целевой чат (`CHANNEL_ID`) не настроен в `.env`.")
            return ConversationHandler.END

        context.user_data.pop("post_draft", None)
        update.effective_message.reply_text(
            "📣 <b>Отправка анонса от имени бота (шаг 1/3)</b>\n\n"
            "Выберите топик группы для публикации:",
            parse_mode=ParseMode.HTML,
            reply_markup=self._build_topic_keyboard(),
        )
        return PICK_TOPIC

    def handle_topic_choice(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        query = update.callback_query
        query.answer()
        choice = (query.data or "").split(":")[-1]

        if choice == "custom":
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="post:cancel")]])
            query.edit_message_text(
                "🔢 <b>Укажите топик</b>\n\n"
                "Отправьте числовой ID топика или ссылку на любое сообщение из нужного топика.\n"
                "Чтобы сохранить его кнопкой на будущее, допишите название через пробел:\n"
                "<code>https://t.me/c/.../55 Новости</code> или <code>55 Новости</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return INPUT_TOPIC

        if choice == "general":
            thread_id = None
            topic_label = "💬 Общее (General)"
        elif choice == "exchange":
            thread_id = self.exchange_topic_id
            topic_label = f"💱 Обмен (#{self.exchange_topic_id})"
        else:
            thread_id = int(choice)
            saved = self.storage.get_saved_topics()
            title = saved.get(thread_id, f"Топик #{thread_id}")
            topic_label = f"📌 {title} (#{thread_id})"

        return self._prompt_content(update, context, thread_id, topic_label, via_query=True)

    def receive_custom_topic(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        raw = update.effective_message.text or ""
        thread_id, label, err = parse_topic_input(raw)
        if err:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="post:cancel")]])
            update.effective_message.reply_text(f"⚠️ {err}", parse_mode=ParseMode.HTML, reply_markup=kb)
            return INPUT_TOPIC

        if label:
            self.storage.save_topic(thread_id, label)
            topic_label = f"📌 {label} (#{thread_id})"
        else:
            saved = self.storage.get_saved_topics()
            title = saved.get(thread_id)
            topic_label = f"📌 {title} (#{thread_id})" if title else f"Топик #{thread_id}"

        return self._prompt_content(update, context, thread_id, topic_label, via_query=False)

    def _prompt_content(
        self,
        update: Update,
        context: CallbackContext,
        thread_id: Optional[int],
        topic_label: str,
        via_query: bool,
    ) -> int:
        context.user_data["post_draft"] = {
            "thread_id": thread_id,
            "topic_label": topic_label,
        }
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="post:cancel")]])
        text = (
            f"📣 <b>Отправка анонса (шаг 2/3)</b>\n"
            f"📍 <b>Топик:</b> {html.escape(topic_label)}\n\n"
            f"Отправьте сообщение, которое нужно опубликовать от имени бота "
            f"(текст с любым форматированием, фото, видео или документ с подписью):"
        )
        if via_query and update.callback_query:
            update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return INPUT_CONTENT

    # --- Step 2: receive content ---
    def receive_content(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        msg = update.effective_message
        draft = context.user_data.get("post_draft")
        if not msg or not draft:
            return ConversationHandler.END

        draft["from_chat_id"] = msg.chat_id
        draft["src_message_id"] = msg.message_id
        draft["preview_text"] = (msg.text or msg.caption or "[медиа без текста]")[:300]

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Отправить", callback_data="post:send:0")],
            [InlineKeyboardButton("📌 Отправить и закрепить", callback_data="post:send:1")],
            [InlineKeyboardButton("❌ Отмена", callback_data="post:cancel")],
        ])
        msg.reply_text(
            f"📣 <b>Подтверждение публикации (шаг 3/3)</b>\n\n"
            f"📍 <b>Топик:</b> {html.escape(draft['topic_label'])}\n\n"
            f"Опубликовать сообщение выше от имени бота?",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return CONFIRM_POST

    # --- Step 3: confirm & publish ---
    def confirm_send(self, update: Update, context: CallbackContext) -> int:
        if not self._is_admin(update):
            return ConversationHandler.END
        query = update.callback_query
        draft = context.user_data.pop("post_draft", None)
        if not draft or not self.target_chat_id:
            query.answer("Черновик не найден", show_alert=True)
            return ConversationHandler.END

        pin_requested = (query.data or "").endswith(":1")
        thread_id = draft.get("thread_id")
        topic_label = draft.get("topic_label", "Общее")

        try:
            copied = context.bot.copy_message(
                chat_id=self.target_chat_id,
                from_chat_id=draft["from_chat_id"],
                message_id=draft["src_message_id"],
                message_thread_id=thread_id,
            )
        except Exception as e:
            logger.error(f"Failed to publish bot announcement to topic {thread_id}: {e}")
            query.answer("Ошибка отправки", show_alert=True)
            query.edit_message_text(
                f"⚠️ Не удалось отправить сообщение в <b>{html.escape(topic_label)}</b>:\n"
                f"<code>{html.escape(str(e))}</code>",
                parse_mode=ParseMode.HTML,
            )
            return ConversationHandler.END

        pin_note = ""
        if pin_requested:
            try:
                context.bot.pin_chat_message(
                    chat_id=self.target_chat_id,
                    message_id=copied.message_id,
                )
                pin_note = " и закреплено"
            except Exception as pin_err:
                logger.warning(f"Announcement sent ({copied.message_id}) but pin failed: {pin_err}")
                pin_note = " (не удалось закрепить — проверьте права бота)"

        admin = update.effective_user
        admin_title = admin.full_name or admin.username or str(admin.id)
        logger.info(
            f"ADMIN ANNOUNCE | Admin: {admin.id} | Chat: {self.target_chat_id} | "
            f"Topic: {thread_id} | MsgID: {copied.message_id} | Pin: {pin_requested}"
        )
        if self.log_callback:
            self.log_callback(
                context.bot,
                log_type="📣 [АДМИН: АНОНС ОТ БОТА]",
                user_title=admin_title,
                user_id=admin.id,
                category="ADMIN",
                reason=f"Публикация в {topic_label}{pin_note} (msg_id: {copied.message_id})",
                text=draft.get("preview_text", ""),
                action="ОПУБЛИКОВАНО" + (" + ЗАКРЕП" if pin_requested else ""),
            )

        query.answer("Опубликовано")
        query.edit_message_text(
            f"✅ Сообщение опубликовано{pin_note} в <b>{html.escape(topic_label)}</b> "
            f"(<code>msg_id: {copied.message_id}</code>).",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END

    def cancel(self, update: Update, context: CallbackContext) -> int:
        context.user_data.pop("post_draft", None)
        if update.callback_query:
            update.callback_query.answer("Отменено")
            update.callback_query.edit_message_text("❌ Отправка анонса отменена.")
        elif update.effective_message:
            update.effective_message.reply_text("❌ Отправка анонса отменена.")
        return ConversationHandler.END

    # --- Dispatcher registration ---
    def register_handlers(self, dispatcher: Dispatcher):
        if not self.admin_ids:
            return
        private_admin = Filters.chat_type.private & Filters.user(user_id=self.admin_ids)

        conv = ConversationHandler(
            entry_points=[CommandHandler("post", self.cmd_post, filters=private_admin)],
            states={
                PICK_TOPIC: [
                    CallbackQueryHandler(self.handle_topic_choice, pattern=r"^post:topic:(general|exchange|custom|\d+)$"),
                ],
                INPUT_TOPIC: [
                    MessageHandler(private_admin & Filters.text & ~Filters.command, self.receive_custom_topic),
                ],
                INPUT_CONTENT: [
                    MessageHandler(private_admin & ~Filters.command, self.receive_content),
                ],
                CONFIRM_POST: [
                    CallbackQueryHandler(self.confirm_send, pattern=r"^post:send:[01]$"),
                ],
            },
            fallbacks=[
                CallbackQueryHandler(self.cancel, pattern=r"^post:cancel$"),
                CommandHandler("cancel", self.cancel, filters=private_admin),
            ],
            allow_reentry=True,
            per_message=False,
        )
        dispatcher.add_handler(conv)
