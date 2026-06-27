import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

from instagrapi import Client
from instagrapi.exceptions import (
    ChallengeRequired,
    ClientError,
    DirectThreadNotFound,
    LoginRequired,
    PleaseWaitFewMinutes,
    TwoFactorRequired,
)

from human_delay import backoff_sleep, random_page_delay, random_unsend_delay

SESSION_FILE = "session.json"
PAGE_LIMIT = 75

BOUNDARY_STOP_AT_MARKER = "stop_at_marker"
BOUNDARY_DELETE_BELOW_ANCHOR = "delete_below_anchor"


class MessageAction(str, Enum):
    HALT_MARKER = "halt_marker"
    HALT_DATE = "halt_date"
    SKIP = "skip"
    UNSEND = "unsend"


@dataclass
class UnsendConfig:
    target_username: str
    boundary_mode: str = BOUNDARY_STOP_AT_MARKER
    stop_texts: List[str] = field(default_factory=lambda: ["Hello, how are you!"])
    skip_texts: List[str] = field(default_factory=list)
    anchor_text: str = ""
    stop_before_date: Optional[datetime] = None
    min_delay: float = 12.0
    max_delay: float = 35.0
    dry_run: bool = False
    max_unsends: int = 50

    @classmethod
    def normalize_text_list(cls, values: List[str]) -> List[str]:
        return [v for v in values if v]

    def __post_init__(self) -> None:
        self.stop_texts = self.normalize_text_list(self.stop_texts)
        self.skip_texts = self.normalize_text_list(self.skip_texts)
        self.anchor_text = self.anchor_text.strip()


@dataclass
class UnsendResult:
    unsent_count: int = 0
    skipped_other: int = 0
    skipped_preserve: int = 0
    stopped_at_marker: bool = False
    stopped_at_date: bool = False
    anchor_reached: bool = False
    cancelled: bool = False
    preview_count: int = 0
    errors: List[str] = field(default_factory=list)


class UnsendService:
    def __init__(self, session_path: str = SESSION_FILE):
        self.session_path = session_path
        self.client = Client()
        self.logged_in = False
        self.username: Optional[str] = None
        self.user_id: Optional[int] = None

    def _log(self, emit: Optional[Callable[[str], None]], message: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        if emit:
            emit(line)

    def load_session(self) -> bool:
        if not os.path.exists(self.session_path):
            return False
        try:
            self.client.load_settings(self.session_path)
            self.client.get_timeline_feed()
            info = self.client.account_info()
            self.username = info.username
            self.user_id = int(info.pk)
            self.logged_in = True
            return True
        except Exception:
            try:
                os.remove(self.session_path)
            except OSError:
                pass
            self.logged_in = False
            return False

    def login(
        self,
        username: str,
        password: str,
        verification_code: Optional[str] = None,
    ) -> str:
        if self.load_session():
            return f"Session restored for @{self.username}"

        try:
            if verification_code:
                self.client.login(username, password, verification_code=verification_code)
            else:
                self.client.login(username, password)
        except TwoFactorRequired:
            raise TwoFactorRequired("Two-factor authentication code required.")
        except ChallengeRequired as exc:
            raise RuntimeError(
                "Instagram challenge required. Open the Instagram app, complete verification, then try again."
            ) from exc

        self.client.dump_settings(self.session_path)
        info = self.client.account_info()
        self.username = info.username
        self.user_id = int(info.pk)
        self.logged_in = True
        return f"Logged in as @{self.username}"

    def get_status(self) -> Dict[str, Any]:
        return {
            "logged_in": self.logged_in,
            "username": self.username,
        }

    @staticmethod
    def _thread_id_from_payload(payload: Dict[str, Any]) -> Optional[int]:
        for key in ("thread_id", "thread_v2_id", "id", "pk"):
            val = payload.get(key)
            if val is not None:
                return int(val)
        return None

    def resolve_thread_id(self, target_username: str) -> int:
        assert self.logged_in and self.user_id
        target_username = target_username.strip().lstrip("@")
        peer_id = int(self.client.user_id_from_username(target_username))

        result = self.client.direct_thread_by_participants([peer_id])
        thread_id = self._thread_id_from_payload(result)
        if not thread_id and isinstance(self.client.last_json, dict):
            nested = self.client.last_json.get("thread") or {}
            thread_id = self._thread_id_from_payload(nested)

        if not thread_id:
            thread_id = self._find_thread_in_inbox(peer_id)

        if not thread_id:
            raise DirectThreadNotFound(
                f"No DM thread found with @{target_username}. "
                "Make sure you have an existing conversation with them."
            )

        return thread_id

    def _find_thread_in_inbox(self, peer_id: int) -> Optional[int]:
        cursor = None
        for _ in range(10):
            params: Dict[str, str] = {
                "visual_message_return_type": "unseen",
                "thread_message_limit": "0",
                "persistentBadging": "true",
                "limit": "20",
            }
            if cursor:
                params["cursor"] = cursor

            response = self.client.private_request("direct_v2/inbox/", params=params)
            inbox = response.get("inbox", {})
            for thread in inbox.get("threads", []):
                for user in thread.get("users", []):
                    if int(user.get("pk", 0)) == peer_id:
                        return self._thread_id_from_payload(thread)

            cursor = inbox.get("oldest_cursor")
            if not cursor:
                break
        return None

    @staticmethod
    def message_id(item: Dict[str, Any]) -> Optional[str]:
        for key in ("item_id", "id", "client_context"):
            val = item.get(key)
            if val is not None:
                return str(val)
        return None

    @staticmethod
    def message_text(item: Dict[str, Any]) -> str:
        return item.get("text") or ""

    @staticmethod
    def message_user_id(item: Dict[str, Any]) -> Optional[int]:
        uid = item.get("user_id")
        return int(uid) if uid is not None else None

    @staticmethod
    def message_timestamp(item: Dict[str, Any]) -> Optional[datetime]:
        raw = item.get("timestamp")
        if raw is None:
            return None
        try:
            ts = int(raw) / 1_000_000
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            return None

    @staticmethod
    def message_label(item: Dict[str, Any]) -> str:
        text = UnsendService.message_text(item)
        if text:
            return text[:60] + "..." if len(text) > 60 else text
        return f"[{item.get('item_type', 'media')}]"

    def decide_action(
        self,
        config: UnsendConfig,
        item: Dict[str, Any],
        past_anchor: bool,
        my_user_id: int,
    ) -> Tuple[MessageAction, str, bool]:
        text = self.message_text(item)
        sender_id = self.message_user_id(item)

        if text in config.skip_texts:
            return MessageAction.SKIP, "SKIP (skip list)", past_anchor

        if config.boundary_mode == BOUNDARY_STOP_AT_MARKER:
            if text in config.stop_texts:
                return MessageAction.HALT_MARKER, f'STOP (marker): "{text}"', past_anchor
        elif config.boundary_mode == BOUNDARY_DELETE_BELOW_ANCHOR:
            if not past_anchor:
                if config.anchor_text and text == config.anchor_text:
                    return MessageAction.SKIP, f'ANCHOR (keep): "{text}"', True
                return MessageAction.SKIP, "SKIP (above anchor)", past_anchor

        if config.stop_before_date:
            msg_time = self.message_timestamp(item)
            if msg_time and msg_time < config.stop_before_date:
                date_str = config.stop_before_date.strftime("%Y-%m-%d")
                return MessageAction.HALT_DATE, f"STOP (date before {date_str})", past_anchor

        if config.boundary_mode == BOUNDARY_DELETE_BELOW_ANCHOR and not past_anchor:
            return MessageAction.SKIP, "SKIP (above anchor)", past_anchor

        if sender_id != my_user_id:
            return MessageAction.SKIP, "SKIP (other)", past_anchor

        return MessageAction.UNSEND, "WOULD UNSEND", past_anchor

    def fetch_message_pages(
        self,
        thread_id: int,
        emit: Optional[Callable[[str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Generator[List[Dict[str, Any]], None, None]:
        cursor = None
        page = 1

        while True:
            if cancel_check and cancel_check():
                return

            params: Dict[str, str] = {
                "visual_message_return_type": "unseen",
                "direction": "older",
                "limit": str(PAGE_LIMIT),
            }
            if cursor:
                params["cursor"] = cursor

            self._log(emit, f"Fetching page {page}...")
            result = self.client.private_request(
                f"direct_v2/threads/{thread_id}/",
                params=params,
            )
            thread = result.get("thread", {})
            items = thread.get("items", [])
            if not items:
                return

            yield items

            cursor = thread.get("oldest_cursor")
            if not cursor:
                return

            page += 1
            if not random_page_delay(cancel_check):
                return

    def preview(
        self,
        config: UnsendConfig,
        emit: Optional[Callable[[str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> UnsendResult:
        return self._run(config, emit, cancel_check, count_only=True)

    def unsend(
        self,
        config: UnsendConfig,
        emit: Optional[Callable[[str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> UnsendResult:
        return self._run(config, emit, cancel_check, count_only=False)

    def _run(
        self,
        config: UnsendConfig,
        emit: Optional[Callable[[str], None]],
        cancel_check: Optional[Callable[[], bool]],
        count_only: bool,
    ) -> UnsendResult:
        assert self.logged_in and self.user_id
        result = UnsendResult()
        mode_label = "PREVIEW" if count_only else ("DRY RUN" if config.dry_run else "UNSEND")
        mode_desc = (
            "stop at marker"
            if config.boundary_mode == BOUNDARY_STOP_AT_MARKER
            else "delete below anchor"
        )

        self._log(emit, f"Resolving thread for @{config.target_username}...")
        thread_id = self.resolve_thread_id(config.target_username)
        self._log(emit, f"Thread ID: {thread_id} ({mode_label}, {mode_desc})")

        unsend_attempts = 0
        backoff_attempt = 0
        past_anchor = config.boundary_mode != BOUNDARY_DELETE_BELOW_ANCHOR

        for page in self.fetch_message_pages(thread_id, emit, cancel_check):
            if cancel_check and cancel_check():
                result.cancelled = True
                self._log(emit, "Cancelled.")
                break

            for item in page:
                if cancel_check and cancel_check():
                    result.cancelled = True
                    self._log(emit, "Cancelled.")
                    return result

                action, reason, past_anchor = self.decide_action(
                    config, item, past_anchor, self.user_id
                )
                label = self.message_label(item)

                if action == MessageAction.HALT_MARKER:
                    result.stopped_at_marker = True
                    self._log(emit, reason)
                    return result

                if action == MessageAction.HALT_DATE:
                    result.stopped_at_date = True
                    self._log(emit, reason)
                    return result

                if action == MessageAction.SKIP:
                    if reason.startswith("ANCHOR"):
                        result.anchor_reached = True
                    elif reason == "SKIP (other)":
                        result.skipped_other += 1
                    else:
                        result.skipped_preserve += 1
                    self._log(emit, f"{reason}: {label}")
                    continue

                result.preview_count += 1
                self._log(emit, f"{reason} #{result.preview_count}: {label}")

                if count_only:
                    continue

                if unsend_attempts >= config.max_unsends:
                    self._log(emit, f"Reached max unsends limit ({config.max_unsends}).")
                    return result

                msg_id = self.message_id(item)
                if not msg_id:
                    result.errors.append("Message missing ID, skipped.")
                    self._log(emit, "Skip: message has no ID.")
                    continue

                while True:
                    if cancel_check and cancel_check():
                        result.cancelled = True
                        self._log(emit, "Cancelled.")
                        return result

                    try:
                        if config.dry_run:
                            self._log(emit, f"[dry run] Would unsend {msg_id}")
                            result.unsent_count += 1
                        else:
                            self.client.direct_message_unsend(thread_id, int(msg_id))
                            result.unsent_count += 1
                            self._log(emit, f"Unsent {msg_id} ({result.unsent_count}/{config.max_unsends})")
                        backoff_attempt = 0
                        break
                    except PleaseWaitFewMinutes:
                        backoff_attempt += 1
                        self._log(emit, f"Rate limited, backing off (attempt {backoff_attempt})...")
                        if not backoff_sleep(backoff_attempt, cancel_check):
                            result.cancelled = True
                            return result
                    except (ClientError, LoginRequired) as exc:
                        msg = str(exc)
                        if "429" in msg or "wait" in msg.lower() or "rate" in msg.lower():
                            backoff_attempt += 1
                            self._log(emit, f"Rate limited, backing off (attempt {backoff_attempt})...")
                            if not backoff_sleep(backoff_attempt, cancel_check):
                                result.cancelled = True
                                return result
                            continue
                        result.errors.append(msg)
                        self._log(emit, f"Error unsending {msg_id}: {msg}")
                        break

                unsend_attempts += 1
                if not config.dry_run:
                    if not random_unsend_delay(config.min_delay, config.max_delay, cancel_check):
                        result.cancelled = True
                        self._log(emit, "Cancelled during delay.")
                        return result

        if config.boundary_mode == BOUNDARY_DELETE_BELOW_ANCHOR and not result.anchor_reached:
            self._log(emit, f"Warning: anchor text not found: \"{config.anchor_text}\"")

        self._log(
            emit,
            f"Done. To unsend: {result.preview_count}, unsent: {result.unsent_count}, "
            f"preserved: {result.skipped_preserve}",
        )
        return result
