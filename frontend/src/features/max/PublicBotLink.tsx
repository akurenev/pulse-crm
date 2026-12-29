import { Check, Copy } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "../../components/Button";

export function PublicBotLink({ url, name }: { url: string; name: string }) {
  const input = useRef<HTMLInputElement>(null);
  const [result, setResult] = useState<"copied" | "manual">();

  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      setResult("copied");
    } catch {
      input.current?.focus();
      input.current?.select();
      setResult("manual");
    }
  }

  return <div className="mx-public-link">
    <label className="field">
      <span>{name}</span>
      <input ref={input} readOnly value={url} onClick={(event) => event.currentTarget.select()} />
    </label>
    <Button type="button" compact onClick={() => void copy()}>
      {result === "copied" ? <Check size={16} /> : <Copy size={16} />} Копировать
    </Button>
    <small role="status">{result === "copied" ? "Ссылка скопирована" : result === "manual" ? "Скопируйте выделенную ссылку вручную." : ""}</small>
  </div>;
}
