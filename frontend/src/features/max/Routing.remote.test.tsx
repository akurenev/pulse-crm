import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { Routing } from "./Routing";
import type { Topic } from "./model";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../../lib/api", () => ({ api, remoteEnabled: true, ApiError: class extends Error {} }));
vi.mock("../../state/crm-store", async () => {
  const { pipeline } = await import("../../data/demo");
  return { useCrm: () => ({ pipelines: [pipeline] }) };
});

afterEach(cleanup);

it("keeps the current contact when routing to an open deal without contacts", async () => {
  const user = userEvent.setup();
  const topic: Topic = {
    id: "review", kind: "review", channel: "max", connection_name: "Тест", contact_id: "client",
    display_name: "Тестовый клиент", version: 2, unread: 0, preview: "", can_reply: false,
    can_transfer: false, transfer_count: 0,
  };
  api.get.mockImplementation(async (url: string) => {
    if (url.endsWith("/messages")) return { items: [{ id: "message" }] };
    if (url.startsWith("/contacts/client/deals?")) {
      return { items: [{ id: "linked", title: "Заказ клиента", stage_id: "new", contact_ids: ["client"] }] };
    }
    return { items: [
      { id: "free", title: "Свободная сделка", stage_id: "new", contact_ids: [] },
      { id: "closed", title: "Закрытая сделка", stage_id: "won", contact_ids: [] },
      { id: "other", title: "Другой клиент", stage_id: "new", contact_ids: ["other"] },
    ] };
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <Routing mode="deal" topic={topic} close={vi.fn()} done={vi.fn()} />
  </QueryClientProvider>);
  const submit = screen.getByRole("button", { name: "Привязать к сделке" });
  await user.click(await screen.findByRole("radio", { name: /Заказ клиента/ }));
  expect(submit).toBeEnabled();
  await user.click(screen.getByRole("button", { name: "Без контактов" }));
  await screen.findByText("Свободная сделка");
  expect(submit).toBeDisabled();
  expect(screen.getAllByRole("radio")).toHaveLength(1);
  await user.type(screen.getByRole("searchbox"), "своб");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(
    "/deals?search=" + encodeURIComponent("своб") + "&without_contacts=true&limit=100", expect.anything(),
  ));
  await user.click(await screen.findByRole("radio", { name: /Свободная сделка/ }));
  await user.click(submit);
  expect(api.post).toHaveBeenCalledWith("/topics/review/resolve", { expected_version: 2, deal_id: "free" });
});
