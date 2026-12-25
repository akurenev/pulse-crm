import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";

import { BrandMark } from "../components/BrandMark";
import { Button } from "../components/Button";
import { ApiError, api, remoteEnabled } from "../lib/api";
import { useAuth } from "../state/auth-store";
import { McpRecordPermission } from "./McpRecordPermission";
import "./McpConsentPage.css";

const consentPath = "/admin/integrations/mcp/consent";
const invalidRequest = "Запрос недействителен или его срок истёк. Начните подключение заново в сервисе ИИ.";
const ownerRequired = "Доступ к данным через MCP может разрешить только владелец рабочего пространства.";

interface ConsentRequest {
  request_id: string;
  client_host: string;
  records_available: boolean;
  reports_available: boolean;
}

export default function McpConsentPage() {
  const { session } = useAuth();
  const location = useLocation();
  if (location.search || location.hash) return <Navigate to="/mcp/consent" replace />;
  return (
    <main className="mcp-consent">
      <section aria-labelledby="mcp-consent-title">
        <BrandMark />
        <h1 id="mcp-consent-title">Доступ к данным CRM</h1>
        {session?.user.role !== "owner" ? (
          <Notice message={ownerRequired} />
        ) : !remoteEnabled ? (
          <Notice message="Для подключения ИИ войдите в рабочую версию Pulse CRM." />
        ) : (
          <ConsentDetails owner={`${session.workspace.id}:${session.user.id}`} workspace={session.workspace.name} />
        )}
      </section>
    </main>
  );
}

function Notice({ message }: { message: string }) {
  return (
    <>
      <p role="alert">{message}</p>
      <Link className="button" to="/" replace>Вернуться в CRM</Link>
    </>
  );
}

function ConsentDetails({ owner, workspace }: { owner: string; workspace: string }) {
  const query = useQuery({
    queryKey: ["mcp-consent", owner],
    queryFn: () => api.get<ConsentRequest>(consentPath),
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  if (query.isPending) return <p role="status">Проверяем запрос…</p>;
  if (query.isError) {
    if (query.error instanceof ApiError) {
      if (query.error.status === 400) return <Notice message={invalidRequest} />;
      if (query.error.status === 403) return <Notice message={ownerRequired} />;
    }
    return (
      <>
        <p role="alert">Не удалось загрузить запрос на подключение.</p>
        <Button onClick={() => void query.refetch()}>Повторить</Button>
      </>
    );
  }
  const request = query.data;
  if (!request.reports_available && !request.records_available) return <Notice message={invalidRequest} />;
  return <Decision key={request.request_id} request={request} workspace={workspace} />;
}

function Decision({ request, workspace }: { request: ConsentRequest; workspace: string }) {
  const [records, setRecords] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const canApprove = request.reports_available || records;

  async function decide(approve: boolean) {
    if (pending || (approve && !canApprove)) return;
    setPending(true);
    try {
      const { redirect_uri } = await api.post<{ redirect_uri: string }>(consentPath, {
        request_id: request.request_id,
        approve,
        records_read: approve && records,
      });
      const target = new URL(redirect_uri);
      if (target.protocol !== "https:" || target.hostname !== request.client_host ||
          target.username || target.password || target.hash) {
        setError("Не удалось проверить адрес возврата. Проверьте подключения в настройках CRM.");
        return;
      }
      window.location.replace(target.href);
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 400 ? invalidRequest
        : "Не удалось завершить подключение. Проверьте доступ в настройках CRM и начните подключение заново.");
    }
  }

  if (error) return <Notice message={error} />;
  return (
    <>
      <dl>
        <div><dt>Клиент</dt><dd><bdi>{request.client_host}</bdi></dd></div>
        <div><dt>Рабочее пространство</dt><dd><bdi>{workspace}</bdi></dd></div>
      </dl>
      <p>Проверьте домен клиента. Разрешайте подключение, только если вы сами начали его в этом сервисе.</p>
      {request.reports_available && <strong>Чтение сводок о продажах, задачах и повторных покупках</strong>}
      {request.records_available && (
        <McpRecordPermission checked={records} disabled={pending} onChange={setRecords} />
      )}
      {!request.reports_available && <p>Клиент запросил только карточки. Чтобы разрешить доступ, отметьте пункт выше.</p>}
      <p>Срок доступа — до 30 дней. Изменять данные нельзя. Отозвать доступ можно в разделе «Настройки → Интеграции».</p>
      <div className="mcp-consent__actions">
        <Button disabled={pending} onClick={() => void decide(false)}>Отказать</Button>
        <Button variant="primary" disabled={pending || !canApprove} onClick={() => void decide(true)}>
          {records || !request.reports_available ? "Разрешить доступ" : "Разрешить только сводки"}
        </Button>
      </div>
    </>
  );
}
