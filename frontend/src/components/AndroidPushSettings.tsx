import { BellOff, Check, LoaderCircle, Send } from "lucide-react";

import { PushMailSubject } from "./PushMailSubject";
import type { AndroidPushControl } from "./useAndroidPush";

const messages = {
  loading: ["Проверяем уведомления", "Проверяем подключение к CRM."],
  demo: ["Уведомления недоступны в деморежиме", "Войдите на сервер вашей CRM."],
  on: ["Уведомления Android включены", "Напоминания и уведомления о письмах, диалогах и заявках приходят и при закрытой CRM."],
  off: ["Уведомления Android выключены", "Включите уведомления о письмах, диалогах и заявках, чтобы получать их на телефоне."],
  blocked: ["Уведомления заблокированы", "Разрешите уведомления для Pulse CRM в настройках Android."],
  disabled: ["Отправка отключена на сервере", "Попросите администратора проверить Firebase и обработчик уведомлений."],
  paused: ["Отправка приостановлена на сервере", "Повторите проверку позже или отключите уведомления на телефоне."],
  unavailable: ["Нужно обновление", "Обновите приложение Pulse CRM и Android System WebView."],
  play_services: ["Недоступны сервисы Google Play", "Установите или обновите сервисы Google Play на устройстве."],
  firebase: ["Не удалось подключиться к Firebase", "Проверьте интернет и настройки проекта у администратора."],
  restart: ["Перезапустите приложение", "Изменились настройки уведомлений. Закройте Pulse CRM и откройте снова."],
  error: ["Подключение не подтверждено", "Проверьте интернет и повторите настройку уведомлений."],
};

export function AndroidPushSettings({ control }: { control: AndroidPushControl }) {
  const { state, action, feedback, error, run } = control;
  const [label, hint] = messages[state];
  const busy = Boolean(action);
  const tone = state === "on" ? "on" : state === "loading" ? "loading" : ["off", "demo"].includes(state) ? "off" : "error";
  return <section className="push-settings push-settings--android" aria-label="Уведомления Android">
    <div className={`push-settings__status push-settings__status--${tone}`} role="status">
      {busy ? <LoaderCircle size={16} className="push-settings__spinner" /> : state === "on" ? <Check size={16} /> : <BellOff size={16} />}
      <strong>{label}</strong>
    </div>
    <p>{hint}</p>
    {state === "on" && action !== "sync" && action !== "disable" &&
      <PushMailSubject key={control.owner} androidOwner={control.owner} disabled={busy} />}
    {error && <small className="push-settings__error" role="alert">{error}</small>}
    {feedback && <small className="push-settings__success" role="status">{feedback}</small>}
    <div className="push-settings__actions">
      {state === "off" && <button type="button" disabled={busy} onClick={() => void run("enable")}>
        {action === "enable" ? "Подключаем…" : "Включить"}</button>}
      {state === "blocked" && <button type="button" disabled={busy} onClick={() => void run("settings")}>Настройки Android</button>}
      {["error", "firebase", "play_services", "disabled", "paused"].includes(state) && <button type="button" disabled={busy} onClick={() => void run("sync")}>Повторить</button>}
      {["on", "error", "blocked", "paused", "firebase", "play_services", "restart"].includes(state) &&
        <button type="button" disabled={busy} onClick={() => void run("disable")}>Выключить</button>}
      {state === "on" && <button type="button" disabled={busy} className="push-settings__test" onClick={() => void run("test")}>
        <Send size={14} />Проверить</button>}
    </div>
  </section>;
}
