import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { lazy, Suspense, type RefObject } from "react";

const AndroidRelease = lazy(() => import("./AndroidRelease"));

export function AndroidReleaseDialog({ returnFocus }: { returnFocus?: RefObject<HTMLButtonElement | null> }) {
  return <Dialog.Portal>
    <Dialog.Overlay className="dialog-overlay" />
    <Dialog.Content className="dialog-content android-dialog" onCloseAutoFocus={(event) => {
      if (returnFocus?.current) {
        event.preventDefault();
        returnFocus.current.focus();
      }
    }}>
      <header className="dialog-header">
        <div>
          <Dialog.Title>Приложение для Android</Dialog.Title>
          <Dialog.Description>Установка и обновление Pulse CRM</Dialog.Description>
        </div>
        <Dialog.Close className="icon-button" aria-label="Закрыть"><X size={20} /></Dialog.Close>
      </header>
      <Suspense fallback={<p role="status">Загружаем данные…</p>}><AndroidRelease /></Suspense>
    </Dialog.Content>
  </Dialog.Portal>;
}
