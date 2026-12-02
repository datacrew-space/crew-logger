"""Basic smoke tests to verify the package imports correctly."""

import crew_logger


def test_package_imports():
    assert hasattr(crew_logger, "CrewLogger")
    assert hasattr(crew_logger, "get_logger")
    assert hasattr(crew_logger, "set_global_logger")
    assert hasattr(crew_logger, "LogLevel")
    assert hasattr(crew_logger, "LogEntry")


def test_version():
    assert isinstance(crew_logger.__version__, str)
