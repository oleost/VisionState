"""Removes credentials from URLs and messages before they are logged, shown or exported."""

from __future__ import annotations

import logging
import re

from .settings import SECRET_FIELD_KEYS, SECRET_QUERY_KEYS

MASK = "***"
_USERINFO = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/@\s]+@")
_QUERY_SECRET = re.compile(
    r"(?P<key>[?&](?:" + "|".join(re.escape(k) for k in SECRET_QUERY_KEYS) + r"))=[^&#\s'\"]*",
    re.IGNORECASE,
)
_HLS_TOKEN = re.compile(r"(?P<path>/api/hls/)[^/\s'\"]+")  # a Home Assistant camera's stream (sources.py)
# "access_token": "abc…xyz" (JSON, also as a library shortens it), 'password': 'x', access_token=abc; not
# prose such as "Wrong password: check it" (an error message shown to the user).
_FIELD_KEYS = "|".join(re.escape(k) for k in SECRET_FIELD_KEYS)
_FIELD_SECRET = re.compile(
    rf"(?P<key>([\"'])(?:{_FIELD_KEYS})\2\s*:\s*[\"']?|\b(?:{_FIELD_KEYS})=[\"']?)[^\"'\s,;}}&]+",
    re.IGNORECASE,
)
_BEARER = re.compile(r"(?P<key>\bBearer\s+)[^\s\"',;}]+", re.IGNORECASE)


def redact(text: str) -> str:
    """``rtsp://user:pw@cam/…`` → ``rtsp://***@cam/…``; ``?user=a&password=b`` → ``?user=***&password=***``;
    ``/api/hls/<token>/…`` → ``/api/hls/***/…``; ``"access_token": "abc"`` → ``"access_token": "***"``;
    ``Bearer abc`` → ``Bearer ***``."""
    text = _USERINFO.sub(lambda m: f"{m.group('scheme')}{MASK}@", text)
    text = _HLS_TOKEN.sub(lambda m: f"{m.group('path')}{MASK}", text)
    text = _QUERY_SECRET.sub(lambda m: f"{m.group('key')}={MASK}", text)
    text = _FIELD_SECRET.sub(lambda m: f"{m.group('key')}{MASK}", text)
    return _BEARER.sub(lambda m: f"{m.group('key')}{MASK}", text)


def has_credentials(url: str) -> bool:
    return redact(url) != url


class RedactingFormatter(logging.Formatter):
    """Masks credentials in every log line, tracebacks included (an error message may quote a URL)."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))
