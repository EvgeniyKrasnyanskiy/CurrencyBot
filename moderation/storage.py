"""
Storage and state management for Exchange topic moderation.
Tracks user ads history (up to N ads per 24h) and welcome message status.
"""
import os
import json
import time
import logging
from typing import Dict, Any, List, Optional

logger = logging.getLogger(__name__)

STATE_FILE = os.path.join("data", "moderation_state.json")

class ModerationStorage:
    def __init__(self, state_file: str = STATE_FILE):
        self.state_file = state_file
        self.state: Dict[str, Any] = {
            "welcome_sent": False,
            "welcome_message_id": None,
            "user_ads": {},  # {user_id_str: [{"message_id": int, "timestamp": float, "text": str}]}
            "known_ad_message_ids": [],  # list of message_ids of valid ads
            "bonus_slots": {},  # {user_id_str: int} extra one-off ad slots granted by admins
            "user_directory": {}  # {username_lower: {"user_id": int, "username": str, "full_name": str}}
        }
        self.load()

    def load(self):
        """Load moderation state from JSON file."""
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
                # Ensure user_ads entries are lists
                for uid, ads in list(self.state.get("user_ads", {}).items()):
                    if isinstance(ads, dict):
                        self.state["user_ads"][uid] = [ads]
        except Exception as e:
            logger.error(f"Error loading moderation state: {e}")

    def save(self):
        """Persist state to JSON file."""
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
