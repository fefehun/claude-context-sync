/**
 * Claude config dirs (0.8.1) — mirrors src/claude_dirs.py of the CLI.
 *
 * If `claudeContextSync.claudeDirs` lists dirs, ONLY those are used; otherwise
 * $CLAUDE_CONFIG_DIR, else ~/.claude. Dirs whose projects/ resolves to the same
 * real directory (symlinks) form one group.
 */
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { getClaudeDirs } from './settings';

export interface ConfigGroup {
  dirs: string[];
  primary: string;
  projectsDir: string;   // primary/projects
  key: string;           // real path of projects/
  label: string;         // "/config/.claude (+ /config/.claude-alter)"
}

function expand(p: string): string {
  return p.startsWith('~') ? path.join(os.homedir(), p.slice(1)) : p;
}

export function configuredDirs(): string[] {
  const explicit = getClaudeDirs().map(d => d.trim()).filter(Boolean).map(expand);
  const dirs = explicit.length ? explicit
    : [process.env['CLAUDE_CONFIG_DIR'] ? expand(process.env['CLAUDE_CONFIG_DIR']!) : path.join(os.homedir(), '.claude')];
  return [...new Set(dirs.map(d => path.resolve(d)))];
}

function real(p: string): string {
  try { return fs.realpathSync(p); } catch { return path.resolve(p); }
}

export function configGroups(): ConfigGroup[] {
  const byKey = new Map<string, string[]>();
  for (const d of configuredDirs()) {
    const k = real(path.join(d, 'projects'));
    if (!byKey.has(k)) { byKey.set(k, []); }
    byKey.get(k)!.push(d);
  }
  return [...byKey.entries()].map(([key, dirs]) => ({
    dirs, primary: dirs[0], projectsDir: path.join(dirs[0], 'projects'), key,
    label: dirs[0] + (dirs.length > 1 ? ` (+ ${dirs.slice(1).join(', ')})` : '')
  }));
}

/** The group holding a local session (by full id or 8-char prefix), if any. */
export function findLocalSession(idOrPrefix: string): { group: ConfigGroup; projectDir: string } | undefined {
  for (const g of configGroups()) {
    let dirs: string[];
    try { dirs = fs.readdirSync(g.projectsDir); } catch { continue; }
    for (const dir of dirs) {
      let files: string[];
      try { files = fs.readdirSync(path.join(g.projectsDir, dir)); } catch { continue; }
      if (files.some(f => f.endsWith('.jsonl') && f.startsWith(idOrPrefix))) { return { group: g, projectDir: dir }; }
    }
  }
  return undefined;
}
