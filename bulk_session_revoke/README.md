# Bulk session revocation

Adds an Action > "Revoke sessions" entry on Settings > Users list.
Revokes all sessions of the selected *internal* users (portal/public ignored).

- Administrators only.
- The caller's current session is kept.
- Uses `res.session._revoke()`, so it works with the file store and `session_db`.
- Passwords and API keys are untouched.
