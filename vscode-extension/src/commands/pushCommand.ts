import * as vscode from 'vscode';
import * as fs from 'fs';
import * as path from 'path';
import * as os from 'os';
import { CliRunner } from '../cli/cliRunner';
import { StatusBarManager } from '../ui/statusBar';
import { SessionTreeProvider } from '../tree/sessionTreeProvider';
import { ProjectNode, SessionNode } from '../tree/treeNodes';
import { withCliProgress } from '../ui/progressReporter';
import { getServerUrl, getDefaultRepo, getTransferTimeoutMs, isEncryptionEnabled, isIncludeSubagents } from '../config/settings';
import { configGroups } from '../config/claudeDirs';
import { SessionIndexEntry } from '../types';
import { statusSummary } from '../tree/syncStatus';
import { isForeignArg } from './nodeGuard';
import { findOriginalFolder } from '../cli/originalFolder';

function getWorkspacePath(): string | undefined {
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
}

/** Encode workspace path the same way Claude Code does for project dirs.
 *  e.g. "C:\Users\Daniel\Documents\projetos\my-app" → "c--users-daniel-documents-projetos-my-app"
 */
function encodeProjectPath(p: string): string {
  return p.toLowerCase().replace(/[\\/:]/g, '-').replace(/-+/g, '-').replace(/^-|-$/g, '');
}

interface SessionCandidate {
  sessionId: string;
  firstPrompt: string;
  modified: string;
}

async function detectCurrentSessions(workspacePath: string): Promise<SessionCandidate[]> {
  const encoded = encodeProjectPath(workspacePath);

  // Find the project dir in any configured Claude config dir
  let projectDir: string | undefined;
  for (const g of configGroups()) {
    try {
      projectDir = fs.readdirSync(g.projectsDir)
        .map(e => path.join(g.projectsDir, e))
        .find(e => path.basename(e).toLowerCase() === encoded);
    } catch { /* missing dir */ }
    if (projectDir) { break; }
  }

  if (!projectDir) { return []; }

  // Read sessions-index.json
  const indexPath = path.join(projectDir, 'sessions-index.json');
  try {
    const raw = fs.readFileSync(indexPath, 'utf8');
    const index = JSON.parse(raw) as { sessions?: SessionIndexEntry[] };
    const sessions = index.sessions ?? [];
    return sessions
      .sort((a, b) => (b.modified ?? '').localeCompare(a.modified ?? ''))
      .map(s => ({
        sessionId: s.sessionId,
        firstPrompt: s.firstPrompt ?? '',
        modified: s.modified ?? ''
      }));
  } catch {
    return [];
  }
}

/**
 * Push many sessions at once: all projects, or a single Claude project folder.
 * Uses `sync-push --all-projects` (skips sessions unchanged since their last push).
 */
async function pushMany(
  runner: CliRunner,
  localTree: SessionTreeProvider,
  statusBar: StatusBarManager,
  outputChannel: vscode.OutputChannel,
  projectDir?: string,
  projectLabel?: string
): Promise<void> {
  const target = getServerUrl() || getDefaultRepo() || 'the configured git repository';
  const scope = projectDir ? `project "${projectLabel ?? projectDir}"` : 'ALL projects';
  // Counts beforehand (0.8.4), e.g. "3 never pushed, 1 changed, 4 up to date"
  const inScope = localTree.getSessions().filter(s => !projectDir || s.projectDir === projectDir);
  const counts = inScope.length ? ` Status: ${statusSummary(localTree.statusesOf(inScope))}.` : '';
  const choice = await vscode.window.showInformationMessage(
    `Claude Sync: Push the sessions of ${scope} to ${target}?${counts} Sessions unchanged since their last push are skipped.`,
    { modal: true },
    'Push changed sessions',
    'Push everything again'
  );
  if (!choice) { return; }

  const args = ['sync-push', '--all-projects', '--compress'];
  if (projectDir) { args.push('--project-dir', projectDir); }
  if (choice === 'Push everything again') { args.push('--force-all'); }
  if (isEncryptionEnabled()) { args.push('--encrypt'); }
  if (isIncludeSubagents()) { args.push('--with-subagents'); }

  statusBar.setState('syncing', 'Pushing sessions...');
  let summary = '';
  let total = 0;
  try {
    const result = await withCliProgress(`Claude Sync: Pushing sessions of ${scope}...`, async (progress) => {
      return runner.run(args, {
        timeoutMs: 6 * 60 * 60_000,
        onLine: (line) => {
          const head = /^Pushing (\d+) session/.exec(line);
          if (head) { total = parseInt(head[1], 10); }
          const step = /^\[(\d+)\/(\d+)\]\s+(\S+)/.exec(line);
          if (step) {
            progress.report({
              message: `${step[1]}/${step[2]} — ${step[3]}`,
              increment: total ? 100 / total : undefined
            });
          }
          if (line.startsWith('[SUMMARY]')) { summary = line.replace('[SUMMARY]', '').trim(); }
        }
      });
    });

    // the push changes the remote list and this machine's sync state (Local status)
    vscode.commands.executeCommand('claudeContextSync.refreshRemote');
    localTree.refresh();
    if (result.exitCode === 0) {
      statusBar.setState('success', 'Sessions pushed');
      vscode.window.showInformationMessage(`Claude Sync: Push finished — ${summary || 'done'}.`);
    } else {
      const errMsg = summary || result.stderr.split('\n').filter(Boolean).pop() || 'Unknown error';
      statusBar.setState('error', errMsg);
      const action = await vscode.window.showWarningMessage(
        `Claude Sync: Push finished with errors — ${errMsg}`, 'Show Output');
      if (action === 'Show Output') { outputChannel.show(); }
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    statusBar.setState('error', msg);
    vscode.window.showErrorMessage(`Claude Sync: Push error — ${msg}`);
  }
}

export function registerPushCommand(
  context: vscode.ExtensionContext,
  runner: CliRunner,
  localTree: SessionTreeProvider,
  statusBar: StatusBarManager,
  outputChannel: vscode.OutputChannel
): void {
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeContextSync.push', async (node?: SessionNode) => {
      if (isForeignArg(node, SessionNode)) { return; }   // another extension's tree item
      let sessionId: string | undefined;

      if (node instanceof SessionNode) {
        sessionId = node.sessionId;
      } else {
        const workspacePath = getWorkspacePath();
        if (workspacePath) {
          const candidates = await detectCurrentSessions(workspacePath);
          if (candidates.length > 0) {
            const items = candidates.map(c => ({
              label: c.sessionId.slice(0, 8),
              description: c.modified.slice(0, 10),
              detail: c.firstPrompt?.slice(0, 80),
              sessionId: c.sessionId
            }));
            const picked = await vscode.window.showQuickPick(items, {
              title: 'Claude Sync: Select session to push',
              placeHolder: 'Choose a session'
            });
            sessionId = picked?.sessionId;
          }
        }

        if (!sessionId) {
          sessionId = await vscode.window.showInputBox({
            title: 'Claude Sync: Push Session',
            prompt: 'Enter session UUID (or prefix)',
            placeHolder: '097f3474-8974-4405-98c0-b70d4bf920d5'
          });
        }
      }

      if (!sessionId) { return; }

      await pushOne(sessionId);
    }),
    vscode.commands.registerCommand('claudeContextSync.pushWithTag', async (node?: SessionNode) => {
      if (!(node instanceof SessionNode)) { return; }
      const tag = await vscode.window.showInputBox({
        title: `Claude Sync: Push ${node.sessionId.slice(0, 8)} with a tag`,
        prompt: 'The pushed version is tagged and kept forever (never deleted automatically)',
        placeHolder: 'e.g. working login, before refactor',
        validateInput: t => (t.trim() ? undefined : 'Enter a tag')
      });
      if (!tag) { return; }
      await pushOne(node.sessionId, tag.trim());
    }),
    vscode.commands.registerCommand('claudeContextSync.pushAll', () =>
      pushMany(runner, localTree, statusBar, outputChannel)),
    vscode.commands.registerCommand('claudeContextSync.pushProject', (node?: ProjectNode) => {
      // a foreign argument must NOT fall through to "push all sessions"
      if (isForeignArg(node, ProjectNode)) { return; }
      if (!(node instanceof ProjectNode)) {
        return pushMany(runner, localTree, statusBar, outputChannel);
      }
      return pushMany(runner, localTree, statusBar, outputChannel, node.projectDir, node.label?.toString());
    })
  );

  /** Push one session; warns (modal) if another device pushed a newer version meanwhile. */
  async function pushOne(sessionId: string, tag?: string, allowDiverged = false): Promise<void> {
      const args = ['sync-push', '--session', sessionId, '--compress',
        allowDiverged ? '--allow-diverged' : '--check-divergence'];
      if (tag) { args.push('--tag', tag); }
      if (isEncryptionEnabled()) { args.push('--encrypt'); }
      if (isIncludeSubagents()) { args.push('--with-subagents'); }

      statusBar.setState('syncing', 'Pushing...');
      let lastLine = '';

      try {
        const result = await withCliProgress('Claude Sync: Pushing session...', async (progress) => {
          return runner.run(args, {
            cwd: getWorkspacePath(),
            timeoutMs: getTransferTimeoutMs(),  // big sessions (hundreds of MB) take a while
            onLine: (line) => {
              lastLine = line;
              if (line.includes('Exporting')) {
                progress.report({ message: 'Exporting session...' });
              } else if (line.includes('Pushing') || line.includes('push')) {
                progress.report({ message: 'Pushing to git...' });
              } else if (line.includes('[SUCCESS]') || line.includes('[OK]')) {
                progress.report({ message: 'Done!' });
              }
            }
          });
        });

        if (result.exitCode === 4) {
          // Diverged: another device pushed a newer version since this machine last synced
          statusBar.setState('idle', 'Push not done (diverged)');
          const latest = (result.stderr.match(/latest: (\S+) \[([^\]]*)\]/) || []);
          const who = latest[2] && latest[2] !== '?' ? latest[2] : 'another device';
          const PUSH = 'Push anyway';
          const COPY = 'Pull theirs as copy first';
          const answer = await vscode.window.showWarningMessage(
            `Claude Sync: Since you last synced this session, ${who} pushed a newer version. ` +
            'Pushing now creates two parallel versions (⑂) — neither contains the other one\'s work.',
            { modal: true }, PUSH, COPY);
          if (answer === PUSH) { return pushOne(sessionId, tag, true); }
          if (answer === COPY && latest[1]) {
            // the copy goes next to the local session (its original folder)
            const folder = findOriginalFolder(sessionId).folder ?? vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
            const pullArgs = ['sync-pull', sessionId.slice(0, 8), '--bundle-file', latest[1], '--as-copy',
              '--copy-label', who];
            if (folder) { pullArgs.push('--project-path', folder); }
            const r = await runner.run(pullArgs, { timeoutMs: getTransferTimeoutMs() });
            if (r.exitCode === 0) {
              vscode.window.showInformationMessage(`Claude Sync: ${who}'s version was imported as a new session next to yours.`);
            } else {
              vscode.window.showErrorMessage(`Claude Sync: Pull as copy failed — ${(r.stderr || r.stdout).trim().split('\n').pop()}`);
            }
            localTree.refresh();
          }
          return;
        }
        if (result.exitCode === 0) {
          statusBar.setState('success', 'Session pushed successfully');
          vscode.window.showInformationMessage(
            `Claude Sync: Session pushed${tag ? ` and tagged 📌 ${tag}` : ''}${allowDiverged ? ' (parallel version ⑂)' : ''}.`);
          vscode.commands.executeCommand('claudeContextSync.refreshRemote');
          localTree.refresh();
        } else {
          const errMsg = lastLine || result.stderr.split('\n').filter(Boolean).pop() || 'Unknown error';
          statusBar.setState('error', errMsg);
          const action = await vscode.window.showErrorMessage(
            `Claude Sync: Push failed — ${errMsg}`,
            'Show Output'
          );
          if (action === 'Show Output') { outputChannel.show(); }
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        statusBar.setState('error', msg);
        vscode.window.showErrorMessage(`Claude Sync: Push error — ${msg}`);
      }
  }
}
