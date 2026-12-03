/**
 * originalFolder.ts — where a pulled session belongs on this machine (0.8.5).
 *
 * The Remote list knows the session's project folder NAME (the "Project:" in
 * the hover, e.g. "claude-context-sync") and, from 0.8.6, its ORIGINAL PATH on
 * the machine that pushed it. The folder used here, in this order:
 *   1. the session already exists here -> the folder it lives in (its cwd)
 *   2. the original path, if that folder exists on this machine
 *   3. a local Claude project whose folder has that name -> its folder
 * Real folders are read from the `cwd` of the project's session files
 * (only the first 64 KB of a file is read, so big sessions cost nothing).
 */
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { configGroups, findLocalSession } from '../config/claudeDirs';

const HEAD_BYTES = 64 * 1024;

export interface OriginalFolder {
  /** The one folder to use by default (undefined: none found or ambiguous). */
  folder?: string;
  /** Why: 'existing' = where the session already is, 'original' = its original path exists here,
   *  'name' = only local project with that name. */
  source?: 'existing' | 'original' | 'name';
  /** Several local projects with the same name: let the user choose. */
  candidates: string[];
}

/** Same normalisation as the remote project names: lowercase, a-z 0-9 only, '-' elsewhere. */
export function normName(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
}

/** cwd from the first lines of a session file ('' if none). Fixes pre-0.8.3 backslash paths on Linux/macOS. */
export function cwdOfSessionFile(file: string): string {
  let text = '';
  try {
    const fd = fs.openSync(file, 'r');
    try {
      const buf = Buffer.alloc(HEAD_BYTES);
      const n = fs.readSync(fd, buf, 0, HEAD_BYTES, 0);
      text = buf.subarray(0, n).toString('utf8');
    } finally { fs.closeSync(fd); }
  } catch { return ''; }
  for (const line of text.split('\n')) {
    if (!line.includes('"cwd"')) { continue; }
    try {
      const cwd = JSON.parse(line)?.cwd;
      if (typeof cwd === 'string' && cwd) {
        return path.sep === '/' && cwd.startsWith('\\') ? cwd.replace(/\\/g, '/') : cwd;
      }
    } catch { /* incomplete last line */ }
  }
  return '';
}

/** Real working folder of a Claude project dir (from its session files), '' if unknown. */
export function folderOfProjectDir(projectDirAbs: string, preferSession?: string): string {
  let files: string[];
  try { files = fs.readdirSync(projectDirAbs).filter(f => f.endsWith('.jsonl')); } catch { return ''; }
  if (preferSession) {
    files.sort((a, b) => (a.startsWith(preferSession) ? -1 : b.startsWith(preferSession) ? 1 : 0));
  }
  for (const f of files) {
    const cwd = cwdOfSessionFile(path.join(projectDirAbs, f));
    if (cwd) { return cwd; }
  }
  return '';
}

function isDir(p: string): boolean {
  try { return fs.statSync(p).isDirectory(); } catch { return false; }
}

/**
 * The original path as a folder of THIS machine ('' if it can't be one):
 * ${HOME} / ~ (paths normalized by the exporter) become this home folder;
 * other template variables and Windows paths on Linux/macOS are skipped.
 */
export function resolveOriginalPath(original: string | undefined, home: string = os.homedir()): string {
  let p = (original || '').trim();
  if (!p) { return ''; }
  p = p.replace(/^\$\{HOME\}(?=$|[\\/])/, home).replace(/^~(?=$|[\\/])/, home);
  if (p.includes('${')) { return ''; }
  if (path.sep === '/' && (/^[a-zA-Z]:[\\/]/.test(p) || p.startsWith('\\'))) { return ''; }
  return path.isAbsolute(p) ? path.normalize(p) : '';
}

export function findOriginalFolder(sessionIdOrPrefix: string, projectName?: string, originalPath?: string): OriginalFolder {
  // 1. The session is already on this machine
  const existing = sessionIdOrPrefix ? findLocalSession(sessionIdOrPrefix) : undefined;
  if (existing) {
    const dir = folderOfProjectDir(path.join(existing.group.projectsDir, existing.projectDir), sessionIdOrPrefix);
    if (dir && isDir(dir)) { return { folder: dir, source: 'existing', candidates: [dir] }; }
  }
  // 2. The folder the session was started in on the pushing machine, if it exists here
  const orig = resolveOriginalPath(originalPath);
  if (orig && isDir(orig)) { return { folder: orig, source: 'original', candidates: [orig] }; }
  // 3. Local Claude projects whose folder has the same name
  const want = normName(projectName || '');
  if (!want) { return { candidates: [] }; }
  const found = new Set<string>();
  for (const g of configGroups()) {
    let dirs: string[];
    try { dirs = fs.readdirSync(g.projectsDir); } catch { continue; }
    for (const d of dirs) {
      if (!normName(d).endsWith(want)) { continue; }          // cheap pre-filter on the encoded name
      const real = folderOfProjectDir(path.join(g.projectsDir, d));
      if (real && normName(path.basename(real)) === want && isDir(real)) { found.add(real); }
    }
  }
  const candidates = [...found].sort();
  return candidates.length === 1
    ? { folder: candidates[0], source: 'name', candidates }
    : { candidates };
}
