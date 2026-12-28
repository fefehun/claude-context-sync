import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as vscode from 'vscode';
import { CliRunner } from '../cli/cliRunner';
import { StatusBarManager } from '../ui/statusBar';
import { RemoteTreeProvider } from '../tree/remoteTreeProvider';
import { RemoteSessionNode, RemoteVersionNode } from '../tree/treeNodes';
import { withCliProgress } from '../ui/progressReporter';
import { BundleGroup, latestVersion } from '../types';
import { configGroups, findLocalSession } from '../config/claudeDirs';
import { getTransferTimeoutMs } from '../config/settings';
import { isForeignArg } from './nodeGuard';
import { findOriginalFolder } from '../cli/originalFolder';

function getWorkspacePath(): string | undefined {
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
}

/**
 * Return the last folder name of a path.
 * "/Users/alice/projetos/my-app" → "my-app"
 * "C:\\Users\\fsf\\Documents\\projetos\\cadeeu" → "cadeeu"
 */
/** "save local first" uploaded a version: the remote list changed too. */
function savedLocalFirst(stdout: string): boolean {
  return /Saved your local state first/.test(stdout);
}

function lastSegment(p: string): string {
  return path.basename(p);
}

/**
 * Check whether the bundle's projectFolder (e.g. "cadeeu") looks like it
 * belongs to the currently open workspace folder (e.g. "C:\\…\\projetos\\cadeeu").
 *
 * We compare the last path segment of the workspace path against the bundle's
 * project folder name (which is already just the folder name in the git repo).
 */
function bundleMatchesWorkspace(bundleProjectFolder: string, workspacePath: string): boolean {
  if (!bundleProjectFolder || !workspacePath) { return true; } // can't tell → assume OK
  const wsFolder = lastSegment(workspacePath).toLowerCase();
  const bundleFolder = bundleProjectFolder.toLowerCase();
  // The bundle folder might be "plataforma-cadeeu" (nested) or just "cadeeu"
  return wsFolder === bundleFolder || bundleFolder.endsWith('-' + wsFolder) || bundleFolder.endsWith('/' + wsFolder);
}

/**
 * Ask the user to choose a project path when the bundle doesn't match the
 * current workspace. Returns the path to use, or undefined to cancel.
 */
async function askProjectPath(
  bundleProjectFolder: string,
  currentWorkspace: string | undefined
): Promise<string | undefined> {
  const items: vscode.QuickPickItem[] = [];

  if (currentWorkspace) {
    items.push({
      label: `$(folder-active) Use current folder`,
      description: currentWorkspace,
      detail: `Import into the currently open workspace (may not match the original project)`
    });
  }

  items.push({
    label: `$(folder-opened) Choose a folder…`,
    description: '',
    detail: `Browse to the correct project folder for "${bundleProjectFolder}"`
  });

  items.push({
    label: `$(warning) Import anyway (current folder)`,
    description: currentWorkspace ?? '(no workspace open)',
    detail: `Force import into the current workspace without validation`
  });

  const picked = await vscode.window.showQuickPick(items, {
    title: `Claude Sync: Project mismatch`,
    placeHolder: `Bundle is from "${bundleProjectFolder}" but current folder is different. Where to import?`
  });

  if (!picked) { return undefined; }

  if (picked.label.includes('Choose a folder')) {
    const uris = await vscode.window.showOpenDialog({
      canSelectFiles: false,
      canSelectFolders: true,
      canSelectMany: false,
      title: `Select project folder for "${bundleProjectFolder}"`
    });
    return uris?.[0]?.fsPath;
  }

  // "Use current folder" or "Import anyway"
  return currentWorkspace;
}

/** Several local folders with the remote project's name: choose one (or another folder). */
async function pickFolder(candidates: string[], name: string, workspace?: string): Promise<string | undefined> {
  const items = candidates.map(c => ({ label: `$(folder) ${lastSegment(c)}`, description: c, value: c,
    detail: c === workspace ? 'open in VS Code' : '' }));
  items.push({ label: '$(folder-opened) Choose a folder…', description: '', value: '', detail: '' });
  const picked = await vscode.window.showQuickPick(items, {
    title: `Claude Sync: Several local folders are named "${name}" — pull into which one?`
  });
  if (!picked) { return undefined; }
  if (picked.value) { return picked.value; }
  const uris = await vscode.window.showOpenDialog({ canSelectFiles: false, canSelectFolders: true, canSelectMany: false,
    title: `Select the project folder for "${name}"` });
  return uris?.[0]?.fsPath;
}

export function registerPullCommand(
  context: vscode.ExtensionContext,
  runner: CliRunner,
  remoteTree: RemoteTreeProvider,
  statusBar: StatusBarManager,
  outputChannel: vscode.OutputChannel
): void {
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeContextSync.pull', async (node?: RemoteSessionNode | RemoteVersionNode) => {
      if (isForeignArg(node, RemoteSessionNode, RemoteVersionNode)) { return; }   // another extension's tree item
      let sessionPrefix: string | undefined;
      let bundleProjectFolder: string | undefined;
      let bundleProjectPath: string | undefined;   // original folder on the pushing machine (0.8.6)
      let exactBundleFile: string | undefined;
      let fullSessionId: string | undefined;
      let sourceDevice: string | undefined;

      if (node instanceof RemoteVersionNode) {
        sessionPrefix = node.sessionPrefix;
        exactBundleFile = node.version.filename;
        // find the group to get projectFolder
        const group = remoteTree.getGroups().find(g => g.sessionPrefix === sessionPrefix);
        bundleProjectFolder = group?.projectFolder;
        bundleProjectPath = group?.projectPath;
        fullSessionId = group?.sessionId;
        sourceDevice = node.version.device || group?.device;
      } else if (node instanceof RemoteSessionNode) {
        sessionPrefix = node.group.sessionPrefix;
        bundleProjectFolder = node.group.projectFolder;
        bundleProjectPath = node.group.projectPath;
        fullSessionId = node.group.sessionId;
        sourceDevice = node.group.device;
        // Always pull the latest version when clicking the session node
        exactBundleFile = latestVersion(node.group.versions)?.filename;
      } else {
        // Command Palette: show QuickPick from remote tree data
        const groups = remoteTree.getGroups();
        if (groups.length > 0) {
          // Flatten all versions into a single list for easy picking
          const items: (vscode.QuickPickItem & { prefix: string; projectFolder: string; projectPath?: string })[] = [];
          for (const g of groups) {
            for (const v of g.versions) {
              items.push({
                label: `$(history) ${g.sessionPrefix}  [${v.letter}]  ${v.timestamp}${v.isLatest ? '  ← latest' : ''}`,
                description: v.device ? `${g.projectFolder} · ${v.device}` : g.projectFolder,
                detail: (g.sessionName || g.firstPrompt)?.slice(0, 80),
                prefix: g.sessionPrefix,
                projectFolder: g.projectFolder,
                projectPath: g.projectPath
              });
            }
          }
          const picked = await vscode.window.showQuickPick(items, {
            title: 'Claude Sync: Pull Session',
            placeHolder: 'Select a session to pull (load remote first if empty)'
          });
          sessionPrefix = picked?.prefix;
          bundleProjectFolder = picked?.projectFolder;
          bundleProjectPath = picked?.projectPath;
        } else {
          // No remote data loaded yet — ask to refresh or type manually
          const action = await vscode.window.showWarningMessage(
            'Claude Sync: Remote bundles not loaded yet.',
            'Refresh Remote',
            'Enter ID manually'
          );
          if (action === 'Refresh Remote') {
            remoteTree.refresh();
            return;
          }
          sessionPrefix = await vscode.window.showInputBox({
            title: 'Claude Sync: Pull Session',
            prompt: 'Enter session ID prefix (first 8 chars)',
            placeHolder: '097f3474'
          });
        }
      }

      if (!sessionPrefix) { return; }

      // Never overwrite a local session by default: if it already exists here,
      // only continue after an explicit, modal "Overwrite" confirmation.
      let overwrite = false;
      let asCopy = false;
      let saveLocalFirst = false;
      const existing = findLocalSession(fullSessionId || sessionPrefix);
      const existingDir = existing ? existing.projectDir : undefined;
      let targetDir: string | undefined;
      if (!existing) {
        // New on this machine: with several SEPARATE config dirs, ask where it goes
        const groups = configGroups();
        if (groups.length > 1) {
          const last = context.globalState.get<string>('pullTargetDir');
          const items = groups.map(g => ({ label: g.label, dir: g.primary,
            description: g.primary === last ? '(last used)' : '' }));
          items.sort((a, b) => (a.dir === last ? -1 : b.dir === last ? 1 : 0));
          const picked = await vscode.window.showQuickPick(items, {
            title: 'Claude Sync: Pull into which Claude config dir?',
            placeHolder: 'The session does not exist on this machine yet'
          });
          if (!picked) { return; }
          targetDir = picked.dir;
          context.globalState.update('pullTargetDir', targetDir);
        }
      }
      if (existingDir) {
        const SAVE = 'Save my local state first, then overwrite';
        const COPY = 'Import as copy';
        const OVERWRITE = 'Overwrite local session';
        const answer = await vscode.window.showWarningMessage(
          `Claude Sync: Session ${sessionPrefix} already exists on this machine (${existingDir}).\n\n` +
          `"${SAVE}" uploads your local state as a tagged (kept) version, then replaces it with the remote one (recommended).\n` +
          `"${COPY}" keeps your local session and adds the remote one under a new ID.\n` +
          `"${OVERWRITE}" replaces the local session (only a local backup is kept).`,
          { modal: true },
          SAVE,
          COPY,
          OVERWRITE
        );
        if (answer === SAVE) {
          saveLocalFirst = true;
        } else if (answer === COPY) {
          asCopy = true;
        } else if (answer === OVERWRITE) {
          overwrite = true;
        } else {
          vscode.window.showInformationMessage(`Claude Sync: Pull cancelled — local session ${sessionPrefix} left unchanged.`);
          return;
        }
      }

      // Target folder (0.8.5/0.8.6): the session's ORIGINAL folder on this machine
      // by default — where it already is, else its original path if that exists
      // here, else the only local project with the remote project's name; the
      // folder open in VS Code only if none is found.
      const workspacePath = getWorkspacePath();
      let targetProjectPath = workspacePath;
      const original = findOriginalFolder(fullSessionId || sessionPrefix, bundleProjectFolder, bundleProjectPath);

      if (original.folder) {
        targetProjectPath = original.folder;
      } else if (original.candidates.length > 1) {
        const chosen = await pickFolder(original.candidates, bundleProjectFolder ?? '', workspacePath);
        if (chosen === undefined) { return; }
        targetProjectPath = chosen;
      } else if (bundleProjectFolder && workspacePath) {
        const matches = bundleMatchesWorkspace(bundleProjectFolder, workspacePath);
        if (!matches) {
          const chosen = await askProjectPath(bundleProjectFolder, workspacePath);
          if (chosen === undefined) { return; } // user cancelled
          targetProjectPath = chosen;
        }
      } else if (!workspacePath) {
        // No workspace open at all — ask the user to pick a folder
        const uris = await vscode.window.showOpenDialog({
          canSelectFiles: false,
          canSelectFolders: true,
          canSelectMany: false,
          title: 'Claude Sync: Select the project folder to import the session into'
        });
        if (!uris?.[0]) {
          vscode.window.showWarningMessage('Claude Sync: No folder selected. Pull cancelled.');
          return;
        }
        targetProjectPath = uris[0].fsPath;
      }

      // Memory (0.10.0): the target folder may already have memory (another
      // session's). It is never overwritten; ask whether to add the session's.
      let memoryMode: 'add' | 'none' = 'add';
      const existingMemory = targetProjectPath ? memoryFilesIn(targetProjectPath) : 0;
      if (existingMemory > 0) {
        const ADD = 'Add its missing memory files', KEEP = 'Keep this folder\'s memory only';
        const a = await vscode.window.showWarningMessage(
          `Claude Sync: "${targetProjectPath}" already has ${existingMemory} memory file(s) (shared by every Claude ` +
          `session started in this folder). Nothing will be overwritten. Also bring the memory of the session's ` +
          `machine (${sourceDevice || 'unknown'})? Files missing here are added; different ones are saved next to ` +
          'yours as <name>.remote.<ext>.', { modal: true }, ADD, KEEP);
        if (a === undefined) { return; }
        memoryMode = a === KEEP ? 'none' : 'add';
      }

      // --no-overwrite also guards inside the CLI (e.g. if the session appeared meanwhile)
      const args = ['sync-pull', sessionPrefix,
        saveLocalFirst ? '--save-local-first' : overwrite ? '--force' : '--no-overwrite'];
      if (asCopy) { args.push('--as-copy', '--copy-label', sourceDevice || 'remote'); }
      if (targetDir) { args.push('--target-dir', targetDir); }
      if (exactBundleFile) {
        args.push('--bundle-file', exactBundleFile);
      }
      if (targetProjectPath) {
        args.push('--project-path', targetProjectPath);
      }
      args.push('--memory', memoryMode);

      statusBar.setState('syncing', 'Pulling...');
      let lastLine = '';

      try {
        const result = await withCliProgress('Claude Sync: Pulling session...', async (progress) => {
          return runner.run(args, {
            timeoutMs: getTransferTimeoutMs(),
            onLine: (line) => {
              lastLine = line;
              if (line.includes('Fetching') || line.includes('Cloning')) {
                progress.report({ message: 'Fetching from git...' });
              } else if (line.includes('Importing')) {
                progress.report({ message: 'Importing session...' });
              } else if (line.includes('[SUCCESS]') || line.includes('[OK]')) {
                progress.report({ message: 'Done!' });
              }
            }
          });
        });

        const success = result.exitCode === 0 ||
          result.stdout.includes('[SUCCESS]') ||
          result.stdout.includes('imported successfully') ||
          result.stdout.includes('Session imported');

        if (success) {
          statusBar.setState('success', 'Session pulled successfully');
          // new/updated local session + this machine's sync state changed (0.8.4)
          vscode.commands.executeCommand('claudeContextSync.refreshLocal');
          if (savedLocalFirst(result.stdout)) { remoteTree.refresh(); }
          const saved = /Saved your local state first: (\S+) \(tag: ([^)]*)\)/.exec(result.stdout);
          const already = /local state is already on the remote as (\S+)/.exec(result.stdout);
          if (saved) {
            vscode.window.showInformationMessage(`Claude Sync: Your previous local state was saved and kept: 📌 ${saved[2]}.`);
          } else if (already) {
            const TAG = 'Tag & keep that version';
            vscode.window.showInformationMessage(
              `Claude Sync: Your previous local state was already on the remote (${already[1]}); nothing extra uploaded.`, TAG
            ).then(async a => {
              if (a !== TAG) { return; }
              const tag = await vscode.window.showInputBox({ title: 'Claude Sync: Tag & keep', placeHolder: 'tag' });
              if (tag?.trim()) {
                await runner.run(['sync-tag', sessionPrefix!, '--bundle-file', already[1], '--tag', tag.trim()]);
                remoteTree.refresh();
              }
            });
          }
          const memNote = /\[!!\] Memory: (.+)/.exec(result.stdout);
          if (memNote) {
            vscode.window.showWarningMessage(`Claude Sync: Memory — ${memNote[1]}`);
          }
          const whereMsg = targetProjectPath
            ? ` into "${targetProjectPath}"`
            : '';
          vscode.window.showInformationMessage(
            `Claude Sync: Session pulled${whereMsg}. Open that project folder in Claude Code to resume it.`
          );
        } else {
          const errMsg = result.stdout.split('\n').filter(l => l.includes('[ERROR]')).pop()
            || result.stderr.split('\n').filter(Boolean).pop()
            || lastLine
            || 'Unknown error';
          statusBar.setState('error', errMsg);
          const action = await vscode.window.showErrorMessage(
            `Claude Sync: Pull failed — ${errMsg}`,
            'Show Output'
          );
          if (action === 'Show Output') { outputChannel.show(); }
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        statusBar.setState('error', msg);
        vscode.window.showErrorMessage(`Claude Sync: Pull error — ${msg}`);
      }
    })
  );
}

/** Memory files of the Claude project folder of a working folder, in every configured Claude dir (0.10.0). */
export function memoryFilesIn(workFolder: string): number {
  const fs = require('fs') as typeof import('fs');
  const path = require('path') as typeof import('path');
  const enc = workFolder.replace(/[^a-zA-Z0-9]/g, '-');
  let n = 0;
  for (const g of configGroups()) {
    try {
      n += fs.readdirSync(path.join(g.projectsDir, enc, 'memory'))
        .filter((f: string) => !f.startsWith('.')).length;
    } catch { /* no memory folder */ }
  }
  return n;
}
