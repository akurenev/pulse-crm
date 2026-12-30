import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { demoDraft, demoMailAccount, demoMailFolders, demoMailMessages } from "../features/mail/demo";
import { ApiError } from "../lib/api";
import type { MailAccount, MailMessage } from "../types/mail";
import MailPage from "./MailPage";

const mode = vi.hoisted(() => ({ remote: true }));
const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(), upload: vi.fn() }));
vi.mock("../lib/api", () => ({
  get remoteEnabled() { return mode.remote; }, api: mocks,
  ApiError: class ApiError extends Error { constructor(message: string, public readonly status: number) { super(message); } },
}));
vi.mock("../features/mail/MailCrmActions", () => ({ MailCrmActions: () => null }));
vi.mock("../state/crm-store", () => ({ useCrm: () => ({ deals: [{ id: "deal-test", title: "Тестовая сделка" }], currentUser: { id: "employee-test", name: "Тестовый сотрудник" }, pipelines: [] }) }));

const storageSet = vi.fn();
let messages: MailMessage[];
let record: MailMessage;
const account = { ...demoMailAccount, has_credentials: true };
const second = { ...account, id: "sales", email: "sales@example.com", is_default: false };
const disabled = { ...account, id: "old", email: "old@example.com", status: "disabled" as const, has_credentials: false, is_default: false };
let accounts: MailAccount[];

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return { ...render(<MemoryRouter><QueryClientProvider client={client}><MailPage /></QueryClientProvider></MemoryRouter>), client };
}

beforeEach(() => {
  mode.remote = true;
  accounts = [account];
  storageSet.mockReset();
  vi.stubGlobal("localStorage", { setItem: storageSet });
  Object.values(mocks).forEach((mock) => mock.mockReset());
  record = { ...demoMailMessages[0], is_read: true, body_html: '<img src="https://example.com/tracker" onerror="alert(1)">', version: 3 };
  messages = [record];
  mocks.get.mockImplementation((path: string) => {
    if (path === "/mail/accounts") return Promise.resolve({ items: accounts });
    if (path.endsWith("/folders")) return Promise.resolve({ items: demoMailFolders });
    if (path.includes("/messages?")) return Promise.resolve({ items: messages, next_cursor: null });
    if (path.startsWith("/mail/messages/")) return Promise.resolve(record);
    if (path.startsWith("/deals?")) return Promise.resolve({ items: [{ id: "deal-test", title: "Тестовая сделка" }], next_cursor: null });
    return Promise.reject(new Error(`Unexpected GET ${path}`));
  });
  mocks.patch.mockImplementation((_path: string, body: Partial<MailMessage>) => { record = { ...record, ...body, version: record.version + 1 }; return Promise.resolve(record); });
  mocks.delete.mockResolvedValue(undefined);
  mocks.post.mockImplementation((path: string) => path.endsWith("/link") ? Promise.resolve({ deal_id: "deal-test", note_id: "note-test" }) : Promise.reject(new Error(`Unexpected POST ${path}`)));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function preferences(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Управление почтой" }));
  await user.click(await screen.findByRole("menuitem", { name: "Порядок и основной ящик" }));
  return within(await screen.findByRole("dialog", { name: "Порядок и основной ящик" }));
}

describe("personal mailbox preferences", () => {
  it("orders the full list independently of the default, keeping the current account until next visit", async () => {
    const user = userEvent.setup();
    accounts = [{ ...account, is_default: false }, { ...second, is_default: true }, disabled];
    const page = renderPage();
    const picker = await screen.findByRole("combobox", { name: "Мой ящик" });
    expect(picker).toHaveValue(second.id);
    const dialog = await preferences(user);
    expect(dialog.getByRole("radio", { name: /old@example.com/ })).toBeDisabled();
    expect(dialog.getByRole("radio", { name: /sales@example.com/ })).toBeChecked();
    expect(dialog.getByRole("button", { name: "Переместить выше — employee@example.com" })).toBeDisabled();
    await user.click(dialog.getByRole("button", { name: "Переместить выше — sales@example.com" }));
    await user.click(dialog.getByRole("radio", { name: "Основной ящик — employee@example.com" }));
    accounts = [second, account, disabled];
    mocks.put.mockResolvedValueOnce({ items: accounts });
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    await screen.findByText("Настройки ящиков сохранены.");
    expect(mocks.put).toHaveBeenCalledExactlyOnceWith("/mail/accounts/preferences", {
      account_ids: [second.id, account.id, disabled.id], default_account_id: account.id,
    });
    expect(within(picker).getAllByRole("option").map((option) => option.textContent)).toEqual(accounts.map((row) => row.email));
    expect(picker).toHaveValue(second.id);
    page.unmount();
    renderPage();
    expect(await screen.findByRole("combobox", { name: "Мой ящик" })).toHaveValue(account.id);
    expect(storageSet).not.toHaveBeenCalled();
  });

  it("reloads a conflicting mailbox list and asks for review before retrying", async () => {
    const user = userEvent.setup();
    accounts = [account, second];
    mocks.put.mockRejectedValueOnce(new ApiError("stale account list", 409));
    renderPage();
    const dialog = await preferences(user);
    await user.click(dialog.getByRole("radio", { name: /sales@example.com/ }));
    accounts = [account, disabled];
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Список ящиков изменился");
    expect(dialog.queryByRole("radio", { name: /sales@example.com/ })).not.toBeInTheDocument();
    expect(dialog.getByRole("radio", { name: /employee@example.com/ })).toBeChecked();
    expect(dialog.getByRole("radio", { name: /old@example.com/ })).toBeDisabled();
    await user.click(dialog.getByRole("button", { name: "Отмена" }));
    expect(mocks.put).toHaveBeenCalledTimes(1);
  });

  it("can reorder disconnected mailboxes without selecting a disabled sender", async () => {
    const user = userEvent.setup();
    const other = { ...disabled, id: "former", email: "former@example.com" };
    accounts = [disabled, other];
    mocks.put.mockResolvedValueOnce({ items: [other, disabled] });
    renderPage();
    expect(await screen.findByRole("button", { name: "Написать письмо" })).toBeDisabled();
    const dialog = await preferences(user);
    await user.click(dialog.getByRole("button", { name: "Переместить ниже — old@example.com" }));
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(mocks.put).toHaveBeenCalledWith("/mail/accounts/preferences", {
      account_ids: [other.id, disabled.id], default_account_id: null,
    });
  });

  it("retains the sender while composing and never sends using a replacement mailbox", async () => {
    const user = userEvent.setup();
    accounts = [account, second];
    const { client } = renderPage();
    await user.click(await screen.findByRole("button", { name: "Написать письмо" }));
    const dialog = within(screen.getByRole("dialog"));
    const body = dialog.getByRole("textbox", { name: "Текст письма" });
    await user.type(body, "Важный текст");
    await act(async () => {
      client.setQueryData(["mail", "accounts"], { items: [{ ...second, is_default: true }] });
    });
    await user.click(dialog.getByRole("button", { name: "Сохранить черновик" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("больше недоступны");
    expect(dialog.getByText(/employee@example.com/)).toBeVisible();
    expect(body).toHaveValue("Важный текст");
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it("applies order and default locally in demo mode without sending data", async () => {
    mode.remote = false;
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("button", { name: "Управление почтой" }));
    await user.click(screen.getByRole("menuitem", { name: "Добавить почтовый ящик" }));
    await user.type(screen.getByRole("textbox", { name: "Адрес почты" }), second.email);
    await user.click(screen.getByRole("button", { name: "Подключить ящик" }));
    const dialog = await preferences(user);
    await user.click(dialog.getByRole("button", { name: "Переместить выше — sales@example.com" }));
    await user.click(dialog.getByRole("radio", { name: /sales@example.com/ }));
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    const updated = await preferences(user);
    expect(updated.getAllByRole("radio")[0]).toHaveAccessibleName("Основной ящик — sales@example.com");
    expect(updated.getAllByRole("radio")[0]).toBeChecked();
    expect(mocks.put).not.toHaveBeenCalled();
    expect(mocks.post).not.toHaveBeenCalled();
    expect(storageSet).not.toHaveBeenCalled();
  });
});

describe("personal mailbox", () => {
  it("submits corrected protocol pairs without changing the password", async () => {
    const user = userEvent.setup();
    accounts = [{ ...account, smtp_port: 587, smtp_security: "ssl" }];
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Управление почтой" }));
    await user.click(screen.getByRole("menuitem", { name: "Настройки моего ящика" }));
    const dialog = within(screen.getByRole("dialog"));
    await user.selectOptions(dialog.getByRole("combobox", { name: "Порт и защита SMTP" }), "587");
    await user.selectOptions(dialog.getByRole("combobox", { name: "Порт и защита IMAP" }), "143");
    await user.click(dialog.getByRole("button", { name: "Сохранить настройки" }));
    expect(mocks.patch).toHaveBeenCalledExactlyOnceWith(`/mail/accounts/${account.id}`, {
      expected_version: account.version, display_name: account.display_name, sync_days: account.sync_days,
      imap_port: 143, imap_security: "starttls", smtp_port: 587, smtp_security: "starttls",
    });
  });

  it("shows the server's safe check result and sync warning as plain text", async () => {
    const user = userEvent.setup();
    accounts = [{ ...account, status: "degraded", last_error: 'Ошибка IMAP <img src="https://example.com/test.png">' }];
    mocks.post.mockResolvedValueOnce({ healthy: false, detail: "Проверьте порт и шифрование SMTP." });
    const { container } = renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(accounts[0].last_error!);
    expect(container.querySelector("img")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Управление почтой" }));
    await user.click(screen.getByRole("menuitem", { name: "Проверить подключение" }));
    expect(await screen.findByText("Проверьте порт и шифрование SMTP.")).toBeVisible();
  });

  it("shows a short wait instead of announcing a queued job when sync is throttled", async () => {
    const user = userEvent.setup();
    mocks.post.mockRejectedValueOnce(new ApiError("sync already requested", 429));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Обновить" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Повторите через 5 секунд");
    expect(screen.queryByText(/поставлена в очередь/)).not.toBeInTheDocument();
  });

  it("closes an externally removed message and returns to the same list on refresh", async () => {
    const user = userEvent.setup();
    const { container, client } = renderPage();
    const row = await screen.findByRole("button", { name: /Тестовый клиент/ });
    await user.click(row);
    await user.click(await screen.findByRole("button", { name: "Развернуть письмо" }));
    const get = mocks.get.getMockImplementation()!;
    mocks.get.mockImplementation((path: string, init?: RequestInit) =>
      path === `/mail/messages/${record.id}` ? Promise.reject(new ApiError("missing", 404)) : get(path, init));
    messages = [];
    mocks.post.mockResolvedValueOnce({ queued: true });
    await user.click(screen.getByRole("button", { name: "Обновить" }));
    await screen.findByText("Письмо удалено или перемещено.");
    await waitFor(() => expect(container.querySelector(".mail-page--reading")).toBeNull());
    expect(row).not.toBeInTheDocument();
    expect(screen.queryByText(/возможную дату поставки/)).not.toBeInTheDocument();
    expect(client.getQueryData(["mail", "message", record.id])).toBeUndefined();
    expect(screen.getByText("Выберите письмо")).toBeVisible();
  });

  it("keeps the unsaved reply when the source disappears during a background refresh", async () => {
    const user = userEvent.setup();
    const { client, container } = renderPage();
    await user.click(await screen.findByRole("button", { name: /Тестовый клиент/ }));
    await user.click(await screen.findByRole("button", { name: "Ответить" }));
    const body = screen.getByRole("textbox", { name: "Текст письма" });
    await user.clear(body);
    await user.type(body, "Несохранённый ответ");
    messages = [];
    mocks.get.mockRejectedValueOnce(new ApiError("missing", 404));
    await act(async () => { await client.invalidateQueries({ queryKey: ["mail", "message", record.id] }); });
    await waitFor(() => expect(container.querySelector(".mail-page--reading")).toBeNull());
    expect(body).toBeVisible();
    expect(body).toHaveValue("Несохранённый ответ");
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it("keeps the open message when a background refresh fails temporarily", async () => {
    const user = userEvent.setup();
    const { client } = renderPage();
    await user.click(await screen.findByRole("button", { name: /Тестовый клиент/ }));
    const reader = screen.getByRole("article", { name: "Просмотр письма" });
    await within(reader).findByText(/возможную дату поставки/);
    mocks.get.mockRejectedValueOnce(new ApiError("temporarily unavailable", 503));
    const queryKey = ["mail", "message", record.id];
    await act(async () => { await client.invalidateQueries({ queryKey }); });
    expect(client.getQueryState(queryKey)?.status).toBe("error");
    expect(within(reader).getByText(/возможную дату поставки/)).toBeVisible();
    expect(screen.queryByText("Письмо удалено или перемещено.")).not.toBeInTheDocument();
  });

  it("requests starred messages from the server, honoring the folder and search", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole("button", { name: /Тестовый клиент/ });
    await user.click(screen.getByRole("button", { name: "Со звездой" }));
    await user.type(screen.getByRole("searchbox"), "client");
    await waitFor(() => expect(mocks.get).toHaveBeenCalledWith(
      expect.stringContaining("folder_id=demo-inbox&search=client&starred=true"), expect.anything(),
    ));
    await user.click(screen.getByRole("button", { name: "Все письма" }));
    await waitFor(() => expect(mocks.get).toHaveBeenCalledWith(
      expect.stringContaining("messages?limit=50&search=client&starred=true"), expect.anything(),
    ));
  });

  it("passes only an HTTPS download and the attachment name to Android", async () => {
    const user = userEvent.setup();
    const postMessage = vi.fn();
    vi.stubGlobal("PulseDownload", { postMessage });
    const attachment = record.attachments[0];
    const url = "https://files.example.com/sample.pdf";
    mocks.post.mockResolvedValueOnce({ url: "http://files.example.com/sample.pdf" }).mockResolvedValueOnce({ url });
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Тестовый клиент/ }));
    const download = await screen.findByRole("button", { name: /Предложение.pdf/ });
    await user.click(download);
    await screen.findByRole("alert");
    expect(postMessage).not.toHaveBeenCalled();
    await user.click(download);
    expect(postMessage).toHaveBeenCalledExactlyOnceWith(JSON.stringify({ url, name: attachment.original_filename }));
    expect(storageSet).not.toHaveBeenCalled();
  });

  it("opens a related thread message through its full detail endpoint", async () => {
    const user = userEvent.setup();
    const related = { ...record, id: "related-message", subject: "Ответ по срокам", body_text: "Полный текст связанного письма, загруженный отдельным запросом.", received_at: "2026-10-20T09:00:00Z" };
    const defaultGet = mocks.get.getMockImplementation()!;
    mocks.get.mockImplementation((path: string, init?: RequestInit) => {
      if (path === "/mail/messages/related-message") return Promise.resolve(related);
      if (path.includes("/messages?") && new URL(path, "https://crm.example.com").searchParams.has("thread_key")) {
        return Promise.resolve({ items: [record, { ...related, body_text: "Сокращённый текст списка" }], next_cursor: null });
      }
      return defaultGet(path, init);
    });
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Тестовый клиент/ }));
    const chain = await screen.findByRole("region", { name: "Письма цепочки" });
    await user.click(within(chain).getByRole("button", { name: /Ответ по срокам/ }));
    const reader = screen.getByRole("article", { name: "Просмотр письма" });
    expect(await within(reader).findByRole("heading", { level: 2, name: related.subject })).toBeVisible();
    expect(within(reader).getByText(related.body_text)).toBeVisible();
    expect(within(reader).queryByText("Сокращённый текст списка")).not.toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledWith("/mail/messages/related-message");
  });

  it("shows a received-message attachment warning as safe text", async () => {
    const user = userEvent.setup();
    const warning = "Некоторые вложения не загружены: файл превышает лимит.";
    record = { ...record, last_error: warning };
    messages = [record];
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Тестовый клиент/ }));
    const reader = screen.getByRole("article", { name: "Просмотр письма" });
    expect(await within(reader).findByRole("status")).toHaveTextContent(warning);
    expect(within(reader).getByText(/возможную дату поставки/)).toBeVisible();
  });

  it("renders safe text without loading message HTML and applies versioned flags", async () => {
    const user = userEvent.setup();
    const rendered = renderPage();
    await user.click(await screen.findByRole("button", { name: /Тестовый клиент/ }));
    expect(await within(screen.getByRole("article", { name: "Просмотр письма" })).findByText(/возможную дату поставки/)).toBeVisible();
    expect(rendered.container.querySelector('img[src*="tracker"]')).toBeNull();
    await user.click(screen.getByRole("button", { name: "Убрать звезду" }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledWith(`/mail/messages/${record.id}`, { expected_version: 3, is_starred: false }));
    await user.click(screen.getByRole("button", { name: "Отметить непрочитанным" }));
    await waitFor(() => expect(mocks.patch).toHaveBeenLastCalledWith(`/mail/messages/${record.id}`, { expected_version: 4, is_read: false }));
  });

  it("requires a chosen accessible deal and explicit sharing consent", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Тестовый клиент/ }));
    await user.click(await screen.findByRole("button", { name: "Прикрепить к сделке" }));
    const dialog = screen.getByRole("dialog", { name: "Прикрепить письмо к сделке" });
    const attach = within(dialog).getByRole("button", { name: "Прикрепить письмо" });
    expect(attach).toBeDisabled();
    await within(dialog).findByRole("option", { name: "Тестовая сделка" });
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Сделка" }), "deal-test");
    expect(attach).toBeDisabled();
    await user.click(within(dialog).getByRole("checkbox"));
    await user.click(attach);
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith(`/mail/messages/${record.id}/link`, { deal_id: "deal-test" }));
  });

  it("retains the saved draft and pending files when upload fails; retry sends only after upload", async () => {
    const user = userEvent.setup();
    const steps: string[] = [];
    mocks.post.mockImplementation((path: string, body: unknown) => {
      if (path.endsWith("/drafts")) { steps.push("draft"); record = demoDraft(account, body as Parameters<typeof demoDraft>[1], "draft-test"); return Promise.resolve(record); }
      if (path.endsWith("/send")) { steps.push("send"); record = { ...record, status: "queued", version: record.version + 1 }; return Promise.resolve(record); }
      return Promise.reject(new Error(`Unexpected POST ${path}`));
    });
    mocks.upload.mockRejectedValueOnce(new ApiError("unsupported", 415)).mockImplementationOnce(() => { steps.push("upload"); record = { ...record, attachments: [{ id: "file-test", message_id: "draft-test", original_filename: "test.txt", size_bytes: 4, content_type: "text/plain", sha256: "test" }] }; return Promise.resolve(record.attachments[0]); });
    renderPage();
    await screen.findByRole("combobox", { name: "Мой ящик" });
    await user.click(screen.getByRole("button", { name: "Написать письмо" }));
    const dialog = screen.getByRole("dialog", { name: "Новое письмо" });
    await user.type(within(dialog).getByRole("textbox", { name: "Кому" }), "client@example.com");
    await user.type(within(dialog).getByRole("textbox", { name: "Тема" }), "Тест отправки");
    await user.type(within(dialog).getByRole("textbox", { name: "Текст письма" }), "Текст не теряется");
    await user.upload(within(dialog).getByLabelText("Прикрепить файлы"), new File(["test"], "test.txt", { type: "text/plain" }));
    await user.click(within(dialog).getByRole("button", { name: "Отправить" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("тип вложения не поддерживается");
    expect(within(dialog).getByRole("textbox", { name: "Текст письма" })).toHaveValue("Текст не теряется");
    expect(steps).toEqual(["draft"]);
    await user.click(within(dialog).getByRole("button", { name: "Отправить" }));
    await waitFor(() => expect(steps).toEqual(["draft", "upload", "send"]));
    expect(mocks.post.mock.calls.filter(([path]) => (path as string).endsWith("/drafts"))).toHaveLength(1);
    expect(mocks.patch).toHaveBeenCalledWith("/mail/messages/draft-test/draft", expect.objectContaining({ expected_version: 1, body_text: "Текст не теряется" }));
    expect(await screen.findByRole("status")).toHaveTextContent("очередь отправки");
  });

  it("preserves typed text after a draft conflict and retries with the refreshed version", async () => {
    const user = userEvent.setup();
    record = { ...record, status: "draft", direction: "outbound" };
    messages = [record];
    mocks.patch.mockImplementationOnce(() => { record = { ...record, version: 7, body_text: "Другая версия" }; return Promise.reject(new ApiError("conflict", 409)); }).mockImplementationOnce((_path: string, body: Partial<MailMessage>) => Promise.resolve({ ...record, ...body, version: 8 }));
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Кому: employee@example.com/ }));
    await user.click(await screen.findByRole("button", { name: "Редактировать черновик" }));
    const dialog = screen.getByRole("dialog");
    const body = within(dialog).getByRole("textbox", { name: "Текст письма" });
    await user.clear(body); await user.type(body, "Мой новый текст");
    await user.click(within(dialog).getByRole("button", { name: "Сохранить черновик" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Текст редактора сохранён");
    expect(body).toHaveValue("Мой новый текст");
    await user.click(within(dialog).getByRole("button", { name: "Сохранить черновик" }));
    await waitFor(() => expect(mocks.patch).toHaveBeenLastCalledWith(`/mail/messages/${record.id}/draft`, expect.objectContaining({ expected_version: 7, body_text: "Мой новый текст" })));
  });

  it("reconnects a disabled account with a new password and active status", async () => {
    const user = userEvent.setup();
    mocks.get.mockImplementation((path: string) => {
      if (path === "/mail/accounts") return Promise.resolve({ items: [{ ...account, status: "disabled", has_credentials: false, version: 9 }] });
      if (path.endsWith("/folders")) return Promise.resolve({ items: demoMailFolders });
      return Promise.resolve({ items: [], next_cursor: null });
    });
    mocks.patch.mockResolvedValue({ ...account, version: 10 });
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Подключить повторно" }));
    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByLabelText("Пароль для повторного подключения"), "test-only-password");
    await user.click(within(dialog).getByRole("button", { name: "Подключить повторно" }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledWith(`/mail/accounts/${account.id}`, expect.objectContaining({ expected_version: 9, password: "test-only-password", status: "active" })));
    expect(storageSet).not.toHaveBeenCalled();
  });
});
