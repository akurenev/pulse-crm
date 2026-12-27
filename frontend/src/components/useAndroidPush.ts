import { useCallback, useEffect, useRef, useState } from "react";

import {
  disableAndroidPush, isAndroidClient, openAndroidSettings, registerAndroidPush, type AndroidPushState,
} from "../lib/android-push";
import { ApiError, remoteEnabled } from "../lib/api";
import { sendTestWebPush } from "../lib/web-push";

type Action = "sync" | "enable" | "disable" | "settings" | "test";
type Result = {
  owner: string;
  state: AndroidPushState | "loading" | "demo";
  action?: Action;
  feedback?: string;
  error?: string;
};

// Mount once per authenticated shell. The notification menu is normally closed,
// but a restored installation or a rotated token still needs to reach the CRM.
export function useAndroidPush(owner: string) {
  const active = isAndroidClient() && remoteEnabled && !!owner;
  const [result, setResult] = useState<Result>({ owner, state: "loading" });
  const operation = useRef<AbortController | null>(null);

  const run = useCallback(async (action: Action) => {
    if (!active || operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    const update = (patch: Partial<Result>) => {
      if (!controller.signal.aborted) {
        setResult((previous) => ({
          ...(previous.owner === owner ? previous : { state: "loading" as const }), ...patch, owner,
        }));
      }
    };
    update({ action, error: undefined, feedback: undefined });
    try {
      if (action === "test") {
        await sendTestWebPush();
        update({ feedback: "Проверка поставлена в очередь. Дождитесь уведомления на телефоне." });
      } else if (action === "settings") {
        await openAndroidSettings(owner);
      } else if (action === "disable") {
        await disableAndroidPush(owner);
        update({ state: "off" });
      } else {
        const state = await registerAndroidPush(owner, action, controller.signal);
        update({ state });
      }
    } catch (cause) {
      if (action === "test") {
        update({ error: cause instanceof ApiError && cause.status === 429
          ? "Проверка уже запущена. Повторите через минуту." : "Не удалось отправить уведомление." });
      } else if (action === "disable") {
        update({ state: "error", error: "Сервер не подтвердил отключение. Повторите попытку." });
      } else {
        update({ state: "error" });
      }
    } finally {
      update({ action: undefined });
      if (operation.current === controller) operation.current = null;
    }
  }, [active, owner]);

  useEffect(() => {
    if (!active) return;
    const sync = () => void run("sync");
    const onVisible = () => { if (document.visibilityState === "visible") sync(); };
    sync();
    window.addEventListener("pulse:android-token", sync);
    window.addEventListener("online", sync);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      operation.current?.abort();
      operation.current = null;
      window.removeEventListener("pulse:android-token", sync);
      window.removeEventListener("online", sync);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [active, run]);

  if (!isAndroidClient()) return null;
  const current: Result = !active ? { owner, state: "demo" }
    : result.owner === owner ? result : { owner, state: "loading" };
  return { ...current, run };
}

export type AndroidPushControl = NonNullable<ReturnType<typeof useAndroidPush>>;
