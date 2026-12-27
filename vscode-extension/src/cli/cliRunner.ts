import * as cp from 'child_process';
import * as vscode from 'vscode';
import { CliResult } from '../types';
import { getClaudeDirs, getDefaultRepo, getDeviceName, getLocalBackupsKeep, getServerUrl } from '../config/settings';
import * as nodePath from 'path';

/** Hide secrets (e.g. the server token) before command lines are written to the log. */
export function maskSecrets(args: string[]): string[] {
  const out = [...args];
  if (out[0] === 'token') {
    const i = out.indexOf('--save');
    if (i >= 0 && i + 1 < out.length) { out[i + 1] = '********'; }
  }
  return out;
}

export class CliRunner {
  constructor(
    private cliPath: string,
    private outputChannel: vscode.OutputChannel
  ) {}

  updatePath(newPath: string): void {
    this.cliPath = newPath;
  }

  /** Inject --repo <url> after the subcommand when a defaultRepo is configured and not already present. */
  private injectRepo(args: string[]): string[] {
    // Don't inject --repo when server mode is active
    if (getServerUrl()) { return args; }
    const repo = getDefaultRepo();
    if (!repo || args.includes('--repo')) { return args; }
    // Only inject --repo for commands that accept it
    const REPO_COMMANDS = ['sync-push', 'sync-pull', 'sync-list', 'repo'];
    if (!REPO_COMMANDS.includes(args[0])) { return args; }
    // Insert after the subcommand (first arg)
    return [args[0], '--repo', repo, ...args.slice(1)];
  }

  /** Pass the configured device name to the CLI (used as device metadata on push). */
  private buildEnv(): NodeJS.ProcessEnv {
    const env: NodeJS.ProcessEnv = { ...process.env };
    const device = getDeviceName().trim();
    if (device) { env['CLAUDE_SYNC_DEVICE'] = device; }
    // Configured Claude config dirs: if set, the CLI uses ONLY these
    const dirs = getClaudeDirs().map(d => d.trim()).filter(Boolean);
    if (dirs.length) { env['CLAUDE_SYNC_CLAUDE_DIRS'] = dirs.join(nodePath.delimiter); }
    else { delete env['CLAUDE_SYNC_CLAUDE_DIRS']; }
    // Local copies kept per session (also inherited by the Auto Sync watcher)
    env['CLAUDE_SYNC_KEEP_LOCAL_BACKUPS'] = String(getLocalBackupsKeep());
    return env;
  }

  async run(
    args: string[],
    options?: {
      cwd?: string;
      onLine?: (line: string) => void;
      timeoutMs?: number;
    }
  ): Promise<CliResult> {
    args = this.injectRepo(args);
    return new Promise((resolve) => {
      const timeout = options?.timeoutMs ?? 60_000;
      let timedOut = false;
      let stdout = '';
      let stderr = '';
      let lineBuffer = '';

      this.outputChannel.appendLine(`\n> ${this.cliPath} ${maskSecrets(args).join(' ')}`);

      const child = cp.spawn(this.cliPath, args, {
        cwd: options?.cwd,
        shell: false,
        windowsHide: true,
        env: this.buildEnv()
      });

      const timer = setTimeout(() => {
        timedOut = true;
        child.kill();
      }, timeout);

      const processChunk = (chunk: string, isStderr: boolean) => {
        lineBuffer += chunk;
        const parts = lineBuffer.split('\n');
        lineBuffer = parts.pop() ?? '';
        for (const line of parts) {
          const trimmed = line.trimEnd();
          if (isStderr) {
            this.outputChannel.appendLine(`[stderr] ${trimmed}`);
          } else {
            this.outputChannel.appendLine(trimmed);
            options?.onLine?.(trimmed);
          }
        }
      };

      child.stdout.setEncoding('utf8');
      child.stdout.on('data', (data: string) => {
        stdout += data;
        processChunk(data, false);
      });

      child.stderr.setEncoding('utf8');
      child.stderr.on('data', (data: string) => {
        stderr += data;
        processChunk(data, true);
      });

      child.on('close', (code, signal) => {
        clearTimeout(timer);
        // flush remaining buffer
        if (lineBuffer.trim()) {
          this.outputChannel.appendLine(lineBuffer.trimEnd());
          options?.onLine?.(lineBuffer.trimEnd());
        }
        // stdout takes precedence: if stdout has content, treat as success regardless of stderr
        const effectiveCode = (code ?? 1);
        let reason: string | undefined;
        if (timedOut) {
          reason = `timed out after ${Math.round(timeout / 1000)} s and was stopped`;
        } else if (signal) {
          reason = `was killed by ${signal}` + (signal === 'SIGKILL' ? ' (out of memory?)' : '');
        }
        this.outputChannel.appendLine(reason ? `[${args[0]} ${reason}] [exit: ${effectiveCode}]` : `[exit: ${effectiveCode}]`);
        resolve({
          exitCode: effectiveCode,
          stdout,
          stderr,
          timedOut,
          signal,
          reason
        });
      });

      child.on('error', (err) => {
        clearTimeout(timer);
        this.outputChannel.appendLine(`[error] ${err.message}`);
        resolve({ exitCode: 1, stdout, stderr: err.message, timedOut: false });
      });
    });
  }

  /** Opens an integrated terminal and sends the command — for interactive prompts (e.g. crypto-setup) */
  spawnInTerminal(args: string[], terminalName = 'Claude Sync'): void {
    const terminal = vscode.window.createTerminal(terminalName);
    terminal.show();
    terminal.sendText(`"${this.cliPath}" ${args.map(a => `"${a}"`).join(' ')}`);
  }
}
