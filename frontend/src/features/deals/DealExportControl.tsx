import * as Dialog from "@radix-ui/react-dialog";
import { useQuery } from "@tanstack/react-query";
import { Download, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { Button } from "../../components/Button";
import { api, ApiError, remoteEnabled } from "../../lib/api";
import type { Pipeline } from "../../types/crm";

interface ExportPipelines {
  pipeline: Pipeline;
  pipelines: Pipeline[];
}

function ExportPeriod({ saving }: { saving: boolean }) {
  const [byDate, setByDate] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const now = new Date();
  const month = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  const reversed = Boolean(from && to && from > to);

  return <fieldset className="export-period" disabled={saving}>
    <legend className="sr-only">Период выгрузки</legend>
    <div className="export-period__switch">
      <button type="button" aria-pressed={!byDate} onClick={() => setByDate(false)}>За месяц</button>
      <button type="button" aria-pressed={byDate} onClick={() => setByDate(true)}>По датам</button>
    </div>
    <label className="field" hidden={byDate}>
      <span>Месяц</span>
      <input name="month" type="month" required defaultValue={month} disabled={byDate} />
    </label>
    <div hidden={!byDate}>
      <div className="export-period__dates">
        <label className="field">
          <span>Дата начала</span>
          <input type="date" name="date_from" required disabled={!byDate} onChange={(event) => setFrom(event.target.value)} />
        </label>
        <label className="field">
          <span>Дата окончания (включительно)</span>
          <input type="date" name="date_to" required disabled={!byDate} min={from} aria-invalid={reversed} onChange={(event) => setTo(event.target.value)} />
        </label>
      </div>
      {reversed ? <p role="alert" className="form-error">Дата окончания не может быть раньше даты начала.</p> : null}
    </div>
  </fieldset>;
}

function ExportStages({ pipeline, pipelines, saving }: ExportPipelines & { saving: boolean }) {
  const [pipelineId, setPipelineId] = useState(pipeline.id);
  const [selected, setSelected] = useState<string[]>([]);
  const groups = pipelineId ? pipelines.filter((item) => item.id === pipelineId) : pipelines;

  return <>
    <label className="field">
      <span>Воронка</span>
      <select name="pipeline_id" value={pipelineId} disabled={saving} onChange={(event) => {
        setPipelineId(event.target.value);
        setSelected([]);
      }}>
        <option value="">Все воронки</option>
        {pipelines.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
    </label>
    <fieldset className="export-stages" aria-label="Статусы сделки" disabled={saving}>
      <div className="export-stages__header">
        <span>Статусы сделки</span>
        {selected.length ? <>
          <span>Выбрано {selected.length}</span>
          <button type="button" onClick={() => setSelected([])}>Сбросить</button>
        </> : <span>Все статусы</span>}
      </div>
      <div className="export-stages__list">
        {groups.map((group) => (
          <fieldset key={group.id}>
            {!pipelineId ? <legend>{group.name}</legend> : null}
            <div className="export-stages__grid">
              {group.stages.map((stage) => (
                <label key={stage.id}>
                  <input type="checkbox" name="stage_ids" value={stage.id} checked={selected.includes(stage.id)}
                    onChange={(event) => setSelected(event.target.checked
                      ? [...selected, stage.id]
                      : selected.filter((id) => id !== stage.id))} />
                  {stage.name}
                </label>
              ))}
            </div>
          </fieldset>
        ))}
      </div>
    </fieldset>
  </>;
}

export function DealExportControl({ pipeline, pipelines }: ExportPipelines) {
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const downloadController = useRef<AbortController | null>(null);
  const policy = useQuery({
    queryKey: ["crm-export-policy"],
    queryFn: ({ signal }) => api.get<{ enabled: boolean }>("/admin/security/export-policy", { signal }),
    enabled: remoteEnabled && open,
  });
  useEffect(() => () => downloadController.current?.abort(), []);

  async function download(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const month = form.get("month");
    const dateFrom = form.get("date_from");
    const dateTo = form.get("date_to");
    const controller = new AbortController();
    downloadController.current = controller;
    setSaving(true);
    setError("");
    try {
      const blob = await api.postBlob("/deals/export", {
        ...(month ? { month } : { date_from: dateFrom, date_to: dateTo }),
        date_field: form.get("date_field"),
        pipeline_id: form.get("pipeline_id") || null,
        stage_ids: form.getAll("stage_ids"),
      }, { signal: controller.signal });
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `deals-${month || `${dateFrom}_${dateTo}`}.xlsx`;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setOpen(false);
    } catch (reason) {
      if (controller.signal.aborted) return;
      const detail = reason instanceof ApiError ? (reason.details as { detail?: { code?: string } })?.detail : undefined;
      setError(reason instanceof ApiError && reason.status === 403
        ? "Выгрузка отключена или у вас больше нет доступа."
        : detail?.code === "export_row_limit"
          ? "Найдено больше 10 000 сделок. Сократите период или уточните воронку и статусы."
          : detail?.code === "export_cell_too_long"
            ? "Одно из полей превышает лимит Excel в 32 767 символов. Сократите его и повторите выгрузку."
            : "Не удалось выгрузить сделки. Попробуйте ещё раз.");
    } finally {
      if (!controller.signal.aborted) setSaving(false);
    }
  }

  return <Dialog.Root open={open} onOpenChange={(next) => { if (!saving) { setError(""); setOpen(next); } }}>
    <Dialog.Trigger asChild><Button compact className="deal-export-button" aria-label="Выгрузить сделки в XLSX" disabled={!pipelines.length}><Download size={17} aria-hidden="true" /> XLSX</Button></Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-content deal-export-dialog" onEscapeKeyDown={(event) => { if (saving) event.preventDefault(); }} onInteractOutside={(event) => { if (saving) event.preventDefault(); }}>
        <div className="dialog-header">
          <div><Dialog.Title>Выгрузка сделок</Dialog.Title><Dialog.Description>Все поля сделки. Даты — в часовом поясе рабочего пространства.</Dialog.Description></div>
          <Dialog.Close className="icon-button" aria-label="Закрыть выгрузку" disabled={saving}><X size={20} /></Dialog.Close>
        </div>
        <form className="form-stack deal-export-form" onSubmit={(event) => void download(event)}>
          <ExportPeriod saving={saving} />
          <label className="field"><span>Дата отбора</span><select name="date_field" defaultValue="created_at" disabled={saving}>
            <option value="created_at">Дата создания сделки</option><option value="next_purchase_at">Дата следующей покупки</option><option value="updated_at">Дата последнего изменения</option>
          </select></label>
          <ExportStages pipeline={pipeline} pipelines={pipelines} saving={saving} />
          <p className="empty-copy">Поиск и фильтр источника на странице не влияют на выгрузку.</p>
          {!remoteEnabled ? <p role="status">Выгрузка доступна в подключённом рабочем пространстве.</p>
            : policy.isLoading ? <p role="status">Проверяем доступ…</p>
              : policy.isError ? <p className="form-error" role="alert">Не удалось проверить доступ. <button type="button" onClick={() => void policy.refetch()}>Повторить</button></p>
                : !policy.data?.enabled ? <p role="status">Выгрузка отключена администратором сервера.</p> : null}
          {error ? <p className="form-error" role="alert">{error}</p> : null}
          <div className="dialog-actions"><Dialog.Close asChild><Button type="button" disabled={saving}>Отмена</Button></Dialog.Close><Button type="submit" variant="primary" disabled={saving || !remoteEnabled || !policy.data?.enabled}>{saving ? "Готовим файл…" : "Скачать XLSX"}</Button></div>
        </form>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
