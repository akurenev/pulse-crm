import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation } from "react-router-dom";

import App from "./App";

const authState = vi.hoisted(() => ({ status: "anonymous" as "anonymous" | "authenticated", session: null as null | {
  user: { id: string; email: string; full_name: string; role: "owner" | "admin" | "manager" | "employee" };
  workspace: { id: string; name: string; slug: string; timezone: string; currency: string };
  csrf_token: string;
} }));

vi.mock("./state/auth-store", () => ({
  useAuth: () => ({ ...authState, login: vi.fn(), logout: vi.fn() }),
}));

function LocationProbe() {
  const location = useLocation();
  const from = location.state && typeof location.state === "object" && "from" in location.state
    ? location.state.from
    : "";
  return <output aria-label="Маршрут входа">{`${location.pathname}|${String(from)}`}</output>;
}

beforeEach(() => {
  authState.status = "anonymous";
  authState.session = null;
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderApp(initialEntry: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <App />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("authentication routing", () => {
  it("moves the server controls into the Android account menu only after login", async () => {
    const postMessage = vi.fn();
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("PulseAndroid/1.3");
    vi.stubGlobal("PulseServerMenu", { postMessage });
    const login = renderApp("/login");
    expect(postMessage).not.toHaveBeenCalled();
    login.unmount();

    authState.status = "authenticated";
    authState.session = {
      user: { id: "demo", email: "demo@example.com", full_name: "Тест", role: "employee" },
      workspace: { id: "workspace-test", name: "Test", slug: "test", timezone: "UTC", currency: "RUB" },
      csrf_token: "",
    };
    const user = userEvent.setup();
    const workspace = renderApp("/deals");
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith("ready"));
    await user.click(screen.getAllByRole("button", { name: "Аккаунт Тест" })[0]);
    await user.click(await screen.findByRole("menuitem", { name: "Сервер CRM" }));
    expect(postMessage).toHaveBeenLastCalledWith("open");
    workspace.unmount();
    expect(postMessage).toHaveBeenLastCalledWith("signed-out");
  });

  it("returns to MCP consent after login without carrying parameters", async () => {
    renderApp("/mcp/consent?client=ignored#ignored");
    await waitFor(() => expect(screen.getByRole("status", { name: "Маршрут входа" }).textContent)
      .toBe("/login|/mcp/consent"));
  });

  it("preserves a protected deep link while redirecting an expired session to login", async () => {
    renderApp("/deals?deal=deal-123");

    await waitFor(() => expect(screen.getByRole("status", { name: "Маршрут входа" }))
      .toHaveTextContent("/login|/deals?deal=deal-123"));
  });

  it("redirects employees away from settings", async () => {
    authState.status = "authenticated";
    authState.session = {
      user: { id: "user-employee", email: "employee@example.com", full_name: "Текущий Сотрудник", role: "employee" },
      workspace: { id: "workspace-test", name: "Test", slug: "test", timezone: "UTC", currency: "RUB" },
      csrf_token: "",
    };

    renderApp("/settings");

    await waitFor(() => expect(screen.getByRole("status", { name: "Маршрут входа" })).toHaveTextContent("/deals|"));
    expect(screen.queryByRole("heading", { name: "Настройки" })).not.toBeInTheDocument();
  });
});
