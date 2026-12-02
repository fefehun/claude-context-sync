import * as vscode from 'vscode';
import { SessionTreeProvider } from '../tree/sessionTreeProvider';
import { RemoteTreeProvider } from '../tree/remoteTreeProvider';
import { LocalPreset, LOCAL_PRESETS, RemotePreset, REMOTE_PRESETS } from '../tree/syncStatus';
import { TreeNode } from '../tree/treeNodes';

/**
 * Predefined filters of the Local Sessions and Remote Bundles panels (0.8.4).
 * One preset per panel; the active one is shown in the panel title and
 * remembered. On Remote it combines with the text filter.
 */
export function registerFilterCommands(
  context: vscode.ExtensionContext,
  localTree: SessionTreeProvider,
  remoteTree: RemoteTreeProvider,
  localView: vscode.TreeView<TreeNode>,
  remoteView: vscode.TreeView<TreeNode>
): void {
  const applyLocal = (preset: LocalPreset) => {
    localTree.setPreset(preset);
    context.globalState.update('localPreset', preset);
    vscode.commands.executeCommand('setContext', 'claudeSync.localPresetActive', preset !== 'all');
    localView.description = preset === 'all' ? undefined
      : `Filter: ${LOCAL_PRESETS.find(p => p.value === preset)?.label ?? preset}`;
  };
  const applyRemote = (preset: RemotePreset) => {
    remoteTree.setPreset(preset);
    context.globalState.update('remotePreset', preset);
    vscode.commands.executeCommand('setContext', 'claudeSync.remotePresetActive', preset !== 'all');
    remoteView.description = preset === 'all' ? undefined
      : `Filter: ${REMOTE_PRESETS.find(p => p.value === preset)?.label ?? preset}`;
  };

  async function pick<T extends string>(title: string, presets: { value: T; label: string; detail: string }[], current: T) {
    const items = presets.map(p => ({ label: p.label, detail: p.detail, value: p.value,
      description: p.value === current ? '(current)' : '' }));
    return (await vscode.window.showQuickPick(items, { title }))?.value;
  }

  context.subscriptions.push(
    vscode.commands.registerCommand('claudeContextSync.presetFilterLocal', async () => {
      const v = await pick('Claude Sync: Filter Local Sessions', LOCAL_PRESETS, localTree.getPreset());
      if (v) { applyLocal(v); }
    }),
    vscode.commands.registerCommand('claudeContextSync.clearLocalPreset', () => applyLocal('all')),
    vscode.commands.registerCommand('claudeContextSync.presetFilterRemote', async () => {
      const v = await pick('Claude Sync: Filter Remote Bundles', REMOTE_PRESETS, remoteTree.getPreset());
      if (v) { applyRemote(v); }
    }),
    vscode.commands.registerCommand('claudeContextSync.clearRemotePreset', () => applyRemote('all'))
  );

  // Restore the remembered filters
  const lp = context.globalState.get<LocalPreset>('localPreset', 'all');
  const rp = context.globalState.get<RemotePreset>('remotePreset', 'all');
  applyLocal(LOCAL_PRESETS.some(p => p.value === lp) ? lp : 'all');
  applyRemote(REMOTE_PRESETS.some(p => p.value === rp) ? rp : 'all');
}
