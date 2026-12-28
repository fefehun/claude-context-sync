/* eslint-disable @typescript-eslint/no-explicit-any */
import * as assert from 'assert';
import { maskSecrets } from '../cli/cliRunner';
import { parseListOutput } from '../cli/outputParser';
import { groupServerBundles } from '../cli/serverClient';
import { RemoteTreeProvider } from '../tree/remoteTreeProvider';
import { SessionNode, RemoteSessionNode } from '../tree/treeNodes';
import { SessionTreeProvider } from '../tree/sessionTreeProvider';

declare const test: (name: string, fn: () => void | Promise<void>) => void;
const settings = (global as any).__testSettings as Record<string, unknown>;

const LIST = `Found 1 session(s):

Session ID: d1fd07d3-9dc0-49e9-980e-a0866f94b662
  Name: claude-context-sync
  First prompt: Ismerd meg a mappa tartalmát!
  Messages: 5
  Created: 2026-11-30T17:26:11
  Modified: 2026-11-30T17:26:11.02
  Project: -home-code-workspaces-claude-context-sync
  Project name: claude-context-sync
`;

test('token is masked in logged command lines', () => {
  assert.deepStrictEqual(maskSecrets(['token', '--save', 'SECRET']), ['token', '--save', '********']);
  assert.deepStrictEqual(maskSecrets(['server-url', 'x']), ['server-url', 'x']);
});

test('list parser reads Name and Project name', () => {
  const [e] = parseListOutput(LIST);
  assert.strictEqual(e.sessionName, 'claude-context-sync');
  assert.strictEqual(e.projectName, 'claude-context-sync');
  assert.strictEqual(e.messageCount, 5);
});

test('local hover: labeled fields, no device', () => {
  const node = new SessionNode(parseListOutput(LIST)[0]);
  const md = (node.tooltip as any).value as string;
  assert.ok(md.includes('**Session name:** claude\\-context\\-sync'));
  assert.ok(md.includes('**Session ID:**') && md.includes('**Modified:** 30/11/2026 17:26'));
  assert.ok(!md.includes('Device'));
  assert.ok(String(node.label).includes('claude-context-sync'));
});

const BUNDLES = [
  { project: 'alpha', filename: 'a_1', size: 10, modified: '2026-01-03T00:00:00', session_prefix: 'aaaaaaaa', session_id: 'aaaaaaaa-1', session_name: 'Zeta login', device: 'lap' },
  { project: 'beta', filename: 'b_1', size: 500, modified: '2026-01-01T00:00:00', session_prefix: 'bbbbbbbb', session_name: 'Alpha deploy', device: 'desk' },
  { project: 'alpha', filename: 'c_1', size: 50, modified: '2026-01-02T00:00:00', session_prefix: 'cccccccc', session_name: 'Middle', device: 'lap' },
  { project: 'alpha', filename: 'c_0', size: 40, modified: '2026-01-01T12:00:00', session_prefix: 'cccccccc' }
];

test('server bundles group per session, newest version first', () => {
  const g = groupServerBundles(BUNDLES);
  assert.strictEqual(g.length, 3);
  const c = g.find(x => x.sessionPrefix === 'cccccccc')!;
  assert.strictEqual(c.versions.length, 2);
  assert.strictEqual(c.versions[0].filename, 'c_1');
  assert.strictEqual(c.totalSize, 90);
  assert.strictEqual(g.find(x => x.sessionPrefix === 'aaaaaaaa')!.sessionId, 'aaaaaaaa-1');
});

test('remote hover and label: device + session name', () => {
  const g = groupServerBundles(BUNDLES).find(x => x.sessionPrefix === 'aaaaaaaa')!;
  const node = new RemoteSessionNode(g);
  assert.strictEqual(node.label, 'lap · Zeta login');
  const md = (node.tooltip as any).value as string;
  assert.ok(md.includes('**Session name:** Zeta login') && md.includes('**Device:** lap'));
});

test('remote filter, sort and device grouping', () => {
  settings['serverUrl'] = 'http://x';
  const p = new RemoteTreeProvider({} as any);
  (p as any).groups = groupServerBundles(BUNDLES);
  (p as any).loaded = true;
  const names = () => {
    const out: string[] = [];
    for (const pr of p.getChildren() as any[]) { for (const s of p.getChildren(pr) as any[]) { out.push(s.group.sessionName); } }
    return out;
  };
  assert.deepStrictEqual(names(), ['Zeta login', 'Middle', 'Alpha deploy']);
  p.setSort('name');
  assert.deepStrictEqual(names(), ['Alpha deploy', 'Middle', 'Zeta login']);
  p.setFilter('LAP');
  assert.deepStrictEqual(names().sort(), ['Middle', 'Zeta login']);
  p.setFilter('');
  p.setGroupBy('device');
  const devices = (p.getChildren() as any[]).map(d => d.device);
  assert.deepStrictEqual(devices, ['desk', 'lap']);
  settings['serverUrl'] = '';
});

test('local refresh keeps the list and coalesces', async () => {
  let calls = 0;
  const runner = { run: async () => { calls++; await new Promise(r => setTimeout(r, 20)); return { exitCode: 0, stdout: LIST, stderr: '', timedOut: false }; } };
  const p = new SessionTreeProvider(runner as any);
  p.refresh();
  assert.strictEqual((p.getChildren() as any[])[0].label, 'Loading...');
  await new Promise(r => setTimeout(r, 60));
  p.refresh(); p.refresh();
  assert.notStrictEqual((p.getChildren() as any[])[0].label, 'Loading...');
  assert.strictEqual(calls, 2);
});

const TAGGED = [
  { project: 'p', filename: 'dddddddd_20260101-000001.bundle.gz', size: 2 * 1048576, modified: '2026-01-02T00:00:00',
    session_prefix: 'dddddddd', device: 'devB', session_name: 'Handoff', tag: '', parent: 'dddddddd_20260101-000000.bundle.gz', diverged: true },
  { project: 'p', filename: 'dddddddd_20260101-000000.bundle.gz', size: 1048576, modified: '2026-01-01T00:00:00',
    session_prefix: 'dddddddd', device: 'devA', tag: 'start of B' }
];

test('tagged / diverged versions: labels, context, hover', () => {
  const g = groupServerBundles(TAGGED)[0];
  assert.strictEqual(g.taggedCount, 1);
  assert.strictEqual(g.taggedSize, 1048576);
  const session = new RemoteSessionNode(g);
  assert.ok(String(session.description).includes('1 tagged') && String(session.description).includes('⑂'));
  assert.ok((session.tooltip as any).value.includes('**Tagged versions:** 1 \\(1\\.0 MB\\)'));
  const { RemoteVersionNode } = require('../tree/treeNodes');
  const latest = new RemoteVersionNode(g.versions[0], 'dddddddd');
  const tagged = new RemoteVersionNode(g.versions[1], 'dddddddd');
  assert.ok(String(latest.label).includes('⑂') && latest.contextValue === 'remoteVersion');
  assert.ok(/\*\*Based on:\*\* dddddddd\\_20260101\\-000000/.test((latest.tooltip as any).value));
  assert.ok(String(tagged.label).startsWith('📌 [b]') && String(tagged.label).includes('— start of B'));
  assert.strictEqual(tagged.contextValue, 'remoteVersionTagged');
  assert.ok((tagged.tooltip as any).value.includes('**Tag:** start of B \\(kept\\)'));
});

test('filter matches tags', () => {
  settings['serverUrl'] = 'http://x';
  const p = new RemoteTreeProvider({} as any);
  (p as any).groups = groupServerBundles([...TAGGED, ...BUNDLES]);
  (p as any).loaded = true;
  p.setFilter('start of');
  const sessions: string[] = [];
  for (const pr of p.getChildren() as any[]) { for (const s of p.getChildren(pr) as any[]) { sessions.push(s.group.sessionPrefix); } }
  assert.deepStrictEqual(sessions, ['dddddddd']);
  settings['serverUrl'] = '';
});

test('backup versions never count as latest', () => {
  const g = groupServerBundles([
    { project: 'p', filename: 'ffffffff_3', size: 1, modified: '2026-01-03T00:00:00', session_prefix: 'ffffffff', tag: 'A before overwrite', backup: true },
    { project: 'p', filename: 'ffffffff_2', size: 1, modified: '2026-01-02T00:00:00', session_prefix: 'ffffffff' }
  ])[0];
  assert.strictEqual(g.versions.find(v => v.isLatest)!.filename, 'ffffffff_2');
  const { RemoteVersionNode } = require('../tree/treeNodes');
  assert.ok(String(new RemoteVersionNode(g.versions[0], 'ffffffff').label).includes('(saved before overwrite)'));
  assert.ok(!String(new RemoteVersionNode(g.versions[0], 'ffffffff').label).includes('latest'));
});

test('list parser reads Config and Local panel groups per config dir', async () => {
  const two = `Session ID: aaaaaaaa-1
  Name: A
  Messages: 1
  Project: -p
  Config: /config/.claude
Session ID: bbbbbbbb-2
  Name: B
  Messages: 1
  Project: -q
  Config: /other/.claude
`;
  const e = parseListOutput(two);
  assert.strictEqual(e[0].configGroup, '/config/.claude');
  const runner = { run: async () => ({ exitCode: 0, stdout: two, stderr: '', timedOut: false }) };
  const p = new SessionTreeProvider(runner as any);
  p.refresh();
  await new Promise(r => setTimeout(r, 20));
  const top = p.getChildren() as any[];
  assert.deepStrictEqual(top.map(n => n.group), ['/config/.claude', '/other/.claude']);
  assert.strictEqual((p.getChildren(top[0]) as any[])[0].constructor.name, 'ProjectNode');
});

test('timeout shows a reason row instead of an empty panel', async () => {
  const runner = { run: async () => ({ exitCode: 1, stdout: '', stderr: '', timedOut: true, reason: 'timed out after 300 s and was stopped' }) };
  const vs = require('vscode');
  vs.window.showWarningMessage = () => ({ then() { /* no-op */ } });
  vs.commands = { executeCommand() { /* no-op */ } };
  const p = new SessionTreeProvider(runner as any);
  p.refresh();
  await new Promise(r => setTimeout(r, 20));
  const label = String((p.getChildren() as any[])[0].label);
  assert.ok(label.includes('timed out after 300 s') && label.includes('listTimeoutSeconds'));
});

test('automatic refresh is skipped while recent; manual refresh always runs', async () => {
  let calls = 0;
  const runner = { run: async () => { calls++; return { exitCode: 0, stdout: LIST, stderr: '', timedOut: false }; } };
  const p = new SessionTreeProvider(runner as any);
  p.refresh();
  await new Promise(r => setTimeout(r, 20));
  p.refreshIfStale(5 * 60_000);          // just finished -> skipped
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(calls, 1);
  p.refresh();                            // ↺ -> runs
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(calls, 2);
  p.refreshIfStale(0);                    // stale -> runs
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(calls, 3);
});

// ── 0.8.4: sync status + predefined filters ──────────────────────────────
import { computeStatus, remoteLookup, matchesLocalPreset, matchesRemotePreset, statusSummary, encodeProjectDir } from '../tree/syncStatus';

const SID = 'eeeeeeee-0000-0000-0000-000000000001';
const remote = (versions: any[]) => groupServerBundles(versions.map(v => ({ project: 'p', session_prefix: 'eeeeeeee', session_id: SID, size: 5 * 1048576, ...v })));
const entry = (sync: string) => parseListOutput(`Session ID: ${SID}\n  Messages: 1\n  Modified: 2026-12-02T10:00:00\n  Project: -home-u-app\n  Size: 209715200\n  Sync: ${sync}\n`)[0];

test('list parser reads Size and Sync', () => {
  const e = entry('changed | eeeeeeee_2.bundle.gz | 2026-12-01T10:00:00');
  assert.strictEqual(e.sizeBytes, 209715200);
  assert.strictEqual(e.syncState, 'changed');
  assert.strictEqual(e.syncedFile, 'eeeeeeee_2.bundle.gz');
});

test('sync status: never / up to date / changed / newer on remote / diverged / unknown', () => {
  const two = remote([{ filename: 'eeeeeeee_3', modified: '2026-12-02T00:00:00', device: 'lap' },
                      { filename: 'eeeeeeee_2', modified: '2026-12-01T00:00:00', device: 'me' }]);
  const look = remoteLookup(two);
  const st = (sync: string, l: any = look) => computeStatus(entry(sync), l, 'me').status;
  assert.strictEqual(st('never |  | ', remoteLookup([])), 'never');
  assert.strictEqual(st('unchanged | eeeeeeee_3 | x'), 'uptodate');
  assert.strictEqual(st('changed | eeeeeeee_3 | x'), 'changed');
  assert.strictEqual(st('unchanged | eeeeeeee_2 | x'), 'remoteNewer');
  assert.strictEqual(st('changed | eeeeeeee_2 | x'), 'diverged');
  assert.strictEqual(st('never |  | '), 'diverged');          // no record here, latest from another device
  assert.strictEqual(computeStatus(entry('never |  | '), remoteLookup(remote([{ filename: 'eeeeeeee_1', modified: '2026-12-01T00:00:00', device: 'me' }])), 'me').status, 'changed');
  assert.strictEqual(computeStatus(entry('changed | eeeeeeee_3 | x'), undefined, 'me').status, 'unknown');
  // a "saved before overwrite" version is never the latest
  const withBackup = remoteLookup(remote([{ filename: 'eeeeeeee_9', modified: '2026-12-03T00:00:00', backup: true },
                                          { filename: 'eeeeeeee_3', modified: '2026-12-02T00:00:00' }]));
  assert.strictEqual(st('unchanged | eeeeeeee_3 | x', withBackup), 'uptodate');
});

test('local session row shows the status; up to date only the icon', () => {
  const look = remoteLookup(remote([{ filename: 'eeeeeeee_3', modified: '2026-12-02T00:00:00' }]));
  const changed = new SessionNode(entry('changed | eeeeeeee_3 | x'), false, computeStatus(entry('changed | eeeeeeee_3 | x'), look, 'me'));
  assert.ok(String(changed.description).startsWith('🟠 changed · '));
  assert.ok((changed.tooltip as any).value.includes('**Sync status:** 🟠 changed'));
  assert.ok((changed.tooltip as any).value.includes('**Size:** 200\\.0 MB'));
  const ok = new SessionNode(entry('unchanged | eeeeeeee_3 | x'), false, computeStatus(entry('unchanged | eeeeeeee_3 | x'), look, 'me'));
  assert.ok(String(ok.description).startsWith('🟢 ') && !String(ok.description).includes('up to date'));
});

test('local presets', () => {
  const e = entry('changed | eeeeeeee_3 | x');
  const ctx = (s: any) => ({ status: () => s, largeBytes: 100 * 1048576, now: Date.parse('2026-12-02T20:00:00'), workspacePath: '/home/u/app' });
  assert.ok(matchesLocalPreset(e, 'toPush', ctx('never')) && matchesLocalPreset(e, 'toPush', ctx('changed')));
  assert.ok(!matchesLocalPreset(e, 'toPush', ctx('uptodate')));
  assert.ok(matchesLocalPreset(e, 'remoteNewer', ctx('diverged')));
  assert.ok(matchesLocalPreset(e, 'activeToday', ctx('x')) && matchesLocalPreset(e, 'large', ctx('x')));
  assert.ok(matchesLocalPreset(e, 'currentProject', ctx('x')));
  assert.strictEqual(encodeProjectDir('/home/u/my.app'), '-home-u-my-app');
});

test('remote presets', () => {
  const g = groupServerBundles(TAGGED)[0];
  const ctx = (local: any) => ({ localStatus: () => local, localKnown: true, thisDevice: 'devB', largeBytes: 1048576 });
  assert.ok(matchesRemotePreset(g, 'notHere', ctx(undefined)) && !matchesRemotePreset(g, 'notHere', ctx('uptodate')));
  assert.ok(matchesRemotePreset(g, 'newerThanLocal', ctx('remoteNewer')));
  assert.ok(matchesRemotePreset(g, 'tagged', ctx('x')) && matchesRemotePreset(g, 'diverged', ctx('x')));
  assert.ok(matchesRemotePreset(g, 'thisDevice', ctx('x')) && !matchesRemotePreset(g, 'otherDevices', ctx('x')));
  assert.ok(matchesRemotePreset(g, 'large', ctx('x')) && !matchesRemotePreset(g, 'backup', ctx('x')));
  assert.strictEqual(statusSummary(['never', 'changed', 'never', 'uptodate']), '2 never pushed, 1 changed, 1 up to date');
});

test('local panel: filter + counts on project rows', async () => {
  const two = `Session ID: ${SID}\n  Messages: 1\n  Project: -p\n  Sync: changed | eeeeeeee_3 | x\nSession ID: ffffffff-0000-0000-0000-000000000002\n  Messages: 1\n  Project: -p\n  Sync: never |  | \n`;
  const p = new SessionTreeProvider({ run: async () => ({ exitCode: 0, stdout: two, stderr: '', timedOut: false }) } as any);
  p.setRemoteSource(() => remote([{ filename: 'eeeeeeee_3', modified: '2026-12-02T00:00:00' }]));
  p.refresh();
  await new Promise(r => setTimeout(r, 20));
  const proj = (p.getChildren() as any[])[0];
  assert.strictEqual(proj.description, '2 sessions · 2 to push');
  p.setPreset('never');
  const only = p.getChildren((p.getChildren() as any[])[0]) as any[];
  assert.deepStrictEqual(only.map(n => n.sessionId), ['ffffffff-0000-0000-0000-000000000002']);
  p.setPreset('uptodate');
  assert.ok(String((p.getChildren() as any[])[0].label).includes('No sessions match'));
});

// ── 0.8.5: pull defaults to the session's original folder ────────────────
import { findOriginalFolder, cwdOfSessionFile } from '../cli/originalFolder';

test('original folder: existing session, then unique project name, else candidates', () => {
  const fs = require('fs'); const os = require('os'); const path = require('path');
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ccs-orig-'));
  const cfg = path.join(root, '.claude');
  const work = (n: string) => { const d = path.join(root, 'ws', n); fs.mkdirSync(d, { recursive: true }); return d; };
  const proj = (folder: string, sid: string, cwd: string) => {
    const d = path.join(cfg, 'projects', folder.replace(/[^a-zA-Z0-9]/g, '-'));
    fs.mkdirSync(d, { recursive: true });
    fs.writeFileSync(path.join(d, `${sid}.jsonl`), JSON.stringify({ type: 'user', cwd, message: { content: 'x' } }) + '\n');
  };
  settings['claudeDirs'] = [cfg];
  const alpha = work('alpha'); const beta1 = work('beta'); const beta2 = path.join(root, 'other', 'beta');
  fs.mkdirSync(beta2, { recursive: true });
  proj(alpha, 'aaaaaaaa-0000-0000-0000-000000000001', alpha);
  proj(beta1, 'bbbbbbbb-0000-0000-0000-000000000001', beta1);
  proj(beta2, 'bbbbbbbb-0000-0000-0000-000000000002', beta2);
  // 1. the session exists here -> its folder (whatever the remote name says)
  assert.deepStrictEqual(findOriginalFolder('aaaaaaaa-0000-0000-0000-000000000001', 'zzz').folder, alpha);
  assert.strictEqual(findOriginalFolder('aaaaaaaa', 'zzz').source, 'existing');
  // 2. new session, one local project named "alpha" -> that folder
  const byName = findOriginalFolder('cccccccc-0000-0000-0000-000000000001', 'alpha');
  assert.strictEqual(byName.folder, alpha); assert.strictEqual(byName.source, 'name');
  // 3. two local folders named "beta" -> no default, both offered
  const two = findOriginalFolder('cccccccc-0000-0000-0000-000000000001', 'beta');
  assert.strictEqual(two.folder, undefined); assert.deepStrictEqual(two.candidates, [beta1, beta2].sort());
  // nothing matches
  assert.deepStrictEqual(findOriginalFolder('cccccccc', 'nope'), { candidates: [] });
  // pre-0.8.3 pulled sessions had backslash cwds on Linux
  const f = path.join(root, 'bs.jsonl'); fs.writeFileSync(f, '{"cwd":"\\\\home\\\\u\\\\x"}\n');
  assert.strictEqual(cwdOfSessionFile(f), path.sep === '/' ? '/home/u/x' : '\\home\\u\\x');
  delete settings['claudeDirs'];
});

// ── 0.8.6: the original path stored with the bundle ─────────────────────────
import { resolveOriginalPath } from '../cli/originalFolder';

test('original path: used when it exists here (no Claude project needed), after an existing session', () => {
  const fs = require('fs'); const os = require('os'); const path = require('path');
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ccs-orig2-'));
  const cfg = path.join(root, '.claude'); fs.mkdirSync(path.join(cfg, 'projects'), { recursive: true });
  settings['claudeDirs'] = [cfg];
  const ws = path.join(root, 'react-ws'); fs.mkdirSync(ws);
  // no local Claude project at all -> the original path decides
  const r = findOriginalFolder('dddddddd-0000-0000-0000-000000000001', 'react-ws', ws);
  assert.strictEqual(r.folder, ws); assert.strictEqual(r.source, 'original');
  // original path missing here -> falls back to the name search (none) -> nothing
  assert.deepStrictEqual(findOriginalFolder('dddddddd', 'react-ws', path.join(root, 'gone')), { candidates: [] });
  // an existing local session still wins
  const other = path.join(root, 'elsewhere'); fs.mkdirSync(other);
  const pd = path.join(cfg, 'projects', other.replace(/[^a-zA-Z0-9]/g, '-')); fs.mkdirSync(pd);
  fs.writeFileSync(path.join(pd, 'dddddddd-0000-0000-0000-000000000001.jsonl'), JSON.stringify({ cwd: other }) + '\n');
  assert.strictEqual(findOriginalFolder('dddddddd-0000-0000-0000-000000000001', 'react-ws', ws).folder, other);
  delete settings['claudeDirs'];
});

test('original path: ${HOME} / ~ resolved, Windows paths and unknown templates skipped on Linux', () => {
  if (require('path').sep !== '/') { return; }
  assert.strictEqual(resolveOriginalPath('${HOME}/proj', '/home/me'), '/home/me/proj');
  assert.strictEqual(resolveOriginalPath('~/proj', '/home/me'), '/home/me/proj');
  assert.strictEqual(resolveOriginalPath('/srv/x/', '/home/me'), '/srv/x/');
  assert.strictEqual(resolveOriginalPath('${PROJECTS}/proj', '/home/me'), '');
  assert.strictEqual(resolveOriginalPath('C:\\Users\\me\\proj', '/home/me'), '');
  assert.strictEqual(resolveOriginalPath('relative/x', '/home/me'), '');
  assert.strictEqual(resolveOriginalPath('', '/home/me'), '');
});

test('remote groups carry the original path (server + git sidecar) and the hover shows it', () => {
  const g = groupServerBundles([
    { project: 'p', filename: 'e_2', size: 1, modified: '2026-01-02T00:00:00', session_prefix: 'eeeeeeee' },
    { project: 'p', filename: 'e_1', size: 1, modified: '2026-01-01T00:00:00', session_prefix: 'eeeeeeee', project_path: '/w/p' }
  ]);
  assert.strictEqual(g[0].projectPath, '/w/p');
  const node = new RemoteSessionNode(g[0]);
  assert.ok(String((node.tooltip as any).value ?? node.tooltip).includes('/w/p'));
  assert.strictEqual(groupServerBundles([BUNDLES[0]])[0].projectPath, undefined);
});

// ── 0.8.7: our tree buttons never act on other extensions' tree items ────────
import { isForeignArg } from '../commands/nodeGuard';
import { ProjectNode } from '../tree/treeNodes';

test('every item menu entry is scoped to our own view (no buttons in other extensions\' trees)', () => {
  const pkg = JSON.parse(require('fs').readFileSync(require('path').join(__dirname, '..', '..', 'package.json'), 'utf8'));
  const local = new Set(['session', 'project', 'backup', 'backupActive']);
  for (const item of pkg.contributes.menus['view/item/context']) {
    const m = /^view == (claudeSyncLocal|claudeSyncRemote) && \((.+)\)$/.exec(item.when);
    assert.ok(m, `unscoped: ${item.command} when "${item.when}"`);
    const values = [...m![2].matchAll(/viewItem (?:==|=~) \/?\^?([A-Za-z]+)/g)].map(x => x[1]);
    assert.ok(values.length > 0);
    for (const v of values) {
      assert.strictEqual(m![1], local.has(v) ? 'claudeSyncLocal' : 'claudeSyncRemote', `${item.command}: ${v}`);
    }
  }
  for (const item of pkg.contributes.menus['view/title']) {
    assert.ok(/view == claudeSync(Local|Remote)/.test(item.when), `unscoped title: ${item.command}`);
  }
});

test('a foreign tree item is not treated like "no argument"', () => {
  const ours = new ProjectNode('-home-u-app', [], '');
  const foreign = { contextValue: 'project', label: 'TS Recall project' };   // another extension's node
  assert.strictEqual(isForeignArg(undefined, ProjectNode), false);            // Command Palette
  assert.strictEqual(isForeignArg(ours, ProjectNode), false);
  assert.strictEqual(isForeignArg(foreign, ProjectNode), true);
  assert.strictEqual(isForeignArg('x', ProjectNode, SessionNode), true);
});

// ── 0.8.8: safe Auto Sync defaults, all configurable ────────────────────────
import { getWatchArgs, getLocalBackupsKeep } from '../config/settings';
import { CliRunner } from '../cli/cliRunner';

test('Auto Sync: once a day and only sessions synced before by default; settings change it', () => {
  for (const k of ['autoSyncMinIntervalMinutes', 'autoSyncOnlySynced', 'autoSyncIdleMinutes', 'includeSubagents']) {
    delete settings[k];
  }
  assert.deepStrictEqual(getWatchArgs(), ['--idle-minutes', '5', '--min-interval-minutes', '1440', '--only-synced']);
  settings['autoSyncOnlySynced'] = false;
  settings['autoSyncMinIntervalMinutes'] = 120;
  assert.deepStrictEqual(getWatchArgs(), ['--idle-minutes', '5', '--min-interval-minutes', '120']);
  delete settings['autoSyncOnlySynced']; delete settings['autoSyncMinIntervalMinutes'];
  const pkg = JSON.parse(require('fs').readFileSync(require('path').join(__dirname, '..', '..', 'package.json'), 'utf8'));
  const props = pkg.contributes.configuration.properties;
  assert.strictEqual(props['claudeContextSync.autoSyncMinIntervalMinutes'].default, 1440);
  assert.strictEqual(props['claudeContextSync.autoSyncOnlySynced'].default, true);
  assert.strictEqual(props['claudeContextSync.localBackupsKeep'].default, 2);
});

test('local copies kept per session go to the CLI (and the watcher) as an environment variable', () => {
  delete settings['localBackupsKeep'];
  assert.strictEqual(getLocalBackupsKeep(), 2);
  settings['localBackupsKeep'] = 0;
  assert.strictEqual(getLocalBackupsKeep(), 0);
  settings['localBackupsKeep'] = -3;
  assert.strictEqual(getLocalBackupsKeep(), 2);
  settings['localBackupsKeep'] = 5;
  const env = (new CliRunner('/nonexistent', { appendLine() {} } as any) as any).buildEnv();
  assert.strictEqual(env['CLAUDE_SYNC_KEEP_LOCAL_BACKUPS'], '5');
  delete settings['localBackupsKeep'];
});

// ── 0.9.0: memory folders ────────────────────────────────────────────────────
import { parseMemoryCheck, memorySummary } from '../commands/memoryCommands';

test('memory check output is parsed and summarised', () => {
  const rows = parseMemoryCheck([
    'Memory: proj | ok | ok 2 | up 0 | down 0 | conflict 0 | /c/.claude/projects/-home-u-proj',
    'Memory: react-ws | differs | ok 700 | up 147 | down 2 | conflict 1 | /c/x',
    'Memory: gone | server only (no local folder) | ok 0 | up 0 | down 4 | conflict 0 | -',
    '',
    '3 project(s), 2 not in sync'
  ].join('\n'));
  assert.strictEqual(rows.length, 3);
  assert.deepStrictEqual(rows[1], { project: 'react-ws', status: 'differs', ok: 700, up: 147, down: 2, conflict: 1, dirs: '/c/x', devices: [] });
  const s = memorySummary(rows);
  assert.strictEqual(s.notInSync, 2);
  assert.strictEqual(s.up, 147); assert.strictEqual(s.down, 2); assert.strictEqual(s.conflict, 1);  // server-only not counted
  assert.ok(s.text.startsWith('2 of 3 project memories of this machine not in sync'));
  const withDev = parseMemoryCheck('Memory: demo | ok | ok 3 | up 0 | down 0 | conflict 0 | /c/d | other devices: win, linux');
  assert.deepStrictEqual(withDev[0].devices, ['win', 'linux']);
  assert.strictEqual(withDev[0].dirs, '/c/d');
  assert.strictEqual(memorySummary([rows[0]]).text, 'all 1 project memories are in sync');
});

test('Auto Sync uploads memory by default; the setting turns it off', () => {
  delete settings['autoSyncMemory'];
  assert.ok(!getWatchArgs().includes('--no-sync-memory'));
  settings['autoSyncMemory'] = false;
  assert.ok(getWatchArgs().includes('--no-sync-memory'));
  delete settings['autoSyncMemory'];
  const pkg = JSON.parse(require('fs').readFileSync(require('path').join(__dirname, '..', '..', 'package.json'), 'utf8'));
  assert.strictEqual(pkg.contributes.configuration.properties['claudeContextSync.autoSyncMemory'].default, true);
  const cmds = pkg.contributes.commands.map((c: any) => c.command);
  assert.ok(cmds.includes('claudeContextSync.memoryCheck') && cmds.includes('claudeContextSync.memorySync'));
});

test('pull: memory already in the target folder is detected (asks instead of overwriting)', () => {
  const fs = require('fs'); const os = require('os'); const path = require('path');
  const { memoryFilesIn } = require('../commands/pullCommand');
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ccs-mem-'));
  const cfg = path.join(root, '.claude');
  settings['claudeDirs'] = [cfg];
  assert.strictEqual(memoryFilesIn('/home/u/demo'), 0);
  const m = path.join(cfg, 'projects', '-home-u-demo', 'memory');
  fs.mkdirSync(m, { recursive: true });
  fs.writeFileSync(path.join(m, 'MEMORY.md'), 'x'); fs.writeFileSync(path.join(m, '.hidden'), 'x');
  assert.strictEqual(memoryFilesIn('/home/u/demo'), 1);
  delete settings['claudeDirs'];
});
