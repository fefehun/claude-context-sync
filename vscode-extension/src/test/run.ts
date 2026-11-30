/**
 * Minimal unit-test runner for logic that doesn't need a real VS Code:
 * installs a tiny 'vscode' stub, then runs every *.test.js next to this file.
 *
 *   npm test        (compiles, then: node out/test/run.js)
 */
/* eslint-disable @typescript-eslint/no-explicit-any */
import * as fs from 'fs';
import * as path from 'path';
// eslint-disable-next-line @typescript-eslint/no-var-requires
const Module = require('module');

const settings: Record<string, unknown> = {};
class TreeItem { label: any; collapsibleState: any; constructor(l: any, c?: any) { this.label = l; this.collapsibleState = c; } }
class MarkdownString { value: string; constructor(v = '') { this.value = v; } appendMarkdown(t: string) { this.value += t; return this; } }
class EventEmitter { event = () => undefined; fire() { /* no-op */ } }
const vscodeStub = {
  TreeItem, MarkdownString, EventEmitter,
  ThemeIcon: class { constructor(public id: string) { } },
  TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
  workspace: { getConfiguration: () => ({ get: (k: string, d: unknown) => (k in settings ? settings[k] : d) }) },
  window: { showWarningMessage() { /* no-op */ }, showErrorMessage() { /* no-op */ } }
};
const origResolve = Module._resolveFilename;
Module._resolveFilename = function (request: string, ...rest: unknown[]) {
  return request === 'vscode' ? 'vscode' : origResolve.call(this, request, ...rest);
};
require.cache['vscode'] = { id: 'vscode', filename: 'vscode', loaded: true, exports: vscodeStub } as any;
(global as any).__testSettings = settings;

type Test = { name: string; fn: () => void | Promise<void> };
const tests: Test[] = [];
(global as any).test = (name: string, fn: Test['fn']) => tests.push({ name, fn });

(async () => {
  for (const f of fs.readdirSync(__dirname).filter(f => f.endsWith('.test.js'))) {
    require(path.join(__dirname, f));
  }
  let failed = 0;
  for (const t of tests) {
    try { await t.fn(); console.log(`PASS ${t.name}`); }
    catch (e) { failed++; console.log(`FAIL ${t.name}\n  ${e instanceof Error ? e.message : e}`); }
  }
  console.log(`\n${tests.length - failed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
