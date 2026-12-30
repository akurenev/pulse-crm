import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../state/auth-store";
import { CrmProvider } from "../state/crm-store";
import type { ApiChannelConnection, ApiNotificationRule, ApiNotificationTemplate, ApiUser } from "../types/api";
import type { Pipeline } from "../types/crm";
import SettingsPage, { ChannelEditor, ChannelsPanel, HtmlFormEditor, NotificationEditor, UserEditor, WebhookEditor } from "./SettingsPage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <AuthProvider>
          <CrmProvider>
            <SettingsPage />
          </CrmProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function renderEditor(node: React.ReactNode) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>);
}

const routingPipelines: Pipeline[] = [
  {
    id: "pipeline-sales",
    name: "Продажи",
    stages: [
      { id: "sales-new", name: "Новая", color: "blue", stageType: "open" },
      { id: "sales-won", name: "Успешно", color: "green", stageType: "won" },
    ],
  },
  {
    id: "pipeline-renewals",
    name: "Продления",
    stages: [
      { id: "renewals-new", name: "На согласовании", color: "violet", stageType: "open" },
      { id: "renewals-lost", name: "Не продлено", color: "amber", stageType: "lost" },
    ],
  },
];

const workspaceUsers: ApiUser[] = [
  { id: "user-test", email: "admin@example.com", full_name: "Администратор", role: "admin", version: 1 },
  { id: "employee-b", email: "employee@example.com", full_name: "Сотрудник Б", role: "employee", version: 1 },
];

describe("SettingsPage custom fields", () => {
  it("removes a deal field from the active catalog after confirmation", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    renderPage();

    expect(screen.getByText("Сегмент клиента")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Удалить поле сделки Сегмент клиента" }));

    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("сохранённые значения сделок останутся в базе"));
    expect(screen.queryByText("Сегмент клиента")).not.toBeInTheDocument();
    expect(screen.getByText("Договор подписан")).toBeInTheDocument();
  });
});

describe("SettingsPage integrations", () => {
  it("explains the server requirement without collecting real keys in demo mode", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Интеграции" }));
    expect(screen.getByRole("heading", { name: "DaData" })).toBeInTheDocument();
    expect(screen.getByText(/доступны после подключения CRM к серверу/)).toBeInTheDocument();
    expect(screen.queryByLabelText("API-ключ DaData")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /MCP/ })).not.toBeInTheDocument();
  });
});

describe("SettingsPage subscription imports", () => {
  it("offers an XLSX preview with pipeline and assignee selection", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("tab", { name: "Импорт" }));
    expect(screen.getByRole("heading", { name: "Продления из таблицы" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Воронка" })).toHaveValue("pipeline-repeat-sales");
    expect(screen.getByRole("combobox", { name: "Ответственный" })).not.toHaveValue("");

    const file = new File(["test"], "renewals.xlsx", {
      type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    });
    await user.upload(screen.getByLabelText("Файл XLSX"), file);
    expect(screen.getByText("renewals.xlsx")).toBeInTheDocument();
    const preview = screen.getByRole("button", { name: /Проверить файл/ });
    expect(preview).toBeEnabled();
    await user.click(preview);
    expect(screen.getByRole("alert")).toHaveTextContent("доступен после подключения CRM к серверу");
  });
});

describe("SettingsPage user roles", () => {
  it("offers the employee role with its user-facing label", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("tab", { name: /Пользователи/ }));
    const role = screen.getByRole("combobox", { name: "Роль" });
    expect(within(role).getByRole("option", { name: "Сотрудник" })).toHaveValue("employee");
    expect(role).toHaveValue("employee");
  });

  it("edits a user name and role without making the login email writable", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    renderEditor(<UserEditor user={workspaceUsers[1]} actor={{ ...workspaceUsers[0], role: "owner" }} onCancel={vi.fn()} onSaved={onSaved} />);

    const email = screen.getByRole("textbox", { name: "Email для входа" });
    expect(email).toHaveValue("employee@example.com");
    expect(email).toHaveAttribute("readonly");
    const name = screen.getByRole("textbox", { name: "Имя" });
    await user.clear(name);
    await user.type(name, "Новый сотрудник");
    await user.selectOptions(screen.getByRole("combobox", { name: "Роль" }), "manager");
    await user.click(screen.getByRole("button", { name: "Сохранить пользователя" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(onSaved.mock.calls[0][0]).toMatchObject({
      id: "employee-b",
      full_name: "Новый сотрудник",
      role: "manager",
      version: 2,
    });
  });
});

describe("SettingsPage pipeline routing", () => {
  it("keeps source creation unavailable while remote routing is loading", async () => {
    const user = userEvent.setup();
    renderEditor(<ChannelsPanel pipelines={[]} currentPipelineId="pipeline-stale" routingLoading requireLoadedRouting />);

    expect(screen.getByRole("status")).toHaveTextContent("Загружаем доступные воронки и этапы");
    for (const name of ["Подключить канал", "Добавить канал", "Webhook", "HTML-форма"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }

    await user.click(screen.getByRole("button", { name: "Добавить канал" }));
    expect(screen.queryByRole("region", { name: "Подключение корпоративного канала" })).not.toBeInTheDocument();
  });

  it("explains why source creation is unavailable when remote routing is empty", () => {
    renderEditor(<ChannelsPanel pipelines={[]} currentPipelineId="pipeline-stale" routingLoading={false} requireLoadedRouting />);

    expect(screen.getByRole("alert")).toHaveTextContent("Нет доступных воронок");
    expect(screen.getByRole("button", { name: "Подключить канал" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Добавить канал" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Webhook" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "HTML-форма" })).toBeDisabled();
  });

  it("selects any pipeline and resets the channel start stage to that pipeline", async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    renderEditor(<ChannelEditor pipelines={routingPipelines} defaultPipelineId="pipeline-sales" onCancel={vi.fn()} onCreated={onCreated} />);

    const pipelineSelect = screen.getByRole("combobox", { name: "Воронка" });
    const stageSelect = screen.getByRole("combobox", { name: "Начальный этап" });
    expect(within(pipelineSelect).getAllByRole("option").map((option) => option.textContent)).toEqual(["Продажи", "Продления"]);
    expect(stageSelect).toHaveValue("sales-new");
    expect(within(stageSelect).queryByRole("option", { name: "Успешно" })).not.toBeInTheDocument();

    await user.selectOptions(pipelineSelect, "pipeline-renewals");
    expect(stageSelect).toHaveValue("renewals-new");
    expect(within(stageSelect).getAllByRole("option").map((option) => option.textContent)).toEqual(["На согласовании"]);

    await user.type(screen.getByRole("textbox", { name: "Название" }), "Почта продлений");
    await user.click(screen.getByRole("button", { name: "Подключить" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(onCreated.mock.calls[0][0]).toMatchObject({
      default_pipeline_id: "pipeline-renewals",
      default_stage_id: "renewals-new",
    });
  });

  it("edits a channel without exposing or clearing its saved credentials", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    const channel = { ...demoChannelForTest(), default_pipeline_id: "pipeline-sales", default_stage_id: "sales-new" };
    renderEditor(<ChannelEditor channel={channel} pipelines={routingPipelines} defaultPipelineId="pipeline-renewals" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onSaved} />);

    const credentials = screen.getByRole("textbox", { name: "Новые реквизиты (необязательно)" });
    expect(credentials).toHaveValue("");
    expect(credentials).toHaveAttribute("placeholder", "Оставьте пустым, чтобы сохранить текущие реквизиты");
    const name = screen.getByRole("textbox", { name: "Название" });
    await user.clear(name);
    await user.type(name, "Основная почта");
    await user.click(screen.getByRole("button", { name: "Сохранить канал" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(onSaved.mock.calls[0][0]).toMatchObject({
      id: channel.id,
      name: "Основная почта",
      has_credentials: true,
      version: 2,
    });
  });

  it.each([
    {
      editor: "channel",
      build: (onCreated: ReturnType<typeof vi.fn>) => <ChannelEditor pipelines={routingPipelines} defaultPipelineId="pipeline-sales" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onCreated} />,
      fields: [["Название", "Входящая почта"]],
      submitLabel: "Подключить",
      assigneeKey: "default_assignee_id",
    },
    {
      editor: "webhook",
      build: (onCreated: ReturnType<typeof vi.fn>) => <WebhookEditor pipelines={routingPipelines} defaultPipelineId="pipeline-sales" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onCreated} />,
      fields: [["Название", "Заявки партнёров"]],
      submitLabel: "Создать endpoint",
      assigneeKey: "assignee_id",
    },
    {
      editor: "HTML form",
      build: (onCreated: ReturnType<typeof vi.fn>) => <HtmlFormEditor pipelines={routingPipelines} defaultPipelineId="pipeline-sales" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onCreated} />,
      fields: [["Название формы", "Заявка"], ["Slug", "lead-request"]],
      submitLabel: "Создать форму",
      assigneeKey: "assignee_id",
    },
  ])("submits and resets the assignee for the $editor editor", async ({ build, fields, submitLabel, assigneeKey }) => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    renderEditor(build(onCreated));

    for (const [label, value] of fields) await user.type(screen.getByRole("textbox", { name: label }), value);
    const assignee = screen.getByRole("combobox", { name: "Ответственный" });
    expect(within(assignee).getAllByRole("option").map((option) => option.textContent)).toEqual(["Не назначен", "Администратор", "Сотрудник Б"]);
    await user.selectOptions(assignee, "employee-b");
    const submit = screen.getByRole("button", { name: submitLabel });
    await user.click(submit);

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(onCreated.mock.calls[0][0]).toMatchObject({ [assigneeKey]: "employee-b" });

    await waitFor(() => expect(submit).toBeEnabled());
    await user.selectOptions(assignee, "");
    await user.click(submit);
    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(2));
    expect(onCreated.mock.calls[1][0]).toMatchObject({ [assigneeKey]: null });
  });

  it.each([
    {
      editor: "channel",
      build: (onCreated: ReturnType<typeof vi.fn>) => <ChannelEditor pipelines={[]} defaultPipelineId="demo-or-stale-pipeline" onCancel={vi.fn()} onCreated={onCreated} />,
    },
    {
      editor: "webhook",
      build: (onCreated: ReturnType<typeof vi.fn>) => <WebhookEditor pipelines={[]} defaultPipelineId="demo-or-stale-pipeline" onCancel={vi.fn()} onCreated={onCreated} />,
    },
    {
      editor: "HTML form",
      build: (onCreated: ReturnType<typeof vi.fn>) => <HtmlFormEditor pipelines={[]} defaultPipelineId="demo-or-stale-pipeline" onCancel={vi.fn()} onCreated={onCreated} />,
    },
  ])("does not submit demo or stale route ids from the $editor editor", async ({ build }) => {
    const onCreated = vi.fn();
    renderEditor(build(onCreated));

    const editor = screen.getByRole("region");
    const form = editor.querySelector("form");
    const submit = form?.querySelector<HTMLButtonElement>('button[type="submit"]');
    expect(form).not.toBeNull();
    expect(submit).toBeDisabled();

    fireEvent.submit(form!);

    await waitFor(() => expect(within(editor).getByRole("alert")).toHaveTextContent("Дождитесь загрузки воронок"));
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("offers all pipelines and matching stages for a notification filter", async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    renderEditor(<NotificationEditor pipelines={routingPipelines} currentUserId="user-test" onCancel={vi.fn()} onCreated={onCreated} />);

    const pipelineSelect = screen.getByRole("combobox", { name: "Воронка" });
    const stageSelect = screen.getByRole("combobox", { name: "Этап" });
    expect(within(pipelineSelect).getAllByRole("option").map((option) => option.textContent)).toEqual(["Все воронки", "Продажи", "Продления"]);
    expect(stageSelect).toBeDisabled();

    await user.selectOptions(pipelineSelect, "pipeline-renewals");
    expect(stageSelect).toBeEnabled();
    expect(within(stageSelect).getAllByRole("option").map((option) => option.textContent)).toEqual(["Все этапы", "На согласовании", "Не продлено"]);
    await user.selectOptions(stageSelect, "renewals-lost");
    await user.type(screen.getByRole("textbox", { name: "Название правила" }), "Неуспешное продление");
    await user.click(screen.getByRole("button", { name: "Создать правило" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(onCreated.mock.calls[0][0]).toMatchObject({
      pipeline_id: "pipeline-renewals",
      stage_id: "renewals-lost",
    });
  });

  it("offers verified employee channels only and keeps push separate from client channels", async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    renderEditor(<NotificationEditor pipelines={routingPipelines} currentUserId="user-test" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onCreated} />);

    const audience = screen.getByRole("combobox", { name: "Получатель" });
    const channel = screen.getByRole("combobox", { name: "Канал" });
    const employeeChannels = ["В приложении и Push", "Push", "Только в приложении"];
    expect(within(channel).getAllByRole("option").map((option) => option.textContent)).toEqual(employeeChannels);
    expect(channel).toHaveValue("in_app");
    await user.selectOptions(channel, "push");
    expect(screen.getByText(/Push придёт только на устройства/)).toBeVisible();

    await user.selectOptions(audience, "client");
    expect(channel).toHaveValue("email");
    expect(within(channel).getAllByRole("option").map((option) => option.textContent)).toEqual(["Email", "Telegram", "MAX"]);
    expect(screen.queryByText(/Push придёт/)).not.toBeInTheDocument();
    await user.selectOptions(channel, "telegram");
    await user.selectOptions(audience, "employee");

    expect(channel).toHaveValue("in_app");
    expect(within(channel).getAllByRole("option").map((option) => option.textContent)).toEqual(employeeChannels);
    const employeeRecipient = screen.getByRole("combobox", { name: "Сотрудник" });
    expect(within(employeeRecipient).getAllByRole("option").map((option) => option.textContent)).toEqual(["Администратор", "Сотрудник Б"]);
    await user.selectOptions(employeeRecipient, "employee-b");
    await user.type(screen.getByRole("textbox", { name: "Название правила" }), "Назначение сотруднику");
    await user.click(screen.getByRole("button", { name: "Создать правило" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(onCreated.mock.calls[0][0]).toMatchObject({
      audience: "employee",
      channel: "in_app",
      recipients: [{ address: "employee-b", recipient_id: "employee-b" }],
    });
  });

  it.each([
    ["push", "deal.stage_changed"],
    ["in_app_only", "deal.created"],
  ])("saves %s for a specific deal event, stage, employee and delay", async (channel, eventType) => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    renderEditor(<NotificationEditor pipelines={routingPipelines} currentUserId="user-test" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onCreated} />);

    await user.selectOptions(screen.getByLabelText("Канал"), channel);
    await user.selectOptions(screen.getByLabelText("Событие"), eventType);
    if (eventType === "deal.stage_changed") {
      expect(screen.getByText(/на который переходит сделка/)).toBeVisible();
    } else {
      expect(screen.getByText(/только в колокольчике/)).toBeVisible();
      expect(screen.queryByText(/Приложение Android/)).not.toBeInTheDocument();
    }
    await user.selectOptions(screen.getByLabelText("Сотрудник"), "employee-b");
    await user.selectOptions(screen.getByLabelText("Воронка"), "pipeline-sales");
    await user.selectOptions(screen.getByLabelText("Этап"), "sales-won");
    await user.type(screen.getByLabelText("Название правила"), "Событие сделки");
    await user.clear(screen.getByLabelText("Задержка, минут"));
    await user.type(screen.getByLabelText("Задержка, минут"), "15");
    await user.click(screen.getByRole("button", { name: "Создать правило" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    const [rule, template] = onCreated.mock.calls[0];
    expect(template).toMatchObject({ channel, subject_template: "{event_title}", body_template: "{event_summary}" });
    expect(rule).toMatchObject({
      channel, audience: "employee", event_type: eventType, template_id: template.id,
      recipients: [{ address: "employee-b", recipient_id: "employee-b" }],
      pipeline_id: "pipeline-sales", stage_id: "sales-won", delay_seconds: 900, is_enabled: true,
    });
  });

  it.each(["in_app", "push", "in_app_only"])("round-trips the inbound deal assignee without a fixed address for %s", async (channel) => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    const props = { pipelines: routingPipelines, currentUserId: "user-test", availableUsers: workspaceUsers, onCancel: vi.fn(), onCreated };
    const view = renderEditor(<NotificationEditor {...props} />);

    expect(screen.queryByRole("option", { name: "Ответственный по сделке" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Событие"), "message.inbound.received");
    const employee = screen.getByLabelText("Сотрудник");
    expect(employee).toHaveValue("user-test");
    await user.selectOptions(employee, "Ответственный по сделке");
    await user.selectOptions(screen.getByLabelText("Канал"), channel);
    await user.type(screen.getByLabelText("Название правила"), "Входящие по сделке");
    await user.click(screen.getByRole("button", { name: "Создать правило" }));

    const [rule, template] = onCreated.mock.calls[0];
    expect(rule).toMatchObject({ audience: "employee", event_type: "message.inbound.received", channel });
    expect(rule.recipients).toEqual([{ kind: "deal_assignee" }]);
    view.unmount();

    renderEditor(<NotificationEditor {...props} rule={rule} template={template} />);
    expect(screen.getByLabelText("Сотрудник")).toHaveDisplayValue("Ответственный по сделке");
    await user.type(screen.getByLabelText("Название правила"), " (изменено)");
    await user.click(screen.getByRole("button", { name: "Сохранить правило" }));
    expect(onCreated.mock.calls[1][0].recipients).toEqual([{ kind: "deal_assignee" }]);
  });

  it("requires an explicit employee after leaving the inbound rule and preserves a fixed recipient", async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    renderEditor(<NotificationEditor pipelines={routingPipelines} currentUserId="user-test" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onCreated} />);

    await user.type(screen.getByLabelText("Название правила"), "Входящие");
    const event = screen.getByLabelText("Событие");
    await user.selectOptions(event, "message.inbound.received");
    await user.selectOptions(screen.getByLabelText("Сотрудник"), "Ответственный по сделке");
    await user.selectOptions(screen.getByLabelText("Получатель"), "client");
    expect(screen.queryByRole("option", { name: "Ответственный по сделке" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Получатель"), "employee");
    const employee = screen.getByLabelText("Сотрудник");
    expect(employee).toBeInvalid();
    await user.selectOptions(employee, "Ответственный по сделке");
    await user.selectOptions(event, "deal.created");
    expect(screen.queryByRole("option", { name: "Ответственный по сделке" })).not.toBeInTheDocument();
    expect(employee).toHaveDisplayValue("Выберите сотрудника");
    expect(employee).toBeInvalid();
    await user.click(screen.getByRole("button", { name: "Создать правило" }));
    expect(onCreated).not.toHaveBeenCalled();

    await user.selectOptions(employee, "employee-b");
    await user.selectOptions(event, "message.inbound.received");
    expect(employee).toHaveValue("employee-b");
    await user.click(screen.getByRole("button", { name: "Создать правило" }));
    expect(onCreated.mock.calls[0][0].recipients).toEqual([{ address: "employee-b", recipient_id: "employee-b" }]);
  });

  it("updates the existing template when editing notification text", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    const rule: ApiNotificationRule = {
      id: "rule-edit",
      template_id: "template-edit",
      name: "Старая формулировка",
      event_type: "lead.created",
      audience: "employee",
      channel: "in_app",
      pipeline_id: null,
      stage_id: null,
      source_id: null,
      filters: {},
      recipients: [{ address: "user-test", recipient_id: "user-test" }],
      delay_seconds: 0,
      require_client_consent: true,
      is_enabled: true,
      version: 3,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    const template: ApiNotificationTemplate = {
      id: "template-edit",
      name: "Старая формулировка — шаблон",
      channel: "in_app",
      subject_template: null,
      body_template: "Старый текст",
      is_active: true,
      version: 4,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    renderEditor(<NotificationEditor rule={rule} template={template} pipelines={routingPipelines} currentUserId="user-test" availableUsers={workspaceUsers} onCancel={vi.fn()} onCreated={onSaved} />);

    const body = screen.getByRole("textbox", { name: "Текст шаблона" });
    await user.clear(body);
    await user.type(body, "Новый понятный текст");
    await user.click(screen.getByRole("button", { name: "Сохранить правило" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(onSaved.mock.calls[0][0]).toMatchObject({ id: "rule-edit", template_id: "template-edit", version: 4 });
    expect(onSaved.mock.calls[0][1]).toMatchObject({ id: "template-edit", body_template: "Новый понятный текст", version: 5 });
  });

  it("creates a replacement template before changing a rule channel", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    const rule: ApiNotificationRule = {
      id: "rule-client-edit",
      template_id: "template-email",
      name: "Письмо клиенту",
      event_type: "purchase.due_soon",
      audience: "client",
      channel: "email",
      pipeline_id: null,
      stage_id: null,
      source_id: null,
      filters: {},
      recipients: [{ address: "anna@example.com", contact_id: "c-1", normalized_address: "anna@example.com" }],
      delay_seconds: 0,
      require_client_consent: true,
      is_enabled: false,
      version: 2,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    const template: ApiNotificationTemplate = {
      id: "template-email",
      name: "Письмо клиенту — шаблон",
      channel: "email",
      subject_template: "Событие в Pulse CRM",
      body_template: "Проверьте заказ",
      is_active: true,
      version: 2,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    renderEditor(<NotificationEditor rule={rule} template={template} pipelines={routingPipelines} currentUserId="user-test" onCancel={vi.fn()} onCreated={onSaved} />);

    await user.selectOptions(screen.getByRole("combobox", { name: "Канал" }), "telegram");
    const address = screen.getByRole("textbox", { name: "ID чата получателя" });
    await user.clear(address);
    await user.type(address, "chat-42");
    await user.type(screen.getByRole("textbox", { name: "Основание согласия" }), "Согласие в тестовой форме");
    await user.click(screen.getByRole("checkbox", { name: /Подтверждаю/ }));
    await user.click(screen.getByRole("button", { name: "Сохранить правило" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    const [savedRule, savedTemplate] = onSaved.mock.calls[0] as [ApiNotificationRule, ApiNotificationTemplate];
    expect(savedTemplate.channel).toBe("telegram");
    expect(savedTemplate.id).not.toBe(template.id);
    expect(savedRule).toMatchObject({
      id: rule.id,
      channel: "telegram",
      template_id: savedTemplate.id,
      recipients: [{ address: "chat-42", contact_id: "c-1", normalized_address: "chat-42" }],
      is_enabled: false,
    });
  });

  it("keeps a verified client rule enabled during safe text edits", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    const rule: ApiNotificationRule = {
      id: "rule-client-safe-edit",
      template_id: "template-client-safe",
      name: "Напоминание клиенту",
      event_type: "purchase.due_soon",
      audience: "client",
      channel: "email",
      pipeline_id: null,
      stage_id: null,
      source_id: null,
      filters: {},
      recipients: [{ address: "anna@example.com", contact_id: "c-1", normalized_address: "anna@example.com" }],
      delay_seconds: 0,
      require_client_consent: true,
      is_enabled: true,
      version: 2,
      created_at: "2026-08-01T10:00:00Z",
      updated_at: "2026-08-01T10:00:00Z",
    };
    const template: ApiNotificationTemplate = {
      id: rule.template_id,
      name: `${rule.name} — шаблон`,
      channel: "email",
      subject_template: "Событие в Pulse CRM",
      body_template: "Старый текст",
      is_active: true,
      version: 2,
      created_at: rule.created_at,
      updated_at: rule.updated_at,
    };
    renderEditor(<NotificationEditor rule={rule} template={template} pipelines={routingPipelines} currentUserId="user-test" onCancel={vi.fn()} onCreated={onSaved} />);

    expect(screen.queryByRole("textbox", { name: "Основание согласия" })).not.toBeInTheDocument();
    const body = screen.getByRole("textbox", { name: "Текст шаблона" });
    await user.clear(body);
    await user.type(body, "Обновлённый текст");
    await user.click(screen.getByRole("button", { name: "Сохранить правило" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(onSaved.mock.calls[0][0]).toMatchObject({
      id: rule.id,
      template_id: template.id,
      is_enabled: true,
    });
  });
});

function demoChannelForTest(): ApiChannelConnection {
  return {
    id: "channel-edit",
    kind: "email",
    name: "Почта",
    status: "active",
    settings: {},
    default_pipeline_id: "pipeline-sales",
    default_stage_id: "sales-new",
    default_assignee_id: null,
    has_credentials: true,
    last_healthcheck_at: null,
    last_error: null,
    version: 1,
    created_at: "2026-08-01T10:00:00Z",
    updated_at: "2026-08-01T10:00:00Z",
  };
}

describe("SettingsPage mobile actions", () => {
  it("keeps rule toggling and editing as sibling native buttons", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: /Оповещения/ }));

    const edit = screen.getByRole("button", { name: /Изменить правило Новый лид/ });
    const toggle = screen.getByRole("button", { name: /Выключить правило Новый лид/ });
    expect(edit.parentElement).toBe(toggle.parentElement);
    expect(edit.contains(toggle)).toBe(false);

    await user.click(edit);
    expect(await screen.findByRole("region", { name: /Изменение правила/ })).toBeInTheDocument();
  });

  it("opens accessible editors from floating add buttons and restores trigger focus", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("tab", { name: /Каналы/ }));
    const channelFab = screen.getByRole("button", { name: "Добавить канал" });
    expect(channelFab).toHaveClass("mobile-fab");
    expect(channelFab).toHaveAttribute("aria-controls", "channel-editor");
    await user.click(channelFab);
    const channelEditor = screen.getByRole("region", { name: "Подключение корпоративного канала" });
    expect(within(channelEditor).getByRole("heading", { level: 3, name: "Подключение корпоративного канала" })).toBeInTheDocument();
    await waitFor(() => expect(channelEditor).toHaveFocus());
    await user.click(within(channelEditor).getByRole("button", { name: "Закрыть форму" }));
    await waitFor(() => expect(channelFab).toHaveFocus());

    const desktopTrigger = screen.getByRole("button", { name: "Подключить канал" });
    await user.click(desktopTrigger);
    const reopenedEditor = screen.getByRole("region", { name: "Подключение корпоративного канала" });
    await waitFor(() => expect(reopenedEditor).toHaveFocus());
    await user.click(within(reopenedEditor).getByRole("button", { name: "Закрыть форму" }));
    await waitFor(() => expect(desktopTrigger).toHaveFocus());

    await user.click(screen.getByRole("tab", { name: /Оповещения/ }));
    const ruleFab = screen.getByRole("button", { name: "Добавить правило оповещения" });
    expect(ruleFab).toHaveClass("mobile-fab");
    expect(ruleFab).toHaveAttribute("aria-controls", "notification-rule-editor");
    await user.click(ruleFab);
    const ruleEditor = screen.getByRole("region", { name: "Новое правило и шаблон" });
    expect(within(ruleEditor).getByRole("heading", { level: 3, name: "Новое правило и шаблон" })).toBeInTheDocument();
    await waitFor(() => expect(ruleEditor).toHaveFocus());
    await user.click(within(ruleEditor).getByRole("button", { name: "Закрыть форму" }));
    await waitFor(() => expect(ruleFab).toHaveFocus());
  });
});
