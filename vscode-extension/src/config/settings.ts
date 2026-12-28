import * as vscode from 'vscode';

const SECTION = 'claudeContextSync';

function cfg() {
  return vscode.workspace.getConfiguration(SECTION);
}

export function getCliPath(): string {
  return cfg().get<string>('cliPath', '');
}

export function getDefaultRepo(): string {
  return cfg().get<string>('defaultRepo', '');
}

export function getDeviceName(): string {
  return cfg().get<string>('deviceName', '');
}

export function isEncryptionEnabled(): boolean {
  return cfg().get<boolean>('encryptionEnabled', false);
}

export function getProjectsPath(): string {
  return cfg().get<string>('projectsPath', '');
}

export function isAutoRefreshOnFocus(): boolean {
  return cfg().get<boolean>('autoRefreshOnFocus', true);
}

export function isSetupCompleted(): boolean {
  return cfg().get<boolean>('setupCompleted', false);
}

export async function setCliPath(value: string): Promise<void> {
  await cfg().update('cliPath', value, vscode.ConfigurationTarget.Global);
}

export async function setDefaultRepo(value: string): Promise<void> {
  await cfg().update('defaultRepo', value, vscode.ConfigurationTarget.Global);
}

export async function setDeviceName(value: string): Promise<void> {
  await cfg().update('deviceName', value, vscode.ConfigurationTarget.Global);
}

export async function setEncryptionEnabled(value: boolean): Promise<void> {
  await cfg().update('encryptionEnabled', value, vscode.ConfigurationTarget.Global);
}

export async function setProjectsPath(value: string): Promise<void> {
  await cfg().update('projectsPath', value, vscode.ConfigurationTarget.Global);
}

export async function setSetupCompleted(value: boolean): Promise<void> {
  await cfg().update('setupCompleted', value, vscode.ConfigurationTarget.Global);
}

export function getServerUrl(): string {
  return cfg().get<string>('serverUrl', '');
}

export function getServerToken(): string {
  return cfg().get<string>('serverToken', '');
}

/** Arguments for `claude-sync watch` from the Auto Sync settings. */
export function getWatchArgs(): string[] {
  const idle = Math.max(1, cfg().get<number>('autoSyncIdleMinutes', 5));
  const interval = Math.max(1, cfg().get<number>('autoSyncMinIntervalMinutes', 1440));
  const args = ['--idle-minutes', String(idle), '--min-interval-minutes', String(interval)];
  if (isIncludeSubagents()) { args.push('--with-subagents'); }
  if (cfg().get<boolean>('autoSyncOnlySynced', true)) { args.push('--only-synced'); }
  if (!cfg().get<boolean>('autoSyncMemory', true)) { args.push('--no-sync-memory'); }
  if (!cfg().get<boolean>('memoryOnlySynced', true)) { args.push('--memory-all-projects'); }
  return args;
}

/** Claude config dirs to use; empty = $CLAUDE_CONFIG_DIR, else ~/.claude. */
export function getClaudeDirs(): string[] {
  const v = cfg().get<string[]>('claudeDirs', []);
  return Array.isArray(v) ? v.filter(x => typeof x === 'string') : [];
}

/** Threshold of the "Large" filters, in bytes (0.8.4). */
export function getLargeSessionBytes(): number {
  return Math.max(1, cfg().get<number>('largeSessionMB', 100)) * 1048576;
}

export function getListTimeoutMs(): number {
  return Math.max(10, cfg().get<number>('listTimeoutSeconds', 300)) * 1000;
}

export function getTransferTimeoutMs(): number {
  return Math.max(1, cfg().get<number>('transferTimeoutMinutes', 60)) * 60_000;
}

export function isIncludeSubagents(): boolean {
  return cfg().get<boolean>('includeSubagents', false);
}

export function isAutoSync(): boolean {
  return cfg().get<boolean>('autoSync', false);
}

export async function setAutoSync(value: boolean): Promise<void> {
  await cfg().update('autoSync', value, vscode.ConfigurationTarget.Global);
}

/** Local copies kept per session after push/pull (0 = all); passed to the CLI as CLAUDE_SYNC_KEEP_LOCAL_BACKUPS. */
export function getLocalBackupsKeep(): number {
  const v = Number(cfg().get<number>('localBackupsKeep', 2));
  return Number.isFinite(v) && v >= 0 ? Math.floor(v) : 2;
}
