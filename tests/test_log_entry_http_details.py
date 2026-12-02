"""LogEntry HTTP details serialization (sensitive header filtering)."""

from crew_logger.client.enums import LogLevel
from crew_logger.client.models import HTTPDetails, LogEntry


def test_log_entry_to_dict_omits_sensitive_headers_from_http_details() -> None:
    entry = LogEntry(
        timestamp="2020-01-01T00:00:00Z",
        level=LogLevel.ERROR,
        message="unable to get_data (HTTP 403)",
        method="GET",
        http_details=HTTPDetails(
            method="GET",
            url="https://instance.example.com/api/x",
            status_code=403,
            headers={
                "authorization": "Bearer secret",
                "x-domo-developer-token": "tok",
                "accept": "application/json",
            },
            params={"limit": "1"},
            request_body={"a": 1},
            response_body={"error": "Forbidden"},
        ),
    )
    d = entry.to_dict()
    hd = d["http_details"]
    assert hd["method"] == "GET"
    assert hd["url"] == "https://instance.example.com/api/x"
    assert hd["status_code"] == 403
    assert "authorization" not in hd["headers"]
    assert "x-domo-developer-token" not in hd["headers"]
    assert hd["headers"]["accept"] == "application/json"
    assert hd["params"] == {"limit": "1"}
    assert hd["request_body"] == {"a": 1}
    assert hd["response_body"] == {"error": "Forbidden"}
