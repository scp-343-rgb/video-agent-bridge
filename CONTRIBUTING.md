# Contributing to Video Agent Bridge

Contributions are very welcome! Whether you want to add a new MCP client pack, support another AI video/LLM web platform, improve DOM selectors, or harden reliability, here is how to get started.

## Local Development Setup

```bash
git clone https://github.com/scp-343-rgb/video-agent-bridge.git
cd video-agent-bridge
pip install -e ".[video,dev]"
python -X utf8 -B tests/test_bridge.py
```

## Engineering Guidelines

1. **Local-First & Safe by Default**: Keep `--no-auto-hub` and `mode="room"` as defaults. Never introduce silent cloud calls or automatic quota spend without explicit `confirm_external=true`.
2. **Trusted-Types-Safe Extension DOM**: Never use `.innerHTML` / `.outerHTML` / `insertAdjacentHTML` in `chrome-extension/content.js` so the companion stays compatible with strict Google/CSP websites.
3. **Isolated Tests Only**: All tests in `tests/` must run in temporary directories and never touch user home configs or real databases.
4. **Keep Security Invariants Intact**: Any file registration or HTTP download must pass `validate_approved_file()` (regular file, no symlink/NTFS junction escape, strictly inside room `allowed_roots`).
