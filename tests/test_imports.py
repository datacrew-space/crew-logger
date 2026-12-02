"""Basic smoke tests to verify the package imports correctly."""

import cl


def test_package_imports():
    assert hasattr(cl, "CrewLogger")
    assert hasattr(cl, "get_logger")
    assert hasattr(cl, "set_global_logger")
    assert hasattr(cl, "LogLevel")
    assert hasattr(cl, "LogEntry")


def test_version():
    assert isinstance(cl.__version__, str)
