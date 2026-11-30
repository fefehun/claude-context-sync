import * as vscode from 'vscode';
import * as os from 'os';
import { getDeviceName } from '../config/settings';
import { SessionEntry, BundleGroup, BundleVersion } from '../types';
import { LocalBackup } from '../cli/bundleReader';
import { decodeProjectDir, formatDate } from '../cli/outputParser';

// ─────────────────────────────────────────────
// Local tree nodes
// ─────────────────────────────────────────────

export class ProjectNode extends vscode.TreeItem {
  readonly sessions: SessionEntry[];
  readonly projectDir: string;

  constructor(projectDir: string, sessions: SessionEntry[]) {
    const label = decodeProjectDir(projectDir);
    super(label, vscode.TreeItemCollapsibleState.Expanded);
    this.projectDir = projectDir;
    this.sessions = sessions;
    this.description = `${sessions.length} session${sessions.length !== 1 ? 's' : ''}`;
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

  constructor(entry: SessionEntry, hasBackups: boolean = false) {
    const shortId = entry.sessionId.slice(0, 8);
    const collapsible = hasBackups
      ? vscode.TreeItemCollapsibleState.Collapsed
      : vscode.TreeItemCollapsibleState.None;
    // Prefer the readable session name; fall back to the first prompt, then the ID
    const name = entry.sessionName || entry.firstPrompt;
    super(name ? `${shortId}  — ${shorten(name, 60)}` : shortId, collapsible);
    this.sessionId = entry.sessionId;
    this.entry = entry;
    this.description = formatDate(entry.modified);
    const device = localDeviceName();
    const md = new vscode.MarkdownString();
    md.appendMarkdown(`**${escapeMd(name || shortId)}**\n\n`);
    md.appendMarkdown(`Device: ${escapeMd(device)}  \n`);
    md.appendMarkdown(`Project: ${escapeMd(decodeProjectDir(entry.projectDir))}  \n`);
    md.appendMarkdown(`Session: \`${entry.sessionId}\`  \n`);
    md.appendMarkdown(`Messages: ${entry.messageCount} · Modified: ${escapeMd(formatDate(entry.modified))}`);
    this.tooltip = md;
    this.iconPath = new vscode.ThemeIcon('comment-discussion');
    this.contextValue = 'session';
  }
}

function escapeMd(text: string): string {
  return (text || '').replace(/[\\`*_{}\[\]()#+\-.!|<>]/g, '\\$&');
}

// ─────────────────────────────────────────────
// Remote tree nodes
// ─────────────────────────────────────────────

export class RemoteProjectNode extends vscode.TreeItem {
  readonly groups: BundleGroup[];
  readonly projectFolder: string;

  constructor(projectFolder: string, groups: BundleGroup[]) {
    super(projectFolder, vscode.TreeItemCollapsibleState.Expanded);
    this.projectFolder = projectFolder;
    this.groups = groups;
    this.description = `${groups.length} session${groups.length !== 1 ? 's' : ''}`;
    this.iconPath = new vscode.ThemeIcon('repo');
    this.contextValue = 'remoteProject';
  }
}

export class RemoteSessionNode extends vscode.TreeItem {
  readonly group: BundleGroup;

  constructor(group: BundleGroup) {
    // Label: "device · session name" (fallbacks: name, first prompt, ID prefix)
    const name = group.sessionName || group.firstPrompt;
    const parts = [group.device, name ? shorten(name, 60) : ''].filter(Boolean);
    const label = parts.length ? parts.join(' · ') : group.sessionPrefix;
    const state = group.versions.length > 1
      ? vscode.TreeItemCollapsibleState.Collapsed
      : vscode.TreeItemCollapsibleState.None;
    super(label, state);
    this.group = group;
    const when = group.versions[0]?.timestamp ?? '';
    this.description = `${group.sessionPrefix} · ${when}`;
    const md = new vscode.MarkdownString();
    md.appendMarkdown(`**${escapeMd(group.device || '(unknown device)')} · ${escapeMd(name || group.sessionPrefix)}**\n\n`);
    md.appendMarkdown(`Project: ${escapeMd(group.projectFolder || '(none)')}  \n`);
    md.appendMarkdown(`Session: \`${group.sessionId || group.sessionPrefix}\`  \n`);
    if (group.username) { md.appendMarkdown(`User: ${escapeMd(group.username)}  \n`); }
    md.appendMarkdown(`${group.versions.length} version${group.versions.length !== 1 ? 's' : ''}, latest ${escapeMd(when)}`);
    this.tooltip = md;
    this.iconPath = new vscode.ThemeIcon('cloud');
    this.contextValue = 'remoteSession';
  }
}

export class RemoteDeviceNode extends vscode.TreeItem {
  readonly groups: BundleGroup[];
  readonly device: string;

  constructor(device: string, groups: BundleGroup[]) {
    super(device || '(unknown device)', vscode.TreeItemCollapsibleState.Expanded);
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

export class RemoteVersionNode extends vscode.TreeItem {
  readonly version: BundleVersion;
  readonly sessionPrefix: string;

  constructor(version: BundleVersion, sessionPrefix: string) {
    const label = `[${version.letter}] ${version.timestamp}${version.isLatest ? '  ← latest' : ''}`;
    super(label, vscode.TreeItemCollapsibleState.None);
    this.version = version;
    this.sessionPrefix = sessionPrefix;
    this.description = version.device ? `${version.device} · ${version.filename}` : version.filename;
    this.tooltip = version.device ? `${version.filename}\nDevice: ${version.device}` : version.filename;
    this.iconPath = new vscode.ThemeIcon('history');
    this.contextValue = 'remoteVersion';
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
    this.backup = backup;
    this.isActive = isActive;
    this.description = isActive ? '← em uso' : backup.sessionPrefix;
    this.tooltip = `${backup.filename}\n${backup.fullPath}`;
    this.iconPath = new vscode.ThemeIcon(isActive ? 'check' : 'archive');
    this.contextValue = isActive ? 'backupActive' : 'backup';
  }
}

export type TreeNode = ProjectNode | SessionNode | RemoteDeviceNode | RemoteProjectNode | RemoteSessionNode | RemoteVersionNode | MessageNode | BackupProjectNode | BackupNode | vscode.TreeItem;
