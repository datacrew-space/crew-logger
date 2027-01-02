# ADR 0001: Optional agent tracing

- **Status:** Proposed. No code is written until this is accepted.
- **Date:** 2027-01-01

## Context

crew-logger records what happened: log lines, and notifications about them. It does not show how an agent
run unfolded: which step called which model or tool, in what order, how long each took and what it cost.
That is a trace, a tree of timed steps.

DataCrew applications that run agents each solve this alone. They repeat the same four pieces of code:
connecting to the trace service, switching off cleanly when it is not configured, keeping prompts and
customer data out of it, and attaching the conversation id. Two applications have already made different
privacy choices. Their trace ids do not match the ids in their logs, so nobody can go from a log line or a
notification to the trace it belongs to.

crew-logger already holds the parts that should be shared: trace and session ids carried through async code
(`CorrelationManager`), redaction by name, and `trace_url` links on notifications.

The LangSmith handler did not solve this. It copied each log line to LangSmith as a separate run, with no
tree and no timing of steps, and 3.0.0 removes it. A trace is not another destination for log lines.

## Options

| | Option | For | Against |
|---|---|---|---|
| A | Leave tracing in each application | No work, no new dependency | The repeated code and the different privacy choices stay. Logs and traces stay unlinked. |
| **B** | **A small optional layer on OpenTelemetry** | One set of ids, one privacy rule, works with Langfuse and any other OTLP service | OpenTelemetry's names for AI steps are still marked "Development" and can change |
| C | A small optional layer on the Langfuse SDK | Langfuse recommends its SDK for Python; it has ready-made framework callbacks | Every user is tied to one vendor, and the SDK brings more packages than B |
| D | Write our own tracer | Full control | Rebuilds something that exists |

## Decision

Option B, as an optional extra: `pip install "crew-logger[tracing]"`. Logging without the extra does not
change and gains no dependency. Traces go to Langfuse through its OpenTelemetry endpoint.

The layer does three things.

### 1. Mark a run and its steps

```python
with trace_run("answer-question", session_id=conversation_id):
    with trace_step("search", kind="tool"):
        ...
    with trace_step("draft", kind="llm", model="example-model") as step:
        step.set_usage(input_tokens=812, output_tokens=96)
```

- Inside a run, every log line carries the run's trace id and the current step's span id.
- crew-logger's own trace ids are UUIDs, which are already 128 bits. Without the dashes they are valid
  OpenTelemetry trace ids. An id received from another service that is not 32 hex characters is hashed into
  one. Inside a run, logs and `trace_url` use the OpenTelemetry form, so the link opens the right trace.
- Today each log line gets its own span id, chained to the line before it. Outside a run that stays. Inside
  a run the real tree replaces it.
- The session id is set on every span, because Langfuse filters by session on each step. It is not sent as
  OpenTelemetry baggage, which would pass it on to third-party APIs.

### 2. Keep content out by default

- A span leaves the process with names, kinds, timings, model, token counts, status, ids and the error's
  type. Prompts, answers, tool inputs and outputs, and error messages are withheld.
- The rule is a list of what may leave. Anything not on the list is dropped, so a new attribute added by a
  framework is withheld until someone allows it.
- It runs at export, over every span that crew-logger exports, including ones that frameworks create.
- OpenTelemetry records an exception's message by default, in a span event and in the span's status. Both
  are removed. Span names are written by the developer and must not contain user data.
- An application can turn content on with `capture_content=True`. Redaction by name still applies, but it
  cannot find personal data inside free text, so each application decides this for itself.

### 3. Connect from configuration

- The service address and credentials come from configuration. With none set, tracing is off and the same
  code runs without sending anything.
- There is no default address. Half a configuration is an error at start-up, so traces cannot go to the
  wrong place.
- If the trace service is slow or down, the application carries on and the failure is reported on stderr.
- If the application already set up OpenTelemetry, crew-logger uses that setup and does not replace it.

### Not included

Dashboards, prompt management, evaluations, sampling rules, metrics, and the TypeScript package.

## Consequences

- One id leads from a notification to its log lines to its trace.
- crew-logger takes on a dependency that releases often. The extra must accept a wide OpenTelemetry range:
  some agent libraries pin an exact exporter version, and a narrow range would make the two impossible to
  install together.
- The names OpenTelemetry uses for AI steps can change. They are kept in one module.

## Open question for the prototype

Applications built on a framework such as LangChain can get their steps from Langfuse's callback, which
sends spans through Langfuse's own exporter. Our export rule would not see those. The privacy rule therefore
has to be one function that works both in our exporter and in Langfuse's masking hook. That hook cannot
change span events, where OpenTelemetry stores exception messages. The prototype has to show that nothing
leaks this way. If something does, this ADR is revised before anything is released.

## Rollout and exit test

1. Prototype in one existing application that already sends traces to Langfuse.
2. Move a second application, one that uses OpenTelemetry directly.
3. Release only if both can delete most of their own tracing code, no withheld content appears in a captured
   export, and a log line's id opens its trace.

If step 3 fails, choose option A: keep the applications' own code and write down the shared privacy rule.

## Sources

- [Langfuse: OpenTelemetry endpoint and attributes](https://langfuse.com/integrations/native/opentelemetry)
- [Langfuse: masking](https://langfuse.com/docs/observability/features/masking)
- [Langfuse: trace ids](https://langfuse.com/docs/observability/features/trace-ids-and-distributed-tracing)
- [OpenTelemetry: conventions for generative AI](https://github.com/open-telemetry/semantic-conventions-genai/tree/main/docs/gen-ai)
- [W3C Trace Context](https://www.w3.org/TR/trace-context/)
