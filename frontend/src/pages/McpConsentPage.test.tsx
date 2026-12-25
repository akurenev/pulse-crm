import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../lib/api";
import McpConsentPage from "./McpConsentPage";

const { session } = vi.hoisted(() => ({
  session: { user: { id: "test-owner", role: "owner" }, workspace: { id: "test-workspace", name: "Тестовая CRM" } },
}));
vi.mock("../state/auth-store", () => ({ useAuth: () => ({ session }) }));
vi.mock("../lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../lib/api")>(),
  remoteEnabled: true,
}));

const endpoint = "/api/v1/admin/integrations/mcp/consent";
const request = vi.fn<typeof fetch>();
const replace = vi.fn();
const consent = {
  request_id: "test-only-request",
  client_host: "client.example.test",
  reports_available: true,
  records_available: true,
};
const response = { redirect_uri: "https://client.example.test/complete?code=test-only-value" };

function renderPage() {
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/mcp/consent"]}>
        <McpConsentPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

beforeEach(() => {
  request.mockReset();
  replace.mockReset();
  vi.stubGlobal("fetch", request);
  vi.stubGlobal("window", Object.create(window, { location: { value: { replace } } }));
  session.user.role = "owner";
  api.setCsrf("test-only-csrf");
});

afterEach(() => {
  cleanup();
  api.setCsrf("");
  vi.unstubAllGlobals();
});

describe("MCP OAuth consent", () => {
  it("requires the workspace owner without loading the authorization request", () => {
    session.user.role = "admin";
    renderPage();
    expect(screen.getByRole("alert")).toHaveTextContent("только владелец");
    expect(request).not.toHaveBeenCalled();
    expect(replace).not.toHaveBeenCalled();
  });

  it("shows the verified host and workspace, waits for confirmation and grants only reports by default", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json(consent)).mockResolvedValueOnce(Response.json(response));
    const client = renderPage();
    expect(await screen.findByText(consent.client_host)).toBeInTheDocument();
    expect(screen.getByText(session.workspace.name)).toBeInTheDocument();
    expect(screen.getByText(/30 дней/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    expect(screen.getByRole("checkbox")).toHaveAccessibleDescription(/персональные данные/);
    expect(document.body).not.toHaveTextContent(consent.request_id);
    expect(request).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Разрешить только сводки" }));
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ request_id: consent.request_id, approve: true, records_read: false }),
      headers: expect.objectContaining({ "X-CSRF-Token": "test-only-csrf" }),
    }));
    expect(replace).toHaveBeenCalledWith(response.redirect_uri);
    expect(JSON.stringify(client.getQueriesData({}))).not.toContain(response.redirect_uri);
    expect(client.getMutationCache().getAll()).toHaveLength(0);
  });

  it("requires explicit opt-in for a request limited to cards", async () => {
    const user = userEvent.setup();
    request.mockResolvedValueOnce(Response.json({ ...consent, reports_available: false }))
      .mockResolvedValueOnce(Response.json(response));
    renderPage();
    const allow = await screen.findByRole("button", { name: "Разрешить доступ" });
    expect(allow).toBeDisabled();
    expect(screen.queryByText(/Чтение сводок/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("checkbox"));
    await user.click(allow);
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "POST", body: JSON.stringify({ request_id: consent.request_id, approve: true, records_read: true }),
    }));
    expect(replace).toHaveBeenCalledWith(response.redirect_uri);
  });

  it("submits no records scope upon refusal even after checking it", async () => {
    const user = userEvent.setup();
    const denial = "https://client.example.test/complete?error=access_denied";
    request.mockResolvedValueOnce(Response.json(consent))
      .mockResolvedValueOnce(Response.json({ redirect_uri: denial }));
    renderPage();
    await user.click(await screen.findByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Отказать" }));
    expect(request).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({
      method: "POST", body: JSON.stringify({ request_id: consent.request_id, approve: false, records_read: false }),
    }));
    expect(replace).toHaveBeenCalledWith(denial);
  });

  it.each(["http://client.example.test/done", "https://wrong.example.test/done", "https://other@client.example.test/done"])(
    "does not redirect to an untrusted address %s",
    async (redirect_uri) => {
      const user = userEvent.setup();
      request.mockResolvedValueOnce(Response.json({ ...consent, records_available: false }))
        .mockResolvedValueOnce(Response.json({ redirect_uri }));
      renderPage();
      await user.click(await screen.findByRole("button", { name: "Разрешить только сводки" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("адрес возврата");
      expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
      expect(replace).not.toHaveBeenCalled();
    },
  );

  it("supports a manual retry after a network failure and never posts an expired request", async () => {
    const user = userEvent.setup();
    request.mockRejectedValueOnce(new Error("test-private-error"))
      .mockResolvedValueOnce(Response.json({ detail: "test-private-error" }, { status: 400 }));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Запрос недействителен"));
    expect(document.body).not.toHaveTextContent("test-private-error");
    expect(request.mock.calls.every(([, options]) => !options?.method)).toBe(true);
    expect(replace).not.toHaveBeenCalled();
  });
});
