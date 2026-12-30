import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { ReactNode } from 'react';
import { getChatThread, listActiveRuns } from '../../api';
import type { ActiveRun, PanelNotification } from '../../types';
import type { User } from '../../types';
import type { PanelView } from './PanelShell';
import { PanelShell, isAdminOnlyView } from './PanelShell';
import { isDetailRoute, notificationDestination, parsePanelPath, pathForRoute, type PanelRoute } from './panelRoutes';
import { preserveAssistantModeParam } from './assistantTabs';
import { canOpen, defaultViewForRole } from './panelAccess';
import { Dashboard } from '../pages/Dashboard';
import { ClientesList, type ClientesListContext } from '../pages/ClientesList';
import { ClientFicha } from '../pages/ClientFicha';
import { ConversationsList, type ConversationsQueueContext } from '../pages/ConversationsList';
import { ConversationThread } from '../pages/ConversationThread';
import { KbList } from '../pages/KbList';
import { KbDocumentDetail } from '../pages/KbDocumentDetail';
import { AppointmentDetail } from '../pages/AppointmentDetail';
import { Settings } from '../pages/Settings';
import { NotificationCenter } from '../pages/NotificationCenter';
import { PushSettings } from '../pages/PushSettings';
import { AgentChat } from '../pages/AgentChat';
import { AgendaPage } from '../pages/AgendaPage';
import { TechnicianAgenda } from '../pages/TechnicianAgenda';
import { AutomationRecipesPage } from '../pages/AutomationRecipesPage';
import { AdvancedDashboard } from '../pages/AdvancedDashboard';
import { ChatbotMetrics } from '../pages/ChatbotMetrics';
import { UserManagement } from '../pages/UserManagement';
import { ProjectsPage } from '../pages/ProjectsPage';
import { SelfProfile } from '../pages/SelfProfile';
import { UserFicha } from '../pages/UserFicha';
import { useToast } from '../primitives/Toast';
import { assistantRunKey, decideAssistantRunAlerts, disappearedAssistantRuns, type AssistantRunOutcome } from './assistantRunAlerts';
import { useNotifications } from '../../hooks/useNotifications';

const ACTIVE_RUN_POLL_INTERVAL_MS = 5_000;
// A run can start while the shell is idle — a message sent from a background tab, or an approval
// clicked in another thread. Stopping the poll at an empty snapshot would miss that run's ending,
// so an idle panel keeps a slow heartbeat instead of going silent.
const IDLE_RUN_POLL_INTERVAL_MS = 20_000;

function runOutcome(run: ActiveRun, result: Awaited<ReturnType<typeof getChatThread>>): AssistantRunOutcome {
  const executionStatus = result.thread.assistant_state?.execution_status;
  if (executionStatus === 'failed') return 'failed';
  if (executionStatus === 'completed') return 'completed';
  if (executionStatus === 'cancelled') return 'cancelled';
  const runMessages = result.messages.filter((message) => message.assistant_metadata?.run_id === run.run_id);
  if (runMessages.some((message) => message.status === 'failed')) return 'failed';
  if (runMessages.some((message) => message.status === 'cancelled')) return 'cancelled';
  if (runMessages.some((message) => message.author === 'agent' && message.status === 'processed')) return 'completed';
  return 'unknown';
}

/** Top-level SPA views. Client ficha and conversation thread are drill-downs
 * rendered from list views, not top-level nav, so they do not appear here. */
export type View = PanelView;

/** A role can only open the destinations its surface allows (S1/D1). Anything
 *  else — a hand-edited URL, a stale bookmark — falls back to the role's
 *  landing view, so no role ever renders a page it cannot use. */
function routeForRole(route: PanelRoute, role: User['role']): PanelRoute {
  const allowed = canOpen(role, route.view) && (role === 'admin' || !isAdminOnlyView(route.view));
  return allowed ? route : { view: defaultViewForRole(role) };
}

/** The queue only sits beside the thread from 80rem, where five columns plus a readable thread fit.
 *  Below it the queue keeps the full content width and the thread is its own screen. */
const SPLIT_QUERY = '(min-width: 80rem)';
const splitMatched = () => window.matchMedia?.(SPLIT_QUERY).matches ?? false;
function subscribeSplit(update: () => void) {
  const query = window.matchMedia?.(SPLIT_QUERY);
  query?.addEventListener('change', update);
  return () => query?.removeEventListener('change', update);
}

export interface AppShellProps {
  user: User;
  onLogout?: () => void | Promise<void>;
  inspector?: ReactNode;
}

/** Application shell: PanelShell frame and native History API navigation. */
export function AppShell({ user, onLogout, inspector }: AppShellProps) {
  const [route, setRoute] = useState<PanelRoute>(() => routeForRole(parsePanelPath(`${window.location.pathname}${window.location.search}`), user.role));
  const [clientesListContext, setClientesListContext] = useState<ClientesListContext>();
  const [conversationQueueContext, setConversationQueueContext] = useState<ConversationsQueueContext>();
  const { show: showToast } = useToast();
  const activeRunsRef = useRef<ActiveRun[]>([]);
  const [conversationRefresh, setConversationRefresh] = useState(0);
  const notificationData = useNotifications();

  useEffect(() => {
    let current = true;
    let timer: number | null = null;
    const visibleThreadId = route.view === 'chat' ? route.threadId ?? null : null;
    const poll = async () => {
      try {
        const response = await listActiveRuns();
        if (!current) return;
        const disappeared = disappearedAssistantRuns(activeRunsRef.current, response.active_runs);
        const outcomes = new Map<string, AssistantRunOutcome>();
        const titles = new Map<string, string | null>();
        await Promise.all(disappeared.map(async (run) => {
          const key = assistantRunKey(run);
          if (run.thread_id === visibleThreadId) return;
          try {
            const thread = await getChatThread(run.thread_id);
            if (!current) return;
            outcomes.set(key, runOutcome(run, thread));
            titles.set(key, thread.thread.title ?? run.title);
          } catch {
            outcomes.set(key, 'unknown');
            titles.set(key, run.title);
          }
        }));
        if (!current) return;
        activeRunsRef.current = response.active_runs;
        for (const decision of decideAssistantRunAlerts(disappeared, visibleThreadId, outcomes)) {
          if (decision.action !== 'notify' || !decision.tone) continue;
          const title = titles.get(assistantRunKey(decision.run)) ?? decision.run.title ?? 'Conversación';
          const message = decision.tone === 'danger'
            ? `Falló la ejecución del hilo «${title}».`
            : `El hilo «${title}» terminó correctamente.`;
          showToast(message, decision.tone);
          if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
            try {
              new Notification('Asistente Lumat', { body: message });
            } catch {
              // Browser notification failures must not suppress the toast.
            }
          }
        }
      } catch {
        if (!current) return;
      }
      // Always re-arm: the next snapshot may be the only one that sees a run start elsewhere.
      if (current) {
        timer = window.setTimeout(
          () => void poll(),
          activeRunsRef.current.length > 0 ? ACTIVE_RUN_POLL_INTERVAL_MS : IDLE_RUN_POLL_INTERVAL_MS,
        );
      }
    };
    void poll();
    return () => {
      current = false;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [route.view, route.threadId, showToast]);

  const openNotification = (notification: PanelNotification) => {
    const destination = notificationDestination(notification.source_entity, notification.source_id);
    if (!destination) return;
    void notificationData.markRead(notification.id);
    navigateToRoute(destination);
  };

  useEffect(() => {
    const parsed = routeForRole(parsePanelPath(`${window.location.pathname}${window.location.search}`), user.role);
    const canonicalPath = preserveAssistantModeParam(pathForRoute(parsed));
    if (`${window.location.pathname}${window.location.search}` !== canonicalPath) {
      window.history.replaceState({}, '', canonicalPath);
      setRoute(parsed);
    }

    const handlePopState = () => {
      const nextRoute = routeForRole(parsePanelPath(`${window.location.pathname}${window.location.search}`), user.role);
      const nextPath = preserveAssistantModeParam(pathForRoute(nextRoute));
      if (`${window.location.pathname}${window.location.search}` !== nextPath) window.history.replaceState({}, '', nextPath);
      setRoute(nextRoute);
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [user.role]);

  const navigate = (nextView: PanelView) => {
    const requested: PanelRoute = nextView === 'cases'
      ? { view: 'conversations', conversationTab: 'case' }
      : { view: nextView };
    const nextRoute = routeForRole(requested, user.role);
    window.history.pushState({}, '', pathForRoute(nextRoute));
    setRoute(nextRoute);
  };

  const navigateToRoute = (requested: PanelRoute) => {
    const nextRoute = routeForRole(requested, user.role);
    window.history.pushState({}, '', pathForRoute(nextRoute));
    setRoute(nextRoute);
  };

  const view = route.view;
  const onBack = isDetailRoute(route)
    ? () => navigateToRoute({ view, ...(view === 'conversations' && route.conversationTab ? { conversationTab: route.conversationTab } : {}) })
    : undefined;
  const shellView = view === 'cases' ? 'conversations' : view === 'projects' ? 'chat' : view;
  const clientId = route.clientId ?? null;
  const userId = route.userId ?? null;
  const conversationId = route.conversationId ?? null;
  const kbDocId = route.kbDocId ?? null;
  const appointmentId = route.appointmentId ?? null;

  const splitInbox = useSyncExternalStore(subscribeSplit, splitMatched);
  const inboxRef = useRef<HTMLDivElement>(null);
  const lastQueueTab = useRef<NonNullable<PanelRoute['conversationTab']>>('all');
  const queueTab = route.conversationTab ?? (conversationId === null ? 'all' : lastQueueTab.current);
  useEffect(() => {
    if (view === 'conversations' && conversationId === null) lastQueueTab.current = queueTab;
  }, [view, conversationId, queueTab]);
  useEffect(() => {
    const inbox = inboxRef.current;
    const viewport = window.visualViewport;
    if (!inbox || !viewport || conversationId === null) return;
    const resize = () => {
      if (viewport.scale === 1) inbox.style.setProperty('--inbox-visible-height', `${viewport.height}px`);
      else inbox.style.removeProperty('--inbox-visible-height');
    };
    resize();
    viewport.addEventListener('resize', resize);
    return () => { viewport.removeEventListener('resize', resize); inbox.style.removeProperty('--inbox-visible-height'); };
  }, [view, conversationId]);
  const openConversation = (id: number) => {
    if (id === conversationId) return;
    const next: PanelRoute = { view: 'conversations', conversationId: id };
    window.history.pushState({ fromConversationQueue: conversationId === null }, '', pathForRoute(next));
    setRoute(next);
  };
  const backToQueue = () => {
    if (window.history.state?.fromConversationQueue === true) { window.history.back(); return; }
    const next: PanelRoute = { view: 'conversations', conversationTab: queueTab };
    window.history.replaceState({}, '', pathForRoute(next));
    setRoute(next);
  };
  const refreshConversations = () => setConversationRefresh((value) => value + 1);

  const page = view === 'dashboard' ? <Dashboard role={user.role} onNavigate={navigate} onOpenRoute={navigateToRoute} />
      : view === 'advanced-dashboard' ? <AdvancedDashboard />
      : view === 'chatbot-metrics' ? <ChatbotMetrics onOpenConversation={(id) => navigateToRoute({ view: 'conversations', conversationId: id })} />
      : view === 'agenda' ? appointmentId !== null ? <AppointmentDetail appointmentId={appointmentId} role={user.role} /> : user.role === 'tecnico' ? <TechnicianAgenda /> : <AgendaPage />
      : view === 'automation-rules' ? <AutomationRecipesPage />
      : view === 'clients' ? clientId !== null ? <ClientFicha customerId={clientId} initialTab={route.clientTab} /> : <ClientesList initialContext={clientesListContext} onContextChange={setClientesListContext} onOpenClient={(id) => navigateToRoute({ view: 'clients', clientId: id })} />
        : view === 'conversations' ? <div ref={inboxRef} className={`conversations-inbox${conversationId === null ? '' : ' conversations-inbox--thread'}`}>
            {splitInbox || conversationId === null ? <section className="conversations-inbox__queue" aria-label="Cola de conversaciones">
              <ConversationsList currentUserId={user.id} queueTab={queueTab} initialQueueContext={conversationQueueContext} onQueueContextChange={setConversationQueueContext}
                selectedConversationId={conversationId} onQueueTabChange={(tab) => navigateToRoute({ view: 'conversations', conversationTab: tab })}
                refreshKey={conversationRefresh} onOpenThread={openConversation} />
            </section> : null}
            {conversationId !== null ? <div className="conversations-inbox__thread">
              <ConversationThread key={conversationId} interactive conversationId={conversationId} refreshKey={conversationRefresh}
                onMutate={refreshConversations} onBack={splitInbox ? undefined : backToQueue} onLeave={backToQueue} />
            </div> : splitInbox ? <div className="conversations-inbox__placeholder">
              <h2>Selecciona una conversación</h2>
              <p>Abre un chat de la lista para revisar sus mensajes y continuar la atención.</p>
            </div> : null}
          </div>
     : view === 'notifications' ? <NotificationCenter notifications={notificationData.notifications} state={notificationData.state} unreadOnly={notificationData.unreadOnly} onUnreadOnlyChange={notificationData.setUnreadOnly} onMarkRead={notificationData.markRead} pendingReadIds={notificationData.pendingReadIds} readErrors={notificationData.readErrors} onOpenNotification={openNotification} />
     : view === 'push' ? <PushSettings />
                : view === 'chat' ? <AgentChat role={user.role} userId={user.id} userName={user.name?.trim() || user.username} onThreadOpened={(id) => navigateToRoute({ view: 'chat', threadId: id })} />
       : view === 'kb' ? kbDocId !== null ? <KbDocumentDetail documentId={kbDocId} /> : <KbList onOpenDocument={(id) => navigateToRoute({ view: 'kb', kbDocId: id })} />
        : view === 'users' ? user.role !== 'admin' ? <div role="alert">No tienes permiso para ver este panel</div> : userId !== null ? <UserFicha userId={userId} /> : <UserManagement currentUser={user} onOpenUser={(id) => navigateToRoute({ view: 'users', userId: id })} />
       : view === 'profile' ? <SelfProfile />
            : view === 'projects' ? <ProjectsPage projectSlug={route.projectSlug} role={user.role} onOpenProject={(slug) => navigateToRoute({ view: 'projects', projectSlug: slug })} onOpenChat={(slug) => navigateToRoute({ view: 'chat', projectSlug: slug })} onOpenThread={(threadId) => navigateToRoute({ view: 'chat', threadId })} onOpenHistory={(slug) => navigateToRoute({ view: 'chat', historyProjectSlug: slug })} />
      : <Settings />;

  return (
    <PanelShell user={user} currentView={shellView} collapseRail={view === "chat"} breadcrumbView={view} onBack={onBack} onNavigate={navigate} onLogout={onLogout} notificationState={notificationData.state} notifications={notificationData.allNotifications} onOpenNotification={openNotification} onMarkAllNotificationsRead={notificationData.markAllRead} markAllNotificationsPending={notificationData.markAllPending} markAllNotificationsError={notificationData.markAllError} inspector={inspector}>
      {page}
    </PanelShell>
  );
}
