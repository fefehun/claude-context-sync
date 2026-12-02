import * as vscode from 'vscode';
import { CliRunner } from '../cli/cliRunner';
import { parseListOutput } from '../cli/outputParser';
import { readLocalBackups, LocalBackup } from '../cli/bundleReader';
import { BundleGroup, SessionEntry } from '../types';
import { ConfigGroupNode, MessageNode, ProjectNode, SessionNode, BackupProjectNode, BackupNode, TreeNode, localDeviceName } from './treeNodes';
import { getLargeSessionBytes, getListTimeoutMs } from '../config/settings';
import { computeStatus, LocalPreset, LOCAL_PRESETS, matchesLocalPreset, remoteLookup, RemoteLookup, StatusInfo, SyncStatus } from './syncStatus';

/** What the Remote panel currently knows (undefined groups = remote not available). */
export type RemoteSource = () => BundleGroup[] | undefined;

export class SessionTreeProvider implements vscode.TreeDataProvider<TreeNode> {
  private _onDidChangeTreeData = new vscode.EventEmitter<TreeNode | undefined | void>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;

  private sessions: SessionEntry[] = [];
  // Map: sessionPrefix -> backups sorted newest-first
  private backupsByPrefix = new Map<string, LocalBackup[]>();
  private loading = false;
  private loaded = false;
  private inFlight = false;
  private lastError = '';
  private lastFinished = 0;   // Date.now() when the last listing finished
  private preset: LocalPreset = 'all';
  private remoteSource: RemoteSource = () => undefined;
  private statusCache = new Map<string, StatusInfo>();
  private _onDidLoad = new vscode.EventEmitter<void>();
  /** Fired after a listing finished (the Remote panel uses it for its filters). */
  readonly onDidLoad = this._onDidLoad.event;

  constructor(private runner: CliRunner) {}

  /** Where the sync status gets the remote versions from (the Remote panel). */
  setRemoteSource(source: RemoteSource): void {
    this.remoteSource = source;
    this.remoteChanged();
  }

  /** The Remote list changed: recompute the statuses. */
  remoteChanged(): void {
    this.statusCache.clear();
    this.lookupFor = undefined;
    this._onDidChangeTreeData.fire();
  }

  setPreset(preset: LocalPreset): void {
    this.preset = preset;
    this._onDidChangeTreeData.fire();
  }

  getPreset(): LocalPreset {
    return this.preset;
  }

  isLoaded(): boolean {
    return this.loaded && !this.lastError;
  }

  getSessions(): SessionEntry[] {
    return this.sessions;
  }

  /** Sync status of a local session (cached until the local or remote list changes). */
  statusOf(entry: SessionEntry): StatusInfo {
    let st = this.statusCache.get(entry.sessionId);
    if (!st) {
      if (this.lookupFor === undefined) {
        const groups = this.remoteSource();
        this.lookupFor = groups ? remoteLookup(groups) : null;
      }
      st = computeStatus(entry, this.lookupFor ?? undefined, localDeviceName());
      this.statusCache.set(entry.sessionId, st);
    }
    return st;
  }
  private lookupFor: RemoteLookup | null | undefined = undefined;

  /** Status counts of sessions, e.g. for the Push All confirmation. */
  statusesOf(sessions: SessionEntry[]): SyncStatus[] {
    return sessions.map(s => this.statusOf(s).status);
  }

  private filtered(source: SessionEntry[]): SessionEntry[] {
    if (this.preset === 'all') { return source; }
    const ctx = {
      status: (e: SessionEntry) => this.statusOf(e).status,
      largeBytes: getLargeSessionBytes(),
      now: Date.now(),
      workspacePath: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath
    };
    return source.filter(e => matchesLocalPreset(e, this.preset, ctx));
  }

  /** " · 2 to push" for project / config rows ('' if nothing to push). */
  private countText(sessions: SessionEntry[]): string {
    const n = sessions.filter(s => { const st = this.statusOf(s).status; return st === 'never' || st === 'changed'; }).length;
    const d = sessions.filter(s => { const st = this.statusOf(s).status; return st === 'diverged' || st === 'remoteNewer'; }).length;
    return (n ? ` · ${n} to push` : '') + (d ? ` · ${d} newer on remote` : '');
  }

  /**
   * Reload the session list. The current list stays visible while loading
   * ("Loading…" only on the very first load); concurrent refreshes are coalesced.
   */
  /**
   * Automatic refresh (window focus etc.): only if the last listing finished at
   * least `minAgeMs` ago and none is running. The ↺ button uses refresh().
   */
  refreshIfStale(minAgeMs: number): void {
    if (this.inFlight || Date.now() - this.lastFinished < minAgeMs) { return; }
    this.refresh();
  }

  refresh(): void {
    if (this.inFlight) { return; }
    this.inFlight = true;
    if (!this.loaded) {
      this.loading = true;
      this._onDidChangeTreeData.fire();
    }
    this.loadSessions().finally(() => { this.inFlight = false; this.lastFinished = Date.now(); });
  }

  private async loadSessions(): Promise<void> {
    const result = await this.runner.run(['list', '--limit', '5000'], { timeoutMs: getListTimeoutMs() });
    this.loading = false;
    this.loaded = true;
    this.lastError = '';
    if (result.exitCode === 0) {
      this.sessions = parseListOutput(result.stdout);
    } else if (result.reason) {
      // Timeout / killed: say why instead of showing an empty panel
      this.lastError = `Listing ${result.reason}` + (result.timedOut
        ? ' — increase claudeContextSync.listTimeoutSeconds (the first listing of many big sessions is slow; later ones use a cache)'
        : '');
      vscode.window.showWarningMessage(`Claude Sync: ${this.lastError}`, 'Open Settings').then(a => {
        if (a === 'Open Settings') {
          vscode.commands.executeCommand('workbench.action.openSettings', 'claudeContextSync.listTimeoutSeconds');
        }
      });
    } else if (!this.sessions.length) {
      // Keep showing the previous list on a transient error; only clear if empty anyway
      this.sessions = [];
      // Don't show error on first load if there are genuinely no sessions yet
      const errText = (result.stderr || result.stdout).trim();
      if (errText && !errText.includes('No sessions found') && !errText.includes('No projects found')) {
        vscode.window.showWarningMessage(`Claude Sync: Could not load local sessions. Check the Output panel for details.`);
      }
    }

    // Load local backups from filesystem (no CLI needed)
    this.backupsByPrefix.clear();
    const backups = readLocalBackups();
    for (const b of backups) {
      if (!this.backupsByPrefix.has(b.sessionPrefix)) {
        this.backupsByPrefix.set(b.sessionPrefix, []);
      }
      this.backupsByPrefix.get(b.sessionPrefix)!.push(b);
    }
    // Sort each group newest-first
    for (const list of this.backupsByPrefix.values()) {
      list.sort((a, b) => b.timestamp.localeCompare(a.timestamp));
    }

    this.statusCache.clear();
    this.lookupFor = undefined;
    this._onDidChangeTreeData.fire();
    this._onDidLoad.fire();
  }

  getTreeItem(element: TreeNode): vscode.TreeItem {
    return element;
  }

  getChildren(element?: TreeNode): vscode.ProviderResult<TreeNode[]> {
    if (this.loading) {
      return [new LoadingNode()];
    }

    if (!element) {
      if (this.lastError && !this.sessions.length) {
        return [new MessageNode(this.lastError, 'error', this.lastError,
          { command: 'claudeContextSync.refreshLocal', title: 'Retry' })];
      }
      const visible = this.filtered(this.sessions);
      if (!visible.length && this.sessions.length && this.preset !== 'all') {
        const label = LOCAL_PRESETS.find(p => p.value === this.preset)?.label ?? this.preset;
        return [new MessageNode(`No sessions match the filter "${label}"`, 'filter',
          'Clear the filter with the button in the panel title',
          { command: 'claudeContextSync.clearLocalPreset', title: 'Clear filter' })];
      }
      const groups = [...new Set(this.sessions.map(s => s.configGroup ?? ''))];
      if (groups.length > 1) {
        return groups
          .map(g => visible.filter(s => (s.configGroup ?? '') === g))
          .filter(list => list.length)
          .map(list => new ConfigGroupNode(list[0].configGroup ?? '', list, this.countText(list)));
      }
      return this.buildProjectNodes(visible);
    }

    if (element instanceof ConfigGroupNode) {
      return this.buildProjectNodes(element.sessions);
    }

    if (element instanceof ProjectNode) {
      return element.sessions.map(s => {
        const prefix = s.sessionId.slice(0, 8);
        const hasBackups = (this.backupsByPrefix.get(prefix) ?? []).length > 0;
        return new SessionNode(s, hasBackups, this.statusOf(s));
      });
    }

    // Session node → show backup project folder as child if backups exist
    if (element instanceof SessionNode) {
      const prefix = element.sessionId.slice(0, 8);
      const backups = this.backupsByPrefix.get(prefix) ?? [];
      if (backups.length === 0) { return []; }
      // Group by project folder
      const byProject = new Map<string, LocalBackup[]>();
      for (const b of backups) {
        const key = b.projectFolder || '(root)';
        if (!byProject.has(key)) { byProject.set(key, []); }
        byProject.get(key)!.push(b);
      }
      return [...byProject.entries()].map(
        ([proj, list]) => new BackupProjectNode(proj, list)
      );
    }

    if (element instanceof BackupProjectNode) {
      const backups = element.backups;
      // The most recent backup = "em uso" (active), rest are older
      return backups.map((b, i) => new BackupNode(b, i === 0));
    }

    return [];
  }

  private buildProjectNodes(source: SessionEntry[]): ProjectNode[] {
    const map = new Map<string, SessionEntry[]>();
    for (const s of source) {
      const dir = s.projectDir || 'unknown';
      if (!map.has(dir)) { map.set(dir, []); }
      map.get(dir)!.push(s);
    }

    const nodes: ProjectNode[] = [];
    for (const [dir, sessions] of map) {
      nodes.push(new ProjectNode(dir, sessions, this.countText(sessions)));
    }

    nodes.sort((a, b) => a.label!.toString().localeCompare(b.label!.toString()));
    return nodes;
  }
}

class LoadingNode extends vscode.TreeItem {
  constructor() {
    super('Loading...', vscode.TreeItemCollapsibleState.None);
    this.iconPath = new vscode.ThemeIcon('loading~spin');
  }
}
