export interface SupportDay {
  date: string;
  opened: number;
  finished: number;
}

export interface SupportAgent {
  id: string | null;
  name: string | null;
  active: number;
  waiting: number;
  overdue: number;
  finished: number;
}

export interface SupportReport {
  as_of: string;
  timezone: string;
  daily: SupportDay[];
  answered: number;
  average_seconds: number | null;
  evaluated: number;
  on_time: number;
  agents: SupportAgent[];
}
