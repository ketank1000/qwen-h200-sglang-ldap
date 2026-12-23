#!/bin/bash
# Monthly usage per person as a CSV file. Example: ./usage-report.sh 2026-12
set -euo pipefail
month="${1:-$(date +%Y-%m)}"
[[ "$month" =~ ^[0-9]{4}-(0[1-9]|1[0-2])$ ]] || { echo "Use a month like 2026-12"; exit 1; }
out="usage-$month.csv"
kubectl -n llm exec db-0 -- psql -U litellm litellm --csv -v ON_ERROR_STOP=1 -c "
  SELECT user_id, SUM(api_requests) AS requests, SUM(failed_requests) AS failed,
         SUM(prompt_tokens) AS tokens_in, SUM(completion_tokens) AS tokens_out,
         MAX(date) AS last_used
  FROM \"LiteLLM_DailyUserSpend\"
  WHERE date LIKE '$month-%'
  GROUP BY user_id ORDER BY SUM(prompt_tokens + completion_tokens) DESC" > "$out"
echo "Saved $out"
