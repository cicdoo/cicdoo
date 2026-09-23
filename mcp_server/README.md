# MCP Server

Exposes allow-listed Odoo models to MCP clients (e.g. Claude Code) over
Streamable HTTP at `POST /mcp`, authenticated with a dedicated `mcp`-scoped
API key and executed under the calling user's own Odoo access rights.

## Setup

1. **MCP Server > Model Access**: allow-list at least one model (search/read,
   and write/create/unlink if needed). Nothing is reachable until a model is
   explicitly allow-listed here.
2. **Settings > Users > (your user) > New MCP API Key**, or the same button
   from the **MCP Server** menu. Fill in a description and duration. The
   result screen shows the plaintext key (shown once) and a ready-to-run
   `claude mcp add ...` command.
3. Run that command, then `claude mcp list` should show the connector as
   Connected.

Recommended scope for `claude mcp add` is `-s user` or `-s local` (the
default). Avoid `-s project`: that writes into `.mcp.json`, which is meant to
be committed to version control, and would leak the key to every repo
collaborator. For a shared, committed connector, use Claude Code's
`headersHelper` (an external command that prints headers at connect time)
instead of a literal key.

## Troubleshooting

- A connector added with **no `--header`** loops through OAuth discovery
  (`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`)
  and 404s forever, by design: this module authenticates only via the `mcp`
  bearer key, there is no OAuth authorization server.
- **401** on `/mcp` means the key is missing, expired, or wrong-scope;
  regenerate it.
- An empty `tools/list` / `odoo_list_models` result means no model is
  allow-listed yet — see step 1.
- Never mint a key via `cicdoo shell` / `odoo shell`: that runs as the raw
  superuser (`__system__`), which is `active = False`, and both
  `_check_credentials` and `_check_credentials_mcp` require an active user.
  The resulting key is valid but permanently unusable. The wizard above
  always runs as your own logged-in user, so this can't happen through the
  product.

Smoke-tested live against the real `claude` CLI: `server/discover`,
`tools/list`, `resources/list`, `prompts/list` all succeed unmodified once a
key is passed via `--header`.
