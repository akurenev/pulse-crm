import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Check, Copy, KeyRound } from "lucide-react";
import { useState } from "react";

import { Button } from "../components/Button";
import { ApiError, api, remoteEnabled } from "../lib/api";
import { formatLongDate, formatTime } from "../lib/format";
import { useAuth } from "../state/auth-store";
import { McpRecordPermission } from "./McpRecordPermission";
import "./IntegrationSettings.css";
import "./McpSettings.css";

const adminPath = "/admin/integrations/mcp";

interface OAuthConnection {
  id: string;
  client_host: string;
  records_read: boolean;
  reports_read: boolean;
  expires_at: string;
}

interface McpStatus {
  enabled: boolean;
  expires_at: string | null;
  records_enabled: boolean;
  records_read: boolean;
  oauth_enabled: boolean;
  oauth_connections: OAuthConnection[];
}

interface IssuedToken {
  token: string;
  expires_at: string;
  records_read: boolean;
}

function accessLabel(reports: boolean, records: boolean) {
  if (reports) return records ? "Сводки и карточки" : "Только сводки";
  return records ? "Только карточки" : "Нет доступа";
}

function expiry(value: string) {
  return `${formatLongDate(value)}, ${formatTime(value)}`;
}

export function McpSettings() {
  const { session } = useAuth();
  if (!remoteEnabled || session?.user.role !== "owner") return null;
  const owner = `${session.workspace.id}:${session.user.id}`;
  return <McpConnection key={owner} owner={owner} />;
}

function McpConnection({ owner }: { owner: string }) {
  const client = useQueryClient();
  const queryKey = ["settings", "mcp", owner];
  const query = useQuery({
    queryKey,
    queryFn: () => api.get<McpStatus>(adminPath),
    staleTime: 0,
    refetchOnWindowFocus: true,
  });
  const status = query.data;
  const connections = status?.oauth_connections ?? [];
  // A mutation cache would retain the raw token after the owner closes the panel.
  const [issued, setIssued] = useState<IssuedToken | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const busy = saving || query.isFetching;
  const showToken = issued && status?.enabled && issued.expires_at === status.expires_at;

  async function saveToken(action: "issue" | "revoke", records: boolean) {
    if (!status || busy) return;
    setSaving(true);
    setError("");
    try {
      const payload = { expected_expires_at: status.expires_at };
      let result: IssuedToken | null = null;
      if (action === "revoke") await api.delete(adminPath, payload);
      else result = await api.post<IssuedToken>(adminPath, {
        ...payload,
        records_read: Boolean(status.records_enabled && records),
      });
      await client.cancelQueries({ queryKey });
      client.setQueryData<McpStatus>(queryKey, (previous) => previous && ({
        ...previous,
        expires_at: result?.expires_at ?? null,
        records_read: result?.records_read ?? false,
      }));
      setIssued(result);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) {
        setError("Статус подключения изменился. Проверьте его ещё раз перед повторной попыткой.");
      } else {
        setError(action === "revoke" ? "Не удалось отозвать токен. Проверьте статус подключения." : "Не удалось получить токен. Проверьте статус подключения.");
      }
      void query.refetch();
    } finally {
      setSaving(false);
    }
  }

  async function revokeConnection(id: string) {
    if (busy) return;
    setSaving(true);
    setError("");
    try {
      await api.delete(`${adminPath}/oauth/${encodeURIComponent(id)}`);
      await client.cancelQueries({ queryKey });
      client.setQueryData<McpStatus>(queryKey, (previous) => previous && ({
        ...previous,
        oauth_connections: previous.oauth_connections.filter((connection) => connection.id !== id),
      }));
    } catch {
      setError("Не удалось отозвать доступ. Проверьте список подключений OAuth.");
      void query.refetch();
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="integration-settings" aria-labelledby="mcp-title">
      <header>
        <span className="import-panel__icon"><Bot size={25} /></span>
        <div>
          <h3 id="mcp-title">Подключение ИИ по MCP</h3>
          <p>Сводки о продажах, задачах и повторных покупках. Карточки клиентов и сделок доступны с отдельного разрешения.</p>
        </div>
        {status && !query.isError && (
          <span role="status" className={status.enabled ? "status-pill status-pill--active" : "status-pill"}>
            {status.enabled ? "Только чтение" : "Отключено на сервере"}
          </span>
        )}
      </header>
      {query.isError ? (
        <div className="integration-settings__actions">
          <span role="alert">Не удалось проверить подключение MCP.</span>
          <Button compact onClick={() => void query.refetch()}>Повторить</Button>
        </div>
      ) : status ? (
        <>
          {status.enabled ? (
            <CopyValue label="Адрес сервера" value={`${window.location.origin}/api/v1/mcp`} />
          ) : (
            <p>Чтобы разрешить доступ, попросите администратора включить MCP на сервере.</p>
          )}
          {status.enabled && !status.records_enabled && (status.records_read || connections.some((item) => item.records_read)) && (
            <p>Чтение карточек отключено на сервере. Ранее выданные права на них сохраняются до отзыва или истечения срока.</p>
          )}
          {status.enabled && status.oauth_enabled && (
            <div className="integration-settings__section mcp-method">
              <h4>ChatGPT · OAuth 2.1</h4>
              <p>Добавьте адрес сервера в ChatGPT и выберите OAuth с динамической регистрацией (DCR). Войдите в Pulse CRM, проверьте домен клиента и выберите права на срок до 30 дней.</p>
            </div>
          )}
          {connections.length > 0 && (
            <div className="integration-settings__section mcp-method">
              <h4>Подключения OAuth</h4>
              {!status.oauth_enabled && <p>Доступ через OAuth отключён на сервере. Сохранённые разрешения можно отозвать.</p>}
              {connections.map((connection) => (
                <ConnectionRow key={connection.id} connection={connection} busy={busy} onRevoke={revokeConnection} />
              ))}
            </div>
          )}
          {(status.enabled || status.expires_at) && (
            <section className="integration-settings__section mcp-method">
              <h4>Алиса AI · Ручной токен</h4>
              {status.enabled && (
                <p>
                  В разделе «Действуй → Плагины» добавьте сервер. Выберите Streamable HTTP и API-токен. Заголовок для подключения — <code>Authorization: Bearer &lt;токен&gt;</code>.
                  {" "}Не вставляйте токен в чат. Не указывайте в вопросах персональные данные.
                </p>
              )}
              {status.expires_at ? (
                <div className="integration-settings__actions">
                  {status.enabled && <span className="status-pill status-pill--active">Токен активен</span>}
                  <p>{accessLabel(true, status.records_read)}. Срок действия токена до {expiry(status.expires_at)}.</p>
                </div>
              ) : (
                <p>Токен действует 30 дней. У каждого владельца может быть один токен в этом рабочем пространстве.</p>
              )}
              {showToken ? (
                <div className="integration-settings__section mcp-token">
                  <CopyValue label="Токен MCP" value={issued.token} />
                  <div className="integration-settings__actions">
                    <p>Сохраните токен сейчас. После скрытия CRM больше его не покажет.</p>
                    <Button compact onClick={() => setIssued(null)}>Скрыть токен</Button>
                  </div>
                </div>
              ) : (
                <TokenControls key={`${status.expires_at}:${status.records_enabled}:${status.enabled}`}
                  status={status} busy={busy} onSave={saveToken} />
              )}
            </section>
          )}
          {error && <p role="alert" className="form-error">{error}</p>}
        </>
      ) : <p role="status">Проверяем подключение MCP…</p>}
    </section>
  );
}

function ConnectionRow({ connection, busy, onRevoke }: {
  connection: OAuthConnection;
  busy: boolean;
  onRevoke: (id: string) => Promise<void>;
}) {
  const [confirm, setConfirm] = useState(false);

  async function revoke() {
    await onRevoke(connection.id);
    setConfirm(false);
  }

  return (
    <div className="mcp-connection">
      <div>
        <strong><bdi>{connection.client_host}</bdi></strong>
        <p>{accessLabel(connection.reports_read, connection.records_read)} · до {expiry(connection.expires_at)}</p>
      </div>
      {confirm ? (
        <div className="integration-settings__actions">
          <p>Отозвать доступ для этого подключения?</p>
          <Button compact variant="danger" disabled={busy} onClick={() => void revoke()}>Подтвердить отзыв</Button>
          <Button compact disabled={busy} onClick={() => setConfirm(false)}>Отмена</Button>
        </div>
      ) : (
        <Button compact disabled={busy} onClick={() => setConfirm(true)}
          aria-label={`Отозвать доступ для ${connection.client_host}`}>Отозвать доступ</Button>
      )}
    </div>
  );
}

function TokenControls({ status, busy, onSave }: {
  status: McpStatus;
  busy: boolean;
  onSave: (action: "issue" | "revoke", records: boolean) => Promise<void>;
}) {
  const [confirm, setConfirm] = useState<"replace" | "revoke" | null>(null);
  const [records, setRecords] = useState(false);
  const revoke = confirm === "revoke";

  function reset() {
    setConfirm(null);
    setRecords(false);
  }

  async function submit() {
    await onSave(revoke ? "revoke" : "issue", !revoke && records);
    reset();
  }

  return (
    <>
      {confirm && (
        <p>{revoke
          ? "Отозвать токен? Все подключения с этим токеном сразу потеряют доступ к CRM."
          : "Заменить токен? Старый сразу перестанет работать. Новый токен будет действовать 30 дней."}</p>
      )}
      {status.enabled && status.records_enabled && (!status.expires_at || confirm === "replace") && (
        <McpRecordPermission checked={records} disabled={busy} onChange={setRecords} />
      )}
      <div className="integration-settings__actions">
        {confirm ? (
          <>
            <Button variant="danger" disabled={busy} onClick={() => void submit()}>
              {revoke ? "Подтвердить отзыв" : "Подтвердить замену"}
            </Button>
            <Button disabled={busy} onClick={reset}>Отмена</Button>
          </>
        ) : (
          <>
            {status.enabled && (
              <Button variant={status.expires_at ? "secondary" : "primary"} disabled={busy}
                onClick={() => status.expires_at ? setConfirm("replace") : void submit()}>
                <KeyRound size={16} />{status.expires_at ? "Заменить токен" : "Создать токен"}
              </Button>
            )}
            {status.expires_at && <Button variant="ghost" disabled={busy} onClick={() => setConfirm("revoke")}>Отозвать токен</Button>}
          </>
        )}
      </div>
    </>
  );
}

function CopyValue({ label, value }: { label: string; value: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("failed");
    }
  }

  return (
    <div className="mcp-value">
      <div>
        <strong>{label}</strong>
        <code>{value}</code>
      </div>
      <Button compact aria-label={`Копировать ${label[0].toLowerCase()}${label.slice(1)}`}
        onBlur={() => setState("idle")} onClick={() => void copy()}>
        {state === "copied" ? <Check size={15} /> : <Copy size={15} />}
        <span aria-live="polite">{state === "copied" ? "Скопировано" : "Копировать"}</span>
      </Button>
      {state === "failed" && <p role="alert">Не удалось скопировать. Выделите значение и скопируйте вручную.</p>}
    </div>
  );
}
