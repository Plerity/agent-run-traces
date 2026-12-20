-- Q3. Which runs looped? One row per run: the most-repeated identical tool call
-- (same tool, same argument digest) and whether the repeat guard fired.
WITH rep AS (
    SELECT trace_id, tool, args_digest, count(DISTINCT call_id) AS c
    FROM spans
    WHERE op = 'execute_tool'
    GROUP BY trace_id, tool, args_digest
),
top AS (
    SELECT trace_id, max(c) AS max_repeat, arg_max(tool, c) AS repeated_tool FROM rep GROUP BY trace_id
),
blocked AS (
    SELECT trace_id, count(*) AS repeat_blocks
    FROM spans
    WHERE op = 'guard'
      AND attrs['agent_run.guard.rule_id'] = 'repeat-call-limit'
      AND attrs['agent_run.guard.decision'] = 'blocked'
    GROUP BY trace_id
),
ver AS (
    SELECT trace_id, any_value(attrs['gen_ai.prompt.version']) AS prompt_version
    FROM spans WHERE op = 'chat' GROUP BY trace_id
)
SELECT
    r.run_id, r.task_type, r.outcome, r.total_tokens, round(r.duration_s, 2) AS duration_s,
    coalesce(top.max_repeat, 0) AS max_repeat, top.repeated_tool,
    coalesce(blocked.repeat_blocks, 0) AS repeat_blocks, ver.prompt_version
FROM runs r
LEFT JOIN top USING (trace_id)
LEFT JOIN blocked USING (trace_id)
LEFT JOIN ver USING (trace_id)
ORDER BY r.run_id;
