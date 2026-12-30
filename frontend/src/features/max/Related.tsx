import { ArrowUpRight, MessageCircle, TicketCheck, TicketPlus } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, remoteEnabled } from "../../lib/api";
import { Button } from "../../components/Button";
import { errorText, queryPath, statuses, useAction, useMax, usePages, type Ticket, type Topic } from "./model";
import { Modal, Routing } from "./Routing";
import { Thread } from "./Thread";

export function ContactTopics({ contactId }: { contactId: string }) {
  const topics = usePages<Topic>(queryPath("/topics", { contact_id: contactId }));
  const tickets = usePages<Ticket>(queryPath("/tickets", { contact_id: contactId, status: "all" }));
  return <>
    {!topics.isError && topics.items.length > 0 && <section className="record-purchases">
      <h3>Диалоги MAX</h3>
      {topics.items.map((t) => <Link className="record-related-row" key={t.id} to={t.ticket_id ? "/support?ticket=" + t.ticket_id : "/dialogs?topic=" + t.id}>
        <span><strong>{t.connection_name} · {t.display_name}</strong><small>{t.deal_title || (t.ticket_number ? "Заявка №" + t.ticket_number : "На разборе")}</small></span>
        <MessageCircle size={16} />
      </Link>)}
      {topics.hasNextPage && <Button compact onClick={() => void topics.fetchNextPage()}>Другие диалоги</Button>}
    </section>}
    {!tickets.isError && tickets.items.length > 0 && <section className="record-purchases">
      <h3>Заявки поддержки</h3>
      {tickets.items.map((t) => <Link className="record-related-row" key={t.id} to={"/support?ticket=" + t.id}>
        <span><strong>№{t.number} · {t.title}</strong><small>{statuses[t.status]} · {t.queue_name}</small></span>
        <ArrowUpRight size={16} /></Link>)}
      {tickets.hasNextPage && <Button compact onClick={() => void tickets.fetchNextPage()}>Другие заявки</Button>}
    </section>}
  </>;
}

function Invite({ dealId }: { dealId: string }) {
  const available = useMax<{ id: string; name: string }[]>("/max/invites/channels?deal_id=" + dealId, remoteEnabled);
  const [open, setOpen] = useState(false);
  const [channel, setChannel] = useState("");
  const [link, setLink] = useState<{ url: string; expires_at: string }>();
  const [status, setStatus] = useState("");
  const action = useAction();
  if (available.isError || !available.data?.length) return null;
  const close = () => { setOpen(false); setLink(undefined); setChannel(""); setStatus(""); };
  return <>
    <Button compact onClick={() => setOpen(true)}>Пригласить в MAX</Button>
    {open && <Modal title="Пригласить в MAX" subtitle="Одноразовая ссылка на 24 часа" close={close} busy={action.busy}>
      <div className="mx-stack">
        <p className="mx-info">Отправьте ссылку клиенту лично. Неизвестный профиль потребуется подтвердить при разборе диалога.</p>
        {link ? <>
          <label className="field">Ссылка до {new Date(link.expires_at).toLocaleString("ru-RU")}<input readOnly value={link.url} onFocus={(e) => e.target.select()} /></label>
          <Button variant="primary" onClick={async () => {
            try { await navigator.clipboard.writeText(link.url); setStatus("Ссылка скопирована"); }
            catch { setStatus("Выделите и скопируйте ссылку вручную"); }
          }}>Скопировать ссылку</Button>
          {status && <p role="status">{status}</p>}
        </> : <>
          <label className="field">Канал MAX<select disabled={action.busy} value={channel || available.data[0].id} onChange={(e) => setChannel(e.target.value)}>
            {available.data.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select></label>
          <Button variant="primary" disabled={action.busy} onClick={() => void action.run(async () => {
            setLink(await api.post("/max/invites", { deal_id: dealId, connection_id: channel || available.data?.[0].id }));
          })}>Создать ссылку</Button>
        </>}
        {action.error && <p role="alert">{action.error}</p>}
      </div>
    </Modal>}
  </>;
}

export function DealTopics({ dealId, legacy, children }: { dealId: string; legacy: boolean; children: ReactNode }) {
  const tabs = usePages<Topic>(queryPath("/topics", { deal_id: dealId, kind: "sale" }));
  const tickets = usePages<Ticket>(queryPath("/tickets", { deal_id: dealId, status: "all" }));
  if (tabs.isLoading) return <p className="mx-empty">Загружаем переписку…</p>;
  if (tabs.isError) return <p className="mx-empty" role="alert">{errorText(tabs.error)} <button onClick={() => void tabs.refetch()}>Повторить</button></p>;
  const topics = tabs.items.filter((t) => t.kind === "sale");
  const linked = !tickets.isError && <>
    {tickets.items.map((t) => <Link className="mx-link mx-row" key={t.id} to={"/support?ticket=" + t.id}><ArrowUpRight size={16} />Открыть заявку №{t.number}</Link>)}
    {tickets.hasNextPage && <Button compact onClick={() => void tickets.fetchNextPage()}>Другие заявки</Button>}
  </>;
  if (!topics.length) return <><Invite dealId={dealId} />{linked}{children}</>;
  return <TopicPicker topics={topics} dealId={dealId} legacy={legacy} linked={linked}
    more={tabs.hasNextPage && <Button compact onClick={() => void tabs.fetchNextPage()}>Другие темы</Button>}>
    {children}
  </TopicPicker>;
}

function TopicPicker({ topics, legacy, dealId, linked, children, more }: {
  topics: Topic[]; legacy: boolean; dealId: string; linked: ReactNode; children: ReactNode; more: ReactNode;
}) {
  // A new message can reorder the inbox. Keep drafts attached to the original topic.
  const [selected, setSelected] = useState(topics[0].id);
  const [transfer, setTransfer] = useState(false);
  const topic = topics.find((t) => t.id === selected);
  return <section className="mx-deal">
    <div className="mx-row">
      <label className="field"><span className="sr-only">Тема переписки</span>
        <select value={selected} onChange={(e) => setSelected(e.target.value)}>
          {!topic && selected !== "legacy" && <option value={selected} disabled>Тема недоступна</option>}
          {topics.map((t) => <option key={t.id} value={t.id}>MAX · {t.display_name} · {t.connection_name}</option>)}
          {legacy && <option value="legacy">Другие каналы</option>}
        </select>
      </label>
      {topic?.can_transfer && <Button compact onClick={() => setTransfer(true)}><TicketPlus size={16} /> В поддержку</Button>}
    </div>
    <Invite dealId={dealId} />
    {more}
    {topic ? <Thread topic={topic} key={topic.id} footer={<>
      {topic.transfer_count > 0 && <div className="mx-row"><TicketCheck size={17} /> Передано сообщений в поддержку · {topic.transfer_count}</div>}
      {linked}
    </>} /> : selected === "legacy" && legacy ? children : <p className="mx-empty">Выберите доступную тему</p>}
    {transfer && topic && <Routing topic={topic} mode="split" close={() => setTransfer(false)} done={() => setTransfer(false)} />}
  </section>;
}
