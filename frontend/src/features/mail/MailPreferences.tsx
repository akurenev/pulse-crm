import { ArrowDown, ArrowUp } from "lucide-react";
import { useState, type FormEvent } from "react";

import { Button } from "../../components/Button";
import { ApiError, remoteEnabled } from "../../lib/api";
import type { MailAccount, MailAccountPreferences } from "../../types/mail";
import { MailDialog } from "./MailDialogs";
import { mailError } from "./helpers";
import "./mail-preferences.css";

interface Props {
  accounts: MailAccount[];
  onSave: (preferences: MailAccountPreferences) => Promise<void>;
  onReload: () => Promise<MailAccount[]>;
  onClose: () => void;
}

function eligible(account: MailAccount) {
  return account.status !== "disabled" && (!remoteEnabled || account.has_credentials);
}

function initialDefault(accounts: MailAccount[]) {
  const connected = accounts.filter(eligible);
  return (connected.find((row) => row.is_default) ?? connected[0])?.id ?? null;
}

export function MailPreferences({ accounts, onSave, onReload, onClose }: Props) {
  // Keep edits independent of the background account refresh until saved.
  const [rows, setRows] = useState(accounts);
  const [defaultId, setDefaultId] = useState(() => initialDefault(accounts));
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [announcement, setAnnouncement] = useState("");

  function move(index: number, delta: -1 | 1, button: HTMLButtonElement) {
    const target = index + delta;
    const next = [...rows];
    [next[index], next[target]] = [next[target], next[index]];
    setRows(next);
    setAnnouncement(`${next[target].email}, позиция ${target + 1} из ${rows.length}`);
    requestAnimationFrame(() => {
      if (!button.isConnected) return;
      const focus = button.disabled ? button.parentElement?.querySelector("button:enabled") : button;
      if (focus instanceof HTMLButtonElement) focus.focus();
      button.closest("li")?.scrollIntoView?.({ block: "nearest" });
    });
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    setPending(true);
    try {
      await onSave({ account_ids: rows.map((row) => row.id), default_account_id: defaultId });
      onClose();
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        try {
          const current = await onReload();
          setRows(current);
          setDefaultId(initialDefault(current));
          setError("Список ящиков изменился. Проверьте обновлённый список и задайте настройки заново.");
        } catch {
          setError("Не удалось обновить список ящиков. Проверьте подключение и откройте настройки заново.");
        }
      } else {
        setError(mailError(cause));
      }
    } finally {
      setPending(false);
    }
  }

  return <MailDialog title="Порядок и основной ящик"
    description="Стрелками измените порядок ящиков. Отметьте ящик, который откроется при следующем входе в почту."
    onClose={() => { if (!pending) onClose(); }}>
    <form className="mail-preferences" onSubmit={(event) => void save(event)}>
      {error && <div className="mail-alert" role="alert">{error}</div>}
      <ol aria-label="Порядок ящиков">
        {rows.map((row, index) => {
          const selected = row.id === defaultId;
          return <li key={row.id} className={selected ? "is-default" : undefined}>
            <label>
              <input type="radio" name="default-mailbox" aria-label={`Основной ящик — ${row.email}`}
                checked={selected} disabled={pending || !eligible(row)}
                onChange={() => setDefaultId(row.id)} />
              <span>
                <strong>{row.email}</strong>
                <small>{!eligible(row) ? "Отключён" : selected ? "Основной" : row.display_name}</small>
              </span>
            </label>
            <div className="mail-preferences__arrows">
              <button className="icon-button" type="button" title="Переместить выше"
                aria-label={`Переместить выше — ${row.email}`} disabled={pending || index === 0}
                onClick={(event) => move(index, -1, event.currentTarget)}><ArrowUp size={18} /></button>
              <button className="icon-button" type="button" title="Переместить ниже"
                aria-label={`Переместить ниже — ${row.email}`} disabled={pending || index === rows.length - 1}
                onClick={(event) => move(index, 1, event.currentTarget)}><ArrowDown size={18} /></button>
            </div>
          </li>;
        })}
      </ol>
      <span className="sr-only" aria-live="polite">{announcement}</span>
      {!defaultId && <p>Чтобы выбрать основной ящик, подключите хотя бы один из них.</p>}
      <div className="dialog-actions">
        <Button type="button" disabled={pending} onClick={onClose}>Отмена</Button>
        <Button variant="primary" type="submit" disabled={pending || !rows.length}>
          {pending ? "Сохраняем…" : "Сохранить"}
        </Button>
      </div>
    </form>
  </MailDialog>;
}
