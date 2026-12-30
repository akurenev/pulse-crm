// Demo-only history. The current workload follows changes made in the demo inbox.
import { users } from "../../data/demo";
import type { SupportAgent, SupportReport } from "./analytics";
import { requestDemo } from "./demo";
import type { Ticket } from "./model";

export function demoAnalytics(days: number, queue: string, timezone: string): SupportReport {
  const now = new Date();
  const today = new Intl.DateTimeFormat("sv-SE", { timeZone: timezone }).format(now);
  const start = Date.parse(today) - 86400000 * (days - 1);
  const { items } = requestDemo("/tickets?status=all") as { items: Ticket[] };
  const tickets = items.filter(ticket => !queue || ticket.queue_id === queue);
  const daily = Array.from({ length: days }, (_, i) => {
    const previous = days - i - 1;
    const include = !queue || queue === "help";
    const opened = include ? [6, 10, 6, 12, 10, 7, 8][previous % 7] : 0;
    const finished = include ? [6, 11, 7, 13, 8, 9, 5][previous % 7] : 0;
    return { date: new Date(start + i * 86400000).toISOString().slice(0, 10), opened, finished };
  });
  const history = daily.reduce((sum, day) => sum + day.finished, 0);
  const arrivals = daily.reduce((sum, day) => sum + day.opened, 0);
  const agents = new Map<string | null, SupportAgent>();
  function agent(id: string | null, name: string | null) {
    if (!agents.has(id)) agents.set(id, { id, name, active: 0, waiting: 0, overdue: 0, finished: 0 });
    return agents.get(id)!;
  }
  if (history) {
    const share = Math.floor(history / 3);
    agent(users.ak.id, users.ak.name).finished = share;
    agent(users.ek.id, users.ek.name).finished = history - share;
  }
  let answered = arrivals;
  let evaluated = arrivals;
  let on_time = Math.round(arrivals * 0.94);
  for (const ticket of tickets) {
    const row = agent(ticket.assignee_id ?? null, ticket.assignee_name ?? null);
    const due = Date.parse(ticket.first_response_due_at);
    const finished = ["closed", "resolved"].includes(ticket.status);
    const overdue = !ticket.first_response_at && due <= now.getTime();
    daily[days - 1].opened++;
    if (finished) {
      daily[days - 1].finished++;
      row.finished++;
    } else {
      row.active++;
      if (ticket.status === "waiting") row.waiting++;
      if (overdue) row.overdue++;
    }
    if (finished || overdue || ticket.first_response_at) evaluated++;
    if (ticket.first_response_at) {
      answered++;
      if (Date.parse(ticket.first_response_at) <= due) on_time++;
    }
  }
  return {
    as_of: now.toISOString(), timezone, daily, answered, evaluated, on_time,
    average_seconds: answered ? 825 : null,
    agents: Array.from(agents.values()).sort((a, b) => b.active - a.active),
  };
}
