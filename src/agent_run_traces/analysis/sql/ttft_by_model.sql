-- Q5. Time to first chunk by model (streaming calls that reported one).
SELECT
    model,
    count(*) AS n,
    round(quantile_cont(ttft_s, 0.5), 3) AS p50_s,
    round(quantile_cont(ttft_s, 0.95), 3) AS p95_s
FROM spans
WHERE op = 'chat' AND ttft_s IS NOT NULL
GROUP BY model
ORDER BY p50_s DESC, model;
