# secrets-vault

**Started:** 2026-11-26  
**Completed:** 2026-12-05  
**Cost:** $0.0000

## Summary

secrets-vault: a local, OS-keyring-backed MCP server that lets Claude use secrets (API keys, tokens, passwords) by placeholder name without ever seeing their values. Tools: list_secrets, request_secret, open_vault_manager (masked desktop entry dialog so values go straight to the keyring, never into the conversation), run_with_secrets (substitutes placeholders into commands at execution time), and write_file_with_secrets (substitutes placeholders when writing files). Key files: features/secrets-vault.md and the CLAUDE.md Features entry in bridgecrew; the server code lives in the sibling repo mplanck-riskima/secret-vault (originally cloned at secrets-vault/ inside bridgecrew, later ignored and then un-ignored once the vault moved to its own repo). Design decisions: secrets stay in the OS keyring rather than env files; Claude only handles placeholder names; substitution happens inside the MCP server process so output/values never enter model context; the vault is a separate repo to keep it decoupled and safe to share.
