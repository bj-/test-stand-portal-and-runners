import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getJson } from "./api";
import { formatDate } from "./common";
import { buildCache, bytes, CLASSIFICATIONS, filterResources, GRAFANA_AGENT_PANEL, GRAFANA_PANELS, grafanaUrl, groupResources, hostMetrics, KINDS, percent,
  snapshotStatus, STATES, type InfrastructureData, type InfrastructureHost, type InfrastructureResource } from "./infrastructure-model";
import "./infrastructure.css";
import { InfrastructureAgents } from "./infrastructure-agents";

function useInfrastructure(details = false) {
  const [data, setData] = useState<InfrastructureData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const loadRef = useRef<() => void>(() => {});
  useEffect(() => {
    let active = true, pending = false;
    const load = async () => {
      if (pending) return;
      pending = true;
      setLoading(true);
      try {
        const result = await getJson<InfrastructureData>(details ? "/api/infrastructure" : "/api/infrastructure/summary");
        if (active) { setData(result); setError(null); }
      } catch (e) {
        if (active) setError(e instanceof Error ? e.message : "Ошибка соединения");
      } finally {
        pending = false;
        if (active) setLoading(false);
      }
    };
    loadRef.current = load;
    void load();
    const timer = window.setInterval(load, 20000);
    return () => { active = false; window.clearInterval(timer); };
  }, [details]);
  return { data, error, loading, reload: useCallback(() => loadRef.current(), []) };
}

function Observation({ host, failed = false }: { host: InfrastructureHost; failed?: boolean }) {
  const status = snapshotStatus(host, failed);
  return <div className="infra-observation"><span className={`tag ${status.tone}`}>{status.fresh ? "✓ " : "! "}{status.label}</span>
    <span className="sub">{host.observed_at ? <>Снимок: <time dateTime={host.observed_at}>{formatDate(host.observed_at)}</time></> : "Время проверки неизвестно"}</span></div>;
}

export function BuildCacheSummary({ host, failed = false }: { host: InfrastructureHost; failed?: boolean }) {
  const cache = buildCache(host, failed);
  return <div className="infra-build-cache">
    <strong>Кеш сборки Docker</strong>
    <span>Всего: {cache.available ? cache.size : "нет данных"} · Потенциально освобождаемо: {cache.available ? cache.reclaimable : "нет данных"}</span>
    <span className="sub">{cache.available ? <>Проверка кеша: <time dateTime={cache.observed!}>{formatDate(cache.observed)}</time>{failed && " · не удалось обновить"}</> : "Свежая проверка кеша недоступна"}</span>
    <span className="sub" title="Возможны общие данные; фактически освобождаемое место может отличаться от оценки.">Отдельно от хвостов · объемы не суммируются</span>
  </div>;
}

function Gauge({ value, title }: { value: number | null; title: string }) {
  const position = (radius: number, fraction: number) => {
    const angle = (150 + 240 * fraction) * Math.PI / 180;
    return { x: 100 + radius * Math.cos(angle), y: 90 + radius * Math.sin(angle) };
  };
  const fraction = Math.max(0, Math.min(1, (value ?? 0) / 100));
  const end = position(68, fraction);
  const path = "M 41.1103 124 A 68 68 0 1 1 158.8897 124";
  return <svg className="infra-gauge" viewBox="0 0 200 166" role="img" aria-label={`${title}: ${percent(value)}`}>
    {Array.from({ length: 13 }, (_, index) => {
      const a = position(79, index / 12), b = position(index % 3 === 0 ? 86 : 83, index / 12);
      return <line key={index} className="infra-gauge-tick" x1={a.x} y1={a.y} x2={b.x} y2={b.y} />;
    })}
    <path className="infra-gauge-track" d={path} pathLength="100" />
    {value != null && <><path className="infra-gauge-fill" d={path} pathLength="100" strokeDasharray={`${fraction * 100} 100`} />
      <circle className="infra-gauge-tip" cx={end.x} cy={end.y} r="5" /></>}
    <text className="infra-gauge-number" x="100" y="90" textAnchor="middle" dominantBaseline="central">{value == null ? "—" : percent(value)}</text>
    <text className="infra-gauge-caption" x="100" y="145" textAnchor="middle">{title === "CPU" ? "загрузка" : "занято"}</text>
  </svg>;
}

export function HostTiles({ host, admin = false, failed = false, onGraphs, detail = false }: {
  host: InfrastructureHost; admin?: boolean; failed?: boolean; onGraphs?: () => void; detail?: boolean;
}) {
  const status = snapshotStatus(host, failed);
  const tile = (key: string, tone: string, content: ReactNode) => {
    const className = `infra-tile ${tone}`;
    return admin && (!detail || key === "remnants") ? <Link key={key} className={className} to={`/infrastructure?${new URLSearchParams({ host: host.host_id, ...(key === "remnants" ? { classification: "attention" } : {}) })}`}>{content}</Link>
      : <button key={key} type="button" className={className} onClick={onGraphs} aria-controls={detail ? "infrastructure-graphs" : "overview-infrastructure-graphs"}>{content}</button>;
  };
  const tailTone = !status.fresh || host.candidate_count == null ? "muted" : host.candidate_count > 0 ? "serious" : "good";
  return <section className="infra-host-summary" aria-label={`Показатели ${host.host_id}`}>
    <div className="infra-summary-meta"><strong>{host.host_id}</strong><Observation host={host} failed={failed} /></div>
    <div className="infra-tiles">
      {hostMetrics(host, failed).map((metric) => tile(metric.key, metric.tone, <>
        <span className="infra-tile-title">{metric.title}<span aria-hidden="true">↗</span></span>
        <Gauge value={metric.value} title={metric.title} />
        <span className="infra-metric-detail">{metric.detail}</span>
        <span className="infra-metric-status">{metric.status}</span>
      </>))}
      {tile("remnants", tailTone, <><span className="infra-tile-title">Хвосты<span aria-hidden="true">↗</span></span>
        <span className="infra-tail-value">{host.candidate_count ?? "—"}</span>
        <span className="infra-metric-detail">{host.reclaimable_bytes == null ? "Объем неизвестен" : bytes(host.reclaimable_bytes)}</span>
        <span className="infra-metric-status">{!status.fresh ? "Нет свежих данных" : host.candidate_count == null ? "Нет оценки" : host.candidate_count === 0 ? "Остатков нет" : "Нужна проверка"}</span>
        <span className="infra-tail-note">Остатки стендов и расхождения</span></>)}
    </div>
    <InfrastructureAgents key={host.host_id} agents={host.agents} admin={admin} expanded={detail} failed={failed} />
    <BuildCacheSummary host={host} failed={failed} />
  </section>;
}

const PERIODS = [["now-1h", "За час"], ["now-6h", "За 6 часов"], ["now-24h", "За сутки"], ["now-7d", "За неделю"]];

function GrafanaPanel({ title, url }: { title: string; url: string }) {
  const [failed, setFailed] = useState(false);
  return <section className="gpanel infra-chart"><header><h3>{title}</h3><a href={url} target="_blank" rel="noreferrer">Открыть ↗</a></header>
    {failed ? <p className="message">Не удалось загрузить панель. Попробуйте открыть ее по прямой ссылке.</p>
      : <iframe title={`${title}: интерактивный график Grafana`} src={url} loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)} />}</section>;
}

function Graphs({ base, host, id, withAgents, openRequest = 0 }: { withAgents: boolean; base: string | null; host: string; id: string; openRequest?: number }) {
  const [open, setOpen] = useState(false);
  const [period, setPeriod] = useState("now-1h");
  useEffect(() => { if (openRequest) setOpen(true); }, [openRequest]);
  const direct = grafanaUrl(base, host, period);
  return <section className="infra-graphs" id={id}>
    <button type="button" className="infra-disclosure" aria-expanded={open} aria-controls={`${id}-content`} onClick={() => setOpen(!open)}>
      <span aria-hidden="true">{open ? "▾" : "▸"}</span> Графики · {host}</button>
    {open && <div id={`${id}-content`} className="infra-graphs-content">
      {!direct ? <p className="sub">Grafana не подключена. Текущие показатели и список ресурсов доступны независимо от графиков.</p> : <>
        <div className="infra-toolbar"><label>Период <select value={period} onChange={(e) => setPeriod(e.target.value)}>{PERIODS.map(([value, title]) => <option key={value} value={value}>{title}</option>)}</select></label>
          <a href={direct} target="_blank" rel="noreferrer">Открыть сводную панель Grafana ↗</a></div>
        <p className="sub">Общие ресурсы хоста, включая параллельные прогоны. Графики интерактивны; на прямой панели можно выбрать произвольный интервал. Если встраивание недоступно, используйте ссылку выше.</p>
        {window.location.protocol === "https:" && direct.startsWith("http:") ? <p className="message">Браузер блокирует HTTP-графики на HTTPS-странице. Откройте Grafana по прямой ссылке или настройте ее HTTPS-адрес.</p>
          : <div className="infra-chart-grid">{(withAgents ? [...GRAFANA_PANELS, GRAFANA_AGENT_PANEL] : GRAFANA_PANELS).map(({ title, id: panel }) => <GrafanaPanel key={`${host}:${period}:${title}`} title={title} url={grafanaUrl(base, host, period, panel)!} />)}</div>}
      </>}
    </div>}
  </section>;
}

export function InfrastructureOverview({ admin }: { admin: boolean }) {
  const { data, error, loading, reload } = useInfrastructure(admin);
  const [hostId, setHostId] = useState("");
  const [openRequest, setOpenRequest] = useState(0);
  const host = data?.hosts.find((item) => item.host_id === hostId) ?? data?.hosts[0];
  if (!host) return <div className="infra-compact"><span className="sub">{error ? "Мониторинг инфраструктуры недоступен" : loading ? "Мониторинг: загрузка…" : "Мониторинг: подключенных хостов пока нет"}</span>
    {error && <button className="link" onClick={reload}>Повторить</button>}{admin && <Link to="/infrastructure">Инфраструктура →</Link>}</div>;
  return <section className="infra-overview" aria-label="Мониторинг инфраструктуры">
    <div className={data!.hosts.length > 1 ? "filter-bar" : "infra-toolbar"}><h2>Инфраструктура</h2>{data!.hosts.length > 1 && <label>Сервер <select value={host.host_id} onChange={(e) => setHostId(e.target.value)}>{data!.hosts.map((item) => <option key={item.host_id} value={item.host_id}>{item.host_id}</option>)}</select></label>}
      <span className="sub">Весь хост · независимо от проекта · обновление 20 с</span></div>
    {error && <p className="message error" role="status">Не удалось обновить мониторинг: {error}. Показаны последние полученные данные. <button className="link" onClick={reload}>Повторить</button></p>}
    <HostTiles host={host} admin={admin} failed={!!error} onGraphs={() => { setOpenRequest((count) => count + 1); document.getElementById("overview-infrastructure-graphs")?.scrollIntoView({ behavior: "smooth", block: "nearest" }); }} />
    <Graphs withAgents={!!host.agents?.length} base={data!.grafana_url} host={host.host_id} id="overview-infrastructure-graphs" openRequest={openRequest} />
  </section>;
}

function ResourceRow({ resource }: { resource: InfrastructureResource }) {
  const attention = ["candidate", "mismatch"].includes(resource.classification);
  return <tr>
    <td><strong>{resource.name}</strong><div className="sub infra-id" title={resource.id}>{resource.id}</div>{resource.image && <div className="sub">Образ: {resource.image}</div>}</td>
    <td>{KINDS[resource.kind]}{resource.service && <div className="sub">{resource.service}</div>}</td>
    <td>{resource.state ? STATES[resource.state] ?? resource.state : "-"}{resource.health && <div className={resource.health === "unhealthy" ? "infra-unhealthy" : "sub"}>{STATES[resource.health] ?? resource.health}</div>}<div className="sub">{resource.in_use == null ? "Использование неизвестно" : resource.in_use ? "Используется" : "Не используется"}</div></td>
    <td>{resource.classification === "candidate" && resource.stand_id ? <>{resource.stand_name || resource.stand_id}<div className="sub">Удаленный стенд</div></> : resource.stand_id && resource.project ? <Link to={`/stands/${encodeURIComponent(resource.project)}/${encodeURIComponent(resource.stand_id)}`}>{resource.stand_name || resource.stand_id}</Link> : "Вне портала / неизвестен"}
      <div className="sub">Compose: {resource.compose_project || "не задан"}</div></td>
    <td>{resource.kind === "container" ? <><div>CPU: {percent(resource.cpu_percent)}</div><div>RAM: {bytes(resource.memory_used_bytes)}</div></> : "-"}<div className="sub">Размер: {bytes(resource.size_bytes)}</div></td>
    <td><span className={`tag ${attention ? "warning" : resource.classification === "normal" ? "good" : "muted"}`}>{CLASSIFICATIONS[resource.classification]}</span>
      {resource.reason && resource.reason !== CLASSIFICATIONS[resource.classification] && <div className="sub">{resource.reason}</div>}</td>
  </tr>;
}

export function InfrastructurePage() {
  const { data, error, loading, reload } = useInfrastructure(true);
  const [params, setParams] = useSearchParams();
  const [openRequest, setOpenRequest] = useState(0);
  const update = (name: string, value: string) => setParams((current) => { const next = new URLSearchParams(current); if (value) next.set(name, value); else next.delete(name); return next; }, { replace: true });
  const selected = params.get("host");
  useEffect(() => {
    if (!selected && data?.hosts[0]) setParams((current) => {
      const next = new URLSearchParams(current);
      if (!next.get("host")) next.set("host", data.hosts[0].host_id);
      return next;
    }, { replace: true });
  }, [selected, data, setParams]);
  const host = data?.hosts.find((item) => item.host_id === selected) ?? (!selected ? data?.hosts[0] : undefined);
  const filters = { search: params.get("q") || "", classification: params.get("classification") || "", kind: params.get("kind") || "", state: params.get("state") || "" };
  const groupBy = params.get("group") === "compose" ? "compose" : "stand";
  const resources = host?.resources ?? [];
  const containers = resources.filter((item) => item.kind === "container");
  const states = new Map<string, number>();
  for (const item of containers) {
    const state = item.state ?? "";
    states.set(state, (states.get(state) ?? 0) + 1);
  }
  const visible = filterResources(resources, filters);
  const groups = groupResources(visible, groupBy);
  return <>
    <header className="page-head"><h1>Инфраструктура</h1><Link to="/help#infrastructure">Справка</Link></header>
    <p className="sub">Мониторинг всех хостов установки. Данные не зависят от выбора проекта. Обновление каждые 20 секунд.</p>
    {error && <p className="message error" role="alert">Не удалось обновить инфраструктуру: {error}.{data && " Показаны последние полученные данные."}</p>}
    {!data && loading && <p className="message">Загрузка инфраструктуры…</p>}
    {data?.hosts.length === 0 && <section className="gpanel"><div className="gpanel-body"><h2>Хосты еще не подключены</h2><p>После подключения агента появятся показатели сервера и состав Docker.</p><Link to="/help#infrastructure">Как читать мониторинг</Link></div></section>}
    <div className="filter-bar" role="group" aria-label="Выбор сервера">
      {!!data?.hosts.length && <>
        <label>Сервер <select value={host?.host_id ?? selected ?? ""} onChange={e => update("host", e.target.value)}>
          {selected && !host && <option value={selected}>{selected} (недоступен)</option>}
          {data.hosts.map(item => <option key={item.host_id} value={item.host_id}>{item.host_id}</option>)}
        </select></label>
        <span className="sub">Хостов: {data.hosts.length}</span>
      </>}
      <button className="secondary" onClick={reload} disabled={loading}>{loading ? "Обновление…" : "Обновить"}</button>
    </div>
    {data && selected && !host && data.hosts.length > 0 && <p className="message">Выбранный хост отсутствует в установке. Выберите доступный сервер.</p>}
    {host && <>
      <HostTiles host={host} admin detail failed={!!error} onGraphs={() => setOpenRequest((count) => count + 1)} />
      <Graphs withAgents={!!host.agents?.length} base={data!.grafana_url} host={host.host_id} id="infrastructure-graphs" openRequest={openRequest} />
      <section className="infra-inventory" aria-labelledby="infra-inventory-title"><header className="infra-toolbar"><h2 id="infra-inventory-title">Ресурсы Docker</h2><span className="sub" role="status">Показано {visible.length} из {resources.length}</span></header>
        {containers.length > 0 && <p className="infra-counts">
          <strong>Контейнеров на хосте {containers.length}</strong>
          {[...states].map(([state, count]) => <span key={state}>{(STATES[state] ?? state) || "Состояние неизвестно"} · {count}</span>)}
        </p>}
        <div className="infra-filters">
          <label className="infra-search">Поиск <input type="search" placeholder="Имя, ID, стенд, Compose, образ…" value={filters.search} onChange={(e) => update("q", e.target.value)} /></label>
          <label>Оценка <select value={filters.classification} onChange={(e) => update("classification", e.target.value)}><option value="">Все ресурсы</option><option value="attention">Требует внимания</option>{Object.entries(CLASSIFICATIONS).map(([value, title]) => <option key={value} value={value}>{title}</option>)}</select></label>
          <label>Тип <select value={filters.kind} onChange={(e) => update("kind", e.target.value)}><option value="">Все типы</option>{Object.entries(KINDS).map(([value, title]) => <option key={value} value={value}>{title}</option>)}</select></label>
          <label>Состояние <select value={filters.state} onChange={(e) => update("state", e.target.value)}><option value="">Все состояния</option>{[...new Set([...resources.map((item) => item.state).filter((state): state is string => !!state), ...(filters.state ? [filters.state] : [])])].sort().map((state) => <option key={state} value={state}>{STATES[state] ?? state}</option>)}</select></label>
          <label>Группировка <select value={groupBy} onChange={(e) => update("group", e.target.value)}><option value="stand">По стендам</option><option value="compose">По Compose</option></select></label>
          {(filters.search || filters.classification || filters.kind || filters.state) && <button onClick={() => setParams((current) => { const next = new URLSearchParams(current); ["q", "classification", "kind", "state"].forEach((key) => next.delete(key)); return next; }, { replace: true })}>Сбросить фильтры</button>}
        </div>
        {!snapshotStatus(host, !!error).fresh && <p className="infra-notice">Проверка не завершена или данные устарели. Список и оценки могут быть неполными; отсутствие объекта в списке не подтверждает его удаление.</p>}
        {visible.length === 0 && <p className="message">{resources.length ? "По выбранным фильтрам ресурсов нет." : !snapshotStatus(host, !!error).fresh ? "Достоверный состав Docker пока недоступен." : "По результатам полной проверки ресурсы Docker отсутствуют."}</p>}
        {groups.map((group) => <section className="gpanel infra-resource-group" key={group.key}><header><h3>{group.title}</h3><span className="sub">{group.resources.length}</span></header><div className="table-wrap"><table className="gtable infra-table"><thead><tr><th>Ресурс</th><th>Тип / сервис</th><th>Состояние</th><th>Принадлежность</th><th>Потребление / размер</th><th>Оценка и причина</th></tr></thead><tbody>{group.resources.map((resource) => <ResourceRow key={`${resource.kind}:${resource.id}`} resource={resource} />)}</tbody></table></div></section>)}
      </section>
      <details className="infra-explanation"><summary>Как определяются остатки и объем</summary><p>После удаления стенда его оставшиеся ресурсы считаются кандидатами. Работающий контейнер остановленного стенда или стенда на паузе отмечается как расхождение состояния. Штатно остановленные контейнеры и сохраненные данные не считаются мусором.</p><p>Неизвестный владелец не означает, что ресурс можно удалить. Оценка освобождаемого места приблизительна: общие слои образов, используемые объекты и неизвестные размеры мешают точному подсчету. Нулевой счетчик достоверен только после свежей полной проверки.</p><p>Доступен только просмотр. Перед любой очисткой необходимо проверить назначение ресурсов и сохранность данных.</p></details>
    </>}
  </>;
}
