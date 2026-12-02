#!/usr/bin/env python3
"""
From print() to crew-logger's console output.

Shows the same three messages written with print() and then with the library's
real console handler, in the two formats it has (text and JSON). The fake API
key below is logged on purpose: print() writes it out, crew-logger hides it.

Run:
    python print_to_console.py

Needs only crew-logger (no extras, no network). The calls use the ``*_sync``
methods because print() is synchronous; async code uses ``await logger.info(...)``.
"""

import asyncio

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel

# A made-up value. Never put a real key in an example.
FAKE_API_KEY = "demo-key-not-real-123"  # pragma: allowlist secret


def before_with_print(order_id: str) -> None:
    """The starting point: every detail is in the string, secrets included."""
    print(f"processing order {order_id}")
    print(f"calling payments with api_key={FAKE_API_KEY}")
    print("payment failed: card declined")


def after_with_logger(order_id: str, text_format: bool) -> None:
    """The same events through CrewLogger and its console handler."""
    config = ConsoleLogConfig(
        level=LogLevel.INFO,
        format="text" if text_format else "json",
    )
    logger = CrewLogger(config, app_name="shop")

    logger.info_sync(f"processing order {order_id}", action="process_order")
    # Pass context as keyword arguments, not inside the message text. Names that
    # look like credentials (api_key, token, password, ...) are replaced with
    # [REDACTED]. The text format prints the message only; the JSON format
    # prints every field, so that is where you see the redaction.
    logger.info_sync(
        "calling payments", action="charge", api_key=FAKE_API_KEY, order_id=order_id
    )
    logger.error_sync("payment failed", action="charge", error="card declined")

    # Entries are written before each *_sync call returns when no event loop is
    # running. close() releases the logger's background task and handlers.
    asyncio.run(logger.close())


def main() -> None:
    print("--- before: print() ---")
    before_with_print("A-1001")

    print("--- after: crew-logger, text format ---")
    after_with_logger("A-1001", text_format=True)

    print("--- after: crew-logger, JSON format ---")
    after_with_logger("A-1001", text_format=False)


if __name__ == "__main__":
    main()
