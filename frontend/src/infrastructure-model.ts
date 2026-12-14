export type InfrastructureResource = {
  kind: "container" | "volume" | "network" | "image";
  name: string; id: string; compose_project: string | null; service: string | null;
  state: string | null; health: string | null; image: string | null;
  size_bytes: number | null; in_use: boolean | null;
  cpu_percent?: number | null; memory_used_bytes?: number | null;
  stand_id: string | null; stand_name: string | null; project: string | null;
  classification: "normal" | "candidate" | "mismatch" | "unknown";
  reason: string | null;
};

export type InfrastructureHost = {
  host_id: string; observed_at: string | null; stale: boolean; complete: boolean;
  cpu_percent: number | null; memory_used_bytes: number | null; memory_total_bytes: number | null;
  disk_free_bytes: number | null; disk_total_bytes: number | null;
  candidate_count: number | null; reclaimable_bytes: number | null;
  build_cache_bytes?: number | null; build_cache_reclaimable_bytes?: number | null;
  build_cache_observed_at?: string | null;
  resources?: InfrastructureResource[];
  agents?: InfrastructureAgent[];
};
export type InfrastructureAgent = {
  id: string; name: string; state: "idle" | "busy" | "stale" | "offline" | "disabled";
  last_seen: string | null; version: string | null; started_at: string | null;
  running_jobs: number[]; waiting_jobs: number[]; running_count: number; waiting_count: number;
};
export type InfrastructureData = { grafana_url: string | null; hosts: InfrastructureHost[] };

export const GRAFANA_PANELS = [
  { id: 1, title: "CPU сервера" }, { id: 2, title: "Оперативная память" },
  { id: 3, title: "Диск с данными Docker" }, { id: 4, title: "Остатки Docker" },
  { id: 7, title: "Кеш сборки Docker" },
] as const;
export const GRAFANA_AGENT_PANEL = { id: 8, title: "Доступность агентов" } as const;

export function buildCache(host: InfrastructureHost, failed = false) {
  return {
    size: bytes(host.build_cache_bytes), reclaimable: bytes(host.build_cache_reclaimable_bytes),
    observed: host.build_cache_observed_at ?? null,
    available: host.build_cache_observed_at != null && (host.build_cache_bytes != null || host.build_cache_reclaimable_bytes != null),
    failed,
  };
}

export function bytes(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value) || value < 0) return "нет данных";
  const units = ["Б", "КиБ", "МиБ", "ГиБ", "ТиБ"];
  const index = value ? Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1) : 0;
  return `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: index ? 1 : 0 }).format(value / 1024 ** index)} ${units[index]}`;
}

export function percent(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "нет данных" : `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 }).format(value)} %`;
}

export function snapshotStatus(host: InfrastructureHost, failed = false) {
  if (failed) return { label: "Не удалось обновить", tone: "warning", fresh: false };
  if (!host.observed_at) return { label: "Агент еще не передал снимок", tone: "muted", fresh: false };
  if (!host.complete) return { label: "Неполная проверка", tone: "warning", fresh: false };
  if (host.stale) return { label: "Снимок устарел", tone: "warning", fresh: false };
  return { label: "Свежая полная проверка", tone: "good", fresh: true };
}

export function remnantsLabel(host: InfrastructureHost, failed = false): string {
  if (host.candidate_count == null) return "Оценка недоступна";
  if (host.candidate_count === 0 && snapshotStatus(host, failed).fresh) return "Остатков нет";
  return `${host.candidate_count} по последней проверке`;
}

export function resourcePressure(host: InfrastructureHost, failed = false) {
  if (!snapshotStatus(host, failed).fresh) return { tone: "warning", label: "Нужна свежая полная проверка" };
  const metrics = [
    ["CPU", host.cpu_percent],
    ["Память", host.memory_used_bytes != null && (host.memory_total_bytes ?? 0) > 0 ? host.memory_used_bytes / host.memory_total_bytes! * 100 : null],
    ["Диск занят", host.disk_free_bytes != null && (host.disk_total_bytes ?? 0) > 0 ? (1 - host.disk_free_bytes / host.disk_total_bytes!) * 100 : null],
  ] as const;
  const critical = metrics.filter(([, value]) => value != null && value >= 95);
  const warning = metrics.filter(([, value]) => value != null && value >= 85);
  const alerts = critical.length ? critical : warning;
  if (alerts.length) return { tone: critical.length ? "critical" : "warning", label: `${critical.length ? "Критический порог" : "Высокое потребление"}: ${alerts.map(([name, value]) => `${name} ${percent(value)}`).join(", ")}` };
  if (metrics.some(([, value]) => value == null)) return { tone: "muted", label: "Часть показателей недоступна" };
  return { tone: "good", label: "Показатели ниже порогов" };
}

export function hostMetrics(host: InfrastructureHost, failed = false) {
  const fresh = snapshotStatus(host, failed).fresh;
  return [
    { key: "cpu", title: "CPU", value: host.cpu_percent, detail: "Загрузка процессора" },
    { key: "ram", title: "RAM", value: host.memory_used_bytes != null && (host.memory_total_bytes ?? 0) > 0 ? host.memory_used_bytes / host.memory_total_bytes! * 100 : null,
      detail: `${bytes(host.memory_used_bytes)} / ${bytes(host.memory_total_bytes)}` },
    { key: "hdd", title: "HDD", value: host.disk_free_bytes != null && (host.disk_total_bytes ?? 0) > 0 ? (1 - host.disk_free_bytes / host.disk_total_bytes!) * 100 : null,
      detail: `${bytes(host.disk_free_bytes != null && host.disk_total_bytes != null ? host.disk_total_bytes - host.disk_free_bytes : null)} / ${bytes(host.disk_total_bytes)}` },
  ].map((metric) => ({ ...metric, tone: !fresh || metric.value == null ? "muted" : metric.value >= 95 ? "critical" : metric.value >= 85 ? "warning" : "good",
    status: !fresh ? "Нет свежих данных" : metric.value == null ? "Нет данных" : metric.value >= 95 ? "Критический уровень" : metric.value >= 85 ? "Высокое потребление" : "В норме" }));
}

export const CLASSIFICATIONS = {
  normal: "Штатный ресурс", candidate: "После удаления стенда", mismatch: "Расхождение состояния", unknown: "Владелец неизвестен",
} as const;
export const KINDS = { container: "Контейнер", volume: "Том", network: "Сеть", image: "Образ" } as const;
export const STATES: Record<string, string> = {
  running: "Работает", exited: "Остановлен", paused: "На паузе", restarting: "Перезапускается",
  created: "Создан", dead: "Ошибка", removing: "Удаляется", healthy: "Исправен", unhealthy: "Неисправен", starting: "Проверяется",
};

export type ResourceFilters = { search: string; classification: string; kind: string; state: string };
export function filterResources(resources: InfrastructureResource[], filters: ResourceFilters) {
  const search = filters.search.trim().toLocaleLowerCase("ru-RU");
  return resources.filter((resource) => {
    const classification = filters.classification === "attention"
      ? ["candidate", "mismatch"].includes(resource.classification)
      : !filters.classification || filters.classification === resource.classification;
    return classification && (!filters.kind || resource.kind === filters.kind) && (!filters.state || resource.state === filters.state)
      && (!search || [resource.name, resource.id, resource.compose_project, resource.service, resource.image,
        resource.stand_name, resource.stand_id, resource.project, resource.reason].some((part) => part?.toLocaleLowerCase("ru-RU").includes(search)));
  });
}

export function groupResources(resources: InfrastructureResource[], by: string) {
  const groups = new Map<string, { title: string; resources: InfrastructureResource[] }>();
  for (const resource of resources) {
    const key = by === "compose" ? resource.compose_project ?? "" : resource.stand_id ?? "";
    const title = by === "compose" ? resource.compose_project ?? "Без проекта Compose"
      : resource.stand_id ? `${resource.stand_name || resource.stand_id}${resource.project ? ` · ${resource.project}` : ""}` : "Владелец неизвестен / вне портала";
    const group = groups.get(key) ?? { title, resources: [] };
    group.resources.push(resource);
    groups.set(key, group);
  }
  return [...groups].sort(([a], [b]) => a === "" ? 1 : b === "" ? -1 : a.localeCompare(b))
    .map(([key, group]) => ({ key, ...group }));
}

export function grafanaUrl(base: string | null, host: string, from: string, panel?: number): string | null {
  if (!base) return null;
  try {
    const url = new URL(base);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    url.pathname = `${url.pathname.replace(/\/$/, "")}/${panel == null ? "d" : "d-solo"}/portal-overview/portal-overview`;
    url.search = new URLSearchParams({ orgId: "1", "var-host": host, from, to: "now", refresh: "20s", ...(panel == null ? {} : { panelId: String(panel) }) }).toString();
    url.hash = "";
    return url.href;
  } catch { return null; }
}
