import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { pipeline } from "../../data/demo";
import type { ApiChannelConnection } from "../../types/api";
import DialogsPage from "./DialogsPage";
import { MaxEditor } from "./Settings";
import SupportPage from "./SupportPage";
import { Thread } from "./Thread";
import type { Topic } from "./model";

const api = vi.hoisted(() => ({ get: vi.fn(), patch: vi.fn(), upload: vi.fn(), post: vi.fn() }));
vi.mock("../../lib/api", () => ({ api, remoteEnabled: true, ApiError: class extends Error {} }));
vi.mock("../../state/auth-store", () => ({
  useAuth: () => ({ session: { user: { id: "operator" }, workspace: { timezone: "UTC" } } }),
}));

function renderInApp(children: React.ReactNode, path = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>{children}</MemoryRouter></QueryClientProvider>);
}

const topic: Topic = {
  id: "sale", kind: "sale", channel: "max", connection_name: "Тест", display_name: "Демо-магазин", version: 4,
  unread: 0, preview: "", can_reply: true, can_transfer: true, transfer_count: 0,
};
const record = { id: "message", topic_id: "sale", body: "Вопрос", created_at: "2026-09-20T10:00:00Z", media: [] };

afterEach(cleanup);
beforeEach(() => { vi.resetAllMocks(); });

describe("MAX transport and authorization", () => {
  it("copies a public link for the chosen bot and selects it when clipboard permission is denied", async () => {
    const user = userEvent.setup();
    const links = [
      { name: "Сервис", url: "https://max.example.test/service_bot" },
      { name: "Заказы", url: "https://max.example.test/orders_bot" },
    ];
    api.get.mockImplementation(async (path: string) => path === "/max/invites/public-links" ? links : { items: [] });
    renderInApp(<DialogsPage />, "/dialogs");
    await user.click(await screen.findByRole("button", { name: "Ссылка на бота" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Ссылка на бота MAX" }));
    const buttons = dialog.getAllByRole("button", { name: "Копировать" });
    await user.click(buttons[1]);
    expect(await navigator.clipboard.readText()).toBe(links[1].url);
    const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("denied"));
    await user.click(buttons[0]);
    await dialog.findByText(/Скопируйте выделенную ссылку/);
    const input = dialog.getByLabelText("Сервис") as HTMLInputElement;
    expect(input).toHaveFocus();
    expect(input.value.slice(input.selectionStart!, input.selectionEnd!)).toBe(links[0].url);
    expect(api.post).not.toHaveBeenCalled();
    write.mockRestore();
  });

  it("does not auto-open the first result and keeps a selected conversation open after reading", async () => {
    const user = userEvent.setup();
    let unread = 2;
    api.get.mockImplementation(async (url: string) => {
      if (url === "/topics/summary") return { dialogs_unread: unread, review: 0 };
      if (url === "/topics/sale") return { ...topic, unread };
      if (url === "/topics/sale/messages") return { items: [{ ...record, direction: "inbound", status: "received" }] };
      if (url === "/max/invites/public-links") return [];
      return { items: unread ? [{ ...topic, unread }] : [], next_cursor: null };
    });
    api.post.mockImplementation(async () => { unread = 0; });
    renderInApp(<DialogsPage />, "/dialogs");
    await screen.findByText("Демо-магазин");
    expect(api.get).not.toHaveBeenCalledWith("/topics/sale", expect.anything());
    const filter = screen.getByRole("button", { name: "Непрочитанные сообщения" });
    await user.click(filter);
    expect(api.get).toHaveBeenCalledWith("/topics?scope=unread", expect.anything());
    await user.click(await screen.findByRole("button", { name: /Демо-магазин/ }));
    await screen.findByText("Непрочитанных сообщений нет");
    expect(api.post).toHaveBeenCalledWith("/topics/sale/read", { message_id: "message" });
    expect(screen.getByText("Вопрос")).toBeVisible();
    expect(filter).toHaveAttribute("aria-pressed", "true");
  });

  it("waits for a visible tab and acknowledges each loaded position only once", async () => {
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    try {
      api.get.mockResolvedValue({ items: [{ ...record, direction: "inbound", status: "received" }] });
      renderInApp(<Thread topic={{ ...topic, unread: 1 }} />);
      await screen.findByText("Вопрос");
      expect(api.post).not.toHaveBeenCalled();
      hidden.mockReturnValue(false);
      fireEvent(document, new Event("visibilitychange"));
      await waitFor(() => expect(api.post).toHaveBeenCalledWith("/topics/sale/read", { message_id: "message" }));
      fireEvent(document, new Event("visibilitychange"));
      expect(api.post).toHaveBeenCalledTimes(1);
    } finally {
      hidden.mockRestore();
    }
  });

  it("sorts the whole queue on the server and leaves all available queues in the filter", async () => {
    api.get.mockImplementation(async (url: string) => url === "/support/queues"
      ? { items: [{ id: "duty", name: "Дежурная", can_manage: false }] }
      : { items: [], next_cursor: null });
    renderInApp(<SupportPage />, "/support");
    expect(await screen.findByRole("option", { name: "Дежурная" })).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith("/tickets?status=open&sort=due", expect.anything());
    await userEvent.setup().click(screen.getByRole("button", { name: "Первый ответ" }));
    expect(api.get).toHaveBeenCalledWith("/tickets?status=open&sort=reverse", expect.anything());
    await userEvent.setup().click(screen.getByRole("button", { name: "Непрочитанные сообщения" }));
    expect(api.get).toHaveBeenCalledWith("/tickets?status=all&scope=unread&sort=reverse", expect.anything());
  });

  it("allows a dispatcher to discuss another agent's ticket and transfer only to managed queues", async () => {
    const user = userEvent.setup();
    api.get.mockImplementation(async (url: string) => {
      if (url === "/support/queues") return { items: [
        { id: "duty", name: "Дежурная", can_manage: false },
        { id: "managed", name: "Управляемая", can_manage: true },
      ] };
      if (url === "/topics/support") return { ...topic, kind: "support", id: "support", can_reply: false };
      if (url.endsWith("/messages")) return { items: [], next_cursor: null };
      return {
        id: "working", number: 2, title: "Проверка", status: "in_progress", topic_id: "support", version: 2,
        queue_id: "help", queue_name: "Помощь", display_name: "Клиент MAX", priority: "normal", can_claim: false,
        can_manage: true, can_reply: false, first_response_due_at: "2026-12-20T10:00:00Z", notes: [], members: [],
      };
    });
    renderInApp(<SupportPage />, "/support?ticket=working");
    expect(await screen.findByRole("button", { name: "Ответ в MAX" })).toBeDisabled();
    expect(screen.getByPlaceholderText("Написать заметку команде")).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Передать" }));
    const modal = within(screen.getByRole("dialog"));
    await modal.findByRole("option", { name: "Управляемая" });
    expect(modal.queryByRole("option", { name: "Дежурная" })).not.toBeInTheDocument();
    await user.selectOptions(modal.getByLabelText("Очередь"), "managed");
    await user.click(modal.getByRole("button", { name: "Сохранить" }));
    expect(api.patch).toHaveBeenCalledWith("/tickets/working", { expected_version: 2, queue_id: "managed", assignee_id: null });
  });

  it("does not request a restricted topic or expose a reply before claiming it", async () => {
    api.get.mockResolvedValue({
      id: "new", number: 1, title: "Новая заявка", status: "new", topic_id: "private",
      queue_name: "Помощь", display_name: "Клиент MAX", priority: "normal", can_claim: true,
      can_manage: false, can_reply: false, first_response_due_at: "2026-12-20T10:00:00Z",
    });
    renderInApp(<SupportPage />, "/support?ticket=new");
    expect(await screen.findByText(/Возьмите заявку/)).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledTimes(1);
    expect(api.get.mock.calls[0][0]).toBe("/tickets/new");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("sends only to the selected topic and reuses the request key after a network failure", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValue({ items: [{ ...record, direction: "inbound", status: "received" }] });
    api.upload.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({});
    renderInApp(<Thread topic={topic} />);
    await user.click(await screen.findByRole("button", { name: "Ответить на сообщение" }));
    const input = screen.getByPlaceholderText(/Написать сообщение в MAX/);
    await user.type(input, "Ответ");
    const submit = screen.getByRole("button", { name: "Отправить" });
    await user.click(submit);
    await screen.findByRole("alert");
    expect(input).toHaveValue("Ответ");
    await user.click(submit);
    await waitFor(() => expect(input).toHaveValue(""));
    expect(api.upload.mock.calls.map(([url]) => url)).toEqual(["/topics/sale/messages", "/topics/sale/messages"]);
    const first = Object.fromEntries(api.upload.mock.calls[0][1]);
    expect(first).toEqual({ expected_version: "4", body: "Ответ", reply_to_id: "message", client_key: expect.any(String) });
    expect(api.upload.mock.calls[1][1].get("client_key")).toBe(first.client_key);
  });

  it("requires confirmation before retrying an unknown delivery", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValue({ items: [{ ...record, status: "unknown", direction: "outbound" }] });
    renderInApp(<Thread topic={topic} />);
    const retry = await screen.findByRole("button", { name: "Повторить с подтверждением" });
    expect(retry).toBeDisabled();
    await user.click(screen.getByLabelText("Подтверждаю риск повтора"));
    await user.click(retry);
    expect(api.post).toHaveBeenCalledWith("/messages/message/retry?confirm_unknown=true", {});
  });

  it("edits the local transcript without queueing a client message", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValue({ items: [{ ...record, direction: "inbound", status: "received", media: [{
      id: "voice", kind: "audio", status: "ready", asr_status: "ready", duration_seconds: 5,
      words: [], transcript: "Автоматический текст", version: 3,
    }] }] });
    renderInApp(<Thread topic={topic} />);
    await user.click(await screen.findByRole("button", { name: "Показать расшифровку" }));
    await user.click(screen.getByRole("button", { name: "Исправить" }));
    fireEvent.change(screen.getByLabelText("Исправить текст"), { target: { value: "Уточнённый текст" } });
    await user.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(api.patch).toHaveBeenCalledWith("/max/media/voice/transcript", { version: 3, text: "Уточнённый текст" });
    expect(api.post).not.toHaveBeenCalled();
    expect(api.upload).not.toHaveBeenCalled();
  });

  it("preserves stored credentials and confirms a conflicting subscription", async () => {
    const user = userEvent.setup();
    const channel: ApiChannelConnection = {
      id: "test", name: "Тестовый канал", kind: "max", status: "active", settings: { max_mode: "mixed", max_queue_id: "help", max_asr_minutes: 10, max_asr_enabled: true },
      version: 7, default_assignee_id: null, default_pipeline_id: pipeline.id, default_stage_id: "new",
      has_credentials: true, last_error: null, last_healthcheck_at: null, created_at: "", updated_at: "",
    };
    api.get.mockResolvedValue({ items: [{ id: "help", name: "Помощь" }] });
    api.patch.mockResolvedValue({ ...channel, version: 8 });
    api.post.mockResolvedValue({ healthy: true, foreign_subscription: true, subscribed: false, tinyasr_available: false });
    renderInApp(<MaxEditor channel={channel} pipelines={[pipeline]} users={[]} defaultPipelineId={pipeline.id} onCancel={vi.fn()} onCreated={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Продолжить" }));
    await screen.findByRole("option", { name: "Помощь" });
    await user.click(screen.getByRole("button", { name: "Сохранить канал" }));
    const editor = within(screen.getByRole("region", { name: "Настройки канала MAX" }));
    await user.click(await editor.findByRole("button", { name: "Проверить" }));
    expect(api.patch.mock.calls[0][1]).toMatchObject({ expected_version: 7, settings: channel.settings });
    expect(api.patch.mock.calls[0][1]).not.toHaveProperty("credentials");
    expect(await editor.findByText(/Модель недоступна/)).toBeVisible();
    const subscribe = screen.getByRole("button", { name: "Зарегистрировать вебхук" });
    expect(subscribe).toBeDisabled();
    await user.click(editor.getByRole("checkbox"));
    await user.click(subscribe);
    expect(api.post).toHaveBeenLastCalledWith("/admin/integrations/channels/test/max/subscribe?confirm_other=true", {});
  });
});
