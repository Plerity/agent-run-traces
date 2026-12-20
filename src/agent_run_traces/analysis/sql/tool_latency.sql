-- Q1. Which tool is slowest at p95? (successful attempts only)
SELECT
    tool,
    count(*) AS n,
    round(quantile_cont(duration_s, 0.5), 3) AS p50_s,
    round(quantile_cont(duration_s, 0.95), 3) AS p95_s,
    round(max(duration_s), 3) AS max_s
FROM spans
WHERE op = 'execute_tool' AND error_type IS NULL
GROUP BY tool
ORDER BY p95_s DESC, tool;
