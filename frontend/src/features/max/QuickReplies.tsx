import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Plus, Search, Trash2, Zap } from "lucide-react";
import { useState, type FormEvent } from "react";

import { Button } from "../../components/Button";
import { api, ApiError, remoteEnabled } from "../../lib/api";
import { Modal } from "./Routing";
import { errorText } from "./model";
import { demoReplies, saveDemoReplies } from "./quickRepliesDemo";
import "./quick-replies.css";

export interface ReplyTemplate { title: string; body: string }
export interface ReplyLibrary { items: ReplyTemplate[]; version: number; can_manage: boolean }
interface ComposerTarget { topicId: string; draft: string; insert: (value: string) => void }
interface Editor { library: ReplyLibrary; index: number; item: ReplyTemplate }

const endpoint = "/max/quick-replies";
const maxLength = 3900;
const maxCount = 100;

export function QuickRepliesSettings() {
  const [open, setOpen] = useState(false);
  return <>
    <Button compact type="button" aria-haspopup="dialog" onClick={() => setOpen(true)}><Zap size={16} /> Быстрые ответы</Button>
    {open && <QuickRepliesDialog close={() => setOpen(false)} />}
  </>;
}

export function QuickRepliesDialog({ target, close }: { target?: ComposerTarget; close: () => void }) {
  const [search, setSearch] = useState("");
  const [editor, setEditor] = useState<Editor>();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [tooLong, setTooLong] = useState(false);
  const cache = useQueryClient();
  const topic = target?.topicId;
  const key = ["quick-replies", topic];
  const query = useQuery({
    queryKey: key, gcTime: 0, retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false,
    queryFn: ({ signal }) => remoteEnabled
      ? api.get<ReplyLibrary>(endpoint + (topic ? "?topic_id=" + encodeURIComponent(topic) : ""), { signal })
      : demoReplies(),
  });
  const save = useMutation({
    gcTime: 0,
    mutationFn: async ({ version, items }: Pick<ReplyLibrary, "version" | "items">) => remoteEnabled
      ? api.put<ReplyLibrary>(endpoint, { expected_version: version, items })
      : saveDemoReplies(version, items),
    onSuccess(saved) {
      cache.setQueryData(key, saved);
      setEditor(undefined);
      setConfirmDelete(false);
      setSearch("");
    },
  });

  function insert(item: ReplyTemplate) {
    if (!target) return;
    const prefix = target.draft && !target.draft.endsWith("\n") ? target.draft + "\n" : target.draft;
    const value = prefix + item.body;
    if (value.length > maxLength) {
      setTooLong(true);
      return;
    }
    target.insert(value);
    close();
  }

  function edit(index: number) {
    const library = query.data;
    if (!library?.can_manage) return;
    save.reset();
    setTooLong(false);
    // Keep the observed version and order together, even if another admin edits this list.
    setEditor({ library, index, item: library.items[index] ?? { title: "", body: "" } });
  }

  function cancel() {
    setEditor(undefined);
    setConfirmDelete(false);
    save.reset();
  }

  const creating = editor?.index === -1;
  const title = editor?.item.title.trim() ?? "";
  const body = editor?.item.body.trim() ?? "";
  const duplicate = editor?.library.items.some((item, index) =>
    index !== editor.index && item.title.toLowerCase() === title.toLowerCase());
  const conflict = save.error instanceof ApiError && save.error.status === 409;

  function submit(event: FormEvent) {
    event.preventDefault();
    event.stopPropagation();
    if (!editor || save.isPending || conflict || confirmDelete || !title || !body || duplicate) return;
    const items = [...editor.library.items];
    if (creating) items.push({ title, body });
    else items[editor.index] = { title, body };
    save.mutate({ version: editor.library.version, items });
  }

  const header = confirmDelete ? "Удалить быстрый ответ?" : creating ? "Новый быстрый ответ" : editor ? "Изменить быстрый ответ" : "Быстрые ответы";
  const subtitle = editor || !target
    ? "Общие ответы для всей команды продаж и поддержки в MAX."
    : "Выберите ответ, чтобы добавить его в конец черновика. Отправьте сообщение после проверки.";
  const term = search.trim().toLowerCase();
  const results = query.data?.items.map((item, index) => ({ item, index }))
    .filter(({ item }) => item.title.toLowerCase().includes(term) || item.body.toLowerCase().includes(term));

  return <Modal title={header} subtitle={subtitle} close={close} busy={save.isPending}>
    {editor ? <form className="mx-stack mx-replies" onSubmit={submit}>
      {confirmDelete ? <p>Ответ «{editor.library.items[editor.index].title}» исчезнет из списка у всех сотрудников.</p> : <>
        <label className="field">Название
          <input required maxLength={80} value={editor.item.title} disabled={save.isPending}
            onChange={(e) => setEditor({ ...editor, item: { ...editor.item, title: e.target.value } })} />
        </label>
        {duplicate && <p role="alert">Ответ с таким названием уже есть.</p>}
        <label className="field">Текст ответа
          <textarea rows={5} required maxLength={maxLength} value={editor.item.body} disabled={save.isPending}
            onChange={(e) => setEditor({ ...editor, item: { ...editor.item, body: e.target.value } })} />
        </label>
        <small>{editor.item.body.length} из {maxLength} символов</small>
      </>}
      {save.isError && <p role="alert">{errorText(save.error)}</p>}
      <div className="dialog-actions">
        {conflict ? <Button type="button" onClick={() => { cancel(); void query.refetch(); }}>Обновить список</Button> :
          confirmDelete ? <>
            <Button type="button" disabled={save.isPending} onClick={() => { setConfirmDelete(false); save.reset(); }}>Отмена</Button>
            <Button type="button" variant="danger" disabled={save.isPending} onClick={() => save.mutate({
              version: editor.library.version, items: editor.library.items.filter((_, i) => i !== editor.index),
            })}>Удалить ответ</Button>
          </> : <>
            {!creating && <Button type="button" variant="ghost" className="mx-replies-delete" disabled={save.isPending}
              onClick={() => { setConfirmDelete(true); save.reset(); }}><Trash2 size={16} /> Удалить</Button>}
            <Button type="button" disabled={save.isPending} onClick={cancel}>Отмена</Button>
            <Button type="submit" variant="primary" disabled={save.isPending || !title || !body || duplicate}>Сохранить</Button>
          </>}
      </div>
    </form> : query.isError ? <div className="mx-stack">
      <p role="alert">{errorText(query.error)}</p>
      <Button type="button" onClick={() => void query.refetch()}>Повторить</Button>
    </div> : !query.data || !results || query.isFetching ? <p role="status">Загружаем ответы…</p> :
      <div className="mx-stack mx-replies">
        <div className="mx-row mx-replies-tools">
          <label className="mx-search"><Search size={17} />
            <input type="search" aria-label="Найти быстрый ответ" placeholder="Поиск по названию или тексту" value={search}
              onChange={(e) => { setSearch(e.target.value); setTooLong(false); }} />
          </label>
          {query.data.can_manage && <Button compact type="button" onClick={() => edit(-1)} disabled={query.data.items.length >= maxCount}>
            <Plus size={16} /> Добавить ответ
          </Button>}
        </div>
        {query.data.can_manage && query.data.items.length >= maxCount && <small>В списке уже 100 ответов. Чтобы добавить новый, удалите один из них.</small>}
        {tooLong && <p role="alert">После вставки получится больше 3900 символов. Сократите черновик или выберите другой ответ.</p>}
        {results.length === 0 ? <p className="mx-empty">{term ? "Ничего не найдено" : "Быстрых ответов пока нет"}</p> :
          <div className="mx-replies-list">
            {results.map(({ item, index }) => <div key={item.title} className="mx-replies-row">
              <button type="button" className="mx-replies-item" aria-label={(target ? "Вставить · " : "Изменить · ") + item.title}
                onClick={() => target ? insert(item) : edit(index)}>
                <span><strong>{item.title}</strong><small>{item.body}</small></span>
                {!target && <Pencil size={16} />}
              </button>
              {target && query.data.can_manage && <button type="button" className="icon-button" aria-label={"Изменить · " + item.title}
                onClick={() => edit(index)}><Pencil size={16} /></button>}
            </div>)}
          </div>}
      </div>}
  </Modal>;
}
