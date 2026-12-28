import * as vscode from 'vscode';
import { detectCli } from './cli/cliLocator';
import { CliRunner } from './cli/cliRunner';
import { SessionTreeProvider } from './tree/sessionTreeProvider';
import { RemoteTreeProvider, RemoteGroupBy } from './tree/remoteTreeProvider';
import { StatusBarManager } from './ui/statusBar';
import { registerPushCommand } from './commands/pushCommand';
import { registerPullCommand } from './commands/pullCommand';
import { registerConfigCommands } from './commands/configCommands';
import { registerHooksCommands } from './commands/hooksCommands';
import { registerRestoreBackupCommand } from './commands/restoreBackupCommand';
import { registerAutoSyncCommand, AutoSyncStatusBar } from './commands/autoSyncCommand';
import { registerRemoteCommands } from './commands/remoteCommands';
import { registerFilterCommands } from './commands/filterCommands';
import { registerMemoryCommands } from './commands/memoryCommands';
import { getCliPath, getServerUrl, getServerToken, getWatchArgs, isAutoSync, isSetupCompleted } from './config/settings';

export async function activate(context: vscode.ExtensionContext): Promise<void> {
  const outputChannel = vscode.window.createOutputChannel('Claude Sync');
  context.subscriptions.push(outputChannel);

  // Detect CLI
  const workspace = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  const cliLocation = await detectCli(getCliPath(), workspace, context.extensionPath);

  if (!cliLocation) {
    vscode.window.showWarningMessage(
      'Claude Sync: claude-sync CLI not found. ' +
      'Install it with "pip install -e ." or set the path in settings.',
      'Open Settings'
    ).then(action => {
      if (action === 'Open Settings') {
        vscode.commands.executeCommand(
          'workbench.action.openSettings',
          'claudeContextSync.cliPath'
        );
      }
    });
  }

  const cliPath = cliLocation?.path ?? 'claude-sync';
  const cliSource = cliLocation?.bundled ? '(bundled)' : '(system)';
  outputChannel.appendLine(`Claude Sync activated. CLI: ${cliPath} ${cliLocation?.version ?? '(not found)'} ${cliLocation ? cliSource : ''}`);

  const runner = new CliRunner(cliPath, outputChannel);

  // Sync server config to CLI (always sync so clearing the setting also clears the CLI)
  await syncServerConfigToCli(runner);

  // Tree providers
  const localTree = new SessionTreeProvider(runner);
  const remoteTree = new RemoteTreeProvider(runner);

  // Remote panel grouping (by project / by device), remembered across sessions
  const setRemoteGroupBy = (mode: RemoteGroupBy) => {
    remoteTree.setGroupBy(mode);
    context.globalState.update('remoteGroupBy', mode);
    vscode.commands.executeCommand('setContext', 'claudeSync.remoteGroupBy', mode);
  };
  setRemoteGroupBy(context.globalState.get<RemoteGroupBy>('remoteGroupBy', 'project'));

  // Apply setting changes immediately (no window reload needed)
  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration(async (e) => {
      if (e.affectsConfiguration('claudeContextSync.serverUrl') ||
          e.affectsConfiguration('claudeContextSync.serverToken')) {
        outputChannel.appendLine('Settings changed: syncing server URL/token to the CLI');
        await syncServerConfigToCli(runner);
        remoteTree.refresh();
      } else if (e.affectsConfiguration('claudeContextSync.deviceName')) {
        localTree.refresh();
      }
      if (e.affectsConfiguration('claudeContextSync.claudeDirs')) {
        outputChannel.appendLine('Claude config dirs changed: reloading local sessions');
        localTree.refresh();
        if (isAutoSync()) {
          await runner.run(['watch', '--stop']).catch(() => undefined);
          await runner.run(['watch', '--daemon', ...getWatchArgs()]).catch(() => undefined);
        }
      }
      if ((e.affectsConfiguration('claudeContextSync.autoSyncIdleMinutes') ||
           e.affectsConfiguration('claudeContextSync.autoSyncMinIntervalMinutes') ||
           e.affectsConfiguration('claudeContextSync.autoSyncOnlySynced') ||
           e.affectsConfiguration('claudeContextSync.autoSyncMemory') ||
           e.affectsConfiguration('claudeContextSync.memoryOnlySynced') ||
           e.affectsConfiguration('claudeContextSync.localBackupsKeep') ||
           e.affectsConfiguration('claudeContextSync.includeSubagents')) && isAutoSync()) {
        outputChannel.appendLine('Auto Sync settings changed: restarting the watcher');
        await runner.run(['watch', '--stop']).catch(() => undefined);
        await runner.run(['watch', '--daemon', ...getWatchArgs()]).catch(() => undefined);
      }
    })
  );

  const localView = vscode.window.createTreeView('claudeSyncLocal', { treeDataProvider: localTree });
  const remoteView = vscode.window.createTreeView('claudeSyncRemote', { treeDataProvider: remoteTree });
  context.subscriptions.push(localView, remoteView);

  // Sync status (0.8.4): each panel uses the other's data
  localTree.setRemoteSource(() => remoteTree.availableGroups());
  remoteTree.setLocalSource(() => {
    if (!localTree.isLoaded()) { return undefined; }
    const byId = new Map(localTree.getSessions().map(s => [s.sessionId, s]));
    return (sid: string) => {
      const e = byId.get(sid) ?? [...byId.values()].find(x => sid.length === 8 && x.sessionId.startsWith(sid));
      return e ? localTree.statusOf(e).status : undefined;
    };
  });
  context.subscriptions.push(
    remoteTree.onDidLoad(() => localTree.remoteChanged()),
    localTree.onDidLoad(() => remoteTree.localChanged())
  );
  registerFilterCommands(context, localTree, remoteTree, localView, remoteView);

  // Status bar
  const statusBar = new StatusBarManager(context);

  // Auto sync status bar + command
  const autoSyncBar = new AutoSyncStatusBar(context);
  registerAutoSyncCommand(context, runner, autoSyncBar);

  // If autoSync was ON when VSCode closed, restart the daemon
  if (isAutoSync()) {
    runner.run(['watch', '--daemon', ...getWatchArgs()]).catch(() => {});
  }

  // Register all commands
  registerPushCommand(context, runner, localTree, statusBar, outputChannel);
  registerPullCommand(context, runner, remoteTree, statusBar, outputChannel);
  registerRemoteCommands(context, runner, remoteTree, outputChannel);
  registerConfigCommands(context, runner);
  registerHooksCommands(context, runner);
  registerRestoreBackupCommand(context, runner, localTree, statusBar, outputChannel);
  registerMemoryCommands(context, runner, outputChannel);

  context.subscriptions.push(
    vscode.commands.registerCommand('claudeContextSync.refreshLocal', () => localTree.refresh()),
    vscode.commands.registerCommand('claudeContextSync.refreshRemote', () => remoteTree.refresh()),
    vscode.commands.registerCommand('claudeContextSync.groupRemoteByDevice', () => setRemoteGroupBy('device')),
    vscode.commands.registerCommand('claudeContextSync.groupRemoteByProject', () => setRemoteGroupBy('project')),
    vscode.commands.registerCommand('claudeContextSync.showOutput', () => outputChannel.show()),
    vscode.commands.registerCommand('claudeContextSync.openSetupWizard', () => {
      vscode.window.showInformationMessage(
        'Claude Sync: Setup Wizard coming in Phase 2. Use Command Palette to configure settings.',
        'Open Settings'
      ).then(action => {
        if (action === 'Open Settings') {
          vscode.commands.executeCommand('workbench.action.openSettings', 'claudeContextSync');
        }
      });
    })
  );

  // Auto-refresh local sessions on activation
  localTree.refresh();
  // Always show remote bundles from local filesystem immediately (no git pull)
  remoteTree.loadLocal();

  // Auto-refresh on window focus if enabled — throttled, so switching windows
  // doesn't constantly reload (and rescan hundreds of MB of session files)
  const FOCUS_REFRESH_MIN_MS = 5 * 60_000;
  let lastFocusRefresh = Date.now();
  context.subscriptions.push(
    vscode.window.onDidChangeWindowState(state => {
      if (state.focused && Date.now() - lastFocusRefresh >= FOCUS_REFRESH_MIN_MS) {
        lastFocusRefresh = Date.now();
        const cfg = vscode.workspace.getConfiguration('claudeContextSync');
        if (cfg.get<boolean>('autoRefreshOnFocus', true)) {
          localTree.refreshIfStale(FOCUS_REFRESH_MIN_MS);
        }
        if (cfg.get<boolean>('autoFetchRemoteOnFocus', false)) {
          remoteTree.refresh();
        } else {
          remoteTree.loadLocal();
        }
      }
    })
  );

  // Prompt wizard if first time
  if (!isSetupCompleted()) {
    vscode.window.showInformationMessage(
      'Claude Sync: Welcome! Run the Setup Wizard to configure your sync settings.',
      'Open Settings',
      'Dismiss'
    ).then(action => {
      if (action === 'Open Settings') {
        vscode.commands.executeCommand('workbench.action.openSettings', 'claudeContextSync');
      }
    });
  }
}

/** Pass serverUrl / serverToken settings to the CLI config (token is masked in the log). */
async function syncServerConfigToCli(runner: CliRunner): Promise<void> {
  const serverUrl = getServerUrl();
  if (!serverUrl) {
    // Setting cleared: switch the CLI back to git mode too (token is kept)
    await runner.run(['server-url', '--clear']).catch(() => undefined);
    return;
  }
  await runner.run(['server-url', serverUrl]).catch(() => undefined);
  const token = getServerToken();
  if (token) {
    await runner.run(['token', '--save', token]).catch(() => undefined);
  }
}

export function deactivate(): void {
  // nothing to clean up beyond subscriptions
}
