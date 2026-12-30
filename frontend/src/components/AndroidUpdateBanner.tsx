import * as Dialog from "@radix-ui/react-dialog";
import { useQuery } from "@tanstack/react-query";
import { Download, X } from "lucide-react";
import { useState } from "react";

import { downloadPath, installedBuild, releaseOptions } from "../lib/android-release";
import { useAuth } from "../state/auth-store";
import { AndroidReleaseDialog } from "./AndroidReleaseDialog";
import "./AndroidUpdateBanner.css";

export default function AndroidUpdateBanner() {
  const { session } = useAuth();
  const build = installedBuild(navigator.userAgent);
  const options = releaseOptions(session?.workspace.id);
  const { data, isError } = useQuery({
    ...options,
    enabled: options.enabled && build !== null,
    refetchInterval: 5 * 60_000,
  });
  const [hidden, setHidden] = useState<number>();
  if (!session || !build || !data || isError || !downloadPath.test(data.download_path)
    || data.version_code <= build || hidden === data.version_code) return null;

  return <Dialog.Root>
    <aside className="android-update" aria-label="Обновление Android">
      <Download size={18} aria-hidden="true" />
      <span role="status">Доступна версия {data.version_name}</span>
      <Dialog.Trigger className="button button--compact button--primary">Обновить</Dialog.Trigger>
      <button className="icon-button" aria-label="Напомнить при следующем запуске" onClick={() => setHidden(data.version_code)}>
        <X size={18} />
      </button>
    </aside>
    <AndroidReleaseDialog />
  </Dialog.Root>;
}
