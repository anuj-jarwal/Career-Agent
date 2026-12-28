"""Gmail REST API: only the calls this app needs."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from email.utils import parseaddr
from typing import Any

import httpx

API = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailError(RuntimeError):
    """`sent_unknown` is true when a send may or may not have gone through."""

    def __init__(self, message: str, sent_unknown: bool = False):
        super().__init__(message)
        self.sent_unknown = sent_unknown


class Gmail:
    def __init__(self, http: httpx.Client, token: str):
        self._http, self._headers = http, {"Authorization": f"Bearer {token}"}

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        try:
            res = self._http.get(f"{API}/{path}", params=params, headers=self._headers)
        except httpx.HTTPError as exc:
            raise GmailError(f"Gmail could not be reached ({type(exc).__name__}).") from exc
        if res.status_code != 200:
            raise GmailError(self._reason(res))
        return res.json()

    @staticmethod
    def _reason(res: httpx.Response) -> str:
        try:
            return f"Gmail: {res.json()['error']['message']}"
        except (ValueError, KeyError, TypeError):
            return f"Gmail answered HTTP {res.status_code}."

    def address(self) -> str:
        return self._get("profile")["emailAddress"]

    def send(self, mime: bytes, thread_id: str = "") -> dict[str, str]:
        """Send once. Never retried here: a repeat could deliver the same application twice."""
        body: dict[str, str] = {"raw": base64.urlsafe_b64encode(mime).decode()}
        if thread_id:
            body["threadId"] = thread_id
        try:
            res = self._http.post(f"{API}/messages/send", json=body, headers=self._headers, timeout=60)
        except httpx.ConnectError as exc:
            raise GmailError("Gmail could not be reached. Nothing was sent.") from exc
        except httpx.HTTPError as exc:
            raise GmailError(
                "The connection dropped while sending. Check your Gmail Sent folder before trying again.",
                sent_unknown=True,
            ) from exc
        if res.status_code >= 500:
            raise GmailError(
                "Gmail had a problem while sending. Check your Sent folder before trying again.", sent_unknown=True
            )
        if res.status_code != 200:
            raise GmailError(self._reason(res))
        return res.json()

    def search(self, query: str, limit: int = 25) -> list[str]:
        return [m["id"] for m in self._get("messages", q=query, maxResults=limit).get("messages", [])]

    def message(self, message_id: str) -> dict[str, Any]:
        return parse_message(self._get(f"messages/{message_id}", format="full"))

    def thread(self, thread_id: str) -> list[dict[str, Any]]:
        return [parse_message(m) for m in self._get(f"threads/{thread_id}", format="full").get("messages", [])]


def parse_message(raw: dict[str, Any]) -> dict[str, Any]:
    payload = raw.get("payload") or {}
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    text, html = _bodies(payload)
    return {
        "id": raw["id"],
        "thread_id": raw.get("threadId", ""),
        "from": headers.get("from", ""),
        "from_email": parseaddr(headers.get("from", ""))[1].lower(),
        "subject": headers.get("subject", ""),
        "message_id": headers.get("message-id", ""),
        "text": text,
        "html": html,
        "labels": raw.get("labelIds", []),
        "at": datetime.fromtimestamp(int(raw.get("internalDate", 0)) / 1000, UTC),
    }


def _bodies(part: dict[str, Any]) -> tuple[str, str]:
    text = html = ""
    data = (part.get("body") or {}).get("data")
    if data and part.get("mimeType") in ("text/plain", "text/html"):
        decoded = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        if part["mimeType"] == "text/plain":
            text = decoded
        else:
            html = decoded
    for child in part.get("parts") or []:
        t, h = _bodies(child)
        text, html = text or t, html or h
    return text, html
