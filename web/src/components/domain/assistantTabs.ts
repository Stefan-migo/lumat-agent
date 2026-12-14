import type { Role } from "../../types";

/** Presentation-only switch between the assisted and the classic assistant. It
 *  never changes what the assistant can do: the same thread resolves the same
 *  tools in both modes (S2). */
export type AssistantMode = "simple" | "classic";

/** The single source of the mode (S1, S8): every role gets the simple experience unless
 *  the URL says otherwise, and `?modo=clasico` restores the classic one for everybody. An
 *  unknown value falls back to the default, so a hand-edited URL never breaks the surface.
 *  `role` no longer decides anything (T7); the parameter stays because both call sites
 *  resolve it from their own props. */
export function resolveAssistantMode(_role: Role | undefined, search: string = globalThis.location?.search ?? ""): AssistantMode {
  const override = new URLSearchParams(search).get("modo");
  if (override === "clasico") return "classic";
  if (override === "simple") return "simple";
  return "simple";
}

/** The shell canonicalizes the URL with `pathForRoute()` on mount and on `popstate`,
 *  which drops every query param it does not model. Carrying `modo` across that rewrite
 *  is what makes `?modo=clasico` survive a real navigation instead of only surviving in
 *  a rendered component: without it, the classic escape offered to an operator whose
 *  thread stores its own tool selection is a dead end. Nothing else is carried over. */
export function preserveAssistantModeParam(path: string): string {
  const requested = new URLSearchParams(globalThis.location?.search ?? "").get("modo");
  if (requested === null) return path;
  const [base, query = ""] = path.split("?");
  const next = new URLSearchParams(query);
  next.set("modo", requested);
  return `${base}?${next.toString()}`;
}

/** The caller's own General folder. `app/services/projects.py` provisions it on every
 *  `GET /panel/api/projects`, so the simple rail always has one project to open on and
 *  a folder to show. The legacy `default` space is business-shared memory with no folder
 *  (S8, S10) and never appears in that rail. */
export const GENERAL_PROJECT_SLUG = "general";

/** Said by both surfaces that create a conversation — the rail's action and the empty
 *  state's — when the project the thread would go to is archived: only General is
 *  revived, so offering the action anywhere else would send a predictable rejection. */
export const ARCHIVED_PROJECT_NOTE = "En un proyecto archivado no se pueden crear conversaciones. Sus conversaciones y sus archivos siguen disponibles.";

/** A thread tab carries the project the thread belongs to (S6): switching tabs
 *  must never paint another tab's project into its URL, so the context travels
 *  with the tab once it is known. Identity is still the thread id alone, so two
 *  tabs of the same project never collapse into one. */
export type WorkspaceTab =
  | { kind: "thread"; threadId: number; projectSlug?: string }
  | { kind: "context"; projectSlug: string }
  | { kind: "history"; projectSlug: string };

const STORAGE_VERSION = 1;
const STORAGE_PREFIX = "lumat:assistant-workspace-tabs";

export function workspaceTabsStorageKey(userId: number): string {
  return `${STORAGE_PREFIX}:user:${userId}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function workspaceTabIdentity(tab: WorkspaceTab): string {
  switch (tab.kind) {
    case "thread": return `thread:${tab.threadId}`;
    case "context":
    case "history": return `${tab.kind}:${tab.projectSlug}`;
  }
}

function parseTab(value: unknown): WorkspaceTab | null {
  if (!isRecord(value)) return null;
  if (value.kind === "thread" && Number.isInteger(value.threadId)) {
    return {
      kind: "thread",
      threadId: value.threadId as number,
      ...(typeof value.projectSlug === "string" && value.projectSlug.length > 0 ? { projectSlug: value.projectSlug } : {}),
    };
  }
  if ((value.kind === "context" || value.kind === "history")
    && typeof value.projectSlug === "string" && value.projectSlug.length > 0) {
    return { kind: value.kind, projectSlug: value.projectSlug };
  }
  return null;
}

function uniqueTabs(tabs: readonly WorkspaceTab[]): WorkspaceTab[] {
  const seen = new Set<string>();
  return tabs.filter((tab) => {
    const identity = workspaceTabIdentity(tab);
    if (seen.has(identity)) return false;
    seen.add(identity);
    return true;
  });
}

export function readWorkspaceTabState(userId: number): { tabs: WorkspaceTab[]; activeTab: WorkspaceTab | null } {
  try {
    if (!Number.isInteger(userId)) return { tabs: [], activeTab: null };
    const raw = globalThis.localStorage?.getItem(workspaceTabsStorageKey(userId));
    if (!raw) return { tabs: [], activeTab: null };
    const payload: unknown = JSON.parse(raw);
    if (!isRecord(payload) || payload.version !== STORAGE_VERSION || !Array.isArray(payload.tabs)) return { tabs: [], activeTab: null };
    const tabs = uniqueTabs(payload.tabs.map(parseTab).filter((tab): tab is WorkspaceTab => tab !== null));
    const candidate = parseTab(payload.activeTab);
    const activeTab = candidate && tabs.some((tab) => workspaceTabIdentity(tab) === workspaceTabIdentity(candidate)) ? candidate : null;
    return { tabs, activeTab };
  } catch {
    return { tabs: [], activeTab: null };
  }
}

export function readWorkspaceTabs(userId: number): WorkspaceTab[] {
  return readWorkspaceTabState(userId).tabs;
}

export function writeWorkspaceTabs(userId: number, tabs: readonly WorkspaceTab[], activeTab?: WorkspaceTab | null): void {
  try {
    if (!Number.isInteger(userId)) return;
    const safeTabs = tabs.map(parseTab).filter((tab): tab is WorkspaceTab => tab !== null);
    const unique = uniqueTabs(safeTabs);
    const safeActive = activeTab ? parseTab(activeTab) : null;
    const payload = {
      version: STORAGE_VERSION,
      tabs: unique,
      activeTab: safeActive && unique.some((tab) => workspaceTabIdentity(tab) === workspaceTabIdentity(safeActive)) ? safeActive : null,
    };
    globalThis.localStorage?.setItem(workspaceTabsStorageKey(userId), JSON.stringify(payload));
  } catch {
    // Storage is optional; it must never prevent the workspace from rendering.
  }
}

export function mergeWorkspaceTabs(persisted: readonly WorkspaceTab[], routeTabs: readonly WorkspaceTab[]): WorkspaceTab[] {
  return uniqueTabs([...persisted, ...routeTabs]);
}

/** Adds the thread tab when it is missing, and records the project it belongs to
 *  once that is known. Threads stay keyed by their own id, so two threads of the
 *  same project are two tabs and neither inherits the other's project (S6). */
export function withThreadTab(tabs: readonly WorkspaceTab[], threadId: number, projectSlug?: string): WorkspaceTab[] {
  if (!Number.isInteger(threadId) || threadId <= 0) return [...tabs];
  let found = false;
  const next = tabs.map((tab) => {
    if (tab.kind !== "thread" || tab.threadId !== threadId) return tab;
    found = true;
    const slug = projectSlug ?? tab.projectSlug;
    return { kind: "thread" as const, threadId, ...(slug ? { projectSlug: slug } : {}) };
  });
  if (!found) next.push({ kind: "thread", threadId, ...(projectSlug ? { projectSlug } : {}) });
  return uniqueTabs(next);
}
