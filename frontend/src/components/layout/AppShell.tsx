import * as Dialog from "@radix-ui/react-dialog";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  Bell,
  Building2,
  CheckSquare2,
  ChevronLeft,
  ChevronRight,
  Headset,
  Home,
  MessagesSquare,
  LogOut,
  Mail,
  Menu,
  Server,
  Settings,
  Smartphone,
  Users,
} from "lucide-react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import { unreadLabel, useSummary } from "../../features/max/model";
import { UnreadBadge } from "../../features/max/Unread";
import { users } from "../../data/demo";
import { safeEntityId } from "../../lib/deep-links";
import { isAndroidClient } from "../../lib/android-push";
import { api, remoteEnabled } from "../../lib/api";
import { useAuth } from "../../state/auth-store";
import { CrmProvider } from "../../state/crm-store";
import type { ApiInAppNotification } from "../../types/api";
import type { UserSummary } from "../../types/crm";
import { AndroidReleaseDialog } from "../AndroidReleaseDialog";
import AndroidUpdateBanner from "../AndroidUpdateBanner";
import { Avatar } from "../Avatar";
import { BrandMark } from "../BrandMark";
import { PushNotificationSettings } from "../PushNotificationSettings";
import { AndroidPushSettings } from "../AndroidPushSettings";
import { useAndroidPush, type AndroidPushControl } from "../useAndroidPush";

const navigation = [
  { to: "/", label: "Главная", icon: Home, end: true },
  { to: "/deals", label: "Сделки", icon: Building2 },
  { to: "/contacts", label: "Клиенты", icon: Users },
  { to: "/tasks", label: "Задачи", icon: CheckSquare2 },
  { to: "/mail", label: "Почта", icon: Mail },
  { to: "/dialogs", label: "Диалоги", icon: MessagesSquare, desktopOnly: true },
  { to: "/support", label: "Поддержка", icon: Headset, desktopOnly: true },
  { to: "/activity", label: "Активность", icon: Activity, desktopOnly: true },
  { to: "/settings", label: "Настройки", icon: Settings, desktopOnly: true },
];

const realtimeEventTypes = [
  "deal.created",
  "deal.updated",
  "deal.stage_changed",
  "deal.assigned",
  "deal.deleted",
  "lead.created",
  "message.inbound.received",
  "message.outbound.queued",
  "message.outbound.sent",
  "topic.updated",
  "ticket.updated",
  "task.created",
  "task.updated",
  "task.deleted",
  "task.due_soon",
  "task.overdue",
  "purchase.due_soon",
  "notification.delivered",
  "contact.created",
  "contact.updated",
  "contact.deleted",
  "company.created",
  "company.updated",
  "company.deleted",
] as const;

const REALTIME_REFRESH_DEBOUNCE_MS = 250;
const REALTIME_FALLBACK_INTERVAL_MS = 15_000;

type ServerMenuBridge = {
  postMessage: (command: "ready" | "signed-out" | "open") => void;
};

function serverMenuBridge() {
  const bridge = (window as Window & { PulseServerMenu?: ServerMenuBridge }).PulseServerMenu;
  return isAndroidClient() && typeof bridge?.postMessage === "function" ? bridge : undefined;
}

function useNavigation() {
  const { session } = useAuth();
  const summary = useSummary();
  const available = summary.isError ? undefined : summary.data;
  return navigation.filter(({ to }) => {
    if (to === "/settings") return session?.user.role === "owner" || session?.user.role === "admin";
    if (to === "/dialogs") return available?.dialogs;
    if (to === "/support") return available?.support;
    return true;
  }).map((item) => ({ ...item, count: item.to === "/dialogs" ? available?.dialogs_unread : item.to === "/support" ? available?.support_unread : 0 }));
}

export function MorePage() {
  const links = useNavigation();
  return <nav className="page more-menu" aria-label="Другие разделы">
    <h1>Ещё</h1>
    {links.filter((item) => item.desktopOnly).map(({ to, label, icon: Icon, count }) => (
      <NavLink key={to} to={to} aria-label={label} aria-description={unreadLabel(count)}><Icon size={19} />{label}
        <UnreadBadge count={count} /><ChevronRight size={16} />
      </NavLink>
    ))}
  </nav>;
}

export function AppShell() {
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [accessEpoch, setAccessEpoch] = useState(0);
  const { session, logout, refreshSession } = useAuth();
  const androidPush = useAndroidPush(session ? `${session.workspace.id}:${session.user.id}` : "");
  const navigate = useNavigate();
  const location = useLocation();
  const links = useNavigation();
  const moreUnread = links.reduce((sum, link) => sum + (link.desktopOnly ? link.count ?? 0 : 0), 0);
  const name = session?.user.full_name ?? users.ak.name;
  const currentUser: UserSummary = {
    id: session?.user.id ?? users.ak.id,
    name,
    initials: name.split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toLocaleUpperCase("ru"),
    tone: "violet",
  };
  const crmIdentityKey = session
    ? `${session.workspace.id}:${session.user.id}:${session.user.role}`
    : "anonymous";
  const mobileTitle = navigation.find((item) => item.to === location.pathname)?.label
    ?? (location.pathname === "/more" ? "" : "Pulse CRM");
  useRealtimeRefresh(refreshSession);
  useEffect(() => {
    const clearSensitiveDrafts = () => setAccessEpoch((n) => n + 1);
    window.addEventListener("pulse:access-changed", clearSensitiveDrafts);
    return () => window.removeEventListener("pulse:access-changed", clearSensitiveDrafts);
  }, []);
  useEffect(() => {
    // Keep the native address visible until the authenticated menu is mounted.
    const bridge = serverMenuBridge();
    if (!bridge) return;
    bridge.postMessage("ready");
    return () => bridge.postMessage("signed-out");
  }, []);

  return (
    <CrmProvider key={crmIdentityKey} currentUser={currentUser} userRole={session?.user.role}>
      <div className={`app-shell${sidebarCollapsed ? " app-shell--collapsed" : ""}`}>
      <aside className="sidebar">
        <BrandMark />
        <nav className="sidebar__nav" aria-label="Основная навигация">
          {links.map(({ to, label, icon: Icon, end, count }) => (
            <NavLink key={to} to={to} end={end} aria-label={label} aria-description={unreadLabel(count)} title={label} className={({ isActive }) => `nav-item${isActive ? " nav-item--active" : ""}`}>
              <Icon size={20} strokeWidth={1.8} aria-hidden="true" />
              <span>{label}</span><UnreadBadge count={count} />
            </NavLink>
          ))}
        </nav>
        <button className="sidebar__collapse" type="button" aria-expanded={!sidebarCollapsed} aria-label={sidebarCollapsed ? "Развернуть меню" : "Свернуть меню"} onClick={() => setSidebarCollapsed((current) => !current)}>
          {sidebarCollapsed ? <ChevronRight size={18} aria-hidden="true" /> : <ChevronLeft size={18} aria-hidden="true" />}
          <span>{sidebarCollapsed ? "Развернуть" : "Свернуть"}</span>
        </button>
      </aside>

      <header className="mobile-header">
        <BrandMark compact />
        <span className="mobile-header__title">{mobileTitle}</span>
        <NotificationCenter size={21} androidPush={androidPush} />
        <UserMenu user={currentUser} email={session?.user.email ?? "owner@pulse.local"} onLogout={async () => { await logout(); navigate("/login", { replace: true }); }} />
      </header>

      <header className="topbar">
        <div />
        <NotificationCenter size={20} androidPush={androidPush} />
        <UserMenu user={currentUser} email={session?.user.email ?? "owner@pulse.local"} onLogout={async () => { await logout(); navigate("/login", { replace: true }); }} />
      </header>

      {isAndroidClient() && remoteEnabled && session && <AndroidUpdateBanner />}
      <main className="app-content">
        <Outlet key={location.pathname === "/dialogs" || location.pathname === "/support" ? accessEpoch : undefined} />
      </main>

      <nav className="bottom-nav" aria-label="Мобильная навигация">
        {navigation.filter((item) => !item.desktopOnly).map(({ to, label, icon: Icon, end }) => (
          <NavLink key={to} to={to} end={end} className={({ isActive }) => `bottom-nav__item${isActive ? " bottom-nav__item--active" : ""}`}>
            <Icon size={22} strokeWidth={1.8} aria-hidden="true" />
            <span>{label}</span>
          </NavLink>
        ))}
        <NavLink to="/more" aria-label="Ещё" aria-description={unreadLabel(moreUnread)} className={({ isActive }) => `bottom-nav__item${isActive || links.some((item) => item.desktopOnly && item.to === location.pathname) ? " bottom-nav__item--active" : ""}`}>
          <Menu size={22} strokeWidth={1.8} aria-hidden="true" />
          <UnreadBadge count={moreUnread} />
          <span>Ещё</span>
        </NavLink>
      </nav>
      </div>
    </CrmProvider>
  );
}

const demoNotifications: ApiInAppNotification[] = [
  { id: "notice-1", subject: "Новый лид", body: "Кофейня «Слой» добавлена в воронку.", delivered_at: new Date().toISOString(), created_at: new Date().toISOString() },
  { id: "notice-2", subject: "Просрочена задача", body: "Связаться с Анной до 12:00.", delivered_at: new Date(Date.now() - 3_600_000).toISOString(), created_at: new Date(Date.now() - 3_600_000).toISOString() },
  { id: "notice-3", subject: "Следующая покупка", body: "Поставка для «Север Кофе» через 7 дней.", delivered_at: new Date(Date.now() - 7_200_000).toISOString(), created_at: new Date(Date.now() - 7_200_000).toISOString() },
];

// Radix normally swallows Tab in a menu. Include the push controls in the
// focus cycle and leave arrow navigation between notifications to Radix.
function focusNotificationControl(event: KeyboardEvent<HTMLDivElement>) {
  if (event.key !== "Tab" || event.altKey || event.ctrlKey || event.metaKey) return;
  const menu = event.currentTarget;
  if (!menu.querySelector(".push-subject")) return;
  const controls = Array.from(menu.querySelectorAll<HTMLElement>(".push-settings button:enabled"));
  if (!controls.length) return;
  const item = menu.querySelector<HTMLElement>('[role="menuitem"]:focus') ?? menu.querySelector<HTMLElement>('[role="menuitem"]');
  if (item) controls.push(item);
  const index = controls.findIndex((element) => element === event.target);
  const next = event.shiftKey ? (index <= 0 ? controls.length - 1 : index - 1) : (index + 1) % controls.length;
  event.preventDefault();
  controls[next].focus();
}

function NotificationCenter({ size, androidPush }: { size: number; androidPush: AndroidPushControl | null }) {
  const navigate = useNavigate();
  const notificationsQuery = useQuery({
    queryKey: ["notifications"],
    queryFn: () => api.get<ApiInAppNotification[]>("/notifications?limit=20"),
    enabled: remoteEnabled,
  });
  const notifications = remoteEnabled ? notificationsQuery.data ?? [] : demoNotifications;
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger className="icon-button notification-button" aria-label="Уведомления">
        <Bell size={size} strokeWidth={1.8} />
        {notifications.length ? <span>{Math.min(99, notifications.length)}</span> : null}
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content className="notification-menu" align="end" sideOffset={8} onKeyDown={focusNotificationControl}>
          <header><strong>Уведомления</strong><small>{notifications.length ? `${notifications.length} последних` : "Новых событий нет"}</small></header>
          {androidPush ? <AndroidPushSettings control={androidPush} /> : <PushNotificationSettings />}
          <div>
            {notifications.map((notification) => (
              <DropdownMenu.Item key={notification.id} className="notification-menu__item" onSelect={() => {
                const id = safeEntityId(notification.target_entity_id);
                if (!id) return;
                if (notification.target_entity_type === "topic") navigate("/dialogs?topic=" + id);
                if (notification.target_entity_type === "ticket") navigate("/support?ticket=" + id);
              }}>
                <span className="notification-menu__dot" />
                <span><strong>{notification.subject ?? "Pulse CRM"}</strong><small>{notification.body}</small><time>{new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" }).format(new Date(notification.delivered_at))}</time></span>
              </DropdownMenu.Item>
            ))}
            {!notifications.length ? <p>Здесь появятся напоминания и события по сделкам.</p> : null}
          </div>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

function useRealtimeRefresh(refreshSession: (options?: { failClosed?: boolean }) => Promise<void>) {
  const queryClient = useQueryClient();

  useEffect(() => {
    if (!remoteEnabled) return;
    let refreshTimeout: number | null = null;
    let fallbackInterval: number | null = null;
    let disposed = false;
    let sessionProbe: Promise<void> | null = null;

    const refresh = () => {
      refreshTimeout = null;
      if (disposed) return;
      void queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "push" && query.queryKey[0] !== "android-release",
      });
      window.dispatchEvent(new Event("pulse:refresh"));
    };

    const scheduleRefresh = () => {
      if (refreshTimeout !== null) return;
      refreshTimeout = window.setTimeout(refresh, REALTIME_REFRESH_DEBOUNCE_MS);
    };

    const purgeAccessState = () => {
      if (disposed) return;
      queryClient.removeQueries({
        predicate: (query) => query.queryKey[0] !== "push",
      });
      window.dispatchEvent(new Event("pulse:access-changed"));
    };

    const probeSession = (failClosed = false, forceLatest = false) => {
      if (!failClosed && !forceLatest && sessionProbe) return;
      const probe = failClosed ? refreshSession({ failClosed: true }) : refreshSession();
      sessionProbe = probe;
      void probe.catch((error: unknown) => {
        if (!disposed) console.error("Pulse CRM session probe failed", error);
      }).finally(() => {
        if (sessionProbe === probe) sessionProbe = null;
      });
    };

    const handleAccessChanged = () => {
      purgeAccessState();
      if (refreshTimeout !== null) window.clearTimeout(refreshTimeout);
      refreshTimeout = null;
      probeSession(true);
    };

    const stopFallback = () => {
      if (fallbackInterval === null) return;
      window.clearInterval(fallbackInterval);
      fallbackInterval = null;
    };

    const startFallback = () => {
      if (disposed || fallbackInterval !== null) return;
      fallbackInterval = window.setInterval(() => {
        // /auth/me reports missed access changes. An ordinary poll must keep
        // mounted editors and their drafts intact.
        probeSession();
        scheduleRefresh();
      }, REALTIME_FALLBACK_INTERVAL_MS);
    };

    if (typeof EventSource === "undefined") {
      startFallback();
      return () => {
        disposed = true;
        stopFallback();
        if (refreshTimeout !== null) window.clearTimeout(refreshTimeout);
      };
    }

    const source = new EventSource("/api/v1/events");
    const handleOpen = () => {
      stopFallback();
      probeSession(false, true);
      // Reconcile the REST snapshot with events that may have arrived before
      // the server established the stream cursor, and after reconnect gaps.
      scheduleRefresh();
    };
    const handleError = () => {
      startFallback();
      probeSession();
    };
    const refreshReadCounts = () => {
      void queryClient.invalidateQueries({ queryKey: ["max"], refetchType: "active" }, { cancelRefetch: false });
    };
    source.addEventListener("topic.read", refreshReadCounts);
    source.addEventListener("open", handleOpen);
    source.addEventListener("error", handleError);
    source.addEventListener("access.changed", handleAccessChanged);
    for (const eventType of realtimeEventTypes) source.addEventListener(eventType, scheduleRefresh);
    // Cover slow or failed initial connections. A successful `open` clears the
    // interval before it can poll while the live stream is healthy.
    startFallback();

    return () => {
      disposed = true;
      stopFallback();
      if (refreshTimeout !== null) window.clearTimeout(refreshTimeout);
      source.removeEventListener("topic.read", refreshReadCounts);
      source.removeEventListener("open", handleOpen);
      source.removeEventListener("error", handleError);
      source.removeEventListener("access.changed", handleAccessChanged);
      for (const eventType of realtimeEventTypes) source.removeEventListener(eventType, scheduleRefresh);
      source.close();
    };
  }, [queryClient, refreshSession]);
}

function UserMenu({ user, email, onLogout }: { user: UserSummary; email: string; onLogout: () => Promise<void> }) {
  const [showAndroid, setShowAndroid] = useState(false);
  const serverMenu = serverMenuBridge();
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <Dialog.Root open={showAndroid} onOpenChange={setShowAndroid}>
      <DropdownMenu.Root>
        <DropdownMenu.Trigger ref={trigger} className="user-menu__trigger" aria-label={`Аккаунт ${user.name}`}>
          <Avatar user={user} size="lg" />
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content className="user-menu" align="end" sideOffset={8}
            onCloseAutoFocus={(event) => { if (showAndroid) event.preventDefault(); }}>
            <div className="user-menu__identity"><strong>{user.name}</strong><small>{email}</small></div>
            <DropdownMenu.Separator />
            {serverMenu && (
              <DropdownMenu.Item onSelect={() => serverMenu.postMessage("open")}><Server size={16} /> Сервер CRM</DropdownMenu.Item>
            )}
            <DropdownMenu.Item onSelect={() => setShowAndroid(true)}><Smartphone size={16} /> Приложение для Android</DropdownMenu.Item>
            <DropdownMenu.Item onSelect={() => void onLogout()}><LogOut size={16} /> Выйти</DropdownMenu.Item>
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
      <AndroidReleaseDialog returnFocus={trigger} />
    </Dialog.Root>
  );
}
