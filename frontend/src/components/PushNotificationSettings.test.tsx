import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PushNotificationSettings } from "./PushNotificationSettings";
import { ApiError } from "../lib/api";

const {
  apiGetMock,
  apiPostMock,
  disableMock,
  enableMock,
  getCurrentMock,
  iosMock,
  sendTestMock,
  standaloneMock,
  supportMock,
  syncMock,
} = vi.hoisted(() => ({
  apiGetMock: vi.fn(),
  apiPostMock: vi.fn(),
  disableMock: vi.fn(),
  enableMock: vi.fn(),
  getCurrentMock: vi.fn(),
  iosMock: vi.fn(),
  sendTestMock: vi.fn(),
  standaloneMock: vi.fn(),
  supportMock: vi.fn(),
  syncMock: vi.fn(),
}));

vi.mock("../lib/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(message: string, public readonly status: number) {
      super(message);
    }
  },
  api: { get: apiGetMock, post: apiPostMock },
  remoteEnabled: true,
}));

vi.mock("../lib/web-push", () => ({
  disableWebPush: disableMock,
  enableWebPush: enableMock,
  getCurrentPushSubscription: getCurrentMock,
  getWebPushSupport: supportMock,
  isIosDevice: iosMock,
  isStandalonePwa: standaloneMock,
  sendTestWebPush: sendTestMock,
  syncCurrentWebPush: syncMock,
}));

const originalNotification = Object.getOwnPropertyDescriptor(globalThis, "Notification");

const endpoint = "https://push.example.test/subscription";
const preferences = "/push/subscriptions/mail-subject";

function renderSettings() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><PushNotificationSettings /></QueryClientProvider>);
  return client;
}

beforeEach(() => {
  apiGetMock.mockReset().mockResolvedValue({ enabled: true, public_key: "AQID-_8" });
  apiPostMock.mockReset().mockResolvedValue({ show_mail_subject: false });
  disableMock.mockReset().mockResolvedValue(undefined);
  enableMock.mockReset().mockResolvedValue({});
  getCurrentMock.mockReset().mockResolvedValue({ endpoint });
  iosMock.mockReset().mockReturnValue(false);
  sendTestMock.mockReset().mockResolvedValue(undefined);
  standaloneMock.mockReset().mockReturnValue(false);
  supportMock.mockReset().mockReturnValue("supported");
  syncMock.mockReset().mockResolvedValue(false);
  Object.defineProperty(globalThis, "Notification", {
    configurable: true,
    value: { permission: "default" },
  });
});

afterEach(() => {
  cleanup();
  if (originalNotification) Object.defineProperty(globalThis, "Notification", originalNotification);
  else Reflect.deleteProperty(globalThis, "Notification");
});

describe("PushNotificationSettings", () => {
  it("enables push only after a user click and can send a test", async () => {
    const user = userEvent.setup();
    renderSettings();

    expect(enableMock).not.toHaveBeenCalled();
    const enable = await screen.findByRole("button", { name: "Включить" });
    expect(screen.queryByRole("switch")).toBeNull();
    expect(apiPostMock).not.toHaveBeenCalled();
    await user.click(enable);

    expect(enableMock).toHaveBeenCalledWith("AQID-_8");
    expect(await screen.findByText("Push-уведомления включены")).toBeInTheDocument();
    expect(await screen.findByRole("switch")).not.toBeChecked();

    await user.click(screen.getByRole("button", { name: "Проверить" }));
    expect(sendTestMock).toHaveBeenCalledOnce();
    expect(await screen.findByText("Тестовое уведомление отправлено")).toBeInTheDocument();
  });

  it("reads and changes the current device preference without caching the endpoint", async () => {
    const user = userEvent.setup();
    syncMock.mockResolvedValue(true);
    const client = renderSettings();
    const toggle = await screen.findByRole("switch", { name: "Показывать тему письма" });
    expect(toggle).not.toBeChecked();
    expect(toggle).toHaveAccessibleDescription(/экране блокировки/);
    expect(screen.queryByText(/Firebase/)).toBeNull();
    expect(apiPostMock.mock.calls).toEqual([[preferences, { endpoint }]]);

    apiPostMock.mockResolvedValueOnce({ show_mail_subject: true });
    await user.click(toggle);
    expect(apiPostMock).toHaveBeenLastCalledWith(preferences, { endpoint, show_mail_subject: true });
    await waitFor(() => expect(toggle).toBeChecked());
    await user.keyboard(" ");
    expect(apiPostMock).toHaveBeenLastCalledWith(preferences, { endpoint, show_mail_subject: false });
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(getCurrentMock).toHaveBeenCalledTimes(3);
    const cache = client.getQueryCache().getAll().map(({ queryKey, state }) => [queryKey, state]);
    expect(JSON.stringify(cache)).not.toContain(endpoint);
    expect(document.body.innerHTML).not.toContain(endpoint);
  });

  it("does not disclose a failed write or assume a value before rechecking", async () => {
    const user = userEvent.setup();
    syncMock.mockResolvedValue(true);
    apiPostMock.mockResolvedValueOnce({ show_mail_subject: true })
      .mockRejectedValueOnce(new ApiError(endpoint, 500));
    renderSettings();
    const toggle = await screen.findByRole("switch");
    expect(toggle).toBeChecked();
    await user.click(toggle);
    expect(await screen.findByRole("alert")).toHaveTextContent("Изменение не подтверждено");
    expect(document.body.innerHTML).not.toContain(endpoint);
    expect(screen.queryByRole("switch")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Проверить настройку" }));
    expect(await screen.findByRole("switch")).not.toBeChecked();
    expect(apiPostMock).toHaveBeenLastCalledWith(preferences, { endpoint });
  });

  it("omits the preference when the active subscription has disappeared", async () => {
    syncMock.mockResolvedValue(true);
    getCurrentMock.mockResolvedValue(null);
    renderSettings();
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось проверить");
    expect(screen.queryByRole("switch")).toBeNull();
    expect(apiPostMock).not.toHaveBeenCalled();
  });

  it("shows an existing re-synced subscription and disables it", async () => {
    const user = userEvent.setup();
    syncMock.mockResolvedValue(true);
    renderSettings();

    await user.click(await screen.findByRole("button", { name: "Выключить" }));

    expect(disableMock).toHaveBeenCalledOnce();
    expect(await screen.findByText("Push-уведомления выключены")).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("explains the one-minute test cooldown", async () => {
    const user = userEvent.setup();
    syncMock.mockResolvedValue(true);
    sendTestMock.mockRejectedValueOnce(new ApiError("rate limited", 429));
    renderSettings();

    await user.click(await screen.findByRole("button", { name: "Проверить" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Тест уже отправлен. Повторите через минуту.",
    );
  });

  it("explains a browser-level permission denial", async () => {
    Object.defineProperty(globalThis, "Notification", {
      configurable: true,
      value: { permission: "denied" },
    });
    renderSettings();

    expect(await screen.findByText("Уведомления заблокированы")).toBeInTheDocument();
    expect(screen.getByText(/Разрешите уведомления/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Включить" })).not.toBeInTheDocument();
  });

  it("does not offer activation in an iPhone browser tab", async () => {
    iosMock.mockReturnValue(true);
    standaloneMock.mockReturnValue(false);
    renderSettings();

    expect(await screen.findByText("Установите CRM на экран «Домой»")).toBeInTheDocument();
    expect(screen.getByText(/«Поделиться» → «На экран Домой»/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Включить" })).not.toBeInTheDocument();
  });

  it("shows when Web Push is disabled on the server", async () => {
    apiGetMock.mockResolvedValue({ enabled: false, public_key: null });
    renderSettings();

    expect(await screen.findByText("Push-уведомления отключены на сервере")).toBeInTheDocument();
    expect(apiPostMock).not.toHaveBeenCalled();
    expect(screen.getByText("Обратитесь к администратору CRM.")).toBeInTheDocument();
    await waitFor(() => expect(syncMock).not.toHaveBeenCalled());
  });

  it("still lets the user remove a local subscription when the server disables Web Push", async () => {
    const user = userEvent.setup();
    apiGetMock.mockResolvedValue({ enabled: false, public_key: null });
    getCurrentMock.mockResolvedValue({ endpoint: "https://push.example.test/subscription" });
    renderSettings();

    await user.click(await screen.findByRole("button", { name: "Выключить" }));

    expect(disableMock).toHaveBeenCalledOnce();
  });
});
