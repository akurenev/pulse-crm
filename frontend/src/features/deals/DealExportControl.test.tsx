import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { pipeline } from "../../data/demo";
import { api, ApiError } from "../../lib/api";
import type { Pipeline } from "../../types/crm";
import { DealExportControl } from "./DealExportControl";

vi.mock("../../lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../lib/api")>(),
  remoteEnabled: true,
  api: { get: vi.fn(), postBlob: vi.fn() },
}));

const service: Pipeline = {
  id: "service",
  name: "Сервис",
  stages: [{ id: "done", name: "Выполнено", color: "green", stageType: "won" }],
};

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

async function openExport() {
  vi.mocked(api.get).mockResolvedValue({ enabled: true });
  vi.mocked(api.postBlob).mockRejectedValue(new ApiError("Limit", 422, { detail: { code: "export_row_limit" } }));
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <DealExportControl pipeline={pipeline} pipelines={[pipeline, service]} />
    </QueryClientProvider>,
  );
  await user.click(screen.getByRole("button", { name: "Выгрузить сделки в XLSX" }));
  const submit = screen.getByRole("button", { name: "Скачать XLSX" });
  await waitFor(() => expect(submit).toBeEnabled());
  return { user, submit };
}

describe("DealExportControl", () => {
  it("rejects reversed dates and sends an inclusive range with open and won stages", async () => {
    const { user, submit } = await openExport();
    await user.click(screen.getByRole("button", { name: "По датам" }));
    fireEvent.change(screen.getByLabelText("Дата начала"), { target: { value: "2026-10-31" } });
    const end = screen.getByLabelText(/Дата окончания/);
    fireEvent.change(end, { target: { value: "2026-10-30" } });
    await user.click(submit);
    expect(screen.getByRole("alert")).toBeVisible();
    expect(api.postBlob).not.toHaveBeenCalled();

    fireEvent.change(end, { target: { value: "2026-11-01" } });
    await user.selectOptions(screen.getByLabelText("Дата отбора"), "next_purchase_at");
    await user.click(screen.getByRole("checkbox", { name: "Ожидаем оплату" }));
    await user.click(screen.getByRole("checkbox", { name: "Успешно реализовано" }));
    await user.click(submit);
    expect(api.postBlob).toHaveBeenCalledWith("/deals/export", {
      date_from: "2026-10-31", date_to: "2026-11-01", date_field: "next_purchase_at",
      pipeline_id: pipeline.id, stage_ids: ["payment", "won"],
    }, expect.anything());
    expect(screen.getByRole("alert")).toHaveTextContent(/10 000/);
  });

  it("clears stage filters on pipeline change and supports a monthly export across all pipelines", async () => {
    const { user, submit } = await openExport();
    fireEvent.change(screen.getByLabelText("Месяц"), { target: { value: "2026-10" } });
    await user.click(screen.getByRole("checkbox", { name: "Новый лид" }));
    await user.selectOptions(screen.getByLabelText("Воронка"), "");
    expect(screen.getByRole("checkbox", { name: "Новый лид" })).not.toBeChecked();
    const done = screen.getByRole("checkbox", { name: "Выполнено" });
    await user.click(done);
    await user.click(screen.getByRole("button", { name: /Сбросить/ }));
    expect(done).not.toBeChecked();
    await user.click(submit);
    expect(api.postBlob).toHaveBeenCalledWith("/deals/export", {
      month: "2026-10", date_field: "created_at", pipeline_id: null, stage_ids: [],
    }, expect.anything());
  });
});
