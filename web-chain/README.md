# Hermes search chain

Copy plugin.yaml and __init__.py to ~/.hermes/plugins/web-chain/, enable
web-chain in plugins.enabled and set web.search_backend to web-chain in
~/.hermes/config.yaml. Keep web.backend set to firecrawl for page extraction.
Store TAVILY_API_KEY, EXA_API_KEY and FIRECRAWL_API_KEY in ~/.hermes/.env.
If the gateway is running, finish any active tasks and run
`hermes gateway restart` to load the plugin. The launcher delegates tool calls
to that process, so restarting the launcher alone can leave search unavailable.
Verify with a web_search request in a new launcher chat. Remove web.search_backend to
restore the shared provider.

Tavily Basic runs first. Exa Lite receives the same query on empty results,
missing credentials, exhausted local allowance or request failure. Hermes's
own keyless fallback may run after both fail. The plugin stores only request
counts in ~/.hermes/search-usage.db. Inspect them with
`sqlite3 ~/.hermes/search-usage.db 'SELECT * FROM usage;'`.

The UTC calendar month limits are 990 Tavily and 2,400 Exa attempts. These
exclude other clients, Firecrawl and requests outside this plugin. Provider
billing cycles and prices may differ. Disable paid overages at the providers
to enforce a free-only budget.
