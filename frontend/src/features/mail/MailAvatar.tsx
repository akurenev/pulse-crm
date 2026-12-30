export function MailAvatar({ name }: { name: string }) {
  const initials = name.split(/[\s.@_-]+/).filter(Boolean).slice(0, 2).map((part) => Array.from(part)[0]).join("");
  const tone = Array.from(name).reduce((sum, char) => sum + char.charCodeAt(0), 0) % 5;
  return <span aria-hidden="true" className={`mail-avatar mail-avatar--${tone}`}>{initials.toLocaleUpperCase("ru")}</span>;
}
