import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, Check, KeyRound, Pause, Play, Search } from "lucide-react";
import { useState, type FormEvent } from "react";

import { Button } from "../components/Button";
import { api, remoteEnabled } from "../lib/api";
import { dadataConnectionQuery, dadataError, dadataMessage, type DaDataConnection } from "../lib/dadata";
import "./IntegrationSettings.css";
import "./DaDataSettings.css";

const adminPath = "/admin/integrations/dadata";
const bulkKey = ["settings", "dadata-bulk"];

interface Coverage {
  total: number;
  eligible: number;
  no_inn: number;
  duplicates: number;
  complete: number;
}

interface DaDataJob {
  id: string;
  status: "running" | "paused" | "failed" | "succeeded";
  counts: Coverage & {
    processed: number;
    updated: number;
    not_found: number;
    ambiguous: number;
    unchanged: number;
    changed: number;
  };
  last_error: string | null;
  updated_at: string;
}

export function DaDataSettings() {
  const connection = useQuery({ ...dadataConnectionQuery, enabled: remoteEnabled });
  const configured = connection.data?.configured;

  return (
    <section className="integration-settings" aria-labelledby="dadata-title">
      <header>
        <span className="import-panel__icon"><Building2 size={25} /></span>
        <div>
          <h3 id="dadata-title">DaData</h3>
          <p>Реквизиты организаций и ИП по ИНН</p>
        </div>
        {remoteEnabled && !connection.isError && configured !== undefined && (
          <span role="status" className={configured ? "status-pill status-pill--active" : "status-pill"}>
            {configured ? "Подключено" : "Не подключено"}
          </span>
        )}
      </header>
      {!remoteEnabled ? (
        <p>Подключение DaData и массовое заполнение доступны после подключения CRM к серверу.</p>
      ) : connection.isError ? (
        <div className="integration-settings__actions">
          <span role="alert">Не удалось проверить подключение DaData.</span>
          <Button compact onClick={() => void connection.refetch()}>Повторить</Button>
        </div>
      ) : connection.data ? (
        <ConnectionSettings connection={connection.data} />
      ) : <p role="status">Проверяем подключение…</p>}
    </section>
  );
}

function ConnectionSettings({ connection }: { connection: DaDataConnection }) {
  const client = useQueryClient();
  const [editor, setEditor] = useState<{ mode: "edit" | "disconnect"; version: number } | null>(null);
  const mode = !connection.configured ? "edit" : editor?.version === connection.version ? editor.mode : "view";
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function save(key: string | null) {
    setSaving(true);
    setError("");
    try {
      const { configured, version } = await api.post<DaDataConnection>(
        key === null ? `${adminPath}/disconnect` : adminPath,
        { expected_version: connection.version, ...(key === null ? {} : { api_key: key }) },
      );
      await client.cancelQueries({ queryKey: dadataConnectionQuery.queryKey });
      client.setQueryData(dadataConnectionQuery.queryKey, { configured, version });
      setEditor(null);
      void client.invalidateQueries({ queryKey: bulkKey });
    } catch (reason) {
      setError(dadataError(reason));
      void client.invalidateQueries({ queryKey: dadataConnectionQuery.queryKey });
    } finally {
      setSaving(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const key = String(new FormData(form).get("api_key") ?? "").trim();
    form.reset();
    if (!key) {
      setError("Укажите API-ключ DaData.");
      return;
    }
    void save(key);
  }

  function edit(mode: "edit" | "disconnect" | null) {
    setError("");
    setEditor(mode && { mode, version: connection.version });
  }

  const cancel = <Button type="button" disabled={saving} onClick={() => edit(null)}>Отмена</Button>;
  return (
    <>
      {mode === "edit" && (
        <form key={connection.version} onSubmit={submit}>
          <label className="field">
            <span>API-ключ DaData</span>
            <input type="password" name="api_key" required disabled={saving} autoComplete="new-password" placeholder="Вставьте API-ключ" />
          </label>
          <p>Скопируйте API-ключ из личного кабинета DaData. CRM проверит ключ и сохранит его на сервере в зашифрованном виде.</p>
          <div className="integration-settings__actions">
            <Button type="submit" variant="primary" disabled={saving}>
              <Check size={16} />{saving ? "Проверяем ключ…" : "Проверить и сохранить"}
            </Button>
            {connection.configured && cancel}
          </div>
        </form>
      )}
      {mode === "disconnect" && (
        <>
          <p>Удалить API-ключ DaData? Поиск по ИНН и массовое заполнение станут недоступны. Сохранённые реквизиты останутся в карточках.</p>
          <div className="integration-settings__actions">
            <Button variant="danger" disabled={saving} onClick={() => void save(null)}>{saving ? "Отключаем…" : "Удалить ключ"}</Button>
            {cancel}
          </div>
        </>
      )}
      {mode === "view" && (
        <>
          <div className="integration-settings__actions">
            <Button compact onClick={() => edit("edit")}><KeyRound size={15} />Заменить ключ</Button>
            <Button compact variant="ghost" onClick={() => edit("disconnect")}>Отключить</Button>
          </div>
        </>
      )}
      {error && <p role="alert" className="form-error">{error}</p>}
      {mode === "view" && <BulkSettings key={connection.version} version={connection.version} />}
    </>
  );
}

type Action = "preview" | "start" | "stop" | "resume";

function BulkSettings({ version }: { version: number }) {
  const client = useQueryClient();
  const [preview, setPreview] = useState<Coverage | null>(null);
  const [pending, setPending] = useState<Action | null>(null);
  const [error, setError] = useState("");
  const query = useQuery({
    queryKey: bulkKey,
    queryFn: () => api.get<DaDataJob | null>(`${adminPath}/bulk`),
    refetchInterval: (query) => query.state.data?.status === "running" ? 2_000 : false,
    staleTime: 0,
  });
  const job = query.data;
  const busy = pending !== null;

  async function run(action: Action) {
    setPending(action);
    setError("");
    try {
      const path = `${adminPath}/bulk/${action}`;
      if (action === "preview") {
        setPreview(await api.post<Coverage>(path, {}));
        return;
      }
      const result = await api.post<DaDataJob>(path, action === "start" ? { expected_version: version } : { job_id: job?.id });
      await client.cancelQueries({ queryKey: bulkKey });
      client.setQueryData(bulkKey, result);
      setPreview(null);
    } catch (reason) {
      setError(dadataError(reason));
      void query.refetch();
      void client.invalidateQueries({ queryKey: dadataConnectionQuery.queryKey });
    } finally {
      setPending(null);
    }
  }

  return (
    <section className="integration-settings__section dadata-settings__bulk" aria-labelledby="dadata-bulk-title">
      <h4 id="dadata-bulk-title">Массовое заполнение реквизитов</h4>
      <p>CRM заполнит пустые поля в карточках компаний и ИП. Из DaData можно получить полное наименование, КПП, ОГРН или ОГРНИП, адрес, основной ОКВЭД и статус. Названия карточек и заполненные поля сохранятся.</p>
      {query.isPending ? <p role="status">Проверяем последний запуск…</p> : query.isError ? (
        <div className="integration-settings__actions">
          <span role="alert">Не удалось загрузить статус заполнения.</span>
          <Button compact onClick={() => void query.refetch()}>Обновить</Button>
        </div>
      ) : preview && job?.status !== "running" ? (
        <>
          <div role="status">
            <strong>Подходящих компаний — {preview.eligible} из {preview.total}</strong>
            <dl>
              <div><dt>Без корректного ИНН</dt><dd>{preview.no_inn}</dd></div>
              <div><dt>С повторяющимся ИНН</dt><dd>{preview.duplicates}</dd></div>
              <div><dt>Уже заполнены</dt><dd>{preview.complete}</dd></div>
            </dl>
          </div>
          {preview.eligible > 0 && <p>При запуске CRM повторно проверит список и отправит ИНН подходящих компаний в DaData. Эти запросы расходуют лимит вашего тарифа.</p>}
          {preview.eligible > 0 && job && job.status !== "succeeded" && (
            <p>Новый запуск заменит предыдущий. Чтобы продолжить с места остановки, нажмите «Отмена», затем «Продолжить».</p>
          )}
          <div className="integration-settings__actions">
            {preview.eligible > 0 && (
              <Button variant="primary" disabled={busy} onClick={() => void run("start")}>
                <Play size={15} />{busy ? "Запускаем…" : "Заполнить реквизиты"}
              </Button>
            )}
            <Button disabled={busy} onClick={() => { setPreview(null); setError(""); }}>{preview.eligible ? "Отмена" : "Закрыть"}</Button>
          </div>
        </>
      ) : (
        <>
          {job && <BulkResult job={job} />}
          {!job && <p>Проверка компаний проходит в CRM без запросов к DaData.</p>}
          <div className="integration-settings__actions">
            {job?.status === "running" ? (
              <Button disabled={busy} onClick={() => void run("stop")}><Pause size={15} />Приостановить</Button>
            ) : (
              <>
                {job && job.status !== "succeeded" && (
                  <Button variant="primary" disabled={busy} onClick={() => void run("resume")}><Play size={15} />Продолжить</Button>
                )}
                <Button disabled={busy} onClick={() => void run("preview")}>
                  <Search size={15} />{pending === "preview" ? "Проверяем…" : "Проверить компании"}
                </Button>
              </>
            )}
          </div>
        </>
      )}
      {error && <p className="form-error" role="alert">{error}</p>}
    </section>
  );
}

const jobLabels = {
  running: "Идёт заполнение",
  paused: "Заполнение приостановлено",
  failed: "Ошибка заполнения",
  succeeded: "Заполнение завершено",
};

function BulkResult({ job }: { job: DaDataJob }) {
  const { counts } = job;
  return (
    <div>
      <div role="status">
        <strong>{jobLabels[job.status]}</strong>
        <p>Обработано {counts.processed} из {counts.eligible} · Обновлено {counts.updated}</p>
      </div>
      <progress aria-label="Обработано компаний" value={counts.processed} max={counts.eligible || 1} />
      {job.status === "running" && <p>Можно закрыть страницу. CRM продолжит работу в фоне.</p>}
      {job.last_error && <p className="form-error" role="alert">{dadataMessage(job.last_error)}</p>}
      <dl>
        <div><dt>Не найдены</dt><dd>{counts.not_found}</dd></div>
        <div><dt>Неоднозначные совпадения</dt><dd>{counts.ambiguous}</dd></div>
        <div><dt>Нет новых данных</dt><dd>{counts.unchanged}</dd></div>
        <div><dt>Изменены или удалены в CRM</dt><dd>{counts.changed}</dd></div>
      </dl>
    </div>
  );
}
