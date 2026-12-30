import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { SupportReport } from "./analytics";
import SupportPage from "./SupportPage";

const get = vi.hoisted(() => vi.fn());
vi.mock("../../lib/api", () => ({ api: { get }, remoteEnabled: true, ApiError: class extends Error {} }));
vi.mock("../../state/auth-store", () => ({
  useAuth: () => ({ session: { user: { id: "test" }, workspace: { id: "demo", timezone: "UTC" } } }),
}));

const queues = [
  { id: "support", name: "Сервис", can_manage: true },
  { id: "other", name: "Чужая очередь", can_manage: false },
];

const sample: SupportReport = {
  as_of: "2026-03-08T10:00:00Z", timezone: "UTC", answered: 4, evaluated: 5, on_time: 4, average_seconds: 3720,
  daily: Array.from({ length: 7 }, (_, i) => ({ date: "2026-03-0" + (i + 2), opened: i, finished: 1 })),
  agents: [
    { id: "test", name: "Тестовый исполнитель", active: 10, waiting: 3, overdue: 0, finished: 7 },
    { id: null, name: null, active: 4, waiting: 0, overdue: 2, finished: 0 },
  ],
};

function show(url = "/support?view=analytics") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[url]}>
    <SupportPage />
  </MemoryRouter></QueryClientProvider>);
}

afterEach(cleanup);
beforeEach(() => { get.mockReset(); });

describe("Support analytics", () => {
  it("opens the dispatcher report, selects a day and scopes the API by queue and period", async () => {
    const user = userEvent.setup();
    get.mockImplementation(async (path: string) => {
      if (path === "/support/queues") return { items: queues };
      if (path.startsWith("/tickets")) return { items: [], next_cursor: null };
      return sample;
    });
    show("/support");
    await user.click(await screen.findByRole("link", { name: "Аналитика" }));
    expect(await screen.findByText("Тестовый исполнитель")).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith("/support/analytics?days=7", expect.anything());
    expect(screen.getByText("80 %")).toBeInTheDocument();
    expect(screen.getByText("1 ч 2 мин")).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Чужая очередь" })).toBeNull();
    const day = screen.getByRole("button", { name: "03.03, поступило 1, завершено 1" });
    await user.click(day);
    expect(day).toHaveAttribute("aria-pressed", "true");
    await user.selectOptions(screen.getByLabelText("Очередь"), "support");
    expect(get).toHaveBeenCalledWith("/support/analytics?days=7&queue_id=support", expect.anything());
    await user.selectOptions(screen.getByLabelText("Период"), "30");
    expect(get).toHaveBeenCalledWith("/support/analytics?days=30&queue_id=support", expect.anything());
    await user.click(screen.getByRole("link", { name: "Заявки" }));
    expect(await screen.findByRole("button", { name: "Новая заявка" })).toBeInTheDocument();
  });

  it("denies a direct link for an agent without requesting the report", async () => {
    get.mockResolvedValue({ items: [queues[1]] });
    show();
    expect(await screen.findByText(/диспетчерам своих очередей/)).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledWith("/support/queues", expect.anything());
  });

  it("shows a retryable remote error, and handles empty data without demo results", async () => {
    get.mockResolvedValueOnce({ items: queues }).mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ ...sample, agents: [], daily: [{ date: "2026-03-08", opened: 0, finished: 0 }] });
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent("Проверьте соединение");
    await userEvent.setup().click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText(/Нет заявок за период/)).toBeInTheDocument();
  });

  it("keeps current work visible when the chosen period has no incoming tickets", async () => {
    get.mockResolvedValueOnce({ items: queues }).mockResolvedValue({
      ...sample, answered: 0, evaluated: 0, on_time: 0, average_seconds: null,
      daily: [{ date: "2026-03-08", opened: 0, finished: 0 }],
      agents: [{ ...sample.agents[0], finished: 0 }],
    });
    show();
    expect(await screen.findByText("Тестовый исполнитель")).toBeInTheDocument();
    expect(screen.getByText("Пока нет ответов")).toBeInTheDocument();
    expect(screen.getByText("Нет данных для расчёта")).toBeInTheDocument();
    expect(screen.queryByText("0 %")).toBeNull();
  });
});
