import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../lib/api";
import { McpSettings } from "./McpSettings";

const { session } = vi.hoisted(() => ({
  session: { user: { id: "test-owner", role: "owner" }, workspace: { id: "test-workspace" } },
}));
vi.mock("../state/auth-store", () => ({ useAuth: () => ({ session }) }));
vi.mock("../lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../lib/api")>(),
  remoteEnabled: true,
}));

const endpoint = "/api/v1/admin/integrations/mcp";
const request = vi.fn<typeof fetch>();
const expires = "2099-05-31T12:00:00Z";
const base = {
  enabled: true,
  records_enabled: false,
  records_read: false,
  oauth_enabled: false,
  oauth_connections: [],
  expires_at: null,
};
const issued = { token: "test-only-value", expires_at: expires, records_read: false };

function renderSettings() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = () => <QueryClientProvider client={client}><McpSettings /></QueryClientProvider>;
  const { rerender } = render(view());
  return { client, refresh: () => rerender(view()) };
}

beforeEach(() => {
  request.mockReset();
  vi.stubGlobal("fetch", request);
  session.user.role = "owner";
  session.workspace.id = "test-workspace";
  api.setCsrf("test-only-csrf");
});

afterEach(() => {
  cleanup();
  api.setCsrf("");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("MCP owner settings", () => {
  it.each(["admin", "manager", "employee"])("does not load or render the panel for %s", (role) => {
    session.user.role = role;
    renderSettings();
    expect(screen.queryByRole("heading", { name: /MCP/ })).not.toBeInTheDocument();
    expect(request).not.toHaveBeenCalled();
  });

  it("issues a single-use display, copies the URL and token separately and never caches the token", async () => {
    const user = userEvent.setup();
    const storageWrites = vi.spyOn(Storage.prototype, "setItem");
    request.mockResolvedValueOnce(Response.json(base))
      .mockResolvedValueOnce(Response.json(issued));
    const { client, refresh } = renderSettings();

    await user.click(await screen.findByRole("button", { name: "Копировать адрес сервера" }));
    expect(await navigator.clipboard.readText()).toBe(`${window.location.origin}/api/v1/mcp`);
    expect(screen.getByText("Authorization: Bearer <токен>")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByText(/ChatGPT/)).not.toBeInTheDocument();
    expect(screen.getByText(/Не вставляйте токен в чат/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Создать токен" }));
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "POST", body: JSON.stringify({ expected_expires_at: null, records_read: false }),
      headers: expect.objectContaining({ "X-CSRF-Token": "test-only-csrf" }),
    }));
    expect(await screen.findByText(issued.token)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Копировать токен MCP" }));
    expect(await navigator.clipboard.readText()).toBe(issued.token);
    expect(JSON.stringify(client.getQueriesData({}))).not.toContain(issued.token);
    expect(client.getMutationCache().getAll()).toHaveLength(0);
    expect(storageWrites).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Скрыть токен" }));
    refresh();
    expect(screen.queryByText(issued.token)).not.toBeInTheDocument();
    expect(screen.getByText("Токен активен")).toBeInTheDocument();
    expect(screen.getByText(/Срок действия токена до/)).toBeInTheDocument();
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("requires a fresh opt-in for records on issue, replacement and after cancelling replacement", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({ ...base, records_enabled: true }))
      .mockResolvedValueOnce(Response.json({ ...issued, records_read: true }))
      .mockResolvedValueOnce(Response.json({ ...issued, expires_at: "2099-06-01T12:00:00Z" }));
    renderSettings();
    const consent = await screen.findByRole("checkbox", { name: /Разрешить чтение сделок/ });
    expect(consent).not.toBeChecked();
    expect(consent).toHaveAccessibleDescription(/персональные данные/);
    await user.click(consent);
    await user.click(screen.getByRole("button", { name: "Создать токен" }));
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "POST", body: JSON.stringify({ expected_expires_at: null, records_read: true }),
    }));
    await user.click(await screen.findByRole("button", { name: "Скрыть токен" }));
    expect(screen.getByText(/Сводки и карточки/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Заменить токен" }));
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Отмена" }));
    await user.click(screen.getByRole("button", { name: "Заменить токен" }));
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Подтвердить замену" }));
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "POST", body: JSON.stringify({ expected_expires_at: expires, records_read: false }),
    }));
    expect(await screen.findByText(/Только сводки/)).toBeInTheDocument();
  });

  it("lists OAuth grants separately and only revokes the confirmed connection", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({
      ...base,
      oauth_enabled: true,
      records_enabled: true,
      expires_at: expires,
      oauth_connections: [
        { id: "grant-first", client_host: "first.example.test", reports_read: true, records_read: true, expires_at: expires },
        { id: "grant-second", client_host: "second.example.test", reports_read: false, records_read: true, expires_at: expires },
      ],
    })).mockResolvedValueOnce(new Response(null, { status: 204 }));
    renderSettings();
    expect(await screen.findByRole("heading", { name: /ChatGPT/ })).toBeInTheDocument();
    expect(screen.getAllByText(`${window.location.origin}/api/v1/mcp`)).toHaveLength(1);
    expect(screen.getByText(/Сводки и карточки/)).toBeInTheDocument();
    expect(screen.getByText(/Только карточки/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Отозвать доступ для first.example.test" }));
    await user.click(screen.getByRole("button", { name: "Отмена" }));
    await user.click(screen.getByRole("button", { name: "Отозвать доступ для second.example.test" }));
    expect(request).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Подтвердить отзыв" }));
    expect(request).toHaveBeenLastCalledWith(`${endpoint}/oauth/grant-second`, expect.objectContaining({
      method: "DELETE", headers: expect.objectContaining({ "X-CSRF-Token": "test-only-csrf" }),
    }));
    expect(screen.queryByText("second.example.test")).not.toBeInTheDocument();
    expect(screen.getByText("first.example.test")).toBeInTheDocument();
    expect(screen.getByText("Токен активен")).toBeInTheDocument();
  });

  it("still permits cleanup of existing grants when OAuth or card access is disabled", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({
      ...base,
      oauth_connections: [
        { id: "test-grant", client_host: "client.example.test", reports_read: false, records_read: true, expires_at: expires },
      ],
    })).mockResolvedValueOnce(new Response(null, { status: 204 }));
    renderSettings();
    expect(await screen.findByText(/Чтение карточек отключено/)).toBeInTheDocument();
    expect(screen.getByText(/Доступ через OAuth отключён/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Отозвать доступ для client.example.test" }));
    await user.click(screen.getByRole("button", { name: "Подтвердить отзыв" }));
    expect(screen.queryByText("client.example.test")).not.toBeInTheDocument();
    expect(screen.queryByText(/Доступ через OAuth отключён/)).not.toBeInTheDocument();
  });

  it("confirms replacement, handles denied clipboard access and discards the token on a workspace change", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({ ...base, expires_at: "2099-01-01T12:00:00Z" }))
      .mockResolvedValueOnce(Response.json(issued))
      .mockResolvedValueOnce(Response.json({ ...base, expires_at: expires }));
    const { refresh } = renderSettings();
    await user.click(await screen.findByRole("button", { name: "Заменить токен" }));
    expect(screen.getByText(/Старый сразу перестанет работать/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Отмена" }));
    await user.click(screen.getByRole("button", { name: "Заменить токен" }));
    expect(request).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Подтвердить замену" }));
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "POST", body: JSON.stringify({ expected_expires_at: "2099-01-01T12:00:00Z", records_read: false }),
    }));
    expect(await screen.findByText(issued.token)).toBeInTheDocument();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("denied"));
    await user.click(screen.getByRole("button", { name: "Копировать токен MCP" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("скопируйте вручную");

    session.workspace.id = "another-test-workspace";
    refresh();
    expect(await screen.findByText("Токен активен")).toBeInTheDocument();
    expect(screen.queryByText(issued.token)).not.toBeInTheDocument();
  });

  it("allows only confirmed revocation when the server is disabled", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({ ...base, enabled: false, expires_at: expires }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    renderSettings();
    expect(await screen.findByText("Отключено на сервере")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Заменить токен" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Отозвать токен" }));
    await user.click(screen.getByRole("button", { name: "Отмена" }));
    await user.click(screen.getByRole("button", { name: "Отозвать токен" }));
    expect(request).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Подтвердить отзыв" }));
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "DELETE", body: JSON.stringify({ expected_expires_at: expires }),
      headers: expect.objectContaining({ "X-CSRF-Token": "test-only-csrf" }),
    }));
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("refreshes the status on a 409 without retrying a change from a stale tab", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({ ...base, expires_at: expires }))
      .mockResolvedValueOnce(Response.json({ detail: "test-conflict" }, { status: 409 }))
      .mockResolvedValueOnce(Response.json(base));
    renderSettings();
    await user.click(await screen.findByRole("button", { name: "Заменить токен" }));
    await user.click(screen.getByRole("button", { name: "Подтвердить замену" }));
    expect(await screen.findByRole("button", { name: "Создать токен" })).toBeEnabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Статус подключения изменился");
    expect(request.mock.calls.map(([, options]) => options?.method ?? "GET")).toEqual(["GET", "POST", "GET"]);
  });

  it("drops a pending confirmation when a status refresh reveals a newer token", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({ ...base, expires_at: expires }))
      .mockResolvedValueOnce(Response.json({ ...base, expires_at: "2099-06-01T12:00:00Z" }));
    const { client } = renderSettings();
    await user.click(await screen.findByRole("button", { name: "Отозвать токен" }));
    expect(screen.getByRole("button", { name: "Подтвердить отзыв" })).toBeInTheDocument();
    await client.refetchQueries();
    expect(await screen.findByRole("button", { name: "Отозвать токен" })).toBeEnabled();
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("retries a failed status check and suppresses raw API errors", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({ detail: "test-private-error" }, { status: 503 }))
      .mockResolvedValueOnce(Response.json(base))
      .mockResolvedValueOnce(Response.json({ detail: "test-private-error" }, { status: 403 }))
      .mockResolvedValueOnce(Response.json({ ...base, enabled: false, expires_at: null }));
    renderSettings();
    await user.click(await screen.findByRole("button", { name: "Повторить" }));
    await user.click(await screen.findByRole("button", { name: "Создать токен" }));
    expect(await screen.findByText("Отключено на сервере")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Не удалось получить токен");
    expect(document.body).not.toHaveTextContent("test-private-error");
  });
});
