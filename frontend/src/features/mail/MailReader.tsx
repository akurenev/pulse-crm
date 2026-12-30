import {
  ChevronLeft, ChevronRight, Download, FolderInput, Forward, Link2, Mail, MailOpen,
  Maximize2, Minimize2, Paperclip, Pencil, Reply, ReplyAll, Star, Trash2,
} from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { Link } from "react-router-dom";

import { Button } from "../../components/Button";
import type { MailAccount, MailAttachment, MailFolder, MailMessage } from "../../types/mail";
import { fileSize, mailStatusLabels, messageDate } from "./helpers";
import { MailAvatar } from "./MailAvatar";
import { MailCrmActions } from "./MailCrmActions";

interface Props {
  account: MailAccount;
  message: MailMessage;
  folders: MailFolder[];
  pending: boolean;
  expanded: boolean;
  onExpand: () => void;
  previous?: MailMessage;
  next?: MailMessage;
  onOpen: (message: MailMessage) => void;
  onFlag: (patch: Partial<Pick<MailMessage, "is_starred" | "is_read">>) => void;
  onMove: (folder: string) => void;
  onDeleteDraft: () => void;
  onDownload: (attachment: MailAttachment) => void;
  onCompose: (mode: "reply" | "reply-all" | "forward" | "edit") => void;
  onLink: () => void;
  refresh: () => Promise<void>;
  children: ReactNode;
}

function Tool({ title, ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button type="button" className="icon-button" title={title} aria-label={title} {...props} />;
}

function focusReader(node: HTMLDivElement | null) {
  node?.focus({ preventScroll: true });
}

export function MailReader({ account, message, folders, pending, expanded, onExpand, previous, next,
  onOpen, onFlag, onMove, onDeleteDraft, onDownload, onCompose, onLink, refresh, children }: Props) {
  const trash = folders.find((folder) => folder.kind === "trash");
  const editable = ["draft", "failed"].includes(message.status);
  const sending = ["queued", "sending"].includes(message.status);
  const shareable = ["received", "sent"].includes(message.status);
  const sender = message.from_name || message.from_address;
  return <>
    <div className="mail-reader-toolbar">
      <Tool title={message.is_starred ? "Убрать звезду" : "Отметить звездой"} disabled={pending}
        onClick={() => onFlag({ is_starred: !message.is_starred })}>
        <Star className={message.is_starred ? "mail-starred" : ""} size={18} />
      </Tool>
      <Tool title={message.is_read ? "Отметить непрочитанным" : "Отметить прочитанным"} disabled={pending}
        onClick={() => onFlag({ is_read: !message.is_read })}>
        {message.is_read ? <Mail size={18} /> : <MailOpen size={18} />}
      </Tool>
      {!editable && !sending && <label className="icon-button mail-move" title="Переместить письмо">
        <FolderInput size={18} />
        <select aria-label="Переместить письмо" value={message.folder_id} disabled={pending}
          onChange={(event) => onMove(event.target.value)}>
          {folders.filter((folder) => folder.kind !== "drafts" && !folder.name.startsWith("__"))
            .map((folder) => <option key={folder.id} value={folder.id}>{folder.display_name}</option>)}
        </select>
      </label>}
      {message.status === "draft" ? <Tool title="Удалить черновик" disabled={pending}
        onClick={() => { if (window.confirm("Удалить черновик вместе с вложениями?")) onDeleteDraft(); }}><Trash2 size={18} /></Tool>
        : trash && message.folder_id !== trash.id && !sending &&
          <Tool title="Переместить в корзину" disabled={pending} onClick={() => onMove(trash.id)}><Trash2 size={18} /></Tool>}
      <div className="mail-reader-paging">
        <Tool className="icon-button mail-expand" title={expanded ? "Вернуть список писем" : "Развернуть письмо"} onClick={onExpand}>
          {expanded ? <Minimize2 size={17} /> : <Maximize2 size={17} />}
        </Tool>
        <Tool title="Предыдущее письмо" disabled={!previous || pending} onClick={() => previous && onOpen(previous)}><ChevronLeft size={19} /></Tool>
        <Tool title="Следующее письмо" disabled={!next || pending} onClick={() => next && onOpen(next)}><ChevronRight size={19} /></Tool>
      </div>
    </div>
    <div className="mail-reader-content" role="region" aria-label="Содержимое письма" tabIndex={0}
      ref={focusReader} key={message.id} onKeyDown={(event) => {
        if (event.target !== event.currentTarget || pending || event.altKey || event.ctrlKey || event.metaKey) return;
        if (event.key === "ArrowRight" && next) onOpen(next);
        if (event.key === "ArrowLeft" && previous) onOpen(previous);
      }}>
      <h2>{message.subject || "Без темы"}</h2>
      <div className="mail-sender">
        <MailAvatar name={sender} />
        <div><strong>{sender}</strong>{message.from_name && <small>{message.from_address}</small>}</div>
        <time>{messageDate(message)}</time>
        <div className="mail-recipients">
          <small>Кому: {message.to_addresses.join(", ") || "не указан"}</small>
          {message.cc_addresses.length > 0 && <small>Копия: {message.cc_addresses.join(", ")}</small>}
          {message.bcc_addresses.length > 0 && <small>Скрытая копия: {message.bcc_addresses.join(", ")}</small>}
        </div>
      </div>
      {message.status !== "received" && <span className={`mail-message-status mail-message-status--${message.status}`}>{mailStatusLabels[message.status]}</span>}
      {message.status === "uncertain" && <div className="mail-alert">Результат отправки не подтверждён. Письмо могло быть доставлено. Проверьте папку «Отправленные» у провайдера перед повторной отправкой.</div>}
      {message.status === "failed" && <div className="mail-alert">Отправить письмо не удалось. Проверьте подключение и откройте письмо в редакторе для повторной отправки.</div>}
      {message.last_error && !["failed", "uncertain"].includes(message.status) && <div className="mail-alert" role="status">{message.last_error}</div>}
      <div className="mail-body">{message.body_text || "У этого письма нет текстового содержимого."}</div>
      {message.attachments.length > 0 && <div className="mail-attachments">
        <h3 className="sr-only">Вложения · {message.attachments.length}</h3>
        {message.attachments.map((attachment) => <button type="button" className="mail-attachment" key={attachment.id}
          disabled={pending} onClick={() => onDownload(attachment)}>
          {attachment.content_type === "application/pdf" ? <b aria-hidden="true">PDF</b> : <Paperclip size={18} />}
          <span><strong>{attachment.original_filename}</strong><small>{fileSize(attachment.size_bytes)}</small></span>
          <Download size={17} /><em>Скачать</em>
        </button>)}
      </div>}
      {shareable && <section className="mail-crm-link" aria-label="Связь с CRM">
        <Button compact onClick={onLink}><Link2 size={16} />Прикрепить к сделке</Button>
        {message.linked_deal_ids.map((id, index) => <Link key={id} to={`/deals?deal=${encodeURIComponent(id)}`}>Открыть связанную сделку {index + 1}</Link>)}
        <MailCrmActions message={message} account={account} onChanged={refresh} />
      </section>}
      {children}
    </div>
    <footer className="mail-reader-actions">
      {editable ? <Button disabled={pending} onClick={() => onCompose("edit")}><Pencil size={17} />{message.status === "failed" ? "Редактировать и повторить" : "Редактировать черновик"}</Button> : <>
        <Button disabled={pending} onClick={() => onCompose("reply")}><Reply size={18} />Ответить</Button>
        <Button disabled={pending} onClick={() => onCompose("reply-all")}><ReplyAll size={18} />Ответить всем</Button>
        <Button disabled={pending} onClick={() => onCompose("forward")}><Forward size={18} />Переслать</Button>
      </>}
    </footer>
  </>;
}
