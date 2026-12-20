-- Q4b. What do retries cost? Time in failed attempts plus the backoff waits that
-- followed them, per tool. A backoff is matched to the failed attempt that ended
-- where the backoff began (same trace, within 5 ms).
WITH failed AS (
    SELECT trace_id, span_id, tool, duration_s, end_ns
    FROM spans WHERE op = 'execute_tool' AND error_type IS NOT NULL
),
back AS (
    SELECT trace_id, start_ns, duration_s FROM spans WHERE op = 'backoff'
),
joined AS (
    SELECT f.tool, f.duration_s AS failed_s, b.duration_s AS backoff_s
    FROM failed f
    LEFT JOIN back b ON b.trace_id = f.trace_id AND abs(CAST(b.start_ns AS HUGEINT) - CAST(f.end_ns AS HUGEINT)) < 5000000
),
total AS (SELECT sum(duration_s) AS all_run_s FROM runs)
SELECT
    tool,
    count(*) AS failed_attempts,
    count(backoff_s) AS retries_waited,
    round(sum(failed_s), 2) AS time_in_failed_attempts_s,
    round(coalesce(sum(backoff_s), 0), 2) AS time_in_backoff_s,
    round(sum(failed_s) + coalesce(sum(backoff_s), 0), 2) AS retry_cost_s,
    round(100.0 * (sum(failed_s) + coalesce(sum(backoff_s), 0)) / (SELECT all_run_s FROM total), 2) AS pct_of_all_run_time
FROM joined
GROUP BY tool
ORDER BY retry_cost_s DESC, tool;
