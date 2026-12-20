-- Q4a. Failure rate per tool attempt, and how many calls recovered on a retry.
SELECT
    tool,
    count(*) AS attempts,
    count(*) FILTER (WHERE error_type IS NOT NULL) AS failed_attempts,
    round(count(*) FILTER (WHERE error_type IS NOT NULL) * 1.0 / count(*), 4) AS failure_rate,
    count(*) FILTER (WHERE attempt > 1) AS retry_attempts,
    count(*) FILTER (WHERE attempt > 1 AND error_type IS NULL) AS retries_that_succeeded,
    mode(error_type) FILTER (WHERE error_type IS NOT NULL) AS common_error
FROM spans
WHERE op = 'execute_tool'
GROUP BY tool
ORDER BY failure_rate DESC, tool;
