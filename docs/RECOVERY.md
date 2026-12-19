# Gnopilot Compatibility & Recovery Guide

## Compatibility Table

| Component | Tested Version | Notes |
| --- | --- | --- |
| Linux / OS | Fedora 45 (x86_64) | Per-user install; no root required |
| Python | 3.15 (system Python) | Requires PyGObject (`gi`) |
| GTK / Libadwaita | GTK 4.24 / Adw 1.10 | Wayland native (GNOME Shell 51 & Niri tested) |
| GNOME Shell Extension | `gnopilot@local` v3 | Optional; reload by signing out and back in |
| Hermes CLI | 1.0.4 (`hermes acp`) | Full chat, tools, permissions, history, optional `generative-ui` |
| Antigravity CLI | 1.6.1 (`agy acp`) | Full chat, models/thinking/mode, OAuth/terminal sign-in, history |
| Codex CLI | 0.179.0 (`codex app-server`) | Native conversation, catalog, terminal sign-in, history and approvals |
| Claude Code CLI | 2.1.353 (stream-JSON) | Native conversation, catalog, terminal sign-in, history and approvals |
| WebKitGTK (optional) | WebKit 6.0 + `bwrap` | Required only for sandboxed interactive cards |
| Voice (optional) | `uv` + Python 3.13 + `faster-whisper` 1.2.1 | Local CPU dictation via PipeWire (`pw-record`) |

## Install & Verify from a Release Archive

1. Verify the checksum before extracting:
   ```sh
   sha256sum -c SHA256SUMS
   ```
2. Extract and run the per-user installer:
   ```sh
   tar -xzf gnopilot-1.tar.gz
   cd gnopilot-1
   ./setup
   ```
   Optional flags: `--autostart`, `--extension`, `--voice`, `--interactive`, `--key '<Super>space'`, `--no-key`.
3. Check offline health (pre-GTK, safe over SSH):
   ```sh
   ./setup --doctor
   ```
   To export an allowlisted, secret-free diagnostic report:
   ```sh
   ./setup --doctor --export /tmp/gnopilot-doctor.json
   ```

## Upgrading & Migrating from `hermes-launcher`

1. Quit any running launcher with **`Ctrl+Q`** (Escape only hides it).
2. Run `./setup` from the new archive.
   - Stages an immutable release under `~/.local/share/gnopilot/releases/<version>-<hash>`.
   - Atomically switches the `current` symlink after verifying every file’s SHA-256 manifest.
   - Migrates legacy `hermes-launcher` shortcuts, settings, history, voice venv, and card receipts without deleting legacy data, and symlinks `~/.local/share/hermes-launcher/launcher.py` so an active legacy GNOME Shell extension keeps working until re-login.

## Recovery & Rollback

- **Interrupted install / power loss:**
  ```sh
  ./setup --recover
  ```
  Replays the `.setup-pending` journal cleanly without touching unrelated shortcuts.
- **Roll back to the previous release (or pre-migration `hermes-launcher`):**
  ```sh
  ./setup --rollback
  ```
  Restores the prior `current` pointer and desktop/shortcut entries while preserving later user edits.
- **Damaged release files:**
  Re-run `./setup` from a clean archive; the installer quarantines the damaged release directory and stages a verified copy.
- **Uninstall:**
  Quit with `Ctrl+Q`, then run:
  ```sh
  ./setup --uninstall
  ```
  Removes binaries, shortcuts, desktop entries, and extension files while leaving agent credentials, conversation histories, and user settings intact.
