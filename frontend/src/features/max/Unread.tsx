import { Mail } from "lucide-react";

import { unreadLabel } from "./model";

export function UnreadBadge({ count }: { count?: number }) {
  if (!count) return null;
  const label = unreadLabel(count);
  return <span className="nav-count" role="img" aria-label={label} title={label}>{count > 99 ? "99+" : count}</span>;
}

export function UnreadFilter({ count, active, toggle }: { count?: number; active: boolean; toggle: () => void }) {
  return <button type="button" className="mx-unread-filter" aria-label="Непрочитанные сообщения"
    aria-pressed={active} aria-description={unreadLabel(count)} onClick={toggle}
    title={active ? "Снять фильтр непрочитанных" : "Показать только непрочитанные"}>
    <Mail size={17} aria-hidden="true" />
    <UnreadBadge count={count} />
  </button>;
}
