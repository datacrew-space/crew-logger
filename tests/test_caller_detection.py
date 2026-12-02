"""``log_call`` records the call site in user code, not a frame inside the package."""

import asyncio
import json
import os

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel, log_call


def _records(logger, path):
    asyncio.run(logger.flush())
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _find_caller(value):
    if isinstance(value, dict):
        if "caller" in value and isinstance(value["caller"], dict):
            return value["caller"]
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        found = _find_caller(child)
        if found:
            return found
    return None


def test_sync_call_site_is_the_user_frame_not_the_package(tmp_path):
    path = tmp_path / "caller.log"
    logger = CrewLogger(
        ConsoleLogConfig(
            level=LogLevel.DEBUG,
            output_mode="file",
            destination=str(path),
            format="json",
            pretty_print=False,
        ),
        "caller_test",
    )

    @log_call(logger=logger)
    def work():
        return 1

    def user_function_that_calls_work():
        return work()

    user_function_that_calls_work()

    caller = _find_caller(_records(logger, path))
    assert caller is not None, "no caller recorded"
    assert os.path.samefile(caller["file"], __file__)
    assert caller["function"] == "user_function_that_calls_work"
    package_dir = os.path.dirname(os.path.abspath(__import__("crew_logger").__file__))
    assert not os.path.abspath(caller["file"]).startswith(package_dir)
