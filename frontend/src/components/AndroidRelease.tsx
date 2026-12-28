import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, Download, FileBox, Upload } from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { useRef, useState, type MouseEvent } from "react";

import { isAndroidClient } from "../lib/android-push";
import { api, ApiError, remoteEnabled } from "../lib/api";
import { useAuth } from "../state/auth-store";
import { Button } from "./Button";
import "./AndroidRelease.css";

const endpoint = "/android/release";
const apkType = "application/vnd.android.package-archive";
const maxSize = 20 * 1024 * 1024;
const downloadPath = /^\/api\/v1\/android\/download\/[A-Za-z0-9_-]{43}\/Pulse-CRM\.apk$/;

interface Release {
  version_name: string;
  version_code: number;
  size_bytes: number;
  sha256: string;
  published_at: string;
  download_path: string;
}

function sizeLabel(bytes: number) {
  return `${(bytes / 1024 / 1024).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} МБ`;
}

function errorText(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 413) return "Файл слишком большой. Выберите APK до 20 МБ.";
    if (error.status === 401 || error.status === 403) return "Проверьте права доступа и войдите в CRM заново.";
    const detail = (error.details as { detail?: unknown } | undefined)?.detail;
    if (typeof detail === "string") return detail;
  }
  return "Не удалось обновить публикацию. Проверьте соединение и попробуйте ещё раз.";
}

export default function AndroidRelease() {
  const { session } = useAuth();
  const canPublish = session?.user.role === "owner" || session?.user.role === "admin";
  const queryClient = useQueryClient();
  const queryKey = ["android-release", session?.workspace.id];
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => api.get<Release | null>(endpoint, { signal }),
    enabled: remoteEnabled,
    gcTime: 0,
    staleTime: 0,
    retry: false,
    refetchOnWindowFocus: true,
  });
  const [notice, setNotice] = useState("");

  if (!remoteEnabled) return <p>В деморежиме публикация и скачивание APK недоступны.</p>;
  if (query.isPending) return <p role="status">Проверяем доступную версию…</p>;
  const release = query.data;
  if (query.isError || (release && !downloadPath.test(release.download_path))) {
    return <div className="android-release">
      <p role="alert">Не удалось получить данные о приложении.</p>
      <Button onClick={() => void query.refetch()}>Попробовать ещё раз</Button>
    </div>;
  }

  async function publish(file: File | null) {
    let next: Release | null = null;
    if (file) next = await api.putBlob<Release>(endpoint, file, apkType);
    else await api.delete(endpoint);
    await queryClient.cancelQueries({ queryKey });
    queryClient.setQueryData(queryKey, next);
    setNotice(next ? "APK опубликован. Новый QR-код доступен сотрудникам." : "Публикация снята. Ссылка больше не действует.");
  }

  return (
    <div className="android-release">
      {release ? <DownloadPanel key={release.download_path} release={release} /> : (
        <div className="android-release__empty">
          <FileBox size={28} aria-hidden="true" />
          <div>
            <strong>Приложение пока не опубликовано</strong>
            <p>Когда администратор загрузит APK, здесь появятся QR-код и ссылка для скачивания.</p>
          </div>
        </div>
      )}
      {notice && <p className="android-release__notice" role="status"><Check size={17} aria-hidden="true" />{notice}</p>}
      {canPublish && (
        <Publisher key={`publisher-${release?.download_path}`} published={!!release} publish={publish} onStart={() => setNotice("")} />
      )}
    </div>
  );
}

function DownloadPanel({ release }: { release: Release }) {
  const url = window.location.origin + release.download_path;
  const [copyState, setCopyState] = useState<"idle" | "copied" | "manual">("idle");
  const native = isAndroidClient();
  const bridge = (window as Window & { PulseDownload?: { postMessage: (value: string) => void } }).PulseDownload;
  const [browserRequired, setBrowserRequired] = useState(native && (!bridge || location.protocol !== "https:"));

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(url);
      setCopyState("copied");
    } catch {
      setCopyState("manual");
    }
  }

  function download(event: MouseEvent<HTMLAnchorElement>) {
    if (!native) return;
    event.preventDefault();
    try {
      if (bridge) bridge.postMessage(JSON.stringify({ url, name: "Pulse-CRM.apk" }));
      else setBrowserRequired(true);
    } catch {
      setBrowserRequired(true);
    }
  }

  return (
    <>
      <div className="android-release__download">
        <QRCodeSVG value={url} size={200} level="M" marginSize={4} role="img" aria-label="QR-код для скачивания APK" />
        <div>
          <strong>Pulse CRM {release.version_name}</strong>
          <p>Сборка {release.version_code} · {sizeLabel(release.size_bytes)} · <time dateTime={release.published_at}>{new Date(release.published_at).toLocaleDateString("ru-RU")}</time></p>
          <p>{browserRequired ? "Скопируйте ссылку и откройте её в браузере телефона." : "Наведите камеру телефона на QR-код или скачайте файл на это устройство."}</p>
          <div className="android-release__actions">
            {!browserRequired && <a href={url} download="Pulse-CRM.apk" rel="noreferrer" onClick={download} className="button button--primary"><Download size={17} /> Скачать APK</a>}
            <Button onClick={() => void copyLink()} variant={browserRequired ? "primary" : "secondary"} aria-live="polite">
              {copyState === "copied" ? <><Check size={16} /> Ссылка скопирована</> : <><Copy size={16} /> Скопировать ссылку</>}
            </Button>
          </div>
          {copyState === "manual" && <label>Скопируйте ссылку вручную
            <input value={url} readOnly onFocus={(event) => event.currentTarget.select()} />
          </label>}
        </div>
      </div>
      <p>Любой, у кого есть ссылка или QR-код, может скачать APK без входа в CRM.</p>
      <details>
        <summary>Контрольная сумма SHA-256</summary>
        <code>{release.sha256}</code>
      </details>
    </>
  );
}

interface PublisherProps {
  published: boolean;
  publish: (file: File | null) => Promise<void>;
  onStart: () => void;
}

function Publisher({ published, publish, onStart }: PublisherProps) {
  const picker = useRef<HTMLInputElement>(null);
  const [action, setAction] = useState<File | "remove" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const removing = action === "remove";

  function select(value: typeof action) {
    onStart();
    setError("");
    if (value instanceof File && (!value.name.toLowerCase().endsWith(".apk") || !value.size || value.size > maxSize)) {
      setError("Выберите непустой файл .apk до 20 МБ.");
      return;
    }
    setAction(value);
  }

  async function confirm() {
    if (!action || busy) return;
    setBusy(true);
    setError("");
    try {
      await publish(removing ? null : action);
      setAction(null);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="android-release__publish">
      <strong>{removing ? "Снять приложение с публикации?" : "Публикация APK"}</strong>
      {!action ? (
        <>
          <p>Выберите подписанный APK Pulse CRM до 20 МБ.</p>
          <input hidden type="file" aria-label="Выбрать APK" accept={`.apk,${apkType}`} ref={picker}
            onChange={(event) => { select(event.target.files?.[0] ?? null); event.target.value = ""; }} />
          <div className="android-release__actions">
            <Button variant={published ? "secondary" : "primary"} onClick={() => picker.current?.click()}>
              <Upload size={16} /> {published ? "Заменить APK" : "Выбрать APK"}
            </Button>
            {published && <Button variant="ghost" onClick={() => select("remove")}>Снять с публикации</Button>}
          </div>
        </>
      ) : (
        <>
          {!removing && <p className="android-release__selection">{action.name} · {sizeLabel(action.size)}</p>}
          <p>{published
            ? "Текущая ссылка и QR-код перестанут работать."
            : "После публикации любой, у кого есть ссылка или QR-код, сможет скачать файл без входа в CRM."}</p>
          {!published && <p>Первая публикация закрепит сертификат подписи. Для обновлений понадобится тот же ключ.</p>}
          <div className="android-release__actions">
            <Button disabled={busy} variant={removing ? "danger" : "primary"} onClick={() => void confirm()}>
              {removing ? (busy ? "Снимаем…" : "Подтвердить") : (busy ? "Проверяем APK…" : "Опубликовать")}
            </Button>
            <Button disabled={busy} onClick={() => select(null)}>Отмена</Button>
          </div>
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
