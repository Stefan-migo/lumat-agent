import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { BookOpen, BrainCircuit, Check, ChevronDown, ChevronRight, Download, ExternalLink, FileText, Folder, History, Info, Lock, Menu as MenuIcon, MessageSquarePlus, MessageSquareText, Paperclip, PanelLeft, PanelRight, Pencil, Plus, Search, Share2, SlidersHorizontal, Trash2, Users, Wrench, X } from "lucide-react";
import { ApiError, createProject, deleteProject, deleteChatThread, downloadAssistantArtifact, downloadAssistantConversation, getAssistantCapabilities, listActiveRuns, listChatThreads, listProjects, renameChatThread, renameProject, threadAttachmentContentUrl, assistantArtifactContentUrl } from "../../api";
import type { ActiveRun, AssistantArtifact, AssistantAttachment, AssistantCapabilities, InternalChatThreadSummary, Project, Role } from "../../types";
import { useAsyncData } from "../../hooks/useAsyncData";
import { realtimeClient } from "../../realtime";
import { Button } from "../primitives/Button";
import { Badge } from "../primitives/Badge";
import { Card } from "../primitives/Card";
import { Icon } from "../primitives/Icon";
import { Menu } from "../primitives/Menu";
import { Popover } from "../primitives/Popover";
import { SearchInput } from "../primitives/SearchInput";
import { Tabs } from "../primitives/Tabs";
import { EmptyState } from "../shared/EmptyState";
import { Dialog } from "../primitives/Dialog";
import { FileViewer, type ViewerSource } from "./FileViewer";
import { StateMessage } from "../shared/StateMessage";
import { PageFrame } from "../shared/PageFrame";
import { Input } from "../primitives/Input";
import { Textarea } from "../primitives/Textarea";
import { Avatar } from "../primitives/Avatar";
import { projectStatusLabel, projectStatusTone } from "../shared/toneMaps";
import { pathForRoute } from "../domain/panelRoutes";
import { ARCHIVED_PROJECT_NOTE, mergeWorkspaceTabs, preserveAssistantModeParam, readWorkspaceTabState, resolveAssistantMode, GENERAL_PROJECT_SLUG, withThreadTab, workspaceTabIdentity, writeWorkspaceTabs } from "../domain/assistantTabs";
import type { AssistantMode, WorkspaceTab } from "../domain/assistantTabs";
import { assistantFileIcon } from "./assistantFileIcon";
import { ProjectDeletionConfirmation, ProjectsPage } from "./ProjectsPage";
import { ProjectResourcesPanel } from "./ProjectResourcesPanel";
import { UserMemories } from "../domain/UserMemories";
import { groupThreadsByDate } from "./threadDateGroups";
import "./AssistantWorkspace.css";

export type { WorkspaceTab } from "../domain/assistantTabs";

const EMPTY_PROJECTS: Project[] = [];

/** The simple rail asks one project's thread list at a time (S5, S6). */
type SimpleThreadState = "loading" | "ready" | "empty" | "error" | "denied";

function routeWorkspaceTabs(): WorkspaceTab[] {
  const params = new URLSearchParams(window.location.search);
  const threadId = Number(params.get("thread_id"));
  if (Number.isInteger(threadId) && threadId > 0) return [{ kind: "thread", threadId }];
  if (params.get("context")) return [{ kind: "context", projectSlug: params.get("context")! }];
  if (params.get("history")) return [{ kind: "history", projectSlug: params.get("history")! }];
  return [];
}

/** Compact search trigger: the search field is hidden until the owner asks for
 * it, so a navigation pane is not a permanent toolbar (S7, S9). */
function SearchTrigger({ id, label, expanded, controls, onClick }: { id: string; label: string; expanded: boolean; controls: string; onClick: () => void }) {
  return <button
    id={id}
    type="button"
    className="assistant-workspace__search-trigger"
    aria-label={label}
    aria-expanded={expanded}
    aria-controls={controls}
    title={label}
    onClick={onClick}
  ><Icon icon={Search} size="sm" /></button>;
}

/** The revealed search field. Escape clears an active query first and only then
 * folds the field away, returning focus to its trigger (S8). */
function SearchField({ id, label, clearLabel, placeholder, value, onChange, onDismiss, returnFocusId }: { id: string; label: string; clearLabel: string; placeholder: string; value: string; onChange: (value: string) => void; onDismiss: () => void; returnFocusId: string }) {
  const input = useRef<HTMLInputElement | null>(null);
  useEffect(() => { input.current?.focus(); }, []);
  const dismiss = () => {
    onDismiss();
    document.getElementById(returnFocusId)?.focus();
  };
  return <div id={id} className="assistant-workspace__search-field" role="search">
    <Icon icon={Search} size="sm" />
    <input
      ref={input}
      type="search"
      aria-label={label}
      placeholder={placeholder}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        if (value) onChange("");
        else dismiss();
      }}
    />
    <button type="button" className="assistant-workspace__search-clear" aria-label={clearLabel} onClick={() => { onChange(""); input.current?.focus(); }}><Icon icon={X} size="sm" /></button>
  </div>;
}

function useDesktopWorkspace() {
  const [desktop, setDesktop] = useState(() => window.matchMedia?.("(min-width: 64rem)").matches ?? window.innerWidth > 1024);

  useEffect(() => {
    const query = window.matchMedia?.("(min-width: 64rem)");
    const update = () => setDesktop(query?.matches ?? window.innerWidth > 1024);
    update();
    if (query) {
      query.addEventListener("change", update);
      return () => query.removeEventListener("change", update);
    }
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, []);

  return desktop;
}

export function AssistantWorkspace({ children, onCreateThread, onCreateDefaultThread, onCreateProjectThread, onSelectSimpleProject, role, mode, userId, loadThreadTabs = true, attachments = [], artifacts = [], capabilities, capabilitiesLoading = false, capabilitiesError = false, activeProjectSlug, threadStarted = false, onChangeProject, onSelectProject, onDeleteArtifact }: { children: ReactNode; onCreateThread: () => void; onCreateDefaultThread?: () => void; onCreateProjectThread?: (projectSlug: string) => void; onSelectSimpleProject?: (projectSlug: string) => void; role?: Role; mode?: AssistantMode; userId?: number; loadThreadTabs?: boolean; attachments?: AssistantAttachment[]; artifacts?: AssistantArtifact[]; capabilities?: AssistantCapabilities | null; capabilitiesLoading?: boolean; capabilitiesError?: boolean; activeProjectSlug?: string; threadStarted?: boolean; onChangeProject?: () => void; onSelectProject?: (slug: string) => void; onDeleteArtifact?: (artifact: AssistantArtifact) => Promise<void> }) {
  // One predicate decides the mode (S1, S8); the parent may hand it down, and the
  // workspace resolves it itself when it is mounted alone.
  const simpleMode = (mode ?? resolveAssistantMode(role)) === "simple";
  // The simple rail is organizational (S5, S6): one selection drives its thread list,
  // the worktree and where the next conversation is born. A thread's own project wins,
  // so opening one selects it in the rail; an explicit rail choice survives while the
  // open thread belongs to another project.
  const [simpleProjectChoice, setSimpleProjectChoice] = useState<string | null>(null);
  useEffect(() => { setSimpleProjectChoice(null); }, [activeProjectSlug]);
  const simpleProjectSlug = simpleProjectChoice ?? activeProjectSlug ?? GENERAL_PROJECT_SLUG;
  const selectSimpleProject = (slug: string) => setSimpleProjectChoice(slug);
  // The parent needs the same selection to file a conversation started from the empty
  // state in the rail's project, so a change is reported without re-rendering a loop.
  const onSelectSimpleProjectRef = useRef(onSelectSimpleProject);
  onSelectSimpleProjectRef.current = onSelectSimpleProject;
  // Only a deliberate rail choice is reported upward. Publishing the inferred fallback
  // would overwrite the project a deep link names (`?proyecto=`), so the page would offer
  // a conversation in General while the URL asked for another project.
  useEffect(() => {
    if (simpleMode && simpleProjectChoice) onSelectSimpleProjectRef.current?.(simpleProjectChoice);
  }, [simpleMode, simpleProjectChoice]);
  const desktopWorkspace = useDesktopWorkspace();
  const [projectsVisible, setProjectsVisible] = useState(desktopWorkspace);
  const [contextVisible, setContextVisible] = useState(desktopWorkspace);
  useEffect(() => {
    setProjectsVisible(desktopWorkspace);
    setContextVisible(desktopWorkspace);
  }, [desktopWorkspace]);
  const [search, setSearch] = useState("");
  const [projectSearchOpen, setProjectSearchOpen] = useState(false);
  const [expandedProjectSlug, setExpandedProjectSlug] = useState<string | null>(() => new URLSearchParams(window.location.search).get("proyecto"));
  const [projectThreads, setProjectThreads] = useState<Record<string, { state: "loading" | "ready" | "empty" | "error" | "denied"; threads: InternalChatThreadSummary[] }>>({});
  // Search and disclosure state are keyed per project: expanding or searching one
  // project must never open or filter another one's history (S24).
  const [historyOpen, setHistoryOpen] = useState<Record<string, boolean>>({});
  const [historySearch, setHistorySearch] = useState<Record<string, string>>({});
  const [historySearchOpen, setHistorySearchOpen] = useState<Record<string, boolean>>({});
  const [defaultHistoryOpen, setDefaultHistoryOpen] = useState(false);
  const [agentsExpanded, setAgentsExpanded] = useState(true);
  const [defaultThreads, setDefaultThreads] = useState<{ state: "idle" | "loading" | "ready" | "empty" | "error" | "denied"; threads: InternalChatThreadSummary[] }>({ state: "idle", threads: [] });
  const [activeRuns, setActiveRuns] = useState<{ state: "loading" | "ready" | "empty" | "error"; runs: ActiveRun[] }>({ state: "loading", runs: [] });
  const [threads, setThreads] = useState<InternalChatThreadSummary[]>([]);
  const [threadTitles, setThreadTitles] = useState<Record<number, string>>({});
  const [restoredWorkspace] = useState(() => {
    const persisted = userId === undefined ? { tabs: [], activeTab: null } : readWorkspaceTabState(userId);
    const routeTabs = routeWorkspaceTabs();
    return {
      tabs: mergeWorkspaceTabs(persisted.tabs, routeTabs),
      activeTab: routeTabs[0] ?? persisted.activeTab,
    };
  });
  const [openTabs, setOpenTabs] = useState<WorkspaceTab[]>(restoredWorkspace.tabs);
  const [activeTab, setActiveTab] = useState<WorkspaceTab | null>(restoredWorkspace.activeTab);
  useEffect(() => {
    if (userId !== undefined) writeWorkspaceTabs(userId, openTabs, activeTab);
  }, [activeTab, openTabs, userId]);
  const [threadListError, setThreadListError] = useState<string | null>(null);
  const [, setLocationKey] = useState(() => `${window.location.pathname}${window.location.search}`);
  const [renameTarget, setRenameTarget] = useState<{ id: number; title: string | null } | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<{ id: number; title: string | null } | null>(null);
  const [projectAction, setProjectAction] = useState<{ kind: "rename" | "delete"; project: Project } | null>(null);
  const [projectRenameValue, setProjectRenameValue] = useState("");
  const [projectActionError, setProjectActionError] = useState<string | null>(null);
  const [projectActionBusy, setProjectActionBusy] = useState(false);
  const [threadActionError, setThreadActionError] = useState<string | null>(null);
  const [createProjectOpen, setCreateProjectOpen] = useState(false);
  const [navigationOpen, setNavigationOpen] = useState(false);
  const [simpleNavOpen, setSimpleNavOpen] = useState(false);

  // The mobile rail is an overlay: without an explicit escape it can only be dismissed by
  // tapping the scrim, which is invisible as an affordance. Escape must close it too.
  useEffect(() => {
    if (!simpleMode || !simpleNavOpen) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setSimpleNavOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [simpleMode, simpleNavOpen]);
  const [userMemoriesOpen, setUserMemoriesOpen] = useState(false);
  const [projectSheetOpen, setProjectSheetOpen] = useState(false);
  const [projectPickerOpen, setProjectPickerOpen] = useState(false);
  const [threadDetailOpen, setThreadDetailOpen] = useState(false);
  // The capabilities section lives in the context panel; fetch it only when that
  // panel is actually visible, and only when no parent controls it via props.
  const contextPanelVisible = !simpleMode && (contextVisible || threadDetailOpen);
  const controlledCapabilities = capabilities !== undefined;
  const fetchCapabilities = useCallback(async () => {
    const result = await getAssistantCapabilities();
    if (!Array.isArray(result.tools) || !Array.isArray(result.personas) || !Array.isArray(result.prompts)) {
      throw new Error("Invalid assistant capabilities response");
    }
    return result;
  }, []);
  const fetchedCapabilities = useAsyncData(fetchCapabilities, !controlledCapabilities && contextPanelVisible);
  const effectiveCapabilities = controlledCapabilities ? capabilities : fetchedCapabilities.data;
  const effectiveCapabilitiesLoading = controlledCapabilities ? capabilitiesLoading : fetchedCapabilities.state === "loading";
  const effectiveCapabilitiesError = controlledCapabilities ? capabilitiesError : fetchedCapabilities.state === "error" || fetchedCapabilities.state === "denied";
  const [projectName, setProjectName] = useState("");
  const [projectSlug, setProjectSlug] = useState("");
  const [projectPurpose, setProjectPurpose] = useState("");
  const [projectSlugEdited, setProjectSlugEdited] = useState(false);
  const [projectCreateError, setProjectCreateError] = useState<string | null>(null);
  const [projectSubmitting, setProjectSubmitting] = useState(false);
  const [busyArtifactId, setBusyArtifactId] = useState<number | null>(null);
  const [artifactError, setArtifactError] = useState<string | null>(null);
  const [contextSections, setContextSections] = useState<Record<string, boolean>>({ project: true });
  const [resourcesSummary, setResourcesSummary] = useState<string | undefined>();
  const [viewerFile, setViewerFile] = useState<ViewerSource | null>(null);
  const route = new URLSearchParams(window.location.search);
  const activeThreadId = Number(route.get("thread_id")) || undefined;
  // The thread's project is fixed once the thread has messages: the owner wants
  // the choice only before the first message, so every project control in the
  // workspace locks from there on.
  const projectLocked = threadStarted;
  const activeContextSlug = !simpleMode && !activeThreadId ? route.get("context") || undefined : undefined;
  const activeHistorySlug = !simpleMode && !activeThreadId && !activeContextSlug ? route.get("history") || undefined : undefined;
  const routeProjectSlug = route.get("proyecto") || undefined;
  const panelProjectSlug = activeContextSlug ?? activeProjectSlug ?? routeProjectSlug;
  const downloadArtifact = async (artifact: AssistantArtifact) => {
    setBusyArtifactId(artifact.id);
    setArtifactError(null);
    try {
      await downloadAssistantArtifact(artifact.thread_id, artifact.id, artifact.filename);
    } catch (reason: unknown) {
      setArtifactError(reason instanceof ApiError ? reason.detail : "No pudimos descargar el artefacto.");
    } finally {
      setBusyArtifactId(null);
    }
  };

  const [pendingArtifactDelete, setPendingArtifactDelete] = useState<AssistantArtifact | null>(null);
  const confirmDeleteArtifact = async () => {
    if (!pendingArtifactDelete) return;
    setBusyArtifactId(pendingArtifactDelete.id);
    setArtifactError(null);
    try {
      await onDeleteArtifact?.(pendingArtifactDelete);
      setPendingArtifactDelete(null);
    } catch (reason: unknown) {
      setArtifactError(reason instanceof ApiError ? reason.detail : "No pudimos eliminar el artefacto.");
    } finally {
      setBusyArtifactId(null);
    }
  };
  const loadProjects = useCallback(() => listProjects(), []);
  // S2 (T6): the server announces a committed project or file change on the shared
  // panel WebSocket. Each signal only bumps what it names — the project list, or one
  // project's worktree — so nothing refetches on an unrelated event.
  const [projectsRefreshKey, setProjectsRefreshKey] = useState(0);
  const [filesRefreshKeys, setFilesRefreshKeys] = useState<Record<string, number>>({});
  // T8 (S9): a committed memory change reuses the same `sidebar` channel. The `user`
  // bucket is the person's axis; a slug bucket is that project's axis.
  const [memoryRefreshKeys, setMemoryRefreshKeys] = useState<Record<string, number>>({});
  useEffect(() => {
    const unsubscribe = realtimeClient.subscribe((event) => {
      if (event.type !== "sidebar") return;
      const data = event.data as { kind?: unknown; slug?: unknown } | null | undefined;
      if (data?.kind === "projects") {
        setProjectsRefreshKey((current) => current + 1);
        return;
      }
      if (data?.kind === "memories") {
        const key = typeof data.slug === "string" && data.slug ? data.slug : "user";
        setMemoryRefreshKeys((current) => ({ ...current, [key]: (current[key] ?? 0) + 1 }));
        return;
      }
      const slug = data?.kind === "files" && typeof data.slug === "string" ? data.slug : null;
      if (slug) {
        setFilesRefreshKeys((current) => ({ ...current, [slug]: (current[slug] ?? 0) + 1 }));
      }
    });
    realtimeClient.connect();
    return () => { unsubscribe(); };
  }, []);
  const projectsData = useAsyncData(loadProjects, simpleMode || projectsVisible || navigationOpen || projectSheetOpen || projectPickerOpen || Boolean(panelProjectSlug) || Boolean(activeContextSlug), projectsRefreshKey, { keepData: true });
  const projects = projectsData.data?.projects ?? EMPTY_PROJECTS;
  const activeProjects = useMemo(() => projects.filter((project) => project.status === "active"), [projects]);
  const activeProject = projects.find((project) => project.slug === panelProjectSlug);
  const selectedProject = projects.find((project) => project.slug === (expandedProjectSlug ?? routeProjectSlug ?? activeProjectSlug)) ?? projects[0];
  // The mobile header must show the THREAD's project — the same source the picker
  // checks. `projects` does not contain the implicit `default` project, so
  // falling back to `selectedProject` (which ends in `?? projects[0]`) made the
  // header keep showing an arbitrary project whenever "General" was selected.
  const headerProjectName = activeProjectSlug === "default" ? "General" : (activeProject?.name ?? selectedProject?.name ?? "General");
  const findKnownThread = (id: number) => [...threads, ...defaultThreads.threads, ...Object.values(projectThreads).flatMap((entry) => entry.threads)].find((thread) => thread.id === id);
  const activeThread = findKnownThread(activeThreadId ?? 0);
  const toggleContextSection = (id: string) => setContextSections((current) => ({ ...current, [id]: !(current[id] ?? false) }));
  const visibleProjects = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return query ? activeProjects.filter((project) => project.name.toLocaleLowerCase().includes(query)) : activeProjects;
  }, [activeProjects, search]);
  // T2 (S5): the simple rail lists General first and then the projects the owner
  // created, all of them organizational. Archived entries stay out of it, exactly like
  // they stay out of the classic worktree.
  const simpleProjects = useMemo(() => {
    const general = activeProjects.find((project) => project.slug === GENERAL_PROJECT_SLUG);
    const rest = activeProjects.filter((project) => project.slug !== GENERAL_PROJECT_SLUG);
    return general ? [general, ...rest] : rest;
  }, [activeProjects]);
  const simpleProject = projects.find((project) => project.slug === simpleProjectSlug);
  // An archived project keeps a readable worktree and offers no write control there (S5,
  // S6). It stays selected because it is the open thread's own space; the rail never
  // reactivates it, and the projects block keeps listing active projects only.
  const simpleProjectArchived = simpleProject?.status === "archived";
  // The Memoria section follows the same active project the rail shows. The business
  // `default` space has no project axis, so in classic mode it means no active project.
  const memoryProjectSlug = simpleMode
    ? simpleProjectSlug
    : panelProjectSlug && panelProjectSlug !== "default" ? panelProjectSlug : undefined;
  const memoryProjectName = memoryProjectSlug ? projects.find((project) => project.slug === memoryProjectSlug)?.name : undefined;
  const memoryRefreshKey = (memoryRefreshKeys.user ?? 0) + (memoryProjectSlug ? memoryRefreshKeys[memoryProjectSlug] ?? 0 : 0);
  useEffect(() => {
    let current = true;
    const refresh = async () => {
      try {
        const result = await listActiveRuns();
        if (current) setActiveRuns({ state: result.active_runs.length ? "ready" : "empty", runs: result.active_runs });
      } catch {
        if (current) setActiveRuns({ state: "error", runs: [] });
      }
    };
    void refresh();
    const interval = window.setInterval(() => void refresh(), 5000);
    return () => { current = false; window.clearInterval(interval); };
  }, []);

  const stageLabel = (stage: string) => ({ planning: "Planificando", executing: "Ejecutando", verifying: "Verificando", streaming: "Respondiendo" }[stage] ?? "En curso");

  const loadProjectThreads = async (slug: string, limit = 20) => {
    setProjectThreads((current) => ({ ...current, [slug]: { state: "loading", threads: [] } }));
    try {
      const result = await listChatThreads(limit, slug);
      setProjectThreads((current) => ({ ...current, [slug]: { state: result.threads.length ? "ready" : "empty", threads: result.threads } }));
    } catch (error: unknown) {
      setProjectThreads((current) => ({ ...current, [slug]: { state: error instanceof ApiError && error.status === 403 ? "denied" : "error", threads: [] } }));
    }
  };

  const loadDefaultThreads = async () => {
    setDefaultThreads({ state: "loading", threads: [] });
    try {
      const result = await listChatThreads(20, "default");
      setDefaultThreads({ state: result.threads.length ? "ready" : "empty", threads: result.threads });
    } catch (error: unknown) {
      setDefaultThreads({ state: error instanceof ApiError && error.status === 403 ? "denied" : "error", threads: [] });
    }
  };

  const refreshThreads = useCallback(async () => {
    try {
      const result = await listChatThreads(20);
      setThreads(result.threads ?? []);
      setThreadListError(null);
    } catch {
      setThreadListError("No pudimos cargar los hilos.");
    }
  }, []);

  useEffect(() => {
    if (!loadThreadTabs) return;
    void refreshThreads();
  }, [activeThreadId, loadThreadTabs, refreshThreads]);

  // S6 (T9): opening a thread — from the rail, the history or a deep link — adds its
  // own tab without dropping the others, and records the project it belongs to as
  // soon as its own summary answers. The thread id is the identity, so two threads of
  // the same project are two tabs, never one; and the project comes from the active
  // thread's own summary, never from whichever thread happens to be loaded.
  const activeThreadProject = findKnownThread(activeThreadId ?? 0)?.proyecto;
  useEffect(() => {
    if (!loadThreadTabs || !activeThreadId) return;
    setOpenTabs((current) => {
      const next = withThreadTab(current, activeThreadId, activeThreadProject);
      const unchanged = next.length === current.length && next.every((tab, index) => {
        const before = current[index];
        if (tab.kind !== before.kind) return false;
        if (tab.kind !== "thread" || before.kind !== "thread") return true;
        return tab.threadId === before.threadId && tab.projectSlug === before.projectSlug;
      });
      return unchanged ? current : next;
    });
  }, [activeThreadId, activeThreadProject, loadThreadTabs]);

  useEffect(() => {
    const onPopState = () => {
      setLocationKey(`${window.location.pathname}${window.location.search}`);
      const routeTab = routeWorkspaceTabs()[0];
      if (routeTab) {
        setActiveTab(routeTab);
        setOpenTabs((current) => mergeWorkspaceTabs(current, [routeTab]));
      }
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [loadThreadTabs]);

  useEffect(() => {
    if (activeHistorySlug) void loadProjectThreads(activeHistorySlug, 50);
  }, [activeHistorySlug]);

  // T2 (S5, S6): the simple pane lists one space only — the selected project's. It asks
  // the endpoint for that project and drops anything else, so a thread of another space
  // can never appear there even if a response ever carried one. The request starts after
  // the commit's effects, so the conversation the route already opened is never queued
  // behind the pane; `cancelled` guarantees a navigation or unmount in that window starts
  // nothing at all.
  // Two requests can be in flight at once, so the list carries the project it belongs to
  // and the pane only renders it while that project is the selection: a late answer for a
  // project the owner already left cannot land, and the previous project's threads stop
  // being visible the moment another one is selected.
  const [simpleThreadList, setSimpleThreadList] = useState<{ slug: string; state: SimpleThreadState; threads: InternalChatThreadSummary[] }>({ slug: simpleProjectSlug, state: "loading", threads: [] });
  const simpleThreadRequestRef = useRef(0);
  const loadSimpleThreads = useCallback(async (slug: string) => {
    const request = simpleThreadRequestRef.current + 1;
    simpleThreadRequestRef.current = request;
    // Keeping the rows of the same project avoids a flicker; another project's never stay.
    setSimpleThreadList((current) => ({ slug, state: "loading", threads: current.slug === slug ? current.threads : [] }));
    try {
      const result = await listChatThreads(20, slug);
      if (simpleThreadRequestRef.current !== request) return;
      if (!Array.isArray(result.threads)) throw new Error("Invalid thread list response");
      const threads = result.threads.filter((thread) => thread.proyecto === slug);
      setSimpleThreadList({ slug, state: threads.length ? "ready" : "empty", threads });
    } catch (error: unknown) {
      if (simpleThreadRequestRef.current !== request) return;
      setSimpleThreadList({ slug, state: error instanceof ApiError && error.status === 403 ? "denied" : "error", threads: [] });
    }
  }, []);
  useEffect(() => {
    if (!simpleMode) return undefined;
    let cancelled = false;
    queueMicrotask(() => {
      if (!cancelled) void loadSimpleThreads(simpleProjectSlug);
    });
    return () => { cancelled = true; };
  }, [activeThreadId, loadSimpleThreads, simpleMode, simpleProjectSlug]);
  // The rail renders the selection's own list: until that project answers, the pane is
  // loading and shows no rows at all instead of the previous project's.
  const simpleThreads = simpleThreadList.slug === simpleProjectSlug
    ? simpleThreadList
    : { state: "loading" as SimpleThreadState, threads: [] as InternalChatThreadSummary[] };

  const navigateToThread = (threadId: number, projectSlug?: string) => {
    // The thread's own project wins over whatever the caller passed, and an unknown
    // project stays unnamed instead of inheriting the currently open tab's (S6).
    const ownProject = findKnownThread(threadId)?.proyecto ?? projectSlug;
    setOpenTabs((current) => withThreadTab(current, threadId, ownProject));
    window.history.pushState({}, "", preserveAssistantModeParam(pathForRoute({
      view: "chat",
      ...(ownProject ? { projectSlug: ownProject } : {}),
      threadId,
    })));
    window.dispatchEvent(new PopStateEvent("popstate"));
  };

  const navigateToTab = (tab: WorkspaceTab, replace = false) => {
    const thread = tab.kind === "thread" ? findKnownThread(tab.threadId) : undefined;
    const tabProject = tab.kind === "thread" ? tab.projectSlug ?? thread?.proyecto : undefined;
    const target = tab.kind === "thread"
      ? pathForRoute({ view: "chat", ...(tabProject ? { projectSlug: tabProject } : {}), threadId: tab.threadId })
      : tab.kind === "context"
        ? pathForRoute({ view: "chat", contextProjectSlug: tab.projectSlug })
        : pathForRoute({ view: "chat", historyProjectSlug: tab.projectSlug });
    window.history[replace ? "replaceState" : "pushState"]({}, "", preserveAssistantModeParam(target));
    window.dispatchEvent(new PopStateEvent("popstate"));
  };

  useEffect(() => {
    if (!routeWorkspaceTabs().length && activeTab && openTabs.some((tab) => workspaceTabIdentity(tab) === workspaceTabIdentity(activeTab))) {
      navigateToTab(activeTab, true);
    }
  }, [activeTab, openTabs]);

  const closeTab = (tab: WorkspaceTab) => {
    const sameTab = (candidate: WorkspaceTab) => {
      if (candidate.kind !== tab.kind) return false;
      if (candidate.kind === "thread" && tab.kind === "thread") return candidate.threadId === tab.threadId;
      return (candidate.kind === "context" || candidate.kind === "history") && (tab.kind === "context" || tab.kind === "history") && candidate.projectSlug === tab.projectSlug;
    };
    const remaining = openTabs.filter((candidate) => !sameTab(candidate));
    setOpenTabs(remaining);
    const active = tab.kind === "thread" ? tab.threadId === activeThreadId : tab.kind === "context" ? tab.projectSlug === activeContextSlug : tab.projectSlug === activeHistorySlug;
    if (!active) return;
    // The simple surface renders thread tabs only, so it never follows a classic
    // context or history tab it cannot show. Closing a tab only detaches the view:
    // a run in it keeps going on the server and stays reachable from the history.
    const surfaceTabs = simpleMode ? openTabs.filter((candidate) => candidate.kind === "thread") : openTabs;
    const currentIndex = surfaceTabs.findIndex(sameTab);
    const candidates = simpleMode ? remaining.filter((candidate) => candidate.kind === "thread") : remaining;
    if (candidates.length) {
      const neighbour = currentIndex > 0 ? candidates[currentIndex - 1] : candidates[currentIndex];
      navigateToTab(neighbour ?? candidates[0]);
    } else {
      setActiveTab(null);
      window.history.pushState({}, "", preserveAssistantModeParam(pathForRoute({ view: "chat" })));
      window.dispatchEvent(new PopStateEvent("popstate"));
    }
  };

  const navigateToHistory = (slug: string) => {
    setOpenTabs((current) => current.some((tab) => tab.kind === "history" && tab.projectSlug === slug) ? current : [...current, { kind: "history", projectSlug: slug }]);
    window.history.pushState({}, "", preserveAssistantModeParam(pathForRoute({ view: "chat", historyProjectSlug: slug })));
    window.dispatchEvent(new PopStateEvent("popstate"));
  };

  const renameThread = async () => {
    if (!renameTarget || !renameTitle.trim()) return;
    try {
      const { thread } = await renameChatThread(renameTarget.id, renameTitle.trim());
      setThreadTitles((current) => ({ ...current, [thread.id]: thread.title ?? "" }));
      setRenameTarget(null);
      setRenameTitle("");
      await refreshThreads();
    } catch {
      setThreadActionError("No pudimos renombrar el hilo.");
    }
  };

  const exportThread = async (threadId: number) => {
    try {
      await downloadAssistantConversation(threadId);
    } catch (error: unknown) {
      setThreadActionError(error instanceof ApiError ? error.detail : "No pudimos exportar la conversación.");
    }
  };

  const deleteThread = async () => {
    if (!deleteTarget) return;
    try {
      await deleteChatThread(deleteTarget.id);
      const remaining = threads.filter((thread) => thread.id !== deleteTarget.id);
      setThreads(remaining);
      setOpenTabs((tabs) => tabs.filter((tab) => tab.kind !== "thread" || tab.threadId !== deleteTarget.id));
      setDeleteTarget(null);
      if (deleteTarget.id === activeThreadId) {
        const nextTab = openTabs.filter((tab) => tab.kind !== "thread" || tab.threadId !== deleteTarget.id).at(-1);
        if (nextTab) navigateToTab(nextTab);
        else {
          setActiveTab(null);
          window.history.pushState({}, "", preserveAssistantModeParam(pathForRoute({ view: "chat" })));
          window.dispatchEvent(new PopStateEvent("popstate"));
        }
      }
    } catch {
      setThreadActionError("No pudimos eliminar el hilo.");
    }
  };

  const requestProjectAction = (kind: "rename" | "delete", project: Project) => {
    setProjectActionError(null);
    setProjectRenameValue(kind === "rename" ? project.name : "");
    setProjectAction({ kind, project });
  };

  const runProjectAction = async () => {
    if (!projectAction) return;
    if (projectAction.kind === "rename" && !projectRenameValue.trim()) return;
    setProjectActionBusy(true);
    setProjectActionError(null);
    try {
      const { kind, project } = projectAction;
      if (kind === "rename") {
        await renameProject(project.slug, projectRenameValue.trim());
      } else {
        await deleteProject(project.slug);
        if (simpleMode && project.slug === simpleProjectSlug) selectSimpleProject(GENERAL_PROJECT_SLUG);
        if (simpleMode && expandedProjectSlug === project.slug) setExpandedProjectSlug(null);
      }
      setProjectAction(null);
      setProjectRenameValue("");
      await projectsData.retry();
    } catch (error: unknown) {
      setProjectActionError(error instanceof ApiError ? error.detail : projectAction.kind === "rename" ? "No pudimos renombrar el proyecto." : "No pudimos completar la acción.");
    } finally {
      setProjectActionBusy(false);
    }
  };

  const navigateToProject = (project: Project, destination: "context" | "threads") => {
    if (destination === "context") {
      setOpenTabs((tabs) => tabs.some((tab) => tab.kind === "context" && tab.projectSlug === project.slug) ? tabs : [...tabs, { kind: "context", projectSlug: project.slug }]);
      window.history.pushState({}, "", preserveAssistantModeParam(pathForRoute({ view: "chat", contextProjectSlug: project.slug })));
      window.dispatchEvent(new PopStateEvent("popstate"));
      return;
    }
    const route = { view: "chat" as const, projectSlug: project.slug };
    window.history.pushState({}, "", preserveAssistantModeParam(pathForRoute(route)));
    window.dispatchEvent(new PopStateEvent("popstate"));
  };

  const updateProjectName = (name: string) => {
    setProjectName(name);
    if (!projectSlugEdited) {
      setProjectSlug(name.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase("es-CL").trim().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""));
    }
  };

  const resetProjectForm = () => {
    setProjectName("");
    setProjectSlug("");
    setProjectPurpose("");
    setProjectSlugEdited(false);
    setProjectCreateError(null);
  };

  // S1, S9: a project is a name and a folder. The simple rail asks for the name only,
  // derives the slug from it and sends that name as the purpose the registry requires;
  // the classic administration dialog keeps its three fields.
  const projectDraftSlug = projectSlug.trim();
  const projectDraftName = projectName.trim();
  const projectDraftPurpose = simpleMode ? projectDraftName : projectPurpose.trim();
  const projectDraftValid = Boolean(projectDraftName) && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(projectDraftSlug);

  const submitProject = async () => {
    if (!projectDraftValid || !projectDraftPurpose) return;
    setProjectSubmitting(true);
    setProjectCreateError(null);
    try {
      const { project } = await createProject({ slug: projectDraftSlug, name: projectDraftName, purpose: projectDraftPurpose });
      setCreateProjectOpen(false);
      resetProjectForm();
      setSearch("");
      setExpandedProjectSlug(project.slug);
      // The project the owner just created is the one they want to work in.
      if (simpleMode) selectSimpleProject(project.slug);
      await projectsData.retry();
    } catch (error: unknown) {
      // A similar purpose is an informed-consent gate on the assistant's own tool path.
      // The simple rail exposes no reuse/merge decision (S16), so it says so instead.
      setProjectCreateError(error instanceof ApiError && error.status === 409
        ? "Ya existe un proyecto parecido. Prueba con otro nombre."
        : "No pudimos crear el proyecto. Revisa los datos e inténtalo nuevamente.");
    } finally {
      setProjectSubmitting(false);
    }
  };

  const paneStateClass = `${projectsVisible ? " assistant-workspace--projects-visible" : " assistant-workspace--projects-collapsed"}${contextVisible ? " assistant-workspace--context-visible" : " assistant-workspace--context-collapsed"}`;
  // S6 (T9): the tab bar reaches the simple surface too — the operator's default. Thread
  // tabs are the same workspace tabs in both modes; context and history tabs are classic
  // navigation and stay out of the simple surface.
  const visibleTabs = simpleMode ? openTabs.filter((tab) => tab.kind === "thread") : openTabs;

  return (
    <div
      className={simpleMode ? "assistant-workspace assistant-workspace--simple" : `assistant-workspace${paneStateClass}`}
      data-simple-nav={simpleMode ? (simpleNavOpen ? "open" : "closed") : undefined}
      data-testid="assistant-workspace"
    >
      {simpleMode ? null : <Dialog open={threadDetailOpen} onClose={() => setThreadDetailOpen(false)} title="Detalle del hilo" variant="sheet">
        {threadDetailOpen ? <div className="assistant-workspace__thread-detail-sheet">
          <div className="assistant-workspace__thread-project-row">
            <span>{activeProject?.name ?? (activeProjectSlug === "default" ? "General" : activeProjectSlug ?? "Sin proyecto")}</span>
            <Button variant="tertiary" disabled={projectLocked} onClick={() => { setThreadDetailOpen(false); onChangeProject?.(); }}>Cambiar</Button>
          </div>
          <ThreadContextSections activeProject={activeProject} onOpenFile={setViewerFile} threadId={activeThreadId} filesRefreshKeys={filesRefreshKeys} capabilities={effectiveCapabilities} capabilitiesLoading={effectiveCapabilitiesLoading} capabilitiesError={effectiveCapabilitiesError} attachments={attachments} artifacts={artifacts} contextSections={contextSections} toggleContextSection={toggleContextSection} busyArtifactId={busyArtifactId} artifactError={artifactError} downloadArtifact={downloadArtifact} onRequestDeleteArtifact={setPendingArtifactDelete} mobile />
        </div> : null}
      </Dialog>}
      {simpleMode ? null : <Dialog open={navigationOpen} onClose={() => setNavigationOpen(false)} title="Navegación" variant="sheet">
        <div className="assistant-workspace__navigation-sheet">
          {(role === "admin" || role === "operador") ? <Button variant="primary" onClick={() => { setNavigationOpen(false); onCreateDefaultThread?.(); }}>Nueva conversación</Button> : null}
          <button type="button" className="assistant-workspace__history-trigger" onClick={() => { setNavigationOpen(false); setUserMemoriesOpen(true); }}>Memoria <Icon icon={ChevronRight} size="sm" /></button>
          <button type="button" className="assistant-workspace__history-trigger" onClick={() => { setNavigationOpen(false); navigateToHistory(routeProjectSlug ?? "default"); }}>Historial de conversaciones <Icon icon={ChevronRight} size="sm" /></button>
          <section aria-labelledby="assistant-navigation-workspace-title">
            <h3 id="assistant-navigation-workspace-title">Espacio de trabajo</h3>
            <button type="button" className="assistant-workspace__history-trigger" onClick={() => { setNavigationOpen(false); setProjectSheetOpen(true); }}>Proyectos ({projects.length}) <Icon icon={ChevronRight} size="sm" /></button>
          </section>
        </div>
      </Dialog>}
      <Dialog open={userMemoriesOpen} onClose={() => setUserMemoriesOpen(false)} title="Memoria" variant="sheet">
        {userMemoriesOpen ? <UserMemories projectSlug={memoryProjectSlug} projectName={memoryProjectName} refreshKey={memoryRefreshKey} /> : null}
      </Dialog>
      {simpleMode ? null : <Dialog open={projectSheetOpen} onClose={() => setProjectSheetOpen(false)} title="Proyecto" variant="sheet">
        {projectSheetOpen ? <div className="assistant-workspace__project-sheet">
          <SearchInput aria-label="Buscar proyecto" placeholder="Buscar proyecto" onSearch={setSearch} />
          <div className="assistant-workspace__project-sheet-list" aria-label="Lista de proyectos">
            {projectsData.state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando proyectos" /> : null}
            {projectsData.state === "error" || projectsData.state === "denied" ? <StateMessage tone="danger" role="alert" title="No pudimos cargar los proyectos" /> : null}
            {projectsData.state === "ready" && visibleProjects.length === 0 ? <EmptyState title={projects.length ? "No encontramos proyectos" : "No hay proyectos"} description={projects.length ? "Prueba con otro nombre." : "No hay espacios de proyecto registrados para mostrar."} /> : null}
            {projectsData.state === "ready" ? visibleProjects.map((project) => {
              const selected = selectedProject?.slug === project.slug;
              return <button type="button" key={project.slug} className={`assistant-workspace__project-sheet-option${selected ? " is-selected" : ""}`} aria-pressed={selected} onClick={() => { setExpandedProjectSlug(project.slug); }}>
                <span>{project.name}</span>{selected ? <span aria-label="Seleccionado">✓</span> : null}
              </button>;
            }) : null}
          </div>
          {selectedProject ? <section className="assistant-workspace__project-sheet-details" aria-label={`Opciones de ${selectedProject.name}`}>
            <h3>{selectedProject.name}</h3>
            <button type="button" className="assistant-workspace__history-trigger" onClick={() => { setProjectSheetOpen(false); navigateToProject(selectedProject, "context"); }}>Contexto y archivos <Icon icon={ChevronRight} size="sm" /></button>
            <button type="button" className="assistant-workspace__history-trigger" onClick={() => { setProjectSheetOpen(false); navigateToHistory(selectedProject.slug); }}>Historial de hilos <Icon icon={ChevronRight} size="sm" /></button>
          </section> : null}
          <Button variant="secondary" onClick={() => { setProjectCreateError(null); setCreateProjectOpen(true); }}><Icon icon={Plus} size="sm" />Crear proyecto</Button>
        </div> : null}
      </Dialog>}
      {simpleMode ? null : <Dialog open={projectPickerOpen} onClose={() => setProjectPickerOpen(false)} title="Elegir proyecto" variant="sheet">
        <div className="assistant-workspace__project-picker">
          <button type="button" aria-pressed={activeProjectSlug === "default"} onClick={() => { setProjectPickerOpen(false); onSelectProject?.("default"); }}>General{activeProjectSlug === "default" ? <span aria-label="Seleccionado">✓</span> : null}</button>
          {activeProjects.filter((project) => project.slug !== "default").map((project) => <button type="button" key={project.slug} aria-pressed={activeProjectSlug === project.slug} onClick={() => { setProjectPickerOpen(false); onSelectProject?.(project.slug); }}>{project.name}{activeProjectSlug === project.slug ? <span aria-label="Seleccionado">✓</span> : null}</button>)}
          <Button variant="secondary" onClick={() => { setProjectPickerOpen(false); setProjectCreateError(null); setCreateProjectOpen(true); }}><Icon icon={Plus} size="sm" />Crear proyecto</Button>
        </div>
      </Dialog>}
      {simpleMode && simpleNavOpen ? <button type="button" className="assistant-workspace__scrim" aria-label="Cerrar navegación" onClick={() => setSimpleNavOpen(false)} /> : null}
      {simpleMode ? null : (projectsVisible || contextVisible) ? <button type="button" className="assistant-workspace__scrim" aria-label="Cerrar paneles" onClick={() => { setProjectsVisible(false); setContextVisible(false); }} /> : null}
      {simpleMode ? null : <header className="assistant-workspace__mobile-header" aria-label="Controles del asistente">
        <button type="button" aria-label="Abrir navegación del asistente" aria-haspopup="dialog" onClick={() => setNavigationOpen(true)}><MenuIcon aria-hidden="true" /></button>
        <button type="button" className="assistant-workspace__mobile-project" aria-label={`Elegir proyecto: ${headerProjectName}`} disabled={projectLocked} onClick={() => setProjectPickerOpen(true)}>
          <Icon icon={Folder} size="sm" />
          <span>{headerProjectName}</span>
          <Icon icon={ChevronDown} size="sm" />
        </button>
        <button type="button" aria-label="Detalle del hilo" aria-haspopup="dialog" onClick={() => setThreadDetailOpen(true)}><Info aria-hidden="true" /></button>
      </header>}
      {simpleMode ? <button type="button" className="assistant-workspace__simple-toggle" aria-expanded={simpleNavOpen} aria-controls="assistant-simple-nav" onClick={() => setSimpleNavOpen((open) => !open)}><Icon icon={MessageSquareText} size="sm" /><span>Conversaciones</span></button> : null}
      {simpleMode ? (
        <aside id="assistant-simple-nav" className="assistant-workspace__simple-nav" aria-label="Conversaciones">
          <header className="assistant-workspace__simple-header">
            <div className="assistant-workspace__simple-header-row">
              <h2>Asistente Lumat</h2>
              <button type="button" className="assistant-workspace__pane-toggle assistant-workspace__simple-close" aria-label="Cerrar conversaciones" onClick={() => setSimpleNavOpen(false)}><Icon icon={PanelLeft} /></button>
            </div>
            {/* An archived project accepts no new conversation — only General is revived —,
                so the action is offered as unavailable instead of being sent to be
                rejected. Reading its threads and worktree stays exactly as it is. */}
            <Button
              variant="primary"
              aria-label="Nueva conversación"
              disabled={simpleProjectArchived}
              onClick={() => {
                if (simpleProjectArchived) return;
                if (onCreateProjectThread) onCreateProjectThread(simpleProjectSlug); else onCreateDefaultThread?.();
              }}
            ><Icon icon={MessageSquarePlus} /><span>Nueva conversación</span></Button>
            {simpleProjectArchived ? <p className="assistant-workspace__context-note" role="note"><Badge tone="warning">Archivado</Badge><span>{ARCHIVED_PROJECT_NOTE}</span></p> : null}
          </header>
          <section className="assistant-workspace__simple-thread-section" aria-label="Hilos">
            <h3>Hilos</h3>
            {simpleThreads.state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando conversaciones" /> : null}
            {simpleThreads.state === "error" || simpleThreads.state === "denied" ? <StateMessage tone="danger" role="alert" title={simpleThreads.state === "denied" ? "No tienes permiso para ver estos hilos." : "No pudimos cargar los hilos."} /> : null}
            {simpleThreads.state === "empty" ? <EmptyState title="No hay hilos" description="Las conversaciones de este proyecto aparecerán aquí." /> : null}
            {simpleThreads.threads.length > 0 ? <ul className="assistant-workspace__simple-threads">{simpleThreads.threads.map((thread) => <li key={thread.id} className="assistant-workspace__thread-row"><button type="button" className="assistant-workspace__thread-row-open" aria-current={thread.id === activeThreadId ? "page" : undefined} onClick={() => { setSimpleNavOpen(false); selectSimpleProject(thread.proyecto ?? GENERAL_PROJECT_SLUG); navigateToThread(thread.id, thread.proyecto ?? GENERAL_PROJECT_SLUG); }}><Icon icon={MessageSquareText} size="sm" /><span>{thread.title || "Sin título"}</span></button></li>)}</ul> : null}
            {simpleThreads.state === "error" ? <Button variant="secondary" onClick={() => void loadSimpleThreads(simpleProjectSlug)}>Reintentar</Button> : null}
          </section>
          <section className="assistant-workspace__simple-section assistant-workspace__simple-projects-section" aria-label="Proyectos">
            <header className="assistant-workspace__simple-section-header">
              <h3>Proyectos</h3>
              <Button variant="secondary" onClick={() => { setProjectCreateError(null); setCreateProjectOpen(true); }}><Icon icon={Plus} size="sm" /><span>Nuevo proyecto</span></Button>
            </header>
            {projectsData.state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando proyectos" /> : null}
            {projectsData.state === "error" || projectsData.state === "denied" ? <>
              <StateMessage tone="danger" role="alert" title="No pudimos cargar los proyectos" detail={projectsData.state === "denied" ? "No tienes permiso para verlos." : undefined} />
              {projectsData.state === "error" ? <Button variant="secondary" onClick={projectsData.retry}>Reintentar</Button> : null}
            </> : null}
            {projectsData.state === "ready" && simpleProjects.length === 0 ? <EmptyState title="No hay proyectos" description="Aquí aparecerán tus proyectos." /> : null}
            {simpleProjects.length > 0 ? <ul className="assistant-workspace__simple-projects">{simpleProjects.map((project) => {
              const selected = project.slug === simpleProjectSlug;
              return (
                <li key={project.slug} className="assistant-workspace__simple-project-row">
                  <button type="button" className="assistant-workspace__simple-project" aria-pressed={selected} onClick={() => selectSimpleProject(project.slug)}><Icon icon={Folder} size="sm" /><span>{project.name}</span>{selected ? <Icon icon={Check} size="sm" /> : null}</button>
                  <div className="assistant-workspace__simple-project-actions">
                    <button
                      type="button"
                      className="assistant-workspace__simple-project-chat"
                      aria-label={`Iniciar conversación en ${project.name}`}
                      title={`Iniciar conversación en ${project.name}`}
                      onClick={() => { selectSimpleProject(project.slug); onCreateProjectThread?.(project.slug); }}
                    ><Icon icon={MessageSquarePlus} size="sm" /></button>
                    <Menu
                      label={`Acciones de ${project.name}`}
                      trigger="icon"
                      align="end"
                      items={[
                        { value: "rename", label: "Renombrar", icon: Pencil },
                        { value: "context", label: "Contexto y archivos", icon: FileText },
                        ...(project.slug === "default" ? [] : [{ value: "delete", label: "Eliminar proyecto", icon: Trash2, tone: "danger" as const }]),
                      ]}
                      onSelect={(value) => {
                        if (value === "context") navigateToProject(project, "context");
                        else requestProjectAction(value as "rename" | "delete", project);
                      }}
                    />
                  </div>
                </li>
              );
            })}</ul> : null}
          </section>
          <section className="assistant-workspace__simple-section assistant-workspace__simple-worktree" aria-label="Archivos del proyecto">
            <header className="assistant-workspace__simple-section-header">
              <h3><Icon icon={Folder} size="sm" />{simpleProject?.name ?? "Archivos del proyecto"}</h3>
            </header>
            {projectsData.state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando archivos" /> : null}
            {/* A legacy `default` thread lives in the business-shared space, which has no
                folder (S8): the worktree says so instead of promising one. */}
            {projectsData.state !== "loading" && !simpleProject ? <EmptyState title="Sin carpeta" description="Este espacio no tiene carpeta asociada." /> : null}
            {projectsData.state === "error" || projectsData.state === "denied" ? <StateMessage tone="danger" role="alert" title="No pudimos cargar los archivos del proyecto" /> : null}
            {/* The worktree belongs to the selected project, so it is keyed by it: a slow
                answer for another project cannot paint its files under this one, the
                same guarantee the thread list carries with its project (S6). */}
            {simpleProject ? <ProjectResourcesPanel key={simpleProject.slug} project={simpleProject} expanded variant="files" readOnly={simpleProjectArchived} refreshKey={filesRefreshKeys[simpleProject.slug] ?? 0} onOpenFile={setViewerFile} /> : null}
          </section>
          <button type="button" className="assistant-workspace__simple-link" onClick={() => { setSimpleNavOpen(false); setUserMemoriesOpen(true); }}><Icon icon={BrainCircuit} size="sm" /><span>Memoria</span><Icon icon={ChevronRight} size="sm" /></button>
        </aside>
      ) : null}
      {simpleMode ? null : <aside
        id="assistant-workspace-projects"
        className="assistant-workspace__projects"
        aria-label="Proyectos"
        data-collapsed={!projectsVisible}
      >
        <section className="assistant-workspace__sidebar-header" aria-label="Asistente Lumat">
          <header className="assistant-workspace__pane-header">
            {projectsVisible ? <><h2>Asistente Lumat</h2><button type="button" className="assistant-workspace__pane-toggle" aria-label="Contraer panel de proyectos" aria-expanded="true" aria-controls="assistant-workspace-projects" onClick={() => setProjectsVisible(false)}><Icon icon={PanelLeft} /></button></> : <button type="button" className="assistant-workspace__pane-toggle" aria-label="Expandir panel de proyectos" aria-expanded="false" aria-controls="assistant-workspace-projects" onClick={() => setProjectsVisible(true)}><Icon icon={PanelLeft} /></button>}
          </header>
          {!projectsVisible ? <div className="assistant-workspace__rail-separator" aria-hidden="true" /> : null}
          {(role === "admin" || role === "operador") ? <div className="assistant-workspace__default-actions">
            <Button variant="primary" aria-label="Nueva conversación" title="Nueva conversación" onClick={onCreateDefaultThread}><Icon icon={MessageSquarePlus} /><span>Nueva conversación</span></Button>
            <Button variant="secondary" aria-label="Historial de conversaciones" title="Historial de conversaciones" aria-expanded={defaultHistoryOpen} onClick={() => { const open = !defaultHistoryOpen; setDefaultHistoryOpen(open); if (open) void loadDefaultThreads(); }}><Icon icon={History} /><span>Historial de conversaciones</span></Button>
            {projectsVisible && defaultHistoryOpen ? <div className="assistant-workspace__default-history" aria-label="Hilos predeterminados">
              {defaultThreads.state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando hilos" /> : null}
              {defaultThreads.state === "error" || defaultThreads.state === "denied" ? <StateMessage tone="danger" role="alert" title={defaultThreads.state === "denied" ? "No tienes permiso para ver estos hilos." : "No pudimos cargar los hilos."} /> : null}
              {defaultThreads.state === "empty" ? <EmptyState title="No hay hilos" description="Todavía no hay hilos en el espacio predeterminado." /> : null}
              {defaultThreads.state === "ready" ? <ul>{defaultThreads.threads.map((thread) => <li key={thread.id}><button type="button" onClick={() => navigateToThread(thread.id, "default")}>{thread.title || "Sin título"}</button></li>)}</ul> : null}
              {defaultThreads.state === "error" ? <Button variant="secondary" onClick={() => void loadDefaultThreads()}>Reintentar</Button> : null}
            </div> : null}
          </div> : null}
          {!projectsVisible ? <>
            <div className="assistant-workspace__rail-separator" aria-hidden="true" />
            <nav className="assistant-workspace__rail-actions" aria-label="Navegación del panel de proyectos">
              <button type="button" aria-label="Proyectos" title="Proyectos" onClick={() => setProjectsVisible(true)}><Icon icon={Folder} /></button>
              <button type="button" aria-label="Agentes" title="Agentes" onClick={() => { setAgentsExpanded(true); setProjectsVisible(true); }}><Icon icon={Users} /></button>
            </nav>
            <div className="assistant-workspace__rail-separator" aria-hidden="true" />
          </> : null}
          </section>
        <section className="assistant-workspace__project-section" aria-label="Proyectos" hidden={!projectsVisible}>
          <header className="assistant-workspace__section-header"><h2>Proyectos</h2>
            <div className="assistant-workspace__section-actions">
              <SearchTrigger id="assistant-project-search-trigger" label="Buscar proyectos" expanded={projectSearchOpen} controls="assistant-project-search" onClick={() => setProjectSearchOpen(true)} />
              <Menu label="Acciones de proyectos" trigger="icon" items={[{ value: "create", label: "Nuevo proyecto", icon: Plus }, { value: "manage", label: "Administrar proyectos", icon: SlidersHorizontal }]} onSelect={(value) => { if (value === "create") { setProjectCreateError(null); setCreateProjectOpen(true); } else { window.history.pushState({}, "", pathForRoute({ view: "projects" })); window.dispatchEvent(new PopStateEvent("popstate")); } }} />
            </div>
          </header>
        {projectSearchOpen ? <SearchField id="assistant-project-search" label="Buscar proyectos" clearLabel="Limpiar búsqueda de proyectos" placeholder="Buscar proyecto" value={search} onChange={setSearch} onDismiss={() => setProjectSearchOpen(false)} returnFocusId="assistant-project-search-trigger" /> : null}
        <div className="assistant-workspace__projects-list">
          {projectsData.state === "loading" ? (
            <StateMessage tone="info" role="status" spinner title="Cargando proyectos" />
          ) : projectsData.state === "error" || projectsData.state === "denied" ? (
            <>
              <StateMessage
                tone="danger"
                role="alert"
                title="No pudimos cargar los proyectos"
                detail={projectsData.state === "denied" ? "No tienes permiso para verlos." : undefined}
              />
              {projectsData.state === "error" ? <Button variant="secondary" onClick={projectsData.retry}>Reintentar</Button> : null}
            </>
          ) : projects.length === 0 ? (
            <EmptyState title="No hay proyectos" description="No hay espacios de proyecto registrados para mostrar." />
          ) : visibleProjects.length === 0 ? (
            <EmptyState title="No encontramos proyectos" description="Prueba con otro nombre." />
          ) : (
            visibleProjects.map((project) => {
              const expanded = expandedProjectSlug === project.slug;
              const threadsOpen = historyOpen[project.slug] ?? false;
              const threadsPanelId = `assistant-project-history-${project.slug}`;
              const threadSearchFieldId = `assistant-thread-search-${project.slug}`;
              const threadSearchTriggerId = `assistant-thread-search-trigger-${project.slug}`;
              return (
                  <div className="assistant-workspace__project-card" key={project.slug}>
                  <div className={`assistant-workspace__project-row${expanded ? " is-selected" : ""}`}>
                    <button
                      type="button"
                      className="assistant-workspace__project-select"
                      aria-label={`${expanded ? "Contraer" : "Expandir"} ${project.name}`}
                      aria-expanded={expanded}
                      onClick={() => { setExpandedProjectSlug(expanded ? null : project.slug); }}
                    >
                      <Icon icon={expanded ? ChevronDown : ChevronRight} size="sm" />
                      <Icon icon={Folder} size="sm" />
                      <span>{project.name}</span>
                    </button>
                    <div className="assistant-workspace__project-actions">
                      <button type="button" className="assistant-workspace__project-chat" aria-label={`Iniciar chat en ${project.name}`} title={`Iniciar chat en ${project.name}`} onClick={() => navigateToProject(project, "threads")}><Icon icon={MessageSquarePlus} size="sm" /></button>
                      <Menu label={`Acciones de ${project.name}`} trigger="icon" align="end" items={[{ value: "rename", label: "Renombrar", icon: Pencil }, { value: "context", label: "Contexto y archivos", icon: FileText }, ...(project.slug === "default" ? [] : [{ value: "delete", label: "Eliminar proyecto", icon: Trash2, tone: "danger" as const }])]} onSelect={(value) => { if (value === "context") { navigateToProject(project, "context"); return; } requestProjectAction(value as "rename" | "delete", project); }} />
                    </div>
                  </div>
                  {expanded ? (
                    <div className="assistant-workspace__project-details">
                      <nav aria-label={`Navegación de ${project.name}`}>
                        <div className="assistant-workspace__history-row">
                          <button
                            type="button"
                            className="assistant-workspace__history-trigger"
                            aria-expanded={threadsOpen}
                            aria-controls={threadsPanelId}
                            onClick={() => {
                              const next = !threadsOpen;
                              setHistoryOpen((current) => ({ ...current, [project.slug]: next }));
                              if (next && !projectThreads[project.slug]) void loadProjectThreads(project.slug);
                            }}
                          ><Icon icon={threadsOpen ? ChevronDown : ChevronRight} size="sm" /><Icon icon={History} size="sm" /><span>Historial de hilos</span></button>
                          <SearchTrigger id={threadSearchTriggerId} label={`Buscar hilos de ${project.name}`} expanded={historySearchOpen[project.slug] ?? false} controls={threadSearchFieldId} onClick={() => setHistorySearchOpen((current) => ({ ...current, [project.slug]: true }))} />
                        </div>
                        <div id={threadsPanelId} className="assistant-workspace__project-history" hidden={!threadsOpen}>
                          {threadsOpen && historySearchOpen[project.slug] ? <SearchField id={threadSearchFieldId} label={`Buscar hilos de ${project.name}`} clearLabel={`Limpiar búsqueda de hilos de ${project.name}`} placeholder="Buscar hilo" value={historySearch[project.slug] || ""} onChange={(value) => setHistorySearch((current) => ({ ...current, [project.slug]: value }))} onDismiss={() => setHistorySearchOpen((current) => ({ ...current, [project.slug]: false }))} returnFocusId={threadSearchTriggerId} /> : null}
                          {threadsOpen && projectThreads[project.slug] ? <>
                            {projectThreads[project.slug].state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando hilos" /> : null}
                            {projectThreads[project.slug].state === "error" || projectThreads[project.slug].state === "denied" ? <StateMessage tone="danger" role="alert" title={projectThreads[project.slug].state === "denied" ? "No tienes permiso para ver estos hilos." : "No pudimos cargar los hilos."} /> : null}
                            {projectThreads[project.slug].state === "empty" ? <p className="assistant-workspace__inline-empty">No hay hilos. Este proyecto aún no tiene hilos.</p> : null}
                            {projectThreads[project.slug].state === "ready" ? <GroupedThreadList projectName={project.name} threads={projectThreads[project.slug].threads} search={historySearch[project.slug] || ""} onSearch={(value) => setHistorySearch((current) => ({ ...current, [project.slug]: value }))} showSearchTrigger={false} showSearchField={false} onOpen={(thread) => navigateToThread(thread.id, project.slug)} onThreadAction={(thread, action) => { setThreadActionError(null); if (action === "rename") { setRenameTarget({ id: thread.id, title: thread.title }); setRenameTitle(thread.title ?? ""); } else setDeleteTarget({ id: thread.id, title: thread.title }); }} /> : null}
                            {projectThreads[project.slug].state === "error" ? <Button variant="secondary" onClick={() => void loadProjectThreads(project.slug)}>Reintentar</Button> : null}
                            <a className="assistant-workspace__view-all-history" href={pathForRoute({ view: "chat", historyProjectSlug: project.slug })} onClick={(event) => { event.preventDefault(); navigateToHistory(project.slug); }}>Ver todos los hilos →</a>
                          </> : null}
                        </div>
                      </nav>
                    </div>
                  ) : null}
                </div>
              );
            })
          )}
        </div>
        </section>
        <section className="assistant-workspace__agents" aria-label="Agentes" hidden={!projectsVisible}>
          {(() => {
            const agentTabs = openTabs.filter((tab): tab is Extract<WorkspaceTab, { kind: "thread" }> => tab.kind === "thread");
            return <><header><h3>Agentes <span className="assistant-workspace__agent-count">{agentTabs.length}</span></h3><button type="button" className="assistant-workspace__agents-toggle" aria-label={agentsExpanded ? "Contraer Agentes" : "Expandir Agentes"} aria-expanded={agentsExpanded} onClick={() => setAgentsExpanded((expanded) => !expanded)}><Icon icon={agentsExpanded ? ChevronDown : ChevronRight} size="sm" /></button></header>
          {agentsExpanded ? <>
          {agentTabs.length === 0 ? <p className="assistant-workspace__agents-empty">No hay agentes activos</p> : <ul>{agentTabs.map(({threadId: id}) => {
            const thread = findKnownThread(id);
            const run = activeRuns.runs.find((item) => item.thread_id === id);
            const slug = thread?.proyecto ?? run?.proyecto ?? (id === activeThreadId ? activeProjectSlug : undefined);
            const projectName = slug === "default" ? projects.find((project) => project.slug === slug)?.name ?? "General" : slug ? projects.find((project) => project.slug === slug)?.name ?? slug : "—";
            return <li key={id}><Avatar name="Orquestador" /><div className="assistant-workspace__agent-copy"><strong>Orquestador</strong><span className="assistant-workspace__agent-status"><i aria-hidden="true" />{run ? stageLabel(run.stage) : "Activo"}</span><p>{projectName}</p></div></li>;
          })}</ul>}
          </> : null}</>;
          })()}
        </section>
      </aside>}

      <Dialog open={projectAction !== null} onClose={() => { setProjectAction(null); setProjectActionError(null); setProjectRenameValue(""); }} title={projectAction?.kind === "rename" ? "Renombrar proyecto" : "Eliminar proyecto"} variant="sheet">
        {projectAction?.kind === "delete" ? (
          <ProjectDeletionConfirmation project={projectAction.project} busy={projectActionBusy} error={projectActionError} onConfirm={() => void runProjectAction()} />
        ) : projectAction?.kind === "rename" ? (
          <div className="assistant-workspace__thread-dialog">
            <Input label="Nombre del proyecto" value={projectRenameValue} onChange={(event) => setProjectRenameValue(event.target.value)} autoComplete="off" />
            {projectActionError ? <p role="alert">{projectActionError}</p> : null}
            <Button onClick={() => void runProjectAction()} disabled={projectActionBusy || !projectRenameValue.trim()}>
              {projectActionBusy ? "Procesando…" : "Guardar nombre"}
            </Button>
          </div>
        ) : null}
      </Dialog>
      <Dialog open={createProjectOpen} onClose={() => { setCreateProjectOpen(false); resetProjectForm(); }} title="Crear proyecto" variant="sheet">
        {simpleMode ? <div className="assistant-workspace__thread-dialog">
          {/* S1, S16: creating is organizational, so the simple surface asks for the
              name the owner chose and nothing that configures the project. */}
          <Input label="Nombre" value={projectName} onChange={(event) => updateProjectName(event.target.value)} autoComplete="off" helper="Se creará una carpeta con este nombre." />
          {projectCreateError ? <p role="alert">{projectCreateError}</p> : null}
          <Button onClick={() => void submitProject()} disabled={projectSubmitting || !projectDraftValid}>
            {projectSubmitting ? "Creando…" : "Crear proyecto"}
          </Button>
        </div> : <div className="assistant-workspace__thread-dialog">
          <Input label="Nombre" value={projectName} onChange={(event) => updateProjectName(event.target.value)} autoComplete="off" />
          <Input label="Slug" value={projectSlug} onChange={(event) => { setProjectSlugEdited(true); setProjectSlug(event.target.value); }} autoComplete="off" />
          <Textarea label="Propósito" value={projectPurpose} onChange={(event) => setProjectPurpose(event.target.value)} />
          {projectCreateError ? <p role="alert">{projectCreateError}</p> : null}
          <Button onClick={() => void submitProject()} disabled={projectSubmitting || !projectDraftValid || !projectDraftPurpose}>
            {projectSubmitting ? "Creando…" : "Crear proyecto"}
          </Button>
        </div>}
      </Dialog>

      <section className="assistant-workspace__thread" aria-label="Área del hilo">
        {visibleTabs.length > 0 ? <nav className="assistant-workspace__thread-tabs" aria-label="Pestañas abiertas">
          <div className="assistant-workspace__thread-tab-list">
            {visibleTabs.map((tab) => {
              if (tab.kind === "context") {
                const project = projects.find((item) => item.slug === tab.projectSlug);
                const active = tab.projectSlug === activeContextSlug;
                const label = `Configuración · ${project?.name ?? tab.projectSlug}`;
                return <div className="assistant-workspace__thread-tab" key={`context:${tab.projectSlug}`} data-active={active}>
                  <button type="button" aria-current={active ? "page" : undefined} onClick={() => navigateToTab(tab)}>{label}</button>
                  <Menu label={`Acciones de ${label}`} trigger="icon" items={[{ value: "close", label: "Cerrar pestaña", icon: X }]} onSelect={(value) => { if (value === "close") closeTab(tab); }} />
                </div>;
              }
              if (tab.kind === "history") {
                const project = projects.find((item) => item.slug === tab.projectSlug);
                const label = `Historial · ${project?.name ?? tab.projectSlug}`;
                return <div className="assistant-workspace__thread-tab" key={`history:${tab.projectSlug}`} data-active={tab.projectSlug === activeHistorySlug}>
                  <button type="button" aria-current={tab.projectSlug === activeHistorySlug ? "page" : undefined} onClick={() => navigateToTab(tab)}>{label}</button>
                  <Menu label={`Acciones de ${label}`} trigger="icon" items={[{ value: "close", label: "Cerrar pestaña", icon: X }]} onSelect={(value) => { if (value === "close") closeTab(tab); }} />
                </div>;
              }
              const id = tab.threadId;
              const thread = findKnownThread(id);
              const label = threadTitles[id] ?? thread?.title ?? "Sin título";
              return <div className="assistant-workspace__thread-tab" key={id} data-active={id === activeThreadId}>
                <button type="button" className="assistant-workspace__thread-tab-select" aria-current={id === activeThreadId ? "page" : undefined} onClick={() => navigateToTab(tab)}>
                  {label}
                </button>
                {/* Select and close are always-present buttons so both stay reachable
                    by keyboard and touch, never hover-revealed (S6). */}
                <button
                  type="button"
                  className="assistant-workspace__thread-tab-close"
                  aria-label={`Cerrar pestaña ${label}`}
                  title={`Cerrar pestaña ${label}`}
                  onClick={() => closeTab(tab)}
                ><Icon icon={X} size="sm" /></button>
                {simpleMode ? null : <Menu
                  label={`Acciones de ${thread?.title || "hilo"}`}
                  trigger="icon"
                  items={[{ value: "rename", label: "Renombrar", icon: Pencil }, { value: "export", label: "Exportar conversación", icon: Download }, { value: "close", label: "Cerrar pestaña", icon: X }, { value: "delete", label: "Eliminar hilo", icon: Trash2, tone: "danger" }]}
                  onSelect={(value) => {
                    setThreadActionError(null);
                    if (value === "rename") { setRenameTarget({ id, title: thread?.title ?? null }); setRenameTitle(thread?.title ?? ""); }
                    else if (value === "export") void exportThread(id);
                    else if (value === "close") closeTab(tab);
                    else setDeleteTarget({ id, title: thread?.title ?? null });
                  }}
                />}
              </div>;
            })}
          </div>
          <Button variant="tertiary" aria-label="Crear nuevo hilo" title="Crear nuevo hilo" onClick={onCreateThread}>
            <Icon icon={Plus} />
          </Button>
        </nav> : null}
        {threadListError ? <StateMessage tone="danger" role="alert" title={threadListError} /> : null}
        {threadActionError ? <StateMessage tone="danger" role="alert" title={threadActionError} /> : null}
        <Dialog open={renameTarget !== null} onClose={() => setRenameTarget(null)} title="Renombrar hilo">
          <div className="assistant-workspace__thread-dialog">
            <label htmlFor="workspace-thread-title">Nombre del hilo</label>
            <input id="workspace-thread-title" value={renameTitle} onChange={(event) => setRenameTitle(event.target.value)} />
            <Button onClick={() => void renameThread()} disabled={!renameTitle.trim()}>Guardar nombre</Button>
          </div>
        </Dialog>
        <Dialog open={deleteTarget !== null} onClose={() => setDeleteTarget(null)} title="Eliminar hilo">
          <div className="assistant-workspace__thread-dialog">
            <p>¿Eliminar “{deleteTarget?.title || "Sin título"}”? Esta acción no se puede deshacer.</p>
            <Button onClick={() => void deleteThread()}>Eliminar hilo</Button>
          </div>
        </Dialog>
        <Dialog open={pendingArtifactDelete !== null} onClose={() => setPendingArtifactDelete(null)} title="Eliminar artefacto">
          <div className="assistant-workspace__thread-dialog">
            <p>¿Eliminar “{pendingArtifactDelete?.filename}”? Se borrarán todas sus versiones. Esta acción no se puede deshacer.</p>
            <Button variant="danger" onClick={() => void confirmDeleteArtifact()}>Eliminar artefacto</Button>
          </div>
        </Dialog>
        {activeContextSlug ? <ProjectsPage projectSlug={activeContextSlug} role={role} onOpenChat={() => closeTab({ kind: "context", projectSlug: activeContextSlug })} onOpenThread={(threadId, slug) => navigateToThread(threadId, slug)} onOpenHistory={navigateToHistory} embedded /> : activeHistorySlug ? <ProjectHistory projectSlug={activeHistorySlug} projectName={projects.find((item) => item.slug === activeHistorySlug)?.name ?? activeHistorySlug} history={projectThreads[activeHistorySlug]} search={historySearch[activeHistorySlug] || ""} onSearch={(value) => setHistorySearch((current) => ({ ...current, [activeHistorySlug]: value }))} onOpen={(thread) => navigateToThread(thread.id, activeHistorySlug)} onThreadAction={(thread, action) => { setThreadActionError(null); if (action === "rename") { setRenameTarget({ id: thread.id, title: thread.title }); setRenameTitle(thread.title ?? ""); } else setDeleteTarget({ id: thread.id, title: thread.title }); }} onRetry={() => void loadProjectThreads(activeHistorySlug, 50)} /> : children}
      </section>

      {simpleMode ? null : <aside
        id="assistant-workspace-context"
        className="assistant-workspace__context"
        aria-label="Contexto del hilo"
        data-collapsed={!contextVisible}
      >
        <header className="assistant-workspace__pane-header assistant-workspace__context-header">
          <div className="assistant-workspace__context-title"><div><h2>Detalle del hilo</h2><p>{threadTitles[activeThreadId ?? 0] ?? activeThread?.title ?? "Sin título"}</p></div></div>
          <button type="button" className="assistant-workspace__pane-toggle" aria-label={contextVisible ? "Cerrar panel del hilo" : "Abrir panel del hilo"} aria-expanded={contextVisible} aria-controls="assistant-workspace-context" onClick={() => setContextVisible((visible) => !visible)}><Icon icon={PanelRight} /></button>
        </header>
        {contextVisible ? <>
        <Tabs
          ariaLabel="Panel del hilo"
          tabs={[{ id: "context", label: "Contexto" }]}
        >
          {() => <ThreadContextSections activeProject={activeProject} projects={projects} activeProjectSlug={activeProjectSlug} projectLocked={threadStarted} onSelectProject={onSelectProject} resourcesSummary={resourcesSummary} onResourcesSummary={setResourcesSummary} onOpenFile={setViewerFile} threadId={activeThreadId} filesRefreshKeys={filesRefreshKeys} capabilities={effectiveCapabilities} capabilitiesLoading={effectiveCapabilitiesLoading} capabilitiesError={effectiveCapabilitiesError} attachments={attachments} artifacts={artifacts} contextSections={contextSections} toggleContextSection={toggleContextSection} busyArtifactId={busyArtifactId} artifactError={artifactError} downloadArtifact={downloadArtifact} onRequestDeleteArtifact={setPendingArtifactDelete} />}
        </Tabs>
        </> : null}
      </aside>}
      <FileViewer source={viewerFile} onClose={() => setViewerFile(null)} />
    </div>
  );
}

function ProjectHistory({ projectSlug, projectName, history, search, onSearch, onOpen, onThreadAction, onRetry }: { projectSlug: string; projectName: string; history?: { state: "loading" | "ready" | "empty" | "error" | "denied"; threads: InternalChatThreadSummary[] }; search: string; onSearch: (value: string) => void; onOpen: (thread: InternalChatThreadSummary) => void; onThreadAction: (thread: InternalChatThreadSummary, action: "rename" | "delete") => void; onRetry: () => void }) {
  const [searchOpen, setSearchOpen] = useState(false);
  return <section className="assistant-workspace__full-history" aria-label={`Historial de ${projectName}`} data-project={projectSlug}>
    <PageFrame title={`Historial · ${projectName}`}>
      <Card title="Hilos" className="assistant-workspace__history-card">
    {!history || history.state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando hilos" /> : null}
    {history?.state === "error" || history?.state === "denied" ? <><StateMessage tone="danger" role="alert" title={history.state === "denied" ? "No tienes permiso para ver estos hilos." : "No pudimos cargar los hilos."} /><Button variant="secondary" onClick={onRetry}>Reintentar</Button></> : null}
    {history?.state === "empty" ? <EmptyState title="No hay hilos" description="Este proyecto aún no tiene hilos." /> : null}
    {history?.state === "ready" ? <GroupedThreadList projectName={projectName} projectSlug={projectSlug} threads={history.threads} search={search} onSearch={onSearch} onOpen={onOpen} onThreadAction={onThreadAction} paginate searchOpen={searchOpen} onOpenSearch={() => setSearchOpen(true)} onDismissSearch={() => setSearchOpen(false)} searchTriggerId={`assistant-history-search-trigger-${projectSlug}`} searchFieldId={`assistant-history-search-${projectSlug}`} /> : null}
      </Card>
    </PageFrame>
  </section>;
}

function GroupedThreadList({ projectName, projectSlug, threads, search, onSearch, onOpen, onThreadAction, paginate = false, searchOpen = false, onOpenSearch, onDismissSearch, searchTriggerId = "assistant-thread-search-trigger", searchFieldId = "assistant-thread-search", showSearchTrigger = true, showSearchField = true }: { projectName: string; projectSlug?: string; threads: InternalChatThreadSummary[]; search: string; onSearch: (value: string) => void; onOpen: (thread: InternalChatThreadSummary) => void; onThreadAction: (thread: InternalChatThreadSummary, action: "rename" | "delete") => void; paginate?: boolean; searchOpen?: boolean; onOpenSearch?: () => void; onDismissSearch?: () => void; searchTriggerId?: string; searchFieldId?: string; showSearchTrigger?: boolean; showSearchField?: boolean }) {
  const [page, setPage] = useState(1);
  useEffect(() => setPage(1), [projectSlug, search]);
  const label = `Buscar hilos de ${projectName}`;
  const filtered = threads
    .filter((thread) => (thread.title || "Sin título").toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()))
    .sort((a, b) => activityTime(b) - activityTime(a));
  const pageSize = 20;
  const pageCount = Math.ceil(filtered.length / pageSize);
  const pageThreads = paginate ? filtered.slice((page - 1) * pageSize, page * pageSize) : filtered;
  const groups = groupThreadsByDate(pageThreads);
  return <>
    {showSearchTrigger ? <div className="assistant-workspace__thread-search-row"><SearchTrigger id={searchTriggerId} label={label} expanded={searchOpen} controls={searchFieldId} onClick={() => onOpenSearch?.()} /></div> : null}
    {showSearchField && searchOpen ? <SearchField id={searchFieldId} label={label} clearLabel={`Limpiar búsqueda de hilos de ${projectName}`} placeholder="Buscar hilo" value={search} onChange={onSearch} onDismiss={() => onDismissSearch?.()} returnFocusId={searchTriggerId} /> : null}
      {groups.length ? <div className="assistant-workspace__thread-date-groups">{groups.map((group) => <section key={group.label} aria-label={group.label}>
      <h4>{group.label}</h4>
      <ul>{group.threads.map((thread) => <li key={thread.id} className="assistant-workspace__thread-row"><button type="button" className="assistant-workspace__thread-row-open" onClick={() => onOpen(thread)}><Icon icon={MessageSquareText} size="sm" /><span>{thread.title || "Sin título"}</span></button><Menu label={`Acciones de ${thread.title || "hilo"}`} trigger="icon" items={[{ value: "rename", label: "Renombrar", icon: Pencil }, { value: "delete", label: "Eliminar hilo", icon: Trash2, tone: "danger" }]} onSelect={(value) => onThreadAction(thread, value as "rename" | "delete")} /></li>)}</ul>
      </section>)}</div> : <p className="assistant-workspace__inline-empty">No encontramos hilos. Prueba con otro nombre.</p>}
     {paginate && pageCount > 1 ? <nav className="assistant-workspace__history-pagination" aria-label={`Paginación del historial de ${projectName}`}>
       <Button variant="secondary" aria-label="Página anterior" disabled={page === 1} onClick={() => setPage((current) => current - 1)}>Anterior</Button>
       <span aria-live="polite">Página {page} de {pageCount}</span>
       <Button variant="secondary" aria-label="Página siguiente" disabled={page === pageCount} onClick={() => setPage((current) => current + 1)}>Siguiente</Button>
     </nav> : null}
   </>;
}

function activityTime(thread: InternalChatThreadSummary): number {
  const value = thread.updated_at || thread.created_at;
  const time = value ? new Date(value).getTime() : Number.NEGATIVE_INFINITY;
  return Number.isNaN(time) ? Number.NEGATIVE_INFINITY : time;
}

/** One artifact in the thread: the current version inline, the older versions behind a
 * collapsed history (S5). Opening a revision only reads it; it never changes what the thread shows. */
function ArtifactRows({ artifact, busy, onOpenFile, downloadArtifact, onRequestDelete }: { artifact: AssistantArtifact; busy: boolean; onOpenFile?: (source: ViewerSource) => void; downloadArtifact: (artifact: AssistantArtifact) => Promise<void>; onRequestDelete?: (artifact: AssistantArtifact) => void }) {
  const [historyOpen, setHistoryOpen] = useState(false);
  const currentVersion = artifact.version ?? 1;
  // A payload from before migration 061 has no chain; it is a single revision, never a crash.
  const revisions = (artifact.versions ?? [{ version: currentVersion, id: artifact.id, size: artifact.size, created_at: artifact.created_at }])
    .slice()
    .sort((left, right) => right.version - left.version);
  const openCurrent = () => onOpenFile?.({ url: assistantArtifactContentUrl(artifact.thread_id, artifact.id), filename: artifact.filename, contentType: artifact.content_type });
  const openRevision = (version: number, id: number) => onOpenFile?.({
    url: assistantArtifactContentUrl(artifact.thread_id, id, version === currentVersion ? undefined : version),
    filename: artifact.filename,
    contentType: artifact.content_type,
  });
  return <>
    <li className="assistant-workspace__file-item" draggable onDragStart={(event) => { event.dataTransfer.setData("application/x-lumat-thread-reference", JSON.stringify({ kind: "artifact", id: artifact.id, filename: artifact.filename })); event.dataTransfer.effectAllowed = "copy"; }}>
      <button type="button" className="assistant-workspace__file-row" aria-label={`Abrir ${artifact.filename}`} title={`Abrir ${artifact.filename}`} disabled={busy} onClick={openCurrent}>
        <span className={`assistant-workspace__file-tile assistant-workspace__file-tile--${fileTone(artifact.filename)}`}><Icon icon={assistantFileIcon(artifact.filename, artifact.content_type)} size="md" /></span>
        <span className="assistant-workspace__file-copy"><strong>{artifact.filename}</strong><small>{fileTypeLabel(artifact.filename, artifact.content_type)} · Generado en este hilo</small></span>
        {currentVersion > 1 ? <Badge tone="neutral" className="assistant-workspace__artifact-version">{`v${currentVersion}`}</Badge> : null}
      </button>
      {revisions.length > 1 ? <button type="button" className="assistant-workspace__artifact-history-toggle" aria-label={`Historial de ${artifact.filename}`} aria-expanded={historyOpen} title={`Historial de ${artifact.filename}`} onClick={() => setHistoryOpen((open) => !open)}><Icon icon={History} size="sm" /></button> : null}
      <Menu label={`Acciones de ${artifact.filename}`} trigger="icon" align="end" disabled={busy} items={[{ value: "open", label: "Abrir", icon: ExternalLink }, { value: "download", label: "Descargar", icon: Download }, { value: "delete", label: "Eliminar", icon: Trash2, tone: "danger" }]} onSelect={(value) => { if (value === "download") void downloadArtifact(artifact); else if (value === "delete") onRequestDelete?.(artifact); else openCurrent(); }} />
    </li>
    {historyOpen && revisions.length > 1 ? <li className="assistant-workspace__artifact-history"><ul aria-label={`Versiones de ${artifact.filename}`}>{revisions.map((revision) => <li key={revision.id}><button type="button" className="assistant-workspace__artifact-history-row" aria-label={`Abrir versión ${revision.version} de ${artifact.filename}`} onClick={() => openRevision(revision.version, revision.id)}><span>{`v${revision.version}`}</span><span>{revision.version === currentVersion ? "Versión vigente" : fileBytesLabel(revision.size)}</span></button></li>)}</ul></li> : null}
  </>;
}

function ThreadContextSections({ activeProject, projects = [], activeProjectSlug, projectLocked = false, onSelectProject, resourcesSummary, onResourcesSummary, onOpenFile, threadId, filesRefreshKeys = {}, capabilities, capabilitiesLoading, capabilitiesError, attachments, artifacts, contextSections, toggleContextSection, busyArtifactId, artifactError, downloadArtifact, onRequestDeleteArtifact, mobile = false }: { activeProject?: Project; projects?: Project[]; activeProjectSlug?: string; projectLocked?: boolean; onSelectProject?: (slug: string) => void; resourcesSummary?: string; onResourcesSummary?: (summary: string) => void; onOpenFile?: (source: ViewerSource) => void; threadId?: number; filesRefreshKeys?: Record<string, number>; capabilities?: AssistantCapabilities | null; capabilitiesLoading: boolean; capabilitiesError: boolean; attachments: AssistantAttachment[]; artifacts: AssistantArtifact[]; contextSections: Record<string, boolean>; toggleContextSection: (id: string) => void; busyArtifactId: number | null; artifactError: string | null; downloadArtifact: (artifact: AssistantArtifact) => Promise<void>; onRequestDeleteArtifact?: (artifact: AssistantArtifact) => void; mobile?: boolean }) {
  const threadNote = "Los adjuntos y resultados pertenecen a este hilo.";
  return <div className={mobile ? "assistant-workspace__thread-detail-sections" : "assistant-workspace__context-content"}>
    <ContextSection id={mobile ? "mobile-project" : "project"} title={mobile ? "Contexto del proyecto" : "Proyecto"} icon={Folder} summary={activeProject ? activeProject.name : "General / Sin proyecto"} collapsedContent={mobile ? undefined : <ContextProjectPicker mode="static" projects={projects} activeSlug={activeProjectSlug} activeName={activeProject?.name} project={activeProject} onExpand={() => toggleContextSection("project")} />} expanded={contextSections.project ?? true} onToggle={() => toggleContextSection("project")}>
      {mobile ? (activeProject ? <div className="assistant-workspace__context-box"><div className="assistant-workspace__project-summary"><Icon icon={Folder} size="sm" /><strong>{activeProject.name}</strong><Badge tone={projectStatusTone(activeProject.status)}>{projectStatusLabel(activeProject.status)}</Badge></div><p>{activeProject.purpose}</p></div> : <EmptyState title="Elige un proyecto" description="Selecciona un proyecto para ver su contexto." />) : <ContextProjectPicker projects={projects} activeSlug={activeProjectSlug} activeName={activeProject?.name} locked={projectLocked} project={activeProject} onSelect={onSelectProject} />}
    </ContextSection>
    <ContextSection id={mobile ? "mobile-resources" : "resources"} title="Recursos del proyecto" icon={Share2} summary={resourcesSummary} expanded={contextSections.resources ?? false} onToggle={() => toggleContextSection("resources")}><ProjectResourcesPanel project={activeProject} threadId={threadId} expanded={contextSections.resources ?? false} refreshKey={activeProject ? filesRefreshKeys[activeProject.slug] ?? 0 : 0} onSummary={onResourcesSummary} onOpenFile={onOpenFile} /></ContextSection>
    <ContextSection id={mobile ? "mobile-attachments" : "attachments"} title="Archivos del hilo" icon={Paperclip} count={attachments.length} subtitle={threadNote} summary={threadNote} expanded={contextSections.attachments ?? false} onToggle={() => toggleContextSection("attachments")}>
      {attachments.length ? <ul className="assistant-workspace__file-list">{attachments.map((attachment) => <li key={attachment.id} className="assistant-workspace__file-item" draggable onDragStart={(event) => { event.dataTransfer.setData("application/x-lumat-thread-reference", JSON.stringify({ kind: "attachment", id: attachment.id, filename: attachment.filename })); event.dataTransfer.effectAllowed = "copy"; }}><button type="button" className="assistant-workspace__file-row" aria-label={`Abrir ${attachment.filename}`} title={`Abrir ${attachment.filename}`} onClick={() => onOpenFile?.({ url: threadAttachmentContentUrl(attachment.thread_id, attachment.id), filename: attachment.filename, contentType: attachment.content_type })}><span className={`assistant-workspace__file-tile assistant-workspace__file-tile--${fileTone(attachment.filename)}`}><Icon icon={assistantFileIcon(attachment.filename, attachment.content_type)} size="md" /></span><span className="assistant-workspace__file-copy"><strong>{attachment.filename}</strong><small>{fileTypeLabel(attachment.filename, attachment.content_type)} · Adjunto a este hilo</small></span></button><Menu label={`Acciones de ${attachment.filename}`} trigger="icon" align="end" items={[{ value: "open", label: "Abrir", icon: ExternalLink }, { value: "download", label: "Descargar", icon: Download }]} onSelect={(value) => { const url = threadAttachmentContentUrl(attachment.thread_id, attachment.id); if (value === "download") downloadUrl(url, attachment.filename); else onOpenFile?.({ url, filename: attachment.filename, contentType: attachment.content_type }); }} /></li>)}</ul> : <div className="assistant-workspace__context-box assistant-workspace__context-box--empty"><Icon icon={Paperclip} size="sm" />Aún no hay archivos adjuntos.</div>}
    </ContextSection>
    <ContextSection id={mobile ? "mobile-artifacts" : "artifacts"} title="Artefactos del hilo" icon={FileText} count={artifacts.length} summary="Aquí aparecerán los archivos generados." expanded={contextSections.artifacts ?? false} onToggle={() => toggleContextSection("artifacts")}>
      {artifacts.length ? <ul className="assistant-workspace__file-list">{artifacts.map((artifact) => <ArtifactRows key={artifact.id} artifact={artifact} busy={busyArtifactId === artifact.id} onOpenFile={onOpenFile} downloadArtifact={downloadArtifact} onRequestDelete={onRequestDeleteArtifact} />)}</ul> : <div className="assistant-workspace__context-box">Aquí aparecerán los archivos generados.</div>}
      {artifactError ? <StateMessage tone="danger" role="alert" title={artifactError} /> : null}
    </ContextSection>
    <ContextSection id={mobile ? "mobile-capabilities" : "capabilities"} title="Capacidades del asistente" icon={BrainCircuit} count={capabilities ? undefined : "Sin datos"} subtitle="Información de solo lectura." expanded={contextSections.capabilities ?? false} onToggle={() => toggleContextSection("capabilities")}>
      {capabilitiesLoading ? <StateMessage tone="info" role="status" spinner title="Cargando capacidades" /> : capabilitiesError ? <StateMessage tone="danger" role="alert" title="No pudimos cargar las capacidades del asistente" /> : capabilities ? <div className="assistant-workspace__capability-card"><div className="assistant-workspace__capability-row"><Icon icon={Wrench} size="md" /><span className="assistant-workspace__capability-copy"><strong>Herramientas</strong><small>{availableLabel(capabilities.tools?.length ?? 0)}</small></span></div><div className="assistant-workspace__capability-row"><Icon icon={BookOpen} size="md" /><span className="assistant-workspace__capability-copy"><strong>Base de conocimiento</strong><small className={capabilities.kb_available ? "assistant-workspace__capability-state is-available" : "assistant-workspace__capability-state"}>{capabilities.kb_available ? "Disponible" : "No disponible"}</small></span></div></div> : <div className="assistant-workspace__context-box">Sin información disponible.</div>}
    </ContextSection>
  </div>;
}

interface ContextProjectOption { slug: string; name: string }

/** The reference's project selector: a disclosure trigger with a searchable
 *  list, the current choice tinted and checked, and the hint that explains what
 *  the choice means. A thread locks its project on the first message, so a
 *  locked thread shows the same trigger as plain information instead of a
 *  control that would quietly refuse the change. */
function ContextProjectPicker({ projects, activeSlug, activeName, project, mode = "interactive", locked = false, onExpand, onSelect }: { projects: Project[]; activeSlug?: string; activeName?: string; project?: Project; mode?: "interactive" | "static"; locked?: boolean; onExpand?: () => void; onSelect?: (slug: string) => void }) {
  const [opened, setOpened] = useState(false);
  const [query, setQuery] = useState("");
  const general: ContextProjectOption = { slug: "default", name: "General / Sin proyecto" };
  const currentSlug = activeSlug ?? "default";
  const currentName = currentSlug === "default" ? general.name : activeName ?? currentSlug;
  const options = [general, ...projects.filter((item) => item.slug !== "default" && item.status === "active").map((item) => ({ slug: item.slug, name: item.name }))]
    .filter((option) => option.name.toLocaleLowerCase("es-CL").includes(query.toLocaleLowerCase("es-CL")));
  const trigger = <><Icon icon={Folder} size="sm" /><span className="assistant-workspace__context-project-name">{currentName}</span><Icon icon={ChevronDown} size="sm" /></>;
  const projectMeta = project ? <div className="assistant-workspace__context-project-purpose"><Badge tone={projectStatusTone(project.status)} className="badge--sm">{projectStatusLabel(project.status)}</Badge><p>{project.purpose}</p></div> : null;

  if (mode === "static") {
    // Closed: just the name. The dropdown chevron is gone (this opens the section, not a menu),
    // and the badge/description live only in the open state.
    return <div className="assistant-workspace__context-project" data-static="true">
      <button type="button" className="assistant-workspace__context-project-trigger" aria-expanded={false} aria-label={`Ver proyectos. Actual: ${currentName}`} onClick={() => onExpand?.()}><Icon icon={Folder} size="sm" /><span className="assistant-workspace__context-project-name">{currentName}</span></button>
    </div>;
  }

  if (locked) {
    // Open and fixed: the lock icon is the "fixed" signal; the description and a small badge
    // replace the explanatory legend.
    return <div className="assistant-workspace__context-project" data-locked="true">
      <p className="assistant-workspace__context-project-trigger"><Icon icon={Folder} size="sm" /><span className="assistant-workspace__context-project-name">{currentName}</span><Icon icon={Lock} size="sm" /></p>
      {projectMeta}
    </div>;
  }

  const choose = (slug: string, element: HTMLElement) => {
    onSelect?.(slug);
    (element.closest("[popover]") as (HTMLElement & { hidePopover?: () => void }) | null)?.hidePopover?.();
  };

  return <div className="assistant-workspace__context-project" onClick={(event) => { if ((event.target as HTMLElement).closest(".popover__trigger")) setOpened(true); }}>
    <Popover title="Elegir proyecto" triggerLabel={`Cambiar proyecto: ${currentName}`} trigger={trigger} hideTitle>
      {opened ? <>
        <SearchInput onSearch={setQuery} delay={0} placeholder="Buscar proyecto…" aria-label="Buscar proyecto" />
        {options.length
          ? <ul className="assistant-workspace__context-project-options" aria-label="Proyectos disponibles">{options.map((option) => {
            const selected = option.slug === currentSlug;
            return <li key={option.slug}><button type="button" className={`assistant-workspace__context-project-option${selected ? " is-selected" : ""}`} aria-pressed={selected} onClick={(event) => choose(option.slug, event.currentTarget)}><Icon icon={Folder} size="sm" /><span>{option.name}</span>{selected ? <Icon icon={Check} size="sm" /> : null}</button></li>;
          })}</ul>
          : <p className="assistant-workspace__context-project-empty" role="status">No encontramos proyectos</p>}
      </> : null}
      <p className="assistant-workspace__context-project-hint">El proyecto define el contexto de este hilo.</p>
    </Popover>
    {projectMeta}
  </div>;
}

function ContextSection({ id, title, icon, count, subtitle, summary, collapsedContent, readOnly = false, expanded = false, onToggle, children }: { id: string; title: string; icon: typeof Folder; count?: number | string; subtitle?: ReactNode; summary?: ReactNode; collapsedContent?: ReactNode; readOnly?: boolean; expanded?: boolean; onToggle: (id: string) => void; children: ReactNode }) {
  const panelId = `assistant-context-${id}`;
  // The secondary line carries the section's subtitle while it is open and its
  // one-line summary (or empty copy) while it is closed, so a collapsed section
  // still says something useful instead of only a count.
  const secondary = expanded ? subtitle : (collapsedContent ? undefined : summary);
  return <section className="assistant-workspace__context-section">
    <button type="button" className="assistant-workspace__context-row" aria-expanded={expanded} aria-controls={panelId} onClick={() => onToggle(id)}>
      <Icon icon={icon} size="sm" /><span>{title}</span>{count !== undefined ? <span className="assistant-workspace__context-count">{count}</span> : null}{readOnly ? <Icon icon={Lock} size="sm" className="assistant-workspace__context-lock" /> : null}<Icon icon={expanded ? ChevronDown : ChevronRight} size="sm" />
    </button>
    {!expanded && collapsedContent ? <div className="assistant-workspace__context-collapsed">{collapsedContent}</div> : null}
    {secondary ? <p className="assistant-workspace__context-secondary">{secondary}</p> : null}
    <div id={panelId} className="assistant-workspace__context-section-content" hidden={!expanded}>{children}</div>
  </section>;
}

function availableLabel(count: number): string {
  return `${count} ${count === 1 ? "disponible" : "disponibles"}`;
}

function fileTypeLabel(filename: string, contentType?: string | null): string {
  return contentType?.split("/").at(-1)?.toLocaleUpperCase("es-CL")
    ?? filename.split(".").pop()?.toLocaleUpperCase("es-CL")
    ?? "Archivo";
}

/** A revision's weight, so the history says something about each version. */
function fileBytesLabel(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${Math.round(size / 1024)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function downloadUrl(url: string, filename: string): void {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
}

function fileTone(filename: string): "pdf" | "sheet" | "document" | "neutral" {
  const extension = filename.split(".").pop()?.toLocaleLowerCase("en-US");
  if (extension === "pdf") return "pdf";
  if (["xlsx", "xls", "csv"].includes(extension ?? "")) return "sheet";
  if (["doc", "docx", "md", "markdown", "txt"].includes(extension ?? "")) return "document";
  return "neutral";
}
