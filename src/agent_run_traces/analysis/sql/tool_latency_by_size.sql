-- Q1b. ... and for which inputs? Latency of each tool by input-size bucket. The last
-- row of each tool pools every call of 256 KiB or more, because a cliff that starts
-- inside one bucket would otherwise be spread thin across two.
WITH t AS (
    SELECT
        tool, duration_s, input_bytes,
        CASE
            WHEN input_bytes < 65536 THEN 1
            WHEN input_bytes < 262144 THEN 2
            WHEN input_bytes < 1048576 THEN 3
            ELSE 4
        END AS bucket
    FROM spans
    WHERE op = 'execute_tool' AND error_type IS NULL AND input_bytes IS NOT NULL
),
labelled AS (
    SELECT * FROM t
    UNION ALL
    SELECT tool, duration_s, input_bytes, 5 AS bucket FROM t WHERE bucket >= 3
)
SELECT
    tool,
    bucket,
    CASE bucket WHEN 1 THEN '<64 KiB' WHEN 2 THEN '64-256 KiB' WHEN 3 THEN '256 KiB-1 MiB'
                WHEN 4 THEN '>=1 MiB' ELSE '>=256 KiB (pooled)' END AS size_bucket,
    count(*) AS n,
    round(quantile_cont(duration_s, 0.5), 3) AS p50_s,
    round(quantile_cont(duration_s, 0.95), 3) AS p95_s,
    min(input_bytes) AS min_bytes
FROM labelled
GROUP BY tool, bucket
ORDER BY tool, bucket;
