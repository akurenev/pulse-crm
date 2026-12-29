// @vitest-environment-options {"url":"https://crm.example.com"}
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "../lib/api";
import AndroidUpdateBanner from "./AndroidUpdateBanner";
import AndroidRelease from "./AndroidRelease";

const session = vi.hoisted(() => ({ workspace: { id: "demo" }, user: { role: "employee" } }));
vi.mock("../state/auth-store", () => ({ useAuth: () => ({ session }) }));
vi.mock("../lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../lib/api")>(),
  remoteEnabled: true,
  api: { get: vi.fn(), putBlob: vi.fn(), delete: vi.fn() },
}));

const release = {
  version_name: "1.2", version_code: 3, size_bytes: 2_621_440,
  sha256: "0".repeat(64), published_at: "2026-01-01T12:00:00Z",
  download_path: `/api/v1/android/download/${"a".repeat(43)}/Pulse-CRM.apk`,
};
const url = window.location.origin + release.download_path;

function mount() {
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><AndroidRelease /></QueryClientProvider>);
  return userEvent.setup({ applyAccept: false });
}

beforeEach(() => {
  vi.resetAllMocks();
  session.user.role = "employee";
  vi.mocked(api.get).mockResolvedValue(release);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Android release", () => {
  it.each(["employee", "manager"])("shows %s a local QR and the same download link without publisher controls", async (role) => {
    session.user.role = role;
    const user = mount();
    expect(await screen.findByRole("link", { name: "Скачать APK" })).toHaveAttribute("href", url);
    expect(screen.getByRole("img", { name: /QR-код/ }).tagName).toBe("svg");
    expect(screen.queryByLabelText("Выбрать APK")).toBeNull();
    expect(screen.queryByText("Снять с публикации")).toBeNull();
    await user.click(screen.getByText("Скопировать ссылку"));
    expect(await navigator.clipboard.readText()).toBe(url);
  });

  it("publishes a selected APK only after confirmation and revokes the link on removal", async () => {
    session.user.role = "admin";
    vi.mocked(api.get).mockResolvedValue(null);
    vi.mocked(api.putBlob).mockResolvedValue(release);
    const user = mount();
    const picker = await screen.findByLabelText("Выбрать APK");
    expect(screen.queryByRole("img")).toBeNull();
    await user.upload(picker, new File(["test"], "sample.aab"));
    expect(screen.getByRole("alert")).toHaveTextContent(".apk");
    const file = new File(["sample"], "test.apk");
    await user.upload(picker, file);
    expect(api.putBlob).not.toHaveBeenCalled();
    await user.click(screen.getByText("Опубликовать"));
    expect(api.putBlob).toHaveBeenCalledWith("/android/release", file, "application/vnd.android.package-archive");
    await user.click(await screen.findByText("Снять с публикации"));
    expect(api.delete).not.toHaveBeenCalled();
    await user.click(screen.getByText("Подтвердить"));
    expect(api.delete).toHaveBeenCalledWith("/android/release");
    expect(await screen.findByText(/пока не опубликовано/)).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("preserves the live QR after a rejected update and allows cancellation", async () => {
    session.user.role = "owner";
    vi.mocked(api.putBlob).mockRejectedValue(new ApiError("error", 409, { detail: "APK подписан другим сертификатом." }));
    const user = mount();
    await user.upload(await screen.findByLabelText("Выбрать APK"), new File(["test"], "sample.apk"));
    await user.click(screen.getByText("Опубликовать"));
    expect(await screen.findByRole("alert")).toHaveTextContent("другим сертификатом");
    expect(screen.getByRole("link")).toHaveAttribute("href", url);
    await user.click(screen.getByText("Отмена"));
    expect(screen.getByText("Заменить APK")).toBeVisible();
  });

  it("rejects an off-site download URL and allows a fresh lookup", async () => {
    vi.mocked(api.get).mockResolvedValueOnce({ ...release, download_path: "//external.example.com/file.apk" });
    const user = mount();
    await screen.findByRole("alert");
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
    await user.click(screen.getByText("Попробовать ещё раз"));
    expect(await screen.findByRole("link")).toHaveAttribute("href", url);
  });

  it("uses native save in the installed app and falls back to the browser when unavailable", async () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("PulseAndroid/1.2");
    const postMessage = vi.fn();
    vi.stubGlobal("PulseDownload", { postMessage });
    const user = mount();
    const link = await screen.findByRole("link");
    await user.click(link);
    expect(postMessage).toHaveBeenCalledWith(JSON.stringify({ url, name: "Pulse-CRM.apk" }));
    postMessage.mockImplementationOnce(() => { throw new Error("No bridge"); });
    await user.click(link);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText(/в браузере телефона/)).toBeVisible();
  });
});

describe("Android update banner", () => {
  function banner(agent: string) {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue(agent);
    const client = new QueryClient();
    render(<QueryClientProvider client={client}><AndroidUpdateBanner /></QueryClientProvider>);
    return client;
  }

  it("offers a signed release to legacy apps and opens the existing download dialog on request", async () => {
    const user = userEvent.setup();
    const postMessage = vi.fn();
    vi.stubGlobal("PulseDownload", { postMessage });
    banner("Mobile PulseAndroid/1.1");
    expect(await screen.findByRole("status")).toHaveTextContent("Доступна версия 1.2");
    expect(postMessage).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Обновить" }));
    expect(await screen.findByRole("link", { name: "Скачать APK" })).toHaveAttribute("href", url);
    expect(postMessage).not.toHaveBeenCalled();
  });

  it("uses build codes and only dismisses the offered version", async () => {
    const user = userEvent.setup();
    vi.mocked(api.get).mockResolvedValue({ ...release, version_code: 6, version_name: "1.4" });
    const client = banner("Mobile PulseAndroid/1.4 PulseBuild/5");
    await user.click(await screen.findByRole("button", { name: "Напомнить при следующем запуске" }));
    expect(screen.queryByRole("status")).toBeNull();
    await act(async () => {
      client.setQueryData(["android-release", "demo"], { ...release, version_code: 7, version_name: "1.5" });
    });
    expect(await screen.findByRole("status")).toHaveTextContent("Доступна версия 1.5");
  });

  it.each([
    ["PulseAndroid/1.2", release],
    ["PulseAndroid/1.4 PulseBuild/5", release],
    ["PulseAndroid/1.4 PulseBuild/5", null],
    ["PulseAndroid/1.0", { ...release, download_path: "https://example.org/untrusted.apk" }],
  ])("does not offer missing, older, current or invalid releases to %s", async (agent, published) => {
    vi.mocked(api.get).mockResolvedValue(published);
    const client = banner(agent);
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(screen.queryByRole("button", { name: "Обновить" })).toBeNull();
  });

  it("does not poll from a browser", () => {
    banner("Android Mobile Safari");
    expect(api.get).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
  });
});
