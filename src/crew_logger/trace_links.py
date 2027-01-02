"""The links back to the process that sent something: one check for both sources of them.

``Event.trace_url``, the ``trace_url`` config template and the ``event_url`` template of
``Delivery`` are held to the same rule.
Nothing here quotes the value it refuses, because a URL can carry a credential.
"""

from typing import Any, Optional
from urllib.parse import quote, urlsplit

MAX_TRACE_URL = 2000
PLACEHOLDER = "{trace_id}"


def url_problem(url: str) -> Optional[str]:
    """Why ``url`` cannot be used as a link, or None if it can.

    It must be an absolute http(s) URL with no user or password in it, at most
    ``MAX_TRACE_URL`` characters, with no spaces, control characters or backslashes.
    """
    if len(url) > MAX_TRACE_URL:
        return f"at most {MAX_TRACE_URL} characters"
    if "\\" in url or any(c.isspace() or not c.isprintable() for c in url):
        return "must not contain spaces, control characters or backslashes"
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises ValueError if the port is not a number in range
    except ValueError:  # its text can quote the URL, so it is not passed on
        return "is not a valid URL"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "must be an absolute http or https URL"
    if "@" in parts.netloc:
        return "must not contain a user or password"
    return None


def template_problem(template: Any, placeholder: str = PLACEHOLDER) -> Optional[str]:
    """Why ``template`` cannot be used to build links, or None if it can."""
    if not isinstance(template, str):
        return "must be a string"
    # "x" is not a valid port, so a placeholder cannot stand where one goes.
    sample = template.replace(placeholder, "x")
    if "{" in sample or "}" in sample:
        return f"may only contain the placeholder {placeholder}"
    problem = url_problem(sample)
    if problem is None and placeholder in urlsplit(template).netloc:
        return f"must not have {placeholder} in the host"
    return problem


def fill(template: str, value: str, placeholder: str = PLACEHOLDER) -> Optional[str]:
    """``template`` with the URL-quoted ``value``, or None if that is no longer a link.

    Never raises for a template that passed :func:`template_problem`.
    """
    url = template.replace(placeholder, quote(value, safe="", errors="replace"))
    return None if url_problem(url) else url
