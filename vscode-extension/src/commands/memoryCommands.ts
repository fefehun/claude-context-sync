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
  // the sync only UPLOADS this machine's memory (0.10.1); "server has more" is information (Pull Memory)
  const syncable = rows.filter(r => r.status !== 'ambiguous');
  const bad = syncable.filter(r => r.up > 0 || r.conflict > 0);
  const up = syncable.reduce((n, r) => n + r.up, 0);
  const down = syncable.reduce((n, r) => n + r.down, 0);
  const conflict = syncable.reduce((n, r) => n + r.conflict, 0);
  const text = bad.length === 0
    ? `all ${rows.length} project memories of this machine are saved`
    : `${bad.length} of ${rows.length} project memories of this machine need an upload: ${up} file(s)` +
      (conflict ? `, ${conflict} changed on the server too (both versions will be kept there)` : '');
  return { notInSync: bad.length, up, down, conflict, text };
}

function allArg(): string[] {
  return vscode.workspace.getConfiguration('claudeContextSync').get<boolean>('memoryOnlySynced', true) ? [] : ['--all-projects'];
}

export function registerMemoryCommands(context: vscode.ExtensionContext, runner: CliRunner,
                                       outputChannel: vscode.OutputChannel): void {
  async function run(args: string[], title: string) {
    const r = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title },
      () => runner.run(args, { timeoutMs: getTransferTimeoutMs() }));
    outputChannel.appendLine(r.stdout + r.stderr);
    if (r.exitCode !== 0) {
      vscode.window.showErrorMessage(`Claude Sync: ${title.replace('...', '')} failed — ${(r.stderr || r.stdout).trim().split('\n').pop()}`);
      return undefined;
    }
    return r;
  }

  async function check(): Promise<MemoryRow[] | undefined> {
    const r = await run(['memory-check', ...allArg()], 'Claude Sync: Checking memory folders...');
    return r ? parseMemoryCheck(r.stdout) : undefined;
  }

  async function upload(rows: MemoryRow[]): Promise<void> {
    const s = memorySummary(rows);
    const answer = await vscode.window.showWarningMessage(
      `Claude Sync: Upload this machine's memory? ${s.text}. It only uploads (nothing here changes) into this ` +
      'machine\'s own copy on the server; other machines\' memory is never touched.', { modal: true }, 'Upload memory');
    if (answer !== 'Upload memory') { return; }
    const r = await run(['memory-sync', ...allArg()], 'Claude Sync: Uploading memory folders...');
    if (!r) { return; }
    const lines = r.stdout.split('\n').filter(l => /^\[(OK|!!|--)\]/.test(l)).join(' ');
    (r.stdout.includes('[!!]') ? vscode.window.showWarningMessage : vscode.window.showInformationMessage)(
      `Claude Sync: ${lines || 'memory saved'}`);
  }

  context.subscriptions.push(
    vscode.commands.registerCommand('claudeContextSync.memoryCheck', async () => {
      const rows = await check();
      if (!rows) { return; }
      const s = memorySummary(rows);
      const more = rows.filter(r => r.down > 0).length;
      const info = more ? ` ${more} project(s) have files on the server that are missing here (Pull Memory…).` : '';
      if (s.notInSync === 0) {
        vscode.window.showInformationMessage(`Claude Sync: ${s.text}.${info}`);
        return;
      }
      const a = await vscode.window.showWarningMessage(`Claude Sync: ${s.text}.${info}`, 'Upload now', 'Show details');
      if (a === 'Upload now') { await upload(rows); }
      if (a === 'Show details') { outputChannel.show(); }
    }),
    vscode.commands.registerCommand('claudeContextSync.memorySync', async () => {
      const rows = await check();
      if (!rows) { return; }
      if (memorySummary(rows).notInSync === 0) {
        vscode.window.showInformationMessage('Claude Sync: all project memories of this machine are saved.');
        return;
      }
      await upload(rows);
    }),
    vscode.commands.registerCommand('claudeContextSync.memoryPull', async () => {
      const dry = await run(['memory-sync', '--down', '--dry-run', ...allArg()], 'Claude Sync: Looking for memory to pull...');
      if (!dry) { return; }
      const files = dry.stdout.split('\n').filter(l => l.includes('WOULD DOWN')).map(l => l.replace(/^\s*WOULD DOWN\s+/, ''));
      if (files.length === 0) {
        vscode.window.showInformationMessage('Claude Sync: nothing to pull — no file of this machine\'s saved memory is missing here.');
        return;
      }
      outputChannel.appendLine('Pull Memory would download:\n  ' + files.join('\n  '));
      const shown = files.slice(0, 8).join(', ') + (files.length > 8 ? `, … (+${files.length - 8}, see output)` : '');
      const a = await vscode.window.showWarningMessage(
        `Claude Sync: Pull ${files.length} memory file(s) that are missing here from this machine's saved copy? ` +
        `Existing files are never overwritten. ${shown}`, { modal: true }, 'Pull memory', 'Show list');
      if (a === 'Show list') { outputChannel.show(); return; }
      if (a !== 'Pull memory') { return; }
      const r = await run(['memory-sync', '--down', ...allArg()], 'Claude Sync: Pulling memory...');
      if (r) {
        vscode.window.showInformationMessage(`Claude Sync: ${r.stdout.split('\n').find(l => l.startsWith('[OK]')) || 'done'}`);
      }
    })
  );
}
