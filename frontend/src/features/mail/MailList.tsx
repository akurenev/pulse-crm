import { Archive, ChevronDown, FileText, Inbox, Mail, Paperclip, RefreshCw, Search, Send, ShieldAlert, Star, Trash2 } from "lucide-react";
import { useRef } from "react";
import type { ReactNode } from "react";

import { Button } from "../../components/Button";
import type { MailAccount, MailFolder, MailMessage } from "../../types/mail";
import { mailStatusLabels, messageDate } from "./helpers";
import { MailAvatar } from "./MailAvatar";

const folderIcons = { inbox: Inbox, sent: Send, outbox: Send, drafts: FileText, trash: Trash2, archive: Archive, spam: ShieldAlert, custom: Mail };
const filters = { all: "Все", unread: "Непрочитанные", starred: "Со звездой" };
export type MailFilter = keyof typeof filters;

interface FoldersProps {
  account: MailAccount;
  folders: MailFolder[];
  folderId?: string;
  onFolder: (id: string) => void;
}

export function MailFolders({ account, folders, folderId, onFolder }: FoldersProps) {
  const sync = account.last_synced_at && new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  }).format(new Date(account.last_synced_at));
  return <aside className="mail-folders" aria-label="Папки почты">
    {folders.map((folder) => {
      const Icon = folderIcons[folder.kind] ?? Mail;
      return <button key={folder.id} className="mail-folder" aria-pressed={folderId === folder.id}
        onClick={() => onFolder(folder.id)} title={folder.display_name}>
        <Icon size={17} /><span>{folder.display_name}</span>
        {folder.unread_count > 0 && <b aria-label={`Непрочитанных: ${folder.unread_count}`}>{folder.unread_count}</b>}
      </button>;
    })}
    <button className="mail-folder" aria-pressed={!folderId} onClick={() => onFolder("")}><Mail size={17} /><span>Все письма</span></button>
    <div className="mail-sync-time"><RefreshCw size={15} /><span>{sync ? <>Синхронизация<br />{sync}</> : "Ещё не синхронизирован"}</span></div>
  </aside>;
}

interface ListProps extends FoldersProps {
  filter: MailFilter;
  search: string;
  onFilter: (filter: MailFilter) => void;
  onSearch: (value: string) => void;
  onReset: () => void;
  messages: MailMessage[];
  selectedId?: string;
  onOpen: (message: MailMessage) => void;
  onStar: (message: MailMessage) => void;
  pending: boolean;
  loading: boolean;
  children: ReactNode;
}

export function MailList({ account, folders, folderId, onFolder, filter, search, onFilter, onSearch, onReset,
  messages, selectedId, onOpen, onStar, pending, loading, children }: ListProps) {
  const input = useRef<HTMLInputElement>(null);
  const filtered = !!search || filter !== "all";
  return <div className="mail-list">
    <label className="mail-mobile-folder">
      <select aria-label="Папка" value={folderId ?? ""} onChange={(event) => onFolder(event.target.value)}>
        {folders.map((folder) => <option key={folder.id} value={folder.id}>
          {folder.display_name}{folder.unread_count > 0 ? ` (${folder.unread_count})` : ""}
        </option>)}
        <option value="">Все письма</option>
      </select><ChevronDown size={16} />
    </label>
    <label className="mail-search">
      <Search size={17} />
      <input ref={input} type="search" aria-label="Поиск по почте" placeholder="Поиск по почте" maxLength={200}
        value={search} onChange={(event) => onSearch(event.target.value)} />
    </label>
    <div className="mail-filters" role="group" aria-label="Фильтр писем">
      {(Object.keys(filters) as MailFilter[]).map((key) => <button key={key} aria-pressed={filter === key}
        onClick={() => onFilter(key)}>{filters[key]}</button>)}
    </div>
    <div className="mail-message-list" role="region" aria-label="Список писем" key={JSON.stringify([account.id, folderId, filter, search])}>
      {loading && !messages.length ? <div className="mail-empty" role="status">Загружаем письма…</div> : messages.length ? messages.map((message) => {
        const outbound = message.direction === "outbound";
        const sender = outbound ? message.to_addresses.join(", ") || "не указан" : message.from_name || message.from_address;
        const subject = message.subject || "Без темы";
        const date = messageDate(message);
        return <div key={message.id} className={`mail-row${selectedId === message.id ? " mail-row--selected" : ""}${message.is_read ? "" : " mail-row--unread"}`}>
          <button className="mail-row__open" aria-current={selectedId === message.id ? "true" : undefined} onClick={() => onOpen(message)}>
            <MailAvatar name={sender} />
            <span className="mail-row__summary">
              <span className="mail-row__top">
                {!message.is_read && <span className="mail-unread-dot"><span className="sr-only">Непрочитано</span></span>}
                <strong>{outbound ? `Кому: ${sender}` : sender}</strong>
                <time title={date}>{date.split(",")[0]}</time>
              </span>
              <span className="mail-row__subject"><span>{subject}</span>
                {message.attachments.length > 0 && <Paperclip size={14} aria-label="Есть вложения" />}
              </span>
              <span className="mail-row__preview" aria-hidden="true">{message.body_text.slice(0, 160) || mailStatusLabels[message.status]}</span>
              {message.status !== "received" && <small className={`mail-message-status mail-message-status--${message.status}`}>{mailStatusLabels[message.status]}</small>}
            </span>
          </button>
          <button className="mail-row__star" aria-label={`Звезда письма «${subject}»`} aria-pressed={message.is_starred}
            title={message.is_starred ? "Убрать звезду" : "Отметить звездой"} disabled={pending} onClick={() => onStar(message)}>
            <Star size={16} className={message.is_starred ? "mail-starred" : ""} />
          </button>
        </div>;
      }) : <div className="mail-empty">
        <Inbox size={27} /><p>{filtered ? "Писем по этим условиям нет" : "В папке пока нет писем"}</p>
        {filtered ? <Button compact onClick={() => { onReset(); input.current?.focus(); }}>Сбросить поиск и фильтр</Button>
          : <small>Нажмите «Обновить», чтобы загрузить почту</small>}
      </div>}
      {children}
    </div>
  </div>;
}
