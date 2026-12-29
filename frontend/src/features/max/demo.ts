// The in-memory workspace lives only in the demo build. Never fall back to it on API errors.
import { contacts, initialDeals, users } from "../../data/demo";
import type { Media, Message, Priority, Queue, Ticket, Topic } from "./model";

const when = (minutes: number) => new Date(Date.now() + minutes * 60000).toISOString();
const uid = () => crypto.randomUUID();
const current = users.ak;
const queues: Queue[] = [{
  id: "help", name: "Техподдержка", version: 1, sla_minutes: { urgent: 10, high: 30, normal: 120, low: 480 }, close_hours: 48,
  members: [{ user_id: current.id, role: "dispatcher" }, { user_id: users.ek.id, role: "agent" }, { user_id: users.ib.id, role: "duty" }],
}];
const topics: Topic[] = [];
const records: Record<string, Message[]> = {};
const tickets: Ticket[] = [];

function addTopic(id: string, name: string, fields: Partial<Topic> = {}) {
  const topic: Topic = {
    id, display_name: name, connection_name: "Бот компании", channel: "max", kind: "review",
    version: 1, last_message_at: when(-15), preview: "", unread: 0, can_reply: false,
    can_transfer: true, transfer_count: 0, ...fields,
  };
  topics.push(topic);
  records[id] = [];
  return topic;
}

function media(filename: string, kind: Media["kind"], transcript?: string): Media {
  return {
    id: uid(), filename, kind, content_type: null, size_bytes: 184320, status: "ready", error: null,
    duration_seconds: kind === "audio" ? 9 : null, asr_status: transcript ? "ready" : "disabled",
    transcript: transcript ?? null, corrected_text: null, asr_error: null, version: 1,
    words: transcript?.split(". ").flatMap((phrase, n) => {
      const parts = (phrase + ".").split(" ");
      const length = 4 / parts.length;
      return parts.map((text, i) => ({ text, start: n * 5 + length * i, end: n * 5 + length * (i + 0.88) }));
    }) ?? [],
  };
}
function addMessage(topic: Topic, minutes: number, body: string, files: Media[] = [], sent = false) {
  const date = when(minutes);
  const row: Message = {
    id: uid(), topic_id: topic.id, bot: false, body, direction: sent ? "outbound" : "inbound",
    created_at: date, received_at: sent ? null : date, sent_at: sent ? date : null, channel: "max",
    status: sent ? "sent" : "received", provider_message_id: null, conversation_id: topic.id,
    media: files, last_error: null,
  };
  records[topic.id].push(row);
  if (!sent) topic.unread++;
  topic.preview = body || (files[0]?.kind === "audio" ? "Аудио · 0:09" : files[0]?.filename);
  topic.last_message_at = date;
  return row;
}
function ticket(topic: Topic, number: number, title: string, priority: Priority, remaining: number, claimed = false) {
  const row: Ticket = {
    get unread() { return topic.unread; },
    id: "request-" + number, topic_id: topic.id, number, title, priority, display_name: topic.display_name,
    status: claimed ? "in_progress" : "new", queue_id: "help", queue_name: "Техподдержка", version: 1,
    assignee_id: claimed ? current.id : null, assignee_name: claimed ? current.name : null,
    first_response_due_at: when(remaining), created_at: when(-3), last_message_at: topic.last_message_at!,
    contact_id: topic.contact_id, deal_id: topic.deal_id, deal_title: topic.deal_title,
    can_claim: !claimed, can_reply: claimed, can_manage: true, notes: [],
    members: queues[0].members.map(({ user_id }) => ({ user_id, name: Object.values(users).find((u) => u.id === user_id)?.name ?? "" })),
  };
  tickets.push(row);
  Object.assign(topic, { kind: "support", ticket_id: row.id, ticket_number: number, can_reply: claimed, can_transfer: false });
  return row;
}

const knownContact = { contact_id: "c-3", contact_name: contacts[2].name };
const linkedDeal = { deal_id: "deal-sloy", deal_title: "Кофейня «Слой»" };
const review = addTopic("review", "Демо-магазин", { contact_id: "c-1", contact_name: contacts[0].name });
addMessage(review, -22, "Хочу заказать вторую кассу.");
addMessage(review, -21, "", [media("Запись.ogg", "audio", "Нужна ещё одна касса для второй точки. Пришлите расчёт с установкой, пожалуйста")]);
addMessage(review, -20, "", [media("Спецификация.pdf", "file")]);
addMessage(addTopic("warehouse", "Учебный склад"), -27, "", [{ ...media("Запись.ogg", "audio"), asr_status: "failed" }]);
addMessage(addTopic("client", "Демо-клиент"), -32, "Не открывается смена");
const sale = addTopic("sale", "Кофейня «Слой»", { ...knownContact, ...linkedDeal, kind: "sale", can_reply: true });
addMessage(sale, -22, "Пришлите расчёт на новую кассу.");
addMessage(sale, -20, "", [media("Спецификация.pdf", "file")]);
addMessage(sale, -15, "Отправлю расчёт до конца дня.", [], true);
sale.unread = 0;
const voice = () => media("Запись.ogg", "audio", "После обновления касса не печатает чеки. На экране ошибка семнадцать");
addMessage(sale, -3, "", [voice()]);
addMessage(sale, -3, "", [media("Ошибка.png", "image")]);
const urgent = addTopic("urgent", "Учебный склад");
addMessage(urgent, -16, "Не получается начать новую смену. Что делать?");
ticket(urgent, 126, "Не открывается смена", "urgent", -6);
const help = addTopic("help", "Кофейня «Слой»", { ...knownContact, ...linkedDeal });
addMessage(help, -3, "", [voice()]);
addMessage(help, -3, "", [media("Ошибка.png", "image")]);
ticket(help, 128, "Касса не печатает чеки", "high", 27);
const standalone = addTopic("standalone", "Демо-магазин");
addMessage(standalone, -1, "", [{ ...voice(), asr_status: "processing", transcript: null, words: [] }]);
addMessage(standalone, -1, "Заявка №129 создана. Мы ответим здесь.", [], true).bot = true;
ticket(standalone, 129, "Аудио от клиента", "normal", 119);
for (const [i, title] of ["Ошибка подключения", "Обновление кассы", "Как изменить реквизиты", "Проверить версию"].entries()) {
  const subject = addTopic("request" + i, ["Демо-студия", "Демо-маркет", "Демо-кафе", "Тестовый цех"][i]);
  addMessage(subject, -45 - i, title + ". Помогите, пожалуйста.");
  const item = ticket(subject, 125 - i, title, i === 3 ? "low" : "normal", 75, true);
  if (i > 0) {
    subject.unread = 0;
    item.first_response_at = when(-33);
    addMessage(subject, -33, "Пришлите, пожалуйста, снимок экрана.", [], true);
    if (i === 1) item.status = "waiting";
  }
}

export function requestDemo(path: string, body?: object) {
  const [url, params] = path.split("?");
  const query = new URLSearchParams(params);
  const [resource, id, action] = url.slice(1).split("/");
  const payload = (body instanceof FormData ? Object.fromEntries(body) : body ?? {}) as Record<string, string>;
  const matches = (value: string) => value.toLowerCase().includes((query.get("q") ?? query.get("search") ?? "").toLowerCase());
  const filter = (key: string, value?: string | null) => !query.get(key) || query.get(key) === "all" || query.get(key) === value;
  const page = (items: unknown[]) => ({ items, next_cursor: null });
  if (url === "/max/invites/public-links") return [{ name: "MAX", url: "https://max.example.test/demo_bot" }];
  if (url === "/topics/summary") return {
    dialogs: true, support: true,
    review: topics.filter((x) => x.kind === "review").length,
    unassigned: tickets.filter((x) => x.can_claim).length,
    dialogs_unread: topics.reduce((sum, x) => sum + (x.kind === "support" ? 0 : x.unread), 0),
    support_unread: tickets.reduce((sum, x) => sum + x.unread, 0),
  };
  if (url.includes("/support/queues")) {
    if (!body) return { items: url.startsWith("/admin") ? queues : queues.map(({ id, name }) => ({ id, name, can_manage: true })) };
    const queue = queues.find((q) => url.endsWith("/" + q.id));
    if (queue) return Object.assign(queue, payload, { version: queue.version + 1 });
    queues.push({ ...(body as Queue), id: uid(), version: 1 });
    return queues.at(-1);
  }
  if (resource === "contacts" && !id) return page(contacts.filter((x) => matches(x.name)).map((x) => ({ id: x.id, first_name: x.name, last_name: "" })));
  if (resource === "deals" || action === "deals") {
    const rows = initialDeals.filter((x) => matches(x.title)).map((x) => {
      const contact = contacts.find((c) => c.name === x.contactName || (c.id === "c-3" && x.id === "deal-sloy"));
      return { ...x, stage_id: x.stageId, contact_ids: contact ? [contact.id] : [] };
    });
    return page(rows.filter((row) => !id || row.contact_ids.includes(id)));
  }
  if (resource === "max") {
    const file = Object.values(records).flat().flatMap((x) => x.media).find((x) => x.id === action)!;
    if (url.endsWith("/retry")) file.asr_status = "pending";
    else file.corrected_text = payload.text;
    return file;
  }
  if (resource === "tickets") {
    if (!id) {
      const items = tickets.filter((x) => matches(x.title + " " + x.display_name + " " + x.number)
        && filter("priority", x.priority) && filter("queue_id", x.queue_id) && filter("deal_id", x.deal_id) && filter("contact_id", x.contact_id)
        && (query.get("status") === "open" ? !["resolved", "closed"].includes(x.status) : filter("status", x.status))
        && (query.get("scope") === "unread" ? x.unread > 0 : filter("scope", x.assignee_id === current.id ? "mine" : x.assignee_id ? "" : "unassigned")));
      const due = (x: Ticket) => x.first_response_at ? Infinity : Date.parse(x.first_response_due_at);
      if (query.has("sort")) items.sort((a, b) => (due(a) - due(b)) * (query.get("sort") === "reverse" ? -1 : 1));
      return page(items);
    }
    const item = tickets.find((x) => x.id === id)!;
    if (!body) return item;
    if (action === "notes") item.notes.push({ id: uid(), body: payload.body, created_at: when(0), author_name: current.name });
    else if (action === "claim") Object.assign(item, { assignee_id: current.id, status: "in_progress" });
    else if (action === "resolve") {
      addMessage(topics.find((t) => t.id === item.topic_id)!, 0, payload.body, [], true);
      item.status = "resolved";
      item.first_response_at ??= when(0);
    } else Object.assign(item, payload);
    item.can_claim = !item.assignee_id;
    item.assignee_name = item.members.find((m) => m.user_id === item.assignee_id)?.name;
    item.can_reply = item.assignee_id === current.id && !["closed", "resolved"].includes(item.status);
    topics.find((topic) => topic.id === item.topic_id)!.can_reply = item.can_reply;
    item.version++;
    return item;
  }
  if (resource === "topics") {
    if (!id) return page(topics.filter((x) => matches(x.display_name + " " + x.preview) && filter("kind", x.kind) && filter("deal_id", x.deal_id) && filter("contact_id", x.contact_id)
      && (query.get("scope") !== "mine" || x.kind === "sale")
      && (query.get("scope") !== "unread" || (x.unread > 0 && x.kind !== "support"))));
    const topic = topics.find((t) => t.id === id)!;
    if (!action) return topic;
    if (action === "read") { topic.unread = 0; return; }
    if (action === "messages") {
      if (!body) return page(records[id]);
      const item = tickets.find((x) => x.topic_id === id);
      if (item) item.first_response_at ??= when(0);
      const file = (body as FormData).get("file");
      return addMessage(topic, 0, payload.body, file instanceof File ? [media(file.name, "file")] : [], true);
    }
    if (payload.ticket_title) {
      const selected = (body as { message_ids?: string[] }).message_ids;
      let target = topic;
      if (selected) {
        target = addTopic(uid(), topic.display_name, { contact_id: topic.contact_id });
        records[target.id] = records[id].filter((x) => selected.includes(x.id)).map((x) => ({ ...x, topic_id: target.id }));
        records[id] = records[id].filter((x) => !selected.includes(x.id));
        target.unread = records[target.id].filter((x) => x.direction === "inbound").length;
        topic.transfer_count += selected.length;
        if ((body as { link_deal?: boolean }).link_deal) Object.assign(target, { deal_id: topic.deal_id, deal_title: topic.deal_title });
      }
      const row = ticket(target, tickets.length + 130, payload.ticket_title, payload.priority as Priority, 120);
      return { topic_id: target.id, ticket_id: row.id };
    }
    Object.assign(topic, { kind: "sale", deal_id: payload.deal_id, deal_title: payload.new_deal_title || initialDeals.find((x) => x.id === payload.deal_id)?.title, can_reply: true });
    return { topic_id: id, deal_id: payload.deal_id };
  }
  throw new Error("Нет демонстрационных данных");
}
