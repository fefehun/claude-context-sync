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
