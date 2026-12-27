# Token encryption and management

This document describes how SoraBot stores user service tokens.

## Components

### `models/token_encryption.py`

- `TokenEncryption` encrypts and decrypts tokens with Fernet.
- The key is loaded from the `ENCRYPTION_KEY` environment variable.

### `models/token_store.py`

- `TokenStore` manages per-user tokens on disk under `user_tokens/`.
- Methods:
  - `save_token()` — encrypt and persist a token
  - `get_token()` — load and decrypt a token
  - `has_token()` — check whether a valid token exists
  - `delete_token()` — remove a stored token
  - `list_services()` — return metadata only (never the raw token)

### `models/github_tools.py`

- `__init__()` accepts an optional `user_id`.
- `_resolve_token()` uses this priority:
  1. Linked user token from `TokenStore`
  2. Token passed explicitly
  3. `GITHUB_TOKEN` environment fallback

### `models/chat_agent.py`

- GitHub actions resolve tools with the Discord `user_id` from agent state.

### Slash commands (`commands/token_commands.py`)

- `/link-github <token>` — validate and store a GitHub PAT
- `/unlink-github` — remove the stored token
- `/my-tokens` — show linked services (metadata only)

## Security flow

```
Discord user: /link-github ghp_xxxx
        ↓
Bot receives the token
        ↓
TokenEncryption.encrypt(token)
        ↓
Encrypted token stored in user_tokens/{user_id}.json
        ↓
GitHub operation:
  TokenStore.get_token(user_id, "github")
  TokenEncryption.decrypt(...)
  Use the decrypted token for that request only
```

## Configuration

Generate a Fernet key locally and keep it in `.env` (never commit it):

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

```dotenv
ENCRYPTION_KEY=your_fernet_encryption_key_here
```

If a real key is exposed, rotate it and re-encrypt stored tokens.

### Storage layout

```
project_root/
└── user_tokens/
    ├── 123456789.json
    └── 987654321.json
```

Each file stores encrypted tokens plus metadata (`created_at`, `last_used`, `scopes`).

## Discord usage

1. Create a GitHub personal access token with `repo` and `workflow` scopes.
2. Run `/link-github <token>` in Discord.
3. Run `/my-tokens` to inspect metadata.
4. Run `/unlink-github` to remove the token. SoraBot then falls back to `GITHUB_TOKEN` when set.

## Operational notes

- User tokens stay encrypted at rest.
- Tokens are never logged or echoed back to Discord.
- Decryption happens on demand for the current operation.
- `user_tokens/*.json` is gitignored.

## Next steps

- [x] Manual PAT linking with encryption
- [ ] Native OAuth 2.0 linking
- [ ] Additional forges (GitLab, Gitea, ...)
- [ ] Web UI for token management
