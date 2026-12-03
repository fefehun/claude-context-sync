import * as vscode from 'vscode';
import * as os from 'os';
import { getDeviceName } from '../config/settings';
import { SessionEntry, BundleGroup, BundleVersion } from '../types';
import { LocalBackup } from '../cli/bundleReader';
import { StatusInfo, STATUS_ICON, STATUS_TEXT } from './syncStatus';
import { decodeProjectDir, formatDate } from '../cli/outputParser';

// ─────────────────────────────────────────────
// Local tree nodes
// ─────────────────────────────────────────────

/** Top level of Local Sessions when several (separate) Claude config dirs are configured. */
export class ConfigGroupNode extends vscode.TreeItem {
  readonly sessions: SessionEntry[];
  readonly group: string;

  constructor(group: string, sessions: SessionEntry[], extra: string = '') {
    super(group || '(config dir)', vscode.TreeItemCollapsibleState.Expanded);
    this.id = `local:config:${group}`;
    this.group = group;
    this.sessions = sessions;
    this.description = `${sessions.length} session${sessions.length !== 1 ? 's' : ''}${extra}`;
    this.tooltip = `Claude config dir: ${group}`;
    this.iconPath = new vscode.ThemeIcon('account');
    this.contextValue = 'configGroup';
  }
}

export class ProjectNode extends vscode.TreeItem {
  readonly sessions: SessionEntry[];
  readonly projectDir: string;

  constructor(projectDir: string, sessions: SessionEntry[], extra: string = '') {
    const label = sessions.find(s => s.projectName)?.projectName || decodeProjectDir(projectDir);
    super(label, vscode.TreeItemCollapsibleState.Expanded);
    this.id = `local:project:${sessions[0]?.configGroup ?? ''}:${projectDir}`;
    this.projectDir = projectDir;
    this.sessions = sessions;
    this.description = `${sessions.length} session${sessions.length !== 1 ? 's' : ''}${extra}`;
    this.iconPath = new vscode.ThemeIcon('folder');
    this.contextValue = 'project';
    this.tooltip = projectDir;
  }
}

/** Name of this machine as sent with pushes (deviceName setting, else hostname). */
export function localDeviceName(): string {
  return getDeviceName().trim() || os.hostname();
}

function shorten(text: string, max: number): string {
  return text.length > max ? text.slice(0, max) + '…' : text;
}

export class SessionNode extends vscode.TreeItem {
  readonly sessionId: string;
  readonly entry: SessionEntry;

  readonly status?: StatusInfo;

  constructor(entry: SessionEntry, hasBackups: boolean = false, status?: StatusInfo) {
    const shortId = entry.sessionId.slice(0, 8);
    const collapsible = hasBackups
      ? vscode.TreeItemCollapsibleState.Collapsed
      : vscode.TreeItemCollapsibleState.None;
    // Prefer the readable session name; fall back to the first prompt, then the ID
    const name = entry.sessionName || entry.firstPrompt;
    super(name ? `${shortId}  — ${shorten(name, 60)}` : shortId, collapsible);
    this.sessionId = entry.sessionId;
    this.entry = entry;
    this.id = `local:session:${entry.sessionId}`;
    this.status = status;
    // "🟠 changed · 02/12/2026" ; up to date: only the icon
    const st = status ? (status.status === 'uptodate'
      ? `${STATUS_ICON.uptodate} ` : `${STATUS_ICON[status.status]} ${STATUS_TEXT[status.status]} · `) : '';
    this.description = st + formatDate(entry.modified);
    const extra: [string, string][] = [['Messages', String(entry.messageCount)]];
    if (entry.sizeBytes) { extra.push(['Size', formatSize(entry.sizeBytes)]); }
    if (status) {
      extra.push(['Sync status', `${STATUS_ICON[status.status]} ${STATUS_TEXT[status.status]} — ${status.detail}`]);
    }
    this.tooltip = sessionTooltip({
      sessionName: name,
      project: entry.projectName || decodeProjectDir(entry.projectDir),
      sessionId: entry.sessionId,
      modified: formatDateTime(entry.modified),
      extra
    });
    this.iconPath = new vscode.ThemeIcon('comment-discussion');
    this.contextValue = 'session';
  }
}

function escapeMd(text: string): string {
  return (text || '').replace(/[\\`*_{}\[\]()#+\-.!|<>]/g, '\\$&');
}

/** ISO timestamp → "DD/MM/YYYY HH:MM" (same format as Remote versions). */
function formatDateTime(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso || '');
  return m ? `${m[3]}/${m[2]}/${m[1]} ${m[4]}:${m[5]}` : (iso || '');
}

interface TooltipFields {
  sessionName: string;
  device?: string;       // Remote only — never passed for Local sessions
  project: string;
  sessionId: string;
  modified: string;
  extra?: [string, string][];  // e.g. Messages (Local), Versions / User (Remote)
}

/** One hover layout for Local and Remote sessions, with explicit labels. */
function sessionTooltip(f: TooltipFields): vscode.MarkdownString {
  const rows: [string, string][] = [['Session name', f.sessionName || '(no name)']];
  if (f.device !== undefined) { rows.push(['Device', f.device || '(unknown device)']); }
  rows.push(['Project', f.project || '(none)'], ['Session ID', f.sessionId], ['Modified', f.modified || '—']);
  rows.push(...(f.extra ?? []));
  const md = new vscode.MarkdownString();
  md.appendMarkdown(rows.map(([k, v]) => `**${k}:** ${escapeMd(v)}`).join('  \n'));
  return md;
}

// ─────────────────────────────────────────────
// Remote tree nodes
// ─────────────────────────────────────────────

export class RemoteProjectNode extends vscode.TreeItem {
  readonly groups: BundleGroup[];
  readonly idScope: string;
  readonly projectFolder: string;

  constructor(projectFolder: string, groups: BundleGroup[], idScope: string = '') {
    super(projectFolder, vscode.TreeItemCollapsibleState.Expanded);
    this.id = `remote:project:${idScope}:${projectFolder}`;
    this.idScope = idScope;
    this.projectFolder = projectFolder;
    this.groups = groups;
    this.description = `${groups.length} session${groups.length !== 1 ? 's' : ''}`;
    this.iconPath = new vscode.ThemeIcon('repo');
    this.contextValue = 'remoteProject';
  }
}

export class RemoteSessionNode extends vscode.TreeItem {
  readonly group: BundleGroup;

  constructor(group: BundleGroup, idScope: string = '') {
    // Label: "device · session name" (fallbacks: name, first prompt, ID prefix)
    const name = group.sessionName || group.firstPrompt;
    const parts = [group.device, name ? shorten(name, 60) : ''].filter(Boolean);
    const label = parts.length ? parts.join(' · ') : group.sessionPrefix;
    const state = group.versions.length > 1
      ? vscode.TreeItemCollapsibleState.Collapsed
      : vscode.TreeItemCollapsibleState.None;
    super(label, state);
    this.group = group;
    this.id = `remote:session:${idScope}:${group.projectFolder}:${group.sessionPrefix}`;
    const when = group.versions[0]?.timestamp ?? '';
    const tagged = group.taggedCount ? ` · ${group.taggedCount} tagged` : '';
    this.description = `${group.sessionPrefix} · ${when}${tagged}${group.diverged ? ' · ⑂' : ''}`;
    const extra: [string, string][] = [];
    if (group.projectPath) { extra.push(['Original folder', group.projectPath]); }
    extra.push(['Versions', String(group.versions.length)]);
    if (group.taggedCount) {
      extra.push(['Tagged versions', `${group.taggedCount} (${formatSize(group.taggedSize)})`]);
    }
    if (group.username) { extra.push(['User', group.username]); }
    this.tooltip = sessionTooltip({
      sessionName: name,
      device: group.device || '',
      project: group.projectFolder,
      sessionId: group.sessionId || group.sessionPrefix,
      modified: when,
      extra
    });
    this.iconPath = new vscode.ThemeIcon('cloud');
    this.contextValue = 'remoteSession';
  }
}

export class RemoteDeviceNode extends vscode.TreeItem {
  readonly groups: BundleGroup[];
  readonly device: string;

  constructor(device: string, groups: BundleGroup[]) {
    super(device || '(unknown device)', vscode.TreeItemCollapsibleState.Expanded);
    this.id = `remote:device:${device}`;
    this.device = device;
    this.groups = groups;
    this.description = `${groups.length} session${groups.length !== 1 ? 's' : ''}`;
    this.iconPath = new vscode.ThemeIcon('device-desktop');
    this.contextValue = 'remoteDevice';
  }
}

/** Informational / error row shown in place of an empty tree. */
export class MessageNode extends vscode.TreeItem {
  constructor(text: string, icon: string = 'info', tooltip?: string, command?: vscode.Command) {
    super(text, vscode.TreeItemCollapsibleState.None);
    this.iconPath = new vscode.ThemeIcon(icon);
    this.tooltip = tooltip ?? text;
    if (command) { this.command = command; }
    this.contextValue = 'message';
  }
}

export function formatSize(bytes?: number): string {
  if (!bytes) { return '0 MB'; }
  return bytes >= 1024 * 1024 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export class RemoteVersionNode extends vscode.TreeItem {
  readonly version: BundleVersion;
  readonly sessionPrefix: string;

  constructor(version: BundleVersion, sessionPrefix: string) {
    // "📌 [b] 02/12/2026 09:15 — working login", "⑂" for parallel branches
    const pin = version.tag ? '📌 ' : '';
    const fork = (version.diverged ? ' ⑂' : '') + (version.backup ? ' (saved before overwrite)' : '');
    const tag = version.tag ? ` — ${version.tag}` : '';
    const label = `${pin}[${version.letter}] ${version.timestamp}${tag}${fork}${version.isLatest ? '  ← latest' : ''}`;
    super(label, vscode.TreeItemCollapsibleState.None);
    this.id = `remote:version:${version.filename}`;
    this.version = version;
    this.sessionPrefix = sessionPrefix;
    this.description = [version.device, formatSize(version.size)].filter(Boolean).join(' · ');
    const rows: [string, string][] = [];
    if (version.tag) { rows.push(['Tag', `${version.tag} (kept)`]); }
    rows.push(['Device', version.device || '(unknown device)'], ['Modified', version.timestamp],
      ['Size', formatSize(version.size)]);
    if (version.parent) { rows.push(['Based on', version.parent]); }
    if (version.diverged) { rows.push(['⑂ Parallel branch', 'another device had pushed a newer version']); }
    rows.push(['File', version.filename]);
    const md = new vscode.MarkdownString();
    md.appendMarkdown(rows.map(([k, v]) => `**${k}:** ${escapeMd(v)}`).join('  \n'));
    this.tooltip = md;
    this.iconPath = new vscode.ThemeIcon(version.tag ? 'pinned' : 'history');
    this.contextValue = version.tag ? 'remoteVersionTagged' : 'remoteVersion';
  }
}

// ─────────────────────────────────────────────
// Backup tree nodes (local backups)
// ─────────────────────────────────────────────

export class BackupProjectNode extends vscode.TreeItem {
  readonly backups: LocalBackup[];
  readonly projectFolder: string;

  constructor(projectFolder: string, backups: LocalBackup[]) {
    super(projectFolder, vscode.TreeItemCollapsibleState.Collapsed);
    this.id = `local:backup-project:${backups[0]?.sessionPrefix ?? ''}:${projectFolder}`;
    this.projectFolder = projectFolder;
    this.backups = backups;
    this.description = `${backups.length} backup${backups.length !== 1 ? 's' : ''}`;
    this.iconPath = new vscode.ThemeIcon('folder');
    this.contextValue = 'backupProject';
  }
}

export class BackupNode extends vscode.TreeItem {
  readonly backup: LocalBackup;
  readonly isActive: boolean;

  constructor(backup: LocalBackup, isActive: boolean) {
    const label = backup.timestampDisplay;
    super(label, vscode.TreeItemCollapsibleState.None);
    this.id = `local:backup:${backup.fullPath}`;
    this.backup = backup;
    this.isActive = isActive;
    this.description = isActive ? '← em uso' : backup.sessionPrefix;
    this.tooltip = `${backup.filename}\n${backup.fullPath}`;
    this.iconPath = new vscode.ThemeIcon(isActive ? 'check' : 'archive');
    this.contextValue = isActive ? 'backupActive' : 'backup';
  }
}

export type TreeNode = ConfigGroupNode | ProjectNode | SessionNode | RemoteDeviceNode | RemoteProjectNode | RemoteSessionNode | RemoteVersionNode | MessageNode | BackupProjectNode | BackupNode | vscode.TreeItem;
