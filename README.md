# Claude Context Sync

> Transfer your Claude Code sessions between different devices seamlessly

## Overview

**Claude Context Sync** is a CLI tool that exports and imports Claude Code sessions between devices. It solves the problem of absolute path differences between machines using a smart path-transformation system.

**Current version: 0.10.1** (fork: [fefehun/claude-context-sync](https://github.com/fefehun/claude-context-sync))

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
- **Several Claude config dirs** — works with `CLAUDE_CONFIG_DIR` and with a list of config dirs (e.g. one per subscription); dirs that share `projects/` via symlinks are treated as one
- **Very big sessions (GBs)** — push and pull stream the session, so memory stays small (measured: 0.74 GB session, 506 MB gzipped — push 34 MB RAM, pull 65 MB RAM); the bundle format is unchanged
- **Fast listing of many big sessions** — a per-file cache: unchanged session files are not read at all, and growing (active) sessions only from where the previous listing stopped — a 1.1 GB session is listed in ~5 s the first time and ~0.1 s afterwards, with ~25 MB memory
- **Same behaviour in Git and server mode** — one implementation for both (server-only by nature: users, sharing, dashboard, retention)
- **Versions and deletion** — the server keeps the newest N versions per session; delete sessions or single versions from the dashboard, the extension or the CLI (`sync-delete`)
- **Claude memory backup** — the `memory/` folder of every project with a synced session is saved **per machine** (two machines with the same folder never mix or overwrite each other), checked (`memory-check`) and uploaded (`memory-sync`, pushes, Auto Sync a minute after a change). **Nothing is downloaded automatically**, except into a folder that has no memory yet when you pull a session there; **Pull Memory…** brings missing files back on request
- **Device and session names** — every push records which device it came from and a readable session name (your `/rename` title, Claude's auto title, or the first prompt); shown in `sync-list`, the pull picker, the VSCode extension and the server dashboard, in both Git and server mode

> **Platform support:** Fully tested on Windows. Linux and macOS binaries available via the VSCode extension (bundled) and GitHub Actions releases.

---

## VSCode Extension

The easiest way to use Claude Context Sync is through the **VSCode extension** — no terminal required.

This fork's extension is **not on the Marketplace**: it is installed from a `.vsix` file (Extensions → `…` → *Install from VSIX…*). Its ID is `fefehun.claude-context-sync` ("Claude Context Sync (fefehun)"), so updates of the original `DaleuStudio.claude-context-sync` extension can't replace it. **Uninstall the original extension first** — both register the same commands. Settings (`claudeContextSync.*`) are shared, so existing settings are kept.

The extension includes the CLI bundled inside — no Python or pip installation needed.

### What the extension provides

- **Local Sessions panel** — browse all your Claude Code sessions grouped by project, with each session's **sync status**: ⚪ never pushed, 🟠 changed since the last push, 🟢 up to date, 🔵 newer version on the remote (from another device), ⑂ diverged (changed here *and* newer on the remote), ❔ remote not reachable. The hover shows the details (size, last sync, latest remote version); project rows show e.g. "5 sessions · 2 to push"
- **Predefined filters** (filter icon in both panel titles; the active filter is shown in the title and remembered):
  - Local: To push, Never pushed, Changed, Up to date, Newer on remote, Active today, Large, Current project
  - Remote: Not on this machine, Newer than local, Tagged, Diverged, From this device, From other devices, Saved before overwrite, Large (combines with the text filter)
  - "Large" uses the `largeSessionMB` setting (default 100)
- **Remote Bundles panel** — sessions stored on the central server or in your Git repo, labeled "device · session name"; group **by device** or by project, **filter** (name, device, project, ID) and **sort** (latest / name / size); delete a session or a single version
- **Push / Pull buttons** — push one session, a whole project, or **Push All** (every changed session; the confirmation shows the counts first, e.g. "3 never pushed, 1 changed, 4 up to date"); **Push with Tag…** (right-click) tags the pushed version; pull goes into the session's **original folder** by default (where the session already is on this machine, else the folder it was started in on the pushing machine if that path exists here — shown as "Original folder" in the hover —, else the local project with the same name as the remote "Project:"; asks if several match, the open folder is used only when none is found); it never overwrites a local session unless you confirm: **Save my local state first, then overwrite** (recommended), **Import as copy**, or overwrite
- **Tags** — right-click a remote version: **Tag & Keep…**, **Remove Tag**, **Pull as Copy**; tagged versions show 📌, parallel versions ⑂
- **Hover** — the same labeled tooltip everywhere: Session name, Device (remote only), Project, Session ID, Modified
- **Backup history** — view and restore previous backups of any session by date
- **Auto Sync toggle** — start/stop the file watcher daemon. Safe by default (all in Settings): it pushes only sessions this machine pushed or pulled before (`autoSyncOnlySynced`, default on — a new session stays local until you push it once by hand), after 5 min idle (`autoSyncIdleMinutes`), at most once a day per session (`autoSyncMinIntervalMinutes`, default 1440), and only if it changed. Every push stores the whole session again, so short intervals fill the server and its backups quickly
- **Local copies** — after a push or pull the CLI keeps a copy under `~/.claude-context-sync/backups`; the extension keeps only the newest `localBackupsKeep` (default 2, 0 = all) per session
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

# PC 2 — the session already exists locally, so choose how to take the update:
claude-sync sync-pull 097f3474 --save-local-first   # keep PC 2's local state on the remote (tagged), then update
claude-sync sync-pull 097f3474 --as-copy            # or: add the update next to the local session
claude-sync sync-pull 097f3474 --force              # or: just overwrite (local backup only)
```

See [Handing a session over between machines](#handing-a-session-over-between-machines) for tags and the "based on" history.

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
| `SYNC_MAX_UPLOAD_MB` | `500` | Maximum bundle size; uploads are streamed to disk, so memory use stays small. Raise it for very big sessions (a 1.2 GB session is roughly 550-800 MB gzipped), e.g. `4000` |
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

#### 5. NAS backup (SMB, optional)

`claude-sync-server/backup/` is a small backup container that copies the server's data directory to an SMB share (NAS) every night:

- **complete and plain:** every run writes one folder per day (`YYYY-MM-DD`) into the share root, holding a complete, unencrypted copy of the data directory (sessions with their `.meta.json` sidecars, `users.json`, `memory`), so any day can be restored by simply copying its folder back, with any tool. `users.json` holds only SHA-256 hashes of the tokens.
- **small:** files that did not change since the previous day are **hard links** to the previous day's copy, so a new day only costs the space of what changed (bundles never change after upload). The share must support hard links (Samba / Windows SMB2+ shares do).
- **retention:** the last 7 days, plus the newest backup of each of the last 4 weeks and of each of the last 6 months (`KEEP_DAILY`, `KEEP_WEEKLY`, `KEEP_MONTHLY`); older day folders are deleted.
- **safe:** the data directory is mounted read-only; partial uploads are skipped; a day folder appears only when it is complete (`YYYY-MM-DD.partial` while running).
- **status:** the result of the last run is written to the state directory (`status.json`) and shown on the admin dashboard (mount it read-only into the server and set `SYNC_BACKUP_STATUS`); the dashboard warns when the last run failed, is older than 30 hours, or the backup is bigger than `WARN_GB` (default 200).

```yaml
  nas-backup:
    build: ./backup
    env_file: nas-backup.env       # CCS_NAS_HOST, CCS_NAS_SHARE, CCS_USER, CCS_PASSWORD (keep it out of git)
    environment:
      - TZ=Europe/Budapest
      - BACKUP_TIME=03:00
    volumes:
      - <host path of the server data>:/data:ro
      - <host path for the backup state>:/state
    restart: unless-stopped
```

Bind mounts are resolved by the Docker daemon, so use **host** paths (this matters when compose runs inside another container that uses the host's Docker socket). Commands:

```bash
docker exec <backup container> python nas_backup.py run                       # back up now
docker exec <backup container> python nas_backup.py list                      # day folders on the share
docker exec <backup container> python nas_backup.py restore 2026-12-03 /dir   # into an EMPTY folder
```

To restore the server: stop it, copy a day folder's content into its (empty) data directory, start it.

#### 6. Offload older bundles to Google Drive (optional)

When the server's disk is small, older bundles can live on Google Drive while the server keeps working unchanged. A `gdrive` sidecar container FUSE-mounts a Drive folder (rclone, service account) and shares the mount with the server and the backup containers (bind propagation `rshared` → `rslave`). `claude-sync-server/tools/offload-to-drive.sh` (run in the rclone image) then, for every bundle older than `MIN_AGE_DAYS` (default 7):

1. uploads it to the Drive folder under the same relative path (modification time kept),
2. verifies the copy (size + MD5),
3. waits until it is visible through the mount,
4. replaces the local file with a symlink to `/gdrive/<path>` (atomic rename).

Run it as a service with `--apply --min-age-minutes 2 --loop 300`: every 5 minutes it moves every bundle older than 2 minutes, so the local disk holds only the newest uploads (bundles never change after upload). The server lists and serves the bundle through the symlink exactly as before; `.meta.json` sidecars and recent bundles stay local; a failed step leaves the local file as it is. Dry run by default, `--apply` moves. The NAS backup reads offloaded bundles through the mount (unchanged files are still hard links) and **fails** instead of skipping one when the mount is not reachable. Deleting a version on the server removes only the symlink; its copy on Drive stays.

#### 7. Repair a session's original folder (server side)

Clients take a session's folder from the **first** `cwd` recorded in it. A session that was started elsewhere (e.g. without a project, in a temporary scratch folder) and moved later into its real folder then shows the wrong "Project:" and original folder. `claude-sync-server/tools/fix-project-path.sh` repairs this on the server, without touching the clients: it reads each bundle completely (streamed), takes the session's Claude project folder from the bundle's metadata (`.../projects/D--workspaces-code-servers-ws`) and picks the `cwd` that matches it (normalized ones like `${PROJECTS}/code-servers-ws` match by their relative part). Bundles are never modified; encrypted bundles and bundles without a matching `cwd` are left unchanged.

```bash
# dry run (default): only shows what would change
claude-sync-server/tools/fix-project-path.sh --data <host path of the data dir> --session 52ea96aa
# write project_path into the .meta.json sidecars (+ move the versions into the right project folder)
claude-sync-server/tools/fix-project-path.sh --data <host path> --session 52ea96aa --apply --move-folder --backup <host dir>
```

Bundles store paths under the pushing machine's projects folder in a normalized form (`${PROJECTS}/code-servers-ws`). `--set-var 'PROJECTS=D:\workspaces'` (the value configured on that machine) writes the real path instead (`D:\workspaces\code-servers-ws`), the same form a client sends. `--gdrive <host path of the Drive mount>` is needed when bundles were offloaded to Drive. `--all` instead of `--session` checks every session. `--apply` first saves all `.meta.json` sidecars as a `.tgz` into `--backup`. Stop the server before `--move-folder`. Paths are **host** paths (the script runs a temporary container with the server image).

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

Automatic push: `claude-sync hooks-install` (push when a Claude session ends) or `claude-sync watch --daemon` (push after `--idle-minutes`, default 5, at most once per `--min-interval-minutes`, default 1440 = once a day, per session; `--only-synced` pushes only sessions this machine pushed or pulled before). There is **no automatic pull**: pull manually from the extension or with `claude-sync sync-pull` (`--no-overwrite` refuses if the session exists locally, `--as-copy` imports under a new session ID).

VSCode extension: set `claudeContextSync.serverUrl`, `claudeContextSync.serverToken` and optionally `claudeContextSync.deviceName`, `claudeDirs`, `includeSubagents`, `autoSyncIdleMinutes`, `autoSyncMinIntervalMinutes` (default 1440), `autoSyncOnlySynced` (default on), `localBackupsKeep` (default 2), `listTimeoutSeconds` (default 300), `largeSessionMB` (default 100), `transferTimeoutMinutes` (default 60). Changes apply immediately; clearing `serverUrl` switches back to Git mode. If a listing or transfer hits its time limit (or the CLI is killed), the extension says so (output, notification, and an error row with Retry) instead of showing an empty panel.

**Several Claude config dirs (subscriptions):** Claude Code stores its data in `~/.claude`, or in `$CLAUDE_CONFIG_DIR`. Set `claudeContextSync.claudeDirs` (CLI: `--claude-dir DIR`, repeatable, before the command) to the dirs you use, e.g. `["/config/.claude", "/config/.claude-alter"]`:
- if the list is set, **only** these dirs are used; if it is empty, `$CLAUDE_CONFIG_DIR` is used, else `~/.claude`;
- dirs whose `projects/` resolves to the same real folder (e.g. `.claude-alter/projects -> .claude/projects`, a common way to share sessions between two subscriptions) are one group: every session is listed and pushed once, labelled `/config/.claude (+ /config/.claude-alter)`;
- truly separate dirs appear as separate groups in Local Sessions; Push All covers all of them; a pull of a session that is new on this machine asks which dir to use (CLI: `sync-pull --target-dir DIR`, default: the first dir) — a session that already exists stays where it is;
- `hooks-install` writes the hook into the `settings.json` of every configured dir; Auto Sync watches every real `projects/` folder once;
- `claude-sync claude-dirs` shows the dirs and groups in use.

**Claude memory (0.10.0, per machine):** Claude Code keeps one `memory/` folder per project folder: every session started in that folder shares it. Two machines can have a folder with the same name but different memories (e.g. two different agents working in `/home/code/workspaces/demo` on two machines), so the server stores the memory **per project and per machine** (`<project>/.devices/<device>/`; Git: `_memory/<project>/.devices/<device>/`). The device name is `claudeContextSync.deviceName` / `claude-sync config --device-id` / the hostname — give every machine its own name.

- **Only projects with a synced session:** memory of a project is handled only if this machine pushed or pulled at least one of its sessions (`memoryOnlySynced`, default on; CLI `--all-projects`).
- **Upload only (`memory-sync`, pushes, Auto Sync):** this machine's memory goes into this machine's own copy on the server; **nothing is ever downloaded by them**. Per file: new or changed here → uploaded; deleted here → left alone; changed on the server copy too → the server keeps its version and stores this one as `<name>.conflict-<device>-<time>.<ext>` (nothing here changes). The server keeps every overwritten version in `.history/`. Nothing is deleted.
- **Pull of a session:** if the target project folder has **no memory yet**, the memory that the session's machine saved is copied there. If it already has any memory file (e.g. another session's), **nothing is brought and nothing is touched**, and the pull says so. `--memory none` never brings memory.
- **Pull Memory… (`memory-sync --down`):** only on request, e.g. after a reinstall: shows which files of this machine's saved memory are missing here and, after confirmation, downloads only those. An existing local file is never overwritten.
- **Old (shared) memory:** what 0.9.0 and older clients uploaded stays untouched on the server as the project's shared memory; 0.10.x does not read or write it. To save every machine's memory intact, install 0.10.1 on each machine and run **Sync Memory Folders** (or `claude-sync memory-sync`) once there.

```bash
claude-sync memory-check                  # this machine: ok / needs upload / conflict / server has more / ambiguous + other devices
claude-sync memory-sync --dry-run         # what would be uploaded
claude-sync memory-sync                   # upload (--project NAME / --project-dir DIR / --all-projects)
claude-sync memory-sync --down --dry-run  # Pull Memory: which missing files would come down
claude-sync memory-sync --down            # Pull Memory: download only missing files
claude-sync sync-pull <id> --memory none  # pull without bringing memory
```

`watch` (Auto Sync) uploads a project's memory about a minute after it changes (`--no-sync-memory` turns it off; `--memory-all-projects` for every project). A project name that belongs to several local folders is skipped (`ambiguous`). VS Code: **Check Memory Folders**, **Sync Memory Folders (upload)** and **Pull Memory…** in the Local Sessions `…` menu; settings `autoSyncMemory` and `memoryOnlySynced` (both default on).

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

The configuration (devices, path mappings, current device, default repository) is stored in `~/.claude-context-sync/path_mappings.json` (since 0.7.0; an older `config/path_mappings.json` next to the program is migrated automatically). The current device is also the device name sent with pushes (unless `CLAUDE_SYNC_DEVICE` is set).

```bash
# Windows
claude-sync config --device-id desktop --projects-path "C:/Users/<username>/Documents/projects" --set-current

# Linux / macOS
claude-sync config --device-id laptop --projects-path "/home/<username>/projects" --set-current
```

---

### `claude-sync claude-dirs`

Show the Claude config dirs in use and how they are grouped (dirs sharing the same `projects/` folder count once).

```bash
claude-sync --claude-dir /config/.claude --claude-dir /config/.claude-alter claude-dirs
# [1] /config/.claude (+ /config/.claude-alter)
#     projects: /config/.claude/projects
```

`--claude-dir DIR` (repeatable) is a global option and goes before the command; when given, only these dirs are used. Without it: `$CLAUDE_CONFIG_DIR`, else `~/.claude`.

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

Export a session and push it to the central server or the Git repository (the same behaviour in both modes).

```bash
claude-sync sync-push [SESSION_ID] [--session UUID] [--compress] [--encrypt] [--tag TEXT]
                      [--check-divergence | --allow-diverged] [--with-subagents] [--if-changed]
                      [--all | --all-projects [--project-dir NAME] [--force-all]]
                      [--repo URL] [--auto] [--verbose]
```

| Option/Argument | Description |
|---|---|
| `SESSION_ID` | Session UUID (optional — if omitted, lists sessions in the current project) |
| `--session UUID` | Alternative to the positional argument — used by hooks and the extension |
| `--compress` | Compress with gzip (recommended) |
| `--encrypt` | Encrypt the bundle with AES-256-GCM (saved passphrase, or prompts) |
| `--tag TEXT` | Tag the pushed version; tagged versions are kept forever (see `sync-tag`) |
| `--check-divergence` | Don't push (exit code **4**) if another device pushed a newer version of this session since this machine last pushed/pulled it |
| `--allow-diverged` | Push anyway; the version is marked as a parallel branch (⑂) |
| `--with-subagents` | Also include the subagent transcripts (`<session>/subagents/*`; can be large) |
| `--if-changed` | Skip the push if the session is unchanged since its last push/pull (used by `watch`) |
| `--all` | Push every session of the current project directory |
| `--all-projects` | Push the sessions of **all** projects; sessions unchanged since their last push/pull are skipped; prints a summary (pushed / unchanged / failed / diverged) |
| `--project-dir NAME` | With `--all-projects`: only this Claude project folder (as shown by `list` under "Project:") |
| `--force-all` | With `--all-projects`: also push unchanged sessions |
| `--repo` | Git repository URL (Git mode; optional if set with `claude-sync repo`) |
| `--auto` | Non-interactive mode for hooks — no prompts, errors logged to `hook.log` |
| `--verbose` | Write detailed steps to `~/.claude-context-sync/logs/app.log` |

Every pushed version records:
- the **device name** (`CLAUDE_SYNC_DEVICE`, else the configured device, else the hostname),
- a readable **session name** (your `/rename` title, Claude's AI title, the summary, or the first prompt),
- the **parent version** it is based on (the version this machine last pushed or pulled) — shown as "based on …",
- the client version.

In an interactive terminal, a push over a newer version from another device asks for confirmation. Version file names are `<session-id>_<YYYYMMDD-HHMMSS>-<ms>.bundle.gz` (the millisecond suffix keeps two pushes within the same second apart; older clients still parse them).

**Without session ID — interactive picker from the current project:**

```bash
cd ~/projects/my-app
claude-sync sync-push --compress
```

**Push everything that changed:**

```bash
claude-sync sync-push --all-projects --compress
# Pushing 3 session(s) to http://192.168.0.220:18800 (15 unchanged, skipped)
# [1/3] 097f3474  -home-me-projects-my-app  (0.4 MB)
# ...
# [SUMMARY] pushed: 3, unchanged: 15, failed: 0
```

**Push with a tag:**

```bash
claude-sync sync-push --session 097f3474-8974-4405-98c0-b70d4bf920d5 --compress --tag "working login"
```

In Git mode the commit subject keeps the original format (`sync: session 097f3474 | my-app | Fix the authentication bug`); device and session name go into the commit body and into `<bundle>.meta.json`.

---

### `claude-sync sync-pull`

Pull a session version from the server or the Git repository and import it (the same behaviour in both modes).

**Since 0.8.0 a pull never overwrites a local session by default.** If the session already exists on this machine (in any project), the pull stops with exit code **3** unless you choose `--save-local-first`, `--as-copy` or `--force`.

```bash
claude-sync sync-pull [SESSION_ID_PREFIX] [--bundle-file FILE | --tag TEXT | --latest | --all]
                      [--save-local-first | --as-copy [--copy-label TEXT] | --force]
                      [--project-path PATH] [--repo URL] [--auto] [--verbose]
```

| Option/Argument | Description |
|---|---|
| `SESSION_ID_PREFIX` | First 8+ characters of the session ID; pulls the session's **latest** version (if omitted: interactive picker) |
| `--bundle-file FILE` | Pull this exact version |
| `--tag TEXT` | Pull the version with this tag |
| `--latest` | Pull the most recently pushed version of any session |
| `--all` | Pull the latest version of every session; sessions that exist locally are **skipped** (listed at the end) unless `--force` or `--as-copy` |
| `--save-local-first` | If the session exists locally: first push the local state as a tagged, kept version ("&lt;device&gt; state before overwrite – date"), then overwrite. Nothing is uploaded if the local copy is unchanged since its last push/pull |
| `--as-copy` | Import under a **new session ID**; the local session stays untouched; the copy's title gets the tag/device appended, e.g. "Login bug (laptop)" |
| `--copy-label TEXT` | With `--as-copy`: the label to append to the title |
| `--force` | Overwrite the local session (a local backup is kept in the project's `backups/` folder) |
| `--no-overwrite` | Default behaviour since 0.8.0 (kept for compatibility) |
| `--project-path` | Local project path on this device (default: current directory — the CLI does not pick the session's original folder automatically; `sync-list` shows it as `path:`, pass it here) |
| `--repo` | Git repository URL (Git mode) |
| `--auto` | Non-interactive mode — no prompts, errors logged to `hook.log` |
| `--verbose` | Write detailed steps to `~/.claude-context-sync/logs/app.log` |

"Saved before overwrite" versions never count as a session's latest version, so other machines keep pulling the real latest work. After a pull this machine remembers which version its copy corresponds to: an untouched pulled session is not pushed again, and its next push is recorded as "based on" that version. After the pull the memory of the session's machine is copied into the project folder only if that folder has no memory yet (see **Claude memory**; `--memory none` skips it). A local backup copy of every pulled bundle is kept in `~/.claude-context-sync/backups/`.

**Without session ID — interactive grouped picker:**

```bash
claude-sync sync-pull
# [1] 097f3474 — my-app  [laptop]  |  Login bug fix  ·  1 tagged (0.4 MB)
#     [a] 2026-03-20 18:43  [desktop]  097f3474-..._20260320-184320-511.bundle.gz  <- latest
#          based on 097f3474-..._20260319-091500-102.bundle.gz
#     [b] 2026-03-19 09:15  [laptop]  📌 start of desktop  097f3474-..._20260319-091500-102.bundle.gz
# Choose session [number] or [number+letter] for a specific version (e.g. 1, 2a, 2b): 1
```

**Typical commands:**

```bash
claude-sync sync-pull 097f3474                          # latest version; refuses if the session exists here
claude-sync sync-pull 097f3474 --save-local-first       # keep my local state on the remote, then take theirs
claude-sync sync-pull 097f3474 --tag "start of laptop" --as-copy   # bring back a tagged state next to mine
claude-sync sync-pull --all                             # everything missing on this machine
```

---

### `claude-sync sync-list`

List the sessions on the server / in the Git repository, grouped per session with their versions (the same output in both modes).

```bash
claude-sync sync-list [--repo URL]
```

Output:
```
Found 3 bundle(s) in 2 session(s):

[1] 097f3474 — my-app  [desktop]  |  Login bug fix  ·  1 tagged (0.4 MB)
    [a] 2026-03-20 18:43  [desktop]  097f3474-..._20260320-184320-511.bundle.gz  <- latest
         based on 097f3474-..._20260319-091500-102.bundle.gz
    [b] 2026-03-19 09:15  [laptop]  📌 start of desktop  097f3474-..._20260319-091500-102.bundle.gz

[2] bedcc029 — api-server  [laptop]  |  Implement dashboard main page
    [a] 2026-03-18 10:02  [laptop]  bedcc029-..._20260318-100200.bundle.gz  <- latest

To import a session:
  claude-sync sync-pull <session-prefix>
```

Markers: `📌 tag` = tagged (kept) version, `⑂` = parallel branch (pushed while another device had pushed a newer version), `(saved before overwrite)` = backup made by `--save-local-first` (never the latest), `based on …` = parent version. Bundles pushed by older clients have no device / session name. If the server is configured but unreachable, the command fails with a clear error (it never silently switches to Git).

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

### `claude-sync sync-delete`

Delete a session (all versions) or a single version from the server or the Git repository. Local sessions are never touched.

```bash
claude-sync sync-delete 097f3474                                  # all versions (asks for confirmation)
claude-sync sync-delete 097f3474 --bundle-file <file>             # one version
claude-sync sync-delete 097f3474 --yes                            # no confirmation (scripts / extension)
```

At least 8 characters of the session ID are required. In Git mode the files and their metadata are removed with a commit (`delete: session …`). On the server, admins can also delete any user's sessions from the dashboard.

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
claude-sync watch --idle-minutes 5 --min-interval-minutes 1440   # defaults
claude-sync watch --daemon --only-synced                         # only sessions synced before (the extension's default)
```

The daemon monitors `~/.claude/projects/*/*.jsonl`. A changed session is pushed once it has been idle for `--idle-minutes`, at most once per `--min-interval-minutes` per session, and only if it changed since its last push (`sync-push --if-changed`); with `--only-synced` only sessions this machine pushed or pulled before (`sync-push --only-if-synced`). Local copies: `CLAUDE_SYNC_KEEP_LOCAL_BACKUPS=N` keeps only the newest N per session (unset/0 = all; the extension sets it from `localBackupsKeep`). Each push uploads the whole session, so big active sessions are not re-uploaded constantly. PID is saved at `~/.claude-context-sync/watch.pid`; log at `~/.claude-context-sync/logs/watch.log`.

---

### `claude-sync server-url`

Configure the central server URL. When set, `sync-push`, `sync-pull`, `sync-list`, `sync-tag` and `sync-delete` use the server instead of Git.

```bash
claude-sync server-url                              # show current URL
claude-sync server-url https://sync.example.com    # set URL
claude-sync server-url --clear                      # remove it: back to Git mode (the token is kept)
```

There is no silent fallback: if the server is configured but unreachable, commands fail with an error instead of switching to Git.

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
claude-sync inbox --pull SHARE_ID --as-copy                # import under a new session id
claude-sync inbox --pull SHARE_ID --force                  # overwrite the local session
```

Like `sync-pull`, it never overwrites a local session by default (exit code 3); use `--as-copy` or `--force`.

```bash
claude-sync inbox
# → [abc123] usuario-a | my-app | 2026-03-20 | "Fix the auth bug"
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

Optional fields: `session.subagents` (with `--with-subagents`). Older importers ignore unknown fields.

Next to every bundle a small metadata file `<bundle>.meta.json` is stored (on the server and in the Git repo) with `device`, `session_name`, `session_id`, `client_version`, `parent`, `diverged`, `tag` (+ `tagged_at`, `tagged_by`), `backup` and `project_path` (the folder the session was started in, 0.8.6; for older bundles the server reads it once from the bundle and caches it, encrypted bundles excepted). The bundle itself is unchanged, so older clients keep working.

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

### "Session already exists" (exit code 3)
Since 0.8.0 a pull never overwrites a local session by default. Choose explicitly:
```bash
claude-sync sync-pull 097f3474 --save-local-first   # keep the local state on the remote as a tagged version, then overwrite
claude-sync sync-pull 097f3474 --as-copy            # import next to the local session under a new ID
claude-sync sync-pull 097f3474 --force              # overwrite (local backup only)
claude-sync import session.bundle.gz --force        # manual import of a bundle file
```

### "Diverged" (exit code 4)
Another device pushed a newer version of the session since this machine last pushed or pulled it. Pull theirs first (e.g. `--as-copy` or `--save-local-first`), or push anyway with `sync-push --allow-diverged` (the version is marked ⑂).

### "Server … is not reachable"
The server URL is configured but the server can't be reached. Nothing falls back to Git; try again later, or run `claude-sync server-url --clear` to use Git mode.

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

- No automatic merging of two sessions that diverged — the tools warn (⑂) and keep both versions (tags, "save local first", "import as copy"), but combining their content is manual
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

### v0.6.0
- [x] File watcher daemon (`watch --daemon` / `--stop` / `--status` / `--debounce`)
- [x] Central server mode — FastAPI server with push/pull/list/delete, token auth, admin dashboard
- [x] `server-url` command — configure HTTP backend; Git is used when no server URL is set
- [x] `token` command — save/show tokens, create users (admin)
- [x] `share` command — share a session with a specific user on the server
- [x] `inbox` command — list and download sessions shared with you
- [x] VSCode extension: Auto Sync toggle button in Local Sessions toolbar
- [x] VSCode extension: status bar item "Auto Sync: ON / OFF" (clickable)
- [x] VSCode extension: `serverUrl` and `serverToken` settings, synced to CLI on activation
- [x] VSCode extension: restarts watcher daemon on activation when `autoSync` was ON
- [x] Docker support for the central server (Dockerfile + docker-compose.yml)
- [x] Admin web dashboard at `/admin/` with session management and sharing overview

### v0.10.1 (fork, CLI + extension)
- [x] Memory sync only uploads (memory-sync, pushes, Auto Sync never download); only projects with a session this machine pushed or pulled (`memoryOnlySynced`, default on)
- [x] Session pull: memory comes only into a folder without memory; otherwise nothing is brought or touched, and it says so (no `.remote` files, no question)
- [x] **Pull Memory…** (`memory-sync --down`): explicit, preview + confirmation, only missing files

### v0.10.0 (fork, server + CLI + extension)
- [x] Memory per machine: the server / Git repo keeps every machine's memory of a project separately (`.devices/<device>/`); sync works on this machine's copy only, so two machines with the same folder never mix or overwrite each other (the cause of mixed memories, e.g. two agents in one folder on two machines)
- [x] Pull brings the memory of the session's machine, never overwrites, says so when the folder already has memory; `--memory add|none`; the extension asks first
- [x] A memory file deleted here is not downloaded again; old shared memory stays untouched

### v0.9.0 (fork, server + CLI + extension)
- [x] Memory folders: `memory-check` and two-way `memory-sync` (three-way per file, conflict copies, nothing deleted); server keeps both versions of a conflict and every overwritten version (`.history/`), lists memory projects (`GET /api/memory`); Git mode parity
- [x] Pushes / pulls use the same conflict-aware memory sync; Auto Sync uploads every project's memory a minute after a change (`autoSyncMemory`, CLI `watch --sync-memory`, default on)
- [x] VS Code: Check Memory Folders / Sync Memory Folders

### v0.8.8 (fork, extension + CLI only)
- [x] Safe Auto Sync, all in Settings: only sessions synced before (`autoSyncOnlySynced`, default on; CLI `watch --only-synced` / `sync-push --only-if-synced`), once a day per session by default (`autoSyncMinIntervalMinutes` 1440, CLI default too)
- [x] Local copies after push/pull limited per session (`localBackupsKeep`, default 2; CLI `CLAUDE_SYNC_KEEP_LOCAL_BACKUPS`)

### v0.8.7 (fork, extension only)
- [x] Fix: the extension's row buttons (e.g. "Push All Sessions of This Project") also appeared in other extensions' tree views on items with the same type name; every item menu is now limited to the extension's own Local / Remote panels, and the commands ignore tree items that are not their own (a foreign item never falls through to "push all")

### Server: Google Drive offload (fork)
- [x] `tools/offload-to-drive.sh`: bundles move to a FUSE-mounted Google Drive folder (service mode `--loop`, `--min-age-minutes`; a bundle deleted during its upload is never brought back) (verified size + MD5) and are replaced by symlinks, so the server needs no code change; the NAS backup follows the links and fails loudly when the mount is down

### Server: repair tool for the original folder (fork)
- [x] `tools/fix-project-path.sh`: picks a session's real folder from the bundle (the `cwd` matching its Claude project folder) instead of the first `cwd`; dry run by default, backup of the sidecars, optional move into the right project folder

### Server: NAS backup (fork)
- [x] Nightly complete, unencrypted backup of the server data to an SMB share: one folder per day, unchanged files as hard links, 7 daily / 4 weekly / 6 monthly kept, read-only source, `restore` command; status on the admin dashboard

### v0.8.6 (fork, server + CLI + extension)
- [x] Every version records the session's original working folder (`project_path`): sent on push (server and Git mode), read once from older bundles by the server; shown by `sync-list` (`path:`) and in the Remote hover
- [x] The VS Code extension's Pull / Pull as Copy uses it: unless the session already exists on this machine (then its current folder wins), the original folder is the default target if it exists here, even when Claude never ran there before (0.8.5 only found folders known to the local Claude projects). The CLI `sync-pull` is unchanged: it still imports into the current directory unless `--project-path` is given (`sync-list` shows the original folder as `path:`)

### v0.8.5 (fork, extension only)
- [x] Pull (and Pull as Copy) defaults to the session's original folder: its existing local folder, else the only local project with the remote project's name; several matches -> choose; the folder open in VS Code only as the last fallback

### v0.8.4 (fork, extension + CLI only)
- [x] Sync status of every local session (never pushed / changed / up to date / newer on remote / diverged), in the row, the hover and as counts on project rows; `claude-sync list` prints `Size:` and `Sync:` (this machine's last push/pull, no network)
- [x] Predefined filters for Local Sessions and Remote Bundles; `largeSessionMB` setting
- [x] Push All / project push confirmation shows the status counts; Local refreshes after push and pull

### v0.8.3 (fork, extension + CLI only)
- [x] Streamed export, import and upload of very big sessions: constant, small memory; bundle text and imported `.jsonl` byte-for-byte identical to the previous code (verified); checksum verified before the local session is touched
- [x] Fix: on Linux/macOS pulled sessions got backslash paths in `cwd`/`projectPath` (`/home/u/x` → `\home\u\x`); Windows unchanged

### v0.8.2 (fork, extension + CLI only)
- [x] Incremental listing of growing (active) sessions: only the newly appended part is read; an incomplete last line is picked up next time; shrunk/rewritten files are rescanned
- [x] Sessions listed in Claude's sessions-index.json get their readable name and project name too; index entries whose session file no longer exists are skipped
- [x] Fewer automatic re-listings (window focus at most every 5 minutes, none after a push; the refresh button always lists immediately); `list` prints a one-line summary to stderr ("[stats] list: …")

### v0.8.1 (fork, extension + CLI only)
- [x] Several Claude config dirs: `claudeDirs` setting / `--claude-dir` (only these are used when set), `$CLAUDE_CONFIG_DIR`, symlinked dirs grouped, Local Sessions grouped per dir, pull target (`--target-dir` / pick), hooks and Auto Sync per dir, `claude-dirs` command
- [x] Listing cache (only changed session files are re-read), configurable time limits (`listTimeoutSeconds`, `transferTimeoutMinutes`), clear timeout / killed messages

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

### Planned / ideas (not scheduled)
Possible future work, in no particular order. Nothing here is promised; each item is discussed before it is implemented.

**Performance**
- [ ] Incremental upload: push only the lines added since the last push instead of the whole session (biggest gain for GB-sized sessions)
- [ ] Streamed encryption: `--encrypt` still handles the whole bundle in memory; make it streaming like export / import / upload

**Security (server)**
- [ ] Rotate the admin token
- [ ] Per-device tokens (revoke one machine without touching the others)
- [ ] HTTPS in front of the server (reverse proxy example) and CSRF protection for the admin dashboard
- [ ] Encryption enabled by default / end-to-end encryption guidance

**Extension**
- [ ] Windows and macOS builds of the fork's VSIX (only Linux is built now)
- [ ] Text search in the Local Sessions panel (Remote has one; Local has the predefined filters only)
- [ ] UI for sharing sessions between users (`share` / `inbox` are CLI and dashboard only)

**Collaboration (server-side work)**
- [ ] Shared team / project workspaces: several users working on the same session line, with per-user permissions (today sharing hands over a copy; real shared use needs one common user/token)

**Project**
- [ ] Offer the fork's changes upstream as a pull request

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
