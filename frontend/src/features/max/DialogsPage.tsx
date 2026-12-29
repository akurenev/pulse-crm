import { ChevronLeft, Headset, Inbox, Link2, Plus, Search, TicketPlus } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { Button } from "../../components/Button";
import { safeEntityId } from "../../lib/deep-links";
import { useAuth } from "../../state/auth-store";
import { errorText, queryPath, time, useMax, usePages, useSearchValue, useSummary, type Topic } from "./model";
import { PublicBotLink } from "./PublicBotLink";
import { Modal, Routing, type RouteMode } from "./Routing";
import { Thread } from "./Thread";
import { UnreadBadge, UnreadFilter } from "./Unread";

function TopicPane({ id, back, select }: { id: string; back: () => void; select: (id: string) => void }) {
  const current = useMax<Topic>("/topics/" + id);
  const [mode, setMode] = useState<RouteMode>();
  const [expanded, setExpanded] = useState(false);
  const topic = current.data;
  if (!topic || current.isError) return <div className="mx-empty">
    <button className="mx-link" onClick={back}>К списку</button>
    {current.isError ? errorText(current.error) : "Загружаем диалог…"}
  </div>;
  return <>
    <section className="mx-chat">
      <header className="mx-chat-head">
        <button aria-label="Назад к диалогам" className="mx-narrow" onClick={back}><ChevronLeft size={20} /></button>
        <div><h2>{topic.display_name}</h2><small>MAX · {topic.connection_name}</small></div>
        <button className="mx-link mx-narrow" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? "Скрыть" : "Связи"}</button>
      </header>
      {topic.kind === "review" && <button className="mx-alert" onClick={() => setExpanded(true)}>
        Выберите сделку или создайте заявку, чтобы ответить клиенту.
      </button>}
      {topic.kind === "support" ? <div className="mx-empty"><Link className="button button--primary" to={"/support?ticket=" + topic.ticket_id}>Открыть заявку №{topic.ticket_number}</Link></div>
        : <Thread topic={topic} key={id} />}
    </section>
    <aside className={"mx-side" + (expanded ? " mx-side-open" : "")}>
      <h2>Связи</h2>
      {topic.contact_id ? <Link className="mx-link" to={"/contacts?contact=" + topic.contact_id}>{topic.contact_name || topic.display_name}<small>Профиль MAX связан</small></Link>
        : <p>Контакт не выбран</p>}
      {topic.deal_id && <Link className="mx-link" to={"/deals?deal=" + topic.deal_id}>{topic.deal_title || "Открыть сделку"}</Link>}
      {topic.kind === "review" && <><h3>Куда направить</h3>
        <Button variant="primary" onClick={() => setMode("deal")}><Link2 size={16} /> Привязать к сделке</Button>
        <Button onClick={() => setMode("create")}><Plus size={16} /> Создать сделку</Button>
        <Button onClick={() => setMode("ticket")}><TicketPlus size={16} /> Создать заявку</Button>
        <small>В выбранную тему попадут сообщения только этого диалога. Другая переписка останется на месте.</small>
      </>}
      {topic.kind === "sale" && topic.can_transfer && <Button onClick={() => setMode("split")}><TicketPlus size={16} /> В поддержку</Button>}
      <button className="mx-narrow mx-link" onClick={() => setExpanded(false)}>К переписке</button>
    </aside>
    {mode && <Routing mode={mode} topic={topic} close={() => setMode(undefined)} done={(r) => {
      setMode(undefined);
      setExpanded(false);
      if (r.topic_id) select(r.topic_id); else back();
    }} />}
  </>;
}

export default function DialogsPage() {
  const [params, setParams] = useSearchParams();
  const selected = safeEntityId(params.get("topic"));
  const [filter, setFilter] = useState(selected ? "all" : "review");
  const [search, setSearch] = useState("");
  const q = useSearchValue(search);
  const summary = useSummary();
  const links = useMax<{ name: string; url: string }[]>("/max/invites/public-links");
  const [sharing, setSharing] = useState(false);
  const canShare = !links.isError && !!links.data?.length;
  const { session } = useAuth();
  const list = usePages<Topic>(queryPath("/topics", {
    kind: filter === "review" ? "review" : "",
    scope: filter === "mine" || filter === "unread" ? filter : "",
    q,
  }));
  // Only an explicitly opened thread can be read, even as the inbox reorders.
  const open = selected;
  const clear = () => setParams({}, { replace: true });
  return <div className="page mx-page">
    <header className="page-header"><h1>Диалоги</h1>
      <div className="mx-row mx-dialog-actions">
        {canShare && <Button onClick={() => setSharing(true)}><Link2 size={16} /> Ссылка на бота</Button>}
        {summary.data?.support && <Link className="button" to="/support"><Headset size={16} /> Поддержка</Link>}
      </div>
    </header>
    {sharing && canShare && <Modal title="Ссылка на бота MAX" subtitle="Отправьте ссылку клиенту, чтобы он начал диалог. Для привязки к заказу используйте приглашение из сделки." close={() => setSharing(false)}>
      <div className="mx-stack">
        {links.data?.map((bot) => <PublicBotLink key={bot.url} name={bot.name} url={bot.url} />)}
      </div>
    </Modal>}
    <div className={"mx-panel mx-dialogs" + (open ? " mx-open" : "")}>
      <section className="mx-index">
        <div className="mx-inbox-search">
          <label className="mx-search"><Search size={16} /><input type="search" maxLength={120} placeholder="Поиск по диалогам" aria-label="Поиск по диалогам" value={search} onChange={(e) => { setSearch(e.target.value); clear(); }} /></label>
          <UnreadFilter count={summary.data?.dialogs_unread} active={filter === "unread"} toggle={() => {
            setFilter(filter === "unread" ? "all" : "unread");
            clear();
          }} />
        </div>
        <div className="mx-tabs">
          {Object.entries({ review: "Разобрать", mine: "Мои", all: "Все" }).map(([key, label]) =>
            <button key={key} aria-pressed={filter === key} onClick={() => { setFilter(key); clear(); }}>{label}{key === "review" ? " " + (summary.data?.review ?? "") : ""}</button>)}
        </div>
        <div className="mx-list">
          {list.isError ? <p role="alert">{errorText(list.error)}</p> : list.items.map((t) => <button className="mx-dialog-row" key={t.id} aria-current={open === t.id} onClick={() => setParams({ topic: t.id })}>
            <span className="mx-avatar">{t.display_name.slice(0, 2).toUpperCase()}</span>
            <span><strong className="mx-ellipsis">{t.display_name}</strong><small className="mx-ellipsis">{t.preview}</small>
              <span className="mx-chip">{t.kind === "sale" ? t.deal_title || "Продажа" : t.kind === "support" ? "Заявка №" + t.ticket_number : t.contact_id ? "Выбрать тему" : "Уточнить контакт"}</span>
            </span>
            <span><small>{time(t.last_message_at, session?.workspace.timezone)}</small><UnreadBadge count={t.unread} /></span>
          </button>)}
          {list.hasNextPage && <Button onClick={() => void list.fetchNextPage()}>Показать ещё</Button>}
          {!list.isError && !list.items.length && <p className="mx-empty">{list.isLoading ? "Загрузка…" : filter === "unread" ? "Непрочитанных сообщений нет" : "Диалогов нет"}</p>}
        </div>
        <footer className="mx-row"><Inbox size={16} /> В очереди разбора · {summary.data?.review ?? "—"}</footer>
      </section>
      {open ? <TopicPane key={open} id={open} back={clear} select={(topic) => { setFilter("all"); setParams({ topic }); }} /> : <div className="mx-empty">Выберите диалог</div>}
    </div>
  </div>;
}
