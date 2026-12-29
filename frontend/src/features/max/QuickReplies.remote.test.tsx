import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../lib/api";
import { QuickRepliesSettings } from "./QuickReplies";
import { Thread } from "./Thread";
import type { Ticket, Topic } from "./model";

const api = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), upload: vi.fn(), post: vi.fn() }));
vi.mock("../../lib/api", async (original) => ({
  ...await original<typeof import("../../lib/api")>(), api, remoteEnabled: true,
}));
vi.mock("../../state/auth-store", () => ({
  useAuth: () => ({ session: { user: { id: "operator" }, workspace: { timezone: "UTC" } } }),
}));

const path = "/max/quick-replies";
const hello = { title: "Приветствие", body: "Чем могу помочь?" };
const thanks = { title: "Спасибо", body: "Благодарим за обращение." };
const topic: Topic = {
  id: "sale", kind: "sale", channel: "max", connection_name: "Тест", display_name: "Тестовый контакт", version: 2,
  unread: 0, preview: "", can_reply: true, can_transfer: true, transfer_count: 0,
};
const ticket: Ticket = {
  id: "ticket", topic_id: "support", unread: 0, number: 3, title: "Вопрос", queue_id: "queue", queue_name: "Тест",
  display_name: "Тест", status: "in_progress", priority: "normal", can_manage: false, can_claim: false,
  can_reply: true, version: 1, notes: [], members: [], created_at: "", first_response_due_at: "", last_message_at: "",
};
const button = (name: string) => screen.findByRole("button", { name });

function setup(children: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
  return userEvent.setup();
}

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  api.get.mockImplementation(async (url: string) => url.startsWith(path)
    ? { items: [hello, thanks], can_manage: false, version: 3 }
    : { items: [{ id: "in", direction: "inbound", body: "Вопрос", created_at: "2026-01-01T00:00:00Z", media: [] }] });
});

describe("MAX quick replies", () => {
  it("searches bodies and appends to a sales draft without sending or losing the file and quote", async () => {
    const user = setup(<Thread topic={topic} />);
    const text = screen.getByPlaceholderText(/Написать сообщение в MAX/);
    await user.click(await button("Ответить на сообщение"));
    await user.type(text, "Здравствуйте.");
    const file = new File(["Тест"], "test.txt", { type: "text/plain" });
    await user.upload(document.querySelector<HTMLInputElement>("input[type=file]")!, file);
    await user.click(await button("Быстрые ответы"));
    const search = await screen.findByLabelText("Найти быстрый ответ");
    expect(api.get).toHaveBeenCalledWith(path + "?topic_id=sale", expect.anything());
    expect(screen.queryByRole("button", { name: "Добавить ответ" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Изменить ·/ })).toBeNull();
    await user.type(search, "МОГУ");
    expect(screen.queryByText(thanks.title)).toBeNull();
    await user.click(await button("Вставить · Приветствие"));
    expect(text).toHaveValue("Здравствуйте.\n" + hello.body);
    await waitFor(() => expect(text).toHaveFocus());
    expect(api.upload).not.toHaveBeenCalled();
    await user.click(await button("Отправить"));
    await waitFor(() => expect(api.upload).toHaveBeenCalledTimes(1));
    const [url, data] = api.upload.mock.calls[0];
    expect(url).toBe("/topics/sale/messages");
    expect(data.get("body")).toBe("Здравствуйте.\n" + hello.body);
    expect(data.get("reply_to_id")).toBe("in");
    expect(data.get("file").name).toBe(file.name);
  });

  it("protects the message limit and keeps suggestions out of private notes", async () => {
    const user = setup(<Thread topic={{ ...topic, kind: "support", id: "support" }} ticket={ticket} />);
    await user.click(await button("Заметка команды"));
    expect(screen.queryByRole("button", { name: "Быстрые ответы" })).toBeNull();
    await user.click(await button("Ответ в MAX"));
    const text = screen.getByPlaceholderText(/Написать в MAX по заявке/);
    const long = "я".repeat(3900 - hello.body.length);
    fireEvent.change(text, { target: { value: long } });
    await user.click(await button("Быстрые ответы"));
    await user.click(await button("Вставить · Приветствие"));
    expect(await screen.findByRole("alert")).toHaveTextContent("больше 3900");
    expect(text).toHaveValue(long);
    await user.click(await button("Закрыть"));
    fireEvent.change(text, { target: { value: long.slice(1) } });
    await user.click(await button("Быстрые ответы"));
    await user.click(await button("Вставить · Приветствие"));
    expect(text).toHaveValue(long.slice(1) + "\n" + hello.body);
    expect(api.get).toHaveBeenCalledWith(path + "?topic_id=support", expect.anything());
    expect(api.upload).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
  });

  it("manages the shared list, validates duplicates and confirms deleting a filtered item", async () => {
    api.get.mockResolvedValue({ can_manage: true, version: 1, items: [hello] });
    api.put.mockImplementation(async (_, { items, expected_version }) =>
      ({ can_manage: true, items, version: expected_version + 1 }));
    const user = setup(<QuickRepliesSettings />);
    await user.click(await button("Быстрые ответы"));
    await user.click(await button("Добавить ответ"));
    await user.type(screen.getByLabelText("Название"), "ПРИВЕТСТВИЕ");
    await user.type(screen.getByLabelText("Текст ответа"), thanks.body);
    expect(await button("Сохранить")).toBeDisabled();
    await user.clear(screen.getByLabelText("Название"));
    await user.type(screen.getByLabelText("Название"), thanks.title);
    await user.click(await button("Сохранить"));
    expect(api.put).toHaveBeenCalledWith(path, { expected_version: 1, items: [hello, thanks] });
    await user.click(await button("Изменить · Спасибо"));
    await user.type(screen.getByLabelText("Текст ответа"), " До встречи!");
    await user.click(await button("Сохранить"));
    expect(api.put).toHaveBeenCalledWith(path, {
      expected_version: 2, items: [hello, { ...thanks, body: thanks.body + " До встречи!" }],
    });
    await user.type(await screen.findByLabelText("Найти быстрый ответ"), "спасибо");
    await user.click(await button("Изменить · Спасибо"));
    await user.click(await button("Удалить"));
    await user.click(await button("Отмена"));
    expect(api.put).toHaveBeenCalledTimes(2);
    await user.click(await button("Удалить"));
    await user.click(await button("Удалить ответ"));
    expect(api.put).toHaveBeenCalledWith(path, { expected_version: 3, items: [hello] });
    expect(await button("Изменить · Приветствие")).toBeVisible();
    expect(screen.queryByText("Спасибо")).toBeNull();
  });

  it("keeps a conflicting edit visible and reloads instead of overwriting a newer version", async () => {
    api.get.mockResolvedValueOnce({ can_manage: true, version: 1, items: [hello] })
      .mockResolvedValueOnce({ can_manage: true, version: 2, items: [] });
    api.put.mockRejectedValue(new ApiError("Conflict", 409));
    const user = setup(<QuickRepliesSettings />);
    await user.click(await button("Быстрые ответы"));
    await user.click(await button("Изменить · Приветствие"));
    await user.type(screen.getByLabelText("Текст ответа"), " Тест");
    await user.click(await button("Сохранить"));
    await screen.findByRole("alert");
    expect(screen.getByLabelText("Текст ответа")).toHaveValue(hello.body + " Тест");
    await user.click(await button("Обновить список"));
    expect(await screen.findByText("Быстрых ответов пока нет")).toBeVisible();
    expect(api.put).toHaveBeenCalledTimes(1);
  });
});
