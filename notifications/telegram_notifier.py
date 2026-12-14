"""Phase 5: Telegram delivery with SQLite delivery tracking."""
from __future__ import annotations
import os, requests
from pathlib import Path
from dotenv import load_dotenv
from urllib.parse import urlsplit
from storage.database import DEFAULT_DB_PATH, set_notification_status
from models.opportunity import NotificationStatus


class TelegramDeliveryUncertain(RuntimeError):
    """Telegram may have accepted a message but did not return a usable receipt."""

class TelegramNotifier:
    def __init__(self, token=None, chat_id=None, db_path=DEFAULT_DB_PATH, session=None):
        env_file = Path(__file__).resolve().parents[1] / ".env"
        load_dotenv(env_file, override=True)
        self.token = token or os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
        self.db_path = db_path
        self.session = session or requests.Session()
        self.last_error: str | None = None

    def send_text(self, text: str) -> dict:
        if not self.token or not self.chat_id:
            raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required")
        if not isinstance(text, str):
            raise TypeError("Telegram message must be text")
        if len(text) > 4000:
            raise ValueError("Telegram message exceeds the 4000-character safety limit")
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        response = self.session.post(url, data={"chat_id":self.chat_id,
            "text":text, "disable_web_page_preview":True}, timeout=30)
        response.raise_for_status()
        try:
            payload = response.json()
        except Exception as exc:
            raise TelegramDeliveryUncertain("Telegram response was not valid JSON after request acceptance") from exc
        if not isinstance(payload, dict):
            raise TelegramDeliveryUncertain("Telegram response was not an object after request acceptance")
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram API rejected message: {payload}")
        result = payload.get("result")
        if not isinstance(result, dict) or result.get("message_id") is None:
            raise TelegramDeliveryUncertain("Telegram response omitted the message receipt")
        return result

    @staticmethod
    def format_daily_digest(digest_date: str, events: list[dict]) -> str:
        """Format one categorized digest from the persisted eligible event snapshot."""
        new_events = [event for event in events if event.get("section") == "new"]
        updates = [event for event in events if event.get("section") == "update"]
        if not new_events and not updates:
            return "No new verified funding announcements today."

        lines = [f"Funding Radar Daily Digest — {digest_date} (IST)"]

        def grouped(items):
            groups = {}
            for event in items:
                categories = event.get("funding_categories") or []
                category = str(categories[0]).replace("_", " ").title() if categories else "Other"
                groups.setdefault(category, []).append(event)
            return groups

        def detail(event, update=False):
            lines.append(f"• {event.get('title') or 'Untitled opportunity'}")
            provider = event.get("source_agency")
            if provider:
                lines.append(f"  Provider: {provider}")
            if update:
                label = str(event.get("event_type") or "update").replace("_", " ").title()
                old, new = event.get("old_value"), event.get("new_value")
                change = f"{old or 'Unknown'} → {new or 'Unknown'}"
                lines.append(f"  Update: {label} ({change})")
            if event.get("deadline"):
                lines.append(f"  Deadline: {event['deadline']}")
            if event.get("funding_amount"):
                lines.append(f"  Funding: {event['funding_amount']}")
            app = event.get("application_url")
            if app:
                parts = urlsplit(str(app))
                if parts.scheme in {"http", "https"} and parts.hostname:
                    lines.append(f"  Apply: {app}")
            source = event.get("official_source_url")
            if source:
                lines.append(f"  Source: {source}")

        if new_events:
            lines.extend(["", "New verified opportunities"])
            for category, items in sorted(grouped(new_events).items()):
                lines.extend([f"", category])
                for event in items:
                    detail(event)
        else:
            lines.extend(["", "No new verified funding announcements today."])

        if updates:
            lines.extend(["", "Meaningful updates"])
            for category, items in sorted(grouped(updates).items()):
                lines.extend([f"", category])
                for event in items:
                    detail(event, update=True)
        return "\n".join(lines)

    @staticmethod
    def uncertain_delivery(exc: Exception) -> bool:
        return isinstance(exc, (TelegramDeliveryUncertain, requests.Timeout, requests.ConnectionError)) or (
            isinstance(exc, requests.HTTPError) and
            getattr(getattr(exc, "response", None), "status_code", 0) >= 500)

    def send_event(self, event: dict) -> bool:
        oid = int(event["opportunity_id"])
        recipient = f"event:{event['id']}"
        message = (f"Funding Radar — {event['event_type'].replace('_',' ').title()}\n"
                   f"{event.get('title','Untitled')}\n"
                   f"Agency: {event.get('source_agency') or 'Not specified'}\n"
                   f"Change: {event.get('old_value') or '—'} → {event.get('new_value') or '—'}\n"
                   f"Source evidence: {event.get('evidence') or 'Not provided'}\n"
                   f"{event.get('official_source_url','')}")
        # Record intent before sending. A failed local write prevents the external
        # side effect; uncertain transport outcomes are quarantined from auto-retry.
        set_notification_status(oid, "telegram", NotificationStatus.PENDING,
            recipient=recipient, db_path=self.db_path)
        try:
            result = self.send_text(message)
            self.last_error = None
            set_notification_status(oid, "telegram", NotificationStatus.SENT,
                recipient=recipient, external_message_id=str(result.get("message_id")), db_path=self.db_path)
            return True
        except Exception as exc:
            self.last_error = str(exc)[:1000]
            uncertain = self.uncertain_delivery(exc)
            detail = ("UNCERTAIN_DELIVERY: " if uncertain else "") + self.last_error
            set_notification_status(oid, "telegram", NotificationStatus.FAILED,
                recipient=recipient, error_message=detail[:1000], db_path=self.db_path)
            return False
