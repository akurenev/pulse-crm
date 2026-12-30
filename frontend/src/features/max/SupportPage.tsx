import { Building2, UserRound, ArrowDownUp, ChevronLeft, ChevronRight, CircleCheck, Clock3, ListFilter, Pencil, Plus, Search, UserPlus, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { Button } from "../../components/Button";
import { safeEntityId } from "../../lib/deep-links";
import { useAuth } from "../../state/auth-store";
import { change, errorText, priorities, queryPath, statuses, time, useAction, useMax, usePages, useQueues, useSearchValue, useSummary, type Ticket, type Topic } from "./model";
import { DealPicker, Modal, Routing } from "./Routing";
import { AnalyticsLink, SupportAnalytics } from "./SupportAnalytics";
import { Thread } from "./Thread";
import { UnreadBadge, UnreadFilter } from "./Unread";

const filters = { open: "Открытые", unassigned: "Без исполнителя", mine: "Мои", waiting: "Ждём клиента", resolved: "Решённые", closed: "Закрытые" };
type Editor = "resolve" | "close" | "deal" | "assign" | "title";

function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 30000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

function Due({ ticket, now, zone, full }: { ticket: Ticket; now: number; zone?: string; full?: boolean }) {
  const due = ticket.first_response_due_at;
  const remaining = Math.ceil((Date.parse(due) - now) / 60000);
  const formatted = (value: string) => time(value, zone);
  const text = ticket.first_response_at ? "Отвечено в " + formatted(ticket.first_response_at)
    : ticket.status === "closed" ? "Закрыта без ответа" : remaining <= 0 ? "Просрочен на " + Math.max(1, -remaining) + " мин"
    : full ? "Первый ответ до " + formatted(due) : remaining <= 30 ? "Осталось " + remaining + " мин" : "До " + formatted(due);
  const tone = ticket.first_response_at ? "green" : remaining <= 0 ? "red" : remaining <= 30 ? "amber" : "blue";
  return <span className={"mx-due mx-" + tone} title={new Date(due).toLocaleString("ru-RU", { timeZone: zone })}>
    {ticket.first_response_at ? <CircleCheck size={15}/> : <Clock3 size={15} />} {text}
  </span>;
}

function TicketEditor({ ticket, mode, close }: { ticket: Ticket; mode: Editor; close: () => void }) {
  const [deal, setDeal] = useState("");
  const [unlink, setUnlink] = useState(false);
  const [version] = useState(ticket.version);
  const [queueId, setQueue] = useState(ticket.queue_id);
  const clientKey = useRef("");
  const queues = useQueues();
  const action = useAction();
  const stale = ticket.version !== version;
  const labels = { resolve: "Решить заявку", close: "Закрыть заявку", assign: "Передать заявку", deal: "Связать со сделкой", title: "Изменить тему" };
  const queueChanged = queueId !== ticket.queue_id;
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    void action.run(async () => {
      const path = "/tickets/" + ticket.id;
      if (mode === "resolve") {
        await change(path + "/resolve", { expected_version: version, client_key: clientKey.current ||= crypto.randomUUID(), body: data.get("body"), result: data.get("result") });
      } else {
        const fields = {
          expected_version: version,
          ...(mode === "close" && { status: "closed", reason: data.get("reason") }),
          ...(mode === "title" && { title: data.get("title") }),
          ...(mode === "deal" && { deal_id: unlink ? null : deal }),
          ...(mode === "assign" && (queueChanged ? { queue_id: queueId, assignee_id: null } : { assignee_id: data.get("assignee_id") || null })),
        };
        await change(path, fields, "patch");
      }
      close();
    });
  }
  return <Modal title={labels[mode] + " №" + ticket.number} subtitle={ticket.title + " · " + ticket.display_name} close={close} busy={action.busy}>
    <form className="mx-stack" onSubmit={submit} onChange={() => { clientKey.current = ""; }}>
      {mode === "resolve" && <>
        <label className="field">Ответ клиенту в MAX<textarea required maxLength={3900} name="body" rows={5} /></label>
        <label className="field">Результат для команды<input name="result" required maxLength={200} /></label>
        <div className="mx-info">Статус изменится после подтверждения отправки в MAX. Клиент сможет подтвердить решение или вернуть заявку в работу.</div>
      </>}
      {mode === "close" && <label className="field">Причина закрытия<textarea name="reason" required rows={3} maxLength={240} /></label>}
      {mode === "deal" && <>
        {ticket.deal_id && <label className="mx-row"><input type="checkbox" checked={unlink} onChange={(e) => setUnlink(e.target.checked)} /> Убрать связь со сделкой «{ticket.deal_title}»</label>}
        {!unlink && <DealPicker contact={ticket.contact_id} selected={deal} onChange={setDeal} />}
        <p className="mx-info">{unlink ? "Заявка и переписка сохранятся в поддержке." : "Связь со сделкой не открывает доступ к другим диалогам."}</p>
      </>}
      {mode === "title" && <label className="field">Тема заявки<input name="title" defaultValue={ticket.title} required maxLength={200} /></label>}
      {mode === "assign" && <>
        <label className="field">Очередь<select value={queueId} onChange={(e) => setQueue(e.target.value)}>
          <option value={ticket.queue_id}>{ticket.queue_name}</option>
          {queues.data?.items.filter((q) => q.can_manage && q.id !== ticket.queue_id).map((q) => <option key={q.id} value={q.id}>{q.name}</option>)}
        </select></label>
        {queueChanged ? <p className="mx-alert">После передачи исполнитель будет снят. Доступ к переписке определит новая очередь.</p>
          : <label className="field">Исполнитель<select name="assignee_id" defaultValue={ticket.assignee_id ?? ""}>
            <option value="">Не назначен</option>
            {ticket.members.map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}
          </select></label>}
      </>}
      {stale && <p role="alert">Заявка изменилась. Откройте форму заново.</p>}
      {action.error && <p role="alert">{action.error}</p>}
      <div className="dialog-actions"><Button type="button" onClick={close} disabled={action.busy}>Отмена</Button>
        <Button variant="primary" type="submit" disabled={action.busy || stale || (mode === "deal" && !deal && !unlink)}>{mode === "resolve" ? "Отправить и решить" : mode === "close" ? "Закрыть заявку" : "Сохранить"}</Button></div>
    </form>
  </Modal>;
}

function Detail({ id }: { id: string }) {
  const detail = useMax<Ticket>("/tickets/" + id);
  const ticket = detail.data;
  const restricted = ticket?.can_claim && !ticket.can_manage;
  const topic = useMax<Topic>("/topics/" + ticket?.topic_id, !!ticket && !detail.isError && !restricted);
  const [editor, edit] = useState<Editor>();
  const [side, setSide] = useState(false);
  const { session } = useAuth();
  const now = useNow();
  const action = useAction();
  const back = <Link className="mx-link mx-row" to="/support"><ChevronLeft size={17} />Заявки</Link>;
  if (detail.isError || !ticket) return <div className="mx-empty">{back}{detail.isError ? errorText(detail.error) : "Загрузка…"}</div>;
  const patch = (fields: object) => action.run(async () => { await change("/tickets/" + id, { expected_version: ticket.version, ...fields }, "patch"); });
  const manage = ticket.can_manage && ticket.status !== "closed";
  const canSolve = ticket.can_reply && topic.data?.can_reply && !topic.isError;
  return <div className="page mx-page">
    <header className="mx-row mx-ticket-head">{back}<span>№{ticket.number}</span>
      <div className="mx-row">
        {manage && <Button compact onClick={() => edit("assign")}><UserPlus size={16} /> Передать</Button>}
        {ticket.can_claim && <Button compact variant="primary" disabled={action.busy} onClick={() => void action.run(async () => {
          await change("/tickets/" + id + "/claim", { expected_version: ticket.version });
        })}>Взять в работу</Button>}
        {canSolve && ticket.status !== "resolved" && <Button compact variant="primary" onClick={() => edit("resolve")}><CircleCheck size={15} /> Решить</Button>}
        <button className="mx-narrow" aria-label="Параметры заявки" aria-expanded={side} onClick={() => setSide(!side)}><ListFilter size={20} /></button>
      </div>
    </header>
    {action.error && <p role="alert">{action.error}</p>}
    <div className="mx-panel mx-ticket">
      <section className="mx-chat">
        <header className="mx-chat-head"><div><h1>{ticket.title}</h1><small>{ticket.display_name} · MAX · Заявка №{ticket.number}</small></div>
          <span className={"mx-chip mx-" + ticket.status}>{statuses[ticket.status]}</span>
          {manage && <button aria-label="Изменить тему" onClick={() => edit("title")}><Pencil size={15} /></button>}
        </header>
        {restricted ? <p className="mx-empty">Возьмите заявку, чтобы открыть переписку.</p> : topic.isError ? <p className="mx-empty">{errorText(topic.error)}</p> : topic.data && <Thread topic={topic.data} ticket={ticket} key={ticket.id} />}
      </section>
      <aside className={"mx-side" + (side ? " mx-side-open" : "")}>
        <div className="mx-row"><h2>Параметры заявки</h2><button className="mx-narrow" aria-label="Закрыть параметры" onClick={() => setSide(false)}><X size={19} /></button></div>
        <Due ticket={ticket} zone={session?.workspace.timezone} now={now} full />
        <label className="field">Очередь<button disabled={!manage} className="mx-control" onClick={() => edit("assign")}>{ticket.queue_name}</button></label>
        <label className="field">Исполнитель<button disabled={!manage} className="mx-control" onClick={() => edit("assign")}>{ticket.assignee_name ?? "Не назначен"}</button></label>
        <label className="field">Статус<select value={ticket.status} disabled={action.busy || !(ticket.can_reply || manage)}
          onChange={(e) => { if (e.target.value === "closed") edit("close"); else if (e.target.value === "resolved") edit("resolve"); else void patch({ status: e.target.value }); }}>
          {Object.entries(statuses).filter(([key]) => key === ticket.status || (key === "in_progress" && ticket.assignee_id)
            || (key === "waiting" && ticket.can_reply && ticket.first_response_at)
            || (key === "resolved" && canSolve) || (key === "closed" && manage)).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></label>
        <label className="field">Приоритет<select disabled={action.busy || !manage} value={ticket.priority} onChange={(e) => void patch({ priority: e.target.value })}>
          {Object.entries(priorities).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></label>
        <h3>Связи</h3>
        {ticket.contact_id && <Link className="mx-link mx-row" to={"/contacts?contact=" + ticket.contact_id}><UserRound size={16} />Контакт · {ticket.display_name}</Link>}
        {ticket.deal_id ? <Link className="mx-link mx-row" to={"/deals?deal=" + ticket.deal_id}><Building2 size={16} />Сделка · {ticket.deal_title || "Перейти в сделку"}</Link>
          : <small>Нет доступной связанной сделки</small>}
        {manage && <Button compact onClick={() => edit("deal")}>{ticket.deal_id ? "Изменить связь" : "Связать со сделкой"}</Button>}
      </aside>
    </div>
    {editor && <TicketEditor ticket={ticket} mode={editor} close={() => edit(undefined)} />}
  </div>;
}

function NewTicket({ close, open }: { close: () => void; open: (id: string) => void }) {
  const list = usePages<Topic>("/topics?kind=review");
  const [source, setSource] = useState<Topic>();
  if (source) return <Routing topic={source} mode="ticket" close={close} done={(result) => { close(); if (result.ticket_id) open(result.ticket_id); }} />;
  return <Modal title="Новая заявка" subtitle="Выберите входящий диалог MAX" close={close}>
    {list.isError ? <p role="alert">{errorText(list.error)}</p> : <div className="mx-stack">
      {list.items.map((t) => <button className="mx-control" key={t.id} onClick={() => setSource(t)}><strong>{t.display_name}</strong> · {t.preview}</button>)}
      {list.hasNextPage && <Button compact onClick={() => void list.fetchNextPage()}>Показать ещё</Button>}
      {!list.isLoading && !list.items.length && <p>Нет диалогов на разборе. Заявку можно создать из переписки в сделке.</p>}
      <Link to="/dialogs" className="mx-link">К диалогам</Link>
    </div>}
  </Modal>;
}

function QueueList({ open }: { open: (id: string) => void }) {
  const { session } = useAuth();
  const [tab, setTab] = useState("open");
  const [search, setSearch] = useState("");
  const [priority, setPriority] = useState("");
  const [queue, setQueue] = useState("");
  const [show, setShow] = useState(false);
  const [creation, setCreation] = useState(false);
  const [reverse, setReverse] = useState(false);
  const queues = useQueues();
  const now = useNow();
  const action = useAction();
  const q = useSearchValue(search);
  const summary = useSummary();
  const unread = tab === "unread";
  const scope = ["mine", "unassigned", "unread"].includes(tab) ? tab : "";
  const list = usePages<Ticket>(queryPath("/tickets", {
    q, status: unread ? "all" : scope ? "open" : tab, scope, priority, queue_id: queue, sort: reverse ? "reverse" : "due",
  }));
  const count = list.isLoading || list.isError ? "" : " " + list.items.length + (list.hasNextPage ? "+" : "");
  return <div className="page mx-page">
    <header className="page-header"><h1>Поддержка</h1>
      <div className="mx-row"><button className="mx-filter-toggle" aria-label="Фильтры" aria-expanded={show} onClick={() => setShow(!show)}><ListFilter size={18} /></button>
        {queues.isSuccess && queues.data.items.some(queue => queue.can_manage) && <AnalyticsLink />}
        <Button variant="primary" onClick={() => setCreation(true)}><Plus size={16} /> Новая заявка</Button></div>
    </header>
    <div className={"mx-filters" + (show ? " mx-show" : "")}>
      <div className="mx-inbox-search">
        <label className="mx-search"><Search size={16} /><input type="search" maxLength={120} placeholder="№, тема, клиент" aria-label="Поиск по заявкам" value={search} onChange={(e) => setSearch(e.target.value)} /></label>
        <UnreadFilter count={summary.data?.support_unread} active={unread} toggle={() => setTab(unread ? "open" : "unread")} />
      </div>
      <label className="field"><select aria-label="Очередь" value={queue} onChange={(e) => setQueue(e.target.value)}>
        <option value="">Все очереди</option>{queues.data?.items.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <label className="field"><select aria-label="Приоритет" value={priority} onChange={(e) => setPriority(e.target.value)}>
        <option value="">Все приоритеты</option>{Object.entries(priorities).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select></label>
    </div>
    <div className="mx-panel mx-table">
      <div className="mx-tabs">
        <label className="select-control">
          <select aria-label="Фильтр заявок" value={tab} onChange={(e) => setTab(e.target.value)}>
            {unread && <option value="unread">С непрочитанными{count}</option>}
            {Object.entries(filters).map(([key, label]) => <option key={key} value={key}>{label}{tab === key && count}</option>)}
          </select>
        </label>
        {Object.entries(filters).map(([key, label]) => <button key={key} aria-pressed={tab === key} onClick={() => setTab(key)}>
          {label}{tab === key && count}
        </button>)}
      </div>
      <div className="mx-ticket-row mx-columns"><span>Заявка и клиент</span><span>Статус</span><span>Приоритет</span><span>Исполнитель</span>
        <button className="mx-row" aria-pressed={reverse} onClick={() => setReverse(!reverse)}>Первый ответ <ArrowDownUp size={13} /></button></div>
      {action.error && <p role="alert">{action.error}</p>}
      {list.isError ? <p className="mx-empty" role="alert">{errorText(list.error)}</p> : list.items.map((ticket) => <div className="mx-ticket-row" key={ticket.id}>
        <Link to={"/support?ticket=" + ticket.id} className="mx-ticket-link"><span>№{ticket.number}<UnreadBadge count={ticket.unread} /></span><div><strong>{ticket.title}</strong>
          <small>{ticket.display_name} · MAX · {time(ticket.last_message_at, session?.workspace.timezone)}</small></div></Link>
        <span className={"mx-chip mx-" + ticket.status}>{statuses[ticket.status]}</span>
        <span className={"mx-priority mx-" + ticket.priority}>{priorities[ticket.priority]}</span>
        {ticket.can_claim ? <Button compact disabled={action.busy} onClick={() => void action.run(async () => {
          await change("/tickets/" + ticket.id + "/claim", { expected_version: ticket.version });
          open(ticket.id);
        })}><UserPlus size={14} />Взять</Button> : <span className="mx-owner">{ticket.assignee_id === session?.user.id ? "Вы" : ticket.assignee_name || "Не назначен"}</span>}
        <Due ticket={ticket} now={now} zone={session?.workspace.timezone} />
        <ChevronRight size={16} />
      </div>)}
      {!list.isError && !list.items.length && <div className="mx-empty">{list.isLoading ? "Загрузка…" : unread ? "Непрочитанных сообщений нет" : "Заявок нет"}</div>}
      {list.hasNextPage && <Button compact disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>Показать ещё</Button>}
    </div>
    {creation && <NewTicket close={() => setCreation(false)} open={open} />}
  </div>;
}

export default function SupportPage() {
  const [params, setParams] = useSearchParams();
  const ticket = safeEntityId(params.get("ticket"));
  if (!ticket && params.get("view") === "analytics") return <SupportAnalytics />;
  return ticket ? <Detail key={ticket} id={ticket} /> : <QueueList open={(ticket) => setParams({ ticket })} />;
}
