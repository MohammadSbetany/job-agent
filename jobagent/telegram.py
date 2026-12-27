"""Minimal Telegram Bot API client (standard library only)."""
from __future__ import annotations

import json
import uuid

from . import config, net, store

LIMIT = 3900          # Telegram allows 4096 characters per message


class TelegramError(Exception):
    pass


def _token() -> str:
    tok = config.load_env().get("TELEGRAM_BOT_TOKEN", "")
    if not tok:
        raise TelegramError("no Telegram bot token set (run: python3 -m jobagent setup)")
    return tok


def call(method: str, payload: dict = None, timeout: int = 40, retries: int = 2) -> dict:
    status, data = net.post_json("https://api.telegram.org/bot%s/%s" % (_token(), method), payload or {},
                                 timeout=timeout, retries=retries)
    if status != 200 or not data.get("ok"):
        raise TelegramError("Telegram %s failed (HTTP %s): %s" % (method, status, str(data.get("description", ""))[:200]))
    return data.get("result")


def chat_id():
    return store.kv_get("chat_id")


def split(text: str, limit: int = LIMIT) -> list:
    """Split long text on line breaks so every piece fits one message."""
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    if cur:
        parts.append(cur)
    return parts


def send(text: str, buttons: list = None, chat=None, silent: bool = False):
    """Send an HTML message to the owner. `buttons` is a list of rows of (label, callback_data)."""
    chat = chat or chat_id()
    if not chat:
        raise TelegramError("no chat registered yet: send /start to your bot")
    pieces = split(text)
    last = None
    for i, piece in enumerate(pieces):
        payload = {"chat_id": chat, "text": piece, "parse_mode": "HTML",
                   "link_preview_options": {"is_disabled": True}, "disable_notification": bool(silent)}
        if buttons and i == len(pieces) - 1:
            payload["reply_markup"] = {"inline_keyboard": [
                [{"text": label, "callback_data": data} for label, data in row] for row in buttons]}
        try:
            last = call("sendMessage", payload)
        except TelegramError:
            # a stray "<" would break HTML parsing: retry as plain text rather than lose the message
            payload.pop("parse_mode")
            last = call("sendMessage", payload)
    return last


def edit(message_id: int, text: str, chat=None) -> None:
    try:
        call("editMessageText", {"chat_id": chat or chat_id(), "message_id": message_id, "text": text[:LIMIT],
                                 "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}})
    except TelegramError:
        pass


def answer_callback(callback_id: str, text: str = "") -> None:
    try:
        call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:180]})
    except TelegramError:
        pass


def get_updates(offset: int, timeout: int = 50) -> list:
    return call("getUpdates", {"offset": offset, "timeout": timeout,
                               "allowed_updates": ["message", "callback_query"]},
                timeout=timeout + 15, retries=0) or []


def download(file_id: str, max_bytes: int = 8_000_000) -> bytes:
    info = call("getFile", {"file_id": file_id})
    if int(info.get("file_size") or 0) > max_bytes:
        raise TelegramError("that file is too large")
    status, body = net.fetch("https://api.telegram.org/file/bot%s/%s" % (_token(), info["file_path"]), timeout=60)
    if status != 200:
        raise TelegramError("could not download the file (HTTP %s)" % status)
    return body


def send_document(filename: str, content: bytes, caption: str = "", chat=None) -> None:
    chat = chat or chat_id()
    boundary = "----jobagent" + uuid.uuid4().hex
    fields = {"chat_id": str(chat), "caption": caption[:1000], "parse_mode": "HTML"}
    body = b""
    for k, v in fields.items():
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode("utf-8")
    body += ("--%s\r\nContent-Disposition: form-data; name=\"document\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n" % (boundary, filename)).encode("utf-8")
    body += content + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    status, raw = net.fetch("https://api.telegram.org/bot%s/sendDocument" % _token(), data=body,
                            headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
                            timeout=90, method="POST")
    try:
        ok = json.loads(raw.decode("utf-8", "replace")).get("ok")
    except ValueError:
        ok = False
    if status != 200 or not ok:
        raise TelegramError("Telegram sendDocument failed (HTTP %s)" % status)
