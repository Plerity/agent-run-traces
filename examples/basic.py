"""Trace any agent loop: one run, a model call, a guard decision, a tool that fails once and is retried."""

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_run_traces import Instrumentor, RetryPolicy, ToolError, new_provider

exporter = InMemorySpanExporter()
provider = new_provider(exporter=exporter, batch=False)  # in real use: configure_tracing(), which exports OTLP/HTTP
inst = Instrumentor(provider.get_tracer("example"), agent_name="example-agent")

attempts = {"n": 0}


@inst.tool("lookup", size_of=lambda args: len(args["customer_id"]), retry=RetryPolicy(max_attempts=3, backoff_s=0.01))
def lookup(customer_id: str) -> dict:
    attempts["n"] += 1
    if attempts["n"] < 2:
        raise ToolError("upstream_unavailable", retriable=True)  # the message is never exported, only this type
    return {"plan": "basic"}


with inst.run(task_type="demo", run_id="run-1") as run:
    messages = [{"role": "user", "content": "What plan is customer-7 on?"}]
    with inst.model_call(model="example-model", provider="example", messages=messages, step=0) as call:
        call.first_chunk()
        call.finish(input_tokens=120, output_tokens=18, finish_reason="tool_calls", output={"tool": "lookup"})
    inst.record_guard("tool-allowlist", True, target="lookup")
    lookup("customer-7")
    run.set_outcome("success")

provider.shutdown()
for span in sorted(exporter.get_finished_spans(), key=lambda s: s.start_time):
    keep = {k: v for k, v in span.attributes.items() if k in ("error.type", "agent_run.retry.attempt", "agent_run.guard.decision")}
    print(f"{span.name:<34} {keep}")
