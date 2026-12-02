import * as vscode from 'vscode';
import { CliRunner } from '../cli/cliRunner';
import { readLocalBundles, groupBundles } from '../cli/bundleReader';
import { fetchServerBundles, groupServerBundles } from '../cli/serverClient';
import { getLargeSessionBytes, getServerUrl, getServerToken } from '../config/settings';
import { BundleGroup } from '../types';
import { MessageNode, RemoteDeviceNode, RemoteProjectNode, RemoteSessionNode, RemoteVersionNode, TreeNode, localDeviceName } from './treeNodes';
import { matchesRemotePreset, RemotePreset, REMOTE_PRESETS, SyncStatus } from './syncStatus';

/** Local sync status per session ID (undefined = not on this machine), or undefined if the Local list isn't loaded. */
export type LocalSource = () => ((sessionId: string) => SyncStatus | undefined) | undefined;

export type RemoteGroupBy = 'project' | 'device';
export type RemoteSort = 'latest' | 'name' | 'size';

export class RemoteTreeProvider implements vscode.TreeDataProvider<TreeNode> {
  private _onDidChangeTreeData = new vscode.EventEmitter<TreeNode | undefined | void>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;

  private groups: BundleGroup[] = [];
  private loading = false;
  private loaded = false;
  private lastError = '';
  private inFlight = false;
  private groupBy: RemoteGroupBy = 'project';
  private sort: RemoteSort = 'latest';
  private filter = '';
  private preset: RemotePreset = 'all';
  private localSource: LocalSource = () => undefined;
  private _onDidLoad = new vscode.EventEmitter<void>();
  /** Fired after the remote list was (re)loaded (the Local panel recomputes its statuses). */
  readonly onDidLoad = this._onDidLoad.event;

  constructor(private runner: CliRunner) {}

  setLocalSource(source: LocalSource): void {
    this.localSource = source;
  }

  /** The Local list changed (only matters for the filters that use it). */
  localChanged(): void {
    if (this.preset === 'notHere' || this.preset === 'newerThanLocal') { this._onDidChangeTreeData.fire(); }
  }

  setPreset(preset: RemotePreset): void {
    this.preset = preset;
    this._onDidChangeTreeData.fire();
  }

  getPreset(): RemotePreset {
    return this.preset;
  }

  /** The groups if the remote list is loaded without error, else undefined (status "unknown"). */
  availableGroups(): BundleGroup[] | undefined {
    return this.loaded && !this.loading && !this.lastError ? this.groups : undefined;
  }

  setGroupBy(mode: RemoteGroupBy): void {
    this.groupBy = mode;
    this._onDidChangeTreeData.fire();
  }

  setSort(mode: RemoteSort): void {
    this.sort = mode;
    this._onDidChangeTreeData.fire();
  }

  /** Case-insensitive filter on session name, device, project, session ID and user ('' = off). */
  setFilter(text: string): void {
    this.filter = text.trim().toLowerCase();
    this._onDidChangeTreeData.fire();
  }

  getFilter(): string {
    return this.filter;
  }

  /** Groups after filter + sort (what the tree shows). */
  private visibleGroups(source: BundleGroup[] = this.groups): BundleGroup[] {
    let list = source;
    if (this.filter) {
      const f = this.filter;
      list = list.filter(g => [g.sessionName, g.firstPrompt, g.device, g.projectFolder, g.sessionId,
        g.sessionPrefix, g.username, ...g.versions.map(v => v.tag)].some(v => (v || '').toLowerCase().includes(f)));
    }
    if (this.preset !== 'all') {
      const status = this.localSource();
      const ctx = {
        localStatus: (sid: string) => status?.(sid),
        localKnown: !!status,
        thisDevice: localDeviceName(),
        largeBytes: getLargeSessionBytes()
      };
      list = list.filter(g => matchesRemotePreset(g, this.preset, ctx));
    }
    const name = (g: BundleGroup) => (g.sessionName || g.firstPrompt || g.sessionPrefix).toLowerCase();
    const sorted = [...list];
    if (this.sort === 'name') { sorted.sort((a, b) => name(a).localeCompare(name(b))); }
    else if (this.sort === 'size') { sorted.sort((a, b) => (b.totalSize ?? 0) - (a.totalSize ?? 0)); }
    else { sorted.sort((a, b) => (b.latestIso ?? '').localeCompare(a.latestIso ?? '')); }
    return sorted;
  }

  getGroups(): BundleGroup[] {
    return this.groups;
  }

  /**
   * Called on activation / window focus. Since 0.8.0 both modes load fresh
   * data (git mode fetches the repo first instead of showing a stale clone).
   */
  loadLocal(): void {
    this.lastError = '';
    this.refresh();
  }

  /** Pull from remote then reload. Called when user clicks refresh. */
  /**
   * Reload from the server / git folder. The current list stays visible while
   * loading ("Fetching…" only on the very first load), and concurrent
   * refreshes are coalesced.
   */
  refresh(): void {
    if (this.inFlight) { return; }
    this.inFlight = true;
    if (!this.loaded) {
      this.loading = true;
      this._onDidChangeTreeData.fire();
    }
    this.loadRemote().finally(() => { this.inFlight = false; });
  }

  private async loadRemote(): Promise<void> {
    this.lastError = '';
    const serverUrl = getServerUrl();
    if (serverUrl) {
      await this.loadFromServer(serverUrl);
      return;
    }

    const syncDir = require('path').join(require('os').homedir(), '.claude-sync-git');
    const fs = require('fs') as typeof import('fs');

    if (fs.existsSync(require('path').join(syncDir, '.git'))) {
      // Pull latest from remote — ignore errors (offline, auth issues)
      await this.runner.run(['sync-list'], { timeoutMs: 30_000 }).catch(() => undefined);
    }

    // Read bundles directly from local filesystem (no exe needed)
    try {
      const bundles = readLocalBundles();
      this.groups = groupBundles(bundles);
    } catch (err) {
      this.groups = [];
      vscode.window.showErrorMessage(
        `Claude Sync: Could not read local bundle directory. ${err instanceof Error ? err.message : err}`
      );
    }

    this.loading = false;
    this.loaded = true;
    this._onDidChangeTreeData.fire();
    this._onDidLoad.fire();
  }

  /** Server mode: list bundles straight from the central server API. */
  private async loadFromServer(serverUrl: string): Promise<void> {
    this.lastError = '';
    try {
      const bundles = await fetchServerBundles(serverUrl, getServerToken());
      this.groups = groupServerBundles(bundles);
    } catch (err) {
      this.groups = [];
      this.lastError = err instanceof Error ? err.message : String(err);
      vscode.window.showErrorMessage(
        `Claude Sync: Could not list bundles from server ${serverUrl}. ${this.lastError}`
      );
    }
    this.loading = false;
    this.loaded = true;
    this._onDidChangeTreeData.fire();
    this._onDidLoad.fire();
  }

  getTreeItem(element: TreeNode): vscode.TreeItem {
    return element;
  }

  getChildren(element?: TreeNode): vscode.ProviderResult<TreeNode[]> {
    if (!this.loaded && !this.loading) {
      return [new NotLoadedNode()];
    }

    if (this.loading) {
      return [new LoadingNode()];
    }

    if (!element) {
      if (this.lastError) {
        return [new MessageNode(`Server error: ${this.lastError}`, 'error', this.lastError,
          { command: 'claudeContextSync.refreshRemote', title: 'Retry' })];
      }
      if (this.groups.length === 0) {
        const text = getServerUrl()
          ? 'No sessions on the server yet — use "Push All" in Local Sessions'
          : 'No bundles in the local git sync folder yet';
        return [new MessageNode(text)];
      }
      const visible = this.visibleGroups();
      if (visible.length === 0 && this.preset !== 'all') {
        const label = REMOTE_PRESETS.find(p => p.value === this.preset)?.label ?? this.preset;
        return [new MessageNode(`No sessions match the filter "${label}"${this.filter ? ` and "${this.filter}"` : ''}`, 'filter',
          'Clear the filter with the button in the panel title',
          { command: 'claudeContextSync.clearRemotePreset', title: 'Clear filter' })];
      }
      if (visible.length === 0) {
        return [new MessageNode(`No sessions match "${this.filter}"`, 'search',
          'Clear the filter with the ✕ button in the panel title',
          { command: 'claudeContextSync.clearRemoteFilter', title: 'Clear filter' })];
      }
      return this.groupBy === 'device' ? this.buildDeviceNodes(visible) : this.buildProjectNodes(visible);
    }

    if (element instanceof RemoteDeviceNode) {
      return this.buildProjectNodes(element.groups, `dev:${element.device}`);
    }

    if (element instanceof RemoteProjectNode) {
      return element.groups.map(g => new RemoteSessionNode(g, element.idScope));
    }

    if (element instanceof RemoteSessionNode) {
      return element.group.versions.map(v => new RemoteVersionNode(v, element.group.sessionPrefix));
    }

    return [];
  }

  /** Device > Project > Session; sessions without device metadata go to "(unknown device)". */
  private buildDeviceNodes(source: BundleGroup[]): RemoteDeviceNode[] {
    const map = new Map<string, BundleGroup[]>();
    for (const g of source) {
      const key = g.device || '';
      if (!map.has(key)) { map.set(key, []); }
      map.get(key)!.push(g);
    }
    return [...map.entries()]
      .sort(([a], [b]) => (a === '' ? 1 : b === '' ? -1 : a.localeCompare(b)))
      .map(([device, groups]) => new RemoteDeviceNode(device, groups));
  }

  private buildProjectNodes(source: BundleGroup[], idScope: string = 'all'): RemoteProjectNode[] {
    const map = new Map<string, BundleGroup[]>();
    for (const g of source) {
      const key = g.projectFolder || '(root)';
      if (!map.has(key)) { map.set(key, []); }
      map.get(key)!.push(g);
    }

    const nodes: RemoteProjectNode[] = [];
    for (const [folder, groups] of map) {
      nodes.push(new RemoteProjectNode(folder, groups, idScope));
    }
    return nodes;
  }
}

class LoadingNode extends vscode.TreeItem {
  constructor() {
    super('Fetching bundles...', vscode.TreeItemCollapsibleState.None);
    this.iconPath = new vscode.ThemeIcon('loading~spin');
  }
}

class NotLoadedNode extends vscode.TreeItem {
  constructor() {
    super('Click ↺ to load remote bundles', vscode.TreeItemCollapsibleState.None);
    this.iconPath = new vscode.ThemeIcon('info');
    this.command = {
      command: 'claudeContextSync.refreshRemote',
      title: 'Refresh Remote'
    };
  }
}
