import { useMutation, useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useState } from "react";

import { api, remoteEnabled } from "../lib/api";
import { companyRequisites, outdatedRequisites, partyRequisites } from "../lib/company-requisites";
import { dadataConnectionQuery, dadataError, partyStatus, type DaDataParty } from "../lib/dadata";
import type { ApiCompany } from "../types/api";
import { Button } from "./Button";
import "./CompanyFields.css";

interface LookupResult {
  suggestions: DaDataParty[];
  duplicate: boolean;
}

function RequisiteValue({ field, value }: { field: string; value: string }) {
  if (field !== "registration_status") return <strong>{value}</strong>;
  return <strong className={value === "LIQUIDATED" ? "company-liquidated" : undefined}>{partyStatus(value)}</strong>;
}

export function CompanyRequisites({ company }: { company: ApiCompany }) {
  return companyRequisites(company.custom_fields, company.inn).map(({ key, label, value }) => (
    <div key={key} className={key === "full_name" || key === "legal_address" ? "record-detail-grid__wide" : undefined}>
      <small>{label}</small>
      <RequisiteValue field={key} value={value} />
    </div>
  ));
}

function PartyPreview({ party, name, company, onApply, onDismiss }: {
  party: DaDataParty;
  name: string;
  company?: ApiCompany;
  onApply: () => void;
  onDismiss: () => void;
}) {
  const fields = [
    { key: "name", label: "Название", value: party.name, previous: name.trim() },
    ...partyRequisites(party).map((field) => ({ ...field, previous: company?.custom_fields[field.key] })),
  ];
  const replacements = fields.filter(({ value, previous }) => previous != null && previous !== "" && previous !== value);

  return <>
    <dl>
      {fields.map(({ key, label, value }) => <div key={key}>
        <dt>{label}</dt>
        <dd><RequisiteValue field={key} value={value} /></dd>
      </div>)}
    </dl>
    {replacements.length > 0 ? <p className="company-lookup__warning">
      При подстановке изменятся {replacements.map(({ label }) => `«${label}»`).join(", ")}.
    </p> : null}
    <div className="company-lookup__actions">
      <Button type="button" compact variant="primary" onClick={onApply}>Подставить реквизиты</Button>
      <Button type="button" compact variant="ghost" onClick={onDismiss}>Отмена</Button>
    </div>
  </>;
}

export function CompanyFields({ company, canEdit }: { company?: ApiCompany; canEdit: boolean }) {
  const [name, setName] = useState(company?.name ?? "");
  const [inn, setInn] = useState(company?.inn ?? "");
  const [index, setIndex] = useState(0);
  const [applied, setApplied] = useState<{ party: DaDataParty; previousName: string } | null>(null);
  const canLookup = remoteEnabled && canEdit;
  const connection = useQuery({ ...dadataConnectionQuery, enabled: canLookup });
  const configured = canLookup && connection.data?.configured;
  const lookup = useMutation({
    mutationFn: (query: string) => api.post<LookupResult>("/integrations/dadata/lookup", {
      inn: query,
      ...(company ? { company_id: company.id } : {}),
    }),
    retry: false,
    gcTime: 0,
  });
  const result = configured ? lookup.data : undefined;
  const party = result?.suggestions[index];
  const changedInn = company && (inn || null) !== company.inn;

  function resetLookup() {
    lookup.reset();
    setIndex(0);
    if (applied && name === applied.party.name) setName(applied.previousName);
    setApplied(null);
  }

  return <>
    <label className="field"><span>Название</span>
      <input name="name" required autoFocus maxLength={240} value={name} onChange={(event) => setName(event.target.value)} />
    </label>
    <div className="company-inn">
      <label className="field"><span>ИНН</span>
        <input
          name="inn"
          inputMode="numeric"
          pattern="(?:[0-9]{10}|[0-9]{12})"
          value={inn}
          onChange={(event) => {
            const nextInn = event.target.value.replace(/[\s-]+/g, "");
            if (nextInn !== inn) resetLookup();
            setInn(nextInn);
          }}
        />
      </label>
      {configured && !applied ? <Button
        type="button"
        disabled={lookup.isPending || !/^(?:[0-9]{10}|[0-9]{12})$/.test(inn)}
        onClick={() => { setIndex(0); lookup.mutate(inn); }}
      >
        <Search size={15} aria-hidden="true" />{lookup.isPending ? "Поиск…" : "Заполнить по ИНН"}
      </Button> : null}
    </div>
    {changedInn && outdatedRequisites(company, inn).length ? <p className="company-lookup__warning" role="alert">
      При сохранении с другим ИНН прежние реквизиты из DaData будут удалены.
    </p> : changedInn && companyRequisites(company.custom_fields, company.inn).length ? <p className="company-lookup__warning" role="alert">
      ИНН изменён. Проверьте прежние реквизиты перед сохранением.
    </p> : null}
    {configured && lookup.isError ? <p role="alert" className="form-error">{dadataError(lookup.error)}</p> : null}
    {result?.duplicate ? <p role="alert" className="company-lookup__warning">В CRM уже есть другая компания с этим ИНН.</p> : null}
    {applied ? <div className="company-lookup company-lookup__actions">
      {partyRequisites(applied.party).map(({ key, value }) => <input key={key} type="hidden" name={key} value={value} />)}
      <span role="status">Реквизиты подставлены. Сохраните компанию.</span>
      <Button type="button" compact variant="ghost" onClick={resetLookup}>Отменить подстановку</Button>
    </div> : result && party ? <section className="company-lookup" aria-label="Реквизиты DaData">
      {result.suggestions.length > 1 ? <label className="field">
        <span>Организация или филиал</span>
        <select value={index} onChange={(event) => setIndex(Number(event.target.value))}>
          {result.suggestions.map((candidate, i) => <option key={i} value={i}>
            {candidate.branch_type === "MAIN" ? "Головная организация · " : candidate.branch_type === "BRANCH" ? "Филиал · " : ""}
            {candidate.kpp ? `КПП ${candidate.kpp} · ` : ""}{candidate.name}
          </option>)}
        </select>
      </label> : <strong>Реквизиты DaData</strong>}
      <PartyPreview party={party} name={name} company={company} onDismiss={resetLookup} onApply={() => {
        setApplied({ party, previousName: name });
        setName(party.name);
      }} />
    </section> : result ? <p role="status" className="empty-copy">По этому ИНН ничего не найдено. Проверьте номер или заполните карточку вручную.</p> : null}
  </>;
}
