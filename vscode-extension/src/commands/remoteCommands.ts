import * as vscode from 'vscode';
import { CliRunner } from '../cli/cliRunner';
import { RemoteTreeProvider, RemoteSort } from '../tree/remoteTreeProvider';
import { RemoteSessionNode, RemoteVersionNode } from '../tree/treeNodes';
import { getServerUrl } from '../config/settings';

/**
 * Remote Bundles panel commands: delete a session / a version, filter, sort.
 * Deleting only affects the server / git repo, never local sessions.
 */
export function registerRemoteCommands(
  context: vscode.ExtensionContext,
  runner: CliRunner,
  remoteTree: RemoteTreeProvider,
  outputChannel: vscode.OutputChannel
): void {
  const where = () => getServerUrl() || 'the git repository';

  const runDelete = async (args: string[], what: string) => {
    const result = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: `Claude Sync: Deleting ${what}...` },
      () => runner.run(args, { timeoutMs: 5 * 60_000 })
    );
    if (result.exitCode === 0) {
      vscode.window.showInformationMessage(`Claude Sync: Deleted ${what} from ${where()}.`);
    } else {
      const err = (result.stderr || result.stdout).split('\n').filter(Boolean).pop() || 'Unknown error';
      const action = await vscode.window.showErrorMessage(`Claude Sync: Delete failed — ${err}`, 'Show Output');
      if (action === 'Show Output') { outputChannel.show(); }
    }
    remoteTree.refresh();
  };

  context.subscriptions.push(
    vscode.commands.registerCommand('claudeContextSync.deleteRemoteSession', async (node?: RemoteSessionNode) => {
      if (!(node instanceof RemoteSessionNode)) { return; }
      const g = node.group;
      const name = g.sessionName || g.firstPrompt || g.sessionPrefix;
      const n = g.versions.length;
      const answer = await vscode.window.showWarningMessage(
        `Delete ALL ${n} version${n !== 1 ? 's' : ''} of "${name}" (${g.sessionPrefix}) from ${where()}? ` +
        'Local sessions on your machines are not affected.',
        { modal: true }, 'Delete'
      );
      if (answer !== 'Delete') { return; }
      await runDelete(['sync-delete', g.sessionId || g.sessionPrefix, '--yes'], `"${name}"`);
    }),

    vscode.commands.registerCommand('claudeContextSync.deleteRemoteVersion', async (node?: RemoteVersionNode) => {
      if (!(node instanceof RemoteVersionNode)) { return; }
      const answer = await vscode.window.showWarningMessage(
        `Delete version ${node.version.timestamp} (${node.version.filename}) from ${where()}?`,
        { modal: true }, 'Delete version'
      );
      if (answer !== 'Delete version') { return; }
      await runDelete(['sync-delete', node.sessionPrefix, '--bundle-file', node.version.filename, '--yes'],
        `version ${node.version.timestamp}`);
    }),

    vscode.commands.registerCommand('claudeContextSync.filterRemote', async () => {
      const text = await vscode.window.showInputBox({
        title: 'Claude Sync: Filter Remote Bundles',
        prompt: 'Session name, device, project, session ID or user (empty = show all)',
        value: remoteTree.getFilter()
      });
      if (text === undefined) { return; }
      remoteTree.setFilter(text);
      vscode.commands.executeCommand('setContext', 'claudeSync.remoteFilterActive', !!text.trim());
    }),

    vscode.commands.registerCommand('claudeContextSync.clearRemoteFilter', () => {
      remoteTree.setFilter('');
      vscode.commands.executeCommand('setContext', 'claudeSync.remoteFilterActive', false);
    }),

    vscode.commands.registerCommand('claudeContextSync.sortRemote', async () => {
      const current = context.globalState.get<RemoteSort>('remoteSort', 'latest');
      const items: (vscode.QuickPickItem & { value: RemoteSort })[] = [
        { label: 'Latest first', value: 'latest' },
        { label: 'Name', value: 'name' },
        { label: 'Size (largest first)', value: 'size' }
      ].map(i => ({ ...i, description: i.value === current ? '(current)' : '' })) as
        (vscode.QuickPickItem & { value: RemoteSort })[];
      const picked = await vscode.window.showQuickPick(items, { title: 'Claude Sync: Sort Remote Bundles' });
      if (!picked) { return; }
      context.globalState.update('remoteSort', picked.value);
      remoteTree.setSort(picked.value);
    })
  );

  // Restore the remembered sort order
  remoteTree.setSort(context.globalState.get<RemoteSort>('remoteSort', 'latest'));
}
