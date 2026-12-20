"""Search provider for the Hermes profile. Page extraction stays with Firecrawl."""
from contextlib import closing
from datetime import datetime, timezone
import sqlite3

import httpx
from hermes_constants import get_hermes_home
from plugins.web._common import BaseWebSearchProvider, provider_env, search_fail, search_ok, web_hit


def reserve(name, cap):
    # Count attempts before dispatch, including timeouts, across all ACP processes.
    if cap <= 0:
        return False
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    home = get_hermes_home()
    home.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(home / "search-usage.db", timeout=5, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS usage (
                month TEXT, provider TEXT, attempts INTEGER, PRIMARY KEY(month, provider))""")
            ok = db.execute("""INSERT INTO usage VALUES (?, ?, 1)
                ON CONFLICT(month, provider) DO UPDATE SET attempts=attempts+1
                WHERE attempts < ?""", (month, name, cap)).rowcount == 1
            db.execute("COMMIT")
            return ok
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise


class Chain(BaseWebSearchProvider):
    NAME = "web-chain"
    DISPLAY_NAME = "Tavily Basic → Exa Lite"

    def is_available(self):
        return bool(provider_env("TAVILY_API_KEY") or provider_env("EXA_API_KEY"))

    def search(self, query, limit=5):
        count = max(1, min(10, limit))
        for name, cap, url, options in (
            ("TAVILY", 990, "https://api.tavily.com/search",
             {"search_depth": "basic", "max_results": count}),
            ("EXA", 2400, "https://api.exa.ai/search",
             {"type": "lite", "numResults": count, "contents": {"highlights": True}}),
        ):
            key = provider_env(name + "_API_KEY")
            if not key:
                continue
            try:
                if not reserve(name, cap):
                    continue
            except (sqlite3.Error, OSError):
                continue
            headers = {"Authorization": "Bearer " + key} if name == "TAVILY" else {"x-api-key": key}
            try:
                response = httpx.post(url, headers=headers, json={"query": query, **options}, timeout=10)
                if response.status_code in (400, 422):
                    return search_fail("Invalid search request")
                response.raise_for_status()
                results = response.json()["results"]
                valid = [row for row in results if isinstance(row, dict) and row.get("url")][:count]
                hits = [web_hit(row["url"], row.get("title") or "",
                                row.get("content") or " ".join(row.get("highlights") or []), i)
                        for i, row in enumerate(valid, 1)]
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                continue
            if hits:
                return search_ok(hits)
        return search_fail("No results from Tavily or Exa. Check quotas and availability.")


def register(ctx):
    ctx.register_web_search_provider(Chain())
