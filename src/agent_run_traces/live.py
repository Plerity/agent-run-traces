"""Live mode: the same agent loop against a real model, over made-up in-process tools.

The tools return deterministic fake results and do no I/O, so the tool spans are
short; what is real here is the model: its token counts, time to first chunk,
stop reasons and the calls it chooses to make. Keys are read from the environment
by the provider SDKs (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`) and are never printed
or recorded.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import random
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from .agent import GuardPolicy, Task, run_agent
from .instrument import Instrumentor, RetryPolicy
from .tracing import MultiExporter, OtlpJsonFileExporter, new_provider

TOOL_DEFS: list[dict[str, Any]] = [
    {"name": "search_index", "description": "Search the index. Returns up to three matching record ids.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "fetch_record", "description": "Fetch one record by id.",
     "parameters": {"type": "object", "properties": {"record_id": {"type": "string"}}, "required": ["record_id"]}},
    {"name": "lookup_inventory", "description": "Stock level for a SKU.",
     "parameters": {"type": "object", "properties": {"sku": {"type": "string"}}, "required": ["sku"]}},
    {"name": "calc_quote", "description": "Price quote for a SKU and a quantity.",
     "parameters": {"type": "object", "properties": {"sku": {"type": "string"}, "quantity": {"type": "integer"}}, "required": ["sku", "quantity"]}},
    {"name": "parse_document", "description": "Extract the headings and word count of a document by id.",
     "parameters": {"type": "object", "properties": {"doc_id": {"type": "string"}}, "required": ["doc_id"]}},
    {"name": "resize_image", "description": "Resize an image by id to a width in pixels.",
     "parameters": {"type": "object", "properties": {"image_id": {"type": "string"}, "width": {"type": "integer"}}, "required": ["image_id", "width"]}},
    {"name": "export_report", "description": "Export a report with a title. Returns a file id.",
     "parameters": {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}},
]


def _h(*parts: object) -> int:
    return int.from_bytes(hashlib.sha256("|".join(map(str, parts)).encode()).digest()[:4], "big")


def _tool_impls() -> dict[str, Any]:
    def search_index(query: str) -> dict[str, Any]:
        return {"matches": [f"rec-{_h(query, i) % 900 + 100}" for i in range(3)]}

    def fetch_record(record_id: str) -> dict[str, Any]:
        n = _h(record_id)
        return {"record_id": record_id, "status": ["open", "pending", "closed"][n % 3], "priority": n % 4 + 1, "title": f"Record {n % 1000}"}

    def lookup_inventory(sku: str) -> dict[str, Any]:
        return {"sku": sku, "in_stock": _h(sku) % 120}

    def calc_quote(sku: str, quantity: int) -> dict[str, Any]:
        unit = (_h(sku) % 9000 + 500) / 100
        return {"sku": sku, "quantity": quantity, "unit_price": unit, "total": round(unit * quantity, 2)}

    def parse_document(doc_id: str) -> dict[str, Any]:
        n = _h(doc_id)
        return {"doc_id": doc_id, "headings": [f"Section {i + 1}" for i in range(n % 4 + 2)], "words": n % 4000 + 300}

    def resize_image(image_id: str, width: int) -> dict[str, Any]:
        return {"image_id": image_id, "width": width, "height": width * 3 // 4}

    def export_report(title: str) -> dict[str, Any]:
        return {"file_id": f"file-{_h(title) % 10000}", "title": title}

    return {f.__name__: f for f in (search_index, fetch_record, lookup_inventory, calc_quote, parse_document, resize_image, export_report)}


def _task_for(i: int, rng: random.Random) -> Task:
    n = rng.randrange(100, 999)
    kinds = [
        ("condense_doc", f"Condense document doc-{n}: parse it, then fetch record rec-{n} for context, and give a two-sentence abstract."),
        ("triage_ticket", f"Triage the ticket about 'late delivery {n}': search for related records, fetch the first match, and give its status and priority."),
        ("quote_order", f"A customer wants 12 units of SKU-{n}. Check stock and give a total price."),
        ("plan_trip", f"Plan an order for SKU-{n} and SKU-{n + 1}: check stock for both, quote 5 units of each, and export a report titled 'order {n}'."),
        ("process_upload", f"Resize image img-{n} to 640 pixels wide, parse document doc-{n}, then export a report titled 'upload {n}'."),
    ]
    task_type, prompt = kinds[i % len(kinds)]
    return Task(run_id=f"live-{i:03d}", task_type=task_type, prompt=prompt)


def _q(store: Any, sql: str) -> list[Any]:
    return store.con.execute(sql).fetchall()


def run_live(a: Any) -> int:
    from .analysis.schema import check_coverage
    from .analysis.store import SpanStore

    provider_name = getattr(a, "provider_name", None) or ("anthropic" if a.provider == "anthropic" else "openai")
    exporters: list[Any] = []
    spans_out = Path(a.spans_out) if a.spans_out else Path(tempfile.mkdtemp(prefix="agent-run-traces-live-")) / "spans.jsonl"
    spans_out.parent.mkdir(parents=True, exist_ok=True)
    spans_out.unlink(missing_ok=True)
    exporters.append(OtlpJsonFileExporter(spans_out))
    if a.otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporters.append(OTLPSpanExporter(endpoint=a.otlp_endpoint))
    provider = new_provider("live-agent-service", exporter=MultiExporter(exporters), resource_attributes={"service.instance.id": "live"})
    inst = Instrumentor(provider.get_tracer("agent_run_traces"), agent_name="live-agent")

    if a.provider == "anthropic":
        import anthropic

        from .adapters.anthropic import AnthropicModel

        model: Any = AnthropicModel(inst, anthropic.Anthropic(), a.model, max_tokens=a.max_tokens)
    else:
        import openai

        from .adapters.openai_compat import OpenAICompatModel

        client = openai.OpenAI(base_url=a.base_url, api_key=os.environ.get("OPENAI_API_KEY", "not-needed"), timeout=300.0)
        model = OpenAICompatModel(inst, client, a.model, provider_name=provider_name, max_tokens=a.max_tokens)

    policy_retry = RetryPolicy(max_attempts=1)
    sizes = {"search_index": "query", "fetch_record": "record_id", "lookup_inventory": "sku", "calc_quote": "sku",
             "parse_document": "doc_id", "resize_image": "image_id", "export_report": "title"}
    tools = {
        name: inst.tool(name, size_of=lambda args, k=sizes[name]: len(str(args.get(k, ""))), retry=policy_retry)(fn)
        for name, fn in _tool_impls().items()
    }
    rng = random.Random(a.seed)
    outcomes: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    for i in range(a.runs):
        try:
            outcomes[run_agent(inst, model, tools, _task_for(i, rng), policy=GuardPolicy(list(tools), repeat_limit=4),
                               tool_defs=TOOL_DEFS, max_steps=8)] += 1
        except Exception as exc:  # a model or network failure ends this run only; the span already carries error.type
            errors[type(exc).__name__] += 1
    provider.shutdown()

    store = SpanStore(spans_out)
    per_model = [
        {"model": r[0], "calls": r[1], "input_tokens": r[2], "output_tokens": r[3], "ttft_p50_s": r[4], "ttft_p95_s": r[5],
         "call_p50_s": r[6], "call_p95_s": r[7], "calls_with_error": r[8]}
        for r in _q(store,
            "SELECT model, count(*), sum(input_tokens), sum(output_tokens), "
            "round(quantile_cont(ttft_s, 0.5), 3), round(quantile_cont(ttft_s, 0.95), 3), "
            "round(quantile_cont(duration_s, 0.5), 3), round(quantile_cont(duration_s, 0.95), 3), "
            "count(*) FILTER (WHERE error_type IS NOT NULL) FROM spans WHERE op = 'chat' GROUP BY model")
    ]
    run_rows = _q(store, "SELECT round(quantile_cont(duration_s, 0.5), 2), round(quantile_cont(duration_s, 0.95), 2) FROM runs")[0]
    resp_models = [r[0] for r in _q(store, "SELECT DISTINCT attrs['gen_ai.response.model'] FROM spans WHERE op = 'chat' AND attrs['gen_ai.response.model'] IS NOT NULL")]
    cov = check_coverage(store)
    summary = {
        "run_date_utc": dt.datetime.now(dt.UTC).date().isoformat(),
        "provider": provider_name,
        "requested_model": a.model,
        "response_models": resp_models,
        "runs_requested": a.runs,
        "outcomes": dict(outcomes),
        "runs_ended_by_exception": dict(errors),
        "counts": store.counts(),
        "run_duration_p50_s": run_rows[0],
        "run_duration_p95_s": run_rows[1],
        "per_model": per_model,
        "attribute_coverage": round(cov["coverage"], 4),
        "coverage_violations": cov["violations"][:5],
    }
    from .cli import _dump

    _dump(summary, a.out)
    print(f"{provider_name}/{a.model}: {sum(outcomes.values())} runs {dict(outcomes)}, errors {dict(errors)}; spans {store.counts()['spans']}")
    for m in per_model:
        print(f"  {m['model']}: {m['calls']} calls, tokens in {m['input_tokens']} out {m['output_tokens']}, ttft p50 {m['ttft_p50_s']} s, call p50 {m['call_p50_s']} s")
    return 0
