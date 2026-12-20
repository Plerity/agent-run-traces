-- Q2. Which task type burns the most tokens per successful run?
-- "per success" divides ALL tokens the task type used (failed and looped runs
-- included) by the number of successful runs, so wasted tokens are charged to the type.
SELECT
    task_type,
    count(*) AS runs,
    count(*) FILTER (WHERE outcome = 'success') AS successful_runs,
    sum(total_tokens) AS total_tokens,
    round(avg(total_tokens) FILTER (WHERE outcome = 'success'), 0) AS tokens_per_successful_run,
    round(sum(total_tokens) * 1.0 / nullif(count(*) FILTER (WHERE outcome = 'success'), 0), 0) AS tokens_per_success_all_runs,
    sum(total_tokens) FILTER (WHERE outcome <> 'success') AS tokens_in_unsuccessful_runs
FROM runs
GROUP BY task_type
ORDER BY tokens_per_success_all_runs DESC, task_type;
