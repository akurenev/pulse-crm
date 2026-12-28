import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { ArrowDownUp, ArrowLeft, CheckCheck, ChevronDown, Mail, MailOpen, Plus, RefreshCw, Settings, ShieldCheck, X } from "lucide-react";
import { useDeferredValue, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { Button } from "../components/Button";
import { demoDraft, demoMailAccount, demoMailFolders, demoMailMessages } from "../features/mail/demo";
import { composeFromMessage, downloadMailAttachment, mailError, messageDate } from "../features/mail/helpers";
import { MailFolders, MailList, type MailFilter } from "../features/mail/MailList";
import { MailPreferences } from "../features/mail/MailPreferences";
import { MailReader } from "../features/mail/MailReader";
import "../features/mail/mail.css";
import { MailAccountEditor, MailComposer, MailLinkDialog } from "../features/mail/MailDialogs";
import { api, ApiError, remoteEnabled } from "../lib/api";
import type { CursorPage } from "../types/api";
import type { MailAccount, MailAccountInput, MailAccountPreferences, MailAttachment, MailCompose, MailFolder, MailMessage } from "../types/mail";

const blankCompose: MailCompose = { subject: "", to_addresses: [], cc_addresses: [], bcc_addresses: [], body_text: "" };
type ComposerState = { account: MailAccount; initial: MailCompose; draft?: MailMessage; forward?: boolean; forwardedAttachments?: MailAttachment[] };

export default function MailPage() {
  const queryClient = useQueryClient();
  const [demoAccounts, setDemoAccounts] = useState<MailAccount[]>([demoMailAccount]);
  const [demoMessages, setDemoMessages] = useState(demoMailMessages);
  const [accountSelection, setAccountSelection] = useState("");
  const [folderSelection, setFolderSelection] = useState("inbox");
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search.trim());
  const [filter, setFilter] = useState<MailFilter>("all");
  const [expanded, setExpanded] = useState(false);
  const navigate = useNavigate();
  const location = useLocation();
  const reader = location.state?.mailReader;
  const activeEntry = useRef<string | null>(null);
  useLayoutEffect(() => {
    activeEntry.current = location.key;
    return () => { activeEntry.current = null; };
  }, [location.key]);
  const [accountEditor, setAccountEditor] = useState<"new" | "edit" | null>(null);
  const [preferencesOpen, setPreferencesOpen] = useState(false);
  const [composer, setComposer] = useState<ComposerState | null>(null);
  const [linking, setLinking] = useState(false);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const accountsQuery = useQuery({ queryKey: ["mail", "accounts"], queryFn: ({ signal }) => api.get<{ items: MailAccount[] }>("/mail/accounts", { signal }), enabled: remoteEnabled, refetchInterval: 30_000 });
  const accounts = remoteEnabled ? accountsQuery.data?.items ?? [] : demoAccounts;
  const account = accounts.find((item) => item.id === accountSelection)
    ?? accounts.find((item) => item.is_default && item.status !== "disabled")
    ?? accounts.find((item) => item.status !== "disabled")
    ?? accounts[0];
  const accountId = account?.id;
  // A new default applies on the next visit, not while reading or composing.
  useEffect(() => {
    if (!accountSelection && accountId) setAccountSelection(accountId);
  }, [accountSelection, accountId]);
  const selectedId: string | undefined = accountId && reader?.accountId === accountId ? reader.id : undefined;
  const foldersQuery = useQuery({ queryKey: ["mail", "folders", accountId], queryFn: () => api.get<{ items: MailFolder[] }>(`/mail/accounts/${accountId}/folders`), enabled: remoteEnabled && !!accountId, refetchInterval: 15_000 });
  const folders = remoteEnabled ? foldersQuery.data?.items ?? [] : demoMailFolders.map((folder) => ({ ...folder, account_id: accountId ?? "demo-mail", unread_count: demoMessages.filter((item) => item.folder_id === folder.id && !item.is_read).length, total_count: demoMessages.filter((item) => item.folder_id === folder.id).length }));
  const folderId = folderSelection === "inbox" ? folders.find((folder) => folder.kind === "inbox")?.id : folderSelection || undefined;
  const messagesQuery = useInfiniteQuery({
    queryKey: ["mail", "messages", accountId, folderId, deferredSearch, filter],
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: "50" });
      if (folderId) params.set("folder_id", folderId);
      if (deferredSearch) params.set("search", deferredSearch);
      if (filter !== "all") params.set(filter, "true");
      if (pageParam) params.set("cursor", pageParam);
      return api.get<CursorPage<MailMessage>>(`/mail/accounts/${accountId}/messages?${params}`, { signal });
    },
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: remoteEnabled && !!accountId && foldersQuery.isSuccess,
    refetchInterval: 15_000,
  });
  const messages = remoteEnabled ? messagesQuery.data?.pages.flatMap((page) => page.items) ?? []
    : demoMessages.filter((item) => item.account_id === accountId && (!folderId || item.folder_id === folderId)
      && (filter !== "unread" || !item.is_read) && (filter !== "starred" || item.is_starred)
      && [item.subject, item.from_address, item.from_name, ...item.to_addresses, ...item.cc_addresses, item.body_text].join(" ")
        .toLocaleLowerCase("ru").includes(deferredSearch.toLocaleLowerCase("ru")));
  const detailQuery = useQuery({ queryKey: ["mail", "message", selectedId], queryFn: () => api.get<MailMessage>(`/mail/messages/${selectedId}`), enabled: remoteEnabled && !!selectedId, refetchInterval: 15_000 });
  const detail = remoteEnabled ? detailQuery.data : demoMessages.find((item) => item.id === selectedId);
  // A failed background refetch retains the old body. Only a confirmed 404
  // means the message is gone. A filter or a temporary outage need not close it.
  const missing = detailQuery.error instanceof ApiError && detailQuery.error.status === 404;
  const selected = !missing && detail?.account_id === accountId ? detail : undefined;
  useEffect(() => {
    if (!missing || !selectedId || activeEntry.current !== location.key) return;
    activeEntry.current = null;
    setLinking(false);
    setNotice("Письмо удалено или перемещено.");
    void navigate(-1);
    queryClient.removeQueries({ queryKey: ["mail", "message", selectedId], exact: true });
    void queryClient.invalidateQueries({ queryKey: ["mail", "messages", accountId] });
    void queryClient.invalidateQueries({ queryKey: ["mail", "folders", accountId] });
  }, [missing, selectedId, location.key, accountId, navigate, queryClient]);
  const threadQuery = useInfiniteQuery({
    queryKey: ["mail", "thread", accountId, selected?.thread_key],
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ thread_key: selected?.thread_key ?? "", limit: "50" });
      if (pageParam) params.set("cursor", pageParam);
      return api.get<CursorPage<MailMessage>>(`/mail/accounts/${accountId}/messages?${params}`, { signal });
    },
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: remoteEnabled && !!selected?.thread_key && ["received", "sent"].includes(selected.status),
    refetchInterval: 15_000,
  });
  const threadMessages = remoteEnabled ? threadQuery.data?.pages.flatMap((page) => page.items) ?? [] : demoMessages.filter((item) => item.account_id === accountId && item.thread_key === selected?.thread_key);


  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: ["mail"] });
  }
  function storeMessage(message: MailMessage) {
    if (remoteEnabled) queryClient.setQueryData(["mail", "message", message.id], message);
    else setDemoMessages((current) => current.some((item) => item.id === message.id)
      ? current.map((item) => item.id === message.id ? message : item)
      : [message, ...current]);
  }
  async function run(action: () => Promise<void>) {
    setPending(true); setError(""); setNotice("");
    try { await action(); }
    catch (cause) { setError(mailError(cause)); if (cause instanceof ApiError && cause.status === 409) await refresh(); }
    finally { setPending(false); }
  }
  async function patchMessage(message: MailMessage, patch: Partial<Pick<MailMessage, "is_read" | "is_starred" | "folder_id">>) {
    const result = remoteEnabled ? await api.patch<MailMessage>(`/mail/messages/${message.id}`, { ...patch, expected_version: message.version }) : { ...message, ...patch, version: message.version + 1 };
    storeMessage(result); await refresh();
  }
  // A single history entry lets Back return from any thread/next message to the same list.
  function closeMessage() {
    // Moving/deleting may finish after the user has already navigated elsewhere.
    if (activeEntry.current !== location.key) return;
    if (selectedId) void navigate(-1);
    setExpanded(false);
  }
  async function openMessage(message: MailMessage) {
    if (message.id === selectedId) return;
    if (!selectedId) setExpanded(false);
    void navigate({ pathname: location.pathname, search: location.search }, {
      replace: !!selectedId, state: { mailReader: { accountId, id: message.id } },
    });
    setError("");
    setNotice("");
    if (!message.is_read && message.status !== "draft") await run(() => patchMessage(message, { is_read: true }));
  }
  function changeFolder(id: string) {
    setFolderSelection(id);
    closeMessage();
    setError("");
  }
  function changeAccount(id: string) {
    setAccountSelection(id);
    changeFolder("inbox");
    setFilter("all");
    setSearch("");
    setNotice("");
  }
  async function saveAccount(input: MailAccountInput) {
    if (!remoteEnabled) {
      const result = { ...demoMailAccount, ...input, id: accountEditor === "edit" ? account!.id : crypto.randomUUID(), is_default: accountEditor === "edit" ? account!.is_default : !accounts.length, has_credentials: false, version: (account?.version ?? 0) + 1 };
      const { password: _password, ...safe } = result; void _password;
      setDemoAccounts((current) => accountEditor === "edit"
        ? current.map((item) => item.id === safe.id ? safe : item)
        : [...current, safe]);
      if (accountEditor === "new") changeAccount(safe.id);
    } else if (accountEditor === "edit" && account) {
      await api.patch(`/mail/accounts/${account.id}`, {
        expected_version: account.version, display_name: input.display_name, sync_days: input.sync_days,
        imap_port: input.imap_port, imap_security: input.imap_security,
        smtp_port: input.smtp_port, smtp_security: input.smtp_security,
        ...(input.password ? { password: input.password } : {}),
        ...(account.status === "disabled" ? { status: "active" } : {}),
      });
    } else {
      const created = await api.post<MailAccount>("/mail/accounts", input); changeAccount(created.id);
    }
    await refresh(); setAccountEditor(null); setError(""); setNotice(remoteEnabled ? "Ящик сохранён. Проверьте подключение и запустите синхронизацию." : "Демонстрационный ящик сохранён. Соединение с сервером не выполнялось.");
  }
  async function savePreferences(preferences: MailAccountPreferences) {
    if (remoteEnabled) {
      const result = await api.put<{ items: MailAccount[] }>("/mail/accounts/preferences", preferences);
      await queryClient.cancelQueries({ queryKey: ["mail", "accounts"] });
      queryClient.setQueryData(["mail", "accounts"], result);
    } else {
      setDemoAccounts(preferences.account_ids.map((id) => ({
        ...accounts.find((item) => item.id === id)!, is_default: id === preferences.default_account_id,
      })));
    }
    setNotice(remoteEnabled ? "Настройки ящиков сохранены." : "Настройки изменены до выхода из почты.");
  }
  async function saveCompose(compose: MailCompose, files: File[], send: boolean, draft: MailMessage | undefined, progress: (message: MailMessage, remainingFiles: File[]) => void): Promise<MailMessage> {
    if (!account || account.id !== composer?.account.id || account.status === "disabled") throw new ApiError("Mailbox unavailable", 404);
    let current: MailMessage;
    if (!remoteEnabled) {
      const forwarded = !draft && compose.forward_message_id ? demoMessages.find((item) => item.id === compose.forward_message_id)?.attachments ?? [] : [];
      current = { ...(draft ?? demoDraft(account, compose)), ...compose, version: (draft?.version ?? 0) + 1, attachments: [...(draft?.attachments ?? forwarded), ...files.map((file) => ({ id: crypto.randomUUID(), message_id: draft?.id ?? "demo", original_filename: file.name, content_type: file.type, size_bytes: file.size, sha256: "" }))], status: "draft" };
      storeMessage(current); progress(current, []);
      setNotice(send ? "Демонстрационный режим: письмо сохранено в черновиках, отправка не выполнялась." : "Черновик сохранён в текущем сеансе.");
      return current;
    }
    current = draft ? await api.patch<MailMessage>(`/mail/messages/${draft.id}/draft`, { ...compose, expected_version: draft.version }) : await api.post<MailMessage>(`/mail/accounts/${account.id}/drafts`, compose);
    storeMessage(current); progress(current, files);
    try {
      for (let index = 0; index < files.length; index += 1) {
        const form = new FormData(); form.append("file", files[index]);
        const attachment = await api.upload<MailAttachment>(`/mail/messages/${current.id}/attachments`, form);
        current = { ...current, attachments: [...current.attachments, attachment] };
        storeMessage(current); progress(current, files.slice(index + 1));
        // Upload may advance the draft version; use the authoritative record before sending.
        current = await api.get<MailMessage>(`/mail/messages/${current.id}`);
        storeMessage(current); progress(current, files.slice(index + 1));
      }
      if (send) {
        try { current = await api.post<MailMessage>(`/mail/messages/${current.id}/send`, { expected_version: current.version }); }
        catch (cause) {
          const reconciled = await api.get<MailMessage>(`/mail/messages/${current.id}`).catch(() => null);
          if (reconciled && ["queued", "sending", "sent", "uncertain"].includes(reconciled.status)) current = reconciled;
          else throw cause;
        }
      }
      storeMessage(current); progress(current, []);
      setNotice(send ? (current.status === "sent" ? "Письмо отправлено." : current.status === "uncertain" ? "Сервер не подтвердил результат отправки. Проверьте папку «Отправленные» перед повторной отправкой." : "Письмо поставлено в очередь отправки. Статус обновится автоматически.") : "Черновик сохранён.");
      return current;
    } finally { await refresh(); }
  }

  const queryError = accountsQuery.error ?? foldersQuery.error ?? messagesQuery.error;
  const loading = remoteEnabled && (accountsQuery.isPending || (!!account && (foldersQuery.isPending || messagesQuery.isPending)));
  const index = messages.findIndex((item) => item.id === selectedId);
  const folderProps = { folders, folderId, onFolder: changeFolder };

  async function checkAccount() {
    if (!remoteEnabled) { setNotice("В деморежиме проверка соединения недоступна."); return; }
    const result = await api.post<{ healthy: boolean; detail?: string }>(`/mail/accounts/${accountId}/check`, {});
    if (result.healthy) setNotice("IMAP и SMTP доступны.");
    else setError(result.detail || "Не удалось подключиться. Проверьте пароль и настройки серверов.");
    await refresh();
  }
  async function syncAccount() {
    if (remoteEnabled) {
      try {
        await api.post(`/mail/accounts/${accountId}/sync`, {});
      } catch (cause) {
        if (!(cause instanceof ApiError && cause.status === 429)) throw cause;
        setNotice("Синхронизация уже запрошена. Повторите через 5 секунд.");
        await refresh();
        return;
      }
      setNotice("Синхронизация поставлена в очередь. Письма появятся автоматически.");
    } else setNotice("В деморежиме синхронизация не выполняется.");
    await refresh();
  }

  return <section className={`page mail-page${selectedId ? " mail-page--reading" : ""}${expanded && selectedId ? " mail-page--expanded" : ""}`}
    onKeyDown={(event) => {
      if (event.defaultPrevented || document.querySelector('[role="dialog"], [role="menu"]')
        || (event.target as HTMLElement).closest("input, textarea, select, [contenteditable]")) return;
      if (event.key === "Escape" && selectedId) {
        if (expanded) setExpanded(false);
        else closeMessage();
      }
      if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault();
        event.currentTarget.querySelector<HTMLInputElement>('input[type="search"]')?.focus();
      }
    }}>
    <header className="mail-header">
      <h1>Почта</h1>
      {account && <>
        <label className="mail-account-choice">
          <span className={`mail-dot mail-dot--${account.status}`} title={account.status === "active" ? "Подключён" : account.status === "degraded" ? "Нужна проверка" : "Отключён"} />
          <select aria-label="Мой ящик" value={account.id} onChange={(event) => changeAccount(event.target.value)}>
            {accounts.map((item) => <option key={item.id} value={item.id}>{item.email}</option>)}
          </select><ChevronDown size={15} />
        </label>
        {!remoteEnabled && <span className="mail-demo" title="Изменения не сохраняются. Отправка отключена.">Демо</span>}
        <button className="icon-button mail-sync" title="Обновить" aria-label="Обновить" disabled={pending} onClick={() => void run(syncAccount)}><RefreshCw size={17} /></button>
        <DropdownMenu.Root>
          <DropdownMenu.Trigger className="icon-button" title="Управление почтой" aria-label="Управление почтой"><Settings size={18} /></DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content className="user-menu mail-menu" sideOffset={6} align="end" collisionPadding={8}>
              <DropdownMenu.Label className="user-menu__identity"><strong>Личный ящик</strong><small>Доступен только вам</small></DropdownMenu.Label>
              <DropdownMenu.Separator />
              <DropdownMenu.Item onSelect={() => setAccountEditor("edit")}><Settings size={16} />Настройки моего ящика</DropdownMenu.Item>
              <DropdownMenu.Item onSelect={() => setPreferencesOpen(true)}><ArrowDownUp size={16} />Порядок и основной ящик</DropdownMenu.Item>
              <DropdownMenu.Item disabled={pending} onSelect={() => void run(checkAccount)}><CheckCheck size={16} />Проверить подключение</DropdownMenu.Item>
              <DropdownMenu.Item onSelect={() => setAccountEditor("new")}><Plus size={16} />Добавить почтовый ящик</DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
        <Button variant="primary" aria-label="Написать письмо" title="Написать письмо" disabled={account.status === "disabled"} onClick={() => setComposer({ account, initial: { ...blankCompose } })}>
          <Plus size={19} /><span>Написать письмо</span>
        </Button>
      </>}
    </header>
    {notice && <div role="status" className="mail-success">{notice}<button className="icon-button" aria-label="Закрыть уведомление" onClick={() => setNotice("")}><X size={16} /></button></div>}
    {(error || queryError) && <div role="alert" className="mail-alert">{error || mailError(queryError)}
      {queryError ? <Button compact onClick={() => void refresh()}>Повторить загрузку</Button> : <button className="icon-button" aria-label="Закрыть ошибку" onClick={() => setError("")}><X size={16} /></button>}
    </div>}
    {loading && !account ? <div role="status" className="mail-empty">Загружаем почтовые ящики…</div> : !account ? <div className="mail-onboarding">
      <span className="mail-onboarding__icon"><Mail size={34} /></span><h2>Рабочая почта внутри CRM</h2>
      <p>Подключите личный ящик, чтобы читать письма, отвечать клиентам и сохранять нужную переписку в сделках.</p>
      <Button variant="primary" onClick={() => setAccountEditor("new")}><Plus size={17} />Подключить почту</Button>
      <small><ShieldCheck size={15} />Ваш ящик доступен только вам</small>
    </div> : <>
      {account.status === "disabled" ? <div className="mail-alert">Ящик отключён. Пароль удалён, синхронизация остановлена.<Button compact onClick={() => setAccountEditor("edit")}>Подключить повторно</Button></div>
        : account.last_error !== error && (account.last_error || account.status === "degraded") &&
          <p role="alert" className="mail-alert">{account.last_error || "Синхронизация временно недоступна. Проверьте соединение и настройки ящика."}</p>}
      <div className="mail-workspace">
        <MailFolders {...folderProps} account={account} />
        <MailList {...folderProps} account={account} filter={filter} onFilter={(value) => { setFilter(value); closeMessage(); }}
          onReset={() => { setFilter("all"); setSearch(""); closeMessage(); }}
          search={search} onSearch={(value) => { setSearch(value); closeMessage(); }} messages={messages}
          selectedId={selectedId} loading={loading} pending={pending} onOpen={openMessage}
          onStar={(message) => void run(() => patchMessage(message, { is_starred: !message.is_starred }))}>
          {messagesQuery.hasNextPage && <Button className="mail-load-more" disabled={messagesQuery.isFetchingNextPage}
            onClick={() => void messagesQuery.fetchNextPage()}>{messagesQuery.isFetchingNextPage ? "Загружаем…" : "Показать ещё"}</Button>}
        </MailList>
        <article className="mail-reader" aria-label="Просмотр письма">
          {selectedId && <button className="icon-button mail-back" aria-label="К письмам" onClick={closeMessage}><ArrowLeft size={21} /></button>}
          {selected ? <MailReader account={account} message={selected} folders={folders} pending={pending}
            expanded={expanded} onExpand={() => setExpanded(!expanded)} previous={messages[index - 1]} next={index >= 0 ? messages[index + 1] : undefined}
            onOpen={openMessage} refresh={refresh} onLink={() => setLinking(true)}
            onFlag={(patch) => void run(() => patchMessage(selected, patch))}
            onMove={(folder_id) => void run(async () => {
              await patchMessage(selected, { folder_id });
              closeMessage();
            })}
            onDeleteDraft={() => void run(async () => {
              if (remoteEnabled) await api.delete(`/mail/messages/${selected.id}?expected_version=${selected.version}`);
              else setDemoMessages((current) => current.filter((item) => item.id !== selected.id));
              closeMessage();
              await refresh();
            })}
            onDownload={(attachment) => void run(async () => {
              if (remoteEnabled) await downloadMailAttachment(attachment);
              else setNotice("Демонстрационное вложение. Файл не загружен на сервер.");
            })}
            onCompose={(mode) => setComposer({
              account, initial: composeFromMessage(selected, account, mode),
              draft: mode === "edit" ? selected : undefined,
              forward: mode === "forward", forwardedAttachments: mode === "forward" ? selected.attachments : undefined,
            })}>
            {threadMessages.length > 1 && <section className="mail-thread" aria-label="Письма цепочки">
              <h3>Письма цепочки · {threadMessages.length}{threadQuery.hasNextPage ? "+" : ""}</h3>
              {threadMessages.filter((message) => message.id !== selected.id).map((message) =>
                <button type="button" key={message.id} onClick={() => void openMessage(message)}>
                  <span>{message.from_name || message.from_address}</span><strong>{message.subject || "Без темы"}</strong><time>{messageDate(message)}</time>
                </button>)}
              {threadQuery.hasNextPage && <Button compact disabled={threadQuery.isFetchingNextPage} onClick={() => void threadQuery.fetchNextPage()}>Ещё письма цепочки</Button>}
            </section>}
          </MailReader> : detailQuery.isError ? <div className="mail-empty" role="alert">{mailError(detailQuery.error)}<Button onClick={() => void detailQuery.refetch()}>Повторить</Button></div>
            : <div className="mail-reader-placeholder"><span><MailOpen size={33} /></span><h2>{selectedId && detailQuery.isFetching ? "Загружаем письмо…" : "Выберите письмо"}</h2><p>Здесь появится переписка, вложения<br />и связь с вашей CRM</p></div>}
        </article>
      </div>
    </>}
    {accountEditor ? <MailAccountEditor key={`${accountEditor}-${account?.id ?? "new"}`} account={accountEditor === "edit" ? account : undefined} onClose={() => setAccountEditor(null)} onSaved={saveAccount} onConflict={refresh} onDisconnect={accountEditor === "edit" && account ? async () => { if (remoteEnabled) await api.delete(`/mail/accounts/${account.id}?expected_version=${account.version}`); else setDemoAccounts((current) => current.filter((item) => item.id !== account.id)); changeAccount(""); setAccountEditor(null); await refresh(); setNotice("Ящик отключён. Копии писем в сделках сохранены."); } : undefined} /> : null}
    {preferencesOpen && <MailPreferences accounts={accounts} onClose={() => setPreferencesOpen(false)}
      onSave={savePreferences} onReload={async () => (await accountsQuery.refetch({ throwOnError: true })).data!.items} />}
    {composer ? <MailComposer {...composer} onClose={() => setComposer(null)} onSave={saveCompose} onRemoveAttachment={async (message, attachment) => { if (remoteEnabled) { await api.delete(`/mail/attachments/${attachment.id}?expected_version=${message.version}`); const fresh = await api.get<MailMessage>(`/mail/messages/${message.id}`); storeMessage(fresh); await refresh(); return fresh; } const fresh = { ...message, attachments: message.attachments.filter((item) => item.id !== attachment.id), version: message.version + 1 }; storeMessage(fresh); return fresh; }} onConflict={async (id) => { const message = await api.get<MailMessage>(`/mail/messages/${id}`); storeMessage(message); await refresh(); return message; }} /> : null}
    {linking && selected ? <MailLinkDialog message={selected} onClose={() => setLinking(false)} onLink={async (dealId) => { if (remoteEnabled) await api.post(`/mail/messages/${selected.id}/link`, { deal_id: dealId }); else storeMessage({ ...selected, linked_deal_ids: [...new Set([...selected.linked_deal_ids, dealId])] }); await refresh(); setLinking(false); setNotice("Копия письма прикреплена к сделке."); }} /> : null}
  </section>;
}
