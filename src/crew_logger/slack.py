"""SlackDestination: send a :class:`~crew_logger.delivery.Message` to one Slack channel.

See ``docs/delivery.md``.
"""

import html
import re
from collections.abc import Callable
from typing import Any, Dict, List, Optional

import requests

from .client.exceptions import DeliveryConfigError, DeliveryError
from .delivery import Message, _Caught
from .trace_links import url_problem

_API_URL = "https://slack.com/api/chat.postMessage"
_TIMEOUT_SECONDS = 5
#: What a bearer token may be made of: printable ASCII and no spaces, so it fits in a header.
_TOKEN = re.compile(r"[\x21-\x7e]+")
_SECONDS = re.compile(r"[0-9]{1,5}")


class _SendError(Exception):
    """Why a post failed: a code that is safe to show, and how long to wait."""

    def __init__(self, code: str, retry_after: Optional[int] = None) -> None:
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


def _text(text: str) -> Dict[str, str]:
    return {"type": "text", "text": text}


def _link(url: str) -> Dict[str, str]:
    # Slack refuses the whole message for a link it cannot read.
    return {"type": "link", "url": url} if url_problem(url) is None else _text(url)


def _elements(message: Message) -> List[Dict[str, str]]:
    """The parts of the message. Only our two links are link elements; the rest is literal."""
    elements = [_text(message.title)]
    facts = (
        ("tier", message.tier),
        ("app", message.app),
        ("host", message.host),
        ("trace id", message.trace_id),
    )
    elements += [_text(f"\n{name}: {value}") for name, value in facts if value]
    for name, url in (("event", message.event_url), ("trace", message.trace_url)):
        if url:
            elements += [_text(f"\n{name}: "), _link(url)]
    return elements


def _payload(channel: str, message: Message) -> Dict[str, Any]:
    section = {"type": "rich_text_section", "elements": _elements(message)}
    return {
        "channel": channel,
        # What a phone notification shows. Slack reads it as markup, so it is escaped.
        "text": html.escape(message.text(), quote=False),
        "blocks": [{"type": "rich_text", "elements": [section]}],
        "unfurl_links": False,
        "unfurl_media": False,
    }


def _check(response: requests.Response) -> None:
    """Raise :class:`_SendError` unless Slack says that it took the message."""
    status = response.status_code
    if status == 429:
        wait = response.headers.get("Retry-After", "")
        seconds = int(wait) if _SECONDS.fullmatch(wait) else None
        raise _SendError("ratelimited", seconds)
    if 300 <= status < 400:
        raise _SendError("redirected")
    if status != 200:
        raise _SendError(f"http_{status}")
    try:
        body = response.json()
    except (ValueError, RecursionError):
        raise _SendError("bad_response") from None
    ok = body.get("ok") if isinstance(body, dict) else None
    if ok is True:
        return
    error = body.get("error") if ok is False else None
    # DeliveryError holds a code only if it has the shape of one.
    code = DeliveryError(code=error).code
    raise _SendError(code or "bad_response")


class SlackDestination:
    """A Destination that posts each Message to one Slack channel with ``chat.postMessage``.

    Text from the Event is shown as it is written: it cannot mention anyone or make a link.
    The links are the one to the Event and its ``trace_url``. A send is tried once, with a
    5 second timeout.

    Args:
        channel: The id of the channel to post to.
        token: Your function that returns the bot token. It is called at each send, and
            what it returns is not kept.

    Raises:
        DeliveryConfigError: ``channel`` is not a non-empty string, or ``token`` is not a
            function.

    Example:
        >>> destination = SlackDestination("C0123456789", token=read_bot_token)  # doctest: +SKIP
        >>> delivery.deliver(note, destination)  # doctest: +SKIP
    """

    def __init__(self, channel: str, token: Callable[[], str]) -> None:
        if not isinstance(channel, str) or not channel:
            raise DeliveryConfigError("channel must be a non-empty string")
        if not callable(token):
            raise DeliveryConfigError("token must be a function that returns the token")
        self._channel = channel
        self._token = token

    def send(self, message: Message) -> None:
        """Post ``message``, and return when Slack has taken it.

        Args:
            message: What to post.

        Raises:
            DeliveryError: It was not sent, or Slack did not say that it was. ``code`` is
                Slack's error code, or one listed in ``docs/delivery.md``. ``retry_after``
                is the seconds to wait after a rate limit, when Slack gave them.
        """
        # Raised from here, where no local holds the token, and with no cause or context.
        failed = self._post(_payload(self._channel, message))
        if failed:
            raise DeliveryError(
                "Slack did not take the message",
                code=failed.code,
                retry_after=failed.retry_after,
            )

    def _post(self, payload: Dict[str, Any]) -> Optional[_SendError]:
        token: Any = None
        with _Caught() as reading:
            token = self._token()
        if reading.failure or not isinstance(token, str) or not _TOKEN.fullmatch(token):
            return _SendError("no_token")

        # Given as ``auth`` so that a ~/.netrc entry cannot take the token's place.
        def authorize(request: requests.PreparedRequest) -> requests.PreparedRequest:
            request.headers["Authorization"] = f"Bearer {token}"
            return request

        try:
            response = requests.post(
                _API_URL,
                json=payload,
                auth=authorize,
                timeout=_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            _check(response)
        except _SendError as failed:
            return _SendError(failed.code, failed.retry_after)
        except requests.Timeout:
            return _SendError("timeout")
        # ``requests`` errors are OSErrors. Their text and request can hold the token.
        except (OSError, ValueError):
            return _SendError("request_failed")
        return None
