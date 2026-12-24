import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { DaDataSettings } from "./DaDataSettings";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../lib/api")>(),
  api: { get, post },
  remoteEnabled: true,
}));

const admin = "/admin/integrations/dadata";
const bulk = `${admin}/bulk`;
const coverage = { total: 12, eligible: 5, complete: 4, duplicates: 2, no_inn: 1 };
const job = {
  id: "demo-job",
  status: "running",
  last_error: null,
  counts: { ...coverage, processed: 2, updated: 1, not_found: 1, ambiguous: 0, unchanged: 0, changed: 0 },
};

function renderSettings(configured = true, latest: unknown = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  get.mockImplementation(async (path: string) => {
    if (path === "/integrations/dadata") return { configured, version: 2 };
    if (path === bulk) return latest;
    throw new Error("Unexpected GET");
  });
  render(<QueryClientProvider client={client}><DaDataSettings /></QueryClientProvider>);
  return client;
}

beforeEach(() => {
  get.mockReset();
  post.mockReset();
});

afterEach(cleanup);

describe("DaData settings", () => {
  it("stores only connection status and version, rotates the key and confirms disconnection", async () => {
    const user = userEvent.setup();
    const client = renderSettings(false);
    const input = await screen.findByLabelText("API-ключ DaData");
    expect(input).toHaveAttribute("type", "password");
    const sample = "demo-only-value";
    post.mockResolvedValueOnce({ configured: true, version: 3 })
      .mockResolvedValueOnce({ configured: true, version: 4 })
      .mockResolvedValueOnce({ configured: false, version: 5 });
    await user.type(input, "  " + sample + "  ");
    await user.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(post).toHaveBeenCalledWith(admin, { api_key: sample, expected_version: 2 });
    await user.click(await screen.findByRole("button", { name: "Заменить ключ" }));
    expect(screen.getByLabelText("API-ключ DaData")).toHaveValue("");
    expect(JSON.stringify(client.getQueriesData({}))).not.toContain(sample);
    expect(client.getMutationCache().getAll()).toHaveLength(0);
    await user.type(screen.getByLabelText("API-ключ DaData"), "demo-replacement");
    await user.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(post).toHaveBeenLastCalledWith(admin, { api_key: "demo-replacement", expected_version: 3 });
    await user.click(await screen.findByRole("button", { name: "Отключить" }));
    expect(post).toHaveBeenCalledTimes(2);
    await user.click(screen.getByRole("button", { name: "Удалить ключ" }));
    expect(post).toHaveBeenLastCalledWith(`${admin}/disconnect`, { expected_version: 4 });
    expect(await screen.findByText("Не подключено")).toBeInTheDocument();
    expect(screen.queryByText("Массовое заполнение реквизитов")).not.toBeInTheDocument();
  });

  it("rejects blanks locally and never renders the supplied key or a raw provider error", async () => {
    const user = userEvent.setup();
    renderSettings(false);
    const input = await screen.findByLabelText("API-ключ DaData");
    await user.type(input, "   ");
    await user.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(post).not.toHaveBeenCalled();
    post.mockRejectedValue(new ApiError("demo-provider-response", 403, { detail: "dadata_invalid_key" }));
    await user.type(input, "demo-value");
    await user.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("DaData отклонила запрос");
    expect(input).toHaveValue("");
    expect(document.body.textContent).not.toMatch(/demo-provider-response|demo-value/);
  });

  it("discards a stale edit and keeps its conflict notice when another administrator changes the key", async () => {
    const user = userEvent.setup();
    renderSettings();
    await user.click(await screen.findByRole("button", { name: "Заменить ключ" }));
    await user.type(screen.getByLabelText("API-ключ DaData"), "demo-value");
    get.mockResolvedValueOnce({ configured: true, version: 3 });
    post.mockRejectedValue(new ApiError("conflict", 409, { detail: "version_conflict" }));
    await user.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await screen.findByRole("button", { name: "Заменить ключ" });
    expect(screen.getByRole("alert")).toHaveTextContent("Настройки подключения изменились");
    expect(screen.queryByLabelText("API-ключ DaData")).not.toBeInTheDocument();
  });

  it("shows coverage before starting, follows progress, pauses, resumes and shows results", async () => {
    const user = userEvent.setup();
    renderSettings();
    post.mockResolvedValueOnce(coverage)
      .mockResolvedValueOnce(job)
      .mockResolvedValueOnce({ ...job, status: "paused" })
      .mockResolvedValueOnce({ ...job, status: "succeeded", counts: { ...job.counts, processed: 5, updated: 4 } });

    await user.click(await screen.findByRole("button", { name: "Проверить компании" }));
    expect(post.mock.calls).toEqual([[`${bulk}/preview`, {}]]);
    expect(await screen.findByText("Подходящих компаний — 5 из 12")).toBeInTheDocument();
    expect(screen.getByText(/отправит ИНН/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Заполнить реквизиты" }));
    expect(post).toHaveBeenLastCalledWith(`${bulk}/start`, { expected_version: 2 });
    expect(await screen.findByRole("progressbar")).toHaveAttribute("value", "2");
    await user.click(screen.getByRole("button", { name: "Приостановить" }));
    expect(post).toHaveBeenLastCalledWith(`${bulk}/stop`, { job_id: job.id });
    await user.click(await screen.findByRole("button", { name: "Продолжить" }));
    expect(post).toHaveBeenLastCalledWith(`${bulk}/resume`, { job_id: job.id });
    expect(await screen.findByText("Заполнение завершено")).toBeInTheDocument();
    expect(screen.getByText(/Обработано 5 из 5 · Обновлено 4/)).toBeInTheDocument();
  });

  it("keeps the last failed job resumable and suppresses start with no eligible companies", async () => {
    const user = userEvent.setup();
    renderSettings(true, { ...job, status: "failed", last_error: "dadata_limit" });
    expect(await screen.findByRole("alert")).toHaveTextContent("лимит запросов DaData");
    expect(screen.getByRole("button", { name: "Продолжить" })).toBeEnabled();
    post.mockResolvedValue({ ...coverage, eligible: 0, complete: 9 });
    await user.click(screen.getByRole("button", { name: "Проверить компании" }));
    expect(await screen.findByText("Подходящих компаний — 0 из 12")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Заполнить реквизиты" })).not.toBeInTheDocument();
  });

  it("polls the active job after reopening the tab", async () => {
    renderSettings(true, job);
    expect(await screen.findByText("Идёт заполнение")).toBeInTheDocument();
    get.mockResolvedValueOnce({ ...job, status: "succeeded" });
    await waitFor(() => expect(screen.getByText("Заполнение завершено")).toBeInTheDocument(), { timeout: 3400 });
    expect(get).toHaveBeenLastCalledWith(bulk);
  });
});
