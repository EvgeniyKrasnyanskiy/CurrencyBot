"""
Unit tests for Exchange topic moderation classifier and logic.
"""
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
from moderation.classifier import (
    classify_message,
    CATEGORY_EXCHANGE,
    CATEGORY_EXCHANGE_REPLY,
    CATEGORY_SPAM,
    CATEGORY_CHAT
)
from moderation.config import ModerationConfig
from moderation.handler import ModerationManager, format_wait_duration
from moderation.storage import ModerationStorage

class TestModerationClassifier(unittest.TestCase):
    def _create_mock_message(self, text=None, is_sticker=False, is_photo=False, is_voice=False, reply_to=None, user_id=11111):
        msg = MagicMock()
        msg.text = text
        msg.caption = None
        msg.sticker = MagicMock() if is_sticker else None
        msg.photo = [MagicMock()] if is_photo else []
        msg.voice = MagicMock() if is_voice else None
        msg.animation = None
        msg.video_note = None
        msg.video = None
        msg.audio = None
        msg.document = None
        msg.reply_to_message = reply_to
        msg.forum_topic_created = None
        msg.message_thread_id = None
        msg.from_user = MagicMock()
        msg.from_user.id = user_id
        return msg

    def _create_mock_reply(self, user_id=99999, message_id=555, is_topic_created=False):
        reply = MagicMock()
        reply.from_user = MagicMock()
        reply.from_user.id = user_id
        reply.message_id = message_id
        reply.forum_topic_created = MagicMock() if is_topic_created else None
        return reply

    def test_valid_crypto_exchange_announcements(self):
        valid_samples = [
            "Продам 1000 USDT по 95.5 рублей",
            "Куплю BTC за рубли Сбер / Т-Банк",
            "Обменяю TON на наличку USD Москва",
            "Продам эфир ETH 2.5 шт",
            "Куплю USDT за нал в СПБ",
            "Sell 5000 USDT for cash RUB",
            "Куплю биткоин по хорошему курсу",
            "Продам 350usd по 82 на карту",
            "Куплю 500$ за рубли Т-Банк",
            "Продам 1000usdt по 95 на Сбер",
            "Обменяю 200 eur на наличные",
            "Куплю 0.5btc за нал",
            "Продам 500 баксов за рубли",
            "Куплю 100долларов по 80"
        ]
        for sample in valid_samples:
            msg = self._create_mock_message(text=sample)
            category, reason = classify_message(msg)
            self.assertEqual(category, CATEGORY_EXCHANGE, f"Failed for: {sample} (got {category}: {reason})")

    def test_cyrillic_and_slang_crypto_announcements(self):
        samples = [
            "100 юсдт",
            "100юсдт",
            "Продам 500 юсдт по 96 на Сбер",
            "Куплю 300усдт за наличные",
            "100юсд за рубли",
            "0.5бтц",
            "Куплю битки по хорошему курсу",
            "2кефира за нал",
            "Продам кефир по рынку",
            "500тон",
            "1000грам",
            "Продам ноткоин 50000 шт",
            "10солан",
            "Куплю 50бнб",
            "Продам 1000доги",
            "Обменяю 100 лайтов",
            "Куплю 500 риппл за рубли",
            "Продам 200 стейблов за нал",
            "Куплю 500 зелени за рубли"
        ]
        for sample in samples:
            msg = self._create_mock_message(text=sample)
            category, reason = classify_message(msg)
            self.assertEqual(category, CATEGORY_EXCHANGE, f"Failed for cyrillic/slang sample: {sample} (got {category}: {reason})")

    def test_non_crypto_casual_chat(self):
        chat_samples = [
            "Куплю кофе и булочку",
            "Продам гараж в Москве",
            "Привет всем, как дела?",
            "Кто тут админ?",
            "Спасибо за помощь!",
            "Подскажите пожалуйста где найти информацию",
            "Перевел 5000 рублей на карту",
            "Дай мне контакт админа",
            "У меня нет нот для гитары",
            "Посолил суп на кухне",
            "Куплю 2 билета в кино"
        ]
        for sample in chat_samples:
            msg = self._create_mock_message(text=sample)
            category, reason = classify_message(msg)
            self.assertEqual(category, CATEGORY_CHAT, f"Should be CHAT: {sample} (got {category}: {reason})")

    def test_forbidden_media(self):
        # Sticker
        msg_sticker = self._create_mock_message(is_sticker=True)
        cat, _ = classify_message(msg_sticker)
        self.assertEqual(cat, CATEGORY_SPAM)

        # Photo
        msg_photo = self._create_mock_message(is_photo=True)
        cat, _ = classify_message(msg_photo)
        self.assertEqual(cat, CATEGORY_SPAM)

        # Voice
        msg_voice = self._create_mock_message(is_voice=True)
        cat, _ = classify_message(msg_voice)
        self.assertEqual(cat, CATEGORY_SPAM)

    def test_strict_mode_rejects_replies(self):
        # Strict mode (default): replies are forbidden, redirecting to DM
        replied_msg = self._create_mock_reply(user_id=99999)
        msg = self._create_mock_message(text="Написал в ЛС, проверьте", reply_to=replied_msg, user_id=11111)
        cat, reason = classify_message(msg, bot_user_id=12345, allow_replies=False)
        self.assertEqual(cat, CATEGORY_CHAT)
        self.assertIn("личные сообщения", reason)

    def test_valid_ad_with_various_reply_contexts(self):
        ad_text = "Продам 180 usdt по 82 на карту"

        # 1. Topic root creation message as reply_to_message
        topic_root_msg = self._create_mock_reply(user_id=12345, message_id=293686, is_topic_created=True)
        msg = self._create_mock_message(text=ad_text, reply_to=topic_root_msg, user_id=11111)
        msg.message_thread_id = 293686
        cat, _ = classify_message(msg, bot_user_id=12345, allow_replies=False)
        self.assertEqual(cat, CATEGORY_EXCHANGE, "Should accept ad even with topic root reply_to_message")

        # 2. Reply to bot's pinned rate or welcome message
        bot_msg = self._create_mock_reply(user_id=12345, message_id=400)
        msg_bot_reply = self._create_mock_message(text=ad_text, reply_to=bot_msg, user_id=11111)
        cat, _ = classify_message(msg_bot_reply, bot_user_id=12345, allow_replies=False)
        self.assertEqual(cat, CATEGORY_EXCHANGE, "Should accept ad replying to bot's pinned message")

        # 3. Self-reply (e.g. quote-replying previous ad)
        self_msg = self._create_mock_reply(user_id=777, message_id=300)
        msg_self = self._create_mock_message(text=ad_text, reply_to=self_msg, user_id=777)
        cat, _ = classify_message(msg_self, bot_user_id=12345, allow_replies=False)
        self.assertEqual(cat, CATEGORY_EXCHANGE, "Should accept ad replying to oneself")

        # 4. Accidental swipe/reply to another participant with complete valid ad
        other_user_msg = self._create_mock_reply(user_id=88888, message_id=200)
        msg_other = self._create_mock_message(text=ad_text, reply_to=other_user_msg, user_id=777)
        cat, _ = classify_message(msg_other, bot_user_id=12345, allow_replies=False)
        self.assertEqual(cat, CATEGORY_EXCHANGE, "Should accept complete ad even if accidental reply")

    def test_discussion_under_ad_rejected_even_with_crypto_keywords(self):
        other_user_msg = self._create_mock_reply(user_id=88888, message_id=200)

        discussion_samples = [
            "Написал в ЛС по поводу USDT",
            "Куплю твой USDT по 80",
            "Ответь в личку по поводу TON",
            "Актуально? Куплю 100 USDT"
        ]
        for sample in discussion_samples:
            msg = self._create_mock_message(text=sample, reply_to=other_user_msg, user_id=777)
            cat, reason = classify_message(msg, bot_user_id=12345, allow_replies=False)
            self.assertEqual(cat, CATEGORY_CHAT, f"Should reject discussion comment: {sample}")
            self.assertIn("личные сообщения", reason)

    def test_optional_replies_mode(self):
        # When allow_replies=True
        replied_msg = self._create_mock_reply(user_id=99999)
        msg = self._create_mock_message(text="Написал в ЛС", reply_to=replied_msg, user_id=11111)
        cat, _ = classify_message(msg, bot_user_id=12345, allow_replies=True)
        self.assertEqual(cat, CATEGORY_EXCHANGE_REPLY)


class TestCurrencyBotRateMessage(unittest.TestCase):
    def test_recreate_pinned_rate_immediately_when_deleted(self):
        from currency_bot import CurrencyBot

        bot_instance = MagicMock(spec=CurrencyBot)
        bot_instance.config = {
            'channel_id': -100123456,
            'topic_id': 111
        }
        bot_instance.bot_message_id = 999999  # Old message ID

        mock_bot = MagicMock()
        # edit_message_text fails because message was deleted in Telegram
        mock_bot.edit_message_text.side_effect = Exception("Bad Request: message to edit not found")
        
        # New message created on replacement
        new_sent_msg = MagicMock()
        new_sent_msg.message_id = 1000001
        mock_bot.send_message.return_value = new_sent_msg

        # Bind methods to our mock instance
        bot_instance._send_and_pin_rate_message = CurrencyBot._send_and_pin_rate_message.__get__(bot_instance)
        bot_instance.update_pinned_rate_message = CurrencyBot.update_pinned_rate_message.__get__(bot_instance)

        bot_instance.update_pinned_rate_message(mock_bot, "💵 USDt = 82")

        # Verify old message was attempted
        mock_bot.edit_message_text.assert_called_once()
        # Verify new message was immediately sent and pinned
        mock_bot.send_message.assert_called_once()
        mock_bot.pin_chat_message.assert_called_once_with(-100123456, 1000001)
        self.assertEqual(bot_instance.bot_message_id, 1000001)


def _create_moderation_update(
    config,
    text="Продам 500 USDT по 95",
    user_id=22222,
    username=None,
    full_name=None,
    msg_id=101,
    is_sticker=False,
    chat_id=None,
    thread_id=None,
    reply_to=None,
    args=None,
    entities=None
):
    target_chat_id = config.target_group_id if chat_id is None else chat_id
    target_thread_id = config.target_thread_id if thread_id is None and chat_id is None else thread_id

    msg = MagicMock()
    msg.text = None if is_sticker else text
    msg.caption = None
    msg.sticker = MagicMock() if is_sticker else None
    msg.animation = None
    msg.voice = None
    msg.video_note = None
    msg.video = None
    msg.audio = None
    msg.document = None
    msg.photo = []
    msg.reply_to_message = reply_to
    msg.entities = entities if entities is not None else []
    msg.new_chat_members = None
    msg.left_chat_member = None
    msg.pinned_message = None
    msg.new_chat_title = None
    msg.new_chat_photo = None
    msg.delete_chat_photo = None
    msg.group_chat_created = None
    msg.supergroup_chat_created = None
    msg.channel_chat_created = None
    msg.forum_topic_created = None
    msg.forum_topic_closed = None
    msg.forum_topic_reopened = None
    msg.forum_topic_edited = None
    msg.chat_id = target_chat_id
    msg.chat = MagicMock()
    msg.chat.id = target_chat_id
    msg.message_thread_id = target_thread_id
    msg.message_id = msg_id
    reply_msg = MagicMock()
    reply_msg.message_id = msg_id + 1000
    msg.reply_text.return_value = reply_msg

    user = MagicMock()
    user.id = user_id
    user.username = username if username is not None else f"user_{user_id}"
    user.full_name = full_name if full_name is not None else f"User {user_id}"
    user.is_bot = False
    msg.from_user = user

    update = MagicMock()
    update.effective_message = msg
    update.effective_user = user

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.id = 999999
    context.args = args if args is not None else []
    return update, context, msg


class TestRateLimitWarning(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.temp_dir.name, "moderation_state.json")
        self.storage = ModerationStorage(state_file=self.state_file)
        self.config = ModerationConfig()
        self.config.enabled = True
        self.config.target_group_id = -1001254390647
        self.config.target_thread_id = 293686
        self.config.max_active_ads_per_user = 2
        self.config.whitelist_users = []
        self.manager = ModerationManager(config=self.config, storage=self.storage)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_update(self, text="Продам 500 USDT по 95", user_id=22222, msg_id=101, is_sticker=False):
        return _create_moderation_update(
            self.config,
            text=text,
            user_id=user_id,
            msg_id=msg_id,
            is_sticker=is_sticker
        )

    def test_format_wait_duration(self):
        self.assertEqual(format_wait_duration(20), "1 мин")
        self.assertEqual(format_wait_duration(61), "2 мин")
        self.assertEqual(format_wait_duration(3600), "1 ч")
        self.assertEqual(format_wait_duration(3661), "1 ч 2 мин")
        self.assertEqual(format_wait_duration(5 * 3600 + 12 * 60), "5 ч 12 мин")

    def test_get_next_slot_wait_seconds(self):
        now = 1_700_000_000.0
        # Under limit (1/2) -> 0.0
        self.storage.register_ad(22222, 1, now - 3600, "ad1")
        self.assertEqual(self.storage.get_next_slot_wait_seconds(22222, 2, now=now), 0.0)

        # At limit (2/2) -> oldest active ad expires in 24h - 3600s
        self.storage.register_ad(22222, 2, now - 100, "ad2")
        wait_at_limit = self.storage.get_next_slot_wait_seconds(22222, 2, now=now)
        self.assertAlmostEqual(wait_at_limit, 86400 - 3600, places=3)

        # Above limit (3/2) -> timestamps[-2] determines when user drops below max_ads
        self.storage.register_ad(22222, 3, now - 50, "ad3")
        wait_above_limit = self.storage.get_next_slot_wait_seconds(22222, 2, now=now)
        self.assertAlmostEqual(wait_above_limit, 86400 - 100, places=3)

    def test_rate_limit_warning_shows_wait_time_and_counter_note(self):
        now = time.time()
        # Oldest ad posted ~18h 48m ago -> ~5h 12m remaining
        self.storage.register_ad(22222, 10, now - (18 * 3600 + 48 * 60), "Продам 100 USDT")
        self.storage.register_ad(22222, 11, now - 1800, "Продам 200 USDT")

        update, context, msg = self._create_update(text="Продам 300 USDT", msg_id=12)
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(update, context)

        msg.reply_text.assert_called_once()
        warning_text = msg.reply_text.call_args[0][0]
        self.assertIn("через 5 ч 12 мин", warning_text)
        self.assertIn("Удаление предыдущих сообщений не сбрасывает суточный счётчик", warning_text)
        self.assertNotIn("..", warning_text)
        mock_del.assert_called_once()

    def test_non_limit_violation_omits_counter_note(self):
        update, context, msg = self._create_update(msg_id=13, is_sticker=True)
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(update, context)

        msg.reply_text.assert_called_once()
        warning_text = msg.reply_text.call_args[0][0]
        self.assertNotIn("не сбрасывает суточный счётчик", warning_text)
        mock_del.assert_called_once()

        # Also test casual chat violation
        update_chat, context_chat, msg_chat = self._create_update(text="Привет всем!", msg_id=14)
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del_chat, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(update_chat, context_chat)

        msg_chat.reply_text.assert_called_once()
        chat_warning_text = msg_chat.reply_text.call_args[0][0]
        self.assertNotIn("не сбрасывает суточный счётчик", chat_warning_text)
        mock_del_chat.assert_called_once()


class TestAdminLimitCommands(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.temp_dir.name, "moderation_state.json")
        self.storage = ModerationStorage(state_file=self.state_file)
        self.config = ModerationConfig()
        self.config.enabled = True
        self.config.target_group_id = -1001254390647
        self.config.target_thread_id = 293686
        self.config.max_active_ads_per_user = 2
        self.config.whitelist_users = [100001]
        self.manager = ModerationManager(config=self.config, storage=self.storage)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_reply_message(self, user_id=33333, username="alice", full_name="Alice", msg_id=500, is_topic_root=False):
        reply = MagicMock()
        reply.message_id = msg_id
        reply.forum_topic_created = MagicMock() if is_topic_root else None
        reply.from_user = MagicMock()
        reply.from_user.id = user_id
        reply.from_user.username = username
        reply.from_user.full_name = full_name
        reply.from_user.is_bot = False
        return reply

    def test_reset_user_ads_allows_immediate_repost(self):
        now = time.time()
        self.storage.register_ad(33333, 1, now - 1000, "Продам 100 USDT")
        self.storage.register_ad(33333, 2, now - 500, "Продам 200 USDT")

        cleared = self.storage.reset_user_ads(33333)
        self.assertEqual(cleared, 2)

        update, context, msg = _create_moderation_update(self.config, text="Продам 300 USDT", user_id=33333, msg_id=3)
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(update, context)

        msg.reply_text.assert_not_called()
        mock_del.assert_not_called()
        self.assertEqual(len(self.storage.get_user_recent_ads(33333)), 1)

    def test_bonus_slots_at_limit_and_from_zero(self):
        # Case 1: User already at 2/2 limit gets +1 bonus slot
        now = time.time()
        self.storage.register_ad(33333, 1, now - 1000, "Продам 100 USDT")
        self.storage.register_ad(33333, 2, now - 500, "Продам 200 USDT")
        self.assertEqual(self.storage.add_bonus_slots(33333, 1), 1)

        # 3rd ad uses bonus slot without modifying user_ads
        u3, ctx3, msg3 = _create_moderation_update(self.config, text="Продам 300 USDT", user_id=33333, msg_id=3)
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del3, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(u3, ctx3)

        msg3.reply_text.assert_not_called()
        mock_del3.assert_not_called()
        self.assertEqual(self.storage.get_bonus_slots(33333), 0)
        self.assertEqual(len(self.storage.get_user_recent_ads(33333)), 2)

        # 4th ad is blocked with original wait timer
        u4, ctx4, msg4 = _create_moderation_update(self.config, text="Продам 400 USDT", user_id=33333, msg_id=4)
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del4, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(u4, ctx4)

        msg4.reply_text.assert_called_once()
        self.assertIn("через 23 ч 4", msg4.reply_text.call_args[0][0])
        mock_del4.assert_called_once()

        # Case 2: User at 0/2 gets +1 bonus slot -> 3 ads allowed, 4th blocked
        self.assertEqual(self.storage.add_bonus_slots(44444, 1), 1)
        for idx, msg_id in enumerate([10, 11, 12], start=1):
            u, ctx, msg = _create_moderation_update(
                self.config,
                text=f"Куплю {idx * 100} USDT",
                user_id=44444,
                msg_id=msg_id
            )
            with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
                 patch.object(self.manager, "send_log_to_channel"):
                self.manager.handle_message(u, ctx)
            msg.reply_text.assert_not_called()
            mock_del.assert_not_called()

        u_block, ctx_block, msg_block = _create_moderation_update(
            self.config, text="Куплю 400 USDT", user_id=44444, msg_id=13
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del_block, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(u_block, ctx_block)
        msg_block.reply_text.assert_called_once()
        mock_del_block.assert_called_once()

    def test_record_user_and_resolve_username(self):
        self.storage.record_user(55555, "@CryptoTrader", "Crypto Trader")
        resolved = self.storage.resolve_username("cryptotrader")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["user_id"], 55555)

        # Username change replaces stale key
        self.storage.record_user(55555, "NewHandle", "Crypto Trader")
        self.assertIsNone(self.storage.resolve_username("@cryptotrader"))
        self.assertEqual(self.storage.resolve_username("@newhandle")["user_id"], 55555)

    def test_admin_commands_by_reply_and_topic_cleanup(self):
        self.storage.register_ad(33333, 1, time.time() - 100, "Продам 100 USDT")
        reply = self._create_reply_message(user_id=33333, username="alice", full_name="Alice")

        # /add_limit 2 in reply inside topic -> adds +2 and schedules 15s cleanup
        u_add, ctx_add, msg_add = _create_moderation_update(
            self.config,
            text="/add_limit 2",
            user_id=100001,
            msg_id=200,
            reply_to=reply,
            args=["2"]
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_add_limit(u_add, ctx_add)

        self.assertEqual(self.storage.get_bonus_slots(33333), 2)
        self.assertIn("+2", msg_add.reply_text.call_args[0][0])
        mock_del.assert_called_once_with(
            ctx_add.bot,
            self.config.target_group_id,
            200,
            1200,
            15
        )

        # /reset_limit in reply inside topic -> clears ads and schedules 15s cleanup
        u_rst, ctx_rst, msg_rst = _create_moderation_update(
            self.config,
            text="/reset_limit",
            user_id=100001,
            msg_id=201,
            reply_to=reply,
            args=[]
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del_rst, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_reset_limit(u_rst, ctx_rst)

        self.assertEqual(self.storage.get_user_recent_ads(33333), [])
        self.assertIn("сброшен", msg_rst.reply_text.call_args[0][0])
        mock_del_rst.assert_called_once_with(
            ctx_rst.bot,
            self.config.target_group_id,
            201,
            1201,
            15
        )

    def test_topic_root_reply_ignored_and_username_resolved(self):
        # Message in forum topic automatically carries topic root reply_to_message
        topic_root = self._create_reply_message(
            user_id=777777,
            username="topic_creator",
            full_name="Topic Creator",
            msg_id=self.config.target_thread_id,
            is_topic_root=True
        )
        self.storage.record_user(66666, "bob_ex", "Bob")
        self.storage.register_ad(66666, 50, time.time() - 50, "Продам 500 USDT")

        u, ctx, msg = _create_moderation_update(
            self.config,
            text="/reset_limit @bob_ex",
            user_id=100001,
            msg_id=202,
            reply_to=topic_root,
            args=["@bob_ex"]
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_reset_limit(u, ctx)

        self.assertEqual(self.storage.get_user_recent_ads(66666), [])
        self.assertEqual(len(self.storage.get_user_recent_ads(777777)), 0)
        self.assertIn("66666", msg.reply_text.call_args[0][0])
        mock_del.assert_called_once()

        # Fallback users.json lookup in DM (no delayed deletion)
        fallback_users = {"77777": {"username": "dm_user"}}
        self.storage.register_ad(77777, 51, time.time() - 50, "Куплю 100 USDT")
        u_dm, ctx_dm, msg_dm = _create_moderation_update(
            self.config,
            text="/reset_limit @dm_user",
            user_id=100001,
            msg_id=203,
            chat_id=100001,
            thread_id=None,
            args=["@dm_user"]
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del_dm, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_reset_limit(u_dm, ctx_dm, fallback_users=fallback_users)

        self.assertEqual(self.storage.get_user_recent_ads(77777), [])
        self.assertIn("77777", msg_dm.reply_text.call_args[0][0])
        mock_del_dm.assert_not_called()

    def test_numeric_id_text_mention_and_unknown_username_in_dm(self):
        # Numeric user_id from DM
        u_id, ctx_id, msg_id_reply = _create_moderation_update(
            self.config,
            text="/add_limit 88888 3",
            user_id=100001,
            msg_id=301,
            chat_id=100001,
            thread_id=None,
            args=["88888", "3"]
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del_id, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_add_limit(u_id, ctx_id)
        self.assertEqual(self.storage.get_bonus_slots(88888), 3)
        mock_del_id.assert_not_called()

        # text_mention entity for user without @username
        mentioned_user = MagicMock()
        mentioned_user.id = 88889
        mentioned_user.username = None
        mentioned_user.full_name = "Ivan Petrov"
        mention_entity = MagicMock()
        mention_entity.type = "text_mention"
        mention_entity.user = mentioned_user
        mention_entity.offset = 11
        mention_entity.length = 11

        u_mention, ctx_mention, msg_mention = _create_moderation_update(
            self.config,
            text="/add_limit Ivan Petrov 2",
            user_id=100001,
            msg_id=302,
            chat_id=100001,
            thread_id=None,
            args=["Ivan", "Petrov", "2"],
            entities=[mention_entity]
        )
        with patch.object(self.manager, "schedule_delayed_deletion"), \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_add_limit(u_mention, ctx_mention)
        self.assertEqual(self.storage.get_bonus_slots(88889), 2)
        self.assertIn("Ivan Petrov", msg_mention.reply_text.call_args[0][0])

        # Unknown @username -> informative Russian error
        u_unk, ctx_unk, msg_unk = _create_moderation_update(
            self.config,
            text="/reset_limit @nobody_here",
            user_id=100001,
            msg_id=303,
            chat_id=100001,
            thread_id=None,
            args=["@nobody_here"]
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del_unk, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_reset_limit(u_unk, ctx_unk)
        err_text = msg_unk.reply_text.call_args[0][0]
        self.assertIn("Не удалось найти пользователя", err_text)
        self.assertIn("user_id", err_text)
        mock_del_unk.assert_not_called()


class TestAdvertisersSystem(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.temp_dir.name, "moderation_state.json")
        self.storage = ModerationStorage(state_file=self.state_file)
        self.config = ModerationConfig()
        self.config.enabled = True
        self.config.target_group_id = -1001234567890
        self.config.target_thread_id = 42
        self.config.whitelist_users = [100001]
        self.manager = ModerationManager(config=self.config, storage=self.storage)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_add_by_username_auto_binds_user_id_and_bypasses_link_filter(self):
        from datetime import datetime, timezone
        now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
        adv = self.storage.add_advertiser(username="@Hermes_Promo", days=30, note="Hermes, 30 USDT", now=now)
        self.assertIsNone(adv["user_id"])
        self.assertEqual(adv["username"], "hermes_promo")
        self.assertEqual(adv["status"], "active")

        # Post with invite link in Exchange topic should be allowed & bind user_id
        u, ctx, msg = _create_moderation_update(
            self.config,
            text="Заходите в наш канал https://t.me/+secretInvite123",
            user_id=555001,
            username="Hermes_Promo",
            msg_id=901,
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
             patch.object(self.manager, "send_log_to_channel") as mock_log:
            self.manager.handle_message(u, ctx)

        mock_del.assert_not_called()
        msg.reply_text.assert_not_called()
        mock_log.assert_called_once()
        self.assertEqual(mock_log.call_args[1]["category"], "ADVERTISER")

        # user_id is now bound permanently, so even after username change they remain matched
        updated = self.storage.get_advertiser(adv["id"])
        self.assertEqual(updated["user_id"], 555001)
        active_after_rename = self.storage.find_active_advertiser(555001, username="new_nick")
        self.assertIsNotNone(active_after_rename)
        self.assertEqual(active_after_rename["username"], "new_nick")

    def test_paused_and_expired_advertiser_blocked_by_antispam(self):
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
        adv = self.storage.add_advertiser(user_id=555002, days=7, note="Test", now=now)
        self.storage.toggle_advertiser_status(adv["id"], now=now)
        self.assertEqual(self.storage.get_advertiser(adv["id"])["status"], "paused")

        # Paused advertiser posting invite link gets moderated like regular user
        u, ctx, msg = _create_moderation_update(
            self.config,
            text="Подписывайтесь https://t.me/+invite999",
            user_id=555002,
            msg_id=902,
        )
        with patch.object(self.manager, "schedule_delayed_deletion") as mock_del, \
             patch.object(self.manager, "send_log_to_channel"):
            self.manager.handle_message(u, ctx)

        mock_del.assert_called_once()
        msg.reply_text.assert_called_once()

        # Re-activate and test expiration
        self.storage.toggle_advertiser_status(adv["id"], now=now)
        self.assertIsNone(self.storage.find_active_advertiser(555002, now=now + timedelta(days=8)))

    def test_expiration_warnings_auto_pause_and_extend(self):
        from datetime import datetime, timedelta, timezone
        from moderation.advertisers_ui import AdvertisersUI

        base = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        adv = self.storage.add_advertiser(username="promo_user", days=10, note="10d pack", now=base)
        ui = AdvertisersUI(storage=self.storage, admin_ids=[100001])
        bot = MagicMock()

        # Day 5: no notifications yet
        res_early = ui.check_and_notify_expirations(bot, now=base + timedelta(days=5))
        self.assertEqual(res_early["warn_3d"], [])
        self.assertEqual(res_early["expired"], [])
        bot.send_message.assert_not_called()

        # Day 8 (2 days left): 3-day warning sent once
        res_warn = ui.check_and_notify_expirations(bot, now=base + timedelta(days=8))
        self.assertEqual(len(res_warn["warn_3d"]), 1)
        self.assertEqual(bot.send_message.call_count, 1)
        self.assertIn("Через 3 дня", bot.send_message.call_args[1]["text"])

        # Repeat check on Day 8: not sent again
        res_warn_repeat = ui.check_and_notify_expirations(bot, now=base + timedelta(days=8, hours=1))
        self.assertEqual(res_warn_repeat["warn_3d"], [])
        self.assertEqual(bot.send_message.call_count, 1)

        # Day 10: expired -> auto-paused + expiration notification sent
        res_exp = ui.check_and_notify_expirations(bot, now=base + timedelta(days=10))
        self.assertEqual(len(res_exp["expired"]), 1)
        self.assertEqual(self.storage.get_advertiser(adv["id"])["status"], "paused")
        self.assertEqual(bot.send_message.call_count, 2)
        self.assertIn("истёк", bot.send_message.call_args[1]["text"])

        # Extending reactivates and resets notified_3d
        extended = self.storage.extend_advertiser(adv["id"], days=30, now=base + timedelta(days=10))
        self.assertEqual(extended["status"], "active")
        self.assertFalse(extended["notified_3d"])


class TestAnnounceUI(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.temp_dir.name, "moderation_state.json")
        self.storage = ModerationStorage(state_file=self.state_file)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parse_topic_input_variants(self):
        from moderation.announce_ui import parse_topic_input

        self.assertEqual(parse_topic_input("55"), (55, None, None))
        self.assertEqual(parse_topic_input("55 Новости"), (55, "Новости", None))
        self.assertEqual(
            parse_topic_input("https://t.me/c/1234567890/77"),
            (77, None, None),
        )
        self.assertEqual(
            parse_topic_input("https://t.me/c/1234567890/77/999 Анонсы"),
            (77, "Анонсы", None),
        )
        self.assertEqual(
            parse_topic_input("https://t.me/my_crypto_group/12/345"),
            (12, None, None),
        )
        tid, _, err = parse_topic_input("not_a_topic")
        self.assertIsNone(tid)
        self.assertIsNotNone(err)

    def test_saved_topics_and_confirm_publish_with_pin(self):
        from moderation.announce_ui import AnnounceUI, CONFIRM_POST, ConversationHandler

        self.storage.save_topic(77, "Новости")
        self.assertEqual(self.storage.get_saved_topics(), {77: "Новости"})

        log_mock = MagicMock()
        ui = AnnounceUI(
            storage=self.storage,
            target_chat_id=-1001234567890,
            exchange_topic_id=42,
            admin_ids=[100001],
            log_callback=log_mock,
        )

        # Simulate step 3: confirm & publish with pin
        update = MagicMock()
        update.effective_user.id = 100001
        update.effective_user.full_name = "Admin"
        update.effective_user.username = "admin"
        update.effective_chat.type = "private"
        update.callback_query.data = "post:send:1"

        context = MagicMock()
        context.user_data = {
            "post_draft": {
                "thread_id": 77,
                "topic_label": "📌 Новости (#77)",
                "from_chat_id": 100001,
                "src_message_id": 500,
                "preview_text": "Важный анонс!",
            }
        }
        copied_result = MagicMock()
        copied_result.message_id = 888
        context.bot.copy_message.return_value = copied_result

        state = ui.confirm_send(update, context)
        self.assertEqual(state, ConversationHandler.END)
        context.bot.copy_message.assert_called_once_with(
            chat_id=-1001234567890,
            from_chat_id=100001,
            message_id=500,
            message_thread_id=77,
        )
        context.bot.pin_chat_message.assert_called_once_with(
            chat_id=-1001234567890,
            message_id=888,
        )
        log_mock.assert_called_once()


if __name__ == '__main__':
    unittest.main()
