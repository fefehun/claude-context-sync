// Shared TypeScript interfaces for claude-context-sync VSCode extension
// Compatible with CLI v0.5.0 output format

export interface SessionEntry {
  sessionId: string;
  firstPrompt: string;
  messageCount: number;
  created: string;
  modified: string;
  projectDir: string;
  sessionName?: string; // readable name from the CLI "Name:" line (may be empty)
  configGroup?: string; // Claude config dir group from the CLI "Config:" line
  projectName?: string; // readable project name from the CLI "Project name:" line
  sizeBytes?: number;   // session file size (CLI "Size:" line, 0.8.4)
  syncState?: 'never' | 'unchanged' | 'changed';  // vs. this machine's last push/pull (CLI "Sync:" line)
  syncedFile?: string;  // version this machine last pushed/pulled
  syncedAt?: string;    // when
}

export interface BundleVersion {
  letter: string;    // "a", "b", "c", ...
  timestamp: string; // "2026-03-07 09:15"
  filename: string;
  isLatest: boolean;
  device?: string;      // device the version was pushed from (metadata, may be empty)
  tag?: string;         // tag text (tag = keep), '' if none
  taggedAt?: string;
  parent?: string;      // filename of the version this one was based on
  diverged?: boolean;   // pushed while another device had pushed a newer version
  backup?: boolean;     // "saved before overwrite" copy: never the session's latest
  size?: number;        // bytes
}

/** The session's latest real version (backups saved before an overwrite don't count). */
export function latestVersion(versions: BundleVersion[]): BundleVersion | undefined {
  return versions.find(v => v.isLatest) ?? versions[0];
}

/** Mark isLatest on the newest non-backup version (versions sorted newest first). */
export function markLatest(versions: BundleVersion[]): BundleVersion[] {
  const idx = versions.findIndex(v => !v.backup);
  versions.forEach((v, i) => { v.isLatest = i === (idx >= 0 ? idx : 0); });
  return versions;
}

export interface BundleGroup {
  index: number;
  sessionPrefix: string;  // first 8 chars of session UUID
  projectFolder: string;
  firstPrompt: string;
  versions: BundleVersion[];
  sessionName?: string; // readable session name (metadata, may be empty)
  device?: string;      // device of the latest version (metadata, may be empty)
  username?: string;    // owner on the central server (server mode only)
  sessionId?: string;   // full session UUID when known
  totalSize?: number;   // bytes, all versions (for sorting)
  latestIso?: string;   // ISO time of the newest version (for sorting)
  taggedCount?: number; // versions with a tag (kept)
  taggedSize?: number;  // bytes of tagged versions
  diverged?: boolean;   // any version diverged
  projectPath?: string; // original working folder on the pushing machine (0.8.6, newest known)
}

export interface DeviceEntry {
  deviceId: string;
  user: string;
  home: string;
  projects: string;
  claudeDir: string;
  isCurrent: boolean;
}

export interface CliResult {
  exitCode: number;
  stdout: string;
  stderr: string;
  timedOut: boolean;
  signal?: string | null;   // set if the CLI process was killed by a signal
  reason?: string;          // human-readable reason for timeout / kill
}

export interface CliLocation {
  path: string;
  version: string;
  bundled?: boolean;
}

export interface SessionsIndex {
  sessions: SessionIndexEntry[];
}

export interface SessionIndexEntry {
  sessionId: string;
  firstPrompt?: string;
  messageCount?: number;
  created?: string;
  modified?: string;
  projectPath?: string;
}
