/**
 * syncStatus.ts — sync status of local sessions and predefined panel filters (0.8.4).
 *
 * The CLI `list` reports, per local session and WITHOUT network access, whether
 * this machine ever pushed/pulled it ("never") and whether the session file
 * changed since ("unchanged" / "changed"), plus the version it was synced with.
 * Comparing that version with the latest version in the Remote list tells
 * whether another device pushed something newer.
 */
import { BundleGroup, BundleVersion, SessionEntry, latestVersion } from '../types';

export type SyncStatus = 'never' | 'changed' | 'uptodate' | 'remoteNewer' | 'diverged' | 'unknown';

export interface StatusInfo {
  status: SyncStatus;
  latest?: BundleVersion;      // latest remote version of the session (if any)
  detail: string;              // one line for the hover
}

export const STATUS_ICON: Record<SyncStatus, string> = {
  never: '⚪', changed: '🟠', uptodate: '🟢', remoteNewer: '🔵', diverged: '⑂', unknown: '❔'
};

export const STATUS_TEXT: Record<SyncStatus, string> = {
  never: 'never pushed',
  changed: 'changed',
  uptodate: 'up to date',
  remoteNewer: 'newer on remote',
  diverged: 'diverged',
  unknown: 'unknown'
};

/** What the Remote list knows about one session (or undefined if the remote is not available). */
export type RemoteLookup = ((sessionId: string) => BundleGroup | undefined) | undefined;

/** Index the remote groups by full session ID and by 8-char prefix. */
export function remoteLookup(groups: BundleGroup[]): (sessionId: string) => BundleGroup | undefined {
  const byId = new Map<string, BundleGroup>();
  const byPrefix = new Map<string, BundleGroup>();
  for (const g of groups) {
    if (g.sessionId) { byId.set(g.sessionId, g); }
    if (!byPrefix.has(g.sessionPrefix)) { byPrefix.set(g.sessionPrefix, g); }
  }
  return (sid: string) => {
    const hit = byId.get(sid);
    if (hit) { return hit; }
    const p = byPrefix.get(sid.slice(0, 8));
    return p && (!p.sessionId || p.sessionId === sid) ? p : undefined;
  };
}

/**
 * Status of a local session. Mirrors the push logic: a push from a machine
 * without a sync record counts as diverged if the remote's latest version
 * came from another device.
 */
export function computeStatus(entry: SessionEntry, lookup: RemoteLookup, thisDevice: string): StatusInfo {
  const synced = entry.syncedFile ? ` Last synced here: ${entry.syncedAt || '?'} (${entry.syncedFile}).` : '';
  if (!lookup) {
    const local = entry.syncState === 'changed' ? 'changed since the last sync' :
      entry.syncState === 'unchanged' ? 'unchanged since the last sync' : 'never synced from this machine';
    return { status: 'unknown', detail: `Remote not available — locally ${local}.${synced}` };
  }
  const group = lookup(entry.sessionId);
  const latest = group ? latestVersion(group.versions) : undefined;
  if (!latest) {
    return { status: 'never', detail: 'No backup on the remote yet.' };
  }
  const from = latest.device ? ` from ${latest.device}` : '';
  const latestText = `latest remote version ${latest.timestamp}${from}`;
  if (!entry.syncState || entry.syncState === 'never') {
    if ((latest.device || '') === thisDevice) {
      return { status: 'changed', latest, detail: `This machine has no sync record; ${latestText}.` };
    }
    return { status: 'diverged', latest,
      detail: `This machine has no sync record and the ${latestText} — pushing creates a parallel version.` };
  }
  const localChanged = entry.syncState === 'changed';
  const remoteNewer = latest.filename !== entry.syncedFile;
  if (localChanged && remoteNewer) {
    return { status: 'diverged', latest, detail: `Changed here AND a newer version was pushed meanwhile (${latestText}).${synced}` };
  }
  if (remoteNewer) {
    return { status: 'remoteNewer', latest, detail: `Not changed here, but there is a newer version (${latestText}).${synced}` };
  }
  if (localChanged) {
    return { status: 'changed', latest, detail: `Changed since the last sync — should be pushed.${synced}` };
  }
  return { status: 'uptodate', latest, detail: `Same as the ${latestText}.${synced}` };
}

// ─────────────────────────────────────────────
// Predefined filters
// ─────────────────────────────────────────────

export type LocalPreset = 'all' | 'toPush' | 'never' | 'changed' | 'uptodate' | 'remoteNewer' | 'activeToday' | 'large' | 'currentProject';
export type RemotePreset = 'all' | 'notHere' | 'newerThanLocal' | 'tagged' | 'diverged' | 'thisDevice' | 'otherDevices' | 'backup' | 'large';

export const LOCAL_PRESETS: { value: LocalPreset; label: string; detail: string }[] = [
  { value: 'all', label: 'All sessions', detail: 'No filter' },
  { value: 'toPush', label: '⚪🟠 To push', detail: 'Never pushed or changed since the last push' },
  { value: 'never', label: '⚪ Never pushed', detail: 'No backup on the remote yet' },
  { value: 'changed', label: '🟠 Changed since last push', detail: 'Has a backup, but changed since' },
  { value: 'uptodate', label: '🟢 Up to date', detail: 'Same as the latest remote version' },
  { value: 'remoteNewer', label: '🔵 Newer on remote', detail: 'Another device pushed a newer version (also ⑂ diverged)' },
  { value: 'activeToday', label: 'Active today', detail: 'Modified in the last 24 hours' },
  { value: 'large', label: 'Large', detail: 'Session file bigger than the largeSessionMB setting' },
  { value: 'currentProject', label: 'Current project', detail: 'Sessions of the folder open in VS Code' }
];

export const REMOTE_PRESETS: { value: RemotePreset; label: string; detail: string }[] = [
  { value: 'all', label: 'All sessions', detail: 'No filter' },
  { value: 'notHere', label: 'Not on this machine', detail: 'Can be pulled' },
  { value: 'newerThanLocal', label: '🔵 Newer than local', detail: 'The remote has a newer version than this machine (also ⑂ diverged)' },
  { value: 'tagged', label: '📌 Tagged (kept)', detail: 'Has a tagged version' },
  { value: 'diverged', label: '⑂ Diverged', detail: 'Has parallel versions' },
  { value: 'thisDevice', label: 'From this device', detail: 'Latest version pushed from this machine' },
  { value: 'otherDevices', label: 'From other devices', detail: 'Latest version pushed from another machine' },
  { value: 'backup', label: 'Saved before overwrite', detail: 'Has a "saved before overwrite" version' },
  { value: 'large', label: 'Large', detail: 'Latest version (gzipped) bigger than the largeSessionMB setting' }
];

/** Claude Code's project folder name for a path ("/home/u/app" -> "-home-u-app"). */
export function encodeProjectDir(p: string): string {
  return p.replace(/[^a-zA-Z0-9]/g, '-');
}

export interface LocalFilterContext {
  status: (e: SessionEntry) => SyncStatus;
  largeBytes: number;
  now: number;
  workspacePath?: string;
}

export function matchesLocalPreset(e: SessionEntry, preset: LocalPreset, ctx: LocalFilterContext): boolean {
  switch (preset) {
    case 'all': return true;
    case 'toPush': { const s = ctx.status(e); return s === 'never' || s === 'changed'; }
    case 'never': return ctx.status(e) === 'never';
    case 'changed': return ctx.status(e) === 'changed';
    case 'uptodate': return ctx.status(e) === 'uptodate';
    case 'remoteNewer': { const s = ctx.status(e); return s === 'remoteNewer' || s === 'diverged'; }
    case 'activeToday': {
      const t = Date.parse(e.modified);
      return !isNaN(t) && ctx.now - t <= 24 * 3600_000;
    }
    case 'large': return (e.sizeBytes ?? 0) > ctx.largeBytes;
    case 'currentProject': {
      if (!ctx.workspacePath) { return false; }
      const enc = encodeProjectDir(ctx.workspacePath).toLowerCase();
      return (e.projectDir || '').toLowerCase() === enc;
    }
  }
}

export interface RemoteFilterContext {
  localStatus: (sessionId: string) => SyncStatus | undefined;  // undefined = not on this machine
  localKnown: boolean;      // the local list has been loaded
  thisDevice: string;
  largeBytes: number;
}

export function matchesRemotePreset(g: BundleGroup, preset: RemotePreset, ctx: RemoteFilterContext): boolean {
  const sid = g.sessionId || g.sessionPrefix;
  switch (preset) {
    case 'all': return true;
    case 'notHere': return ctx.localKnown && ctx.localStatus(sid) === undefined;
    case 'newerThanLocal': { const s = ctx.localStatus(sid); return s === 'remoteNewer' || s === 'diverged'; }
    case 'tagged': return (g.taggedCount ?? 0) > 0 || g.versions.some(v => v.tag);
    case 'diverged': return !!g.diverged || g.versions.some(v => v.diverged);
    case 'thisDevice': return (g.device || '') === ctx.thisDevice;
    case 'otherDevices': return (g.device || '') !== ctx.thisDevice;
    case 'backup': return g.versions.some(v => v.backup);
    case 'large': return (latestVersion(g.versions)?.size ?? 0) > ctx.largeBytes;
  }
}

/** "3 never pushed, 1 changed, 4 up to date" (only non-zero counts). */
export function statusSummary(statuses: SyncStatus[]): string {
  const order: SyncStatus[] = ['never', 'changed', 'diverged', 'remoteNewer', 'uptodate', 'unknown'];
  const counts = new Map<SyncStatus, number>();
  for (const s of statuses) { counts.set(s, (counts.get(s) ?? 0) + 1); }
  return order.filter(s => counts.get(s)).map(s => `${counts.get(s)} ${STATUS_TEXT[s]}`).join(', ');
}
