import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ApiChannelConnection, ApiNotificationRule, ApiNotificationTemplate, ApiUser } from "../types/api";
import { ChannelEditor, NotificationEditor, UserEditor } from "./SettingsPage";

const { getMock, patchMock, postMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  patchMock: vi.fn(),
  postMock: vi.fn(),
}));

vi.mock("../lib/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(message: string, public readonly status: number, public readonly details?: unknown) {
      super(message);
    }
  },
  api: { get: getMock, patch: patchMock, post: postMock },
  remoteEnabled: true,
}));

const users: ApiUser[] = [
  { id: "owner-1", email: "owner@example.com", full_name: "Владелец", role: "owner", version: 5 },
  { id: "employee-1", email: "employee@example.com", full_name: "Сотрудник", role: "employee", version: 3 },
];
const pipelines = [{
  id: "pipeline-1",
  name: "Продажи",
  stages: [{ id: "stage-1", name: "Новая", color: "blue" as const, stageType: "open" as const }],
}];

function renderEditor(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  getMock.mockReset();
  patchMock.mockReset();
  postMock.mockReset();
});

afterEach(cleanup);

describe("Settings remote editors", () => {
  it("patches a channel with expected_version and leaves credentials untouched when blank", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    const channel: ApiChannelConnection = {
      id: "channel-1",
      kind: "email",
      name: "Почта",
      status: "active",
      settings: {},
      default_pipeline_id: "pipeline-1",
      default_stage_id: "stage-1",
      default_assignee_id: null,
      has_credentials: true,
      last_healthcheck_at: null,
      last_error: null,
      version: 7,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    patchMock.mockResolvedValue({ ...channel, name: "Новая почта", version: 8 });
    renderEditor(<ChannelEditor channel={channel} pipelines={pipelines} defaultPipelineId="pipeline-1" availableUsers={users} onCancel={vi.fn()} onCreated={onSaved} />);

    const name = screen.getByRole("textbox", { name: "Название" });
    await user.clear(name);
    await user.type(name, "Новая почта");
    await user.click(screen.getByRole("button", { name: "Сохранить канал" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(patchMock).toHaveBeenCalledWith("/admin/integrations/channels/channel-1", expect.objectContaining({
      expected_version: 7,
      name: "Новая почта",
    }));
    expect(patchMock.mock.calls[0][1]).not.toHaveProperty("credentials");
  });

  it("refreshes the editor and explains an optimistic-lock conflict", async () => {
    const { ApiError } = await import("../lib/api");
    const user = userEvent.setup();
    const onConflict = vi.fn().mockResolvedValue(undefined);
    const target = users[1];
    patchMock.mockRejectedValue(new ApiError("conflict", 409, { detail: { code: "version_conflict", message: "record was modified" } }));
    renderEditor(<UserEditor user={target} actor={users[0]} onCancel={vi.fn()} onSaved={vi.fn()} onConflict={onConflict} />);

    await user.click(screen.getByRole("button", { name: "Сохранить пользователя" }));

    await waitFor(() => expect(onConflict).toHaveBeenCalledWith(target.id));
    expect(screen.getByRole("alert")).toHaveTextContent("Запись уже изменена другим пользователем");
    expect(patchMock).toHaveBeenCalledWith(`/users/${target.id}`, expect.objectContaining({ expected_version: 3 }));
  });

  it("patches the linked template before patching an edited notification rule", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    const template: ApiNotificationTemplate = {
      id: "template-1",
      name: "Лид — шаблон",
      channel: "in_app",
      subject_template: null,
      body_template: "Старый текст",
      is_active: true,
      version: 4,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    const rule: ApiNotificationRule = {
      id: "rule-1",
      template_id: template.id,
      name: "Лид",
      event_type: "lead.created",
      audience: "employee",
      channel: "in_app",
      pipeline_id: null,
      stage_id: null,
      source_id: null,
      filters: {},
      recipients: [{ address: "employee-1", recipient_id: "employee-1" }],
      delay_seconds: 0,
      require_client_consent: true,
      is_enabled: true,
      version: 6,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    patchMock.mockImplementation((path: string) => path.includes("notification-templates")
      ? Promise.resolve({ ...template, body_template: "Новый текст", version: 5 })
      : Promise.resolve({ ...rule, version: 7 }));
    renderEditor(<NotificationEditor rule={rule} template={template} pipelines={pipelines} currentUserId="owner-1" currentUser={users[0]} availableUsers={users} onCancel={vi.fn()} onCreated={onSaved} />);

    const body = screen.getByRole("textbox", { name: "Текст шаблона" });
    await user.clear(body);
    await user.type(body, "Новый текст");
    await user.click(screen.getByRole("button", { name: "Сохранить правило" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(patchMock.mock.calls[0]).toEqual([
      "/admin/integrations/notification-templates/template-1",
      expect.objectContaining({ expected_version: 4, body_template: "Новый текст" }),
    ]);
    expect(patchMock.mock.calls[1]).toEqual([
      "/admin/integrations/notification-rules/rule-1",
      expect.objectContaining({ expected_version: 6, template_id: "template-1" }),
    ]);
  });

  it("switches an existing rule to Push without overwriting another template or dropping filters", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    const template: ApiNotificationTemplate = {
      id: "template-1", name: "Сделка — шаблон", channel: "in_app",
      subject_template: "{event_title}", body_template: "{event_summary}",
      is_active: true, version: 2, created_at: "2026-01-01T10:00:00Z", updated_at: "2026-01-01T10:00:00Z",
    };
    const other: ApiNotificationTemplate = { ...template, id: "prior", channel: "push" };
    const rule: ApiNotificationRule = {
      id: "rule-1", template_id: template.id, name: "Сделка", event_type: "deal.assigned",
      audience: "employee", channel: "in_app", pipeline_id: "pipeline-1",
      stage_id: "stage-1", source_id: "source-1", filters: { kind: "test" },
      recipients: [{ address: "employee-1", recipient_id: "employee-1" }],
      delay_seconds: 180, require_client_consent: true, is_enabled: false,
      version: 6, created_at: template.created_at, updated_at: template.updated_at,
    };
    postMock.mockImplementation((_path, data) => Promise.resolve({ ...template, ...data, id: "new" }));
    patchMock.mockImplementation((_path, data) => Promise.resolve({ ...rule, ...data, version: 7 }));
    const editor = <NotificationEditor rule={rule} template={template} templates={[template, other]} pipelines={pipelines}
      currentUserId="owner-1" availableUsers={users} onCancel={vi.fn()} onCreated={onSaved} />;
    renderEditor(editor);
    await user.selectOptions(screen.getByLabelText("Канал"), "push");
    await user.click(screen.getByRole("button", { name: "Сохранить правило" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(postMock).toHaveBeenCalledWith("/admin/integrations/notification-templates", expect.objectContaining({
      name: "Сделка — шаблон 2", channel: "push", body_template: "{event_summary}",
    }));
    expect(patchMock).toHaveBeenCalledTimes(1);
    expect(patchMock).toHaveBeenCalledWith("/admin/integrations/notification-rules/rule-1", expect.objectContaining({
      channel: "push", expected_version: 6, template_id: "new", event_type: rule.event_type,
      pipeline_id: rule.pipeline_id, stage_id: rule.stage_id, source_id: rule.source_id,
      recipients: rule.recipients, filters: rule.filters, delay_seconds: 180, is_enabled: false,
    }));
  });
});
