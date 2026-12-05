/**
 * nodeGuard.ts (0.8.7) — commands are also reachable with arguments that are
 * not our own tree nodes (another extension's tree item, a keybinding with
 * args, ...). Such an argument must never be treated like "no argument"
 * (Command Palette), because that means e.g. "push ALL sessions".
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Ctor = abstract new (...args: any[]) => unknown;

/** True when an argument was given but it is none of the expected node types. */
export function isForeignArg(arg: unknown, ...types: Ctor[]): boolean {
  return arg !== undefined && arg !== null && !types.some(t => arg instanceof t);
}
