# Security policy

crew-logger writes log records that may be sent to third-party services, so a flaw in how it redacts
or ships data can leak information.

## What is redacted

Since 1.7.0 crew-logger hides values by the NAME they are stored under, through the shared `crew-redact`
package (bound in `crew_logger.redaction`). Matching ignores case, `_`, `-`, spaces and camelCase, so `api_key`, `X-API-Key` and
`openaiApiKey` all match. It covers API keys, tokens (access, refresh, id, auth, bearer, session),
secrets, passwords, authorization and cookie headers, private keys, credentials, connection strings,
webhook URLs and signing keys. Counters such as `total_tokens` and names such as `key`, `session_id` and
`author` are kept. The replacement text is `[REDACTED]`.

It is applied to `extra`, `metadata`, the entity, the error, `http_details` (URL userinfo, query and
fragment, headers, params, JSON and form bodies, redacted before they are cut to length), the decorator
`parameters`, and every handler (console, file, HTTP, Datadog, LangSmith). Add your own names with
`crew_logger.register_sensitive_names(...)`; the defaults cannot be turned off. When reading a value raises an ordinary error
(`AttributeError`, `TypeError`, `ValueError`, `LookupError`, `OSError`, `RuntimeError`, `ArithmeticError`),
that value is replaced and the log event is kept.

## What is NOT redacted

- Secrets inside free-text messages (`logger.info(f"key is {key}")`) and exception text. Matching is by
  name only, never by what a value looks like.
- Objects that are logged through their own `str()`.
- Request and response bodies that are neither JSON nor form-encoded.
- URL query names that are not on the list above (for example a bare `key` or `sig`).
- Custom exception types raised by your own code (`to_dict`, `__getattr__`, `__str__`, `items()`) while a
  value is being read. They propagate out of redaction; the handler that called it may then lose that batch.
- Pagination-style names such as `next_token` and `page_token` are hidden too (names ending in `token`).
- The TypeScript package in `ts/`, which has no redaction.

## Reporting a vulnerability

Do not open a public issue or pull request for a suspected vulnerability. Report it privately through
GitHub's "Report a vulnerability" button on this repository's Security tab (private vulnerability
reporting). Include the crew-logger version, a description of the problem and, if you can, a minimal
script that shows it. Never include a real credential.

We aim to acknowledge a report within a few working days and to tell you what we decide.

## Supported versions

Only the latest release receives security fixes.

## Scope

In scope: redaction of sensitive headers, parameters and prompts in `crew_logger.llm`, `crew_logger.llm_httpx`,
`crew_logger.llm_asgi` and `crew_logger.safe`; the HTTP, file and cloud handlers; and the TypeScript package in `ts/`.
Out of scope: weaknesses in the log destinations you configure, or in how an application uses the
logger.
