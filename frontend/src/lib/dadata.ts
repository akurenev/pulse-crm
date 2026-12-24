import { api, ApiError } from "./api";

export interface DaDataParty {
  inn: string;
  name: string;
  full_name: string | null;
  kpp: string | null;
  ogrn: string | null;
  legal_address: string | null;
  okved: string | null;
  status: string | null;
  branch_type: string | null;
}

export interface DaDataConnection {
  configured: boolean;
  version: number;
}

export const dadataConnectionQuery = {
  queryKey: ["integrations", "dadata"],
  queryFn: () => api.get<DaDataConnection>("/integrations/dadata"),
};

const partyStatuses: Record<string, string> = {
  ACTIVE: "Действует",
  LIQUIDATING: "В процессе ликвидации",
  LIQUIDATED: "Деятельность прекращена",
  BANKRUPT: "Банкротство",
  REORGANIZING: "В процессе реорганизации",
};

export function partyStatus(status: string): string {
  return Object.hasOwn(partyStatuses, status) ? partyStatuses[status] : status;
}

const messages: Record<string, string> = {
  dadata_invalid_key: "DaData отклонила запрос. Проверьте API-ключ, подтверждение почты и дневной лимит.",
  dadata_limit: "Достигнут лимит запросов DaData. Повторите попытку позже.",
  dadata_not_configured: "DaData не подключена. Попросите администратора настроить интеграцию.",
  dadata_unavailable: "DaData временно недоступна. Повторите попытку позже.",
  dadata_in_progress: "Массовое заполнение уже запущено. Обновите страницу, чтобы увидеть прогресс.",
  dadata_job_changed: "Состояние запуска изменилось. Обновите страницу.",
  dadata_access_revoked: "У инициатора больше нет прав администратора. Продолжить может другой администратор.",
  dadata_job_failed: "Не удалось завершить обработку. Уже внесённые изменения сохранены.",
  dadata_runner_disabled: "Для массового заполнения включите обработку фоновых задач на сервере.",
  version_conflict: "Настройки подключения изменились. Обновите страницу и повторите попытку.",
};

export function dadataMessage(code: string): string {
  return Object.hasOwn(messages, code) ? messages[code] : "Не удалось выполнить запрос к DaData. Повторите попытку позже.";
}

export function dadataError(error: unknown): string {
  if (error instanceof ApiError) {
    const detail = (error.details as { detail?: unknown } | undefined)?.detail;
    if (typeof detail === "string" && Object.hasOwn(messages, detail)) return dadataMessage(detail);
    if (error.status === 403) return "Недостаточно прав. Обновите страницу и проверьте доступ.";
    if (error.status === 422) return "Проверьте введённые данные.";
    if (error.status === 409) return dadataMessage("version_conflict");
  }
  return dadataMessage("dadata_unavailable");
}
