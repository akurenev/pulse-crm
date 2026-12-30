import { LoaderCircle } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { androidMailSubjectBinding } from "../lib/android-push";
import { api } from "../lib/api";
import { getCurrentPushSubscription } from "../lib/web-push";

// These identifiers are capabilities for one subscription. Resolve them only
// during a request, never in a URL, component state or a query cache.
async function requestPreference(owner: string | undefined, signal: AbortSignal, show?: boolean) {
  const update = show === undefined ? {} : { show_mail_subject: show };
  let response: { show_mail_subject: boolean };
  if (owner !== undefined) {
    const binding = await androidMailSubjectBinding(owner);
    signal.throwIfAborted();
    if (binding === null) return null;
    response = await api.post("/push/android/subscriptions/mail-subject", { binding, ...update });
  } else {
    const current = await getCurrentPushSubscription();
    signal.throwIfAborted();
    if (!current?.endpoint) throw new Error("No web push subscription");
    response = await api.post("/push/subscriptions/mail-subject", { endpoint: current.endpoint, ...update });
  }
  if (typeof response?.show_mail_subject !== "boolean") throw new Error("Invalid push preference");
  return response.show_mail_subject;
}

type Preference =
  | { state: "loading" | "unsupported" | "loadError" | "saveError" }
  | { state: "ready" | "saving"; enabled: boolean };

export function PushMailSubject({ androidOwner, disabled }: { androidOwner?: string; disabled: boolean }) {
  const hintId = useId();
  const [preference, setPreference] = useState<Preference>({ state: "loading" });
  const current = useRef<AbortController | null>(null);
  const sync = useCallback(async (show?: boolean) => {
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    setPreference(show === undefined ? { state: "loading" } : { state: "saving", enabled: !show });
    try {
      const enabled = await requestPreference(androidOwner, controller.signal, show);
      if (!controller.signal.aborted) {
        setPreference(enabled === null ? { state: "unsupported" } : { state: "ready", enabled });
      }
    } catch {
      if (!controller.signal.aborted) setPreference({ state: show === undefined ? "loadError" : "saveError" });
    }
  }, [androidOwner]);

  useEffect(() => {
    void sync();
    return () => current.current?.abort();
  }, [sync]);

  if (preference.state === "unsupported") {
    return <small className="push-subject__hint">Чтобы показывать тему письма, обновите приложение Pulse CRM.</small>;
  }
  if (preference.state === "loading") {
    return <small className="push-subject__hint" role="status">Проверяем показ темы письма…</small>;
  }
  if (!("enabled" in preference)) {
    return <div className="push-subject push-subject--error">
      <small className="push-settings__error" role="alert">
        {preference.state === "saveError" ? "Изменение не подтверждено." : "Не удалось проверить показ темы письма."}
      </small>
      <button type="button" disabled={disabled} onClick={() => void sync()}>Проверить настройку</button>
    </div>;
  }
  const saving = preference.state === "saving";
  return <div className="push-subject">
    <button type="button" role="switch" aria-checked={preference.enabled} aria-describedby={hintId}
      aria-busy={saving} disabled={saving || disabled} onClick={() => void sync(!preference.enabled)}>
      Показывать тему письма
      {saving && <LoaderCircle size={15} className="push-settings__spinner" aria-hidden="true" />}
      <span className="push-subject__track" aria-hidden="true" />
    </button>
    <small id={hintId} className="push-subject__hint">
      Тема может быть видна на экране блокировки этого устройства.
      {androidOwner !== undefined && " Тема передаётся через Firebase."}
    </small>
  </div>;
}
