import * as Tabs from "@radix-ui/react-tabs";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Bot,
  Braces,
  Check,
  ChevronRight,
  CirclePlay,
  Code2,
  Copy,
  Database,
  FileText,
  Globe2,
  Headset,
  Mail,
  MessageCircle,
  Pause,
  Pencil,
  Play,
  Plug,
  Plus,
  RefreshCcw,
  RotateCcw,
  Settings2,
  ShieldCheck,
  Smartphone,
  Trash2,
  Upload,
  UserPlus,
  Users,
  Webhook,
  X,
} from "lucide-react";
import { Fragment, useEffect, useId, useMemo, useRef, useState, type FormEvent, type MouseEvent as ReactMouseEvent, type ReactNode } from "react";

import AndroidRelease from "../components/AndroidRelease";
import { PublicBotLink } from "../features/max/PublicBotLink";
import { MaxEditor, QueueSettings } from "../features/max/Settings";
import { QuickRepliesSettings } from "../features/max/QuickReplies";
import { Button } from "../components/Button";
import { contacts as demoContacts } from "../data/demo";
import { ApiError, api, remoteEnabled } from "../lib/api";
import { parseAmoUserMapping, parseSelectOptions } from "../lib/settings-validation";
import { useAuth } from "../state/auth-store";
import { useCrm } from "../state/crm-store";
import type {
  ApiBackgroundJob,
  ApiAmoConnection,
  ApiAmoOAuthStart,
  ApiChannelConnection,
  ApiChannelKind,
  ApiContact,
  ApiContactConsent,
  ApiCustomField,
  ApiCustomFieldType,
  ApiHtmlForm,
  ApiImportJob,
  ApiImportReport,
  ApiNotificationChannel,
  ApiNotificationRule,
  ApiNotificationTemplate,
  ApiPipeline,
  ApiRequiredField,
  ApiStage,
  ApiSubscriptionImportResult,
  ApiUser,
  ApiWebhookEndpoint,
  ApiWebhookEndpointCreated,
  CursorPage,
  InvitationCreated,
} from "../types/api";
import type { Pipeline } from "../types/crm";
import { DaDataSettings } from "./DaDataSettings";
import { McpSettings } from "./McpSettings";

const DEMO_NOW = "2026-08-28T08:00:00+05:00";

const demoChannels: ApiChannelConnection[] = [
  { id: "demo-email", kind: "email", name: "Общая почта", status: "active", settings: { address: "sales@example.com" }, default_pipeline_id: "pipeline-repeat-sales", default_stage_id: "new", default_assignee_id: null, has_credentials: true, last_healthcheck_at: DEMO_NOW, last_error: null, version: 1, created_at: DEMO_NOW, updated_at: DEMO_NOW },
  { id: "demo-telegram", kind: "telegram", name: "Telegram", status: "active", settings: { username: "@pulse_sales_bot" }, default_pipeline_id: "pipeline-repeat-sales", default_stage_id: "new", default_assignee_id: null, has_credentials: true, last_healthcheck_at: DEMO_NOW, last_error: null, version: 1, created_at: DEMO_NOW, updated_at: DEMO_NOW },
  { id: "demo-max", max_public_url: "https://max.example.test/demo_bot", kind: "max", name: "MAX", status: "active", settings: { max_mode: "mixed", max_queue_id: "help", max_asr_enabled: true, max_asr_minutes: 10 }, default_pipeline_id: "pipeline-repeat-sales", default_stage_id: "new", default_assignee_id: "user-ak", has_credentials: true, last_healthcheck_at: null, last_error: null, version: 1, created_at: DEMO_NOW, updated_at: DEMO_NOW },
];

const demoWebhooks: ApiWebhookEndpoint[] = [
  { id: "demo-webhook", slug: "website-orders", name: "Заказы с сайта", pipeline_id: "pipeline-repeat-sales", stage_id: "new", assignee_id: null, source_id: null, is_active: true, version: 1, created_at: DEMO_NOW, updated_at: DEMO_NOW },
];

const demoForms: ApiHtmlForm[] = [
  { id: "demo-form", slug: "request-offer", title: "Запрос предложения", pipeline_id: "pipeline-repeat-sales", stage_id: "new", assignee_id: null, source_id: null, fields_schema: [], allowed_origins: ["https://example.com"], honeypot_field: "company_website", success_message: "Спасибо! Мы свяжемся с вами.", is_active: true, version: 1, created_at: DEMO_NOW, updated_at: DEMO_NOW },
];

const demoDealFields: ApiCustomField[] = [
  { id: "demo-field-segment", entity_type: "deal", key: "customer_segment", name: "Сегмент клиента", field_type: "select", options: ["Розница", "Опт", "VIP"], is_active: true },
  { id: "demo-field-contract", entity_type: "deal", key: "contract_signed", name: "Договор подписан", field_type: "boolean", options: [], is_active: true },
];

const builtInRequiredFields = [
  ["title", "Название"],
  ["amount", "Сумма"],
  ["assignee_id", "Ответственный"],
  ["source_id", "Источник"],
  ["company_id", "Компания"],
  ["contact_ids", "Контакт"],
  ["next_purchase_at", "Следующая покупка"],
] as const;

const inboundMessageEvent = "message.inbound.received";
const dealAssigneeRecipient = "deal_assignee";

const demoRules: ApiNotificationRule[] = [
  demoRule("Новый лид → ответственному в приложении", "lead.created", "in_app", true),
  {
    ...demoRule("Входящее сообщение → ответственному в приложении", inboundMessageEvent, "in_app", true),
    recipients: [{ kind: dealAssigneeRecipient }],
  },
  demoRule("Задача просрочена → ответственному в приложении", "task.overdue", "in_app", true),
  demoRule("Следующая покупка через 7 дней → клиенту по email", "purchase.due_soon", "email", false, "client"),
];

const defaultNotificationSubjectTemplate = "{event_title}";
const defaultNotificationBodyTemplate = "{event_summary}";

const notificationChannelLabels: Record<ApiNotificationChannel, string> = {
  in_app: "В приложении и Push",
  push: "Push",
  in_app_only: "Только в приложении",
  email: "Email",
  telegram: "Telegram",
  max: "MAX",
};
const notificationChannelsByAudience = {
  employee: ["in_app", "push", "in_app_only"],
  client: ["email", "telegram", "max"],
} as const;

function notificationTemplateName(name: string, channel: ApiNotificationChannel, templates: ApiNotificationTemplate[], current?: ApiNotificationTemplate) {
  // Templates are unique per name and channel. Switching back must not modify a previous template.
  const taken = new Set(templates.filter((item) => item.channel === channel && item.id !== current?.id).map((item) => item.name));
  for (let number = 1; ; number++) {
    const suffix = number === 1 ? " — шаблон" : ` — шаблон ${number}`;
    const candidate = name.slice(0, 160 - suffix.length) + suffix;
    if (!taken.has(candidate)) return candidate;
  }
}

function demoRule(name: string, eventType: string, channel: ApiNotificationChannel, enabled: boolean, audience: "employee" | "client" = "employee"): ApiNotificationRule {
  return { id: `demo-rule-${eventType}-${channel}`, template_id: `demo-template-${eventType}-${channel}`, name, event_type: eventType, audience, channel, pipeline_id: null, stage_id: null, source_id: null, filters: {}, recipients: [], delay_seconds: 0, require_client_consent: audience === "client", is_enabled: enabled, version: 1, created_at: DEMO_NOW, updated_at: DEMO_NOW };
}

export default function SettingsPage() {
  const { pipeline, pipelines, deals, loading } = useCrm();
  const [section, setSection] = useState("pipelines");
  const integrations = useRef<HTMLButtonElement>(null);
  return (
    <div className="page settings-page">
      <header className="page-header"><div><h1>Настройки</h1><p>Воронки, поля, каналы, интеграции, уведомления и импорт</p></div></header>
      <Tabs.Root value={section} onValueChange={setSection} orientation="vertical" className="settings-layout">
        <Tabs.List className="settings-nav" aria-label="Разделы настроек">
          <Tabs.Trigger value="pipelines"><Settings2 size={18} /> Воронки и поля</Tabs.Trigger>
          <Tabs.Trigger value="users"><Users size={18} /> Пользователи</Tabs.Trigger>
          <Tabs.Trigger value="channels"><MessageCircle size={18} /> Каналы</Tabs.Trigger>
          <Tabs.Trigger value="queues"><Headset size={18} /> Очереди поддержки</Tabs.Trigger>
          <Tabs.Trigger ref={integrations} value="integrations"><Plug size={18} /> Интеграции</Tabs.Trigger>
          <Tabs.Trigger value="notifications"><ShieldCheck size={18} /> Оповещения</Tabs.Trigger>
          <Tabs.Trigger value="import"><Database size={18} /> Импорт</Tabs.Trigger>
          <Tabs.Trigger value="android"><Smartphone size={18} /> Android</Tabs.Trigger>
        </Tabs.List>
        <div className="settings-content">
          <Tabs.Content value="pipelines"><PipelinesPanel currentPipeline={pipeline} dealsCount={deals.length} /></Tabs.Content>
          <Tabs.Content value="users"><InviteUsersPanel /></Tabs.Content>
          <Tabs.Content value="channels"><ChannelsPanel openMax={() => { setSection("integrations"); integrations.current?.focus(); }} pipelines={pipelines} currentPipelineId={pipeline.id} routingLoading={loading} /></Tabs.Content>
          <Tabs.Content value="queues"><QueuePanel /></Tabs.Content>
          <Tabs.Content value="integrations">
            <SettingsHeading title="Интеграции" description="Подключения к внешним сервисам" />
            <MaxIntegration pipelines={pipelines} currentPipelineId={pipeline.id} routingLoading={loading} />
            <DaDataSettings />
            <McpSettings />
          </Tabs.Content>
          <Tabs.Content value="notifications"><NotificationsPanel pipelines={pipelines} /></Tabs.Content>
          <Tabs.Content value="import"><ImportPanel /></Tabs.Content>
          <Tabs.Content value="android">
            <SettingsHeading title="Приложение для Android" description="Сотрудники найдут актуальный APK в меню аккаунта." />
            <section className="settings-section android-section"><AndroidRelease /></section>
          </Tabs.Content>
        </div>
      </Tabs.Root>
    </div>
  );
}

type PipelineManagementEditor =
  | { kind: "rename-pipeline"; pipeline: ApiPipeline }
  | { kind: "add-stage"; pipeline: ApiPipeline }
  | { kind: "rename-stage"; pipeline: ApiPipeline; stage: ApiStage };

function PipelinesPanel({ currentPipeline, dealsCount }: { currentPipeline: Pipeline; dealsCount: number }) {
  const queryClient = useQueryClient();
  const [editor, setEditor] = useState<"pipeline" | "custom-field" | null>(null);
  const [managementEditor, setManagementEditor] = useState<PipelineManagementEditor | null>(null);
  const [selectedStage, setSelectedStage] = useState<{ pipelineName: string; stage: ApiStage } | null>(null);
  const [localPipelines, setLocalPipelines] = useState<ApiPipeline[]>([pipelineToApi(currentPipeline)]);
  const [localCustomFields, setLocalCustomFields] = useState<ApiCustomField[]>(demoDealFields);
  const [requiredByStage, setRequiredByStage] = useState<Record<string, ApiRequiredField[]>>({});
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState("");
  const pipelinesQuery = useQuery({ queryKey: ["settings", "pipelines"], queryFn: () => api.get<ApiPipeline[]>("/pipelines"), enabled: remoteEnabled });
  const customFieldsQuery = useQuery({ queryKey: ["deal-custom-fields"], queryFn: () => api.get<ApiCustomField[]>("/custom-fields?entity_type=deal"), enabled: remoteEnabled });
  const pipelines = remoteEnabled ? pipelinesQuery.data ?? [] : localPipelines;
  const customFields = remoteEnabled ? customFieldsQuery.data ?? [] : localCustomFields;

  async function handleMutationConflict(reason: unknown, fallback: string) {
    if (remoteEnabled) await pipelinesQuery.refetch();
    window.dispatchEvent(new Event("pulse:refresh"));
    setManagementEditor(null);
    setActionError(errorMessage(reason, fallback));
  }

  async function created(createdPipeline: ApiPipeline) {
    if (remoteEnabled) await pipelinesQuery.refetch();
    else setLocalPipelines((items) => [...items, createdPipeline]);
    window.dispatchEvent(new Event("pulse:refresh"));
    setEditor(null);
  }

  async function pipelineRenamed(updatedPipeline: ApiPipeline) {
    if (remoteEnabled) await pipelinesQuery.refetch();
    else setLocalPipelines((items) => items.map((item) => item.id === updatedPipeline.id ? updatedPipeline : item));
    window.dispatchEvent(new Event("pulse:refresh"));
    setManagementEditor(null);
  }

  async function stageSaved(pipelineId: string, savedStage: ApiStage, creating: boolean) {
    if (remoteEnabled) {
      await pipelinesQuery.refetch();
    } else {
      setLocalPipelines((items) => items.map((item) => {
        if (item.id !== pipelineId) return item;
        const stages = creating ? [...item.stages, savedStage] : item.stages.map((stage) => stage.id === savedStage.id ? savedStage : stage);
        return { ...item, stages: normalizeDemoStages(stages) };
      }));
    }
    window.dispatchEvent(new Event("pulse:refresh"));
    setManagementEditor(null);
  }

  async function deleteStage(pipeline: ApiPipeline, stage: ApiStage) {
    if (!window.confirm(`Удалить этап «${stage.name}»? Сделки на этом этапе могут помешать удалению.`)) return;
    setDeletingId(stage.id);
    setActionError("");
    try {
      if (remoteEnabled) {
        await api.delete(`/stages/${stage.id}?expected_version=${stage.version}`);
        await pipelinesQuery.refetch();
      } else {
        setLocalPipelines((items) => items.map((item) => item.id === pipeline.id ? { ...item, stages: normalizeDemoStages(item.stages.filter((itemStage) => itemStage.id !== stage.id)) } : item));
      }
      setRequiredByStage((current) => {
        const next = { ...current };
        delete next[stage.id];
        return next;
      });
      if (selectedStage?.stage.id === stage.id) setSelectedStage(null);
      window.dispatchEvent(new Event("pulse:refresh"));
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) await handleMutationConflict(reason, "Не удалось удалить этап. Перенесите сделки на другой этап и повторите.");
      else setActionError(errorMessage(reason, "Не удалось удалить этап. Перенесите сделки на другой этап и повторите."));
    } finally {
      setDeletingId(null);
    }
  }

  async function deletePipeline(pipeline: ApiPipeline) {
    if (!window.confirm(`Удалить воронку «${pipeline.name}» вместе с её этапами? Действие нельзя отменить.`)) return;
    setDeletingId(pipeline.id);
    setActionError("");
    try {
      if (remoteEnabled) {
        await api.delete(`/pipelines/${pipeline.id}?expected_version=${pipeline.version}`);
        await pipelinesQuery.refetch();
      } else {
        setLocalPipelines((items) => items.filter((item) => item.id !== pipeline.id));
      }
      setManagementEditor(null);
      if (selectedStage?.stage.pipeline_id === pipeline.id) setSelectedStage(null);
      window.dispatchEvent(new Event("pulse:refresh"));
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) await handleMutationConflict(reason, "Не удалось удалить воронку. Сначала перенесите или удалите связанные сделки.");
      else setActionError(errorMessage(reason, "Не удалось удалить воронку. Сначала перенесите или удалите связанные сделки."));
    } finally {
      setDeletingId(null);
    }
  }

  async function customFieldCreated(createdField: ApiCustomField) {
    if (remoteEnabled) await customFieldsQuery.refetch();
    else setLocalCustomFields((items) => [...items, createdField]);
    setEditor(null);
  }

  async function deleteCustomField(field: ApiCustomField) {
    if (!window.confirm(`Удалить поле «${field.name}»? Оно исчезнет из карточек и обязательных полей этапов. Уже сохранённые значения сделок останутся в базе.`)) return;
    setDeletingId(field.id);
    setActionError("");
    try {
      if (remoteEnabled) {
        await api.delete(`/custom-fields/${field.id}`);
        await queryClient.invalidateQueries({ queryKey: ["deal-custom-fields"] });
      } else {
        setLocalCustomFields((items) => items.filter((item) => item.id !== field.id));
      }
      setRequiredByStage((current) => Object.fromEntries(
        Object.entries(current).map(([stageId, fields]) => [
          stageId,
          fields.filter((required) => required.field_definition_id !== field.id),
        ]),
      ));
      setSelectedStage(null);
      window.dispatchEvent(new Event("pulse:refresh"));
    } catch (reason) {
      setActionError(errorMessage(reason, "Не удалось удалить пользовательское поле."));
    } finally {
      setDeletingId(null);
    }
  }

  function requiredFieldsSaved(stageId: string, fields: ApiRequiredField[]) {
    setRequiredByStage((current) => ({ ...current, [stageId]: fields }));
    setSelectedStage(null);
  }

  return (
    <>
      <SettingsHeading title="Воронки и обязательные поля" action="Новая воронка" onAction={() => { setManagementEditor(null); setSelectedStage(null); setActionError(""); setEditor((value) => value === "pipeline" ? null : "pipeline"); }} />
      <div className="settings-quick-actions" aria-label="Настройка полей сделки">
        <Button compact onClick={() => { setManagementEditor(null); setSelectedStage(null); setActionError(""); setEditor((value) => value === "custom-field" ? null : "custom-field"); }}><Plus size={15} /> Новое поле сделки</Button>
      </div>
      {editor === "pipeline" ? <PipelineEditor position={pipelines.length} onCancel={() => setEditor(null)} onCreated={created} /> : null}
      {editor === "custom-field" ? <CustomFieldEditor onCancel={() => setEditor(null)} onCreated={customFieldCreated} /> : null}
      {managementEditor?.kind === "rename-pipeline" ? <RenamePipelineEditor pipeline={managementEditor.pipeline} onCancel={() => setManagementEditor(null)} onConflict={(reason) => handleMutationConflict(reason, "Воронка уже изменена другим пользователем. Данные обновлены — повторите действие.")} onSaved={pipelineRenamed} /> : null}
      {managementEditor?.kind === "add-stage" ? <StageEditor mode="create" pipeline={managementEditor.pipeline} onCancel={() => setManagementEditor(null)} onConflict={(reason) => handleMutationConflict(reason, "Состав воронки изменился. Данные обновлены — повторите добавление этапа.")} onSaved={(stage) => stageSaved(managementEditor.pipeline.id, stage, true)} /> : null}
      {managementEditor?.kind === "rename-stage" ? <StageEditor mode="rename" pipeline={managementEditor.pipeline} stage={managementEditor.stage} onCancel={() => setManagementEditor(null)} onConflict={(reason) => handleMutationConflict(reason, "Этап уже изменён другим пользователем. Данные обновлены — повторите действие.")} onSaved={(stage) => stageSaved(managementEditor.pipeline.id, stage, false)} /> : null}
      {selectedStage ? <RequiredFieldsEditor pipelineName={selectedStage.pipelineName} stage={selectedStage.stage} customFields={customFields} demoFields={requiredByStage[selectedStage.stage.id] ?? []} onCancel={() => setSelectedStage(null)} onSaved={requiredFieldsSaved} /> : null}
      {actionError ? <SettingsNotice tone="error">{actionError}</SettingsNotice> : null}
      {pipelinesQuery.isError ? <SettingsNotice tone="error">Не удалось загрузить список воронок.</SettingsNotice> : null}
      {customFieldsQuery.isError ? <SettingsNotice tone="error">Не удалось загрузить пользовательские поля сделок.</SettingsNotice> : null}
      <section className="settings-field-catalog" aria-label="Поля сделок">
        <header><div><strong>Пользовательские поля сделок</strong><span>Доступны в карточке и в правилах обязательности этапов.</span></div><em>{customFields.length}</em></header>
        <div>
          {customFields.map((field) => <span className="settings-field-chip" key={field.id}><span className="settings-field-chip__copy"><strong>{field.name}</strong><small>{fieldTypeLabel(field.field_type)} · {field.key}</small></span><button type="button" className="icon-button settings-field-chip__delete" aria-label={`Удалить поле сделки ${field.name}`} title="Удалить поле" disabled={deletingId === field.id} onClick={() => void deleteCustomField(field)}><Trash2 size={14} /></button></span>)}
          {!customFields.length && !customFieldsQuery.isLoading ? <small>Пока используются только встроенные поля.</small> : null}
          {customFieldsQuery.isLoading ? <small>Загружаем поля…</small> : null}
        </div>
      </section>
      {pipelines.map((pipeline) => (
        <section className="settings-section" key={pipeline.id}>
          <header><div><strong>{pipeline.name}</strong><span>{pipeline.stages.length} этапов · {pipeline.id === currentPipeline.id ? `${dealsCount} активных сделок` : "активная воронка"}</span></div><div className="pipeline-management"><button type="button" className="icon-button" aria-label={`Переименовать воронку ${pipeline.name}`} title="Переименовать воронку" onClick={() => { setEditor(null); setSelectedStage(null); setActionError(""); setManagementEditor({ kind: "rename-pipeline", pipeline }); }}><Pencil size={16} /></button><button type="button" className="icon-button" aria-label={`Добавить этап в воронку ${pipeline.name}`} title="Добавить этап" onClick={() => { setEditor(null); setSelectedStage(null); setActionError(""); setManagementEditor({ kind: "add-stage", pipeline }); }}><Plus size={17} /></button><button type="button" className="icon-button pipeline-management__delete" aria-label={`Удалить воронку ${pipeline.name}`} title="Удалить воронку" disabled={deletingId === pipeline.id} onClick={() => void deletePipeline(pipeline)}><Trash2 size={16} /></button></div></header>
          <div className="stage-settings">
            {pipeline.stages.map((stage, index) => {
              const savedFields = requiredByStage[stage.id];
              const summary = savedFields ? savedFields.length ? `${savedFields.length} обязательных полей` : "Обязательные поля не выбраны" : "Настроить обязательные поля";
              return <div className="stage-setting-row" key={stage.id}><button type="button" className="stage-setting-main" aria-label={`Обязательные поля этапа ${stage.name}`} disabled={remoteEnabled && (customFieldsQuery.isLoading || customFieldsQuery.isError)} onClick={() => { setEditor(null); setManagementEditor(null); setActionError(""); setSelectedStage({ pipelineName: pipeline.name, stage }); }}><i className="stage-dot" style={{ backgroundColor: stage.color }} /><span>{index + 1}</span><strong>{stage.name}</strong><small>{customFieldsQuery.isLoading && remoteEnabled ? "Загружаем поля…" : summary}</small><ChevronRight size={16} aria-hidden="true" /></button><div className="stage-setting-actions"><button type="button" className="icon-button" aria-label={`Переименовать этап ${stage.name}`} title="Переименовать этап" onClick={() => { setEditor(null); setSelectedStage(null); setActionError(""); setManagementEditor({ kind: "rename-stage", pipeline, stage }); }}><Pencil size={15} /></button>{stage.stage_type === "open" ? <button type="button" className="icon-button stage-setting-actions__delete" aria-label={`Удалить этап ${stage.name}`} title="Удалить этап" disabled={deletingId === stage.id} onClick={() => void deleteStage(pipeline, stage)}><Trash2 size={15} /></button> : null}</div></div>;
            })}
          </div>
        </section>
      ))}
    </>
  );
}

function PipelineEditor({ position, onCancel, onCreated }: { position: number; onCancel: () => void; onCreated: (pipeline: ApiPipeline) => void | Promise<void> }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    const payload = {
      name: String(data.get("name")).trim(),
      position,
      stages: [
        { name: "Новый лид", color: "#4B96F8", position: 0, stage_type: "open" },
        { name: "Связались", color: "#6D5DF7", position: 1, stage_type: "open" },
        { name: "Предложение", color: "#20B878", position: 2, stage_type: "open" },
        { name: "Успешно реализовано", color: "#16A36D", position: 3, stage_type: "won" },
        { name: "Закрыто и не реализовано", color: "#929AAA", position: 4, stage_type: "lost" },
      ],
    };
    try {
      const created = remoteEnabled ? await api.post<ApiPipeline>("/pipelines", payload) : demoPipeline(payload.name, position);
      await onCreated(created);
    } catch (reason) {
      setError(errorMessage(reason, "Не удалось создать воронку. Проверьте уникальность названия."));
    } finally {
      setSaving(false);
    }
  }
  return (
    <SettingsEditor title="Новая воронка" icon={<Settings2 size={19} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid"><label className="field"><span>Название воронки</span><input name="name" required maxLength={160} placeholder="Например, Корпоративные продажи" /></label></div>
        <p className="settings-form-help">Будут созданы три рабочих этапа, а также системные этапы успешного и неуспешного закрытия.</p>
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} onCancel={onCancel} submitLabel="Создать воронку" />
      </form>
    </SettingsEditor>
  );
}

function RenamePipelineEditor({ pipeline, onCancel, onConflict, onSaved }: { pipeline: ApiPipeline; onCancel: () => void; onConflict: (reason: unknown) => void | Promise<void>; onSaved: (pipeline: ApiPipeline) => void | Promise<void> }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const name = String(data.get("name")).trim();
    setSaving(true);
    setError("");
    try {
      const updated = remoteEnabled
        ? await api.patch<ApiPipeline>(`/pipelines/${pipeline.id}`, { name, expected_version: pipeline.version })
        : { ...pipeline, name, version: pipeline.version + 1 };
      await onSaved(updated);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) await onConflict(reason);
      else setError(errorMessage(reason, "Не удалось переименовать воронку. Проверьте уникальность названия и обновите страницу."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <SettingsEditor title={`Переименовать · ${pipeline.name}`} icon={<Pencil size={18} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid"><label className="field"><span>Название воронки</span><input name="name" required maxLength={160} defaultValue={pipeline.name} autoFocus /></label></div>
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} onCancel={onCancel} submitLabel="Сохранить название" />
      </form>
    </SettingsEditor>
  );
}

type StageEditorProps =
  | { mode: "create"; pipeline: ApiPipeline; onCancel: () => void; onConflict: (reason: unknown) => void | Promise<void>; onSaved: (stage: ApiStage) => void | Promise<void> }
  | { mode: "rename"; pipeline: ApiPipeline; stage: ApiStage; onCancel: () => void; onConflict: (reason: unknown) => void | Promise<void>; onSaved: (stage: ApiStage) => void | Promise<void> };

function StageEditor(props: StageEditorProps) {
  const stage = props.mode === "rename" ? props.stage : null;
  const [color, setColor] = useState(stage?.color ?? "#4B96F8");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const name = String(data.get("name")).trim();
    setSaving(true);
    setError("");
    try {
      let saved: ApiStage;
      if (props.mode === "create") {
        saved = remoteEnabled
          ? await api.post<ApiStage>(`/pipelines/${props.pipeline.id}/stages`, { name, color, stage_type: "open" })
          : demoStage(props.pipeline, name, color);
      } else {
        saved = remoteEnabled
          ? await api.patch<ApiStage>(`/stages/${props.stage.id}`, { name, color, expected_version: props.stage.version })
          : { ...props.stage, name, color, version: props.stage.version + 1 };
      }
      await props.onSaved(saved);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) await props.onConflict(reason);
      else setError(errorMessage(reason, props.mode === "create" ? "Не удалось добавить этап. Проверьте название и повторите." : "Не удалось изменить этап. Обновите страницу и повторите."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <SettingsEditor title={props.mode === "create" ? `Новый этап · ${props.pipeline.name}` : `Изменить этап · ${stage?.name}`} icon={props.mode === "create" ? <Plus size={19} /> : <Pencil size={18} />} onCancel={props.onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid">
          <label className="field"><span>Название этапа</span><input name="name" required maxLength={120} defaultValue={stage?.name ?? ""} placeholder="Например, Согласование" autoFocus /></label>
          <label className="field stage-color-field"><span>Цвет этапа</span><span><input aria-label="Цвет этапа" name="color" type="color" value={color} onChange={(event) => setColor(event.target.value.toUpperCase())} /><code>{color}</code></span></label>
        </div>
        <p className="settings-form-help">Новый этап добавляется в конец рабочих этапов перед успешным и неуспешным закрытием.</p>
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} onCancel={props.onCancel} submitLabel={props.mode === "create" ? "Добавить этап" : "Сохранить этап"} />
      </form>
    </SettingsEditor>
  );
}

function CustomFieldEditor({ onCancel, onCreated }: { onCancel: () => void; onCreated: (field: ApiCustomField) => void | Promise<void> }) {
  const [fieldType, setFieldType] = useState<ApiCustomFieldType>("text");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      const options = fieldType === "select" ? parseSelectOptions(String(data.get("options") ?? "")) : [];
      if (fieldType === "select" && !options.length) throw new Error("Добавьте хотя бы один вариант для поля-списка.");
      const payload = {
        entity_type: "deal" as const,
        name: String(data.get("name")).trim(),
        key: String(data.get("key")).trim().toLowerCase(),
        field_type: fieldType,
        options,
      };
      const created = remoteEnabled ? await api.post<ApiCustomField>("/custom-fields", payload) : demoCustomField(payload);
      await onCreated(created);
    } catch (reason) {
      setError(errorMessage(reason, "Не удалось создать поле. Проверьте системный ключ и варианты списка."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <SettingsEditor title="Новое поле сделки" icon={<FileText size={19} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid">
          <label className="field"><span>Название</span><input name="name" required maxLength={120} placeholder="Например, Размер компании" /></label>
          <label className="field"><span>Системный ключ</span><input name="key" required maxLength={64} pattern="[a-z][a-z0-9_]*" title="Латинские строчные буквы, цифры и подчёркивание; первый символ — буква" placeholder="company_size" /></label>
          <label className="field"><span>Тип</span><select name="field_type" value={fieldType} onChange={(event) => setFieldType(event.target.value as ApiCustomFieldType)}><option value="text">Текст</option><option value="number">Число</option><option value="date">Дата</option><option value="boolean">Флаг</option><option value="select">Список</option></select></label>
        </div>
        {fieldType === "select" ? <label className="field"><span>Варианты списка</span><textarea name="options" required rows={4} placeholder={"Розница\nОпт\nVIP"} /></label> : null}
        <p className="settings-form-help">Ключ используется в API и импорте: латинские строчные буквы, цифры и подчёркивание. После создания тип и ключ не меняются.</p>
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} onCancel={onCancel} submitLabel="Создать поле" />
      </form>
    </SettingsEditor>
  );
}

function RequiredFieldsEditor({ pipelineName, stage, customFields, demoFields, onCancel, onSaved }: { pipelineName: string; stage: ApiStage; customFields: ApiCustomField[]; demoFields: ApiRequiredField[]; onCancel: () => void; onSaved: (stageId: string, fields: ApiRequiredField[]) => void }) {
  const requiredQuery = useQuery({
    queryKey: ["settings", "required-fields", stage.id],
    queryFn: () => api.get<ApiRequiredField[]>(`/stages/${stage.id}/required-fields`),
    enabled: remoteEnabled,
    retry: false,
  });

  if (remoteEnabled && requiredQuery.isLoading) {
    return <SettingsEditor title={`Обязательные поля · ${stage.name}`} icon={<Check size={19} />} onCancel={onCancel}><div className="settings-editor__body"><SettingsNotice tone="neutral">Загружаем настройки этапа…</SettingsNotice></div></SettingsEditor>;
  }
  if (remoteEnabled && requiredQuery.isError) {
    return <SettingsEditor title={`Обязательные поля · ${stage.name}`} icon={<Check size={19} />} onCancel={onCancel}><div className="settings-editor__body"><SettingsNotice tone="error">Не удалось загрузить обязательные поля этапа.</SettingsNotice><Button compact onClick={() => void requiredQuery.refetch()}><RefreshCcw size={15} /> Повторить</Button></div></SettingsEditor>;
  }

  const initialFields = remoteEnabled ? requiredQuery.data ?? [] : demoFields;
  const stateKey = `${stage.id}:${initialFields.map((field) => field.built_in_key ?? field.field_definition_id).join(",")}`;
  return <RequiredFieldsForm key={stateKey} pipelineName={pipelineName} stage={stage} customFields={customFields} initialFields={initialFields} onCancel={onCancel} onSaved={onSaved} />;
}

function RequiredFieldsForm({ pipelineName, stage, customFields, initialFields, onCancel, onSaved }: { pipelineName: string; stage: ApiStage; customFields: ApiCustomField[]; initialFields: ApiRequiredField[]; onCancel: () => void; onSaved: (stageId: string, fields: ApiRequiredField[]) => void }) {
  const [selected, setSelected] = useState(() => new Set(initialFields.map((field) => field.built_in_key ? `built-in:${field.built_in_key}` : `custom:${field.field_definition_id}`)));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  function toggle(value: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(value)) next.delete(value); else next.add(value);
      return next;
    });
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    const fields = [
      ...builtInRequiredFields.filter(([key]) => selected.has(`built-in:${key}`)).map(([key]) => ({ built_in_key: key })),
      ...customFields.filter((field) => selected.has(`custom:${field.id}`)).map((field) => ({ field_definition_id: field.id })),
    ];
    try {
      const saved = remoteEnabled ? await api.put<ApiRequiredField[]>(`/stages/${stage.id}/required-fields`, { fields }) : demoRequiredFields(fields);
      onSaved(stage.id, saved);
    } catch (reason) {
      setError(errorMessage(reason, "Не удалось сохранить обязательные поля этапа."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <SettingsEditor title={`Обязательные поля · ${stage.name}`} icon={<Check size={19} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <p className="settings-form-help">Воронка «{pipelineName}». Лид сохранится на текущем этапе, но переход дальше будет заблокирован, пока выбранные поля не заполнены.</p>
        <fieldset className="required-fields-group">
          <legend>Встроенные поля</legend>
          <div className="required-fields-grid">
            {builtInRequiredFields.map(([key, label]) => <label key={key}><input type="checkbox" checked={selected.has(`built-in:${key}`)} onChange={() => toggle(`built-in:${key}`)} /><span><strong>{label}</strong><small>{key}</small></span></label>)}
          </div>
        </fieldset>
        <fieldset className="required-fields-group">
          <legend>Пользовательские поля сделки</legend>
          {customFields.length ? <div className="required-fields-grid">{customFields.map((field) => <label key={field.id}><input type="checkbox" checked={selected.has(`custom:${field.id}`)} onChange={() => toggle(`custom:${field.id}`)} /><span><strong>{field.name}</strong><small>{fieldTypeLabel(field.field_type)} · {field.key}</small></span></label>)}</div> : <p className="settings-form-help">Пользовательских полей пока нет. Создайте поле сделки, затем вернитесь к этапу.</p>}
        </fieldset>
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} onCancel={onCancel} submitLabel="Сохранить обязательность" />
      </form>
    </SettingsEditor>
  );
}

interface RoutingProps {
  pipelines: Pipeline[];
  currentPipelineId: string;
  routingLoading: boolean;
}

function useChannels() {
  const [local, setLocal] = useState(demoChannels);
  const query = useQuery({
    queryKey: ["settings", "channels"],
    queryFn: () => api.get<ApiChannelConnection[]>("/admin/integrations/channels"),
    enabled: remoteEnabled,
  });
  function saveDemo(saved: ApiChannelConnection) {
    setLocal((items) => items.some((item) => item.id === saved.id)
      ? items.map((item) => item.id === saved.id ? saved : item) : [saved, ...items]);
  }
  return { query, items: remoteEnabled ? query.data ?? [] : local, saveDemo };
}

export function MaxIntegration({ pipelines, currentPipelineId, routingLoading }: RoutingProps) {
  const { query, items, saveDemo } = useChannels();
  const bots = items.filter((channel) => channel.kind === "max");
  const [editor, setEditor] = useState<ApiChannelConnection | "new" | null>(null);
  const [conflict, setConflict] = useState("");
  const assignees = useAssignableUsers(editor ? undefined : []);
  const card = useRef<HTMLElement>(null);
  const hasStage = pipelines.some((pipeline) => routableStages(pipeline).length);
  const disabled = routingLoading || !hasStage;

  function close() {
    setEditor(null);
    setConflict("");
    card.current?.focus();
  }
  async function refresh(id: string) {
    const result = await query.refetch();
    const current = result.data?.find((item) => item.id === id && item.kind === "max");
    if (result.isError || !current) {
      setConflict("Не удалось обновить подключение. Закройте форму и повторите загрузку.");
      return;
    }
    setEditor(current);
    setConflict("Подключение уже изменено. Проверьте актуальные настройки перед сохранением.");
  }

  return (
    <section ref={card} tabIndex={-1} className="integration-settings mx-integration" aria-labelledby="max-title">
      <header>
        <span className="import-panel__icon"><Bot size={25} /></span>
        <div>
          <h3 id="max-title">MAX</h3>
          <p>Один бот для продаж и техподдержки. Голосовые сообщения распознаёт tinyasr на сервере CRM.</p>
        </div>
        {!query.isLoading && !query.isError && !editor && !bots.length && <span className="status-pill">Не подключено</span>}
      </header>
      {routingLoading ? <p role="status">Загружаем воронки…</p> : !hasStage && <p role="alert">Для настройки MAX нужна воронка с открытым этапом.</p>}
      {conflict && <p role="alert">{conflict}</p>}
      {editor ? (
        <MaxEditor key={editor === "new" ? "new" : editor.id + ":" + editor.version}
          channel={editor === "new" ? undefined : editor} pipelines={pipelines} defaultPipelineId={currentPipelineId}
          users={assignees.users} routingDisabled={disabled} onCancel={close} onConflict={refresh}
          onCreated={(saved) => { if (!remoteEnabled) saveDemo(saved); close(); }} />
      ) : query.isError ? (
        <div className="integration-settings__actions">
          <span role="alert">Не удалось загрузить подключения MAX.</span>
          <Button compact onClick={() => void query.refetch()}>Повторить</Button>
        </div>
      ) : query.isLoading ? <p role="status">Проверяем подключение MAX…</p> : <>
        {bots.map((bot) => (
          <Fragment key={bot.id}>
            <button type="button" className="channel-row" aria-label={`Настроить бота MAX · ${bot.name}`}
              onClick={() => setEditor(bot)}>
              <span className="channel-icon"><MessageCircle size={19} /></span>
              <span>
                <strong>{bot.name}</strong>
                <small>{bot.settings.max_mode === "mixed" ? "По выбору клиента" : bot.settings.max_mode === "support" ? "В заявки" : bot.settings.max_mode === "sales" ? "В сделки" : "Прежний режим"}</small>
                {bot.last_error && <small className="settings-inline-error">{bot.last_error}</small>}
              </span>
              <StatusPill status={bot.status} /><ChevronRight size={18} aria-hidden="true" />
            </button>
            {bot.status === "active" && bot.max_public_url &&
              <PublicBotLink key={bot.max_public_url} name="Ссылка для клиентов" url={bot.max_public_url} />}
          </Fragment>
        ))}
        <div className="integration-settings__actions">
          <Button compact variant={bots.length ? "secondary" : "primary"} disabled={disabled} onClick={() => setEditor("new")}>
            <Plus size={16} />{bots.length ? "Подключить другого бота" : "Подключить бота MAX"}
          </Button>
          <QuickRepliesSettings />
          {!bots.length && <p>Для приёма заявок сначала создайте очередь в разделе «Очереди поддержки».</p>}
        </div>
      </>}
    </section>
  );
}

export function ChannelsPanel({ pipelines, currentPipelineId, routingLoading, requireLoadedRouting = remoteEnabled, openMax }: RoutingProps & { requireLoadedRouting?: boolean; openMax?: () => void }) {
  const [editor, setEditor] = useState<"channel" | "webhook" | "form" | null>(null);
  const [editingChannel, setEditingChannel] = useState<ApiChannelConnection | null>(null);
  const { query: channelsQuery, items, saveDemo } = useChannels();
  const channels = items.filter((channel) => channel.kind !== "max");
  const [localWebhooks, setLocalWebhooks] = useState(demoWebhooks);
  const [localForms, setLocalForms] = useState(demoForms);
  const [webhookSecret, setWebhookSecret] = useState<ApiWebhookEndpointCreated | null>(null);
  const [actionError, setActionError] = useState("");
  const formsQuery = useQuery({ queryKey: ["settings", "forms"], queryFn: () => api.get<ApiHtmlForm[]>("/admin/integrations/forms"), enabled: remoteEnabled });
  const webhooksQuery = useQuery({ queryKey: ["settings", "webhooks"], queryFn: () => api.get<ApiWebhookEndpoint[]>("/admin/integrations/webhooks"), enabled: remoteEnabled });
  const forms = remoteEnabled ? formsQuery.data ?? [] : localForms;
  const webhooks = remoteEnabled ? webhooksQuery.data ?? [] : localWebhooks;
  const loadFailed = channelsQuery.isError || formsQuery.isError || webhooksQuery.isError;
  const routingState = !requireLoadedRouting ? "ready" : routingLoading ? "loading" : pipelines.length ? "ready" : "empty";
  const routingDisabled = routingState !== "ready";
  const returnFocusRef = useRef<HTMLButtonElement | null>(null);

  function restoreTriggerFocus() {
    window.setTimeout(() => returnFocusRef.current?.focus(), 0);
  }

  function closeEditor() {
    setEditor(null);
    setEditingChannel(null);
    setActionError("");
    restoreTriggerFocus();
  }

  function toggleEditor(kind: "channel" | "webhook" | "form", event: ReactMouseEvent<HTMLButtonElement>) {
    if (routingDisabled) return;
    setActionError("");
    returnFocusRef.current = event.currentTarget;
    if (editor === kind) {
      closeEditor();
      return;
    }
    setEditingChannel(null);
    setEditor(kind);
  }

  function editChannel(channel: ApiChannelConnection, event: ReactMouseEvent<HTMLButtonElement>) {
    returnFocusRef.current = event.currentTarget;
    setEditor(null);
    setActionError("");
    setEditingChannel(channel);
  }

  async function savedChannel(saved: ApiChannelConnection) {
    if (remoteEnabled) await channelsQuery.refetch();
    else saveDemo(saved);
    closeEditor();
  }
  async function refreshChannelAfterConflict(channelId: string) {
    if (!remoteEnabled) return;
    const result = await channelsQuery.refetch();
    const refreshed = result.data?.find((item) => item.id === channelId);
    if (refreshed) setEditingChannel(refreshed);
    setActionError("Канал уже изменён другим пользователем. Загружены актуальные данные — проверьте их и повторите сохранение.");
  }
  async function createdWebhook(created: ApiWebhookEndpointCreated) {
    if (remoteEnabled) await webhooksQuery.refetch(); else setLocalWebhooks((items) => [created, ...items]);
    setWebhookSecret(created);
    closeEditor();
  }
  async function createdForm(created: ApiHtmlForm) {
    if (remoteEnabled) await formsQuery.refetch(); else setLocalForms((items) => [created, ...items]);
    closeEditor();
  }

  return (
    <>
      <SettingsHeading title="Общие каналы компании" action="Подключить канал" actionControls="channel-editor" actionExpanded={editor === "channel"} actionDisabled={routingDisabled} mobileFab onAction={(event) => toggleEditor("channel", event)} />
      <button type="button" className="mobile-fab settings-panel__mobile-add" aria-label="Добавить канал" aria-controls="channel-editor" aria-expanded={editor === "channel"} hidden={editor !== null || editingChannel !== null} disabled={routingDisabled} onClick={(event) => toggleEditor("channel", event)}><Plus size={26} aria-hidden="true" /></button>
      <div className="settings-quick-actions" aria-label="Добавить источник">
        {openMax && <Button compact onClick={openMax}><Plug size={16} /> MAX в интеграциях</Button>}
        <Button compact disabled={routingDisabled} aria-controls="webhook-editor" aria-expanded={editor === "webhook"} onClick={(event) => toggleEditor("webhook", event)}><Webhook size={16} /> Webhook</Button>
        <Button compact disabled={routingDisabled} aria-controls="html-form-editor" aria-expanded={editor === "form"} onClick={(event) => toggleEditor("form", event)}><Code2 size={16} /> HTML-форма</Button>
      </div>
      {routingState === "loading" ? <SettingsNotice tone="neutral">Загружаем доступные воронки и этапы. Добавление источника станет доступно после загрузки.</SettingsNotice> : null}
      {routingState === "empty" ? <SettingsNotice tone="error">Нет доступных воронок. Создайте активную воронку с рабочим этапом и повторите попытку.</SettingsNotice> : null}
      {loadFailed ? <SettingsNotice tone="error">Не удалось загрузить часть подключений. Обновите страницу или проверьте доступ администратора.</SettingsNotice> : null}
      {actionError ? <SettingsNotice tone="error">{actionError}</SettingsNotice> : null}
      {editor === "channel" || editingChannel ? <ChannelEditor key={editingChannel ? `${editingChannel.id}:${editingChannel.version}` : "new"} channel={editingChannel ?? undefined} pipelines={pipelines} defaultPipelineId={currentPipelineId} routingDisabled={routingDisabled} onCancel={closeEditor} onCreated={savedChannel} onConflict={refreshChannelAfterConflict} /> : null}
      {editor === "webhook" ? <WebhookEditor pipelines={pipelines} defaultPipelineId={currentPipelineId} routingDisabled={routingDisabled} onCancel={closeEditor} onCreated={createdWebhook} /> : null}
      {editor === "form" ? <HtmlFormEditor pipelines={pipelines} defaultPipelineId={currentPipelineId} routingDisabled={routingDisabled} onCancel={closeEditor} onCreated={createdForm} /> : null}
      {webhookSecret ? <WebhookSecret result={webhookSecret} onClose={() => setWebhookSecret(null)} /> : null}
      <section className="channel-list" aria-label="Подключённые источники">
        {channels.map((channel) => <button type="button" className="channel-row" key={channel.id} aria-label={`Изменить канал ${channel.name}`} onClick={(event) => editChannel(channel, event)}><span className="channel-icon">{channel.kind === "email" ? <Mail size={20} /> : <Bot size={20} />}</span><span><strong>{channel.name}</strong><small>{channelLabel(channel.kind)} · {routeLabel(channel.default_pipeline_id, channel.default_stage_id, pipelines)}</small>{channel.last_error ? <small className="settings-inline-error">{channel.last_error}</small> : null}</span><StatusPill status={channel.status} /><ChevronRight size={18} aria-hidden="true" /></button>)}
        {webhooks.map((endpoint) => <div className="channel-row" key={endpoint.id}><span className="channel-icon"><Braces size={20} /></span><span><strong>{endpoint.name}</strong><small>POST /hooks/v1/generic/{endpoint.slug}</small></span><StatusPill status={endpoint.is_active ? "active" : "disabled"} /><ChevronRight size={18} aria-hidden="true" /></div>)}
        {forms.map((form) => <div className="channel-row" key={form.id}><span className="channel-icon"><FileText size={20} /></span><span><strong>{form.title}</strong><small>/forms/{form.slug} · {form.allowed_origins.length || "только Pulse"} домен(а)</small></span><StatusPill status={form.is_active ? "active" : "disabled"} /><ChevronRight size={18} aria-hidden="true" /></div>)}
        {!channels.length && !webhooks.length && !forms.length && !channelsQuery.isLoading ? <SettingsEmpty icon={<MessageCircle size={22} />} title="Источники пока не подключены" text="Добавьте корпоративную почту, бота, webhook или форму." /> : null}
      </section>
    </>
  );
}

function routableStages(pipeline: Pipeline | undefined): Pipeline["stages"] {
  return pipeline?.stages.filter((stage) => stage.stageType !== "won" && stage.stageType !== "lost") ?? [];
}

function QueuePanel() {
  const assignees = useAssignableUsers();
  return <QueueSettings users={assignees.users} />;
}

function useAssignableUsers(availableUsers?: ApiUser[]) {
  const usersQuery = useQuery({
    queryKey: ["users"],
    queryFn: ({ signal }) => api.get<ApiUser[]>("/users", { signal }),
    enabled: remoteEnabled && availableUsers === undefined,
  });
  return {
    users: availableUsers ?? (remoteEnabled ? usersQuery.data ?? [] : []),
    isError: availableUsers === undefined && usersQuery.isError,
  };
}

function AssigneeField({ users, name, defaultValue = "" }: { users: ApiUser[]; name: "assignee_id" | "default_assignee_id"; defaultValue?: string }) {
  return (
    <label className="field">
      <span>Ответственный</span>
      <select name={name} defaultValue={defaultValue}>
        <option value="">Не назначен</option>
        {users.map((user) => <option key={user.id} value={user.id}>{user.full_name || user.email}</option>)}
      </select>
    </label>
  );
}

function usePipelineStageSelection(pipelines: Pipeline[], defaultPipelineId: string, defaultStageId?: string | null) {
  const initialPipeline = pipelines.find((pipeline) => pipeline.id === defaultPipelineId) ?? pipelines[0];
  const [pipelineId, setPipelineId] = useState(initialPipeline?.id ?? "");
  const initialStages = routableStages(initialPipeline);
  const [stageId, setStageId] = useState(initialStages.some((stage) => stage.id === defaultStageId) ? defaultStageId ?? "" : initialStages[0]?.id ?? "");
  const selectedPipeline = pipelines.find((pipeline) => pipeline.id === pipelineId);
  const stages = useMemo(() => routableStages(selectedPipeline), [selectedPipeline]);

  useEffect(() => {
    if (selectedPipeline || pipelines.length === 0) return;
    const fallback = pipelines.find((pipeline) => pipeline.id === defaultPipelineId) ?? pipelines[0];
    setPipelineId(fallback?.id ?? "");
    setStageId(routableStages(fallback)[0]?.id ?? "");
  }, [defaultPipelineId, pipelines, selectedPipeline]);

  useEffect(() => {
    if (!selectedPipeline || stages.some((stage) => stage.id === stageId)) return;
    setStageId(stages[0]?.id ?? "");
  }, [selectedPipeline, stageId, stages]);

  function selectPipeline(nextPipelineId: string) {
    const nextPipeline = pipelines.find((pipeline) => pipeline.id === nextPipelineId);
    setPipelineId(nextPipelineId);
    setStageId(routableStages(nextPipeline)[0]?.id ?? "");
  }

  return { pipelineId, stageId, selectedPipeline, stages, selectPipeline, setStageId };
}

export function ChannelEditor({ channel, pipelines, defaultPipelineId, routingDisabled = false, availableUsers, onCancel, onCreated, onConflict }: { channel?: ApiChannelConnection; pipelines: Pipeline[]; defaultPipelineId: string; routingDisabled?: boolean; availableUsers?: ApiUser[]; onCancel: () => void; onCreated: (saved: ApiChannelConnection) => void | Promise<void>; onConflict?: (channelId: string) => void | Promise<void> }) {
  const editing = Boolean(channel);
  const [kind, setKind] = useState<ApiChannelKind>(channel?.kind ?? "email");
  const [credentials, setCredentials] = useState(channel ? "" : credentialsExample("email"));
  const [connectionStatus, setConnectionStatus] = useState(channel?.status ?? "active");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const assignees = useAssignableUsers(availableUsers);
  const route = usePipelineStageSelection(pipelines, channel?.default_pipeline_id ?? defaultPipelineId, channel?.default_stage_id);
  const selectedStage = route.stages.find((stage) => stage.id === route.stageId);
  const routeReady = !routingDisabled && Boolean(route.selectedPipeline && selectedStage);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      if (!routeReady || !route.selectedPipeline || !selectedStage) throw new Error("Дождитесь загрузки воронок и выберите начальный этап.");
      let parsedCredentials: Record<string, unknown> | undefined;
      if (credentials.trim()) {
        const parsed = JSON.parse(credentials) as unknown;
        if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") throw new Error("JSON должен быть объектом");
        parsedCredentials = parsed as Record<string, unknown>;
      }
      const sharedPayload = { name: String(data.get("name")).trim(), status: connectionStatus, default_pipeline_id: route.selectedPipeline.id, default_stage_id: selectedStage.id, default_assignee_id: String(data.get("default_assignee_id") ?? "").trim() || null };
      const saved = remoteEnabled
        ? channel
          ? await api.patch<ApiChannelConnection>(`/admin/integrations/channels/${channel.id}`, { expected_version: channel.version, ...sharedPayload, ...(parsedCredentials ? { credentials: parsedCredentials } : {}) })
          : await api.post<ApiChannelConnection>("/admin/integrations/channels", { kind, ...sharedPayload, credentials: parsedCredentials ?? {}, settings: {} })
        : channel
          ? { ...channel, ...sharedPayload, has_credentials: parsedCredentials ? true : channel.has_credentials, version: channel.version + 1, updated_at: new Date().toISOString() }
          : demoChannel(kind, sharedPayload.name, sharedPayload.default_pipeline_id, sharedPayload.default_stage_id, sharedPayload.default_assignee_id);
      await onCreated(saved);
    } catch (reason) {
      if (channel && reason instanceof ApiError && reason.status === 409) await onConflict?.(channel.id);
      setError(errorMessage(reason, editing ? "Не удалось изменить канал." : "Не удалось подключить канал. Проверьте JSON и реквизиты."));
    } finally {
      setSaving(false);
    }
  }
  return (
    <SettingsEditor id="channel-editor" title={editing ? `Изменение канала · ${channel?.name}` : "Подключение корпоративного канала"} icon={<Bot size={19} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid">
          <label className="field"><span>Тип канала</span><select name="kind" value={kind} disabled={editing} onChange={(event) => { const next = event.target.value as ApiChannelKind; setKind(next); setCredentials(credentialsExample(next)); }}><option value="email">Email (IMAP/SMTP)</option><option value="telegram">Telegram-бот</option></select></label>
          <label className="field"><span>Название</span><input name="name" required maxLength={160} placeholder="Например, Общая почта" defaultValue={channel?.name ?? ""} /></label>
          {editing ? <label className="field"><span>Состояние</span><select name="status" value={connectionStatus} onChange={(event) => setConnectionStatus(event.target.value as ApiChannelConnection["status"])}><option value="active">Активен</option><option value="disabled">Выключен</option><option value="degraded">Требует настройки</option></select></label> : null}
          <label className="field"><span>Воронка</span><select name="pipeline_id" value={route.selectedPipeline?.id ?? ""} required disabled={routingDisabled || !pipelines.length} onChange={(event) => route.selectPipeline(event.target.value)}>{!pipelines.length ? <option value="">Воронки недоступны</option> : null}{pipelines.map((pipeline) => <option key={pipeline.id} value={pipeline.id}>{pipeline.name}</option>)}</select></label>
          <label className="field"><span>Начальный этап</span><select name="stage_id" value={selectedStage?.id ?? ""} required disabled={routingDisabled || !route.stages.length} onChange={(event) => route.setStageId(event.target.value)}>{!route.stages.length ? <option value="">Рабочие этапы недоступны</option> : null}{route.stages.map((stage) => <option key={stage.id} value={stage.id}>{stage.name}</option>)}</select></label>
          <AssigneeField users={assignees.users} name="default_assignee_id" defaultValue={channel?.default_assignee_id ?? ""} />
        </div>
        <label className="field settings-json"><span>{editing ? "Новые реквизиты (необязательно)" : "Реквизиты (сохраняются зашифрованными)"}</span><textarea value={credentials} onChange={(event) => setCredentials(event.target.value)} rows={kind === "email" ? 12 : 6} spellCheck={false} placeholder={editing ? "Оставьте пустым, чтобы сохранить текущие реквизиты" : undefined} /></label>
        <p className="settings-form-help">{editing ? "Сохранённые секреты не показываются. Пустое поле оставит их без изменений; заполненное полностью заменит текущие реквизиты." : "Для ботов webhook_secret должен совпадать с секретом, заданным у провайдера. Секреты после сохранения больше не отображаются."}</p>
        {!routeReady ? <p className="form-error" role="status">Добавление канала недоступно, пока не загружена активная воронка с рабочим этапом.</p> : null}
        {assignees.isError ? <p className="form-error" role="alert">Не удалось загрузить список ответственных. Канал можно сохранить без назначения.</p> : null}
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} disabled={!routeReady} onCancel={onCancel} submitLabel={editing ? "Сохранить канал" : "Подключить"} />
      </form>
    </SettingsEditor>
  );
}

export function WebhookEditor({ pipelines, defaultPipelineId, routingDisabled = false, availableUsers, onCancel, onCreated }: { pipelines: Pipeline[]; defaultPipelineId: string; routingDisabled?: boolean; availableUsers?: ApiUser[]; onCancel: () => void; onCreated: (created: ApiWebhookEndpointCreated) => void | Promise<void> }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const assignees = useAssignableUsers(availableUsers);
  const defaultSlug = useMemo(() => `incoming-${Date.now().toString(36)}`, []);
  const route = usePipelineStageSelection(pipelines, defaultPipelineId);
  const selectedStage = route.stages.find((stage) => stage.id === route.stageId);
  const routeReady = !routingDisabled && Boolean(route.selectedPipeline && selectedStage);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      if (!routeReady || !route.selectedPipeline || !selectedStage) throw new Error("Дождитесь загрузки воронок и выберите начальный этап.");
      const payload = { name: String(data.get("name")).trim(), slug: String(data.get("slug")).trim().toLocaleLowerCase(), pipeline_id: route.selectedPipeline.id, stage_id: selectedStage.id, assignee_id: String(data.get("assignee_id") ?? "").trim() || null, source_id: null, is_active: true };
      const created = remoteEnabled ? await api.post<ApiWebhookEndpointCreated>("/admin/integrations/webhooks", payload) : { ...demoWebhook(payload.name, payload.slug, payload.pipeline_id, payload.stage_id, payload.assignee_id), secret: `demo_${crypto.randomUUID().replaceAll("-", "")}` };
      await onCreated(created);
    } catch (reason) {
      setError(errorMessage(reason, "Не удалось создать webhook. Проверьте уникальность slug."));
    } finally {
      setSaving(false);
    }
  }
  return (
    <SettingsEditor id="webhook-editor" title="Универсальный webhook" icon={<Webhook size={19} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid">
          <label className="field"><span>Название</span><input name="name" required maxLength={160} placeholder="Заказы с сайта" /></label>
          <label className="field"><span>Slug endpoint</span><input name="slug" required minLength={12} maxLength={100} pattern="[a-z0-9]+(?:-[a-z0-9]+)*" defaultValue={defaultSlug} /></label>
          <label className="field"><span>Воронка</span><select name="pipeline_id" value={route.selectedPipeline?.id ?? ""} required disabled={routingDisabled || !pipelines.length} onChange={(event) => route.selectPipeline(event.target.value)}>{!pipelines.length ? <option value="">Воронки недоступны</option> : null}{pipelines.map((pipeline) => <option key={pipeline.id} value={pipeline.id}>{pipeline.name}</option>)}</select></label>
          <label className="field"><span>Начальный этап</span><select name="stage_id" value={selectedStage?.id ?? ""} required disabled={routingDisabled || !route.stages.length} onChange={(event) => route.setStageId(event.target.value)}>{!route.stages.length ? <option value="">Рабочие этапы недоступны</option> : null}{route.stages.map((stage) => <option key={stage.id} value={stage.id}>{stage.name}</option>)}</select></label>
          <AssigneeField users={assignees.users} name="assignee_id" />
        </div>
        <p className="settings-form-help">Pulse создаст HMAC-SHA256 секрет и покажет его один раз. Входящие запросы должны передавать timestamp и Idempotency-Key.</p>
        {!routeReady ? <p className="form-error" role="status">Создание webhook недоступно, пока не загружена активная воронка с рабочим этапом.</p> : null}
        {assignees.isError ? <p className="form-error" role="alert">Не удалось загрузить список ответственных. Webhook можно сохранить без назначения.</p> : null}
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} disabled={!routeReady} onCancel={onCancel} submitLabel="Создать endpoint" />
      </form>
    </SettingsEditor>
  );
}

export function HtmlFormEditor({ pipelines, defaultPipelineId, routingDisabled = false, availableUsers, onCancel, onCreated }: { pipelines: Pipeline[]; defaultPipelineId: string; routingDisabled?: boolean; availableUsers?: ApiUser[]; onCancel: () => void; onCreated: (created: ApiHtmlForm) => void | Promise<void> }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const assignees = useAssignableUsers(availableUsers);
  const route = usePipelineStageSelection(pipelines, defaultPipelineId);
  const selectedStage = route.stages.find((stage) => stage.id === route.stageId);
  const routeReady = !routingDisabled && Boolean(route.selectedPipeline && selectedStage);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const origins = String(data.get("allowed_origins")).split(/[\s,]+/).map((value) => value.trim()).filter(Boolean);
    setSaving(true);
    setError("");
    try {
      if (!routeReady || !route.selectedPipeline || !selectedStage) throw new Error("Дождитесь загрузки воронок и выберите начальный этап.");
      const payload = { title: String(data.get("title")).trim(), slug: String(data.get("slug")).trim().toLocaleLowerCase(), pipeline_id: route.selectedPipeline.id, stage_id: selectedStage.id, assignee_id: String(data.get("assignee_id") ?? "").trim() || null, source_id: null, fields_schema: [{ key: "name", type: "text", label: "Имя", required: true, max_length: 200 }, { key: "email", type: "email", label: "Email", required: false, max_length: 320 }, { key: "phone", type: "phone", label: "Телефон", required: false, max_length: 80 }, { key: "message", type: "textarea", label: "Сообщение", required: false, max_length: 2_000 }], allowed_origins: origins, honeypot_field: "company_website", success_message: "Спасибо! Мы свяжемся с вами.", is_active: true };
      const created = remoteEnabled ? await api.post<ApiHtmlForm>("/admin/integrations/forms", payload) : demoForm(payload.title, payload.slug, payload.pipeline_id, payload.stage_id, origins, payload.assignee_id);
      await onCreated(created);
    } catch (reason) {
      setError(errorMessage(reason, "Не удалось создать HTML-форму. Проверьте slug и домены."));
    } finally {
      setSaving(false);
    }
  }
  return (
    <SettingsEditor id="html-form-editor" title="HTML-форма для сайта" icon={<Globe2 size={19} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid">
          <label className="field"><span>Название формы</span><input name="title" required maxLength={240} placeholder="Запрос предложения" /></label>
          <label className="field"><span>Slug</span><input name="slug" required minLength={4} maxLength={100} pattern="[a-z0-9]+(?:-[a-z0-9]+)*" placeholder="request-offer" /></label>
          <label className="field"><span>Воронка</span><select name="pipeline_id" value={route.selectedPipeline?.id ?? ""} required disabled={routingDisabled || !pipelines.length} onChange={(event) => route.selectPipeline(event.target.value)}>{!pipelines.length ? <option value="">Воронки недоступны</option> : null}{pipelines.map((pipeline) => <option key={pipeline.id} value={pipeline.id}>{pipeline.name}</option>)}</select></label>
          <label className="field"><span>Начальный этап</span><select name="stage_id" value={selectedStage?.id ?? ""} required disabled={routingDisabled || !route.stages.length} onChange={(event) => route.setStageId(event.target.value)}>{!route.stages.length ? <option value="">Рабочие этапы недоступны</option> : null}{route.stages.map((stage) => <option key={stage.id} value={stage.id}>{stage.name}</option>)}</select></label>
          <AssigneeField users={assignees.users} name="assignee_id" />
        </div>
        <label className="field"><span>Разрешённые origin, через запятую</span><input name="allowed_origins" placeholder="https://example.com, https://promo.example.com" /></label>
        <p className="settings-form-help">Будут созданы поля «Имя», email, телефон и сообщение, а также honeypot-защита. Готовая форма откроется по /forms/slug.</p>
        {!routeReady ? <p className="form-error" role="status">Создание HTML-формы недоступно, пока не загружена активная воронка с рабочим этапом.</p> : null}
        {assignees.isError ? <p className="form-error" role="alert">Не удалось загрузить список ответственных. Форму можно сохранить без назначения.</p> : null}
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} disabled={!routeReady} onCancel={onCancel} submitLabel="Создать форму" />
      </form>
    </SettingsEditor>
  );
}

function WebhookSecret({ result, onClose }: { result: ApiWebhookEndpointCreated; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  async function copySecret() { try { await navigator.clipboard.writeText(result.secret); setCopied(true); } catch { setCopied(false); } }
  return <section className="settings-secret" role="status"><span><ShieldCheck size={20} /></span><div><strong>Сохраните секрет webhook сейчас</strong><small>После закрытия Pulse CRM больше не покажет это значение.</small><code>{result.secret}</code><p>Endpoint: <code>/hooks/v1/generic/{result.slug}</code></p></div><Button compact onClick={() => void copySecret()}><Copy size={15} /> {copied ? "Скопировано" : "Копировать"}</Button><button className="icon-button" type="button" aria-label="Закрыть" onClick={onClose}><X size={17} /></button></section>;
}

function NotificationsPanel({ pipelines }: { pipelines: Pipeline[] }) {
  const { session } = useAuth();
  const [showEditor, setShowEditor] = useState(false);
  const [editingRule, setEditingRule] = useState<ApiNotificationRule | null>(null);
  const [localRules, setLocalRules] = useState(demoRules);
  const [localTemplates, setLocalTemplates] = useState<ApiNotificationTemplate[]>(() => Array.from(new Map(demoRules.map((rule) => [rule.template_id, { ...demoTemplate(`${rule.name} — шаблон`, rule.channel, defaultNotificationBodyTemplate), subject_template: defaultNotificationSubjectTemplate, id: rule.template_id }])).values()));
  const [savingRuleId, setSavingRuleId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const rulesQuery = useQuery({ queryKey: ["settings", "notification-rules"], queryFn: () => api.get<ApiNotificationRule[]>("/admin/integrations/notification-rules"), enabled: remoteEnabled });
  const templatesQuery = useQuery({ queryKey: ["settings", "notification-templates"], queryFn: () => api.get<ApiNotificationTemplate[]>("/admin/integrations/notification-templates"), enabled: remoteEnabled });
  const rules = remoteEnabled ? rulesQuery.data ?? [] : localRules;
  const templates = remoteEnabled ? templatesQuery.data ?? [] : localTemplates;
  const returnFocusRef = useRef<HTMLButtonElement | null>(null);

  function closeEditor() {
    setShowEditor(false);
    setEditingRule(null);
    setError("");
    window.setTimeout(() => returnFocusRef.current?.focus(), 0);
  }

  function toggleEditor(event: ReactMouseEvent<HTMLButtonElement>) {
    returnFocusRef.current = event.currentTarget;
    setError("");
    if (showEditor) {
      closeEditor();
      return;
    }
    setEditingRule(null);
    setShowEditor(true);
  }

  function editRule(rule: ApiNotificationRule, trigger: HTMLButtonElement) {
    returnFocusRef.current = trigger;
    setShowEditor(false);
    setError("");
    setEditingRule(rule);
  }

  async function savedRule(saved: ApiNotificationRule, savedTemplate: ApiNotificationTemplate) {
    if (remoteEnabled) await Promise.all([rulesQuery.refetch(), templatesQuery.refetch()]);
    else {
      setLocalRules((items) => items.some((item) => item.id === saved.id) ? items.map((item) => item.id === saved.id ? saved : item) : [saved, ...items]);
      setLocalTemplates((items) => items.some((item) => item.id === savedTemplate.id) ? items.map((item) => item.id === savedTemplate.id ? savedTemplate : item) : [savedTemplate, ...items]);
    }
    closeEditor();
  }
  async function refreshRuleAfterConflict(ruleId: string) {
    if (!remoteEnabled) return;
    const [rulesResult] = await Promise.all([rulesQuery.refetch(), templatesQuery.refetch()]);
    const refreshed = rulesResult.data?.find((item) => item.id === ruleId);
    if (refreshed) setEditingRule(refreshed);
    setError("Правило уже изменено другим пользователем. Загружены актуальные данные — проверьте их и повторите сохранение.");
  }
  async function toggleRule(rule: ApiNotificationRule) {
    setSavingRuleId(rule.id);
    setError("");
    try {
      if (remoteEnabled) { await api.patch<ApiNotificationRule>(`/admin/integrations/notification-rules/${rule.id}`, { expected_version: rule.version, is_enabled: !rule.is_enabled }); await rulesQuery.refetch(); }
      else setLocalRules((items) => items.map((item) => item.id === rule.id ? { ...item, is_enabled: !item.is_enabled, version: item.version + 1 } : item));
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) await rulesQuery.refetch();
      setError(errorMessage(reason, "Не удалось изменить правило."));
    } finally {
      setSavingRuleId(null);
    }
  }
  return (
    <>
      <SettingsHeading title="Правила оповещений" action="Новое правило" actionControls="notification-rule-editor" actionExpanded={showEditor} mobileFab onAction={toggleEditor} />
      <button type="button" className="mobile-fab settings-panel__mobile-add" aria-label="Добавить правило оповещения" aria-controls="notification-rule-editor" aria-expanded={showEditor} hidden={showEditor || editingRule !== null} onClick={toggleEditor}><Plus size={26} aria-hidden="true" /></button>
      {rulesQuery.isError || templatesQuery.isError ? <SettingsNotice tone="error">Не удалось загрузить правила оповещений.</SettingsNotice> : null}
      {showEditor || editingRule ? <NotificationEditor key={editingRule ? `${editingRule.id}:${editingRule.version}:${templates.find((item) => item.id === editingRule.template_id)?.version ?? 0}` : "new"} rule={editingRule ?? undefined} templates={templates} template={editingRule ? templates.find((item) => item.id === editingRule.template_id) : undefined} pipelines={pipelines} currentUserId={session?.user.id ?? "demo-user"} currentUser={session?.user ?? undefined} onCancel={closeEditor} onCreated={savedRule} onConflict={refreshRuleAfterConflict} /> : null}
      {error ? <SettingsNotice tone="error">{error}</SettingsNotice> : null}
      <section className="rules-list" aria-label="Правила оповещений">
        {rules.map((rule) => <div key={rule.id}><button type="button" className={`rule-toggle${rule.is_enabled ? " is-on" : ""}`} aria-label={`${rule.is_enabled ? "Выключить" : "Включить"} правило ${rule.name}`} aria-pressed={rule.is_enabled} disabled={savingRuleId === rule.id} onClick={() => void toggleRule(rule)}><i /></button><button type="button" aria-label={`Изменить правило ${rule.name}`} onClick={(event) => editRule(rule, event.currentTarget)} style={{ display: "flex", minWidth: 0, flexDirection: "column", background: "transparent", padding: 0, textAlign: "left" }}><strong>{rule.name}</strong><small>{rule.is_enabled ? "Включено" : "Выключено"} · {notificationChannelLabels[rule.channel]}</small></button><ChevronRight size={18} aria-hidden="true" /></div>)}
        {!rules.length && !rulesQuery.isLoading ? <SettingsEmpty icon={<ShieldCheck size={22} />} title="Правил пока нет" text="Создайте шаблон и правило из каталога событий." /> : null}
      </section>
    </>
  );
}

export function NotificationEditor({ rule, template, templates = [], pipelines, currentUserId, currentUser, availableUsers, onCancel, onCreated, onConflict }: { rule?: ApiNotificationRule; template?: ApiNotificationTemplate; templates?: ApiNotificationTemplate[]; pipelines: Pipeline[]; currentUserId: string; currentUser?: ApiUser; availableUsers?: ApiUser[]; onCancel: () => void; onCreated: (saved: ApiNotificationRule, savedTemplate: ApiNotificationTemplate) => void | Promise<void>; onConflict?: (ruleId: string) => void | Promise<void> }) {
  const editing = Boolean(rule);
  const initialRecipient = rule?.recipients[0] ?? {};
  const initialRecipientId = typeof initialRecipient.recipient_id === "string" ? initialRecipient.recipient_id : "";
  const initialAddress = typeof initialRecipient.address === "string" ? initialRecipient.address : "";
  const initialContactId = typeof initialRecipient.contact_id === "string" ? initialRecipient.contact_id : "";
  const [audience, setAudience] = useState<"employee" | "client">(rule?.audience ?? "employee");
  const [eventType, setEventType] = useState(rule?.event_type ?? "lead.created");
  const [channel, setChannel] = useState<ApiNotificationChannel>(rule?.channel ?? "in_app");
  const canNotifyDealAssignee = audience === "employee" && eventType === inboundMessageEvent
    && notificationChannelsByAudience.employee.some((value) => value === channel);
  const [employeeRecipient, setEmployeeRecipient] = useState(
    initialRecipient.kind === dealAssigneeRecipient
      ? (canNotifyDealAssignee ? dealAssigneeRecipient : "")
      : initialRecipientId || currentUserId,
  );
  const [recipientAddress, setRecipientAddress] = useState(rule?.audience === "client" ? initialAddress : "");
  const [contactId, setContactId] = useState(initialContactId);
  const [pipelineId, setPipelineId] = useState(rule?.pipeline_id ?? "");
  const [stageId, setStageId] = useState(rule?.stage_id ?? "");
  const [enabled, setEnabled] = useState(rule?.is_enabled ?? true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const assignees = useAssignableUsers(availableUsers);
  const contactsQuery = useQuery({ queryKey: ["settings", "notification-contacts"], queryFn: () => api.get<CursorPage<ApiContact>>("/contacts?limit=100"), enabled: remoteEnabled && audience === "client" });
  const clientContacts = remoteEnabled
    ? (contactsQuery.data?.items ?? []).map((contact) => ({ id: contact.id, name: `${contact.first_name} ${contact.last_name}`.trim(), email: contact.primary_email ?? "" }))
    : demoContacts.map((contact) => ({ id: contact.id, name: contact.name, email: contact.email === "—" ? "" : contact.email }));
  const employeeRecipients = useMemo(() => assignees.users.some((user) => user.id === currentUserId)
    ? assignees.users
    : [{ id: currentUserId, email: currentUser?.email ?? "", full_name: currentUser?.full_name ?? "Сотрудник", role: currentUser?.role ?? "admin" as const, version: currentUser?.version ?? 1 }, ...assignees.users], [assignees.users, currentUser, currentUserId]);
  const selectedPipeline = pipelines.find((pipeline) => pipeline.id === pipelineId);
  const clientRequiresReapproval = audience === "client" && (!rule || rule.audience !== "client" || rule.channel !== channel || initialContactId !== contactId || initialAddress !== recipientAddress.trim());

  // Never silently widen an existing notification to all pipelines while routing data loads.
  const missingPipeline = Boolean(pipelineId && !selectedPipeline);
  const missingStage = Boolean(stageId && !selectedPipeline?.stages.some((stage) => stage.id === stageId));

  function changeEventType(value: string) {
    setEventType(value);
    if (value !== inboundMessageEvent && employeeRecipient === dealAssigneeRecipient) setEmployeeRecipient("");
  }

  function changeAudience(value: "employee" | "client") {
    if (value === "client" && employeeRecipient === dealAssigneeRecipient) setEmployeeRecipient("");
    setAudience(value);
    setEnabled(value === "employee");
    setChannel(notificationChannelsByAudience[value][0]);
  }

  function changeChannel(value: ApiNotificationChannel) {
    setChannel(value);
    if (value === "email") {
      const contact = clientContacts.find((item) => item.id === contactId);
      if (contact?.email) setRecipientAddress(contact.email);
    }
  }

  function changeContact(value: string) {
    setContactId(value);
    const contact = clientContacts.find((item) => item.id === value);
    if (channel === "email" && contact?.email) setRecipientAddress(contact.email);
  }

  function changePipelineFilter(value: string) {
    setPipelineId(value);
    setStageId("");
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const name = String(data.get("name")).trim();
    setSaving(true);
    setError("");
    try {
      if (missingPipeline || missingStage) throw new Error("Проверьте выбранную воронку и этап перед сохранением.");
      let recipient: Record<string, string>;
      if (audience === "employee") {
        if (!employeeRecipient || (employeeRecipient === dealAssigneeRecipient && !canNotifyDealAssignee)) {
          throw new Error("Выберите сотрудника для оповещения.");
        }
        recipient = employeeRecipient === dealAssigneeRecipient
          ? { kind: dealAssigneeRecipient }
          : { address: employeeRecipient, recipient_id: employeeRecipient };
      } else {
        const address = recipientAddress.trim();
        if (!contactId || !address) throw new Error("Выберите клиента и адрес получателя.");
        if (clientRequiresReapproval) {
          if (data.get("consent_confirmed") !== "on") throw new Error("Подтвердите основание согласия клиента.");
          const evidenceText = String(data.get("consent_evidence") ?? "").trim();
          if (!evidenceText) throw new Error("Опишите, где и когда клиент дал согласие.");
          const normalizedAddress = remoteEnabled
            ? (await api.post<ApiContactConsent>(`/contacts/${contactId}/consents`, { channel, address, purpose: "notifications", source: "manual", evidence: { confirmation: evidenceText, captured_by: currentUserId } })).normalized_address
            : channel === "email" ? address.toLocaleLowerCase() : address;
          recipient = { address, contact_id: contactId, normalized_address: normalizedAddress };
        } else {
          recipient = { ...initialRecipient, address, contact_id: contactId } as Record<string, string>;
        }
      }
      const body = String(data.get("body")).trim();
      if (rule && !template) throw new Error("Шаблон правила ещё не загружен. Обновите страницу и повторите.");
      const templateName = notificationTemplateName(name, channel, templates, template);
      const subjectTemplate = channel === "email" ? "Событие в Pulse CRM" : defaultNotificationSubjectTemplate;
      let savedTemplate: ApiNotificationTemplate;
      if (remoteEnabled) {
        if (rule && template && template.channel === channel) {
          const templateChanged = template.name !== templateName || template.body_template !== body || template.subject_template !== subjectTemplate;
          savedTemplate = templateChanged
            ? await api.patch<ApiNotificationTemplate>(`/admin/integrations/notification-templates/${template.id}`, { expected_version: template.version, name: templateName, body_template: body, subject_template: subjectTemplate })
            : template;
        } else {
          savedTemplate = await api.post<ApiNotificationTemplate>("/admin/integrations/notification-templates", { name: templateName, channel, subject_template: subjectTemplate, body_template: body, is_active: true });
        }
      } else if (rule && template && template.channel === channel) {
        savedTemplate = { ...template, name: templateName, body_template: body, subject_template: subjectTemplate, version: template.version + 1, updated_at: new Date().toISOString() };
      } else {
        savedTemplate = { ...demoTemplate(templateName, channel, body), subject_template: subjectTemplate };
      }
      const nextEnabled = audience === "client" ? (rule?.audience === "client" && !clientRequiresReapproval ? rule.is_enabled : false) : enabled;
      const payload = { template_id: savedTemplate.id, name, event_type: eventType, audience, channel, pipeline_id: pipelineId || null, stage_id: pipelineId && stageId ? stageId : null, source_id: rule?.source_id ?? null, filters: rule?.filters ?? {}, recipients: [recipient], delay_seconds: Math.max(0, Number(data.get("delay_minutes")) || 0) * 60, require_client_consent: true, is_enabled: nextEnabled };
      const saved = remoteEnabled
        ? rule
          ? await api.patch<ApiNotificationRule>(`/admin/integrations/notification-rules/${rule.id}`, { expected_version: rule.version, ...payload })
          : await api.post<ApiNotificationRule>("/admin/integrations/notification-rules", payload)
        : rule
          ? { ...rule, ...payload, version: rule.version + 1, updated_at: new Date().toISOString() }
          : { ...demoRule(payload.name, payload.event_type, channel, payload.is_enabled, audience), id: crypto.randomUUID(), template_id: savedTemplate.id, pipeline_id: payload.pipeline_id, stage_id: payload.stage_id, recipients: payload.recipients, delay_seconds: payload.delay_seconds };
      await onCreated(saved, savedTemplate);
    } catch (reason) {
      if (rule && reason instanceof ApiError && reason.status === 409) await onConflict?.(rule.id);
      setError(errorMessage(reason, editing ? "Не удалось изменить правило." : "Не удалось создать шаблон и правило."));
    } finally {
      setSaving(false);
    }
  }
  return (
    <SettingsEditor id="notification-rule-editor" title={editing ? `Изменение правила · ${rule?.name}` : "Новое правило и шаблон"} icon={<ShieldCheck size={19} />} onCancel={onCancel}>
      <form onSubmit={(event) => void submit(event)}>
        <div className="settings-form-grid">
          <label className="field"><span>Название правила</span><input name="name" required maxLength={160} placeholder="Новый лид — владельцу" defaultValue={rule?.name ?? ""} /></label>
          <label className="field"><span>Событие</span><select name="event_type" value={eventType} onChange={(event) => changeEventType(event.target.value)}>{notificationEvents.map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
          <label className="field"><span>Получатель</span><select name="audience" value={audience} onChange={(event) => changeAudience(event.target.value as "employee" | "client")}><option value="employee">Сотрудник</option><option value="client">Клиент с согласием</option></select></label>
          <label className="field">
            <span>Канал</span>
            <select name="channel" value={channel} onChange={(event) => changeChannel(event.target.value as ApiNotificationChannel)}>
              {notificationChannelsByAudience[audience].map((value) => <option key={value} value={value}>{notificationChannelLabels[value]}</option>)}
            </select>
          </label>
          {audience === "client" ? <label className="field"><span>Клиент</span><select aria-label="Клиент" name="contact_id" value={contactId} onChange={(event) => changeContact(event.target.value)} required><option value="">Выберите контакт</option>{clientContacts.map((contact) => <option key={contact.id} value={contact.id}>{contact.name}</option>)}</select></label> : null}
          {audience === "employee" ? (
            <label className="field">
              <span>Сотрудник</span>
              <select name="employee_recipient_id" value={employeeRecipient} onChange={(event) => setEmployeeRecipient(event.target.value)} required>
                {!employeeRecipient && <option value="" disabled>Выберите сотрудника</option>}
                {canNotifyDealAssignee && employeeRecipient && employeeRecipient !== dealAssigneeRecipient && !employeeRecipients.some((user) => user.id === employeeRecipient) && (
                  <option value={employeeRecipient} disabled>Сотрудник недоступен</option>
                )}
                {canNotifyDealAssignee && <option value={dealAssigneeRecipient}>Ответственный по сделке</option>}
                {employeeRecipients.map((user) => <option key={user.id} value={user.id}>{user.full_name || user.email}</option>)}
              </select>
            </label>
          ) : <label className="field"><span>{channel === "email" ? "Email" : "ID чата получателя"}</span><input name="recipient" value={recipientAddress} onChange={(event) => setRecipientAddress(event.target.value)} required placeholder={channel === "email" ? "client@example.com" : "ID чата получателя"} /></label>}
          <label className="field"><span>Задержка, минут</span><input name="delay_minutes" type="number" min="0" max="525600" defaultValue={Math.floor((rule?.delay_seconds ?? 0) / 60)} /></label>
          <label className="field"><span>Воронка</span><select name="pipeline_id" value={pipelineId} onChange={(event) => changePipelineFilter(event.target.value)}>
            <option value="">Все воронки</option>
            {missingPipeline && <option value={pipelineId} disabled>Воронка недоступна</option>}
            {pipelines.map((pipeline) => <option key={pipeline.id} value={pipeline.id}>{pipeline.name}</option>)}
          </select></label>
          <label className="field"><span>Этап</span><select name="stage_id" value={stageId} disabled={!selectedPipeline} onChange={(event) => setStageId(event.target.value)}>
            <option value="">Все этапы</option>
            {missingStage && <option value={stageId} disabled>Этап недоступен</option>}
            {selectedPipeline?.stages.map((stage) => <option key={stage.id} value={stage.id}>{stage.name}</option>)}
          </select></label>
        </div>
        {canNotifyDealAssignee && employeeRecipient === dealAssigneeRecipient && (
          <p className="settings-form-help">CRM выберет ответственного по сделке, к которой привязано сообщение. Если ответственного нет, уведомление не отправится.</p>
        )}
        {eventType === "deal.stage_changed" && <p className="settings-form-help">Выберите этап, на который переходит сделка, или оставьте все этапы.</p>}
        {clientRequiresReapproval ? <><label className="field"><span>Основание согласия</span><textarea name="consent_evidence" required rows={2} placeholder="Например: checkbox формы заказа, 28.08.2026" /></label><div className="settings-checks"><label><input name="consent_confirmed" type="checkbox" required /> Подтверждаю, что согласие клиента получено и зафиксировано</label></div></> : null}
        <label className="field"><span>Текст шаблона</span><textarea name="body" required rows={3} defaultValue={template?.body_template ?? defaultNotificationBodyTemplate} /></label>
        <p className="settings-form-help">
          Вместо <code>{defaultNotificationBodyTemplate}</code> CRM подставит краткое описание события.
          {(channel === "push" || channel === "in_app") && " В PWA виден текст шаблона. Приложение Android показывает общее уведомление."}
        </p>
        <div className="settings-checks"><label><input name="is_enabled" type="checkbox" checked={enabled} disabled={audience === "client"} onChange={(event) => setEnabled(event.target.checked)} /> Включить сразу</label></div>
        <p className="settings-form-help" aria-live="polite">
          {audience === "employee" ? <>
            {channel === "in_app_only" && "Уведомление появится только в колокольчике CRM."}
            {channel === "in_app" && "Уведомление появится в колокольчике CRM и придёт на устройства с включёнными push-уведомлениями."}
            {channel === "push" && "Push придёт только на устройства, где сотрудник включил уведомления в PWA или приложении Android."}
            {" "}Сотруднику нужен доступ к карточке.
          </> : clientRequiresReapproval ? "После изменения канала или получателя правило сохранится выключенным. Проверьте адрес и согласие, затем включите его в списке." : "Имя, текст и фильтры можно менять без отключения уже проверенного клиентского правила."}
        </p>
        {contactsQuery.isError ? <p className="form-error" role="alert">Не удалось загрузить контакты для согласия.</p> : null}
        {assignees.isError ? <p className="form-error" role="alert">Не удалось загрузить полный список сотрудников.</p> : null}
        {error ? <p className="form-error" role="alert">{error}</p> : null}
        <EditorActions saving={saving} onCancel={onCancel} submitLabel={editing ? "Сохранить правило" : "Создать правило"} />
      </form>
    </SettingsEditor>
  );
}

function ImportPanel() {
  const [localImports, setLocalImports] = useState<ApiImportJob[]>([]);
  const [localConnection, setLocalConnection] = useState<ApiAmoConnection | null>(null);
  const [showConnect, setShowConnect] = useState(false);
  const [showStart, setShowStart] = useState(false);
  const [saving, setSaving] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [authorizationUrl, setAuthorizationUrl] = useState("");
  const oauthWindow = useRef<Window | null>(null);
  const connectionQuery = useQuery<ApiAmoConnection | null>({
    queryKey: ["settings", "amocrm-connection"],
    queryFn: async () => {
      try {
        return await api.get<ApiAmoConnection>("/admin/integrations/amocrm/connection");
      } catch (reason) {
        if (reason instanceof ApiError && reason.status === 404) return null;
        throw reason;
      }
    },
    enabled: remoteEnabled,
    retry: false,
  });
  const importsQuery = useQuery({ queryKey: ["settings", "amo-imports"], queryFn: () => api.get<ApiImportJob[]>("/admin/integrations/imports"), enabled: remoteEnabled, refetchInterval: remoteEnabled ? 15_000 : false });
  const failedJobsQuery = useQuery({ queryKey: ["settings", "failed-jobs"], queryFn: () => api.get<ApiBackgroundJob[]>("/admin/jobs?status=failed"), enabled: remoteEnabled, refetchInterval: remoteEnabled ? 15_000 : false });
  const connection = remoteEnabled ? connectionQuery.data ?? null : localConnection;
  const connected = connection?.status === "connected";
  const imports = remoteEnabled ? importsQuery.data ?? [] : localImports;
  const failedJobs = failedJobsQuery.data ?? [];

  useEffect(() => {
    function receiveOAuthResult(event: MessageEvent<unknown>) {
      if (event.origin !== window.location.origin) return;
      if (oauthWindow.current !== null && event.source !== oauthWindow.current) return;
      const data = event.data;
      if (!data || typeof data !== "object" || !("type" in data) || !("status" in data)) return;
      const result = data as { type?: unknown; status?: unknown };
      if (result.type !== "pulse:amocrm-oauth") return;
      if (result.status === "ok") {
        setError("");
        setAuthorizationUrl("");
        setShowConnect(false);
        void connectionQuery.refetch();
      } else {
        setError("amoCRM не завершила подключение. Проверьте Integration ID, секрет и Redirect URI.");
      }
      oauthWindow.current = null;
    }
    window.addEventListener("message", receiveOAuthResult);
    return () => window.removeEventListener("message", receiveOAuthResult);
  }, [connectionQuery]);

  async function connectAmo(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving("connect");
    setError("");
    setAuthorizationUrl("");
    const popup = remoteEnabled
      ? window.open("", "pulse-amocrm-oauth", "popup,width=720,height=800")
      : null;
    oauthWindow.current = popup;
    try {
      const accountDomain = String(data.get("account_domain")).trim();
      if (!remoteEnabled) {
        const now = new Date().toISOString();
        setLocalConnection({ id: crypto.randomUUID(), status: "connected", account_domain: accountDomain, account_id: "demo", client_id: String(data.get("client_id")), redirect_uri: String(data.get("redirect_uri")), token_expires_at: new Date(Date.now() + 86_400_000).toISOString(), connected_at: now, disconnected_at: null, version: 1, created_at: now, updated_at: now });
        setShowConnect(false);
        return;
      }
      const result = await api.post<ApiAmoOAuthStart>("/admin/integrations/amocrm/oauth/start", {
        client_id: String(data.get("client_id")).trim(),
        client_secret: String(data.get("client_secret")),
        redirect_uri: String(data.get("redirect_uri")),
        allowed_referers: [accountDomain],
      });
      if (popup) popup.location.assign(result.authorization_url);
      else setAuthorizationUrl(result.authorization_url);
    } catch (reason) {
      popup?.close();
      oauthWindow.current = null;
      setError(errorMessage(reason, "Не удалось начать OAuth-подключение amoCRM."));
    } finally {
      setSaving(null);
    }
  }

  async function disconnectAmo() {
    if (!connection) return;
    setSaving("disconnect");
    setError("");
    try {
      if (remoteEnabled) {
        await api.post<void>("/admin/integrations/amocrm/disconnect", { expected_version: connection.version });
        await connectionQuery.refetch();
      } else {
        setLocalConnection(null);
      }
      setShowStart(false);
    } catch (reason) {
      setError(errorMessage(reason, "Не удалось отключить amoCRM."));
    } finally {
      setSaving(null);
    }
  }

  async function startImport(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving("start");
    setError("");
    try {
      const userMapping = parseAmoUserMapping(String(data.get("user_mapping") ?? "{}"));
      const payload = { entity_type: String(data.get("entity_type")), dry_run: data.get("dry_run") === "on", user_mapping: userMapping };
      const created = remoteEnabled ? await api.post<ApiImportJob>("/admin/integrations/imports/start", payload) : demoImport(payload.entity_type, payload.dry_run, payload.user_mapping);
      if (remoteEnabled) await importsQuery.refetch(); else setLocalImports((items) => [created, ...items]);
      setShowStart(false);
    } catch (reason) {
      setError(errorMessage(reason, "Не удалось запустить импорт. Проверьте подключение amoCRM."));
    } finally {
      setSaving(null);
    }
  }
  async function importAction(job: ApiImportJob, action: "pause" | "resume") {
    setSaving(job.id);
    setError("");
    try {
      if (remoteEnabled) { await api.post<ApiImportJob>(`/admin/integrations/imports/${job.id}/${action}`, { expected_version: job.version }); await importsQuery.refetch(); }
      else setLocalImports((items) => items.map((item) => item.id === job.id ? { ...item, status: action === "pause" ? "paused" : "running", version: item.version + 1, updated_at: new Date().toISOString() } : item));
    } catch (reason) {
      setError(errorMessage(reason, `Не удалось ${action === "pause" ? "приостановить" : "возобновить"} импорт.`));
    } finally {
      setSaving(null);
    }
  }
  async function retryJob(job: ApiBackgroundJob) {
    setSaving(job.id);
    setError("");
    try { await api.post<ApiBackgroundJob>(`/admin/jobs/${job.id}/retry`, {}); await Promise.all([failedJobsQuery.refetch(), importsQuery.refetch()]); }
    catch (reason) { setError(errorMessage(reason, "Не удалось повторить фоновое задание.")); }
    finally { setSaving(null); }
  }
  async function downloadImportReport(job: ApiImportJob) {
    const reportWindow = window.open("", "_blank");
    if (reportWindow) reportWindow.opener = null;
    setSaving(`report:${job.id}`);
    setError("");
    try {
      const report = await api.get<ApiImportReport>(`/admin/integrations/imports/${job.id}/report`);
      if (reportWindow) reportWindow.location.assign(report.url);
      else {
        const link = document.createElement("a");
        link.href = report.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.click();
      }
    } catch (reason) {
      reportWindow?.close();
      setError(errorMessage(reason, "Не удалось получить ссылку на отчёт импорта."));
    } finally {
      setSaving(null);
    }
  }
  return (
    <>
      <SettingsHeading title="Импорт" />
      <SubscriptionImportPanel onImported={() => importsQuery.refetch()} />
      <section className="settings-subsection"><header><div><h3>Импорт из amoCRM</h3><p>Разовый перенос существующей базы и истории.</p></div></header></section>
      <section className="import-panel"><span className="import-panel__icon"><Upload size={28} /></span><div><h3>Разовый безопасный перенос</h3><p>Сначала Pulse CRM проверит доступные сущности и покажет dry-run без записи данных.</p></div><ol><li><Check size={16} /> Воронки, контакты, компании и сделки</li><li><Check size={16} /> Открытые задачи, поля и заметки</li><li><Check size={16} /> Повторный запуск без дублей</li></ol><Button variant="primary" disabled={connectionQuery.isLoading} onClick={() => { if (connected) setShowStart((value) => !value); else setShowConnect((value) => !value); }}><CirclePlay size={16} /> {connected ? "Запустить импорт" : "Подключить amoCRM"}</Button></section>
      {connection ? <section className="amocrm-connection" aria-label="Подключение amoCRM"><span className="operation-icon"><Globe2 size={18} /></span><div><strong>{connection.account_domain}</strong><small>{connected ? `Подключено${connection.token_expires_at ? ` · токен до ${formatDate(connection.token_expires_at)}` : ""}` : "Подключение отключено"}</small></div><StatusPill status={connection.status} /><div className="operation-actions">{connected ? <Button compact onClick={() => void disconnectAmo()} disabled={saving === "disconnect"}>Отключить</Button> : <Button compact onClick={() => setShowConnect(true)}>Подключить снова</Button>}</div></section> : null}
      {connectionQuery.isError ? <SettingsNotice tone="error">Не удалось проверить подключение amoCRM.</SettingsNotice> : null}
      {showConnect ? <SettingsEditor title="OAuth-подключение amoCRM" icon={<Globe2 size={19} />} onCancel={() => setShowConnect(false)}><form onSubmit={(event) => void connectAmo(event)}><div className="settings-form-grid"><label className="field"><span>Integration ID</span><input name="client_id" required autoComplete="off" placeholder="ID внешней интеграции" /></label><label className="field"><span>Secret Key</span><input name="client_secret" type="password" required autoComplete="new-password" placeholder="Секрет интеграции" /></label><label className="field"><span>Домен аккаунта amoCRM</span><input name="account_domain" required inputMode="url" placeholder="example.amocrm.ru" /></label><label className="field"><span>Redirect URI</span><input name="redirect_uri" value={`${window.location.origin}/api/v1/admin/integrations/amocrm/oauth/callback`} readOnly /></label></div><p className="settings-form-help">Добавьте этот Redirect URI в настройках внешней интеграции amoCRM. OAuth работает только на HTTPS-домене Pulse CRM; токены сохраняются в PostgreSQL в зашифрованном виде.</p>{authorizationUrl ? <p className="oauth-fallback">Браузер заблокировал popup. <a href={authorizationUrl} target="pulse-amocrm-oauth" rel="noreferrer">Открыть страницу amoCRM</a></p> : null}{error ? <p className="form-error" role="alert">{error}</p> : null}<EditorActions saving={saving === "connect"} onCancel={() => setShowConnect(false)} submitLabel="Открыть amoCRM" /></form></SettingsEditor> : null}
      {showStart ? <SettingsEditor title="Запуск импорта" icon={<Database size={19} />} onCancel={() => setShowStart(false)}>
        <form onSubmit={(event) => void startImport(event)}>
          <div className="settings-form-grid"><label className="field"><span>Сущности</span><select name="entity_type" defaultValue="all">{importEntities.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label></div>
          <label className="field settings-json"><span>Сопоставление пользователей (JSON)</span><textarea name="user_mapping" rows={6} defaultValue="{}" spellCheck={false} aria-describedby="amo-user-mapping-help" /></label>
          <p className="settings-form-help" id="amo-user-mapping-help">Необязательно. Сопоставьте ID пользователя amoCRM с UUID пользователя Pulse CRM по образцу {`{"1":"00000000-0000-4000-8000-00000000000a"}`}.</p>
          <div className="settings-checks"><label><input name="dry_run" type="checkbox" defaultChecked /> Dry-run без записи бизнес-данных</label></div>
          <p className="settings-form-help">Режим «все сущности» переносит данные в безопасной последовательности небольшими страницами. Задание продолжится после перезапуска webapp и может быть приостановлено.</p>
          {error ? <p className="form-error" role="alert">{error}</p> : null}
          <EditorActions saving={saving === "start"} onCancel={() => setShowStart(false)} submitLabel="Запустить" />
        </form>
      </SettingsEditor> : null}
      {error && !showStart && !showConnect ? <SettingsNotice tone="error">{error}</SettingsNotice> : null}
      <section className="settings-subsection"><header><div><h3>Запуски импорта</h3><p>Статус, прогресс и управление возобновлением.</p></div><Button compact onClick={() => void importsQuery.refetch()} disabled={!remoteEnabled || importsQuery.isFetching}><RefreshCcw size={15} /> Обновить</Button></header><div className="operation-list">{imports.map((job) => <article key={job.id}><span className="operation-icon"><Database size={18} /></span><div><strong>{job.provider === "subscription_xlsx" ? "Продления из XLSX" : importEntityLabel(job.entity_type)} {job.dry_run ? "· проверка" : "· импорт"}</strong><small>{countSummary(job.counts)}{Object.keys(job.user_mapping).length ? ` · ${Object.keys(job.user_mapping).length} сопоставлено` : ""} · обновлено {formatDate(job.updated_at)}</small>{job.last_error ? <em>{job.last_error}</em> : null}</div><StatusPill status={job.status} /><div className="operation-actions">{job.provider === "amocrm" && (job.status === "running" || job.status === "pending") ? <Button compact onClick={() => void importAction(job, "pause")} disabled={saving === job.id}><Pause size={14} /> Пауза</Button> : null}{job.provider === "amocrm" && (job.status === "paused" || job.status === "failed") ? <Button compact onClick={() => void importAction(job, "resume")} disabled={saving === job.id}><Play size={14} /> Продолжить</Button> : null}{job.status === "succeeded" && job.report_object_key ? <Button compact onClick={() => void downloadImportReport(job)} disabled={saving === `report:${job.id}`}><Upload size={14} /> Скачать отчёт</Button> : null}</div></article>)}{!imports.length && !importsQuery.isLoading ? <SettingsEmpty icon={<Database size={22} />} title="Импорт ещё не запускался" text="Проверьте таблицу продлений или начните с dry-run amoCRM." /> : null}</div></section>
      <section className="settings-subsection"><header><div><h3>Ошибки фоновых заданий</h3><p>После исправления причины задание можно безопасно повторить.</p></div></header><div className="operation-list operation-list--failed">{failedJobs.map((job) => <article key={job.id}><span className="operation-icon operation-icon--danger"><AlertTriangle size={18} /></span><div><strong>{job.job_type}</strong><small>{job.attempts} из {job.max_attempts} попыток · {formatDate(job.updated_at)}</small><em>{job.last_error ?? "Причина не записана"}</em></div><StatusPill status="failed" /><div className="operation-actions"><Button compact onClick={() => void retryJob(job)} disabled={saving === job.id}><RotateCcw size={14} /> Повторить</Button></div></article>)}{!failedJobs.length && !failedJobsQuery.isLoading ? <SettingsEmpty icon={<Check size={22} />} title="Ошибок нет" text="Все фоновые задания выполняются штатно." /> : null}</div></section>
    </>
  );
}

function SubscriptionImportPanel({ onImported }: { onImported: () => unknown }) {
  const { pipelines, dealAssignees } = useCrm();
  const fileInputId = useId();
  const [file, setFile] = useState<File | null>(null);
  const [pipelineId, setPipelineId] = useState("");
  const [assigneeId, setAssigneeId] = useState("");
  const [callDueAt, setCallDueAt] = useState("");
  const [result, setResult] = useState<ApiSubscriptionImportResult | null>(null);
  const [saving, setSaving] = useState<"preview" | "import" | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!pipelineId && pipelines.length) setPipelineId(pipelines[0].id);
  }, [pipelineId, pipelines]);
  useEffect(() => {
    if (!assigneeId && dealAssignees.length) setAssigneeId(dealAssignees[0].id);
  }, [assigneeId, dealAssignees]);

  async function upload(dryRun: boolean) {
    if (!file || !pipelineId || !assigneeId) {
      setError("Выберите XLSX-файл, воронку и ответственного.");
      return;
    }
    if (!remoteEnabled) {
      setError("Импорт таблиц доступен после подключения CRM к серверу.");
      return;
    }
    setSaving(dryRun ? "preview" : "import");
    setError("");
    try {
      const form = new FormData();
      form.set("file", file);
      form.set("pipeline_id", pipelineId);
      form.set("assignee_id", assigneeId);
      form.set("dry_run", String(dryRun));
      if (callDueAt) form.set("call_due_at", new Date(callDueAt).toISOString());
      const imported = await api.upload<ApiSubscriptionImportResult>("/admin/integrations/subscription-imports", form);
      setResult(imported);
      await onImported();
      window.dispatchEvent(new CustomEvent("pulse:refresh"));
      window.dispatchEvent(new CustomEvent("pulse:tasks-refresh"));
    } catch (reason) {
      setError(errorMessage(reason, dryRun ? "Не удалось проверить таблицу." : "Не удалось импортировать продления."));
    } finally {
      setSaving(null);
    }
  }

  const hasBlockingErrors = Boolean(result?.groups.some((group) => group.action === "error"));
  return <section className="subscription-import" aria-labelledby="subscription-import-title">
    <header>
      <span className="import-panel__icon"><FileText size={25} /></span>
      <div><h3 id="subscription-import-title">Продления из таблицы</h3><p>Формат Frontol EndLic. Лицензии одной организации с одинаковой датой окончания объединяются в сделку.</p></div>
    </header>
    <div className="settings-form-grid">
      <label className="field subscription-import__file" htmlFor={fileInputId}>
        <span>Файл XLSX</span>
        <span className="subscription-import__file-control">
          <span className="subscription-import__file-trigger"><Upload size={16} /> Выбрать XLSX</span>
          <span className={file ? "subscription-import__file-name subscription-import__file-name--selected" : "subscription-import__file-name"} title={file?.name}>{file?.name ?? "Файл не выбран"}</span>
        </span>
        <input id={fileInputId} className="sr-only" type="file" aria-label="Файл XLSX" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" onChange={(event) => { setFile(event.target.files?.[0] ?? null); setResult(null); }} />
      </label>
      <label className="field"><span>Воронка</span><select value={pipelineId} onChange={(event) => { setPipelineId(event.target.value); setResult(null); }} required><option value="">Выберите воронку</option>{pipelines.map((pipeline) => <option key={pipeline.id} value={pipeline.id}>{pipeline.name}</option>)}</select></label>
      <label className="field"><span>Ответственный</span><select value={assigneeId} onChange={(event) => { setAssigneeId(event.target.value); setResult(null); }} required><option value="">Выберите сотрудника</option>{dealAssignees.filter((user) => user.id !== "unassigned").map((user) => <option key={user.id} value={user.id}>{user.name}</option>)}</select></label>
      <label className="field"><span>Срок созвона</span><input type="datetime-local" value={callDueAt} onChange={(event) => { setCallDueAt(event.target.value); setResult(null); }} /><small>Если не указан: в рабочий день 17:00 или следующий рабочий день 10:00.</small></label>
    </div>
    <div className="dialog-actions subscription-import__actions">
      <Button type="button" disabled={saving !== null || !file} onClick={() => void upload(true)}><Check size={15} /> {saving === "preview" ? "Проверяем…" : "Проверить файл"}</Button>
      <Button type="button" variant="primary" disabled={saving !== null || !result?.job.dry_run || hasBlockingErrors} onClick={() => void upload(false)}><Upload size={15} /> {saving === "import" ? "Импортируем…" : "Импортировать"}</Button>
    </div>
    {error ? <p className="form-error" role="alert">{error}</p> : null}
    {result ? <SubscriptionImportPreview result={result} /> : null}
  </section>;
}

function SubscriptionImportPreview({ result }: { result: ApiSubscriptionImportResult }) {
  const actionLabels: Record<string, string> = { create: "Будет создана", update: "Будет обновлена", skip: "Уже обработана", error: "Ошибка" };
  return <div className="subscription-import__preview" role="status">
    <header><strong>{result.job.dry_run ? "Результат проверки" : "Импорт завершён"}</strong><small>{result.counts.licenses ?? 0} лицензий · {result.counts.groups ?? 0} сделок · {result.counts.duplicate_rows ?? 0} дублей пропущено</small></header>
    {result.warnings.length ? <ul className="subscription-import__warnings">{result.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul> : null}
    <div className="subscription-import__groups">{result.groups.map((group) => <article className={group.action === "error" ? "subscription-import__group subscription-import__group--error" : "subscription-import__group"} key={`${group.inn}:${group.expires_at}`}>
      <div><strong>{group.organization_name}</strong><small>ИНН {group.inn} · до {new Date(`${group.expires_at}T00:00:00`).toLocaleDateString("ru-RU")}</small></div>
      <span>{group.license_count} {group.license_count === 1 ? "лицензия" : "лицензии"}</span>
      <em>{group.error ?? actionLabels[group.action] ?? group.action}</em>
    </article>)}</div>
  </div>;
}

function InviteUsersPanel() {
  const { session, refreshSession } = useAuth();
  const [invite, setInvite] = useState<InvitationCreated | null>(null);
  const [editingUser, setEditingUser] = useState<ApiUser | null>(null);
  const [localMembers, setLocalMembers] = useState<ApiUser[]>(() => session ? [session.user] : []);
  const [editError, setEditError] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const usersQuery = useQuery({ queryKey: ["users"], queryFn: () => api.get<ApiUser[]>("/users"), enabled: remoteEnabled });
  const members = remoteEnabled ? usersQuery.data ?? [] : localMembers;
  function canEdit(member: ApiUser): boolean {
    if (session?.user.role === "owner") return true;
    return session?.user.role === "admin" && member.role !== "owner" && member.role !== "admin";
  }
  async function savedUser(saved: ApiUser) {
    if (remoteEnabled) {
      await usersQuery.refetch();
      if (saved.id === session?.user.id) await refreshSession();
    } else {
      setLocalMembers((items) => items.map((item) => item.id === saved.id ? saved : item));
    }
    setEditError("");
    setEditingUser(null);
  }
  async function refreshUserAfterConflict(userId: string) {
    if (!remoteEnabled) return;
    const result = await usersQuery.refetch();
    const refreshed = result.data?.find((item) => item.id === userId);
    if (refreshed) setEditingUser(refreshed);
    setEditError("Пользователь уже изменён другим администратором. Загружены актуальные данные — проверьте их и повторите сохранение.");
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      if (!remoteEnabled) { setInvite({ id: crypto.randomUUID(), email: String(data.get("email")), role: String(data.get("role")) as InvitationCreated["role"], expires_at: new Date(Date.now() + 72 * 3_600_000).toISOString(), token: "demo-invitation-token" }); return; }
      setInvite(await api.post<InvitationCreated>("/invitations", { email: String(data.get("email")), role: String(data.get("role")) }));
    } catch { setError("Не удалось создать приглашение"); }
    finally { setSaving(false); }
  }
  return <><SettingsHeading title="Пользователи и роли" />{editError ? <SettingsNotice tone="error">{editError}</SettingsNotice> : null}{editingUser && session ? <UserEditor key={`${editingUser.id}:${editingUser.version}`} user={editingUser} actor={session.user} onCancel={() => { setEditingUser(null); setEditError(""); }} onSaved={savedUser} onConflict={refreshUserAfterConflict} /> : null}<section className="members-panel"><div className="members-list">{members.map((member) => <div key={member.id} role={canEdit(member) ? "button" : undefined} tabIndex={canEdit(member) ? 0 : undefined} aria-label={canEdit(member) ? `Изменить пользователя ${member.full_name}` : undefined} onClick={() => { if (canEdit(member)) { setEditError(""); setEditingUser(member); } }} onKeyDown={(event) => { if (canEdit(member) && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); setEditError(""); setEditingUser(member); } }}><span className="company-avatar">{member.full_name.slice(0, 1)}</span><span><strong>{member.full_name}</strong><small>{member.email}</small></span><em>{userRoleLabel(member.role)}</em></div>)}</div><form className="invite-form" onSubmit={(event) => void submit(event)}><header><UserPlus size={19} /><div><strong>Пригласить сотрудника</strong><small>Ссылка действует 72 часа</small></div></header><label className="field"><span>Email</span><input name="email" type="email" required placeholder="employee@example.com" /></label><label className="field"><span>Роль</span><select name="role" defaultValue="employee"><option value="employee">Сотрудник</option><option value="manager">Менеджер</option>{session?.user.role === "owner" ? <option value="admin">Администратор</option> : null}</select></label>{error ? <p className="form-error" role="alert">{error}</p> : null}<Button type="submit" variant="primary" disabled={saving}>{saving ? "Создаём…" : "Создать приглашение"}</Button>{invite ? <div className="invite-result" role="status"><strong>Приглашение готово</strong><code>{`${window.location.origin}/accept-invitation?token=${invite.token}`}</code></div> : null}</form></section></>;
}

export function UserEditor({ user, actor, onCancel, onSaved, onConflict }: { user: ApiUser; actor: ApiUser; onCancel: () => void; onSaved: (saved: ApiUser) => void | Promise<void>; onConflict?: (userId: string) => void | Promise<void> }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const roleLocked = user.id === actor.id || (actor.role === "admin" && (user.role === "owner" || user.role === "admin"));
  const roles: Array<NonNullable<ApiUser["role"]>> = actor.role === "owner" ? ["employee", "manager", "admin", "owner"] : ["employee", "manager"];
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      const payload = { expected_version: user.version, full_name: String(data.get("full_name")).trim(), ...(roleLocked ? {} : { role: String(data.get("role")) }) };
      const saved = remoteEnabled
        ? await api.patch<ApiUser>(`/users/${user.id}`, payload)
        : { ...user, full_name: payload.full_name, ...("role" in payload ? { role: payload.role as ApiUser["role"] } : {}), version: user.version + 1 };
      await onSaved(saved);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) await onConflict?.(user.id);
      setError(errorMessage(reason, "Не удалось изменить пользователя."));
    } finally {
      setSaving(false);
    }
  }
  return <SettingsEditor id="user-editor" title={`Изменение пользователя · ${user.full_name}`} icon={<Pencil size={19} />} onCancel={onCancel}><form onSubmit={(event) => void submit(event)}><div className="settings-form-grid"><label className="field"><span>Имя</span><input name="full_name" required minLength={2} maxLength={160} defaultValue={user.full_name} /></label><label className="field"><span>Email для входа</span><input type="email" value={user.email} readOnly aria-describedby="user-email-help" /></label><label className="field"><span>Роль</span><select name="role" defaultValue={user.role ?? "employee"} disabled={roleLocked}>{roles.map((role) => <option key={role} value={role}>{userRoleLabel(role)}</option>)}</select></label></div><p className="settings-form-help" id="user-email-help">Email — логин учётной записи и здесь не изменяется. {user.id === actor.id ? "Свою роль нельзя изменить, чтобы случайно не потерять доступ." : "Новая роль применяется к открытым сессиям сразу после сохранения."}</p>{error ? <p className="form-error" role="alert">{error}</p> : null}<EditorActions saving={saving} onCancel={onCancel} submitLabel="Сохранить пользователя" /></form></SettingsEditor>;
}

function userRoleLabel(role: ApiUser["role"]): string {
  if (role === "owner") return "Владелец";
  if (role === "admin") return "Администратор";
  if (role === "manager") return "Менеджер";
  if (role === "employee") return "Сотрудник";
  return "Без роли";
}

function SettingsHeading({ title, description = "Изменения применяются ко всей компании.", action, actionControls, actionExpanded, actionDisabled = false, mobileFab = false, onAction }: { title: string; description?: string; action?: string; actionControls?: string; actionExpanded?: boolean; actionDisabled?: boolean; mobileFab?: boolean; onAction?: (event: ReactMouseEvent<HTMLButtonElement>) => void }) {
  return <header className={`settings-heading${mobileFab ? " settings-heading--mobile-fab" : ""}`}><div><h2>{title}</h2><p>{description}</p></div>{action ? <Button variant="primary" aria-controls={actionControls} aria-expanded={actionExpanded} disabled={actionDisabled} onClick={onAction}><Plus size={16} /> {action}</Button> : null}</header>;
}
function SettingsEditor({ id, title, icon, onCancel, children }: { id?: string; title: string; icon: ReactNode; onCancel: () => void; children: ReactNode }) {
  const generatedTitleId = useId();
  const titleId = id ? `${id}-title` : `settings-editor-${generatedTitleId}`;
  const editorRef = useRef<HTMLElement | null>(null);
  useEffect(() => { editorRef.current?.focus(); }, []);
  return <section className="settings-editor" id={id} ref={editorRef} tabIndex={-1} aria-labelledby={titleId}><header><span>{icon}</span><h3 id={titleId}>{title}</h3><button className="icon-button" type="button" aria-label="Закрыть форму" onClick={onCancel}><X size={18} /></button></header>{children}</section>;
}
function EditorActions({ saving, disabled = false, submitLabel, onCancel }: { saving: boolean; disabled?: boolean; submitLabel: string; onCancel: () => void }) {
  return <div className="settings-editor__actions"><Button type="button" onClick={onCancel}>Отмена</Button><Button type="submit" variant="primary" disabled={saving || disabled}>{saving ? "Сохраняем…" : submitLabel}</Button></div>;
}
function SettingsNotice({ tone, children }: { tone: "neutral" | "error"; children: ReactNode }) {
  return <div className={`settings-notice settings-notice--${tone}`} role={tone === "error" ? "alert" : "status"}>{children}</div>;
}
function SettingsEmpty({ icon, title, text }: { icon: ReactNode; title: string; text: string }) {
  return <div className="settings-empty"><span>{icon}</span><div><strong>{title}</strong><small>{text}</small></div></div>;
}
function StatusPill({ status }: { status: string }) {
  const labels: Record<string, string> = { active: "Активно", disabled: "Выключено", degraded: "Требует настройки", pending: "Ожидает", running: "Выполняется", paused: "На паузе", succeeded: "Завершено", failed: "Ошибка" };
  return <em className={`status-pill status-pill--${status}`}>{labels[status] ?? status}</em>;
}

function channelLabel(kind: ApiChannelKind): string { return { email: "IMAP/SMTP", telegram: "Telegram Bot API", max: "MAX Bot API" }[kind]; }
function routeLabel(pipelineId: string | null, stageId: string | null, pipelines: Pipeline[]): string {
  const pipeline = pipelines.find((item) => item.id === pipelineId);
  const stage = pipeline?.stages.find((item) => item.id === stageId);
  return pipeline && stage ? `${pipeline.name} · ${stage.name}` : "маршрут не задан";
}
function formatDate(value: string): string { return new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(value)); }
function errorMessage(reason: unknown, fallback: string): string {
  if (!(reason instanceof ApiError)) return reason instanceof Error && reason.message ? reason.message : fallback;
  const details = reason.details;
  if (details && typeof details === "object" && "detail" in details) {
    const detail = (details as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail === "object") {
      const code = "code" in detail && typeof (detail as { code?: unknown }).code === "string" ? (detail as { code: string }).code : "";
      const friendlyMessages: Record<string, string> = {
        version_conflict: "Запись уже изменена другим пользователем. Данные обновлены — повторите действие.",
        pipeline_name_conflict: "Воронка с таким названием уже существует.",
        pipeline_stage_limit: "В одной воронке может быть не более 50 этапов.",
        stage_not_open: "Удалять можно только рабочие этапы.",
        stage_in_use: "Этап используется сделками или настройками. Сначала перенесите связанные данные.",
        last_open_stage: "В воронке должен остаться хотя бы один рабочий этап.",
        last_active_pipeline: "Нельзя удалить последнюю активную воронку.",
        pipeline_in_use: "Воронка используется сделками или интеграциями. Сначала перенесите связанные данные.",
        self_role_change_forbidden: "Свою роль нельзя изменить, чтобы не потерять доступ.",
        last_owner_required: "В компании должен остаться хотя бы один владелец.",
      };
      if (friendlyMessages[code]) return friendlyMessages[code];
      if ("message" in detail && typeof (detail as { message?: unknown }).message === "string") return (detail as { message: string }).message;
    }
  }
  return fallback;
}
function credentialsExample(kind: ApiChannelKind): string {
  const value = kind === "email" ? { smtp: { host: "smtp.example.com", port: 587, security: "starttls", username: "sales@example.com", password: "", from_address: "sales@example.com" }, imap: { host: "imap.example.com", port: 993, security: "ssl", username: "sales@example.com", password: "", mailbox: "INBOX" } } : { bot_token: "", webhook_secret: "" };
  return JSON.stringify(value, null, 2);
}
function demoChannel(kind: ApiChannelKind, name: string, pipelineId: string, stageId: string, assigneeId: string | null): ApiChannelConnection { const now = new Date().toISOString(); return { id: crypto.randomUUID(), kind, name, status: "active", settings: {}, default_pipeline_id: pipelineId, default_stage_id: stageId, default_assignee_id: assigneeId, has_credentials: true, last_healthcheck_at: null, last_error: null, version: 1, created_at: now, updated_at: now }; }
function demoWebhook(name: string, slug: string, pipelineId: string, stageId: string, assigneeId: string | null): ApiWebhookEndpoint { const now = new Date().toISOString(); return { id: crypto.randomUUID(), name, slug, pipeline_id: pipelineId, stage_id: stageId, assignee_id: assigneeId, source_id: null, is_active: true, version: 1, created_at: now, updated_at: now }; }
function demoForm(title: string, slug: string, pipelineId: string, stageId: string, origins: string[], assigneeId: string | null): ApiHtmlForm { const now = new Date().toISOString(); return { id: crypto.randomUUID(), title, slug, pipeline_id: pipelineId, stage_id: stageId, assignee_id: assigneeId, source_id: null, fields_schema: [], allowed_origins: origins, honeypot_field: "company_website", success_message: "Спасибо! Мы свяжемся с вами.", is_active: true, version: 1, created_at: now, updated_at: now }; }
function demoTemplate(name: string, channel: ApiNotificationChannel, body: string): ApiNotificationTemplate { const now = new Date().toISOString(); return { id: crypto.randomUUID(), name, channel, subject_template: null, body_template: body, is_active: true, version: 1, created_at: now, updated_at: now }; }
function demoCustomField(payload: { entity_type: "deal"; key: string; name: string; field_type: ApiCustomFieldType; options: string[] }): ApiCustomField { return { id: crypto.randomUUID(), is_active: true, ...payload }; }
function demoRequiredFields(fields: Array<{ built_in_key: string } | { field_definition_id: string }>): ApiRequiredField[] { return fields.map((field) => ({ id: crypto.randomUUID(), built_in_key: "built_in_key" in field ? field.built_in_key : null, field_definition_id: "field_definition_id" in field ? field.field_definition_id : null })); }
function demoImport(entityType: string, dryRun: boolean, userMapping: Record<string, string>): ApiImportJob { const now = new Date().toISOString(); return { id: crypto.randomUUID(), provider: "amocrm", status: "running", dry_run: dryRun, entity_type: entityType, cursor: {}, user_mapping: userMapping, counts: {}, report_object_key: null, started_at: now, completed_at: null, last_error: null, version: 1, created_at: now, updated_at: now }; }
function demoStage(pipeline: ApiPipeline, name: string, color: string): ApiStage { return { id: crypto.randomUUID(), pipeline_id: pipeline.id, name, color, position: pipeline.stages.filter((stage) => stage.stage_type === "open").length, stage_type: "open", version: 1 }; }
function normalizeDemoStages(stages: ApiStage[]): ApiStage[] { return [...stages.filter((stage) => stage.stage_type === "open"), ...stages.filter((stage) => stage.stage_type !== "open")].map((stage, position) => ({ ...stage, position })); }
function pipelineToApi(pipeline: Pipeline): ApiPipeline { return { id: pipeline.id, name: pipeline.name, position: 0, is_active: true, version: 1, stages: pipeline.stages.map((stage, position) => ({ id: stage.id, pipeline_id: pipeline.id, name: stage.name, color: stage.color === "blue" ? "#4B96F8" : stage.color === "violet" ? "#6D5DF7" : stage.color === "green" ? "#20B878" : "#F5A313", position, stage_type: stage.stageType ?? "open", version: 1 })) }; }
function demoPipeline(name: string, position: number): ApiPipeline { const id = crypto.randomUUID(); const stages = [{ name: "Новый лид", color: "#4B96F8", stage_type: "open" as const }, { name: "Связались", color: "#6D5DF7", stage_type: "open" as const }, { name: "Предложение", color: "#20B878", stage_type: "open" as const }, { name: "Успешно реализовано", color: "#16A36D", stage_type: "won" as const }, { name: "Закрыто и не реализовано", color: "#929AAA", stage_type: "lost" as const }]; return { id, name, position, is_active: true, version: 1, stages: stages.map((stage, stagePosition) => ({ id: crypto.randomUUID(), pipeline_id: id, position: stagePosition, version: 1, ...stage })) }; }
function countSummary(counts: Record<string, number>): string { const total = Object.values(counts).reduce((sum, value) => sum + value, 0); return total ? `${total.toLocaleString("ru-RU")} обработано` : "ожидает первую страницу"; }
function importEntityLabel(entityType: string | null): string { return importEntities.find(([value]) => value === entityType)?.[1] ?? entityType ?? "Все сущности"; }
function fieldTypeLabel(fieldType: ApiCustomFieldType): string { return { text: "Текст", number: "Число", date: "Дата", boolean: "Флаг", select: "Список" }[fieldType]; }

const notificationEvents: [string, string][] = [["lead.created", "Новый лид"], ["deal.created", "Создание сделки"], ["deal.assigned", "Назначение сделки"], [inboundMessageEvent, "Новое входящее сообщение"], ["task.due_soon", "Приближается срок задачи"], ["task.overdue", "Задача просрочена"], ["deal.inactive", "Нет активности в сделке"], ["purchase.due_soon", "Приближается следующая покупка"], ["deal.stage_changed", "Изменение этапа сделки"]];
const importEntities: [string, string][] = [["all", "Все сущности по порядку"], ["pipelines", "1. Воронки"], ["stages", "2. Этапы"], ["users", "3. Пользователи"], ["custom_fields", "4. Пользовательские поля"], ["companies", "5. Компании"], ["contacts", "6. Контакты"], ["deals", "7. Сделки"], ["tasks", "8. Открытые задачи"], ["notes", "9. Обычные заметки"]];
