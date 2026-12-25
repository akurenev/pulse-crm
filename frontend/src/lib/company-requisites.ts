import type { DaDataParty } from "./dadata";
import type { ApiCompany } from "../types/api";

const requisites = [
  ["registration_status", "Статус"],
  ["full_name", "Полное наименование"],
  ["kpp", "КПП"],
  ["ogrn", "ОГРН"],
  ["legal_address", "Юридический адрес"],
  ["okved", "ОКВЭД"],
] as const;

export function companyRequisites(fields: Record<string, unknown>, inn?: string | null) {
  return requisites.flatMap(([key, label]) => {
    const value = fields[key];
    if (typeof value !== "string" || !value.trim()) return [];
    const ipLabel = key === "ogrn" ? "ОГРНИП" : key === "legal_address" ? "Город" : label;
    return [{ key, label: inn?.length === 12 ? ipLabel : label, value: value.trim() }];
  });
}

export function partyRequisites(party: DaDataParty) {
  return companyRequisites({ ...party, registration_status: party.status }, party.inn);
}

function dataKeys(company: ApiCompany) {
  const marked = company.custom_fields.dadata_fields;
  return requisites.map(([key]) => key).filter((key) => Array.isArray(marked) && marked.includes(key));
}

export function outdatedRequisites(company: ApiCompany, inn: string) {
  return company.inn !== (inn || null) ? dataKeys(company) : [];
}

export function companyRequisitesPatch(data: FormData, inn: string, company?: ApiCompany) {
  const outdated = company ? outdatedRequisites(company, inn) : [];
  const fields = new Set(company && !outdated.length ? dataKeys(company) : []);
  const customFields = { ...company?.custom_fields };
  for (const key of outdated) delete customFields[key];
  if (outdated.length) delete customFields.dadata_fields;
  let changed = Boolean(outdated.length);
  for (const [key] of requisites) {
    const value = data.get(key);
    if (typeof value !== "string" || !value.trim()) continue;
    customFields[key] = value.trim();
    fields.add(key);
    changed = true;
  }
  if (company && !changed) return {};
  if (fields.size) customFields.dadata_fields = [...fields];
  return { custom_fields: customFields };
}
