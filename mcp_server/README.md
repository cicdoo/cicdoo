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

## Connecting Claude web/desktop

Claude's web and desktop "Connectors" UI has no field for a static header — it
always drives an OAuth flow. This module implements an OAuth 2.1 authorization
server for exactly that case, so no key needs to be copied by hand:

1. In Claude, add a connector pointing at `<your instance URL>/mcp`.
2. Claude registers itself automatically (RFC 7591 Dynamic Client
   Registration) and opens Odoo's login page if you're not already signed in.
3. Approve the consent screen (shown once per client). Claude is redirected
   back with an authorization code and exchanges it for an access token.

The resulting token is, under the hood, an ordinary `mcp`-scoped API key
(`res.users.apikeys`, scope `mcp`) minted in your name — it shows up in
**MCP Server > Request Log** and can be revoked at any time from your user's
own API keys list, exactly like a key generated via the wizard. It carries no
refresh token: once it expires (`mcp_server.oauth_token_duration_days`,
default 30, still capped by your own API key duration group limit), Claude
simply re-runs the OAuth flow.

Two `ir.config_parameter` settings control this:
- `mcp_server.oauth_dynamic_registration_enabled` (default `True`): turn off
  to close registration for a locked-down deployment. Existing registered
  clients (**MCP Server > Registered OAuth Clients**) keep working; only new
  registrations are blocked.
- `mcp_server.oauth_token_duration_days` (default `30`): maximum lifetime of
  an OAuth-issued token, still subject to the per-user API key duration cap.

## Troubleshooting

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
