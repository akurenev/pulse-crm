import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { api, ApiError, remoteEnabled } from "../../lib/api";
import type { ApiMessage, CursorPage } from "../../types/api";

export type Priority = "urgent" | "high" | "normal" | "low";
export type Status = "new" | "in_progress" | "waiting" | "resolved" | "closed";
export const priorities = { urgent: "Срочный", high: "Высокий", normal: "Обычный", low: "Низкий" };
export const statuses = { new: "Новая", in_progress: "В работе", waiting: "Ждём клиента", resolved: "Решена", closed: "Закрыта" };
export const roles = { dispatcher: "Диспетчер", duty: "Дежурный", agent: "Специалист" };

export interface Queue {
  id: string;
  name: string;
  can_manage?: boolean;
  version: number;
  members: { user_id: string; role: keyof typeof roles }[];
  sla_minutes: Record<Priority, number>;
  close_hours: number;
}

export interface Topic {
  id: string;
  kind: "review" | "sale" | "support";
  channel: "max";
  connection_name: string;
  display_name: string;
  contact_id?: string | null;
  contact_name?: string | null;
  deal_id?: string | null;
  deal_title?: string | null;
  ticket_id?: string | null;
  ticket_number?: number | null;
  queue_id?: string | null;
  version: number;
  last_message_at?: string | null;
  preview: string;
  unread: number;
  can_reply: boolean;
  can_transfer: boolean;
  transfer_count: number;
}

export interface Ticket {
  id: string;
  unread: number;
  number: number;
  title: string;
  topic_id: string;
  queue_id: string;
  queue_name: string;
  display_name: string;
  contact_id?: string | null;
  deal_id?: string | null;
  deal_title?: string | null;
  status: Status;
  priority: Priority;
  assignee_id?: string | null;
  assignee_name?: string | null;
  can_manage: boolean;
  can_claim: boolean;
  can_reply: boolean;
  version: number;
  created_at: string;
  first_response_due_at: string;
  first_response_at?: string | null;
  last_message_at: string;
  notes: { id: string; author_name: string; body: string; created_at: string }[];
  members: { user_id: string; name: string }[];
}

export interface Media {
  id: string;
  kind: "audio" | "video" | "image" | "file" | "sticker" | "unsupported";
  filename: string;
  content_type: string | null;
  size_bytes: number | null;
  status: "pending" | "ready" | "failed" | "blocked";
  error: string | null;
  duration_seconds: number | null;
  asr_status: "disabled" | "pending" | "processing" | "ready" | "no_speech" | "failed" | "too_long";
  asr_error: string | null;
  transcript: string | null;
  corrected_text: string | null;
  words: { text: string; start: number; end: number }[];
  version: number;
}

export interface Message extends Omit<ApiMessage, "status"> {
  status: ApiMessage["status"] | "unknown" | "sending";
  topic_id: string;
  bot: boolean;
  reply_to_id?: string | null;
  media: Media[];
}

export interface RouteResult {
  topic_id: string | null;
  ticket_id: string | null;
  deal_id: string | null;
}

type Summary = {
  dialogs: boolean;
  support: boolean;
  review: number;
  unassigned: number;
  dialogs_unread: number;
  support_unread: number;
};
export const queryPath = (path: string, params: Record<string, string | null | undefined>) => {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) if (value) query.set(name, value);
  return query.size ? path + "?" + query : path;
};

export function useSearchValue(value: string) {
  const [search, setSearch] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(value.trim()), 220);
    return () => window.clearTimeout(timer);
  }, [value]);
  return search;
}

async function read<T>(path: string, signal: AbortSignal): Promise<T> {
  if (remoteEnabled) return api.get<T>(path, { signal });
  return structuredClone((await import("./demo")).requestDemo(path)) as T;
}

export async function change<T>(path: string, body: object, method: "post" | "patch" = "post"): Promise<T> {
  if (!remoteEnabled) return (await import("./demo")).requestDemo(path, body) as T;
  if (body instanceof FormData) return api.upload<T>(path, body);
  return api[method]<T>(path, body);
}

export function useMax<T>(path: string, enabled = true) {
  return useQuery({
    queryKey: ["max", path], queryFn: ({ signal }) => read<T>(path, signal), enabled, retry: false,
  });
}

export function unreadLabel(count?: number) {
  return count ? `Непрочитанных сообщений: ${count}` : undefined;
}

export function useSummary() {
  return useMax<Summary>("/topics/summary");
}

export function useQueues(admin = false) {
  return useMax<{ items: Queue[] }>(admin ? "/admin/support/queues" : "/support/queues");
}

export function usePages<T>(path: string, enabled = true) {
  const result = useInfiniteQuery({
    queryKey: ["max", "pages", path], enabled, retry: false, initialPageParam: "",
    queryFn: ({ signal, pageParam }) => read<CursorPage<T>>(path + (pageParam ? (path.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(pageParam) : ""), signal),
    getNextPageParam: (page) => page.next_cursor,
  });
  const pages = result.data?.pages ?? [];
  return { ...result, items: (path.startsWith("/topics/") && path.includes("/messages") ? [...pages].reverse() : pages).flatMap((p) => p.items) };
}

export function errorText(error: unknown) {
  if (error instanceof ApiError) {
    const detail = (error.details as { detail?: unknown } | undefined)?.detail;
    if ([409, 422].includes(error.status) && typeof detail === "string" && /^[А-ЯЁ]/.test(detail)) return detail;
    if (error.status === 409) return "Данные изменились. Проверьте актуальную версию перед повтором.";
    if ([403, 404].includes(error.status)) return "Запись недоступна. Возможно, изменились права доступа.";
    if (error.status === 413) return "Размер файла превышает 20 МБ.";
    if (error.status === 422) return "Проверьте поля формы и формат вложения.";
  }
  return "Не удалось выполнить запрос. Проверьте соединение и повторите попытку.";
}

export function useAction() {
  const cache = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await fn();
      await cache.invalidateQueries({ queryKey: ["max"] });
    } catch (e) {
      setError(errorText(e));
      if (e instanceof ApiError && [403, 404, 409].includes(e.status)) {
        await cache.invalidateQueries({ queryKey: ["max"] });
      }
    } finally {
      setBusy(false);
    }
  }
  return { run, error, busy };
}

export function time(value?: string | null, timeZone?: string) {
  return value ? new Date(value).toLocaleTimeString("ru-RU", { timeZone, hour: "2-digit", minute: "2-digit" }) : "";
}

export function stamp(sec: number) {
  return Math.floor(sec / 60) + ":" + String(Math.floor(sec % 60)).padStart(2, "0");
}

export function messageText(m: Message) {
  return m.body || m.media.map((a) => a.kind === "audio" ? "Аудио · " + stamp(a.duration_seconds ?? 0) : a.filename).join(", ") || "Вложение";
}
