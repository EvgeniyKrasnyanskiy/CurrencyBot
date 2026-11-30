"""
Storage and state management for Exchange topic moderation.
Tracks user ads history (up to N ads per 24h) and welcome message status.
"""
import os
import json
import time
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional

logger = logging.getLogger(__name__)

STATE_FILE = os.path.join("data", "moderation_state.json")


def _utc_now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_iso_utc(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _normalize_username(username: Optional[str]) -> Optional[str]:
    if not username:
        return None
    clean = username.lstrip("@").strip().lower()
    return clean or None


class ModerationStorage:
    def __init__(self, state_file: str = STATE_FILE):
        self.state_file = state_file
        self._lock = threading.RLock()
        self.state: Dict[str, Any] = {
            "welcome_sent": False,
            "welcome_message_id": None,
            "user_ads": {},  # {user_id_str: [{"message_id": int, "timestamp": float, "text": str}]}
            "known_ad_message_ids": [],  # list of message_ids of valid ads
            "bonus_slots": {},  # {user_id_str: int} extra one-off ad slots granted by admins
            "user_directory": {},  # {username_lower: {"user_id": int, "username": str, "full_name": str}}
            "advertisers": [],  # list of advertiser dicts
            "advertiser_next_id": 1,
            "saved_topics": {},  # {thread_id_str: title}
        }
        self.load()

    def load(self):
        """Load moderation state from JSON file."""
        with self._lock:
            if not os.path.exists(self.state_file):
                return
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.state.update(data)
                    if not isinstance(self.state.get("user_ads"), dict):
                        self.state["user_ads"] = {}
                    if not isinstance(self.state.get("known_ad_message_ids"), list):
                        self.state["known_ad_message_ids"] = []
                    if not isinstance(self.state.get("bonus_slots"), dict):
                        self.state["bonus_slots"] = {}
                    if not isinstance(self.state.get("user_directory"), dict):
                        self.state["user_directory"] = {}
                    if not isinstance(self.state.get("advertisers"), list):
                        self.state["advertisers"] = []
                    if not isinstance(self.state.get("saved_topics"), dict):
                        self.state["saved_topics"] = {}
                    max_id = max(
                        (int(item.get("id", 0)) for item in self.state["advertisers"] if isinstance(item, dict)),
                        default=0,
                    )
                    next_id = self.state.get("advertiser_next_id", 1)
                    if not isinstance(next_id, int) or next_id <= max_id:
                        self.state["advertiser_next_id"] = max_id + 1
                    # Ensure user_ads entries are lists
                    for uid, ads in list(self.state.get("user_ads", {}).items()):
                        if isinstance(ads, dict):
                            self.state["user_ads"][uid] = [ads]
            except Exception as e:
                logger.error(f"Error loading moderation state: {e}")

    def save(self):
        """Persist state to JSON file."""
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
                with open(self.state_file, "w", encoding="utf-8") as f:
                    json.dump(self.state, f, indent=4, ensure_ascii=False)
            except Exception as e:
                logger.error(f"Error saving moderation state: {e}")

    # --- Welcome Message ---
    def is_welcome_sent(self) -> bool:
        return bool(self.state.get("welcome_sent", False))

    def mark_welcome_sent(self, message_id: int):
        self.state["welcome_sent"] = True
        self.state["welcome_message_id"] = message_id
        self.save()

    # --- Ads Tracking (per 24 hours) ---
    def get_user_recent_ads(self, user_id: int, window_seconds: int = 86400) -> List[Dict[str, Any]]:
        """Get ads posted by user in the last window_seconds (default 24h)."""
        uid_str = str(user_id)
        ads = self.state["user_ads"].get(uid_str, [])
        now = time.time()
        # Filter active ads within window
        valid_ads = [ad for ad in ads if now - ad.get("timestamp", 0) < window_seconds]
        if len(valid_ads) != len(ads):
            self.state["user_ads"][uid_str] = valid_ads
            self.save()
        return valid_ads

    def get_next_slot_wait_seconds(
        self,
        user_id: int,
        max_ads: int,
        window_seconds: int = 86400,
        now: Optional[float] = None
    ) -> float:
        """Return seconds remaining until the user's oldest counted ad expires from the window."""
        if max_ads <= 0:
            return 0.0

        if now is None:
            current_time = time.time()
            valid_ads = self.get_user_recent_ads(user_id, window_seconds)
        else:
            current_time = now
            uid_str = str(user_id)
            ads = self.state["user_ads"].get(uid_str, [])
            valid_ads = [ad for ad in ads if current_time - ad.get("timestamp", 0) < window_seconds]

        if len(valid_ads) < max_ads:
            return 0.0

        timestamps = sorted(ad.get("timestamp", 0) for ad in valid_ads)
        release_ts = timestamps[-max_ads] + window_seconds
        return max(0.0, release_ts - current_time)

    def register_known_ad_id(self, message_id: int, save: bool = True):
        """Record message_id of an approved ad without affecting user rate-limit history."""
        known_ids = self.state.setdefault("known_ad_message_ids", [])
        if message_id not in known_ids:
            known_ids.append(message_id)
            if len(known_ids) > 1000:
                self.state["known_ad_message_ids"] = known_ids[-1000:]
            if save:
                self.save()

    def register_ad(self, user_id: int, message_id: int, timestamp: float, text: str):
        """Register a valid exchange ad for user."""
        uid_str = str(user_id)
        if uid_str not in self.state["user_ads"]:
            self.state["user_ads"][uid_str] = []

        new_entry = {
            "message_id": message_id,
            "timestamp": timestamp,
            "text": text[:200]
        }
        self.state["user_ads"][uid_str].append(new_entry)

        self.register_known_ad_id(message_id, save=False)
        self.save()

    def update_ad_text(self, user_id: int, message_id: int, new_text: str):
        """Update existing ad text upon user edit."""
        uid_str = str(user_id)
        ads = self.state["user_ads"].get(uid_str, [])
        updated = False
        for ad in ads:
            if ad.get("message_id") == message_id:
                ad["text"] = new_text[:200]
                updated = True
                break
        if updated:
            self.save()

    # --- User Directory & Admin Limit Controls ---
    def record_user(self, user_id: int, username: Optional[str] = None, full_name: Optional[str] = None):
        """Cache user's latest username for admin lookup via @username."""
        if not username:
            return
        clean_username = username.lstrip("@").strip()
        uname_key = clean_username.lower()
        if not uname_key:
            return

        directory = self.state.setdefault("user_directory", {})
        desired = {
            "user_id": user_id,
            "username": clean_username,
            "full_name": full_name or ""
        }
        stale_keys = [
            key for key, entry in directory.items()
            if isinstance(entry, dict) and entry.get("user_id") == user_id and key != uname_key
        ]
        if directory.get(uname_key) == desired and not stale_keys:
            return

        for key in stale_keys:
            directory.pop(key, None)
        directory[uname_key] = desired
        self.save()

    def resolve_username(self, username: str) -> Optional[Dict[str, Any]]:
        """Look up cached user info by @username (case-insensitive)."""
        uname_key = username.lstrip("@").strip().lower()
        if not uname_key:
            return None
        entry = self.state.get("user_directory", {}).get(uname_key)
        return entry if isinstance(entry, dict) else None

    def get_bonus_slots(self, user_id: int) -> int:
        """Get remaining one-off bonus ad slots for user."""
        raw = self.state.get("bonus_slots", {}).get(str(user_id), 0)
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return 0

    def add_bonus_slots(self, user_id: int, count: int = 1) -> int:
        """Grant additional one-off ad slots to user and return new total."""
        if count < 1:
            raise ValueError("count must be at least 1")
        uid_str = str(user_id)
        bonus_map = self.state.setdefault("bonus_slots", {})
        new_total = self.get_bonus_slots(user_id) + count
        bonus_map[uid_str] = new_total
        self.save()
        return new_total

    def consume_bonus_slot(self, user_id: int) -> bool:
        """Consume one bonus ad slot if available."""
        current = self.get_bonus_slots(user_id)
        if current <= 0:
            return False
        uid_str = str(user_id)
        bonus_map = self.state.setdefault("bonus_slots", {})
        remaining = current - 1
        if remaining > 0:
            bonus_map[uid_str] = remaining
        else:
            bonus_map.pop(uid_str, None)
        self.save()
        return True

    def reset_user_ads(self, user_id: int) -> int:
        """Clear user's 24h ad counter and return number of cleared active records."""
        cleared_count = len(self.get_user_recent_ads(user_id))
        self.state.setdefault("user_ads", {})[str(user_id)] = []
        self.save()
        return cleared_count

    # --- Advertisers Management ---
    def _find_advertiser_locked(
        self,
        user_id: Optional[int] = None,
        username: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        norm_uname = _normalize_username(username)
        for adv in self.state.get("advertisers", []):
            if not isinstance(adv, dict):
                continue
            if user_id is not None and adv.get("user_id") == user_id:
                return adv
            if norm_uname and adv.get("username") == norm_uname:
                return adv
        return None

    def list_advertisers(self) -> List[Dict[str, Any]]:
        """Return copies of all advertisers sorted: active first, then paused, by ID."""
        with self._lock:
            items = [dict(a) for a in self.state.get("advertisers", []) if isinstance(a, dict)]
            items.sort(key=lambda a: (0 if a.get("status") == "active" else 1, int(a.get("id", 0))))
            return items

    def get_advertiser(self, adv_id: int) -> Optional[Dict[str, Any]]:
        """Get single advertiser record by internal ID."""
        with self._lock:
            for adv in self.state.get("advertisers", []):
                if isinstance(adv, dict) and adv.get("id") == adv_id:
                    return dict(adv)
            return None

    def add_advertiser(
        self,
        user_id: Optional[int] = None,
        username: Optional[str] = None,
        days: Optional[int] = 30,
        note: str = "",
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Add a new advertiser by user_id and/or username. Raises ValueError on invalid or duplicate input."""
        norm_uname = _normalize_username(username)
        if user_id is None and not norm_uname:
            raise ValueError("Укажите @username или числовой user_id")
        if days is not None and days <= 0:
            raise ValueError("Срок действия должен быть больше 0 дней")

        with self._lock:
            # Auto-fill user_id from cached user_directory if added by username
            if user_id is None and norm_uname:
                cached = self.resolve_username(norm_uname)
                if cached and cached.get("user_id") is not None:
                    user_id = int(cached["user_id"])

            existing = self._find_advertiser_locked(user_id=user_id, username=norm_uname)
            if existing is not None:
                raise ValueError(f"Рекламодатель уже есть в списке (ID #{existing['id']})")

            current = _utc_now(now)
            expires_at = (current + timedelta(days=days)).isoformat() if days is not None else None
            adv_id = int(self.state.get("advertiser_next_id", 1))
            self.state["advertiser_next_id"] = adv_id + 1

            record = {
                "id": adv_id,
                "user_id": int(user_id) if user_id is not None else None,
                "username": norm_uname,
                "status": "active",
                "expires_at": expires_at,
                "notified_3d": False,
                "note": (note or "").strip(),
            }
            self.state.setdefault("advertisers", []).append(record)
            self.save()
            return dict(record)

    def find_active_advertiser(
        self,
        user_id: Optional[int],
        username: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Check if sender is an active, non-expired advertiser.
        If matched by username and user_id was missing, binds user_id automatically.
        """
        norm_uname = _normalize_username(username)
        with self._lock:
            adv = self._find_advertiser_locked(user_id=user_id, username=norm_uname)
            if adv is None:
                return None

            changed = False
            if user_id is not None and adv.get("user_id") is None:
                adv["user_id"] = int(user_id)
                changed = True
            if norm_uname and adv.get("username") != norm_uname:
                adv["username"] = norm_uname
                changed = True
            if changed:
                self.save()

            if adv.get("status") != "active":
                return None

            expires_dt = _parse_iso_utc(adv.get("expires_at"))
            if expires_dt is not None and _utc_now(now) >= expires_dt:
                return None

            return dict(adv)

    def toggle_advertiser_status(
        self,
        adv_id: int,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Toggle advertiser status between 'active' and 'paused'. Raises ValueError if expired on activation."""
        with self._lock:
            for adv in self.state.get("advertisers", []):
                if isinstance(adv, dict) and adv.get("id") == adv_id:
                    if adv.get("status") == "active":
                        adv["status"] = "paused"
                    else:
                        expires_dt = _parse_iso_utc(adv.get("expires_at"))
                        if expires_dt is not None and _utc_now(now) >= expires_dt:
                            raise ValueError("Срок действия истёк — сначала продлите размещение")
                        adv["status"] = "active"
                    self.save()
                    return dict(adv)
            return None

    def extend_advertiser(
        self,
        adv_id: int,
        days: Optional[int] = 30,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Extend advertiser subscription by N days (or make permanent if days is None) and activate."""
        if days is not None and days <= 0:
            raise ValueError("Срок продления должен быть больше 0 дней")

        with self._lock:
            for adv in self.state.get("advertisers", []):
                if isinstance(adv, dict) and adv.get("id") == adv_id:
                    if days is None:
                        adv["expires_at"] = None
                    else:
                        current = _utc_now(now)
                        existing_exp = _parse_iso_utc(adv.get("expires_at"))
                        base = existing_exp if (existing_exp is not None and existing_exp > current) else current
                        adv["expires_at"] = (base + timedelta(days=days)).isoformat()
                    adv["status"] = "active"
                    adv["notified_3d"] = False
                    self.save()
                    return dict(adv)
            return None

    def delete_advertiser(self, adv_id: int) -> Optional[Dict[str, Any]]:
        """Remove advertiser by internal ID and return the removed record."""
        with self._lock:
            advs = self.state.get("advertisers", [])
            for idx, adv in enumerate(advs):
                if isinstance(adv, dict) and adv.get("id") == adv_id:
                    removed = advs.pop(idx)
                    self.save()
                    return dict(removed)
            return None

    def process_advertiser_expirations(
        self,
        now: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Check active advertisers for 3-day warnings and expiration.
        Expired advertisers are automatically switched to 'paused'.
        Returns {"warn_3d": [...], "expired": [...]}.
        """
        current = _utc_now(now)
        warn_3d: List[Dict[str, Any]] = []
        expired: List[Dict[str, Any]] = []
        changed = False

        with self._lock:
            for adv in self.state.get("advertisers", []):
                if not isinstance(adv, dict) or adv.get("status") != "active":
                    continue
                expires_dt = _parse_iso_utc(adv.get("expires_at"))
                if expires_dt is None:
                    continue

                if current >= expires_dt:
                    adv["status"] = "paused"
                    expired.append(dict(adv))
                    changed = True
                elif not adv.get("notified_3d") and (expires_dt - current) <= timedelta(days=3):
                    adv["notified_3d"] = True
                    warn_3d.append(dict(adv))
                    changed = True

            if changed:
                self.save()

        return {"warn_3d": warn_3d, "expired": expired}

    # --- Saved Forum Topics (for /post announcements) ---
    def get_saved_topics(self) -> Dict[int, str]:
        """Return {thread_id: title} for custom saved forum topics."""
        with self._lock:
            result: Dict[int, str] = {}
            for k, v in self.state.get("saved_topics", {}).items():
                try:
                    result[int(k)] = str(v)
                except (TypeError, ValueError):
                    continue
            return result

    def save_topic(self, thread_id: int, title: str):
        """Save or update a named forum topic for quick selection in /post."""
        clean_title = (title or "").strip()[:40] or f"Топик #{thread_id}"
        with self._lock:
            self.state.setdefault("saved_topics", {})[str(int(thread_id))] = clean_title
            self.save()

    def delete_topic(self, thread_id: int) -> bool:
        """Remove a saved forum topic by thread_id."""
        with self._lock:
            topics = self.state.setdefault("saved_topics", {})
            if str(int(thread_id)) in topics:
                topics.pop(str(int(thread_id)), None)
                self.save()
                return True
            return False
