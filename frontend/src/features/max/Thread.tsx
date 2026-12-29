import { useQueryClient } from "@tanstack/react-query";
import { LockKeyhole, Paperclip, Reply, Send, SquarePen, X, Zap } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import { Button } from "../../components/Button";
import { useAuth } from "../../state/auth-store";
import { change, errorText, messageText, time, useAction, usePages, type Message, type Ticket, type Topic } from "./model";
import { MediaCard } from "./MediaCard";
import { QuickRepliesDialog } from "./QuickReplies";
import "./max.css";

function Delivery({ message, allowed }: { message: Message; allowed: boolean }) {
  const action = useAction();
  const cache = useQueryClient();
  const unknown = message.status === "unknown";
  const [confirmed, setConfirmed] = useState(false);
  if (unknown || message.status === "failed") return <div className="mx-stack">
    <p className="mx-alert">{unknown ? "MAX не подтвердил отправку. Сообщение могло дойти. Проверьте переписку перед повтором." : "Не удалось отправить сообщение."}</p>
    {allowed && !message.bot && <>
      {unknown && <>
        <Button compact disabled={action.busy} onClick={() => void cache.invalidateQueries({ queryKey: ["max", "pages", "/topics/" + message.topic_id + "/messages"] })}>Обновить статус</Button>
        <label className="mx-row"><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} /> Подтверждаю риск повтора</label>
      </>}
      <Button compact disabled={action.busy || (unknown && !confirmed)} onClick={() => void action.run(async () => {
        await change("/messages/" + message.id + "/retry" + (unknown ? "?confirm_unknown=true" : ""), {});
      })}>{unknown ? "Повторить с подтверждением" : "Повторить отправку"}</Button>
    </>}
    {action.error && <p role="alert">{action.error}</p>}
  </div>;
  return <small>{message.status === "sent" ? "Принято MAX" : "Отправляется…"}</small>;
}

function Composer({ topic, ticket, reply, clear, canReply }: { topic: Topic; ticket?: Ticket; reply?: Message; clear: () => void; canReply: boolean }) {
  const [noteSelected, setIsNote] = useState(false);
  const isNote = !canReply || noteSelected;
  const [draft, setDraft] = useState("");
  const [showReplies, setShowReplies] = useState(false);
  const editor = useRef<HTMLTextAreaElement>(null);
  const [note, setNote] = useState("");
  const [file, setFile] = useState<File>();
  const input = useRef<HTMLInputElement>(null);
  const key = useRef("");
  const previousQuote = useRef<string | undefined>(undefined);
  const action = useAction();
  const tooBig = Boolean(file && file.size > 20 * 1024 * 1024);
  const enabled = isNote ? note.trim() : !tooBig && (draft.trim() || file);
  function insertReply(value: string) {
    setDraft(value);
    key.current = "";
    requestAnimationFrame(() => {
      editor.current?.focus();
      editor.current?.setSelectionRange(value.length, value.length);
    });
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!enabled) return;
    void action.run(async () => {
      if (isNote && ticket) {
        await change("/tickets/" + ticket.id + "/notes", { expected_version: ticket.version, body: note.trim() });
        setNote("");
      } else {
        const data = new FormData();
        data.set("body", draft.trim());
        data.set("expected_version", String(topic.version));
        if (previousQuote.current !== reply?.id) key.current = "";
        previousQuote.current = reply?.id;
        data.set("client_key", key.current ||= crypto.randomUUID());
        if (file) data.set("file", file);
        if (reply) data.set("reply_to_id", reply.id);
        await change("/topics/" + topic.id + "/messages", data);
        key.current = "";
        setDraft("");
        setFile(undefined);
        clear();
      }
    });
  }
  return <div className="mx-composer">
    {ticket && <div className="mx-tabs">
      <button disabled={action.busy || !canReply} aria-pressed={!isNote} onClick={() => setIsNote(false)}>Ответ в MAX</button>
      <button disabled={action.busy} aria-pressed={isNote} onClick={() => setIsNote(true)}><LockKeyhole size={14} /> Заметка команды</button>
    </div>}
    <form className={isNote ? "mx-note" : ""} onSubmit={submit}>
      {isNote ? <strong>Клиент не увидит заметку</strong> : <>
        {reply && <div className="mx-row"><span className="mx-ellipsis">Ответ · {messageText(reply)}</span><button type="button" aria-label="Убрать цитату" onClick={() => { key.current = ""; clear(); }}><X size={15} /></button></div>}
        {file && <div className="mx-row"><span className="mx-ellipsis">{file.name}</span><button type="button" aria-label="Убрать файл" onClick={() => { key.current = ""; setFile(undefined); }}><X size={15} /></button></div>}
        {tooBig && <p role="alert">Файл больше 20 МБ</p>}
      </>}
      <textarea ref={editor} disabled={action.busy} rows={ticket ? 2 : 1} maxLength={isNote ? 4000 : 3900}
        placeholder={isNote ? "Написать заметку команде" : ticket ? "Написать в MAX по заявке №" + ticket.number : "Написать сообщение в MAX · " + topic.display_name}
        value={isNote ? note : draft} onChange={(e) => { if (isNote) setNote(e.target.value); else { setDraft(e.target.value); key.current = ""; } }}
        onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) e.currentTarget.form?.requestSubmit(); }} />
      <div className="mx-row mx-composer-actions">
        {!isNote && <>
          <input ref={input} type="file" hidden accept=".jpg,.jpeg,.png,.gif,.webp,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.odt,.ods,.odp,.rtf,.txt,.csv" onChange={(e) => { setFile(e.target.files?.[0]); e.target.value = ""; key.current = ""; }} />
          <button type="button" disabled={action.busy} className="mx-row" aria-label="Прикрепить файл" title="Прикрепить файл до 20 МБ" onClick={() => input.current?.click()}><Paperclip size={17} /><span className="mx-attach-size">До 20 МБ</span></button>
          <button type="button" disabled={action.busy} className="mx-row mx-replies-trigger" aria-label="Быстрые ответы"
            title="Быстрые ответы" aria-haspopup="dialog" onClick={() => setShowReplies(true)}>
            <Zap size={17} /><span className="mx-replies-label">Быстрые ответы</span>
          </button>
        </>}
        <Button compact variant="primary" type="submit" disabled={!enabled || action.busy}>{isNote ? <><SquarePen size={15} /> Сохранить заметку</> : <><Send size={14} /> Отправить</>}</Button>
      </div>
    </form>
    {showReplies && !isNote && <QuickRepliesDialog target={{ topicId: topic.id, draft, insert: insertReply }}
      close={() => setShowReplies(false)} />}
    {action.error && <p role="alert">{action.error}</p>}
  </div>;
}

export function Thread({ topic, ticket, footer }: { topic: Topic; ticket?: Ticket; footer?: ReactNode }) {
  const { session } = useAuth();
  const zone = session?.workspace.timezone;
  const cache = useQueryClient();
  const history = usePages<Message>("/topics/" + topic.id + "/messages");
  const messages = history.items;
  const [quoted, setQuoted] = useState<string>();
  const area = useRef<HTMLDivElement>(null);
  const lastId = messages.at(-1)?.id;
  const acknowledged = useRef<string | undefined>(undefined);
  const allowed = ticket ? ticket.can_reply && topic.can_reply : topic.kind === "sale" && topic.can_reply;
  const canNote = ticket && ticket.status !== "closed" && (ticket.can_reply || ticket.can_manage);
  const pending = messages.some((m) => ["queued", "sending"].includes(m.status) || m.media.some((a) => a.status === "pending" || ["pending", "processing"].includes(a.asr_status)));
  useEffect(() => {
    if (!pending) return;
    const interval = window.setInterval(() => {
      if (!document.hidden) void cache.invalidateQueries({ queryKey: ["max", "pages", "/topics/" + topic.id + "/messages"] });
    }, 7000);
    return () => window.clearInterval(interval);
  }, [cache, pending, topic.id]);
  useEffect(() => {
    if (area.current) area.current.scrollTop = area.current.scrollHeight;
  }, [lastId, ticket?.notes.length]);
  useEffect(() => {
    if (!lastId || !topic.unread || history.isError || history.isFetching) return;
    const acknowledge = () => {
      if (document.hidden || acknowledged.current === lastId) return;
      acknowledged.current = lastId;
      void change("/topics/" + topic.id + "/read", { message_id: lastId })
        .then(() => cache.invalidateQueries({ queryKey: ["max"] }))
        .catch(() => {
          if (acknowledged.current === lastId) acknowledged.current = undefined;
        });
    };
    acknowledge();
    document.addEventListener("visibilitychange", acknowledge);
    return () => document.removeEventListener("visibilitychange", acknowledge);
  }, [lastId, topic.id, topic.unread, history.isError, history.isFetching, cache]);
  if (history.isError) return <p role="alert">{errorText(history.error)} <button onClick={() => void history.refetch()}>Обновить</button></p>;
  const notes = ticket?.notes ?? [];
  const timeline = [...messages, ...notes].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
  return <div className="mx-thread">
    <div className="mx-timeline" ref={area}>
      {history.hasNextPage && <Button compact disabled={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>Предыдущие сообщения</Button>}
      {history.isLoading && <small>Загружаем сообщения…</small>}
      {timeline.map((m) => {
        if ("author_name" in m) return <article key={m.id} className="mx-note"><strong className="mx-row"><LockKeyhole size={14} /> Заметка команды · {m.author_name} · {time(m.created_at, zone)}</strong><p>{m.body}</p></article>;
        const incoming = m.direction === "inbound";
        const original = m.reply_to_id ? messages.find((item) => item.id === m.reply_to_id) : undefined;
        return <article key={m.id} className={incoming ? "mx-message" : "mx-message mx-sent"}>
          <header>{incoming ? "Клиент" : m.bot ? "Бот компании" : "Сотрудник"} · {time(m.received_at ?? m.sent_at ?? m.created_at, zone)}
            {allowed && incoming && <button title="Ответить на сообщение" aria-label="Ответить на сообщение" onClick={() => setQuoted(m.id)}><Reply size={15} /></button>}</header>
          {original && <blockquote className="mx-ellipsis">{messageText(original)}</blockquote>}
          {m.body && <p>{m.body}</p>}
          {m.media.map((file) => <MediaCard key={file.id} media={file} expanded={topic.kind !== "sale"} editable={!ticket || !!canNote} />)}
          {!incoming && <Delivery message={m} allowed={allowed} />}
        </article>;
      })}
      {footer}
    </div>
    {allowed || canNote ? <Composer canReply={allowed} topic={topic} ticket={ticket} reply={messages.find((m) => m.id === quoted)} clear={() => setQuoted(undefined)} />
      : <div className="mx-locked"><LockKeyhole size={15} />{topic.kind === "review" ? "Для ответа подтвердите тему диалога" : ticket?.can_claim ? "Возьмите заявку в работу, чтобы ответить клиенту." : "Переписка доступна только для чтения."}</div>}
  </div>;
}
