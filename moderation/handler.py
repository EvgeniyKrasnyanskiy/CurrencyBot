"""
Main moderation handler orchestrating classification, warnings,
delayed message deletion, rule announcements, and detailed channel logging.
"""
import os
import re
import html
import math
import time
import logging
from logging.handlers import RotatingFileHandler
import threading
from typing import Optional, Tuple, Any, List, Dict
from telegram import Update, Bot, ParseMode, Message
from telegram.ext import CallbackContext

from .config import ModerationConfig
from .storage import ModerationStorage
from .classifier import (
    classify_message,
    CATEGORY_EXCHANGE,
    CATEGORY_EXCHANGE_REPLY,
    CATEGORY_SPAM,
    CATEGORY_CHAT
)

# Dedicated logger for moderation with automatic rotation (max 5MB per file, up to 3 archives)
os.makedirs("logs", exist_ok=True)
mod_logger = logging.getLogger("moderation")
mod_logger.setLevel(logging.INFO)
if not mod_logger.handlers:
    fh = RotatingFileHandler(
        os.path.join("logs", "moderation.log"),
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8"
    )
    fh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    mod_logger.addHandler(fh)


WELCOME_RULES_TEXT = (
    "📢 <b>Обновление правил темы «Обмен»</b>\n\n"
    "Внимание: теперь в этой теме включена автоматическая модерация чистоты доски объявлений.\n\n"
    "✅ <b>Разрешено:</b>\n"
    "• Только текстовые объявления о покупке или продаже криптовалюты (USDT, BTC, ETH и др.) с указанием условий сделки.\n"
    "• Не более 2 активных объявлений в сутки на одного участника.\n\n"
    "❌ <b>Запрещено:</b>\n"
    "• Ответы и комментарии под объявлениями (для связи пишите автору сделки в личные сообщения (ЛС) либо в основном чате!).\n"
    "• Стикеры, GIF-анимации, фотографии, видео, голосовые и видеокружочки.\n"
    "• Обычное общение, вопросы, споры и флуд.\n"
    "• Спам, реклама сторонних каналов и сервисов.\n\n"
    "⚠️ <b>Важно:</b>\n"
    "• Если необходимо изменить цену или объем — <i>отредактируйте исходное объявление</i>.\n"
    "• Все комментарии и нарушающие сообщения удаляются автоматически после предупреждения."
)


def is_service_message(message: Message) -> bool:
    """Check if the message is a Telegram system/service notification."""
    if not message:
        return True
    if (
        message.new_chat_members
        or message.left_chat_member
        or message.pinned_message
        or message.new_chat_title
        or message.new_chat_photo
        or message.delete_chat_photo
        or message.group_chat_created
        or message.supergroup_chat_created
        or message.channel_chat_created
        or getattr(message, "forum_topic_created", None)
        or getattr(message, "forum_topic_closed", None)
        or getattr(message, "forum_topic_reopened", None)
        or getattr(message, "forum_topic_edited", None)
    ):
        return True
    return False


def format_wait_duration(seconds: float) -> str:
    """Format remaining wait duration in Russian, rounded up to whole minutes."""
    total_minutes = max(1, math.ceil(seconds / 60))
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0 and minutes > 0:
        return f"{hours} ч {minutes} мин"
    if hours > 0:
        return f"{hours} ч"
    return f"{minutes} мин"


class ModerationManager:
    def __init__(self, config: Optional[ModerationConfig] = None, storage: Optional[ModerationStorage] = None):
        self.config = config or ModerationConfig()
        self.storage = storage or ModerationStorage()

    def send_log_to_channel(self, bot: Bot, log_type: str, user_title: str, user_id: int, category: str, reason: str, text: str, action: str):
        """Send formatted moderation event log to configured Telegram channel."""
        if not self.config.log_channel_id:
            return

        def _send():
            try:
                escaped_text = html.escape(text[:350]) if text else "<i>[медиафайл / пусто]</i>"
                escaped_title = html.escape(user_title)
                escaped_reason = html.escape(reason)
                escaped_action = html.escape(action)

                log_entry = (
                    f"<b>{html.escape(log_type)}</b>\n\n"
                    f"👤 <b>Пользователь:</b> <a href=\"tg://user?id={user_id}\">{escaped_title}</a> (<code>{user_id}</code>)\n"
                    f"🏷 <b>Категория:</b> <code>{category}</code>\n"
                    f"📌 <b>Причина:</b> {escaped_reason}\n"
                    f"⚡️ <b>Действие:</b> <b>{escaped_action}</b>\n\n"
                    f"💬 <b>Текст сообщения:</b>\n<blockquote>{escaped_text}</blockquote>"
                )
                bot.send_message(
                    chat_id=self.config.log_channel_id,
                    text=log_entry,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True
                )
            except Exception as e:
                mod_logger.error(f"Failed to send log to moderation channel: {e}")

        threading.Thread(target=_send, daemon=True).start()

    def send_welcome_rules_if_needed(self, bot: Bot, force: bool = False) -> bool:
        """Sends rules welcome message once if enabled and not sent yet (or force=True)."""
        if not self.config.enabled:
            mod_logger.info("Welcome message skipped: Moderation is disabled in config.")
            return False
        if not self.config.welcome_message_enabled and not force:
            mod_logger.info("Welcome message skipped: welcome_message_enabled is False.")
            return False
        if self.storage.is_welcome_sent() and not force:
            mod_logger.info("Welcome message skipped: Already marked as sent in storage.")
            return False
        if not self.config.target_group_id:
            mod_logger.warning("Welcome message skipped: TARGET_GROUP_ID is not configured.")
            return False

        try:
            mod_logger.info(
                f"Attempting to post welcome rules: target_group={self.config.target_group_id}, "
                f"thread_id={self.config.target_thread_id}"
            )
            msg = bot.send_message(
                chat_id=self.config.target_group_id,
                text=WELCOME_RULES_TEXT,
                parse_mode=ParseMode.HTML,
                message_thread_id=self.config.target_thread_id
            )
            self.storage.mark_welcome_sent(msg.message_id)
            mod_logger.info(f"Welcome rules message posted successfully. Message ID: {msg.message_id}")
            self.send_log_to_channel(
                bot,
                log_type="📢 [ПРАВИЛА: ПУБЛИКАЦИЯ В ТОПИК]",
                user_title="Бот",
                user_id=bot.id,
                category="RULES",
                reason="Публикация правил темы «Обмен»",
                text="Опубликовано обновление правил темы «Обмен»",
                action="ОПУБЛИКОВАНО"
            )
            return True
        except Exception as e:
            mod_logger.error(f"Failed to post welcome rules message: {e}")
            return False

    def is_target_scope(self, update: Update) -> bool:
        """Verify that message belongs to monitored group and thread."""
        message = update.effective_message
        if not message or not message.chat:
            return False

        # Must be in target group if specified
        if self.config.target_group_id is not None:
            if message.chat.id != self.config.target_group_id:
                return False

        # Must be in target thread/topic if specified
        if self.config.target_thread_id is not None:
            if message.message_thread_id != self.config.target_thread_id:
                return False

        return True

    def schedule_delayed_deletion(self, bot: Bot, chat_id: int, original_msg_id: int, warning_msg_id: int, delay_secs: int):
        """Schedule deletion of both original violator message and warning reply."""
        def _delete_job():
            # 1. Delete original violating message
            try:
                bot.delete_message(chat_id=chat_id, message_id=original_msg_id)
                mod_logger.info(f"Deleted original message {original_msg_id} in chat {chat_id}")
            except Exception as e:
                mod_logger.warning(f"Could not delete original message {original_msg_id}: {e}")

            # 2. Delete warning reply
            try:
                bot.delete_message(chat_id=chat_id, message_id=warning_msg_id)
                mod_logger.info(f"Deleted warning reply {warning_msg_id} in chat {chat_id}")
            except Exception as e:
                mod_logger.warning(f"Could not delete warning reply {warning_msg_id}: {e}")

        timer = threading.Timer(delay_secs, _delete_job)
        timer.daemon = True
        timer.start()

    def handle_message(self, update: Update, context: CallbackContext):
        """Main handler for incoming messages in moderated topic."""
        if not self.config.enabled:
            return

        if not self.is_target_scope(update):
            return

        message = update.effective_message
        user = update.effective_user
        if not message or not user:
            return

        # Ignore Telegram system/service messages
        if is_service_message(message):
            return

        # 1. Ignore bot's own messages
        if user.id == context.bot.id:
            return

        self.storage.record_user(
            user.id,
            getattr(user, "username", None),
            getattr(user, "full_name", None)
        )

        # 2. Check exemptions (admins/whitelist)
        if self.config.is_user_exempt(user.id):
            return

        # 2.5 Check active paid advertisers (auto-binds user_id on first post by @username)
        advertiser = self.storage.find_active_advertiser(
            user.id,
            getattr(user, "username", None)
        )
        if advertiser is not None:
            user_title = user.full_name or user.username or str(user.id)
            msg_text = (message.text or message.caption or "")
            note_info = f" ({advertiser['note']})" if advertiser.get("note") else ""
            mod_logger.info(
                f"ACCEPTED ADVERTISER #{advertiser['id']} | User: {user.id} | Msg: {message.message_id}"
            )
            self.send_log_to_channel(
                context.bot,
                log_type="📢 [РЕКЛАМОДАТЕЛЬ]",
                user_title=user_title,
                user_id=user.id,
                category="ADVERTISER",
                reason=f"Активный рекламодатель #{advertiser['id']}{note_info}",
                text=msg_text,
                action="ОДОБРЕНО (РЕКЛАМА)"
            )
            return

        # 3. Classify message
        category, reason = classify_message(
            message,
            bot_user_id=context.bot.id,
            allow_replies=self.config.allow_replies_to_ads
        )

        chat_id = message.chat_id
        message_id = message.message_id
        user_id = user.id
        user_title = user.full_name or user.username or str(user.id)
        msg_text = (message.text or message.caption or "")

        # 4. Handle classification outcome
        if category in (CATEGORY_EXCHANGE, CATEGORY_EXCHANGE_REPLY):
            if category == CATEGORY_EXCHANGE:
                # Check active ad limits per user (default: max 2 ads per 24 hours)
                recent_ads = self.storage.get_user_recent_ads(user_id)
                
                if len(recent_ads) >= self.config.max_active_ads_per_user:
                    if self.storage.consume_bonus_slot(user_id):
                        self.storage.register_known_ad_id(message_id)
                        remaining_bonus = self.storage.get_bonus_slots(user_id)
                        bonus_reason = (
                            f"Использован дополнительный слот от администратора "
                            f"(осталось бонусных слотов: {remaining_bonus})"
                        )
                        mod_logger.info(
                            f"ACCEPTED {category} (BONUS SLOT) | User: {user_id} | Msg: {message_id} | "
                            f"Remaining bonus: {remaining_bonus}"
                        )
                        self.send_log_to_channel(
                            context.bot,
                            log_type="✅ [ОБЪЯВЛЕНИЕ: ОПУБЛИКОВАНО (БОНУС)]",
                            user_title=user_title,
                            user_id=user_id,
                            category=category,
                            reason=bonus_reason,
                            text=msg_text,
                            action="ОДОБРЕНО (ДОП. СЛОТ)"
                        )
                        return

                    wait_secs = self.storage.get_next_slot_wait_seconds(
                        user_id,
                        self.config.max_active_ads_per_user
                    )
                    wait_str = format_wait_duration(wait_secs)
                    reason = (
                        f"Превышен лимит объявлений (максимум {self.config.max_active_ads_per_user} в сутки). "
                        f"Следующее объявление можно опубликовать через {wait_str}. "
                        "Удаление предыдущих сообщений не сбрасывает суточный счётчик — "
                        "пожалуйста, отредактируйте ваши существующие объявления вместо создания новых"
                    )
                    category = CATEGORY_SPAM
                    log_type = "⏳ [УДАЛЕНИЕ: ЛИМИТ 2 В СУТКИ]"
                else:
                    self.storage.register_ad(user_id, message_id, time.time(), msg_text)
                    mod_logger.info(
                        f"ACCEPTED {category} | User: {user_id} | Msg: {message_id} | Reason: {reason}"
                    )
                    self.send_log_to_channel(
                        context.bot,
                        log_type="✅ [ОБЪЯВЛЕНИЕ: ОПУБЛИКОВАНО]",
                        user_title=user_title,
                        user_id=user_id,
                        category=category,
                        reason=reason,
                        text=msg_text,
                        action="ОДОБРЕНО"
                    )
                    return

        if category in (CATEGORY_SPAM, CATEGORY_CHAT):
            # Select granular log prefix based on violation nature
            if not locals().get("log_type"):
                if category == CATEGORY_SPAM:
                    log_type = "🗑 [УДАЛЕНИЕ: СПАМ / МЕДИА]"
                elif message.reply_to_message:
                    log_type = "💬 [УДАЛЕНИЕ: ЧАТ / ОТВЕТ В ТЕМЕ]"
                else:
                    log_type = "💬 [УДАЛЕНИЕ: НЕ ОБЪЯВЛЕНИЕ / ЧАТ]"

            delay = self.config.warning_delete_delay
            escaped_reason = html.escape(reason)
            warning_text = (
                f"⚠️ <b>В теме «Обмен» действуют правила модерации.</b>\n\n"
                f"<b>Причина:</b> {escaped_reason}.\n\n"
                f"<i>Для изменения условий сделки редактируйте исходное объявление.</i>\n"
                f"⏳ Сообщение и это предупреждение будут удалены через {delay} сек."
            )

            warning_msg_id = None
            try:
                reply_msg = message.reply_text(
                    warning_text,
                    parse_mode=ParseMode.HTML
                )
                warning_msg_id = reply_msg.message_id
            except Exception as e:
                mod_logger.error(f"Failed to post warning reply to msg {message_id}: {e}")

            action_desc = f"УДАЛЕНИЕ (таймаут {delay}с)"
            mod_logger.info(
                f"VIOLATION {category} | User: {user_id} | Msg: {message_id} | "
                f"Reason: {reason} | WarningMsg: {warning_msg_id} | Scheduled delete in {delay}s"
            )

            self.send_log_to_channel(
                context.bot,
                log_type=log_type,
                user_title=user_title,
                user_id=user_id,
                category=category,
                reason=reason,
                text=msg_text,
                action=action_desc
            )

            if warning_msg_id:
                self.schedule_delayed_deletion(context.bot, chat_id, message_id, warning_msg_id, delay)
            else:
                try:
                    context.bot.delete_message(chat_id=chat_id, message_id=message_id)
                except Exception as e:
                    mod_logger.error(f"Immediate deletion error: {e}")

    def handle_edited_message(self, update: Update, context: CallbackContext):
        """Track edits to prevent duplicate ads while allowing updates."""
        if not self.config.enabled or not self.is_target_scope(update):
            return

        message = update.edited_message
        user = update.effective_user
        if not message or not user:
            return

        if is_service_message(message):
            return

        self.storage.record_user(
            user.id,
            getattr(user, "username", None),
            getattr(user, "full_name", None)
        )

        new_text = (message.text or message.caption or "")
        self.storage.update_ad_text(user.id, message.message_id, new_text)
        user_title = user.full_name or user.username or str(user.id)
        mod_logger.info(f"EDITED | User: {user.id} | Msg: {message.message_id} updated text.")

        self.send_log_to_channel(
            context.bot,
            log_type="✏️ [ОБЪЯВЛЕНИЕ: ОТРЕДАКТИРОВАНО]",
            user_title=user_title,
            user_id=user.id,
            category="EDIT",
            reason="Пользователь обновил текст объявления",
            text=new_text,
            action="ОТРЕДАКТИРОВАНО"
        )

    def _get_real_reply_user(self, message: Message, bot_id: Optional[int]) -> Optional[Any]:
        """Return replied participant user, ignoring topic roots, bot messages, and bots."""
        reply = getattr(message, "reply_to_message", None)
        if not reply:
            return None

        if getattr(reply, "forum_topic_created", None) is not None:
            return None

        thread_id = getattr(message, "message_thread_id", None)
        reply_msg_id = getattr(reply, "message_id", None)
        if thread_id is not None and reply_msg_id is not None and reply_msg_id == thread_id:
            return None

        reply_user = getattr(reply, "from_user", None)
        if not reply_user:
            return None
        if bot_id is not None and getattr(reply_user, "id", None) == bot_id:
            return None
        if getattr(reply_user, "is_bot", False) is True:
            return None

        return reply_user

    def _extract_text_mention_user(self, message: Message) -> Tuple[Optional[Any], Optional[Any]]:
        """Extract User and entity from Telegram text_mention entity if present."""
        entities = getattr(message, "entities", None)
        if not isinstance(entities, (list, tuple)):
            return None, None
        for entity in entities:
            if getattr(entity, "type", None) == "text_mention":
                mentioned_user = getattr(entity, "user", None)
                if mentioned_user is not None and getattr(mentioned_user, "id", None) is not None:
                    return mentioned_user, entity
        return None, None

    def _parse_bonus_count(self, raw_count: str) -> Tuple[Optional[int], Optional[str]]:
        """Validate bonus slot count argument (1..10)."""
        cleaned = raw_count.strip()
        if not re.fullmatch(r"[+-]?\d+", cleaned):
            return None, "Укажите корректное количество дополнительных объявлений (целое число от 1 до 10)."
        val = int(cleaned)
        if not (1 <= val <= 10):
            return None, "Укажите корректное количество дополнительных объявлений (целое число от 1 до 10)."
        return val, None

    def _format_user_label(
        self,
        user_id: int,
        user_obj: Optional[Any] = None,
        fallback_users: Optional[Dict[str, Any]] = None
    ) -> str:
        """Build human-readable display label for a user."""
        if user_obj is not None:
            full_name = getattr(user_obj, "full_name", None)
            username = getattr(user_obj, "username", None)
            if full_name:
                return full_name
            if username:
                return f"@{username.lstrip('@')}"
            return f"ID {user_id}"

        directory = self.storage.state.get("user_directory", {})
        for entry in directory.values():
            if isinstance(entry, dict) and entry.get("user_id") == user_id:
                if entry.get("full_name"):
                    return entry["full_name"]
                if entry.get("username"):
                    return f"@{entry['username']}"

        if isinstance(fallback_users, dict):
            u_info = fallback_users.get(str(user_id))
            if isinstance(u_info, dict) and u_info.get("username"):
                return f"@{str(u_info['username']).lstrip('@')}"

        return f"ID {user_id}"

    def resolve_command_target(
        self,
        message: Message,
        args: Optional[List[str]],
        bot_id: Optional[int],
        fallback_users: Optional[Dict[str, Any]] = None,
        allow_count: bool = False
    ) -> Tuple[Optional[int], Optional[str], int, Optional[str]]:
        """
        Resolve target user and optional bonus count for admin limit commands.
        Supports reply, text_mention, @username, and numeric user_id.
        Returns (target_user_id, target_label, count, error_message).
        """
        clean_args = [str(a).strip() for a in (args or []) if str(a).strip()]
        mention_user, mention_entity = self._extract_text_mention_user(message)
        reply_user = self._get_real_reply_user(message, bot_id)

        if mention_user is not None:
            self.storage.record_user(
                mention_user.id,
                getattr(mention_user, "username", None),
                getattr(mention_user, "full_name", None)
            )
            count = 1
            if allow_count:
                tail_args: List[str] = []
                msg_text = getattr(message, "text", None)
                offset = getattr(mention_entity, "offset", None)
                length = getattr(mention_entity, "length", None)
                if isinstance(msg_text, str) and isinstance(offset, int) and isinstance(length, int):
                    tail_args = msg_text[offset + length:].strip().split()
                elif clean_args and re.fullmatch(r"[+-]?\d+", clean_args[-1]):
                    tail_args = [clean_args[-1]]
                if tail_args:
                    parsed_count, err = self._parse_bonus_count(tail_args[0])
                    if err:
                        return None, None, 1, err
                    count = parsed_count
            return mention_user.id, self._format_user_label(mention_user.id, user_obj=mention_user), count, None

        if reply_user is not None:
            self.storage.record_user(
                reply_user.id,
                getattr(reply_user, "username", None),
                getattr(reply_user, "full_name", None)
            )
            if not clean_args:
                return reply_user.id, self._format_user_label(reply_user.id, user_obj=reply_user), 1, None
            if allow_count and len(clean_args) == 1 and re.fullmatch(r"[+-]?\d+", clean_args[0]):
                val = int(clean_args[0])
                if 1 <= val <= 10:
                    return reply_user.id, self._format_user_label(reply_user.id, user_obj=reply_user), val, None
                if val <= 0:
                    return None, None, 1, "Укажите корректное количество дополнительных объявлений (целое число от 1 до 10)."

        if not clean_args:
            return (
                None,
                None,
                1,
                "Укажите участника: ответьте на его сообщение или передайте @username / user_id.\n"
                "Примеры: <code>/reset_limit @username</code> или <code>/add_limit 123456789 2</code>"
            )

        raw_target = clean_args[0]
        count = 1
        if allow_count and len(clean_args) >= 2:
            parsed_count, err = self._parse_bonus_count(clean_args[1])
            if err:
                return None, None, 1, err
            count = parsed_count

        if re.fullmatch(r"[+-]?\d+", raw_target):
            target_id = int(raw_target)
            if target_id <= 0:
                return (
                    None,
                    None,
                    1,
                    "Укажите корректный числовой user_id (положительное число), @username или ответьте на сообщение участника."
                )
            return target_id, self._format_user_label(target_id, fallback_users=fallback_users), count, None

        clean_uname = raw_target.lstrip("@").strip()
        if not clean_uname:
            return (
                None,
                None,
                1,
                "Укажите корректный @username, числовой user_id или ответьте на сообщение участника."
            )

        cached = self.storage.resolve_username(clean_uname)
        if cached and cached.get("user_id") is not None:
            target_id = int(cached["user_id"])
            label = cached.get("full_name") or f"@{cached.get('username', clean_uname)}"
            return target_id, label, count, None

        if isinstance(fallback_users, dict):
            target_lower = clean_uname.lower()
            for uid_str, u_info in fallback_users.items():
                if not isinstance(u_info, dict):
                    continue
                known_uname = str(u_info.get("username") or "").lstrip("@").strip().lower()
                if known_uname and known_uname == target_lower:
                    try:
                        target_id = int(uid_str)
                    except (TypeError, ValueError):
                        continue
                    self.storage.record_user(target_id, clean_uname)
                    return target_id, f"@{clean_uname}", count, None

        return (
            None,
            None,
            1,
            f"Не удалось найти пользователя <code>@{html.escape(clean_uname)}</code>. "
            "Бот может определить @username только у тех, кто уже писал в тему обмена или взаимодействовал с ботом. "
            "Ответьте на сообщение участника или укажите его числовой user_id (его можно скопировать в канале логов)."
        )

    def _reply_admin_action(self, update: Update, context: CallbackContext, html_text: str):
        """Reply to an admin command and auto-clean it in 15s if run inside the moderated topic."""
        message = update.effective_message
        if not message:
            return
        try:
            reply_msg = message.reply_text(html_text, parse_mode=ParseMode.HTML)
        except Exception as e:
            mod_logger.error(f"Failed to reply to admin command {message.message_id}: {e}")
            return

        if self.is_target_scope(update) and reply_msg:
            self.schedule_delayed_deletion(
                context.bot,
                message.chat_id,
                message.message_id,
                reply_msg.message_id,
                15
            )

    def handle_reset_limit(
        self,
        update: Update,
        context: CallbackContext,
        fallback_users: Optional[Dict[str, Any]] = None
    ):
        """Admin command: reset user's 24h ad counter."""
        message = update.effective_message
        admin = update.effective_user
        if not message or not admin:
            return

        target_id, target_label, _, err = self.resolve_command_target(
            message,
            getattr(context, "args", None),
            getattr(context.bot, "id", None),
            fallback_users=fallback_users,
            allow_count=False
        )
        if err:
            self._reply_admin_action(update, context, err)
            return

        cleared = self.storage.reset_user_ads(target_id)
        bonus = self.storage.get_bonus_slots(target_id)
        escaped_label = html.escape(target_label or str(target_id))
        admin_title = admin.full_name or admin.username or str(admin.id)

        mod_logger.info(
            f"ADMIN RESET_LIMIT | Admin: {admin.id} | Target: {target_id} | Cleared: {cleared} | Bonus: {bonus}"
        )
        self.send_log_to_channel(
            context.bot,
            log_type="🔄 [АДМИН: СБРОС ЛИМИТА]",
            user_title=target_label or str(target_id),
            user_id=target_id,
            category="ADMIN",
            reason=f"Администратор {admin_title} ({admin.id}) сбросил суточный счётчик (очищено: {cleared})",
            text=message.text or "/reset_limit",
            action="СБРОС СЧЁТЧИКА"
        )
        self._reply_admin_action(
            update,
            context,
            f"🔄 Суточный счётчик объявлений для <b>{escaped_label}</b> (<code>{target_id}</code>) сброшен "
            f"(очищено записей: {cleared}, бонусных слотов: {bonus})."
        )

    def handle_add_limit(
        self,
        update: Update,
        context: CallbackContext,
        fallback_users: Optional[Dict[str, Any]] = None
    ):
        """Admin command: grant extra one-off ad slots to a user."""
        message = update.effective_message
        admin = update.effective_user
        if not message or not admin:
            return

        target_id, target_label, count, err = self.resolve_command_target(
            message,
            getattr(context, "args", None),
            getattr(context.bot, "id", None),
            fallback_users=fallback_users,
            allow_count=True
        )
        if err:
            self._reply_admin_action(update, context, err)
            return

        new_bonus = self.storage.add_bonus_slots(target_id, count)
        escaped_label = html.escape(target_label or str(target_id))
        admin_title = admin.full_name or admin.username or str(admin.id)

        mod_logger.info(
            f"ADMIN ADD_LIMIT | Admin: {admin.id} | Target: {target_id} | Added: +{count} | Total bonus: {new_bonus}"
        )
        self.send_log_to_channel(
            context.bot,
            log_type="➕ [АДМИН: ДОП. СЛОТ]",
            user_title=target_label or str(target_id),
            user_id=target_id,
            category="ADMIN",
            reason=f"Администратор {admin_title} ({admin.id}) добавил +{count} объявл. (всего бонусных: {new_bonus})",
            text=message.text or "/add_limit",
            action=f"ДОБАВЛЕНО +{count}"
        )
        self._reply_admin_action(
            update,
            context,
            f"➕ Для <b>{escaped_label}</b> (<code>{target_id}</code>) добавлено доп. объявлений: "
            f"<b>+{count}</b> (всего бонусных слотов: {new_bonus})."
        )
