import { useQuery } from "@tanstack/react-query";
import { ChartColumn, ChevronLeft, CircleCheck, Clock3, Inbox, RefreshCw, Timer } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { Button } from "../../components/Button";
import { api, remoteEnabled } from "../../lib/api";
import { useAuth } from "../../state/auth-store";
import type { SupportDay, SupportReport } from "./analytics";
import { errorText, queryPath, useQueues } from "./model";
import "./support-analytics.css";

export function AnalyticsLink() {
  return <Link className="button mx-analytics-link" aria-label="Аналитика" to="/support?view=analytics">
    <ChartColumn size={16} /><span>Аналитика</span>
  </Link>;
}

const shortDate = (date: string) => date.slice(8) + "." + date.slice(5, 7);

function duration(seconds: number | null) {
  if (seconds === null) return "—";
  if (seconds < 60) return seconds + " с";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return minutes + " мин";
  const hours = Math.floor(minutes / 60);
  return hours + " ч" + (minutes % 60 ? " " + minutes % 60 + " мин" : "");
}

function Trend({ days }: { days: SupportDay[] }) {
  // On the 30-day view show six equal groups with room for touch and keyboard selection.
  const size = days.length > 7 ? 5 : 1;
  const groups = Array.from({ length: Math.ceil(days.length / size) }, (_, index) => {
    const block = days.slice(index * size, (index + 1) * size);
    const label = shortDate(block[0].date);
    return {
      label, range: size > 1 ? label + " – " + shortDate(block[block.length - 1].date) : label,
      opened: block.reduce((sum, day) => sum + day.opened, 0),
      finished: block.reduce((sum, day) => sum + day.finished, 0),
    };
  });
  const [selection, select] = useState<number>();
  const current = selection ?? groups.length - 1;
  const selected = groups[current];
  const max = Math.max(...groups.map(group => Math.max(group.opened, group.finished)));
  return <section className="sa-panel sa-trend">
    <div className="sa-title"><h2>Динамика заявок</h2>{size > 1 && <small>Интервалы по 5 дней</small>}</div>
    {max === 0 ? <p className="mx-empty">За период не поступали и не завершались заявки</p> : <>
      <div className="sa-legend" aria-live="polite">
        <strong>{selected.range}</strong>
        <span>Поступило <b>{selected.opened}</b></span>
        <span>Завершено <b>{selected.finished}</b></span>
      </div>
      <div className="sa-plot">
        {groups.map(({ label, range, opened, finished }, index) =>
          <button key={range} aria-label={range + ", поступило " + opened + ", завершено " + finished}
            aria-pressed={index === current} onClick={() => select(index)}>
            <span className="sa-pair">
              <span style={{ height: 100 * opened / max + "%" }} />
              <span style={{ height: 100 * finished / max + "%" }} />
            </span>
            {label}
          </button>)}
      </div>
    </>}
  </section>;
}

function Report({ data }: { data: SupportReport }) {
  const { daily, agents, evaluated, on_time } = data;
  const opened = daily.reduce((sum, day) => sum + day.opened, 0);
  const finished = daily.reduce((sum, day) => sum + day.finished, 0);
  const active = agents.reduce((sum, agent) => sum + agent.active, 0);
  const waiting = agents.reduce((sum, agent) => sum + agent.waiting, 0);
  const overdue = agents.reduce((sum, agent) => sum + agent.overdue, 0);
  const unassigned = agents.find(agent => !agent.id)?.active ?? 0;
  const range = (daily.length > 1 ? shortDate(daily[0].date) + " – " : "") + shortDate(daily[daily.length - 1].date);
  if (!opened && !finished && !active) {
    return <section className="sa-panel mx-empty"><Inbox size={28} />Нет заявок за период и открытых заявок</section>;
  }
  return <>
    <div className="sa-metrics">
      <div className="sa-panel"><span><Inbox />Поступило</span><strong>{opened}</strong><small>{range}</small></div>
      <div className="sa-panel"><span><CircleCheck />Завершено</span><strong>{finished}</strong><small>Решены или закрыты</small></div>
      <div className="sa-panel"><span><Clock3 />Первый ответ</span><strong>{duration(data.average_seconds)}</strong>
        <small>{data.answered ? "Среднее за период" : "Пока нет ответов"}</small></div>
      <div className="sa-panel"><span><Timer />В срок по SLA</span>
        <strong>{evaluated ? Math.round(100 * on_time / evaluated) + " %" : "—"}</strong>
        <small>{evaluated ? on_time + " из " + evaluated + " в срок" : "Нет данных для расчёта"}</small></div>
    </div>
    <div className="sa-summary">
      <Trend days={daily} key={daily.length} />
      <section className="sa-panel sa-load">
        <h2>Текущая нагрузка</h2>
        <small>Открытые заявки за всё время</small>
        <dl>
          <div><dt>Всего открыто</dt><dd>{active}</dd></div>
          <div><dt>Без исполнителя</dt><dd>{unassigned}</dd></div>
          <div><dt>Ждём клиента</dt><dd>{waiting}</dd></div>
          <div className={overdue ? "sa-late" : ""}><dt>Просрочен первый ответ</dt><dd>{overdue}</dd></div>
        </dl>
      </section>
    </div>
    <section className="sa-panel sa-team">
      <h2>Исполнители</h2>
      <div className="sa-head">
        <span>Исполнитель</span><span>Открыто</span><span>Ждём клиента</span><span>Просрочен ответ</span><span>Завершено за период</span>
      </div>
      {agents.map(agent => <div className="sa-agent" key={agent.id ?? "none"}>
        <strong>{agent.name ?? "Без исполнителя"}</strong>
        <span><small>Открыто</small>{agent.active}</span>
        <span><small>Ждём клиента</small>{agent.waiting}</span>
        <span className={agent.overdue ? "sa-late" : ""}><small>Просрочен ответ</small>{agent.overdue}</span>
        <span><small>Завершено за период</small>{agent.finished}</span>
      </div>)}
    </section>
    <details className="sa-notes">
      <summary>Как считаются показатели</summary>
      <p>Период включает сегодня. Поступление считаем по дате первого обращения, завершение по дате решения или закрытия без решения. Возвращённая в работу заявка снова считается открытой. В отчёте указаны текущие очередь и исполнитель.</p>
      <p>Для поступивших за период заявок считаем среднее время до первого ответа сотрудника. Ответы бота не учитываем. В SLA входят заявки с ответом, просроченные и закрытые без ответа. Если срок ещё не истёк и сотрудник пока не ответил, открытая заявка на процент не влияет. Ответов в расчёте среднего времени за период — {data.answered}.</p>
    </details>
  </>;
}

export function SupportAnalytics() {
  const { session } = useAuth();
  const queues = useQueues();
  const managed = queues.data?.items.filter(queue => queue.can_manage) ?? [];
  const [selection, chooseQueue] = useState("");
  const [days, setDays] = useState("7");
  const queue = managed.some(item => item.id === selection) ? selection : "";
  const path = queryPath("/support/analytics", { days, queue_id: queue });
  const report = useQuery({
    queryKey: ["max", path, session?.workspace.id, session?.user.id, managed.map(item => item.id)],
    queryFn: async ({ signal }) => remoteEnabled
      ? api.get<SupportReport>(path, { signal })
      : (await import("./demoAnalytics")).demoAnalytics(Number(days), queue, session?.workspace.timezone ?? "UTC"),
    enabled: queues.isSuccess && managed.length > 0, retry: false,
  });
  const loading = queues.isFetching || report.isFetching;
  const data = report.data;
  return <div className="page mx-analytics">
    <header>
      <div>
        <Link className="mx-link mx-row" to="/support"><ChevronLeft size={16} />Заявки</Link>
        <h1>Аналитика поддержки</h1>
      </div>
      {queues.isSuccess && managed.length > 0 && <div className="sa-filters">
        <label className="field">Очередь<select value={queue} onChange={e => chooseQueue(e.target.value)}>
          <option value="">Все мои очереди</option>
          {managed.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        <label className="field">Период<select value={days} onChange={e => setDays(e.target.value)}>
          <option value="1">Сегодня</option><option value="7">7 дней</option><option value="30">30 дней</option>
        </select></label>
        <Button aria-label="Обновить отчёт" disabled={loading} onClick={() => void report.refetch()}><RefreshCw size={16} /></Button>
      </div>}
    </header>
    {queues.isError || report.isError ? <div role="alert" className="sa-panel mx-empty">
      {errorText(queues.error ?? report.error)}
      <Button onClick={() => void (queues.isError ? queues.refetch() : report.refetch())}>Повторить</Button>
    </div> : queues.isSuccess && !managed.length ? <div className="sa-panel mx-empty">Аналитика доступна диспетчерам своих очередей.</div>
      : !data || !queues.isSuccess ? <div role="status" className="mx-empty">Загрузка отчёта…</div> : <>
        <small className="sa-time">На {new Date(data.as_of).toLocaleString("ru-RU", { timeZone: data.timezone, dateStyle: "short", timeStyle: "short" })} · {data.timezone}</small>
        <Report data={data} />
      </>}
  </div>;
}
