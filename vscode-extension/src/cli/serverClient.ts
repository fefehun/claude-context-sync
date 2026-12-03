/**
 * serverClient.ts
 *
 * Lists bundles directly from the Claude Sync central server
 * (GET {serverUrl}/api/sessions, Bearer token) for the Remote panel in server mode.
 * Pulling still goes through the CLI (`sync-pull <prefix> --bundle-file <file>`).
 *
 * Works with older servers too: device / session_name are simply missing there.
 */

import { BundleGroup, BundleVersion, markLatest } from '../types';

export interface ServerBundle {
  project: string;
  filename: string;
  size: number;
  modified: string;        // ISO timestamp
  session_prefix: string;
  session_id?: string;
  session_name?: string;
  device?: string;
  username?: string;
  tag?: string;
  tagged_at?: string;
  parent?: string;
  diverged?: boolean;
  backup?: boolean;
  project_path?: string;   // original working folder (0.8.6 servers)
}

const REQUEST_TIMEOUT_MS = 15_000;

export async function fetchServerBundles(serverUrl: string, token: string): Promise<ServerBundle[]> {
  if (!token) {
    throw new Error('No server token configured (claudeContextSync.serverToken).');
  }
  const url = `${serverUrl.replace(/\/+$/, '')}/api/sessions`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const resp = await fetch(url, {
      headers: { Authorization: `Bearer ${token}` },
      signal: controller.signal
    });
    if (resp.status === 401) {
      throw new Error('Server rejected the token (401). Check claudeContextSync.serverToken.');
    }
    if (!resp.ok) {
      throw new Error(`Server returned HTTP ${resp.status}`);
    }
    const body = await resp.json() as { bundles?: ServerBundle[] };
    return Array.isArray(body.bundles) ? body.bundles : [];
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') {
      throw new Error(`Server did not respond within ${REQUEST_TIMEOUT_MS / 1000}s (${url})`);
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

/** "2026-03-08T18:43:20.123" → "08/03/2026 18:43" (same style as git-mode bundles). */
function formatModified(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso || '');
  return m ? `${m[3]}/${m[2]}/${m[1]} ${m[4]}:${m[5]}` : (iso || '(no date)');
}

/** Group server bundles by session (prefix + project), newest version first. */
export function groupServerBundles(bundles: ServerBundle[]): BundleGroup[] {
  const map = new Map<string, ServerBundle[]>();
  for (const b of bundles) {
    const key = `${b.project}\u0000${b.session_prefix}`;
    if (!map.has(key)) { map.set(key, []); }
    map.get(key)!.push(b);
  }

  const entries: { group: BundleGroup; modified: string }[] = [];
  for (const items of map.values()) {
    items.sort((a, b) => (b.modified || '').localeCompare(a.modified || ''));
    const versions: BundleVersion[] = items.map((b, i) => ({
      letter: String.fromCharCode(97 + i),
      timestamp: formatModified(b.modified),
      filename: b.filename,
      isLatest: i === 0,
      device: b.device || '',
      tag: b.tag || '',
      taggedAt: b.tagged_at || '',
      parent: b.parent || '',
      diverged: !!b.diverged,
      backup: !!b.backup,
      size: b.size || 0
    }));
    markLatest(versions);
    const tagged = items.filter(b => b.tag);
    // Newest version that carries a name wins
    const name = items.find(b => b.session_name)?.session_name ?? '';
    entries.push({
      modified: items[0].modified || '',
      group: {
        index: 0,
        sessionPrefix: items[0].session_prefix,
        projectFolder: items[0].project,
        firstPrompt: name,
        sessionName: name,
        device: items[0].device || '',
        username: items[0].username,
        sessionId: items[0].session_id || undefined,
        totalSize: items.reduce((n, b) => n + (b.size || 0), 0),
        taggedCount: tagged.length,
        taggedSize: tagged.reduce((n, b) => n + (b.size || 0), 0),
        diverged: items.some(b => !!b.diverged),
        latestIso: items[0].modified || '',
        projectPath: items.find(b => b.project_path)?.project_path || undefined,
        versions
      }
    });
  }

  entries.sort((a, b) => b.modified.localeCompare(a.modified));
  return entries.map((e, i) => ({ ...e.group, index: i + 1 }));
}
