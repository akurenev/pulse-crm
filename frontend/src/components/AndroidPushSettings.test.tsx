import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "../lib/api";
import { disableAndroidPush } from "../lib/android-push";
import { AndroidPushSettings } from "./AndroidPushSettings";
import { useAndroidPush } from "./useAndroidPush";

vi.mock("../lib/api", () => ({
  api: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
  ApiError: class ApiError extends Error {
    constructor(message: string, public readonly status: number) { super(message); }
  },
  remoteEnabled: true,
}));

function Panel({ owner = "demo:employee" }: { owner?: string }) {
  const control = useAndroidPush(owner);
  return control ? <AndroidPushSettings control={control} /> : null;
}

const bridge = {
  postMessage: vi.fn<(data: string) => void>(),
  onmessage: null as ((event: MessageEvent<string>) => void) | null,
};
const binding = "a".repeat(32);
const device = { binding, token: "android-test-device" };
const firebase = { app_id: "test-app", api_key: "example", sender_id: "test-sender", project_id: "test" };
const commands = () => bridge.postMessage.mock.calls.map(([raw]) => JSON.parse(raw));
let subscribed: boolean;
let blocked: boolean;
let removal: string | undefined;
let supported: boolean;
let statusBinding: string | undefined;

beforeEach(() => {
  vi.resetAllMocks();
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue("PulseAndroid/1.1");
  vi.stubGlobal("PulsePush", bridge);
  vi.mocked(api.get).mockResolvedValue({ enabled: true, firebase });
  subscribed = false;
  blocked = false;
  removal = undefined;
  supported = false;
  statusBinding = undefined;
  bridge.postMessage.mockImplementation((data) => {
    const { id, action } = JSON.parse(data);
    if (action === "enable") subscribed = true;
    if (action === "disable") {
      if (subscribed) removal = binding;
      subscribed = false;
    }
    if (action === "removed") removal = undefined;
    const state = blocked ? "blocked" : subscribed ? "on" : "off";
    bridge.onmessage?.(new MessageEvent("message", {
      data: JSON.stringify({
        id, state,
        binding: subscribed ? (action === "status" ? statusBinding : binding) : removal,
        mailSubjectSupported: action === "status" && supported ? true : undefined,
        token: state === "on" && action !== "status" ? device.token : undefined,
      }),
    }));
  });
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("Android push", () => {
  it("enables only on a click, queues a test, then removes this device", async () => {
    const user = userEvent.setup();
    render(<Panel />);
    const enable = await screen.findByRole("button", { name: "Включить" });
    expect(commands().map((command) => command.action)).toEqual(["status"]);
    expect(api.post).not.toHaveBeenCalled();
    await user.click(enable);
    expect(commands()).toContainEqual(expect.objectContaining({ action: "enable", owner: "demo:employee", firebase }));
    expect(api.post).toHaveBeenCalledWith("/push/android/subscriptions", device);
    expect(await screen.findByText(/Чтобы показывать тему письма, обновите приложение/)).toBeVisible();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
    await user.click(await screen.findByRole("button", { name: "Проверить" }));
    expect(api.post).toHaveBeenCalledWith("/push/test", {});
    expect(await screen.findByText(/поставлена в очередь/)).toBeVisible();
    vi.mocked(api.post).mockRejectedValueOnce(new ApiError("cooldown", 429));
    await user.click(screen.getByRole("button", { name: "Проверить" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("через минуту");
    await user.click(screen.getByRole("button", { name: "Выключить" }));
    expect(api.delete).toHaveBeenCalledWith("/push/android/subscriptions", { binding });
    expect(await screen.findByRole("button", { name: "Включить" })).toBeVisible();
  });

  it("uses only the current status binding to read and change Android mail subjects", async () => {
    const user = userEvent.setup();
    subscribed = true;
    supported = true;
    statusBinding = "b".repeat(32);
    vi.mocked(api.post).mockResolvedValue({ show_mail_subject: true });
    render(<Panel />);
    const toggle = await screen.findByRole("switch", { name: "Показывать тему письма" });
    expect(toggle).toBeChecked();
    expect(toggle).toHaveAccessibleDescription(/экране блокировки.*Firebase/);
    const url = "/push/android/subscriptions/mail-subject";
    expect(api.post).toHaveBeenLastCalledWith(url, { binding: statusBinding });
    expect(document.body.innerHTML).not.toContain(statusBinding);
    expect(document.body.innerHTML).not.toContain(device.token);

    const previous = commands().length;
    vi.mocked(api.post).mockResolvedValueOnce({ show_mail_subject: false });
    await user.click(toggle);
    expect(commands()).toHaveLength(previous + 1);
    expect(commands().at(-1)).toMatchObject({ action: "status", owner: "demo:employee" });
    expect(api.post).toHaveBeenLastCalledWith(url, { binding: statusBinding, show_mail_subject: false });
    await waitFor(() => expect(toggle).not.toBeChecked());
  });

  it("never falls back to a token or a stale binding for a malformed status", async () => {
    subscribed = true;
    supported = true;
    statusBinding = "invalid-test-binding";
    render(<Panel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось проверить");
    expect(screen.queryByRole("switch")).toBeNull();
    expect(document.body.innerHTML).not.toContain(statusBinding);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith("/push/android/subscriptions", device);
  });

  it("resynchronizes when Firebase rotates the token and cleans up on logout", async () => {
    subscribed = true;
    render(<Panel />);
    await screen.findByText("Уведомления Android включены");
    expect(api.post).toHaveBeenCalledWith("/push/android/subscriptions", device);
    act(() => { window.dispatchEvent(new Event("pulse:android-token")); });
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(commands().some((message) => message.action === "enable")).toBe(false);
    await disableAndroidPush();
    expect(commands().at(-1)).toMatchObject({ action: "disable", owner: "" });
    expect(api.delete).toHaveBeenCalledWith("/push/android/subscriptions", { binding });
  });

  it("offers system settings when permission is blocked", async () => {
    blocked = true;
    render(<Panel />);
    await userEvent.click(await screen.findByRole("button", { name: "Настройки Android" }));
    expect(commands().at(-1)).toMatchObject({ action: "settings" });
    expect(api.post).not.toHaveBeenCalled();
  });

  it("does not report delivery when server setup is absent", async () => {
    vi.mocked(api.get).mockResolvedValue({ enabled: false, firebase: null });
    render(<Panel />);
    expect(await screen.findByText("Отправка отключена на сервере")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Включить" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Выключить" })).not.toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it("can disable an existing subscription while the provider is down", async () => {
    subscribed = true;
    vi.mocked(api.get).mockResolvedValue({ enabled: false, firebase: null });
    render(<Panel />);
    await userEvent.click(await screen.findByRole("button", { name: "Выключить" }));
    expect(api.delete).toHaveBeenCalledWith("/push/android/subscriptions", { binding });
  });

  it("keeps a failed unsubscribe local and retries the matching binding on reconnect", async () => {
    subscribed = true;
    vi.mocked(api.delete).mockRejectedValueOnce(new Error("offline"));
    render(<Panel />);
    await userEvent.click(await screen.findByRole("button", { name: "Выключить" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Сервер не подтвердил отключение");
    expect(subscribed).toBe(false);
    expect(removal).toBe(binding);
    act(() => { window.dispatchEvent(new Event("online")); });
    await screen.findByRole("button", { name: "Включить" });
    expect(api.delete).toHaveBeenCalledTimes(2);
    expect(commands().at(-1)).toMatchObject({ action: "removed", binding, owner: "demo:employee" });
    expect(removal).toBeUndefined();
  });

  it("clears the local binding if server registration fails", async () => {
    vi.mocked(api.post).mockRejectedValueOnce(new Error("registration failed"));
    render(<Panel />);
    await userEvent.click(await screen.findByRole("button", { name: "Включить" }));
    expect(await screen.findByText("Подключение не подтверждено")).toBeVisible();
    expect(commands().slice(-2).map(({ action }) => action)).toEqual(["disable", "removed"]);
    expect(screen.queryByText(device.token)).toBeNull();
  });

  it("does not bind a delayed reply to a different employee", async () => {
    let finish: () => void = () => undefined;
    vi.mocked(api.get).mockImplementationOnce(() => new Promise((resolve) => {
      finish = () => resolve({ enabled: true, firebase });
    }));
    subscribed = true;
    const page = render(<Panel />);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
    subscribed = false;
    page.rerender(<Panel owner="demo:colleague" />);
    await screen.findByText("Уведомления Android выключены");
    await act(async () => { finish(); });
    expect(api.post).not.toHaveBeenCalled();
    expect(commands().at(-1)).toMatchObject({ owner: "demo:colleague", action: "status" });
  });
});
