# Claude Context Sync

> Transfer your Claude Code sessions between different devices seamlessly

## Overview

**Claude Context Sync** is a CLI tool that exports and imports Claude Code sessions between devices. It solves the problem of absolute path differences between machines using a smart path-transformation system.

**Current version: 0.8.0** (fork: [fefehun/claude-context-sync](https://github.com/fefehun/claude-context-sync))

**Features:**
- Full session transfer: messages, file-history, and todos
- Automatic path transformation between devices (no manual editing)
- gzip compression (`--compress`) — reduces bundle size by up to 86%
- Automatic progress bars for large sessions
- Git-based sync via private repository (`sync-push` / `sync-pull`)
- **Central server mode** — HTTP server replaces/complements Git when `server-url` is configured
- Interactive session picker — no need to copy/paste UUIDs
- `sync-push --all` — push all sessions from the current project at once
- `sync-pull --all` — pull all available bundles from the repository at once
- Descriptive Git commit labels (project name + first prompt)
- SHA256 integrity validation
- Backwards-compatible with older bundles (v1.0.0)
- **Automatic push hook** — pushes a session when it ends in Claude Code (`hooks-install`); pulling is always manual
- **Optional AES-256-GCM encryption** — passphrase-based, no raw key files to manage (`--encrypt`)
- **Structured logs** — `hook.log` for automatic sync, `--verbose` for manual commands
- **Local bundle backup** — every push/pull saves a copy in `~/.claude-sync-git/backups/` for local rollback
- **File watcher daemon** — auto-push on session change (`watch --daemon`)
- **Session sharing** — share sessions with other users on the same server (`share` / `inbox`)
- **Bulk push** — `sync-push --all-projects` pushes every changed session of every project (unchanged ones are skipped)
- **Safe pull** — never overwrites a local session unless you explicitly choose to; save your local state first (as a tagged version), or import the remote one **as a copy** under a new session ID
- **Tags = keep** — tag a version ("start of laptop", "working login"); tagged versions are never deleted automatically
- **Lineage** — every version records which version it was based on; pushing over a newer version from another machine warns you (⑂ parallel versions)
- **Same behaviour in Git and server mode** — one implementation for both (server-only by nature: users, sharing, dashboard, retention)
- **Versions and deletion** — the server keeps the newest N versions per session; delete sessions or single versions from the dashboard, the extension or the CLI (`sync-delete`)
- **Claude memory sync** — per-project `memory/` files travel with your pushes and are merged without overwriting
- **Device and session names** — every push records which device it came from and a readable session name (your `/rename` title, Claude's auto title, or the first prompt); shown in `sync-list`, the pull picker, the VSCode extension and the server dashboard, in both Git and server mode

> **Platform support:** Fully tested on Windows. Linux and macOS binaries available via the VSCode extension (bundled) and GitHub Actions releases.

---

## VSCode Extension

The easiest way to use Claude Context Sync is through the **VSCode extension** — no terminal required.

This fork's extension is **not on the Marketplace**: it is installed from a `.vsix` file (Extensions → `…` → *Install from VSIX…*). Its ID is `fefehun.claude-context-sync` ("Claude Context Sync (fefehun)"), so updates of the original `DaleuStudio.claude-context-sync` extension can't replace it. **Uninstall the original extension first** — both register the same commands. Settings (`claudeContextSync.*`) are shared, so existing settings are kept.

The extension includes the CLI bundled inside — no Python or pip installation needed.

### What the extension provides

- **Local Sessions panel** — browse all your Claude Code sessions grouped by project
- **Remote Bundles panel** — sessions stored on the central server or in your Git repo, labeled "device · session name"; group **by device** or by project, **filter** (name, device, project, ID) and **sort** (latest / name / size); delete a session or a single version
- **Push / Pull buttons** — push one session, a whole project, or **Push All** (every changed session); **Push with Tag…** (right-click) tags the pushed version; pull never overwrites a local session unless you confirm: **Save my local state first, then overwrite** (recommended), **Import as copy**, or overwrite
- **Tags** — right-click a remote version: **Tag & Keep…**, **Remove Tag**, **Pull as Copy**; tagged versions show 📌, parallel versions ⑂
- **Hover** — the same labeled tooltip everywhere: Session name, Device (remote only), Project, Session ID, Modified
- **Backup history** — view and restore previous backups of any session by date
- **Auto Sync toggle** — start/stop the file watcher daemon (pushes a session after it has been idle for 5 min, at most every 30 min per session; both configurable)
- **Status bar** — shows "Auto Sync: ON / OFF" (clickable)
- **Settings UI** — configure everything without touching the terminal, including `serverUrl`, `serverToken` and `deviceName` (the name sent with your pushes; empty = hostname)

### Quick start with the extension

1. Install the `.vsix` (Extensions → `…` → *Install from VSIX…*), then reload the window
2. Open VSCode and click the Claude Sync icon in the Activity Bar
3. Open Settings (`Ctrl+,`) → search `claudeContextSync` → set **Default Repo** to your private Git repo URL
4. Use the **↑ push** button to send a session, or **↓ pull** to receive one from another machine

> The extension still requires Git installed and a private repository configured — see the [Git Setup](#git-setup) section below.

---

## The Problem

When working across two different PCs, you constantly lose your Claude Code conversation context because:
- Absolute paths differ between machines (`C:\Users\alice\...` vs `D:\Projects\...`)
- Directory structures vary between devices
- There is no native way to transfer the full conversation history

**This tool solves all of that.**

---

## Installation

### Prerequisites
- Python 3.8+
- Git (for Git-based sync)

### Install the package

```bash
# Clone the repository
git clone https://github.com/<your-username>/claude-context-sync.git
cd claude-context-sync

# Install pip if needed
python -m ensurepip --upgrade

# Install the package
python -m pip install -e .
```

This installs the `claude-sync` command globally on your system.

---

## Key Concepts

### Session ID

Every Claude Code conversation has a unique **session ID** — a UUID that never changes:

```
097f3474-8974-4405-98c0-b70d4bf920d5
```

Use `claude-sync list` to see your session IDs. Because the ID never changes, you can always use it to sync the same conversation across devices.

### Devices

Each PC needs to be configured once with `claude-sync config`, telling the tool where your projects live on that device. The tool uses this to automatically convert paths during export and import.

---

## Full Workflow — First Time

### On the main PC

**1. Configure the device:**

```bash
claude-sync config --device-id desktop --projects-path "C:/Users/<username>/Documents/projects" --set-current
```

**2. List your sessions:**

```bash
claude-sync list
```

Output:
```
Found 3 session(s):

Session ID: 097f3474-8974-4405-98c0-b70d4bf920d5
  First prompt: Fix the authentication bug in login
  Messages: 1504
  Created: 2026-01-15T10:00:00.000Z
  Modified: 2026-02-19T18:42:40.303Z
  Project: c--users-alice-documents-projects-my-app

Session ID: bedcc029-db4a-4474-a179-10ff88888ef0
  First prompt: Implement dashboard main page
  Messages: 312
  ...
```

**3. Set a default repository (once per device):**

```bash
claude-sync repo git@github.com:your-username/claude-sessions.git
# [OK] Default repository set to: git@github.com:your-username/claude-sessions.git
#      You can now run sync-push/pull/list without --repo
```

**4. Push a session to Git:**

From inside the project folder, run `sync-push` without any arguments to pick interactively:

```bash
cd C:/Users/<username>/Documents/projects/my-app
claude-sync sync-push --compress
```

Output:
```
Sessions in current project (my-app):

  [1] 097f3474  2026-02-20  Fix the authentication bug in login
  [2] bedcc029  2026-02-18  Implement dashboard main page

Choose session number: 1

Exporting session: 097f3474-8974-4405-98c0-b70d4bf920d5

Reading messages: 100%|##########| 1504/1504 [00:00<00:00]
Read 1504 messages from session
Normalizing paths: 100%|##########| 1504/1504 [00:00<00:00]
Exporting file-history and todos...
[OK] Exported 1504 messages to 097f3474-8974-4405-98c0-b70d4bf920d5.bundle.gz (compressed)
   Checksum: b77d1ef4...
   File-history: 36 entries
   Todos: 4 items

Pushing to Git repository: git@github.com:...
[OK] Bundle pushed to repository: 097f3474-8974-4405-98c0-b70d4bf920d5.bundle.gz

[SUCCESS] Session synced to Git successfully!

On another device, run:
  claude-sync sync-pull
```

### On the second PC

**5. Install claude-context-sync** (same steps as the Installation section above)

**6. Configure the device:**

```bash
claude-sync config --device-id laptop --projects-path "D:/Projects" --set-current
```

**7. Set the default repository (once per device):**

```bash
claude-sync repo git@github.com:your-username/claude-sessions.git
```

**8. Pull interactively — no need to know the session ID:**

```bash
claude-sync sync-pull
```

Output:
```
Pulling from Git repository: git@github.com:...
Using project path: D:/Projects/my-app
  (use --project-path to change)

Available bundles in repository:

  [1] 097f3474  my-app | Fix the authentication bug in login
  [2] bedcc029  my-app | Implement dashboard main page

Choose session number: 1

[OK] Found bundle: 097f3474-8974-4405-98c0-b70d4bf920d5.bundle.gz

[OK] Bundle validation passed
Denormalizing paths: 100%|##########| 1504/1504 [00:00<00:00]
Target project path: D:\Projects\my-app
[OK] Wrote 1504 messages
[OK] Restored 36 file-history entries
[OK] Restored 4 todo items
[OK] Updated sessions index

[SUCCESS] Session '097f3474...' imported successfully!
```

**9. Resume in Claude Code:**

Open Claude Code **inside the corresponding project folder** and use `/resume` to select the imported session.

---

## Updating an Existing Session

Because the session ID never changes, syncing the latest state of a conversation is always the same command:

```bash
# PC 1 — update the bundle in the repo with the latest messages
claude-sync sync-push --compress

# PC 2 — pull the updated version (use --force since the session already exists locally)
claude-sync sync-pull --force
```

---

## Multiple Projects in One Repository

You can use **a single Git repository** for all your sessions. Each bundle is named with the session ID, so there are no collisions:

```bash
# Set the repo once
claude-sync repo git@github.com:user/sessions.git

# Push sessions from different projects to the same repo
cd C:/projects/my-app && claude-sync sync-push --compress
cd C:/projects/api-server && claude-sync sync-push --compress
cd C:/projects/frontend && claude-sync sync-push --compress

# On the other PC, see all available sessions with labels
claude-sync sync-list

# Pull only the one you need
claude-sync sync-pull
```

---

## Alternative: Manual Transfer (No Git)

If you prefer not to use Git, transfer the bundle directly via USB, Google Drive, etc.:

```bash
# PC 1 — export to a file
claude-sync export 097f3474-8974-4405-98c0-b70d4bf920d5 \
  --output my-session.bundle \
  --compress

# Copy my-session.bundle.gz to the other PC via USB, Drive, etc.

# PC 2 — import the received file
claude-sync import my-session.bundle.gz
```

---

## Central Server (self-hosted)

Instead of (or in addition to) a Git repository, all your machines can push and pull sessions through a small self-hosted HTTP server (`claude-sync-server/`, FastAPI + Docker). Each user has a token; the admin dashboard shows every session with its user, device and session name.

It does not matter whether the server is reached over a LAN, a VPN (e.g. Tailscale) or a public domain — clients only need its URL. If it is reachable from the internet, put it behind an HTTPS reverse proxy (e.g. Caddy or nginx), because tokens are sent with every request.

### Admin guide

#### 1. Start the server

```bash
cd claude-sync-server
docker compose up -d --build
curl http://localhost:8000/health        # {"status":"ok"}
```

Settings are read from the environment or from a `.env` file next to `docker-compose.yml` (or pass `--env-file`):

| Variable | Default | Purpose |
|---|---|---|
| `SYNC_BIND` | `0.0.0.0` | Host address the port is bound to (`127.0.0.1` behind a reverse proxy, or a LAN IP) |
| `SYNC_PORT` | `8000` | Host port |
| `SYNC_ADMIN_USER` | — | Name of the first admin, created on startup only while no users exist |
| `SYNC_ADMIN_TOKEN` | — | Optional preset admin token (≥ 24 chars); if empty, a random one is printed once to the log |
| `SYNC_GIT_BACKUP_REPO` | — | Optional Git repo; every uploaded bundle (and its metadata) is committed and pushed to `main` |
| `SYNC_KEEP_VERSIONS` | `3` | Versions kept per session (older ones are deleted after each push; `0` = keep all) |
| `SYNC_MAX_UPLOAD_MB` | `500` | Maximum bundle size; uploads are streamed to disk, so memory use stays small |
| `SYNC_MEM_LIMIT` / `SYNC_CPUS` | `512m` / `1.0` | Container resource limits |

All data (users, bundles, shares, project memory) lives in the `sync-data` Docker volume — back it up regularly. On startup the server merges versions of the same session that ended up in different project folders (older clients sent encoded folder names) into one folder.

#### 2. Create the first admin

Either set `SYNC_ADMIN_USER` before the first start and read the token from the log:

```bash
SYNC_ADMIN_USER=admin docker compose up -d
docker compose logs sync-server | grep -A1 bootstrap
```

or create it inside the running container:

```bash
docker compose exec sync-server python -m server.manage create-user admin --admin
```

Tokens are stored only as SHA-256 hashes and are **shown exactly once** — store them safely.

#### 3. Manage users

- **Web dashboard:** `http://<server>:<port>/admin/` — log in with an admin token. Pages: Dashboard (storage stats), Users (create/delete; a new token is shown once), **Sessions** (one row per session with expandable versions; search, filter by user/device, sort; delete a session or a single version), **Devices** (last sync, sessions, size and client version per device), Shares (revoke).
- **Inside the container:**
  ```bash
  docker compose exec sync-server python -m server.manage create-user alice
  docker compose exec sync-server python -m server.manage list-users
  docker compose exec sync-server python -m server.manage delete-user alice
  ```
- **From a client with an admin token:** `claude-sync token --create-user alice`

Usernames may contain `A-Z a-z 0-9 . _ -` (max 64 chars). There is no token rotation yet: to replace a token, delete the user and create it again (their bundles stay on disk). Deleting a user does not delete their bundles.

**Organizing machines:** give one user (token) to all of *your* machines so they see each other's sessions; the device name tells them apart. Separate users only see their own sessions (use `share` / `inbox` between users).

#### 4. Upgrade

```bash
git pull
docker compose up -d --build     # the sync-data volume is kept
```

### Client setup

On every machine (CLI):

```bash
claude-sync server-url http://<server>:<port>
claude-sync token --save <TOKEN>
claude-sync config --device-id laptop --projects-path "D:/Projects" --set-current   # optional: device name + path mapping
claude-sync sync-list                      # verify
```

The device name sent with each push is, in order: the `CLAUDE_SYNC_DEVICE` environment variable, the device configured with `config --set-current`, or the hostname.

Pushing everything at once: `claude-sync sync-push --all-projects --compress` (only sessions changed since their last push; `--force-all` to push everything, `--project-dir NAME` for one project, `--with-subagents` to include subagent transcripts).

Automatic push: `claude-sync hooks-install` (push when a Claude session ends) or `claude-sync watch --daemon` (push after `--idle-minutes`, default 5, at most once per `--min-interval-minutes`, default 30, per session). There is **no automatic pull**: pull manually from the extension or with `claude-sync sync-pull` (`--no-overwrite` refuses if the session exists locally, `--as-copy` imports under a new session ID).

VSCode extension: set `claudeContextSync.serverUrl`, `claudeContextSync.serverToken` and optionally `claudeContextSync.deviceName`, `includeSubagents`, `autoSyncIdleMinutes`, `autoSyncMinIntervalMinutes`. Changes apply immediately; clearing `serverUrl` switches back to Git mode.

**Claude memory:** each push also uploads the project's `~/.claude/projects/<project>/memory/` files (server, or `_memory/<project>/` in the Git repo). After a pull, missing memory files are added; a file that differs keeps your local version and the remote one is saved next to it as `<name>.remote.md`.

### Handing a session over between machines

1. Machine A pushes the session (`claude-sync sync-push --session <id>` or ↑ in the extension).
2. Machine B pulls it (↓) and continues working; B's next push records "based on <A's version>".
3. Tag the version B started from so it is kept: right-click it → **Tag & Keep…** (or the dashboard's "Tag & keep", or `claude-sync sync-tag <id> --bundle-file <file> --tag "start of B"`).
4. Machine A continues from B's push: pull it and choose **Save my local state first, then overwrite** — A's own state is uploaded as a tagged version first, so nothing is lost.
5. If A pushes without pulling B's newer version first, it is warned (parallel version ⑂) and can pull B's version as a copy instead.

### Compatibility

Device, session name, client version, tag and parent version are optional metadata stored next to each bundle (`<bundle>.meta.json`, on the server and in the Git repo). The bundle format is unchanged (subagent transcripts are an optional extra field): older clients keep working against a new server or a repo that contains metadata or memory files (they simply ignore them), and new clients work against older servers (memory sync is skipped).

---

## Git Setup

To use Git-based sync, you need a private repository with authenticated access.

### 1. Create a private GitHub repository

1. Go to [github.com/new](https://github.com/new)
2. Give it a name (e.g., `claude-sessions`)
3. Set it as **Private**
4. Click **Create repository** — leave it empty, no README

Repeat the authentication setup below on **each PC** you use.

---

### 2. Authenticate via SSH (recommended)

#### Step 1 — Check if you already have an SSH key

```bash
ls ~/.ssh/id_ed25519.pub
```

If the file exists, skip to Step 3.

#### Step 2 — Create the .ssh folder and generate a key

On Windows, the `.ssh` folder may not exist yet. Create it first:

```bash
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -C "this-pc-name" -f ~/.ssh/id_ed25519 -N ""
```

> Replace `this-pc-name` with something that identifies the device, e.g., `desktop`, `work-laptop`.

#### Step 3 — Add GitHub to known hosts

Required on Windows — without this the connection fails with `Host key verification failed`:

```bash
ssh-keyscan github.com >> ~/.ssh/known_hosts
```

#### Step 4 — Add the public key to GitHub

```bash
# Copy the output of this command
cat ~/.ssh/id_ed25519.pub
```

1. Go to [github.com/settings/ssh/new](https://github.com/settings/ssh/new)
2. **Title:** a name that identifies this PC (e.g., `home-laptop`)
3. **Key:** paste the key copied above
4. Click **Add SSH key**

#### Step 5 — Test the connection

```bash
ssh -T git@github.com
# Expected: Hi your-username! You've successfully authenticated...
```

If you see `Permission denied (publickey)`, the key was not added correctly — redo Step 4.

If you see `Host key verification failed`, redo Step 3.

---

### Alternative: Authenticate via HTTPS token

If you prefer not to configure SSH, use HTTPS with a Personal Access Token:

1. Generate a token at: GitHub → Settings → Developer settings → Personal access tokens → Tokens (classic)
2. Required scopes: check **repo**

```bash
claude-sync sync-push \
  --repo https://your-username:YOUR_TOKEN@github.com/your-username/claude-sessions.git \
  --compress
```

> The token appears in the URL — do not share this command with anyone.

---

## Command Reference

### `claude-sync config`

Configure path mappings for a device. Run once per device.

```bash
claude-sync config --device-id DEVICE_ID --projects-path PATH [OPTIONS]
```

| Option | Description |
|---|---|
| `--device-id` | Device identifier (e.g., desktop, laptop) — required |
| `--projects-path` | Path to your projects folder — required |
| `--user` | Windows username (default: current user) |
| `--home` | Home directory (default: current home) |
| `--claude-dir` | .claude directory path (default: ~/.claude) |
| `--set-current` | Set this device as the current one |

```bash
# Windows
claude-sync config --device-id desktop --projects-path "C:/Users/<username>/Documents/projects" --set-current

# Linux / macOS
claude-sync config --device-id laptop --projects-path "/home/<username>/projects" --set-current
```

---

### `claude-sync list`

List all sessions available in the local Claude Code installation.

```bash
claude-sync list [--project PATH] [--limit N]
```

```bash
claude-sync list
claude-sync list --limit 50
claude-sync list --project "C:/Users/<username>/Documents/projects/my-app"
```

---

### `claude-sync export`

Export a session to a local bundle file.

```bash
claude-sync export SESSION_ID [--output PATH] [--compress]
```

| Option | Description |
|---|---|
| `--output` | Output file path (default: session.bundle) |
| `--compress` | Compress with gzip — recommended, reduces size by ~86% |

```bash
claude-sync export 097f3474-8974-4405-98c0-b70d4bf920d5
claude-sync export 097f3474-8974-4405-98c0-b70d4bf920d5 --output ~/Desktop/session.bundle --compress
```

---

### `claude-sync import`

Import a session from a bundle file. Supports both `.bundle` and `.bundle.gz` automatically.

```bash
claude-sync import BUNDLE_PATH [--force]
```

```bash
claude-sync import session.bundle
claude-sync import session.bundle.gz
claude-sync import session.bundle.gz --force   # overwrite if session already exists
```

---

### `claude-sync repo`

Set the default Git repository URL. Run once per device — after that, `sync-push`, `sync-pull`, and `sync-list` use it automatically without requiring `--repo`.

```bash
claude-sync repo URL
```

```bash
claude-sync repo git@github.com:your-username/claude-sessions.git
```

The URL is saved in `config/path_mappings.json` and can be overwritten at any time by running the command again. To use a different repo for a single command, pass `--repo URL` directly.

---

### `claude-sync sync-push`

Export a session and push it to the Git repository.

```bash
claude-sync sync-push [SESSION_ID] [--session UUID] [--repo URL] [--output NAME] [--compress] [--encrypt] [--all] [--auto] [--verbose]
```

| Option/Argument | Description |
|---|---|
| `SESSION_ID` | Session UUID (optional — if omitted, lists sessions in the current project) |
| `--session UUID` | Alternative to positional argument — useful for scripts and hooks |
| `--repo` | Git repository URL (optional if set with `claude-sync repo`) |
| `--output` | Bundle filename (default: `<session-id>.bundle`) |
| `--compress` | Compress with gzip |
| `--encrypt` | Encrypt bundle with AES-256-GCM (prompts for passphrase, or uses saved key) |
| `--all` | Push every session found in the current project directory at once |
| `--auto` | Non-interactive mode for hooks — no prompts, errors logged to `hook.log` |
| `--verbose` | Write detailed steps to `~/.claude-context-sync/logs/app.log` |

**Without session ID — interactive picker from current project:**

```bash
cd C:/projects/my-app
claude-sync sync-push --compress
```

Output:
```
Sessions in current project (my-app):

  [1] 097f3474  2026-02-20  Fix the authentication bug in login
  [2] bedcc029  2026-02-18  Implement dashboard main page

Choose session number: 1
```

**With session ID — direct (no listing):**

```bash
claude-sync sync-push 097f3474-8974-4405-98c0-b70d4bf920d5 --compress
```

The Git commit generated includes the project name and first prompt as a description:
```
sync: session 097f3474 | my-app | Fix the authentication bug in login
```

---

### `claude-sync sync-pull`

Pull a bundle from the Git repository and import the session.

```bash
claude-sync sync-pull [SESSION_ID_PREFIX] [--repo URL] [--force] [--project-path PATH] [--latest] [--all] [--auto] [--verbose]
```

| Option/Argument | Description |
|---|---|
| `SESSION_ID_PREFIX` | First 8 chars of the session ID (optional — if omitted, lists bundles to choose from) |
| `--repo` | Git repository URL (optional if set with `claude-sync repo`) |
| `--force` | Overwrite the session if it already exists locally |
| `--project-path` | Local project path on this device (default: current directory) |
| `--latest` | Pull the most recently pushed bundle |
| `--all` | Pull the latest version of every session in the repository at once |
| `--auto` | Non-interactive mode for hooks — no prompts, errors logged to `hook.log` |
| `--verbose` | Write detailed steps to `~/.claude-context-sync/logs/app.log` |

**Without session ID — interactive picker from remote repository:**

```bash
claude-sync sync-pull
```

Output:
```
Available bundles in repository:

  [1] 097f3474  my-app | Fix the authentication bug in login
  [2] bedcc029  my-app | Implement dashboard main page

Choose session number: 1
```

**With session ID prefix — direct (no listing):**

```bash
claude-sync sync-pull 097f3474
claude-sync sync-pull 097f3474 --force
claude-sync sync-pull 097f3474 --project-path "D:/Projects/my-app"
```

---

### `claude-sync sync-list`

List all bundles available in the Git repository, with their labels and IDs for use with `sync-pull`.

```bash
claude-sync sync-list [--repo URL]
```

```bash
claude-sync sync-list
# or with a specific repo:
claude-sync sync-list --repo git@github.com:user/another-repo.git
```

Output (Git mode) — device in brackets, then the session name:
```
Found 3 bundle(s) in 2 session(s):

[1] 097f3474 — my-app  [laptop]  |  Login bug fix
    [a] 2026-03-20 18:43  [laptop]  097f3474-..._20260320-184320.bundle.gz  <- latest
    [b] 2026-03-19 09:15  [desktop]  097f3474-..._20260319-091500.bundle.gz

[2] bedcc029 — api-server  |  Implement dashboard main page
    [a] 2026-03-18 10:02  bedcc029-..._20260318-100200.bundle.gz  <- latest

To import a session:
  claude-sync sync-pull <session-prefix>
```

In server mode each line shows `prefix  date  [device]  project  |  session name`. Bundles pushed by older clients have no device / session name (Git mode falls back to the commit label).

---

### `claude-sync sync-tag`

Tag (= keep) a version, or remove its tag. Tagged versions are never deleted by the server's retention. Works in Git and server mode.

```bash
claude-sync sync-tag 097f3474 --tag "start of laptop"                       # latest version
claude-sync sync-tag 097f3474 --bundle-file <file> --tag "working login"    # a specific version
claude-sync sync-tag 097f3474 --bundle-file <file> --untag
```

Related options: `sync-push --tag "…"`, `sync-pull --tag "…"`, `sync-pull --save-local-first`, `sync-pull --as-copy`, `sync-push --check-divergence` (exit code 4 if another device pushed a newer version) / `--allow-diverged`.

---

### `claude-sync hooks-install`

Install the automatic push hook in Claude Code. After running this command, a session is pushed automatically when you close the conversation. **There is no automatic pull** (the old SessionStart pull hook could overwrite local sessions and pull other projects' sessions); installing or uninstalling removes it if an older version added it.

```bash
claude-sync hooks-install           # install (or show status if already installed)
claude-sync hooks-install --force   # update hooks to the current version
```

This writes to `~/.claude/settings.json`:
- **SessionEnd** → runs `sync-push --session $CLAUDE_SESSION_ID --auto`

A backup is saved to `~/.claude/settings.json.bak` before any changes.

Run `hooks-install` on each machine you want to sync automatically. Running it again when already installed shows the current hook status without modifying anything. Use `--force` to update hooks to the latest version.

---

### `claude-sync hooks-uninstall`

Remove the automatic sync hooks from Claude Code settings. Does not affect other hooks.

```bash
claude-sync hooks-uninstall
```

---

### `claude-sync crypto-setup`

Configure an encryption passphrase for automatic encrypted sync.

```bash
claude-sync crypto-setup
```

The passphrase is used to derive an AES-256 key, which is saved locally at `~/.claude-context-sync/key`. Run this on every machine with the **same passphrase** — sessions encrypted on one machine can then be decrypted on the other automatically.

After setup:
- `sync-push --auto` will encrypt bundles automatically (no prompt)
- `sync-pull --auto` will decrypt them automatically (no prompt)

If you prefer to type the passphrase manually each time (without saving a key), just use `sync-push --encrypt` — it will prompt for the passphrase interactively.

---

### `claude-sync watch`

Start a file watcher daemon that auto-pushes sessions whenever they change.

```bash
claude-sync watch                    # run in foreground
claude-sync watch --daemon           # start background daemon
claude-sync watch --status           # check if daemon is running
claude-sync watch --stop             # stop the daemon
claude-sync watch --idle-minutes 5 --min-interval-minutes 30   # defaults
```

The daemon monitors `~/.claude/projects/*/*.jsonl`. A changed session is pushed once it has been idle for `--idle-minutes`, at most once per `--min-interval-minutes` per session, and only if it changed since its last push (`sync-push --if-changed`). Each push uploads the whole session, so big active sessions are not re-uploaded constantly. PID is saved at `~/.claude-context-sync/watch.pid`; log at `~/.claude-context-sync/logs/watch.log`.

---

### `claude-sync server-url`

Configure the central server URL. When set, `sync-push`, `sync-pull`, and `sync-list` use HTTP instead of Git.

```bash
claude-sync server-url                              # show current URL
claude-sync server-url https://sync.example.com    # set URL
```

Git remains as the fallback if `server-url` is not configured.

---

### `claude-sync token`

Manage authentication tokens for the central server.

```bash
claude-sync token --save TOKEN          # save a token received from the admin
claude-sync token --show                # display the saved token (masked)
claude-sync token --create-user NAME    # create a new user token (admin only)
```

---

### `claude-sync share`

Share a session with another user on the same server.

```bash
claude-sync share SESSION_PREFIX --with USER [--message MSG]
```

```bash
claude-sync share 097f3474 --with maria
claude-sync share 097f3474 --with maria --message "Here's the auth bug context"
```

The recipient sees the share in their `inbox`. Sharing requires `server-url` to be configured.

---

### `claude-sync inbox`

List sessions shared with you, or download one.

```bash
claude-sync inbox                                           # list pending shares
claude-sync inbox --pull SHARE_ID                          # download a shared session
claude-sync inbox --pull SHARE_ID --project-path PATH      # download to a specific project folder
```

```bash
claude-sync inbox
# → [abc123] usuario-a | my-app | 2026-03-20 | "Fix the auth bug"

claude-sync inbox --pull abc123 --project-path "C:/Projects/my-app"
```

---

### `claude-sync devices`

List configured devices.

```bash
claude-sync devices
```

---

### `claude-sync use`

Set the current device.

```bash
claude-sync use DEVICE_ID
```

```bash
claude-sync use laptop
claude-sync use desktop
```

---

## How It Works

### Path Transformation

The core problem is that absolute paths differ between devices:

| Device | Path |
|---|---|
| desktop | `C:\Users\alice\Documents\projects\my-app` |
| laptop | `D:\Projects\my-app` |

**Solution:** template variables that are resolved per device.

```
Export (desktop):  C:\Users\alice\Documents\projects\my-app
                   → ${PROJECTS}/my-app

Import (laptop):   ${PROJECTS}/my-app
                   → D:\Projects\my-app
```

### Bundle Format (v1.1.0)

```json
{
  "version": "1.1.0",
  "exportedAt": "2026-02-23T17:31:14.574567",
  "sourceDevice": "desktop",
  "session": {
    "sessionId": "097f3474-8974-4405-98c0-b70d4bf920d5",
    "messages": [...],
    "metadata": {
      "projectPath": "${PROJECTS}/my-app",
      "messageCount": 1504,
      "firstPrompt": "...",
      "created": "2026-01-15T10:00:00.000Z"
    },
    "fileHistory": {
      "09e54f171b709bcd@v2": "<tracked file content>",
      ...
    },
    "todos": [
      {"content": "Task 1", "status": "completed", "activeForm": "Working on task 1"},
      ...
    ]
  },
  "checksum": "a3f5b2c8..."
}
```

### Integrity Validation

Every bundle includes a SHA256 checksum computed over the entire session (messages + file-history + todos). If the file is corrupted or modified during transfer, the import rejects the bundle with an error.

---

## Troubleshooting

### "Session not found"
```bash
claude-sync list   # see available session IDs
```

### "Checksum mismatch"
Bundle corrupted during transfer. Re-export from the original device.

### "Session already exists"
```bash
claude-sync import session.bundle.gz --force
claude-sync sync-pull 097f3474 --force
```

### "Device not found"
```bash
claude-sync devices   # see configured devices
claude-sync config --device-id laptop --projects-path "D:/Projects" --set-current
```

### pip not recognized
```bash
python -m ensurepip --upgrade
python -m pip install -e .
```

### "Host key verification failed" (SSH)

The `.ssh` folder exists but GitHub is not in known hosts yet. Run:

```bash
ssh-keyscan github.com >> ~/.ssh/known_hosts
```

### "Permission denied (publickey)" (SSH)

The SSH key is not registered on GitHub, or the `.ssh` folder did not exist when the key was generated.

```bash
# 1. Create the .ssh folder if it doesn't exist
mkdir -p ~/.ssh && chmod 700 ~/.ssh

# 2. Generate a new key
ssh-keygen -t ed25519 -C "this-pc-name" -f ~/.ssh/id_ed25519 -N ""

# 3. Add GitHub to known hosts
ssh-keyscan github.com >> ~/.ssh/known_hosts

# 4. Copy and add the public key to GitHub
cat ~/.ssh/id_ed25519.pub
# → github.com/settings/ssh/new

# 5. Test
ssh -T git@github.com
```

### sync-push fails on empty repo
Happens on the very first push to a freshly created repository. The tool detects this automatically and skips the pull step. Just run the command normally.

### Automatic hook not syncing

If automatic sync stops working after running `hooks-install`, check the hook log:

- **Windows:** `%USERPROFILE%\.claude-context-sync\logs\hook.log`
- **Linux/macOS:** `~/.claude-context-sync/logs/hook.log`

The log records every automatic sync attempt with timestamp and error details.

For more detail on a manual command, add `--verbose`:

```bash
claude-sync sync-push --verbose
claude-sync sync-pull --verbose
```

This writes step-by-step output to `~/.claude-context-sync/logs/app.log`.

### "Decryption failed — wrong passphrase or corrupted bundle"

The passphrase entered does not match the one used to encrypt the bundle. Make sure you ran `crypto-setup` with the same passphrase on both machines. If you set up a saved key (`crypto-setup`), the key files on both machines must have been derived from the same passphrase.

---

## Limitations

- No conflict resolution — use sessions alternately between devices (push from A, pull on B, work on B, push from B, pull on A)
- Automatic hooks require `claude-sync` to be on the system PATH — install via `pip install -e .`
- Requires Git installed and authenticated for Git-based sync

---

## Roadmap

### v0.3.0
- [x] Full session export: messages, file-history, todos
- [x] gzip compression (`--compress`)
- [x] Automatic progress bars
- [x] Git sync (`sync-push` / `sync-pull` / `sync-list`)
- [x] Configurable default repository (`claude-sync repo <url>`) — `--repo` optional
- [x] `sync-push` without session ID — interactive picker from current project
- [x] `sync-pull` without session ID — interactive picker from remote repository
- [x] Descriptive Git commit labels (project name + first prompt)
- [x] SHA256 integrity validation

### v0.4.0
- [x] Automatic sync hooks (`hooks-install` / `hooks-uninstall`) — SessionEnd + SessionStart
- [x] Non-interactive mode (`--auto`) for hook execution
- [x] Pull most recent bundle (`--latest`) for SessionStart hooks
- [x] Optional AES-256-GCM encryption (`--encrypt`, `crypto-setup`)
- [x] Passphrase-derived keys via PBKDF2 — no raw key file management
- [x] Structured logs: `hook.log` (always) + `app.log` (`--verbose`)
- [x] Timestamp in bundle filename (`session_YYYYMMDD-HHMMSS.bundle`)
- [x] `import` command supports encrypted bundles (`.bundle.gz.enc`) directly

### v0.5.0
- [x] Bundles organized per project in the git repo (`{project}/session.bundle.gz`)
- [x] Local bundle backup after every push/pull (`~/.claude-sync-git/backups/`)
- [x] VSCode Extension — push, pull, browse sessions and backups without terminal
- [x] Bundled CLI binary inside the extension — no Python required for extension users
- [x] `hooks-install --force` to update existing hooks; status display when already installed
- [x] Session discovery via direct `.jsonl` scan (no `sessions-index.json` required)

### v0.5.1
- [x] `sync-push --all` — push all sessions from the current project at once
- [x] `sync-pull --all` — pull all available bundles from the repository at once
- [x] Project name correctly decoded from Claude's encoded directory names
- [x] `sync-push` detects project name even when `sessions-index.json` is missing
- [x] VSCode extension warns on project mismatch when pulling a remote session
- [x] Linux and macOS binaries built via GitHub Actions and bundled in the extension

### v0.6.0 (current)
- [x] File watcher daemon (`watch --daemon` / `--stop` / `--status` / `--debounce`)
- [x] Central server mode — FastAPI server with push/pull/list/delete, token auth, admin dashboard
- [x] `server-url` command — configure HTTP backend; Git used as fallback when not set
- [x] `token` command — save/show tokens, create users (admin)
- [x] `share` command — share a session with a specific user on the server
- [x] `inbox` command — list and download sessions shared with you
- [x] VSCode extension: Auto Sync toggle button in Local Sessions toolbar
- [x] VSCode extension: status bar item "Auto Sync: ON / OFF" (clickable)
- [x] VSCode extension: `serverUrl` and `serverToken` settings, synced to CLI on activation
- [x] VSCode extension: restarts watcher daemon on activation when `autoSync` was ON
- [x] Docker support for the central server (Dockerfile + docker-compose.yml)
- [x] Admin web dashboard at `/admin/` with session management and sharing overview

### v0.8.0 (fork)
- [x] Tags (tag = keep; never removed by retention): push with tag, tag/untag from the extension, the dashboard and the CLI (`sync-tag`), pull a tagged version (`--tag`), pull any version as a copy
- [x] Lineage ("based on") and divergence warning (⑂) when another machine pushed meanwhile; `--check-divergence` / `--allow-diverged`
- [x] `sync-pull --save-local-first`: keep the local state as a tagged version before overwriting; untouched pulled sessions aren't re-pushed
- [x] Git/server parity: one shared implementation; readable folder names and one folder per session in git; latest version on pull; `--all` in both modes without overwriting; grouped listings; local backups in both modes; no silent git fallback; git push retry
- [x] Bundle names with millisecond suffix (no overwrite of two pushes within one second)

### v0.7.0 (fork)
- [x] Server: streamed uploads (`SYNC_MAX_UPLOAD_MB`), version retention (`SYNC_KEEP_VERSIONS`), one project folder per session (+ startup migration), delete session / version (owner and admin)
- [x] Dashboard: sessions grouped with expandable versions, search, sort, delete; Devices page with client versions
- [x] CLI: `sync-delete`, `sync-pull --as-copy`, `--with-subagents`, `server-url --clear`, client version in metadata
- [x] Per-project Claude memory sync (merge without overwriting)
- [x] Auto Sync: idle + minimum interval per session, skip unchanged; no automatic pull hook anymore
- [x] CLI settings (`config`) persist in `~/.claude-context-sync/` (the bundled binary used to lose them)
- [x] Extension: delete, import as copy, filter/sort, own identity `fefehun.claude-context-sync`
- [x] Sharing context fixed; automated tests (pytest + extension unit tests)

### v0.6.1 – 0.6.3 (fork)
- [x] Device name and readable session name recorded on every push (Git and server mode), shown in `sync-list`, pull pickers, the VSCode extension and the admin dashboard (filter by user / device)
- [x] VSCode extension: Remote panel works in server mode (lists directly from the server)
- [x] Server: first-admin bootstrap (`SYNC_ADMIN_USER` / `SYNC_ADMIN_TOKEN`) and `python -m server.manage`
- [x] Server security fix: client-supplied project / file / user names can no longer escape the data directory
- [x] Server: Git backup now actually pushes; Docker image has git/ssh and a healthcheck; configurable bind address, port and resource limits
- [x] Fix: `sync-list`, the Git pull picker and `sync-pull --all` crashed when the repo contained bundles

---

## Running the tests

```bash
python -m pytest tests -q                         # CLI (needs CLI + server requirements, pytest, git)
cd claude-sync-server && python -m pytest tests -q # server (needs server requirements, pytest, httpx)
cd vscode-extension && npm test                    # extension unit tests
```

The CLI tests run every command with a temporary `HOME` and start their own server on a free port — your real `~/.claude` is never touched.

---

## Contributing

1. Fork the project
2. Create a branch (`git checkout -b feature/my-feature`)
3. Commit your changes
4. Push and open a Pull Request

---

## License

MIT License

## Author

Daniel de Oliveira Trindade
