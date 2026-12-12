-- Read-only token usage report (docs/runbooks/token-usage.md). Run on the server:
--   docker exec -i chief-of-staff-prod-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -F "|"' < token_usage.sql
SET default_transaction_read_only = on;
SET statement_timeout = '60s';
\echo == chat by model/tier: model|tier|replies|input|cache_write|cache_read|output|first|last
SELECT coalesce(meta->>'model','-'), coalesce(meta->>'tier','-'), count(*),
  sum(coalesce((meta->'usage'->>'input_tokens')::bigint,0)),
  sum(coalesce((meta->'usage'->>'cache_creation_input_tokens')::bigint,0)),
  sum(coalesce((meta->'usage'->>'cache_read_input_tokens')::bigint,0)),
  sum(coalesce((meta->'usage'->>'output_tokens')::bigint,0)),
  min(created_at)::date, max(created_at)::date
FROM conversation_messages WHERE role = 'assistant' AND meta ? 'usage' GROUP BY 1, 2 ORDER BY 3 DESC;
\echo == chat per day: day|calls|input+cache_write|cache_read|output
SELECT created_at::date, count(*),
  sum(coalesce((meta->'usage'->>'input_tokens')::bigint,0) + coalesce((meta->'usage'->>'cache_creation_input_tokens')::bigint,0)),
  sum(coalesce((meta->'usage'->>'cache_read_input_tokens')::bigint,0)),
  sum(coalesce((meta->'usage'->>'output_tokens')::bigint,0))
FROM conversation_messages WHERE role = 'assistant' AND meta ? 'usage' GROUP BY 1 ORDER BY 1 DESC LIMIT 14;
\echo == biggest single chat calls: input+cache_write|cache_read|output|tier|has_doc
SELECT coalesce((meta->'usage'->>'input_tokens')::bigint,0) + coalesce((meta->'usage'->>'cache_creation_input_tokens')::bigint,0) AS fresh,
  coalesce((meta->'usage'->>'cache_read_input_tokens')::bigint,0), coalesce((meta->'usage'->>'output_tokens')::bigint,0),
  coalesce(meta->>'tier','-'), created_at::date
FROM conversation_messages WHERE role = 'assistant' AND meta ? 'usage' ORDER BY fresh DESC LIMIT 8;
\echo == tasks: count|input|output|cache_read
SELECT count(*), sum(coalesce((usage->>'input_tokens')::bigint,0)), sum(coalesce((usage->>'output_tokens')::bigint,0)), sum(coalesce((usage->>'cache_read_input_tokens')::bigint,0)) FROM tasks;
\echo == reports: model|count|input|output
SELECT coalesce(model,'-'), count(*), sum(coalesce((usage->>'input_tokens')::bigint,0)), sum(coalesce((usage->>'output_tokens')::bigint,0)) FROM reports GROUP BY 1;
\echo == volumes
SELECT 'principals', count(*) FROM principals
UNION ALL SELECT 'source_items', count(*) FROM source_items
UNION ALL SELECT 'source_items_7d', count(*) FROM source_items WHERE created_at > now() - interval '7 days'
UNION ALL SELECT 'item_insights', count(*) FROM item_insights
UNION ALL SELECT 'briefs', count(*) FROM briefs
UNION ALL SELECT 'meetings', count(*) FROM meetings
UNION ALL SELECT 'recordings', count(*) FROM recordings
UNION ALL SELECT 'conversations', count(*) FROM conversations
UNION ALL SELECT 'documents', count(*) FROM documents;
