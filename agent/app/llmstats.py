"""Admin-only read of FreeLLMAPI's own SQLite stats (read-only mount). FreeLLMAPI stays the source of truth."""
import sqlite3
from .config import FREELLMAPI_DB, LLM_PROVIDER, LLM_MODEL


def _q(c, sql, *a):
    try:
        return [dict(r) for r in c.execute(sql, a).fetchall()]
    except sqlite3.Error as e:
        return [{"error": str(e)}]


def stats(hours=24):
    out = {"provider": LLM_PROVIDER, "model": LLM_MODEL}
    try:
        c = sqlite3.connect(f"file:{FREELLMAPI_DB}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        return {**out, "error": f"FreeLLMAPI DB not reachable: {e}"}
    c.row_factory = sqlite3.Row
    w = f"-{int(hours)} hours"
    out["keys"] = _q(c, "select platform, label, status, enabled, last_checked_at, last_health_error from api_keys order by platform")
    out["totals"] = _q(c, """select count(*) requests, sum(status='success') ok, sum(status!='success') failed,
        coalesce(sum(input_tokens),0) input_tokens, coalesce(sum(output_tokens),0) output_tokens,
        cast(avg(latency_ms) as int) avg_latency_ms from requests where created_at >= datetime('now', ?)""", w)
    out["by_provider"] = _q(c, """select platform, count(*) requests, sum(status='success') ok,
        coalesce(sum(input_tokens+output_tokens),0) tokens, cast(avg(latency_ms) as int) avg_latency_ms
        from requests where created_at >= datetime('now', ?) group by platform order by requests desc""", w)
    out["by_model"] = _q(c, """select platform, model_id, count(*) requests, coalesce(sum(input_tokens+output_tokens),0) tokens
        from requests where created_at >= datetime('now', ?) group by platform, model_id order by requests desc limit 15""", w)
    out["fallbacks"] = _q(c, """select count(*) n from (select request_id from request_attempts a join requests r on r.id=a.request_id
        where r.created_at >= datetime('now', ?) group by request_id having count(*)>1)""", w)
    out["cooldowns"] = _q(c, "select platform, model_id, datetime(expires_at_ms/1000,'unixepoch') until from rate_limit_cooldowns where expires_at_ms > strftime('%s','now')*1000")
    out["recent"] = _q(c, "select created_at, platform, model_id, status, input_tokens+output_tokens tokens, latency_ms, substr(coalesce(error,''),1,120) error from requests order by id desc limit 15")
    out["catalog"] = _q(c, "select (select count(*) from models) models, (select count(distinct platform) from models) platforms, (select value from settings where key='catalog_applied_version') version")
    c.close()
    return out
