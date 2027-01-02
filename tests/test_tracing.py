"""The tracing prototype of ADR 0001, tested against a stand-in for the trace service.

The service is a real HTTP server, so the leak tests search everything that left the
process, whichever route it took.
"""

import asyncio
import base64
import gzip
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, TypedDict

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from langgraph.graph import END, START, StateGraph
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import (
    SpanContext,
    TraceFlags,
    format_span_id,
    format_trace_id,
)

from crew_logger import ConsoleLogConfig, CrewLogger, LLMCall, correlation_manager
from crew_logger.events import EventSubject, Notification
from crew_logger.tracing import (
    TracingConfig,
    TracingConfigError,
    configure_tracing,
    trace_run,
    trace_step,
)
from crew_logger.tracing_langfuse import LangfuseClientError

PRIVATE = "MARKERsecretQUESTION"
PICTURE = base64.b64encode(f"{PRIVATE} picture".encode() * 20).decode()


class Service:
    def __init__(self) -> None:
        self.requests: list[tuple[str, bytes]] = []
        service = self

        class Handler(BaseHTTPRequestHandler):
            def _take(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size)
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                service.requests.append((self.path, body))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST = do_PUT = do_PATCH = _take  # noqa: N815

            def log_message(self, *args: Any) -> None: ...

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def paths(self) -> set[str]:
        return {path for path, _ in self.requests}

    @property
    def sent(self) -> str:
        return b"\n".join(body for _, body in self.requests).decode("latin-1")

    @property
    def spans(self) -> dict[str, Any]:
        found = {}
        for path, body in self.requests:
            if path.endswith("/otel/v1/traces"):
                for resource in ExportTraceServiceRequest.FromString(
                    body
                ).resource_spans:
                    for scope in resource.scope_spans:
                        found.update({span.name: span for span in scope.spans})
        return found


@pytest.fixture
def service():
    running = Service()
    yield running
    running.close()
    configure_tracing(None)


@pytest.fixture(autouse=True)
def fresh_context(monkeypatch):
    monkeypatch.delenv("LANGFUSE_MEDIA_UPLOAD_ENABLED", raising=False)
    for name in ("trace_id_var", "request_id_var", "session_id_var"):
        getattr(correlation_manager, name).set(None)


def start(service: Service, key: str = "", **options: Any):
    """Tracing on a provider the application owns. Langfuse keeps one client for each key."""
    key = key or f"pk-{uuid.uuid4().hex}"
    config = TracingConfig.langfuse(service.url, key, "sk", **options)
    return configure_tracing(config, provider=TracerProvider())


def attributes(span: Any) -> dict[str, Any]:
    return {
        a.key: getattr(a.value, a.value.WhichOneof("value")) for a in span.attributes
    }


# --- one id from notification to log line to trace --------------------------------------


@pytest.fixture
def logger(tmp_path):
    return CrewLogger(
        ConsoleLogConfig(
            output_mode="file",
            destination=str(tmp_path / "log"),
            trace_url="https://traces.example/trace/{trace_id}",
        ),
        "demo",
    )


@pytest.fixture
def lines(tmp_path):
    return lambda: [
        json.loads(line)
        for line in (tmp_path / "log").read_text(encoding="utf-8").splitlines()
    ]


def test_log_lines_carry_the_running_steps_ids(service):
    tracing = start(service)
    with trace_run("run", session_id="conversation-1"):
        in_run = correlation_manager.get_or_create_correlation()
        with trace_step("search", kind="tool"):
            in_step = correlation_manager.get_or_create_correlation()
    after = correlation_manager.get_or_create_correlation()
    tracing.flush()
    run, step = service.spans["run"], service.spans["search"]
    assert (
        in_run.trace_id == in_step.trace_id == run.trace_id.hex() == step.trace_id.hex()
    )
    assert (in_run.span_id, in_step.span_id) == (run.span_id.hex(), step.span_id.hex())
    assert in_step.parent_span_id == run.span_id.hex() == step.parent_span_id.hex()
    assert after.trace_id != in_run.trace_id
    assert (
        attributes(step)["session.id"]
        == attributes(run)["session.id"]
        == "conversation-1"
    )


def test_a_run_inside_a_request_keeps_the_requests_trace_id(service):
    tracing = start(service)
    request = str(uuid.uuid4())
    correlation_manager.start_request(parent_trace_id=request)
    with trace_run("run"):
        pass
    tracing.flush()
    sent = service.spans["run"].trace_id.hex()
    assert sent == request.replace("-", "")
    after = correlation_manager.get_or_create_correlation()
    assert after.trace_id == sent


@pytest.mark.parametrize("in_request", [False, True])
def test_what_is_logged_and_notified_about_a_failed_run_names_its_trace(
    service, logger, lines, in_request
):
    tracing = start(service)
    if in_request:
        correlation_manager.start_request()
        logger.info_sync("request started")
    try:
        with trace_run("run", session_id="c"):
            raise RuntimeError
    except RuntimeError:
        logger.error_sync("turn failed")
        sent = logger.emit_sync(
            Notification(
                type="run.failed",
                tier="milestone",
                subject=EventSubject(kind="run", id="1"),
            )
        )
    tracing.flush()
    trace_id = service.spans["run"].trace_id.hex()
    assert {line["correlation"]["trace_id"] for line in lines()} == {trace_id}
    assert sent.trace_url == f"https://traces.example/trace/{trace_id}"
    correlation_manager.request_id_var.set(None)
    with trace_run("next"):
        pass
    tracing.flush()
    assert service.spans["next"].trace_id.hex() != trace_id


def fail(name: str, session_id: str | None = None) -> None:
    with pytest.raises(RuntimeError), trace_run(name, session_id=session_id):
        raise RuntimeError


def test_a_failed_runs_session_never_reaches_later_work(service):
    """One worker serves many customers, so a session left behind would mix them."""
    tracing = start(service)
    fail("first", "customer-a")
    assert correlation_manager.session_id_var.get() is None
    fail("second")
    with trace_run("outer", session_id="customer-b"):
        fail("inner", "customer-c")
        assert correlation_manager.session_id_var.get() == "customer-b"
    tracing.flush()
    assert "session.id" not in attributes(service.spans["second"])


def test_a_request_after_a_failed_run_is_a_new_trace(service):
    tracing = start(service)
    fail("first", "customer-a")
    correlation_manager.start_request()
    with trace_run("second"):
        pass
    tracing.flush()
    assert service.spans["first"].trace_id != service.spans["second"].trace_id


@pytest.mark.parametrize("on", [False, True])
def test_a_run_inside_a_run_joins_its_trace_and_session(service, on):
    tracing = start(service) if on else None
    with trace_run("outer", session_id="c"):
        outer = correlation_manager.get_or_create_correlation().trace_id
        with trace_run("inner"):
            inner = correlation_manager.get_or_create_correlation().trace_id
            assert correlation_manager.session_id_var.get() == "c"
    assert inner == outer
    if tracing:
        tracing.flush()
        spans = service.spans
        assert spans["inner"].parent_span_id == spans["outer"].span_id


def test_two_runs_in_one_worker_are_two_traces(service):
    tracing = start(service)
    seen = []
    for name in ("first", "second"):
        correlation_manager.get_or_create_correlation()
        with trace_run(name):
            seen.append(correlation_manager.get_or_create_correlation().trace_id)
    tracing.flush()
    assert seen == [service.spans[n].trace_id.hex() for n in ("first", "second")]
    assert seen[0] != seen[1]


def test_a_notification_links_to_the_trace_its_log_lines_name(service, logger, lines):
    tracing = start(service)
    with trace_run("run", session_id="c"):
        logger.info_sync("working")
        sent = logger.emit_sync(
            Notification(
                type="run.done",
                tier="milestone",
                subject=EventSubject(kind="run", id="1"),
            )
        )
    tracing.flush()
    trace_id = service.spans["run"].trace_id.hex()
    assert sent.trace_url == f"https://traces.example/trace/{trace_id}"
    assert sent.session_id == "c"
    assert [line["correlation"]["trace_id"] for line in lines()] == [trace_id] * 2


def test_a_model_call_is_one_log_line_and_one_step(service, logger, lines):
    tracing = start(service)
    with trace_run("run"), LLMCall(logger, request={"model": "m-1"}) as call:
        call.observe(
            {"usage": {"prompt_tokens": 8, "completion_tokens": 3}, "model": "m-1b"}
        )
    tracing.flush()
    step = service.spans["chat.completions"]
    found = attributes(step)
    assert found["gen_ai.usage.input_tokens"] == 8
    assert found["gen_ai.response.model"] == "m-1b"
    assert found["langfuse.observation.type"] == "generation"
    (line,) = lines()
    assert line["correlation"]["span_id"] == step.span_id.hex()


def test_parallel_steps_keep_their_own_ids(service):
    start(service)

    async def step(name: str) -> tuple[str, str]:
        with trace_step(name):
            before = correlation_manager.get_or_create_correlation().span_id
            await asyncio.sleep(0.01)
            return before, correlation_manager.get_or_create_correlation().span_id

    async def main():
        with trace_run("run"):
            return await asyncio.gather(*(step(f"s{i}") for i in range(5)))

    pairs = asyncio.run(main())
    assert all(a == b for a, b in pairs) and len({a for a, _ in pairs}) == 5


def test_a_run_in_an_async_generator_closed_elsewhere_ends_quietly(service):
    tracing = start(service)

    async def turn():
        with trace_run("run"):
            yield 1
            yield 2

    async def main():
        stream = turn()
        await asyncio.create_task(anext(stream))
        await asyncio.create_task(stream.aclose())

    asyncio.run(main())
    tracing.flush()
    assert service.spans["run"].status.code == 0


# --- off, and half configured -----------------------------------------------------------


def test_with_tracing_off_the_same_code_runs_and_ids_still_agree():
    configure_tracing(None)
    with trace_run("run", session_id="c") as run, trace_step("s") as step:
        run.set(stage="x")
        step.set_usage(1, 2)
        first = correlation_manager.get_or_create_correlation().trace_id
        assert correlation_manager.get_or_create_correlation().trace_id == first
        assert correlation_manager.session_id_var.get() == "c"


def test_half_a_configuration_refuses_to_start():
    assert TracingConfig.from_environ({}) is None
    with pytest.raises(TracingConfigError):
        TracingConfig.from_environ({"LANGFUSE_PUBLIC_KEY": "pk"})


def test_a_run_has_no_unsent_parent(service):
    """The request's own span is not exported, so the run must not point at it."""
    tracing = start(service)
    web = tracing.provider.get_tracer("web")
    with web.start_as_current_span("POST"), trace_run("run"), trace_step("step"):
        pass
    tracing.flush()
    spans = service.spans
    assert set(spans) == {"run", "step"}
    assert spans["run"].parent_span_id == b""
    assert spans["step"].parent_span_id == spans["run"].span_id


def test_a_request_the_run_makes_in_process_is_not_part_of_the_run(service):
    tracing = start(service)
    web = tracing.provider.get_tracer("web")
    request = web.start_as_current_span("POST /tool", context=Context())
    with trace_run("run"), request as span:
        inner = span.get_span_context()
        line = correlation_manager.get_or_create_correlation()
        assert line.span_id != format_span_id(inner.span_id)
    tracing.flush()
    assert set(service.spans) == {"run"}
    assert service.spans["run"].trace_id.hex() != format_trace_id(inner.trace_id)


def test_configuring_again_sends_each_step_once(service):
    key = f"pk-{uuid.uuid4().hex}"
    first = start(service, key)
    config = TracingConfig.langfuse(service.url, key, "sk")
    second = configure_tracing(config, provider=first.provider)
    with trace_run("run"):
        pass
    second.flush()
    assert len(service.requests) == 1


# --- nothing private leaves ---------------------------------------------------------------


def own_steps() -> None:
    """Content in every place a span has, written by us and by someone else's library."""
    other = trace.get_current_span
    with pytest.raises(RuntimeError), trace_run("run", session_id="c") as run:
        run.set_content(input=PRIVATE, output=PRIVATE)
        run.set(stage="triage", note=PRIVATE)
        span = other()
        span.set_attribute("gen_ai.input.messages", PRIVATE)
        span.set_attribute("gen_ai.request.model", f"{PRIVATE} is not a model name")
        span.set_attribute(
            "langfuse.observation.usage_details", json.dumps({"input": 3, "x": PRIVATE})
        )
        span.add_event(PRIVATE, {"gen_ai.prompt": PRIVATE})
        span.add_link(SpanContext(1, 1, False, TraceFlags(1)), {"why": PRIVATE})
        with trace_step(f"please answer {PRIVATE} for me"):
            pass
        raise RuntimeError(PRIVATE)


class State(TypedDict, total=False):
    messages: list[Any]
    answer: str


@tool
def lookup(query: str) -> str:
    """Look something up."""
    return f"found {query}"


def graph(fail: bool):
    model = FakeListChatModel(responses=[f"answer {PRIVATE}"])

    def think(state: State) -> State:
        reply = model.invoke(state["messages"])
        lookup.invoke({"query": PRIVATE})
        correlation_manager.get_or_create_correlation()
        if fail:
            raise RuntimeError(f"could not answer {PRIVATE}")
        return {"answer": str(reply.content)}

    built = StateGraph(State)
    built.add_node("think", think)
    built.add_edge(START, "think")
    built.add_edge("think", END)
    return built.compile()


def run_graph(key: str, *, fail: bool = False) -> None:
    picture = {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{PICTURE}"},
    }
    message = HumanMessage([{"type": "text", "text": PRIVATE}, picture])
    config = {
        "callbacks": [CallbackHandler(public_key=key)],
        "run_name": "turn",
        "metadata": {"langfuse_session_id": "c", "note": PRIVATE},
    }
    try:
        graph(fail).invoke({"messages": [message]}, config)
    except RuntimeError:
        assert fail


def leaked(service: Service) -> bool:
    return PRIVATE in service.sent or PICTURE[:40] in service.sent


def test_our_own_steps_leak_nothing(service):
    tracing = start(service, allow=frozenset({"stage"}))
    own_steps()
    tracing.flush()
    run = service.spans["run"]
    assert not leaked(service)
    assert attributes(run)["stage"] == "triage"
    assert attributes(run)["error.type"] == "RuntimeError"
    assert json.loads(attributes(run)["langfuse.observation.usage_details"]) == {
        "input": 3
    }
    assert "[withheld]" in service.spans


@pytest.mark.parametrize("fail", [False, True])
def test_a_langgraph_run_through_langfuses_callback_leaks_nothing(service, fail):
    key = f"pk-{uuid.uuid4().hex}"
    tracing = start(service, key)
    with trace_run("run", session_id="c"):
        run_graph(key, fail=fail)
    tracing.flush()
    assert {"run", "turn", "think", "FakeListChatModel", "lookup"} <= set(service.spans)
    assert len({span.trace_id for span in service.spans.values()}) == 1
    assert not leaked(service)
    assert service.paths == {"/api/public/otel/v1/traces"}


def test_the_leak_check_can_fail(service):
    """Langfuse set up the ordinary way sends the text, and the picture by another route."""
    key = f"pk-{uuid.uuid4().hex}"
    client = Langfuse(
        base_url=service.url,
        public_key=key,
        secret_key=key,
        tracer_provider=TracerProvider(),
    )
    run_graph(key)
    client.flush()
    assert leaked(service)
    assert any("media" in path for path in service.paths)


def test_a_langfuse_client_made_earlier_is_refused(service):
    """Langfuse would keep that client and go on sending content with it."""
    key = f"pk-{uuid.uuid4().hex}"
    Langfuse(
        base_url=service.url,
        public_key=key,
        secret_key=key,
        tracer_provider=TracerProvider(),
    )
    with pytest.raises(LangfuseClientError):
        start(service, key)


def test_capture_cannot_be_turned_off_while_running(service):
    """The client that uploads pictures keeps the setting it was made with."""
    key = f"pk-{uuid.uuid4().hex}"
    first = start(service, key, capture_content=True)
    config = TracingConfig.langfuse(service.url, key, "sk")
    with pytest.raises(LangfuseClientError):
        configure_tracing(config, provider=first.provider)
    with trace_run("run"):
        pass
    first.flush()
    assert set(service.spans) == {"run"}, (
        "the refusal must leave the old set-up working"
    )


KEY_SHAPE = "-".join(["sk", "live", "made", "up", "value"])


@pytest.mark.parametrize(
    "name, value",
    [
        ("stage", [*PRIVATE.split("s"), "wire", "money"]),
        ("stage", KEY_SHAPE),
        ("gen_ai.tool.name", "C:/Users/someone/payroll.xlsx"),
        ("gen_ai.response.finish_reasons", PRIVATE.encode()),
        ("gen_ai.response.finish_reasons", ["pay", "them", "all", "the", "money"]),
        ("langfuse.observation.usage_details", json.dumps({"pay": 1, "them": 1})),
    ],
)
def test_content_in_an_allowed_attribute_is_withheld(service, name, value):
    tracing = start(service, allow=frozenset({"stage"}))
    with trace_run("run") as run:
        run.set(**{name: value})
    tracing.flush()
    assert attributes(service.spans["run"]).get(name) in (None, "{}")


def test_the_resource_and_the_library_name_are_checked_too(service):
    resource = Resource({"service.name": "shop", "process.command_line": PRIVATE})
    config = TracingConfig.langfuse(service.url, f"pk-{uuid.uuid4().hex}", "sk")
    tracing = configure_tracing(config, provider=TracerProvider(resource=resource))
    library = tracing.provider.get_tracer(f"please {PRIVATE}", f"v {PRIVATE}")
    with trace_run("run"), library.start_as_current_span(KEY_SHAPE):
        pass
    tracing.flush()
    assert not leaked(service) and KEY_SHAPE not in service.sent
    assert "shop" in service.sent and "[withheld]" in service.spans


def test_captured_content_is_still_redacted_by_name(service):
    tracing = start(service, capture_content=True)
    with trace_run("run") as run:
        run.set(api_key=PRIVATE, note="kept")
    tracing.flush()
    assert "kept" in service.sent and not leaked(service)


def test_content_leaves_only_when_the_application_asks(service):
    tracing = start(service, capture_content=True)
    own_steps()
    tracing.flush()
    assert leaked(service)


def test_spans_outside_a_run_are_not_exported(service):
    tracing = start(service)
    with tracing.provider.get_tracer("other").start_as_current_span("GET /health"):
        pass
    with trace_run("run"):
        pass
    tracing.flush()
    assert set(service.spans) == {"run"}
