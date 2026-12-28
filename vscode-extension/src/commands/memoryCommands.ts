import * as vscode from 'vscode';
import { CliRunner } from '../cli/cliRunner';
import { getTransferTimeoutMs } from '../config/settings';

/**
 * Memory folders (0.9.0): check every project's Claude memory against the
 * server / Git copy, and sync both ways without ever overwriting a change
 * (conflicts keep both versions). Uses the CLI `memory-check` / `memory-sync`.
 */
export interface MemoryRow {
  project: string;
  status: string;
  ok: number;
  up: number;
  down: number;
  conflict: number;
  dirs: string;
  devices: string[];   // other machines that saved memory for this project (0.10.0)
}

/** "Memory: proj | differs | ok 1 | up 2 | down 0 | conflict 0 | /dir" lines of `memory-check`. */
export function parseMemoryCheck(stdout: string): MemoryRow[] {
  const rows: MemoryRow[] = [];
  const re = /^Memory: (.+?) \| (.+?) \| ok (\d+) \| up (\d+) \| down (\d+) \| conflict (\d+) \| (.*?)(?: \| other devices: (.*))?$/;
  for (const line of stdout.split('\n')) {
    const m = re.exec(line.trim());
    if (m) {
      const devs = (m[8] ?? '-').trim();
      rows.push({ project: m[1], status: m[2], ok: +m[3], up: +m[4], down: +m[5], conflict: +m[6], dirs: m[7],
                  devices: devs === '-' || !devs ? [] : devs.split(',').map(d => d.trim()) });
    }
  }
  return rows;
}

export function memorySummary(rows: MemoryRow[]): { notInSync: number; up: number; down: number; conflict: number; text: string } {
  // only THIS machine's memory is synced; other machines' memory is never pulled in by a sync
  const bad = rows.filter(r => r.status !== 'ok' && r.status !== 'other devices only');
  const syncable = rows.filter(r => !r.status.startsWith('server only') && r.status !== 'ambiguous' &&
                                    r.status !== 'other devices only');
  const up = syncable.reduce((n, r) => n + r.up, 0);
  const down = syncable.reduce((n, r) => n + r.down, 0);
  const conflict = syncable.reduce((n, r) => n + r.conflict, 0);
  const text = bad.length === 0
    ? `all ${rows.length} project memories are in sync`
    : `${bad.length} of ${rows.length} project memories of this machine not in sync: ${up} file(s) to upload, ${down} to download` +
      (conflict ? `, ${conflict} in conflict (both versions will be kept)` : '');
  return { notInSync: bad.length, up, down, conflict, text };
}

export function registerMemoryCommands(context: vscode.ExtensionContext, runner: CliRunner,
                                       outputChannel: vscode.OutputChannel): void {
  async function check(): Promise<MemoryRow[] | undefined> {
    const r = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: 'Claude Sync: Checking memory folders...' },
      () => runner.run(['memory-check'], { timeoutMs: getTransferTimeoutMs() }));
    outputChannel.appendLine(r.stdout);
    if (r.exitCode !== 0) {
      vscode.window.showErrorMessage(`Claude Sync: Memory check failed — ${(r.stderr || r.stdout).trim().split('\n').pop()}`);
      return undefined;
    }
    return parseMemoryCheck(r.stdout);
  }

  async function sync(rows: MemoryRow[]): Promise<void> {
    const s = memorySummary(rows);
    const answer = await vscode.window.showWarningMessage(
      `Claude Sync: Sync this machine's memory folders? ${s.text}. Each machine keeps its own copy on the server; ` +
      'other machines\' memory is never mixed in. Nothing is deleted or overwritten.', { modal: true }, 'Sync memory');
    if (answer !== 'Sync memory') { return; }
    const r = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: 'Claude Sync: Syncing memory folders...' },
      () => runner.run(['memory-sync'], { timeoutMs: getTransferTimeoutMs() }));
    outputChannel.appendLine(r.stdout + r.stderr);
    const last = r.stdout.split('\n').filter(l => l.startsWith('[OK]') || l.startsWith('[!!]')).join(' ');
    if (r.exitCode !== 0) {
      vscode.window.showErrorMessage(`Claude Sync: Memory sync failed — ${(r.stderr || r.stdout).trim().split('\n').pop()}`);
    } else if (r.stdout.includes('[!!]')) {
      vscode.window.showWarningMessage(`Claude Sync: ${last} — details in the output.`, 'Show output')
        .then(a => { if (a) { outputChannel.show(); } });
    } else {
      vscode.window.showInformationMessage(`Claude Sync: ${last || 'memory folders in sync'}`);
    }
  }

  context.subscriptions.push(
    vscode.commands.registerCommand('claudeContextSync.memoryCheck', async () => {
      const rows = await check();
      if (!rows) { return; }
      const s = memorySummary(rows);
      if (s.notInSync === 0) {
        vscode.window.showInformationMessage(`Claude Sync: ${s.text}.`);
        return;
      }
      const a = await vscode.window.showWarningMessage(`Claude Sync: ${s.text}.`, 'Sync now', 'Show details');
      if (a === 'Sync now') { await sync(rows); }
      if (a === 'Show details') { outputChannel.show(); }
    }),
    vscode.commands.registerCommand('claudeContextSync.memorySync', async () => {
      const rows = await check();
      if (!rows) { return; }
      if (memorySummary(rows).notInSync === 0) {
        vscode.window.showInformationMessage('Claude Sync: all project memories are in sync.');
        return;
      }
      await sync(rows);
    })
  );
}
