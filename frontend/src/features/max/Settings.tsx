import { useQueryClient } from "@tanstack/react-query";
import { Bot, Check, ChevronRight, Headset, Plus, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { Button } from "../../components/Button";
import { users as demoUsers } from "../../data/demo";
import { api, ApiError, remoteEnabled } from "../../lib/api";
import type { ApiChannelConnection, ApiUser } from "../../types/api";
import type { Pipeline } from "../../types/crm";
import { change, priorities, roles, useAction, useQueues, type Priority, type Queue } from "./model";
import "./max.css";

const demoMembers = Object.values(demoUsers).map((u) => ({ id: u.id, full_name: u.name }));
const channels = "/admin/integrations/channels";
type User = Pick<ApiUser, "id" | "full_name">;
interface Diagnostics {
  healthy: boolean;
  subscribed: boolean;
  foreign_subscription?: boolean;
  tinyasr_available?: boolean;
  bot_username: string | null;
  webhook_url: string;
  detail: string | null;
}

function QueueEditor({ item, users, done }: { item?: Queue; users: User[]; done: () => void }) {
  const [members, setMembers] = useState<Queue["members"]>(item?.members ?? []);
  const [adding, setAdding] = useState(false);
  const remaining = users.filter((u) => !members.some((m) => m.user_id === u.id));
  const deadlines = item?.sla_minutes ?? { urgent: 10, high: 30, normal: 120, low: 480 };
  const action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const payload = {
      name: String(data.get("name")).trim(), members,
      sla_minutes: Object.fromEntries(Object.keys(priorities).map((key) => [key, Number(data.get(key))])),
      close_hours: Number(data.get("close_hours")),
    };
    void action.run(async () => {
      if (item) await change("/admin/support/queues/" + item.id, { ...payload, expected_version: item.version }, "patch");
      else await change("/admin/support/queues", payload);
      done();
    });
  }
  return <section className="settings-editor mx-settings">
    <header><span><Headset size={18} /></span><h3>{item?.name ?? "Новая очередь"}</h3><button aria-label="Закрыть форму" onClick={done}><X size={18} /></button></header>
    <form className="mx-stack" onSubmit={submit}>
      <label className="field">Название очереди<input name="name" required maxLength={120} defaultValue={item?.name} /></label>
      <div className="mx-row"><h3>Участники очереди</h3>
        <Button type="button" compact disabled={!remaining.length} onClick={() => setAdding(!adding)}><Plus size={16} /> Добавить</Button>
      </div>
      {adding && remaining.length > 0 && <label className="field">Добавить участника<select value="" onChange={(e) => {
        setMembers([...members, { user_id: e.target.value, role: members.length ? "agent" : "dispatcher" }]);
        setAdding(false);
      }}><option value="" disabled>Выберите сотрудника</option>{remaining.map((u) => <option key={u.id} value={u.id}>{u.full_name}</option>)}</select></label>}
      <div>{members.map((m) => {
        const name = users.find((u) => u.id === m.user_id)?.full_name ?? "Сотрудник";
        return <div className="mx-member" key={m.user_id}>
          <span>{name}</span>
          <label className="field"><select aria-label={"Роль · " + name} value={m.role} onChange={(e) => setMembers(members.map((row) => m === row ? { ...m, role: e.target.value as keyof typeof roles } : row))}>
            {Object.entries(roles).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
          </select></label>
          <small>{m.role === "agent" ? "Только назначенные заявки" : m.role === "duty" ? "Свободные и свои заявки" : "Все заявки и распределение"}</small>
          <button type="button" aria-label={"Исключить · " + name} onClick={() => setMembers(members.filter((row) => row !== m))}><X size={17} /></button>
        </div>;
      })}</div>
      {!members.some((m) => m.role === "dispatcher") && <p className="mx-alert">Назначьте диспетчера для распределения заявок.</p>}
      <h3>Срок первого ответа</h3>
      <small>Считаем от первого вопроса клиента круглосуточно. Изменения действуют для новых заявок.</small>
      <div className="mx-grid">{Object.entries(priorities).map(([key, title]) => <label className="field" key={key}>{title}, мин
        <input type="number" name={key} min={1} max={525600} required defaultValue={deadlines[key as Priority]} /></label>)}</div>
      <label className="field">Закрывать решённые заявки без ответа через, ч<input type="number" min={1} max={8760} name="close_hours" required defaultValue={item?.close_hours ?? 48} /></label>
      {action.error && <p role="alert">{action.error}</p>}
      <div className="dialog-actions"><Button type="button" onClick={done} disabled={action.busy}>Отмена</Button>
        <Button variant="primary" type="submit" disabled={action.busy || !members.some((member) => member.role === "dispatcher")}>Сохранить очередь</Button></div>
    </form>
  </section>;
}

export function QueueSettings({ users }: { users: ApiUser[] }) {
  const queues = useQueues(true);
  const [edit, setEdit] = useState<Queue | "new">();
  return <>
    <header className="settings-heading"><div><h2>Очереди поддержки</h2><p>Заявки видят только участники соответствующей очереди.</p></div>
      <Button variant="primary" onClick={() => setEdit("new")}><Plus size={16} /> Новая очередь</Button>
    </header>
    {queues.isError && <p role="alert">Не удалось загрузить очереди.</p>}
    {edit && <QueueEditor key={edit === "new" ? edit : edit.id} item={edit === "new" ? undefined : edit} users={remoteEnabled ? users : demoMembers} done={() => setEdit(undefined)} />}
    <section className="channel-list">{queues.data?.items.map((q) => <button className="channel-row" key={q.id} onClick={() => setEdit(q)}>
      <span className="channel-icon"><Headset size={18} /></span><span><strong>{q.name}</strong><small>Участников · {q.members.length}</small></span>
      <span /><ChevronRight size={18} />
    </button>)}</section>
  </>;
}

interface EditorProps {
  channel?: ApiChannelConnection;
  pipelines: Pipeline[];
  defaultPipelineId: string;
  users: ApiUser[];
  routingDisabled?: boolean;
  onCancel: () => void;
  onCreated: (saved: ApiChannelConnection) => void | Promise<void>;
  onConflict?: (channelId: string) => void | Promise<void>;
}

export function MaxEditor({ channel, pipelines, defaultPipelineId, users, routingDisabled, onCancel, onCreated, onConflict }: EditorProps) {
  const editor = useRef<HTMLElement>(null);
  useEffect(() => { editor.current?.focus(); }, []);
  const cache = useQueryClient();
  const queues = useQueues(true);
  const [saved, setSaved] = useState(channel);
  const [tab, setTab] = useState("connection");
  const [name, setName] = useState(channel?.name ?? "");
  const [token, setToken] = useState("");
  const [secret, setSecret] = useState("");
  const [active, setActive] = useState(channel?.status === "active");
  const [mode, setMode] = useState(String(channel?.settings.max_mode ?? "mixed"));
  const [queueId, setQueue] = useState(String(channel?.settings.max_queue_id ?? ""));
  const [assignee, setAssignee] = useState(channel?.default_assignee_id ?? "");
  const [pipelineId, setPipeline] = useState(channel?.default_pipeline_id ?? defaultPipelineId);
  const [stageId, setStage] = useState(channel?.default_stage_id ?? "");
  const [asr, setAsr] = useState(channel?.settings.max_asr_enabled !== false);
  const [minutes, setMinutes] = useState(String(channel?.settings.max_asr_minutes ?? 10));
  const [check, setCheck] = useState<Diagnostics>();
  const [confirmed, setConfirmed] = useState(false);
  const [notice, setNotice] = useState("");
  const [migration, setMigration] = useState(false);
  const legacy = !!saved && !saved.settings.max_mode;
  const action = useAction();
  const pipeline = pipelines.find((p) => p.id === pipelineId) ?? pipelines[0];
  const stages = pipeline?.stages.filter((s) => !s.stageType || s.stageType === "open") ?? [];
  const stage = stages.find((s) => s.id === stageId) ?? stages[0];
  const members = remoteEnabled ? users : demoMembers;
  const queue = queueId ? queues.data?.items.find((item) => item.id === queueId)?.id : queues.data?.items[0]?.id;
  const needsQueue = mode !== "sales" && (!queue || queues.isError);
  const hasCredentials = saved?.has_credentials || token.trim() || !remoteEnabled;
  const endpoint = saved ? channels + "/" + saved.id : channels;

  function inspect(subscribe: boolean) {
    void action.run(async () => {
      setNotice("");
      const path = endpoint + "/max/" + (subscribe ? "subscribe" + (confirmed ? "?confirm_other=true" : "") : "check");
      setCheck(remoteEnabled ? await api.post<Diagnostics>(path, {}) : {
        healthy: true, bot_username: "Демо-бот", webhook_url: "https://crm.example.test/hooks/v1/max/demo", subscribed: true, detail: null,
      });
      setConfirmed(false);
      void cache.invalidateQueries({ queryKey: ["settings", "channels"] });
    });
  }
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (tab === "connection") { setTab("routing"); return; }
    if (routingDisabled || needsQueue || !pipeline || !stage || !hasCredentials || !name.trim() || (legacy && !migration)) return;
    const settings = {
      ...saved?.settings, max_mode: mode, max_queue_id: mode === "sales" ? null : queue,
      max_asr_enabled: asr, max_asr_minutes: Number(minutes),
    };
    const payload = {
      name: name.trim(), default_pipeline_id: pipeline.id, default_stage_id: stage.id,
      default_assignee_id: assignee || null, status: active ? "active" as const : "disabled" as const, settings,
    };
    const credentials = token.trim() ? { access_token: token.trim(), ...(secret && { webhook_secret: secret }) } : undefined;
    void action.run(async () => {
      setNotice("");
      try {
        const updated: ApiChannelConnection = remoteEnabled ? (saved
          ? await api.patch(endpoint, { ...payload, expected_version: saved.version, ...(credentials && { credentials }) })
          : await api.post(channels, { ...payload, kind: "max", credentials }))
          : { id: saved?.id ?? crypto.randomUUID(), ...payload, kind: "max", has_credentials: true, last_healthcheck_at: null, last_error: null, version: (saved?.version ?? 0) + 1, created_at: "", updated_at: "" };
        setSaved(updated);
        setToken("");
        setSecret("");
        setCheck(undefined);
        setNotice("Канал сохранён. Проверьте доступ к боту и подписку MAX.");
        setTab("diagnostics");
        await cache.invalidateQueries({ queryKey: ["settings", "channels"] });
      } catch (e) {
        if (saved && e instanceof ApiError && e.status === 409) await onConflict?.(saved.id);
        throw e;
      }
    });
  }

  return <section ref={editor} tabIndex={-1} id="max-editor" aria-label="Настройки канала MAX" className="settings-editor mx-settings">
    <header><span><Bot size={18} /></span><h3>{saved ? "Изменение канала · " + saved.name : "Новый канал · MAX"}</h3>
      <button className="icon-button" aria-label="Закрыть форму" onClick={onCancel}><X size={17} /></button>
    </header>
    <div className="mx-tabs">{Object.entries({ connection: "Подключение", routing: "Маршруты и аудио", diagnostics: "Диагностика" }).map(([id, title]) =>
      <button key={id} aria-pressed={tab === id} disabled={id === "diagnostics" && !saved} onClick={() => setTab(id)}>{title}</button>)}</div>
    {tab !== "diagnostics" ? <form onSubmit={submit}>
      {tab === "connection" ? <>
        <label className="field">Название в CRM<input required maxLength={160} placeholder="Например, Продажи и поддержка" value={name} onChange={(e) => setName(e.target.value)} /></label>
        <h3>Реквизиты</h3>
        {remoteEnabled ? <>
          <div className="mx-grid">
            <label className="field">Токен бота<input type="password" autoComplete="new-password" placeholder={saved?.has_credentials ? "Не менять" : "Из кабинета MAX"} required={!saved?.has_credentials} value={token} onChange={(e) => { setToken(e.target.value); if (!e.target.value) setSecret(""); }} /></label>
            <label className="field">Секрет вебхука<input type="password" autoComplete="new-password" disabled={!token.trim()} placeholder={saved?.has_credentials && !token ? "Не менять" : "Создать автоматически"} value={secret} onChange={(e) => setSecret(e.target.value)} minLength={5} maxLength={256} pattern="[A-Za-z0-9_\-]{5,256}" /></label>
          </div>
          <small>При замене токена пустое поле секрета создаст новый секрет. После сохранения зарегистрируйте вебхук повторно.</small>
        </> : <p className="mx-info">Деморежим. Для ввода реквизитов и регистрации вебхука подключите CRM к серверу.</p>}
        <p className="mx-info">Сохраните настройки. Затем на вкладке «Диагностика» проверьте доступ к боту и зарегистрируйте вебхук активного канала.</p>
      </> : <>
        <h3>Куда направлять новые сообщения</h3>
        <div className="mx-options">{Object.entries({ sales: "В сделки", support: "В заявки", mixed: "По выбору клиента" }).map(([key, title]) =>
          <label key={key}><input type="radio" name="mode" checked={mode === key} onChange={() => setMode(key)} />{title}</label>)}</div>
        <div className="mx-grid">
          <label className="field">Воронка продаж<select value={pipeline?.id} onChange={(e) => { setPipeline(e.target.value); setStage(""); }} required>
            {pipelines.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label className="field">Начальный этап<select value={stage?.id} onChange={(e) => setStage(e.target.value)} required>{stages.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
          {mode !== "sales" && <label className="field">Очередь поддержки<select value={queue ?? ""} required onChange={(e) => setQueue(e.target.value)}>{!queue && <option value="" disabled>Выберите очередь</option>}{queues.data?.items.map((q) => <option key={q.id} value={q.id}>{q.name}</option>)}</select></label>}
          <label className="field">Ответственный за разбор<select value={assignee} onChange={(e) => setAssignee(e.target.value)}><option value="">Не назначен</option>
            {members.map((u) => <option key={u.id} value={u.id}>{u.full_name}</option>)}</select></label>
        </div>
        {needsQueue && !queues.isLoading && (queues.isError
          ? <p role="alert">Не удалось загрузить очереди. <button type="button" className="mx-link" onClick={() => void queues.refetch()}>Повторить</button></p>
          : <p className="mx-alert">{queues.data?.items.length ? "Выберите доступную очередь." : "Сначала добавьте очередь в разделе «Очереди поддержки»."}</p>)}
        <label className="mx-row"><input type="checkbox" checked={asr} onChange={(e) => setAsr(e.target.checked)} /><strong>Распознавание входящего аудио</strong></label>
        <small>tinyasr обрабатывает речь на сервере CRM. Язык — русский. Размер файла до 20 МБ.</small>
        {asr && <label className="field">Максимальная длительность, мин<input type="number" required min={1} max={30} value={minutes} onChange={(e) => setMinutes(e.target.value)} /></label>}
        {legacy && <label className="mx-alert"><input type="checkbox" checked={migration} onChange={(e) => setMigration(e.target.checked)} /> Перевести существующие диалоги на работу с темами. Вернуться к прежнему режиму нельзя.</label>}
        <label className="mx-row"><input type="checkbox" checked={active} disabled={!saved} onChange={(e) => setActive(e.target.checked)} /> Активный канал</label>
        {!saved && <small>Новый канал сохраняется выключенным. После проверки включите канал на этой вкладке.</small>}
        {(!name.trim() || !hasCredentials) && <p role="alert">Укажите название и реквизиты на вкладке «Подключение».</p>}
      </>}
      <div className="dialog-actions">
        <Button type="button" onClick={onCancel}>Отмена</Button>
        <Button type="submit" variant="primary" disabled={action.busy || (tab === "routing" && (routingDisabled || !name.trim() || !hasCredentials || !stage || (legacy && !migration) || needsQueue))}>{tab === "connection" ? "Продолжить" : "Сохранить канал"}</Button>
      </div>
    </form> : <div className="mx-stack">
      <h3>Диагностика · {saved?.status === "active" ? "Канал активен" : "Канал неактивен"}</h3>
      {notice && <p className="mx-info" role="status">{notice}</p>}
      {check && <>
        <div className="mx-check"><strong>Доступ к боту</strong><span>{check.healthy ? check.bot_username || "Подтверждён" : "Нет доступа"}</span></div>
        <div className="mx-check"><strong>Подписка MAX</strong><span>{check.subscribed ? "Активна" : "Не подтверждена"}</span></div>
        {typeof check.tinyasr_available === "boolean" && <div className="mx-check"><strong>tinyasr · русский язык</strong><span>{check.tinyasr_available ? "Локальная модель доступна" : "Модель недоступна. Переписка продолжит работать."}</span></div>}
        <div className="mx-check"><strong>Адрес вебхука</strong><span>{check.webhook_url}</span></div>
        {check.detail && <p className="mx-alert">{check.detail}</p>}
        {check.foreign_subscription && <label className="mx-alert"><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} /> У этого бота уже есть подписка на другой адрес. Подтверждаю регистрацию новой подписки.</label>}
      </>}
      <small>Для проверки распознавания отправьте аудио в MAX и откройте входящий диалог в CRM.</small>
      <div className="dialog-actions">
        <Link className="mx-link" to="/dialogs">Открыть диалоги</Link>
        <Button compact disabled={action.busy} onClick={() => inspect(false)}><RefreshCw size={14} /> Проверить</Button>
        {saved?.status === "active" && check?.healthy && <Button compact disabled={action.busy || (!!check.foreign_subscription && !confirmed)} onClick={() => inspect(true)}>Зарегистрировать вебхук</Button>}
        {saved && <Button compact variant="primary" onClick={() => void onCreated(saved)}><Check size={14} /> Готово</Button>}
      </div>
    </div>}
    {action.error && <p className="mx-alert" role="alert">{action.error}</p>}
  </section>;
}
