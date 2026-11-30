# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased] - 2026-10-26

### Added
- **Admin Announcements on Behalf of Bot (`/post`)**:
  - Added admin DM wizard `/post` (`moderation/announce_ui.py`) allowing admins to publish formatted text or media announcements on behalf of the bot into any forum topic (`Общее`, `Обмен`, saved custom topics, or any topic by ID / Telegram message link).
  - Added preview/confirmation step with `[✅ Отправить]`, `[📌 Отправить и закрепить]`, and `[❌ Отмена]`, saved topic persistence in `ModerationStorage`, log-channel audit (`📣 [АДМИН: АНОНС ОТ БОТА]`), and `/help` documentation.
- **Advertisers Management System (`/ads`)**:
  - Added dedicated `advertisers` list in `ModerationStorage` (`data/moderation_state.json`) with thread-safe persistence (`RLock`), supporting flexible registration by `@username`, `user_id`, or both, expiration date (or permanent), `active`/`paused` status, `notified_3d` flag, and optional note.
  - Added automatic `user_id` binding on an advertiser's first message in the moderated topic when registered by `@username`, so username changes do not revoke access.
  - Integrated active advertiser check into `ModerationManager.handle_message` (separate from `ADMINS` / moderator privileges) with `📢 [РЕКЛАМОДАТЕЛЬ]` log-channel reporting.
  - Added admin DM interface `/ads` (`moderation/advertisers_ui.py`) with inline list, advertiser cards (pause/activate, +7/+14/+30d extension, delete), and 3-step `ConversationHandler` wizard for adding new advertisers.
  - Added hourly background expiration checker sending 3-day warnings and auto-pause expiration notifications with quick action buttons to admins in DM.
  - Added unit tests in `tests/test_moderation.py` covering auto-binding, pause/expiration enforcement, notifications, and subscription extension.
- **Rate-Limit Countdown & Admin Limit Controls**:
  - Added exact remaining wait time calculation (`get_next_slot_wait_seconds`, `format_wait_duration`) to rate-limit warnings so users know when their next ad slot opens.
  - Clarified in rate-limit warning messages that deleting previous announcements does not reset the 24-hour counter.
  - Added admin-only commands `/reset_limit` (clears a user's 24h ad counter) and `/add_limit` (grants 1–10 one-off bonus ad slots without altering the 24h schedule), supporting reply, `@username` (via cached `user_directory` and `users.json`), `text_mention`, and numeric `user_id`, with channel logging and 15-second auto-cleanup in the Exchange topic.
  - Added unit tests in `tests/test_moderation.py` covering wait-time calculation, warning text rules, bonus slot consumption, and admin target resolution.
- **Cyrillic & Slang Crypto Recognition**:
  - Expanded `RE_CRYPTO` in `moderation/classifier.py` with Cyrillic transliterations and slang for top 10-20 cryptocurrencies:
    - USDT / Stables: `юсдт`, `усдт`, `тизер`, `юсдс`, `усдс`, `ст[еэ]йбл`
    - BTC: `бтц`, `бтк`, `биток`, `сатоши`
    - ETH: `кефир`, `эфириум`, `етх`, `итх`
    - TON: `тон`, `грам`, `ноткоин`
    - Top alts: `солана/сол`, `рипл/хрп`, `бнб`, `лайт/лтц`, `трон/трх`, `доги`, `авакс`, `кардано`, `полкадот`
    - Fiat: `юсд`, `усд`, `зелень`
  - Fixed false-positive deletion of legitimate exchange ads written in Russian without switching keyboard layouts (e.g. `100 юсдт`, `100юсдт`, `0.5бтц`, `2кефира`, `500тон`).
  - Added unit test cases to `tests/test_moderation.py`.
- **Exchange Topic Moderation**:
  - Automatic moderation specifically for the target exchange topic (`TARGET_GROUP_ID` & `TARGET_THREAD_ID`).
  - Strict text classification (`EXCHANGE`, `SPAM`, `CHAT`).
  - All non-exchange messages and replies are prohibited from the topic, redirecting users to DM or main chat.
  - Limit of **2 active ads per user in 24 hours** (`MAX_ACTIVE_ADS_PER_USER=2`).
  - **Live Log Channel**: Option to stream all moderation events directly into a private Telegram channel (`MODERATION_LOG_CHANNEL_ID`).
  - Forbidden media filtering (stickers, GIFs, voice, video notes, photos, videos, files).
  - Warning reply on violation with reason and explanation.
  - Delayed automatic deletion of both violating message and warning reply (default: 60s).
  - One-time welcome announcement with topic rules (`WELCOME_MESSAGE_ENABLED`).
  - State tracking in `data/moderation_state.json`.
  - Comprehensive unit test suite in `tests/test_moderation.py`.

### Fixed
- **Moderation False Positives**:
  - Excluded forum topic creation service messages (`forum_topic_created` / `message_thread_id`), replies to the bot (pinned rates / welcome rules), and user self-replies from being treated as forbidden participant replies.
  - Allowed valid standalone exchange announcements (e.g. "Продам 180 usdt по 82 на карту") even if a reply reference is present, while strictly filtering direct discussions and negotiations directed at other users.
  - Added support for major exchange currencies (USD, EUR, $, €) alongside cryptocurrencies in topic moderation.
  - Replaced strict word boundaries `\b` with letter lookarounds `(?<![a-zA-Zа-яА-ЯёЁ])` and `(?![a-zA-Zа-яА-ЯёЁ])`, fixing false positive deletions of announcements with amounts attached to currency symbols (e.g. "350usd", "1000usdt", "0.5btc", "500$").
- **Rate Message Pinning**:
  - Implemented case-insensitive error detection for missing/deleted Telegram messages (`message to edit not found`).
  - Added immediate re-creation and pinning of the rate message upon detecting deletion, eliminating the 10-minute delay.
  - Added lookup for existing pinned bot message on startup to prevent duplicates.
- **Log Rotation & Lifecycle Events**:
  - Configured `RotatingFileHandler` for `logs/currency_bot.log` and `logs/moderation.log` (5 MB max per file, 3 backup archives) to prevent unlimited disk growth.
  - Added startup and shutdown banner logging with PID, git commit hash, and active configuration summary to both file logs and stdout/journalctl.
  - Added live startup (`🚀 [СИСТЕМА: ЗАПУСК БОТА]`) and shutdown (`🛑 [СИСТЕМА: ОСТАНОВКА БОТА]`) notifications directly to the Telegram moderation log channel.
- **Auto-Deployment**:
  - Added `scripts/auto_deploy.sh` for automated git-based deployments via cron or systemd on Debian/Linux servers.
- **Rate Delta Recovery & History Persistence**:
  - Persisted 24-hour rate history across bot restarts in `data/rates_history.json`.
  - Implemented cold-start delta calculation using Rapira 24h candle history (open price from 00:00) and CoinGecko `include_24hr_change=true`, ensuring the daily change line (`📈 DD.MM: +/-X.XX% (Rap) | +/-Y.YY% (CG)`) is always displayed right after a restart.
  - Added unit test suite in `tests/test_rates.py`.
