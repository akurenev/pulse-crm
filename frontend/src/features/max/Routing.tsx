import * as Dialog from "@radix-ui/react-dialog";
import { Link2, Plus, ShieldCheck, TicketPlus, X } from "lucide-react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";

import { Button } from "../../components/Button";
import { useCrm } from "../../state/crm-store";
import type { ApiContact, ApiDeal } from "../../types/api";
import { change, errorText, messageText, priorities, queryPath, time, useAction, usePages, useQueues, useSearchValue, type Message, type RouteResult, type Topic } from "./model";

export function Modal({ title, subtitle, children, close, busy }: { title: string; subtitle: string; children: ReactNode; close: () => void; busy?: boolean }) {
  return <Dialog.Root open onOpenChange={(open) => { if (!open && !busy) close(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-content mx-modal">
        <header className="dialog-header"><div>
          <Dialog.Title>{title}</Dialog.Title>
          <Dialog.Description>{subtitle}</Dialog.Description>
        </div><Dialog.Close className="icon-button" disabled={busy} aria-label="Закрыть"><X size={18} /></Dialog.Close></header>
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

export function DealPicker({ contact, selected, onChange }: { contact?: string | null; selected: string; onChange: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const [unlinked, setUnlinked] = useState(false);
  const search = useSearchValue(query);
  const { pipelines } = useCrm();
  const byContact = contact && !unlinked;
  const list = usePages<ApiDeal>(queryPath(byContact ? "/contacts/" + contact + "/deals" : "/deals", {
    search: byContact ? "" : search, without_contacts: contact && unlinked ? "true" : "", limit: "100",
  }));
  const deals = list.items.filter((d) => {
    if (contact && unlinked && d.contact_ids.length !== 0) return false;
    const stage = pipelines.flatMap((p) => p.stages).find((s) => s.id === d.stage_id);
    return (!stage?.stageType || stage.stageType === "open") && (!byContact || d.title.toLowerCase().includes(search.toLowerCase()));
  });
  const selectionMissing = selected && !deals.some((deal) => deal.id === selected);
  useEffect(() => {
    if (selectionMissing) onChange("");
  }, [selectionMissing, onChange]);
  return <div className="mx-stack">
    {contact && <div className="mx-tabs">
      <button type="button" aria-pressed={!unlinked} onClick={() => setUnlinked(false)}>Сделки контакта</button>
      <button type="button" aria-pressed={unlinked} onClick={() => setUnlinked(true)}>Без контактов</button>
    </div>}
    <label className="field"><span>{byContact ? "Открытые сделки контакта" : contact ? "Открытые сделки без контактов" : "Доступные сделки"}</span>
      <input type="search" maxLength={200} value={query} onChange={(e) => { setQuery(e.target.value); onChange(""); }} placeholder="Название сделки" /></label>
    {contact && unlinked && <small>При привязке CRM добавит этот контакт в выбранную сделку.</small>}
    <div className="mx-options">
      {list.isError ? <p role="alert">{errorText(list.error)}</p> : deals.map((d) => {
        const pipeline = pipelines.find((p) => p.stages.some((s) => s.id === d.stage_id));
        return <label key={d.id}><input type="radio" name="deal_id" required checked={selected === d.id} value={d.id} onChange={() => onChange(d.id)} />
          <span><strong>{d.title}</strong><small>{pipeline?.name} · {pipeline?.stages.find((s) => s.id === d.stage_id)?.name}</small></span>
          <b>{Number(d.amount || 0).toLocaleString("ru-RU")} {d.currency === "RUB" ? "₽" : d.currency}</b></label>;
      })}
      {!deals.length && !list.isError && <small>{list.isLoading ? "Поиск…" : "Подходящих сделок нет"}</small>}
      {list.hasNextPage && <Button compact type="button" onClick={() => void list.fetchNextPage()}>Показать ещё</Button>}
    </div>
  </div>;
}

function ContactPicker({ selected, onChange }: { selected: string; onChange: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const search = useSearchValue(query);
  const contacts = usePages<ApiContact>(queryPath("/contacts", { search, limit: "20" }), search.length >= 2);
  return <div className="mx-stack">
    <label className="field">Найти контакт<input type="search" placeholder="Имя, телефон или email" value={query} onChange={(e) => { setQuery(e.target.value); onChange(""); }} /></label>
    {search.length >= 2 && <div className="mx-options">
      {contacts.items.map((c) => <label key={c.id}>
        <input type="radio" name="contact_id" checked={selected === c.id} onChange={() => onChange(c.id)} />
        <span>{c.first_name} {c.last_name}<small>{c.primary_phone ?? c.primary_email}</small></span>
      </label>)}
      {!contacts.isLoading && !contacts.items.length && <small>Контакты не найдены</small>}
      {contacts.hasNextPage && <Button type="button" compact onClick={() => void contacts.fetchNextPage()}>Ещё контакты</Button>}
    </div>}
    {!selected && <label className="field">Или создать контакт<input name="new_contact_name" maxLength={160} placeholder="Имя нового клиента" /></label>}
  </div>;
}

function NewTicketFields({ queueId }: { queueId?: string | null }) {
  const queues = useQueues();
  const options = queues.data?.items.filter((q) => !queueId || q.id === queueId);
  return <>
    <label className="field">Тема заявки<input name="ticket_title" maxLength={200} required /></label>
    <div className="mx-grid">
      <label className="field">Очередь<select required name="queue_id">{options?.map((q) => <option key={q.id} value={q.id}>{q.name}</option>)}</select></label>
      <label className="field">Приоритет<select name="priority" defaultValue="normal">{Object.entries(priorities).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
    </div>
    {!queues.isLoading && !options?.length && <p role="alert">{queues.error ? errorText(queues.error) : "Нет доступных очередей. Обратитесь к администратору."}</p>}
  </>;
}

export type RouteMode = "deal" | "create" | "ticket" | "split";

export function Routing({ topic, mode: initial, close, done }: { topic: Topic; mode: RouteMode; close: () => void; done: (r: RouteResult) => void }) {
  const [mode, setMode] = useState(initial);
  const [version] = useState(topic.version);
  const [contact, setContact] = useState(topic.contact_id ?? "");
  const [deal, setDeal] = useState("");
  const [selection, setSelection] = useState<string[]>([]);
  const history = usePages<Message>("/topics/" + topic.id + "/messages");
  const action = useAction();
  const ticket = mode === "ticket" || mode === "split";
  const split = mode === "split";
  const changed = version !== topic.version;
  const disabled = changed || action.busy || !history.items.length || history.isError || (split && !selection.length) || (mode === "deal" && !deal);

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    if (disabled) return;
    const fields = {
      expected_version: version,
      ...(!topic.contact_id && contact && { contact_id: contact }),
      ...(data.get("new_contact_name") && { new_contact_name: String(data.get("new_contact_name")).trim() }),
      ...(mode === "deal" && { deal_id: deal }),
      ...(mode === "create" && { new_deal_title: String(data.get("new_deal_title")).trim() }),
      ...(ticket && { ticket_title: String(data.get("ticket_title")).trim(), queue_id: data.get("queue_id"), priority: data.get("priority") }),
      ...(split && { link_deal: data.has("link_deal"), message_ids: selection }),
    };
    void action.run(async () => {
      const result = await change<RouteResult>("/topics/" + topic.id + (split ? "/split-to-ticket" : "/resolve"), fields);
      window.dispatchEvent(new Event("pulse:refresh"));
      done(result);
    });
  }
  return <Modal title={ticket ? "Новая заявка в поддержку" : mode === "deal" ? "Привязать диалог к сделке" : "Создать сделку"}
    subtitle={topic.display_name + " · MAX · " + (split ? "Выберите сообщения для переноса" : "Вся выбранная тема")} close={close} busy={action.busy}>
    <form className="mx-stack" onSubmit={submit}>
      {!topic.contact_id && !split && <ContactPicker selected={contact} onChange={(v) => { setContact(v); setDeal(""); }} />}
      {mode === "deal" && <>
        <DealPicker key={contact} contact={contact} selected={deal} onChange={setDeal} />
        <button className="mx-row mx-link" type="button" onClick={() => setMode("create")}><Plus size={15} /> Создать другую сделку</button>
      </>}
      {mode === "create" && <label className="field">Название сделки<input required maxLength={200} name="new_deal_title" /></label>}
      {split && <div className="mx-options">
        {history.hasNextPage && <Button type="button" compact onClick={() => void history.fetchNextPage()}>Предыдущие сообщения</Button>}
        {history.items.filter((m) => !m.bot && m.status === "received" && m.direction === "inbound").map((m) => <label key={m.id}>
          <input type="checkbox" disabled={selection.length >= 100 && !selection.includes(m.id)} checked={selection.includes(m.id)} onChange={(e) => setSelection(e.target.checked ? [...selection, m.id] : selection.filter((v) => v !== m.id))} />
          <span><strong>{messageText(m)}</strong><small>{m.direction === "inbound" ? "Клиент" : "Сотрудник"} · {m.media[0]?.corrected_text || m.media[0]?.transcript || (m.media.length ? "Вложения " + m.media.length : "Сообщение")}</small></span>
          <small>{time(m.received_at ?? m.sent_at ?? m.created_at)}</small>
        </label>)}
      </div>}
      {selection.length >= 100 && <p role="status">Можно передать до 100 сообщений за один раз.</p>}
      {ticket && <NewTicketFields queueId={topic.queue_id} />}
      {split && topic.deal_id && <label className="mx-row"><input type="checkbox" name="link_deal" defaultChecked /> Связать заявку со сделкой «{topic.deal_title}»</label>}
      <p className="mx-info"><ShieldCheck size={16} />{split ? "Выбранные сообщения и вложения перейдут в поддержку. В сделке останется отметка о передаче." : "Сотрудники с доступом к " + (ticket ? "заявке" : "сделке") + " увидят эту тему вместе с вложениями и расшифровками. Доступ к другим темам не изменится."}</p>
      {changed && <p role="alert">Диалог изменился. Откройте форму заново и проверьте сообщения.</p>}
      {(action.error || history.error) && <p role="alert">{action.error || errorText(history.error)}</p>}
      <div className="dialog-actions">
        <Button type="button" disabled={action.busy} onClick={close}>Отмена</Button>
        <Button variant="primary" type="submit" disabled={disabled}>{ticket ? <TicketPlus size={16} /> : <Link2 size={16} />}{split ? "Создать и передать" : ticket ? "Создать заявку" : mode === "deal" ? "Привязать к сделке" : "Создать сделку"}</Button>
      </div>
    </form>
  </Modal>;
}
