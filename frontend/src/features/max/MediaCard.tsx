import { AudioLines, Download, FileText, Image, Pause, Play, RefreshCw, Volume2 } from "lucide-react";
import { useMemo, useRef, useState } from "react";

import { Button } from "../../components/Button";
import { remoteEnabled } from "../../lib/api";
import { change, stamp, useAction, type Media } from "./model";

function Transcript({ media, seek, expanded, editable }: { media: Media; seek: (seconds: number) => void; expanded: boolean; editable: boolean }) {
  const [open, setOpen] = useState(expanded);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const action = useAction();
  const [editVersion, setEditVersion] = useState(media.version);
  const save = (value: string | null) => action.run(async () => {
    await change("/max/media/" + media.id + "/transcript", { version: editing ? editVersion : media.version, text: value }, "patch");
    setEditing(false);
  });
  if (media.asr_status === "disabled") return null;
  if (media.asr_status === "pending" || media.asr_status === "processing") return <small className="mx-asr"><AudioLines size={15} /> Распознаём речь на сервере CRM…</small>;
  const content = media.corrected_text ?? media.transcript ?? "";
  const edit = () => { setOpen(true); setEditVersion(media.version); setText(content); setEditing(true); };
  if (media.asr_status !== "ready" && !media.corrected_text && !editing) return <div className="mx-stack">
    <p className="mx-alert">{media.asr_status === "too_long" ? "Превышена длительность для автоматической расшифровки." : media.asr_status === "no_speech" ? "Речь не обнаружена." : "Не удалось распознать речь."} Запись можно прослушать.</p>
    {editable && <div className="mx-stack">
      <Button compact onClick={edit}>Ввести текст вручную</Button>
      <Retry media={media} title="Повторить распознавание" />
    </div>}
  </div>;
  const lines: { start: number; text: string }[] = [];
  if (!media.corrected_text) {
    for (const word of media.words) {
      const line = lines.at(-1);
      if (!line || word.start - line.start > 4 || /[.!?]$/.test(line.text)) lines.push({ start: word.start, text: word.text });
      else line.text += " " + word.text;
    }
  }
  return <div className="mx-transcript">
    <button type="button" className="mx-asr" aria-expanded={open} onClick={() => setOpen(!open)}>
      <AudioLines size={16} />{open ? (media.corrected_text ? "Исправленная расшифровка" : "Авторасшифровка") : "Показать расшифровку"}
      {open && <small>Только в CRM</small>}
    </button>
    {open && (editing ? <div className="mx-stack">
      <label className="field"><span>Исправить текст</span><textarea rows={4} maxLength={50000} value={text} onChange={(e) => setText(e.target.value)} /></label>
      <div className="mx-row"><Button compact disabled={action.busy} onClick={() => setEditing(false)}>Отмена</Button>
        <Button compact variant="primary" disabled={!text.trim() || action.busy} onClick={() => void save(text.trim())}>Сохранить</Button></div>
    </div> : <>
      {lines.length ? lines.map((line, i) => <div className="mx-segment" key={i}><button onClick={() => seek(line.start)}>{stamp(line.start)}</button><span>{line.text}</span></div>) : <p>{content}</p>}
      {editable && <div className="mx-row mx-edit">
        {media.corrected_text && <button disabled={action.busy} onClick={() => void save(null)}>{media.transcript ? "Вернуть исходный текст" : "Убрать ручную расшифровку"}</button>}
        <button onClick={edit}>Исправить</button>
      </div>}
    </>)}
    {action.error && <p role="alert">{action.error}</p>}
  </div>;
}

function Retry({ media, title }: { media: Media; title: string }) {
  const action = useAction();
  return <><Button compact disabled={action.busy} onClick={() => void action.run(async () => { await change("/max/media/" + media.id + "/retry", {}); })}><RefreshCw size={14} /> {title}</Button>
    {action.error && <p role="alert">{action.error}</p>}</>;
}

function Player({ media, url, expanded, editable }: { media: Media; url: string; expanded: boolean; editable: boolean }) {
  const player = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [cursor, setCursor] = useState(0);
  const [duration, setDuration] = useState(media.duration_seconds ?? 0);
  const [error, setError] = useState("");
  // Render word timing as a seek track without downloading the audio before play.
  const marks = useMemo(() => {
    if (!media.words.length || !duration) return [];
    let index = 0;
    return Array.from({ length: 72 }, (_, i) => {
      const position = (i + .5) * duration / 72;
      while (index < media.words.length && media.words[index].end < position) index++;
      const word = media.words[index];
      if (!word || word.start > position) return 4;
      const shift = (position - word.start) / Math.max(.01, word.end - word.start);
      return 6 + Math.round(16 * Math.abs(Math.sin(Math.PI * shift * Math.ceil(word.text.length / 4))));
    });
  }, [duration, media.words]);
  async function play(position?: number) {
    const audio = player.current;
    if (!audio) return;
    if (!remoteEnabled) { setError("В деморежиме показан пример расшифровки без аудиозаписи."); return; }
    try {
      if (!audio.src) audio.src = media.content_type && !audio.canPlayType(media.content_type) ? url + "?compatible=true" : url;
      if (position !== undefined) audio.currentTime = position;
      audio.playbackRate = speed;
      setError("");
      await audio.play();
    } catch { setError("Не удалось открыть запись. Проверьте доступ к файлу."); }
  }
  return <div className="mx-player">
    <audio ref={player} preload="none" onPlaying={() => setPlaying(true)} onPause={() => setPlaying(false)}
      onTimeUpdate={(e) => setCursor(e.currentTarget.currentTime)}
      onLoadedMetadata={(e) => { if (Number.isFinite(e.currentTarget.duration)) setDuration(e.currentTarget.duration); }} />
    <div className="mx-audio">
      <button className="mx-play" aria-label={playing ? "Пауза" : "Воспроизвести запись"} onClick={() => playing ? player.current?.pause() : void play()}>
        {playing ? <Pause size={17} /> : <Play size={17} />}</button>
      <div className={"mx-track" + (marks.length ? " mx-track-words" : "")}>
        {marks.length > 0 && <div aria-hidden="true">{marks.map((height, i) => <i key={i} style={{ height, background: i / marks.length <= cursor / duration ? "var(--accent)" : "#adb9dd" }} />)}</div>}
        <input type="range" aria-label="Позиция записи" min={0} max={duration} step={0.1} value={cursor} onChange={(e) => void play(Number(e.target.value))} />
      </div>
      <small>{stamp(cursor || duration)}</small>
      <button className="mx-speed" aria-label={"Скорость воспроизведения " + speed} onClick={() => {
        const next = speed === 2 ? 1 : speed + 0.5;
        if (player.current) player.current.playbackRate = next;
        setSpeed(next);
      }}>{speed.toFixed(1).replace(".", ",")}×</button>
      {remoteEnabled && <a aria-label="Скачать запись" href={url + "?download=true"} download><Download size={15} /></a>}
    </div>
    {error && <span role="alert">{error}</span>}
    <Transcript media={media} seek={(seconds) => void play(seconds)} expanded={expanded} editable={editable} />
  </div>;
}

export function MediaCard({ media, expanded, editable }: { media: Media; expanded: boolean; editable: boolean }) {
  const url = "/api/v1/max/media/" + encodeURIComponent(media.id) + "/content";
  const [preview, setPreview] = useState(false);
  if (media.status === "ready" && media.kind === "audio") return <Player {...{ media, url, expanded, editable }} />;
  const Icon = media.kind === "image" ? Image : media.kind === "audio" ? Volume2 : FileText;
  return <div className="mx-file">
    <div className="mx-row">
      <span className={"mx-file-icon mx-file-" + media.kind}><Icon size={19} /></span>
      <div><strong>{media.filename || "Вложение"}</strong><small>{media.size_bytes ? Math.ceil(media.size_bytes / 1024) + " КБ" : ""}</small></div>
      {media.status === "ready" && remoteEnabled && <a href={url + "?download=true"} aria-label={"Скачать " + media.filename} download><Download size={16} /></a>}
    </div>
    {media.status === "ready" && remoteEnabled && ["image", "video", "sticker"].includes(media.kind) && <>
      <button className="mx-link" onClick={() => setPreview(!preview)}>{preview ? "Скрыть" : "Открыть"}</button>
      {preview && (media.kind === "video" ? <video src={url} controls /> : <img src={url + "?preview=true"} alt={media.filename} loading="lazy" />)}
    </>}
    {media.status === "ready" && editable && media.kind === "file" && media.content_type?.startsWith("audio/") && <Retry media={media} title="Распознать аудио" />}
    {media.status === "pending" && <small>Загрузка…</small>}
    {media.status === "blocked" && <p role="alert">{media.error || ((media.size_bytes ?? 0) > 20 * 1024 * 1024 ? "Превышен лимит 20 МБ" : "Файл недоступен. Попросите клиента прислать его в другом формате.")}</p>}
    {media.status === "failed" && <><p role="alert">Файл не загружен</p>{editable && <Retry media={media} title="Повторить загрузку" />}</>}
  </div>;
}
