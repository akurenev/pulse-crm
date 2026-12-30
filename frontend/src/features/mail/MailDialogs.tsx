import * as Dialog from "@radix-ui/react-dialog";
import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Paperclip, Send, X } from "lucide-react";
import { useDeferredValue, useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import { Button } from "../../components/Button";
import { api, ApiError, remoteEnabled } from "../../lib/api";
import { useCrm } from "../../state/crm-store";
import type { ApiDeal, CursorPage } from "../../types/api";
import type { MailAccount, MailAccountInput, MailAttachment, MailCompose, MailMessage } from "../../types/mail";
import { fileSize, mailError, parseAddresses, validAddresses } from "./helpers";
import "./mail-composer.css";

// Some soft keyboards resize only the visual viewport, leaving 100dvh unchanged.
function fitComposer(dialog: HTMLDivElement | null) {
  const viewport = window.visualViewport;
  if (!viewport || !dialog) return;
  const resize = () => {
    if (viewport.scale !== 1) return;
    dialog.style.setProperty("--compose-height", `${viewport.height}px`);
    dialog.style.setProperty("--compose-top", `${viewport.offsetTop}px`);
  };
  resize();
  viewport.addEventListener("resize", resize);
  viewport.addEventListener("scroll", resize);
  return () => {
    viewport.removeEventListener("resize", resize);
    viewport.removeEventListener("scroll", resize);
  };
}

export function MailDialog({ title, description, onClose, children, wide = false, initialFocus }: {
  title: string; description: string; onClose: () => void; children: ReactNode; wide?: boolean; initialFocus?: () => void;
}) {
  return <Dialog.Root open onOpenChange={(open) => { if (!open) onClose(); }}>
    <Dialog.Portal><Dialog.Overlay className="dialog-overlay" /><Dialog.Content
      className={`dialog-content mail-dialog${wide ? " mail-dialog--wide" : ""}`}
      ref={wide ? fitComposer : undefined}
      onPointerDownOutside={(event) => event.preventDefault()}
      onOpenAutoFocus={(event) => { if (initialFocus) { event.preventDefault(); initialFocus(); } }}
    >
      <header className="dialog-header"><div><Dialog.Title>{title}</Dialog.Title><Dialog.Description>{description}</Dialog.Description></div><button className="icon-button" aria-label="Закрыть" type="button" onClick={onClose}><X size={20} /></button></header>
      {children}
    </Dialog.Content></Dialog.Portal>
  </Dialog.Root>;
}

const defaultAccount: MailAccountInput = {
  email: "", display_name: "Рабочая почта", username: "", password: "", imap_host: "imap.majordomo.ru", imap_port: 993,
  imap_security: "ssl", smtp_host: "smtp.majordomo.ru", smtp_port: 587, smtp_security: "starttls", sync_days: 30,
};

const serverOptions = {
  imap: [{ port: 993, security: "ssl" }, { port: 143, security: "starttls" }],
  smtp: [{ port: 587, security: "starttls" }, { port: 465, security: "ssl" }],
} as const;
type Protocol = keyof typeof serverOptions;
const protocols = ["imap", "smtp"] as const;

function selectedPort(form: MailAccountInput, protocol: Protocol) {
  return serverOptions[protocol].find(({ port, security }) =>
    port === form[`${protocol}_port`] && security === form[`${protocol}_security`],
  )?.port;
}

function securityLabel(security: "ssl" | "starttls") {
  return security === "ssl" ? "SSL/TLS" : "STARTTLS";
}

export function MailAccountEditor({ account, onClose, onSaved, onDisconnect, onConflict }: {
  account?: MailAccount; onClose: () => void; onSaved: (input: MailAccountInput) => Promise<void>;
  onDisconnect?: () => Promise<void>; onConflict: () => Promise<void>;
}) {
  const [form, setForm] = useState<MailAccountInput>(() => account ? { ...account, password: "" } : { ...defaultAccount });
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const warningId = useId();
  const invalid = protocols.filter((protocol) => !selectedPort(form, protocol));
  const [showServers] = useState(() => invalid.length > 0);
  const update = <K extends keyof MailAccountInput>(key: K, value: MailAccountInput[K]) => setForm((old) => ({ ...old, [key]: value }));
  function updateConnection(protocol: Protocol, value: string) {
    const option = serverOptions[protocol].find(({ port }) => String(port) === value);
    if (!option) return;
    setForm((old) => ({ ...old, [`${protocol}_port`]: option.port, [`${protocol}_security`]: option.security }));
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (invalid.length || pending) return;
    setPending(true); setError("");
    try { await onSaved({ ...form, username: form.username || form.email }); }
    catch (cause) { setError(mailError(cause)); if (cause instanceof ApiError && cause.status === 409) await onConflict(); }
    finally { setPending(false); }
  }
  return <MailDialog title={account ? "Настройки моего ящика" : "Подключить рабочую почту"} description="Ящик доступен только вам. Письма попадают в сделку после вашего подтверждения." onClose={() => { if (!pending) onClose(); }}>
    <form className="mail-form" onSubmit={(event) => void submit(event)}>
      {error ? <p className="mail-alert" role="alert">{error}</p> : null}
      <label>Название<input value={form.display_name} maxLength={160} required onChange={(event) => update("display_name", event.target.value)} /></label>
      <label>Адрес почты<input type="email" placeholder="employee@example.com" value={form.email} required disabled={!!account} autoComplete="off" onChange={(event) => update("email", event.target.value)} /></label>
      <label>{account?.status === "disabled" ? "Пароль для повторного подключения" : account ? "Новый пароль (пусто — оставить текущий)" : "Пароль ящика"}<input type="password" value={form.password} disabled={!remoteEnabled} required={remoteEnabled && !account?.has_credentials} autoComplete="new-password" onChange={(event) => update("password", event.target.value)} /></label>
      <label>Загрузить историю за дни<input type="number" min={1} max={365} required value={form.sync_days} onChange={(event) => update("sync_days", Number(event.target.value))} /></label>
      {invalid.length > 0 && <p id={warningId} className="mail-alert" role="alert">
        Порт и защита несовместимы ({invalid.map((protocol) =>
          `${protocol.toUpperCase()} ${form[`${protocol}_port`]} · ${securityLabel(form[`${protocol}_security`])}`,
        ).join(", ")}). Выберите подходящий вариант в настройках серверов.
      </p>}
      <details className="mail-server-settings" open={showServers}><summary>Серверы IMAP и SMTP · Majordomo</summary>
        <p>Порт и способ шифрования выбираются вместе.</p>
        <label>Логин (по умолчанию адрес почты)<input value={form.username} disabled={!!account} autoComplete="off" onChange={(event) => update("username", event.target.value)} /></label>
        {protocols.map((protocol) => <div key={protocol} className="mail-form__row">
          <label>Сервер {protocol.toUpperCase()}
            <input value={form[`${protocol}_host`]} disabled={!!account} required onChange={(event) => update(`${protocol}_host`, event.target.value)} />
          </label>
          <label>Порт и защита {protocol.toUpperCase()}
            <select required disabled={pending} value={selectedPort(form, protocol) ?? ""}
              aria-invalid={invalid.includes(protocol)} aria-describedby={invalid.includes(protocol) ? warningId : undefined}
              onChange={(event) => updateConnection(protocol, event.target.value)}>
              {invalid.includes(protocol) && <option value="" disabled>Выберите вариант</option>}
              {serverOptions[protocol].map(({ port, security }) =>
                <option key={port} value={port}>{securityLabel(security)} · {port}</option>)}
            </select>
          </label>
        </div>)}
        {account ? <p>Для смены адреса сервера или логина отключите и заново подключите ящик.</p> : null}
      </details>
      {!remoteEnabled ? <p className="mail-muted">Демонстрационный режим: подключение к серверам и отправка писем не выполняются. Не вводите настоящий пароль.</p> : null}
      <div className="dialog-actions"><Button type="button" onClick={onClose} disabled={pending}>Отмена</Button><Button variant="primary" type="submit" disabled={pending || invalid.length > 0}>{pending ? "Сохраняем…" : account?.status === "disabled" ? "Подключить повторно" : account ? "Сохранить настройки" : "Подключить ящик"}</Button></div>
    </form>
    {account && account.status !== "disabled" && onDisconnect ? <div className="mail-disconnect">
      {confirmDisconnect ? <><p>Отключить ящик? Синхронизация остановится, доступ к письмам в почте закроется. Копии в сделках сохранятся.</p><Button variant="danger" disabled={pending} onClick={() => { setPending(true); void onDisconnect().catch((cause: unknown) => { setError(mailError(cause)); if (cause instanceof ApiError && cause.status === 409) void onConflict(); }).finally(() => setPending(false)); }}>Да, отключить ящик</Button><Button variant="ghost" onClick={() => setConfirmDisconnect(false)} disabled={pending}>Оставить</Button></> : <Button variant="ghost" onClick={() => setConfirmDisconnect(true)}>Отключить ящик</Button>}
    </div> : null}
  </MailDialog>;
}

export function MailComposer({ account, initial, draft, forward, forwardedAttachments = [], onClose, onSave, onConflict, onRemoveAttachment }: {
  account: MailAccount; initial: MailCompose; draft?: MailMessage; forward?: boolean; forwardedAttachments?: MailAttachment[]; onClose: () => void;
  onSave: (compose: MailCompose, files: File[], send: boolean, draft: MailMessage | undefined, progress: (message: MailMessage, remainingFiles: File[]) => void) => Promise<MailMessage>;
  onConflict: (id: string) => Promise<MailMessage>;
  onRemoveAttachment: (message: MailMessage, attachment: MailAttachment) => Promise<MailMessage>;
}) {
  const [to, setTo] = useState(initial.to_addresses.join(", "));
  const [cc, setCc] = useState(initial.cc_addresses.join(", "));
  const [bcc, setBcc] = useState(initial.bcc_addresses.join(", "));
  const [showCopies, setShowCopies] = useState(Boolean(cc || bcc));
  const [subject, setSubject] = useState(initial.subject);
  const [body, setBody] = useState(initial.body_text);
  const [signature, setSignature] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [saved, setSaved] = useState(draft);
  const [pending, setPending] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [closeConfirm, setCloseConfirm] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const recipient = useRef<HTMLInputElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const attachmentCount = files.length + (saved?.attachments.length ?? (forward ? forwardedAttachments.length : 0));
  function focusField() {
    if (initial.reply_to_message_id && initial.to_addresses.length) {
      editor.current?.focus();
      editor.current?.setSelectionRange(0, 0);
    } else {
      recipient.current?.focus();
    }
  }
  const change = (fn: () => void) => { fn(); setDirty(true); setNotice(""); };
  const close = () => { if (pending) return; if (dirty || files.length) setCloseConfirm(true); else onClose(); };
  async function save(send: boolean) {
    const compose: MailCompose = { ...initial, subject, body_text: body, to_addresses: parseAddresses(to), cc_addresses: parseAddresses(cc), bcc_addresses: parseAddresses(bcc) };
    if (send && !compose.to_addresses.length) { setError("Укажите хотя бы одного получателя."); return; }
    if (!validAddresses([...compose.to_addresses, ...compose.cc_addresses, ...compose.bcc_addresses])) { setError("Укажите адреса в формате name@example.com, разделяя их запятой."); return; }
    setPending(true); setError(""); setNotice("");
    try {
      const result = await onSave(compose, files, send, saved, (message, remainingFiles) => { setSaved(message); setFiles(remainingFiles); });
      setSaved(result); setFiles([]); setDirty(false);
      if (send) onClose(); else setNotice("Черновик сохранён");
    } catch (cause) {
      setError(mailError(cause));
      if (cause instanceof ApiError && cause.status === 409 && saved) {
        try { setSaved(await onConflict(saved.id)); } catch { /* Keep typed text for manual retry. */ }
      }
    } finally { setPending(false); }
  }
  const title = draft ? "Редактировать черновик" : forward ? "Пересылка письма" : initial.reply_to_message_id ? "Ответ на письмо" : "Новое письмо";
  return <MailDialog title={title} description={`От: ${account.display_name} <${account.email}>`} onClose={close} initialFocus={focusField} wide>
    <form className="mail-form mail-compose" onSubmit={(event) => event.preventDefault()} onKeyDown={(event) => {
      if ((event.ctrlKey || event.metaKey) && (event.code === "KeyS" || event.key.toLowerCase() === "s")) {
        event.preventDefault();
        if (!pending && !closeConfirm && !event.repeat) void save(false);
      }
    }}>
      <fieldset className="mail-compose__fields" disabled={closeConfirm}>
        <div className="mail-compose__recipients">
          <label>Кому<input ref={recipient} readOnly={pending} inputMode="email" autoCapitalize="none" value={to} placeholder="client@example.com" onChange={(event) => change(() => setTo(event.target.value))} /></label>
          {!showCopies && <Button type="button" variant="ghost" compact title="Добавить копию и скрытую копию" onClick={() => setShowCopies(true)}>Копия</Button>}
        </div>
        {showCopies && <div className="mail-form__row">
          <label>Копия<input readOnly={pending} inputMode="email" autoCapitalize="none" value={cc} onChange={(event) => change(() => setCc(event.target.value))} /></label>
          <label>Скрытая копия<input readOnly={pending} inputMode="email" autoCapitalize="none" value={bcc} onChange={(event) => change(() => setBcc(event.target.value))} /></label>
        </div>}
        <label>Тема<input readOnly={pending} value={subject} maxLength={998} onChange={(event) => change(() => setSubject(event.target.value))} /></label>
        <label className="mail-compose__body">Текст письма<textarea ref={editor} readOnly={pending} rows={10} value={body} maxLength={100000} onChange={(event) => change(() => setBody(event.target.value))} /></label>
        <details>
          <summary>Подпись</summary>
          <label>Текст подписи<textarea rows={2} value={signature} onChange={(event) => setSignature(event.target.value)} /></label>
          <Button type="button" compact disabled={pending || !signature.trim()} onClick={() => change(() => { setBody((old) => `${old}\n\n${signature.trim()}`); setSignature(""); })}>Добавить подпись в письмо</Button>
        </details>
        {forward && !saved && forwardedAttachments.length ? <p className="mail-muted">Вложения исходного письма ({forwardedAttachments.length}) будут добавлены к черновику при сохранении. После сохранения их можно удалить.</p> : null}
        {saved?.attachments.map((attachment) => <span key={attachment.id} className="mail-attachment"><Paperclip size={14} /><span>{attachment.original_filename} · {fileSize(attachment.size_bytes)}</span><button className="icon-button" type="button" disabled={pending} aria-label={`Удалить вложение ${attachment.original_filename}`} onClick={() => { setPending(true); setError(""); void onRemoveAttachment(saved, attachment).then(setSaved).catch((cause: unknown) => { setError(mailError(cause)); if (cause instanceof ApiError && cause.status === 409) void onConflict(saved.id).then(setSaved).catch(() => undefined); }).finally(() => setPending(false)); }}><X size={15} /></button></span>)}
        {files.map((file, index) => <div key={`${file.name}-${index}`} className="mail-attachment"><Paperclip size={14} /><span>{file.name} · {fileSize(file.size)}</span><button type="button" className="icon-button" disabled={pending} aria-label={`Убрать ${file.name}`} onClick={() => change(() => setFiles((current) => current.filter((_, item) => item !== index)))}><X size={15} /></button></div>)}
        <p className="mail-muted">Сохраните черновик кнопкой или сочетанием Ctrl / ⌘ + S. Текст не записывается в хранилище браузера.</p>
      </fieldset>
      <footer className="mail-compose__footer">
        {closeConfirm ? <div className="mail-alert" role="alert">
          <p>Закрыть редактор и потерять несохранённые изменения?</p>
          <Button type="button" onClick={() => setCloseConfirm(false)}>Продолжить редактирование</Button>
          <Button type="button" variant="danger" onClick={onClose}>Закрыть без сохранения</Button>
        </div> : <>
          {error ? <p className="mail-alert" role="alert">{error}</p> : null}
          {notice ? <p className="mail-success" role="status"><CheckCircle2 size={16} />{notice}</p> : null}
          <div className="mail-compose__actions">
            <label className="mail-file-label" title="Прикрепить файлы">
              <Paperclip size={19} /><span>Прикрепить файлы</span>{attachmentCount > 0 && <strong>{attachmentCount}</strong>}
              <input aria-label="Прикрепить файлы" disabled={pending} type="file" multiple onChange={(event) => {
                const selected = Array.from(event.target.files ?? []);
                if (selected.length) change(() => setFiles((old) => [...old, ...selected]));
                event.target.value = "";
              }} />
            </label>
            <Button type="button" aria-label="Сохранить черновик" aria-keyshortcuts="Control+S Meta+S" title="Сохранить черновик (Ctrl / ⌘ + S)" onClick={() => void save(false)} disabled={pending}>
              <span>Сохранить черновик</span><span>Черновик</span>
            </Button>
            <Button variant="primary" type="button" onClick={() => void save(true)} disabled={pending || account.status === "disabled"}>
              <Send size={16} />{pending ? "Сохраняем…" : "Отправить"}
            </Button>
          </div>
        </>}
      </footer>
    </form>
  </MailDialog>;
}

export function MailLinkDialog({ message, onClose, onLink }: { message: MailMessage; onClose: () => void; onLink: (dealId: string) => Promise<void> }) {
  const { deals } = useCrm();
  const [search, setSearch] = useState("");
  const query = useDeferredValue(search.trim());
  const [selected, setSelected] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const dealsQuery = useQuery({ queryKey: ["mail-link-deals", query], queryFn: () => api.get<CursorPage<ApiDeal>>(`/deals?limit=50&search=${encodeURIComponent(query)}`), enabled: remoteEnabled });
  const available = remoteEnabled ? dealsQuery.data?.items ?? [] : deals.filter((deal) => deal.title.toLocaleLowerCase("ru").includes(query.toLocaleLowerCase("ru")));
  return <MailDialog title="Прикрепить письмо к сделке" description="В сделку будет добавлена отдельная копия выбранного письма и его вложений." onClose={() => { if (!pending) onClose(); }}>
    <form className="mail-form" onSubmit={(event) => { event.preventDefault(); setPending(true); setError(""); void onLink(selected).catch((cause: unknown) => setError(mailError(cause))).finally(() => setPending(false)); }}>
      <p className="mail-link-subject">{message.subject || "Без темы"}</p>
      <label>Найти сделку<input type="search" value={search} onChange={(event) => { setSearch(event.target.value); setSelected(""); }} placeholder="Название сделки" /></label>
      <label>Сделка<select value={selected} required onChange={(event) => setSelected(event.target.value)}><option value="">Выберите сделку</option>{available.map((deal) => <option value={deal.id} key={deal.id}>{deal.title}</option>)}</select></label>
      {dealsQuery.isError ? <p role="alert" className="mail-alert">Не удалось загрузить сделки. <button type="button" onClick={() => void dealsQuery.refetch()}>Повторить</button></p> : null}
      {!available.length && !dealsQuery.isFetching ? <p className="mail-muted">Доступные сделки не найдены. Уточните поиск.</p> : null}
      <label className="mail-consent"><input type="checkbox" checked={agreed} onChange={(event) => setAgreed(event.target.checked)} /><span>Разрешаю показать это письмо и вложения всем сотрудникам, у которых есть доступ к выбранной сделке.</span></label>
      {error ? <p role="alert" className="mail-alert">{error}</p> : null}
      <div className="dialog-actions"><Button type="button" onClick={onClose} disabled={pending}>Отмена</Button><Button variant="primary" type="submit" disabled={!selected || !agreed || pending}>{pending ? "Прикрепляем…" : "Прикрепить письмо"}</Button></div>
    </form>
  </MailDialog>;
}
