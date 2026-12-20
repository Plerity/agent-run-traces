-- Load OTLP/JSON span files (one `resourceSpans` document per line, as written by the
-- OpenTelemetry Collector's file exporter or by this library's own file exporter)
-- into a flat table. Parameter $1 is a list of file paths or globs (.jsonl or .jsonl.gz).
--
-- Enum fields are read as text so both spellings load: the Collector writes small
-- integers, protobuf JSON writes names such as SPAN_KIND_CLIENT.

CREATE OR REPLACE TEMP TABLE raw_otlp AS
SELECT unnest(resourceSpans) AS rs
FROM read_json(
    $1,
    format = 'newline_delimited',
    union_by_name = true,
    columns = {
        resourceSpans: 'STRUCT(
            scopeSpans STRUCT(
                spans STRUCT(
                    traceId VARCHAR, spanId VARCHAR, parentSpanId VARCHAR, name VARCHAR, kind VARCHAR,
                    startTimeUnixNano VARCHAR, endTimeUnixNano VARCHAR,
                    attributes STRUCT("key" VARCHAR, "value" STRUCT(
                        stringValue VARCHAR, intValue VARCHAR, doubleValue DOUBLE, boolValue BOOLEAN,
                        arrayValue STRUCT("values" STRUCT(stringValue VARCHAR, intValue VARCHAR, doubleValue DOUBLE, boolValue BOOLEAN)[])
                    ))[],
                    events STRUCT(timeUnixNano VARCHAR, name VARCHAR)[],
                    status STRUCT(code VARCHAR, message VARCHAR)
                )[]
            )[]
        )[]'
    }
);

CREATE OR REPLACE TEMP TABLE span_rows AS
WITH scopes AS (SELECT unnest(rs.scopeSpans) AS ss FROM raw_otlp),
     flat AS (SELECT unnest(ss.spans) AS s FROM scopes)
SELECT
    s.traceId AS trace_id,
    s.spanId AS span_id,
    nullif(s.parentSpanId, '') AS parent_span_id,
    s.name AS name,
    CASE s.kind WHEN 'SPAN_KIND_INTERNAL' THEN 'INTERNAL' WHEN '1' THEN 'INTERNAL'
                WHEN 'SPAN_KIND_CLIENT' THEN 'CLIENT' WHEN '3' THEN 'CLIENT'
                WHEN 'SPAN_KIND_SERVER' THEN 'SERVER' WHEN '2' THEN 'SERVER'
                ELSE coalesce(s.kind, 'UNSPECIFIED') END AS kind,
    CAST(s.startTimeUnixNano AS UBIGINT) AS start_ns,
    CAST(s.endTimeUnixNano AS UBIGINT) AS end_ns,
    (CAST(s.endTimeUnixNano AS HUGEINT) - CAST(s.startTimeUnixNano AS HUGEINT)) / 1e9 AS duration_s,
    CASE coalesce(s.status.code, '') WHEN 'STATUS_CODE_ERROR' THEN 'ERROR' WHEN '2' THEN 'ERROR'
                                     WHEN 'STATUS_CODE_OK' THEN 'OK' WHEN '1' THEN 'OK' ELSE 'UNSET' END AS status,
    map_from_entries(list_transform(coalesce(s.attributes, []), lambda a: {
        'k': a."key",
        'v': coalesce(
            a."value".stringValue, a."value".intValue, CAST(a."value".doubleValue AS VARCHAR),
            CAST(a."value".boolValue AS VARCHAR),
            list_aggregate(list_transform(a."value".arrayValue."values", lambda x: coalesce(x.stringValue, x.intValue)), 'string_agg', ',')
        )
    })) AS attrs,
    len(coalesce(s.events, [])) AS n_events
FROM flat;

CREATE OR REPLACE TEMP VIEW spans AS
SELECT
    *,
    coalesce(
        attrs['gen_ai.operation.name'],
        CASE WHEN name LIKE 'agent_run.guard %' THEN 'guard' WHEN name = 'agent_run.backoff' THEN 'backoff' END
    ) AS op,
    attrs['gen_ai.tool.name'] AS tool,
    coalesce(attrs['gen_ai.tool.call.id'], attrs['agent_run.tool.call_id']) AS call_id,
    attrs['gen_ai.request.model'] AS model,
    attrs['agent_run.tool.args.digest'] AS args_digest,
    TRY_CAST(attrs['agent_run.tool.input.size_bytes'] AS BIGINT) AS input_bytes,
    TRY_CAST(attrs['agent_run.retry.attempt'] AS BIGINT) AS attempt,
    attrs['error.type'] AS error_type,
    TRY_CAST(attrs['gen_ai.response.time_to_first_chunk'] AS DOUBLE) AS ttft_s,
    TRY_CAST(attrs['gen_ai.usage.input_tokens'] AS BIGINT) AS input_tokens,
    TRY_CAST(attrs['gen_ai.usage.output_tokens'] AS BIGINT) AS output_tokens
FROM span_rows;

-- Run-level queries count repeats and tokens per trace, so they assume one run per trace. A trace that
-- holds more than one run (a batch job wrapped in one application span, say) is not analysed at run level:
-- it is listed in multi_run_traces and left out of `runs`, instead of being summed into one false run.
CREATE OR REPLACE TEMP VIEW run_spans AS
SELECT * FROM spans WHERE op = 'invoke_agent' AND attrs['agent_run.run.id'] IS NOT NULL;

CREATE OR REPLACE TEMP VIEW multi_run_traces AS
SELECT trace_id, count(*) AS runs FROM run_spans GROUP BY trace_id HAVING count(*) > 1;

CREATE OR REPLACE TEMP VIEW runs AS
SELECT
    trace_id,
    attrs['agent_run.run.id'] AS run_id,
    attrs['agent_run.task.type'] AS task_type,
    attrs['agent_run.run.outcome'] AS outcome,
    duration_s,
    coalesce(input_tokens, 0) AS input_tokens,
    coalesce(output_tokens, 0) AS output_tokens,
    coalesce(input_tokens, 0) + coalesce(output_tokens, 0) AS total_tokens
FROM run_spans
WHERE trace_id NOT IN (SELECT trace_id FROM multi_run_traces);
