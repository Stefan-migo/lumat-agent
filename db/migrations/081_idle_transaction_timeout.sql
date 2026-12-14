-- 081: a stranded session must not hold a transaction lock forever.
--
-- On 2026-12-14 the MCP quota lock (`pg_advisory_xact_lock`) was held by a session left `idle in
-- transaction` after a stream died once the response had started. `get_db` closes its session in
-- a `finally`, but the request cycle never got there, so the connection kept the lock and every
-- later request blocked behind it until the API was restarted.
--
-- `lock_timeout` in the quota path bounds the wait; this bounds the damage from any other leak,
-- because Postgres itself ends a transaction that sits idle too long.
ALTER ROLE lumat SET idle_in_transaction_session_timeout = '30s';
