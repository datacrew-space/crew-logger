# Security policy

crew-logger writes log records that may be sent to third-party services, so a flaw in how it redacts
or ships data can leak information.

Redaction applies only to: the decorator `sensitive_params` (for `parameters`), the header filter for
`http_details`, and the opt-in `cl.llm`, `cl.llm_httpx`, `cl.llm_asgi` and `cl.safe` modules. Values you pass
as `extra` or as context keyword arguments (for example `api_key=...`) are NOT redacted and are written
verbatim to every handler, so never log secrets that way.

## Reporting a vulnerability

Do not open a public issue or pull request for a suspected vulnerability. Report it privately through
GitHub's "Report a vulnerability" button on this repository's Security tab (private vulnerability
reporting). Include the crew-logger version, a description of the problem and, if you can, a minimal
script that shows it. Never include a real credential.

We aim to acknowledge a report within a few working days and to tell you what we decide.

## Supported versions

Only the latest release receives security fixes.

## Scope

In scope: redaction of sensitive headers, parameters and prompts in `cl.llm`, `cl.llm_httpx`,
`cl.llm_asgi` and `cl.safe`; the HTTP, file and cloud handlers; and the TypeScript package in `ts/`.
Out of scope: weaknesses in the log destinations you configure, or in how an application uses the
logger.
