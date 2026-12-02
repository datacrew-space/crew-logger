"""Name-based redaction of values in structured data.

Self-contained and standard library only (no imports from ``crew_logger``), so it can be lifted into a
shared package unchanged. The caller chooses the replacement text by building a :class:`Redactor`.
The last section of the file is the crew-logger binding: one default instance and the module-level
functions the rest of ``crew_logger`` calls.

What it does: a value is replaced when the *name* it is stored under (a dict key, a header name, a
query parameter, a dataclass field) looks like a credential, for example ``api_key``,
``X-API-Key``, ``openaiApiKey``, ``access_token``, ``client_secret``, ``password``,
``Authorization``, ``Set-Cookie``, ``private_key``, ``credentials``, ``connection_string``, ``dsn``,
``webhook_url`` or ``signing_key``. Matching ignores case, ``_``, ``-``, spaces and camelCase.
Ordinary names such as ``total_tokens``, ``max_tokens``, ``token_count``, ``tokenizer``, ``key``,
``primary_key``, ``keyboard``, ``session_id`` and ``author`` are kept.

What it does not do: it never looks at the content of a value to guess that it is a secret, so a
secret inside free text (a log message, an exception message) is not found.

Walking: dict/list/tuple/set, dataclasses and pydantic models are rebuilt (the input is never
mutated); JSON text and form-encoded text are parsed and redacted; URL userinfo, query and fragment
are redacted. Depth is bounded and cycles are cut. When walking a value raises one of the errors in
``WALK_ERRORS`` (the ordinary ones a caller's object can raise), that value is replaced instead of
raising. Any other exception type raised by caller code (a custom exception, for example) is not
caught here and propagates to the caller.
"""

import dataclasses
import json
import re
from collections import deque
from collections.abc import ItemsView, KeysView, Mapping, ValuesView
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set
from urllib.parse import unquote_plus, urlsplit, urlunsplit

CIRCULAR = "[CIRCULAR]"
MAX_DEPTH = 16

# Errors that arbitrary caller objects can raise while being walked. Anything in this tuple
# drops the one value being walked; it never propagates.
WALK_ERRORS = (
    ArithmeticError,
    AttributeError,
    LookupError,
    OSError,
    RuntimeError,  # includes RecursionError
    TypeError,
    ValueError,  # includes UnicodeError and json.JSONDecodeError
)

# --- name matching ------------------------------------------------------------------

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")

# A name containing any of these words is sensitive.
_ANY_WORD = frozenset(
    {
        "secret",
        "secrets",
        "password",
        "passwords",
        "passwd",
        "pwd",
        "passphrase",
        "authorization",
        "cookie",
        "cookies",
        "credential",
        "credentials",
        "dsn",
        "dsns",
        "bearer",
        "jwt",
        "jwts",
        "cred",
        "creds",
        "passwds",
        "pwds",
        "passphrases",
        "authorizations",
    }
)
# A name containing these two words next to each other is sensitive.
_PAIRS = frozenset(
    {
        ("api", "key"),
        ("private", "key"),
        ("signing", "key"),
        ("connection", "string"),
        ("webhook", "url"),
        ("webhook", "uri"),
        ("access", "key"),
        ("auth", "key"),
        ("session", "key"),
        ("encryption", "key"),
        ("master", "key"),
        ("client", "key"),
        ("app", "key"),
        ("consumer", "key"),
        ("subscription", "key"),
        ("ssh", "key"),
        ("auth", "header"),
        ("token", "value"),
    }
)
# "<qualifier>_tokens" is sensitive; "total_tokens", "max_tokens" and so on are not.
_TOKEN_QUALIFIERS = frozenset(
    {
        "access",
        "refresh",
        "auth",
        "bearer",
        "session",
        "api",
        "id",
        "secret",
        "csrf",
        "xsrf",
        "oauth",
    }
)
# Run-together lower-case spellings ("openaiapikey", "accesstoken").
_COMPACT_SUFFIXES = (
    "apikey",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "authtoken",
    "bearertoken",
    "sessiontoken",
    "apitoken",
    "secrettoken",
    "csrftoken",
    "xsrftoken",
    "privatekey",
    "signingkey",
    "connectionstring",
    "webhookurl",
    "webhookuri",
    "accesskey",
    "authkey",
    "sessionkey",
    "encryptionkey",
    "masterkey",
)
_COMPACT_CONTAINS = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "credential",
    "authorization",
    "cookie",
)
_COMPACT_EXACT = frozenset({"xdomoauthentication"})

_NAME_CACHE: Dict[str, bool] = {}
_NAME_CACHE_LIMIT = 4096


# Plural spellings that count as their singular in a pair ("api_keys" is "api_key").
_SINGULAR = {"keys": "key", "strings": "string", "urls": "url", "uris": "uri"}


def _words(name: str) -> List[str]:
    words = []
    for part in _NON_ALNUM.split(name):
        for piece in _CAMEL.split(part):
            word = piece.lower().rstrip("0123456789")
            if word:
                words.append(_SINGULAR.get(word, word))
    return words


def _compact(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _default_match(name: str) -> bool:
    words = _words(name)
    if not words:
        return False
    if _ANY_WORD.intersection(words):
        return True
    if any(pair in _PAIRS for pair in zip(words, words[1:])):
        return True
    last = words[-1]
    if last in ("token", "auth"):
        return True
    if last == "tokens" and _TOKEN_QUALIFIERS.intersection(words[:-1]):
        return True
    joined = "".join(words)
    return (
        joined in _COMPACT_EXACT
        or joined.endswith(_COMPACT_SUFFIXES)
        or any(s in joined for s in _COMPACT_CONTAINS)
    )


def matches_default_names(name: Any) -> bool:
    """True when ``name`` matches the built-in list of credential-like names."""
    text = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
    cached = _NAME_CACHE.get(text)
    if cached is None:
        cached = _default_match(text)
        if len(_NAME_CACHE) < _NAME_CACHE_LIMIT:
            _NAME_CACHE[text] = cached
    return cached


# --- text helpers -----------------------------------------------------------------------

_URL_START = re.compile(r"^\s*[A-Za-z][A-Za-z0-9+.\-]*://")
_FORM_BODY = re.compile(r"^[^\s=&]+=[^\s&]*(&[^\s=&]+=[^\s&]*)*$")
_JSON_PAIR = re.compile(r'("(?:[^"\\]|\\.)*")(\s*:\s*)("(?:[^"\\]|\\.)*"?|[^,}\]\s]+)')


class Redactor:
    """Redacts values by name. ``replacement`` is the text that stands in for a hidden value."""

    def __init__(
        self, replacement: str = "[REDACTED]", extra_names: Iterable[str] = ()
    ) -> None:
        self.replacement = replacement
        self._extra: FrozenSet[str] = frozenset()
        self.add_names(extra_names)

    # -- names ----------------------------------------------------------------

    def add_names(self, names: Iterable[str]) -> None:
        """Add names to hide (on top of the built-in list; nothing can be removed)."""
        added = {_compact(str(n)) for n in names} - {""}
        self._extra = self._extra | frozenset(added)

    def _with(self, names: Optional[Iterable[str]]) -> FrozenSet[str]:
        if not names:
            return self._extra
        return self._extra | frozenset({_compact(str(n)) for n in names} - {""})

    def is_sensitive_name(
        self, name: Any, extra: Optional[FrozenSet[str]] = None
    ) -> bool:
        """True when a value stored under ``name`` must be hidden."""
        if matches_default_names(name):
            return True
        names = self._extra if extra is None else extra
        if not names:
            return False
        text = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
        return _compact(text) in names

    # -- public entry points (all fail closed) ---------------------------------------

    def redact(self, value: Any, extra_names: Optional[Iterable[str]] = None) -> Any:
        """A redacted copy of ``value``; the replacement text if the walk itself fails."""
        try:
            return self._walk(value, self._with(extra_names), 0, set())
        except WALK_ERRORS:
            return self.replacement

    def redact_url(self, url: str, extra_names: Optional[Iterable[str]] = None) -> str:
        """``url`` without userinfo, and with sensitive query and fragment values hidden."""
        try:
            return self._url(url, self._with(extra_names))
        except WALK_ERRORS:
            return self.replacement

    def redact_body(
        self, value: Any, extra_names: Optional[Iterable[str]] = None
    ) -> Any:
        """Like :meth:`redact`, for a request or response body (JSON text is parsed first)."""
        try:
            extra = self._with(extra_names)
            if isinstance(value, (bytes, bytearray)):
                return self._bytes(bytes(value), extra)
            return self._walk(value, extra, 0, set())
        except WALK_ERRORS:
            return self.replacement

    # -- walking -----------------------------------------------------------------------

    def _walk(
        self, value: Any, extra: FrozenSet[str], depth: int, path: Set[int]
    ) -> Any:
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, str):
            return self._text(value, extra)
        if isinstance(value, (bytes, bytearray)):
            return value
        container = self._as_container(value)
        if container is None:
            return value
        if depth >= MAX_DEPTH:
            return self.replacement
        if id(value) in path:
            return CIRCULAR
        path.add(id(value))
        try:
            if isinstance(container, Mapping):
                return self._mapping(container, extra, depth, path)
            return [self._item(v, extra, depth, path) for v in container]
        finally:
            path.discard(id(value))

    @staticmethod
    def _as_container(value: Any) -> Any:
        """The Mapping or iterable to walk for ``value``, or None for a leaf object."""
        fields = getattr(value, "_fields", None)
        if isinstance(value, tuple) and isinstance(fields, tuple):
            return dict(zip(fields, value))  # a namedtuple: keep its field names
        containers = (
            list,
            tuple,
            set,
            frozenset,
            deque,
            ItemsView,
            KeysView,
            ValuesView,
        )
        if isinstance(value, (Mapping, *containers)):
            return value
        cls = type(value)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
        if hasattr(cls, "model_fields") or hasattr(cls, "__fields__"):
            dump = getattr(cls, "model_dump", None) or getattr(cls, "dict", None)
            if callable(dump):
                return dump(value)
        return None

    def _item(
        self, item: Any, extra: FrozenSet[str], depth: int, path: Set[int]
    ) -> Any:
        try:
            if (
                isinstance(item, (tuple, list))
                and len(item) == 2
                and isinstance(item[0], str)
                and self.is_sensitive_name(item[0], extra)
            ):
                return [item[0], self.replacement]
            return self._walk(item, extra, depth + 1, path)
        except WALK_ERRORS:
            return self.replacement

    def _mapping(
        self, value: Any, extra: FrozenSet[str], depth: int, path: Set[int]
    ) -> Dict[Any, Any]:
        out: Dict[Any, Any] = {}
        for key, item in value.items():
            if self.is_sensitive_name(key, extra):
                out[key] = self.replacement
                continue
            try:
                out[key] = self._walk(item, extra, depth + 1, path)
            except WALK_ERRORS:
                out[key] = self.replacement
        return out

    # -- text ------------------------------------------------------------------------------

    def _text(self, text: str, extra: FrozenSet[str]) -> str:
        stripped = text.strip()
        if stripped[:1] in ("{", "["):
            return self._json_text(text, extra)
        if _URL_START.match(text):
            return self._url(text, extra)
        if _FORM_BODY.match(stripped):
            start = text.index(stripped)
            return (
                text[:start]
                + self._pairs(stripped, extra)
                + text[start + len(stripped) :]
            )
        return text

    def _json_text(self, text: str, extra: FrozenSet[str]) -> str:
        try:
            parsed = json.loads(text)
        except ValueError:
            return self._json_like(text, extra)
        redacted = self._walk(parsed, extra, 0, set())
        if redacted == parsed:
            return text
        return json.dumps(redacted, ensure_ascii=False, default=str)

    def _json_like(self, text: str, extra: FrozenSet[str]) -> str:
        """Text that starts like JSON but does not parse (for example, cut short)."""

        def swap(match: "re.Match[str]") -> str:
            name = match.group(1)[1:-1]
            if not self.is_sensitive_name(name, extra):
                return match.group(0)
            return f'{match.group(1)}{match.group(2)}"{self.replacement}"'

        return _JSON_PAIR.sub(swap, text)

    def _bytes(self, raw: bytes, extra: FrozenSet[str]) -> Any:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw
        redacted = self._text(text, extra)
        return raw if redacted == text else redacted

    def _pairs(self, text: str, extra: FrozenSet[str]) -> str:
        """Hide the values of sensitive ``name=value`` pairs joined by ``&``."""
        parts = []
        for part in text.split("&"):
            name, sep, _ = part.partition("=")
            if sep and self.is_sensitive_name(unquote_plus(name), extra):
                part = f"{name}={self.replacement}"
            parts.append(part)
        return "&".join(parts)

    def _url(self, url: str, extra: FrozenSet[str]) -> str:
        try:
            parts = urlsplit(url)
        except ValueError:
            return self.replacement
        netloc = parts.netloc
        if "@" in netloc:
            netloc = f"{self.replacement}@{netloc.rpartition('@')[2]}"
        query = self._pairs(parts.query, extra) if "=" in parts.query else parts.query
        fragment = (
            self._pairs(parts.fragment, extra)
            if "=" in parts.fragment
            else parts.fragment
        )
        if (netloc, query, fragment) == (parts.netloc, parts.query, parts.fragment):
            return url
        return urlunsplit((parts.scheme, netloc, parts.path, query, fragment))


# --- crew-logger binding (not part of the liftable module) -----------------------------------

#: Replacement text crew-logger writes in place of a hidden value.
REDACTED = "[REDACTED]"

_default = Redactor(REDACTED)


def register_sensitive_names(*names: str) -> None:
    """Hide values stored under these names, in addition to the built-in list.

    Matching ignores case, ``_``, ``-``, spaces and camelCase. Names cannot be removed again.
    """
    _default.add_names(names)


def is_sensitive_name(name: Any, extra_names: Optional[Iterable[str]] = None) -> bool:
    """True when a value stored under ``name`` must be hidden."""
    return _default.is_sensitive_name(name, _default._with(extra_names))


def redact(value: Any, extra_names: Optional[Iterable[str]] = None) -> Any:
    """A redacted copy of ``value`` (see :meth:`Redactor.redact`)."""
    return _default.redact(value, extra_names)


def redact_url(url: str, extra_names: Optional[Iterable[str]] = None) -> str:
    """``url`` with userinfo, query and fragment secrets hidden."""
    return _default.redact_url(url, extra_names)


def redact_body(value: Any, extra_names: Optional[Iterable[str]] = None) -> Any:
    """A redacted copy of an HTTP body (JSON text is parsed before redacting)."""
    return _default.redact_body(value, extra_names)
