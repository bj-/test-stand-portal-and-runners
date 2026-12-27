import { PageLinks } from "./pagination";
import { useEffect, useMemo, useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import { getJson, getText, type Bug, type BugDetail, type Project, type Run, type RunDetail, type Stats, type TrendPoint } from "./api";
import { Loaded, Markdown, Severity, Verdict, formatDate, useLoad } from "./common";

function updated(params: URLSearchParams, key: string, value: string) {
  const next = new URLSearchParams(params);
  next.delete("page");
  if (value) next.set(key, value);
  else next.delete(key);
  return next;
}

export function ProjectFilter({ projects }: { projects: Project[] }) {
  const [params, setParams] = useSearchParams();
  const selected = params.get("project") ?? "";
  if (projects.length < 2 && !selected) return null;
  return (
    <label>Проект <select
      aria-label="Проект"
      value={params.get("project") ?? ""}
      onChange={(e) => {
        const next = updated(params, "project", e.target.value);
        next.delete("stand");
        setParams(next);
      }}
    >
      <option value="">Все проекты</option>
      {selected && !projects.some(p => p.code === selected) && <option value={selected}>{selected}</option>}
      {projects.map((p) => (
        <option key={p.code} value={p.code}>
          {p.title}
        </option>
      ))}
    </select></label>
  );
}

function ProjectPicker() {
  const projects = useLoad(() => getJson<Project[]>("/api/projects"), []);
  if (projects.error) return <span role="alert">Список проектов недоступен</span>;
  return projects.data && <ProjectFilter projects={projects.data} />;
}

export type RunCounts = Pick<Run, "tests" | "passed" | "failed" | "errors" | "skipped" | "no_checks" | "gate_failed">;

export function RunResult({ run }: { run: RunCounts }) {
  return (
    <span className="numbers">
      <b>{run.passed}</b> из {run.tests}
      {run.failed > 0 && <span className="tag critical" title="Упало">✕ {run.failed}</span>}
      {run.errors > 0 && <span className="tag serious">Ошибок {run.errors}</span>}
      {run.skipped > 0 && <span className="tag muted">Пропущено {run.skipped}</span>}
      {run.no_checks > 0 && <span className="tag muted">Без проверок {run.no_checks}</span>}
      {run.gate_failed && <span className="tag serious">! smoke</span>}
    </span>
  );
}

const PAGE_SIZE = 50;

export function RunsPage({ canRun }: { canRun: boolean }) {
  const [params, setParams] = useSearchParams();
  const project = params.get("project") ?? "";
  const q = params.get("q") ?? "";
  const problems = params.get("problems") === "1";
  const number = Number(params.get("page"));
  const page = Number.isSafeInteger(number) && number > 0 && number < Number.MAX_SAFE_INTEGER / PAGE_SIZE ? number : 1;
  const offset = (page - 1) * PAGE_SIZE;
  const request = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (project) request.set("project", project);
  if (q) request.set("q", q);
  if (problems) request.set("problems", "1");
  const url = `/api/runs?${request}`;
  const state = useLoad(() => getJson<{ total: number; items: Run[] }>(url), [url]);
  const [draft, setDraft] = useState(q);
  useEffect(() => setDraft(q), [q]);
  const filtered = !!(project || problems || q);
  const fromRuns = "/runs" + useLocation().search;
  function pageUrl(n: number) {
    const next = updated(params, "page", n === 1 ? "" : String(n));
    return next.size ? `/runs?${next}` : "/runs";
  }
  return <>
    <header className="page-head">
      <h1>Прогоны</h1>
      {canRun && <Link className="button" to={project ? `/start?project=${encodeURIComponent(project)}` : "/start"}>Запустить прогон</Link>}
    </header>
    <form className="filter-bar history-tools" role="search" aria-label="Фильтры прогонов" onSubmit={e => {
      e.preventDefault();
      setParams(updated(params, "q", draft.trim()));
    }}>
      <ProjectPicker />
      <div className="run-search">
        <input type="search" aria-label="Поиск прогонов" placeholder="ID, набор, стенд, ветка, коммит или автор" maxLength={200}
          value={draft} onChange={e => {
            setDraft(e.target.value);
            if (!e.target.value && q) setParams(updated(params, "q", ""));
          }} />
        <button className="secondary" type="submit">Найти</button>
      </div>
      <label className="check"><input type="checkbox" checked={problems}
        onChange={e => setParams(updated(params, "problems", e.target.checked ? "1" : ""))} />
        С падениями или ошибками</label>
      {(filtered || draft) && <Link to="/runs" onClick={() => setDraft("")}>Сбросить фильтры</Link>}
    </form>
    <Loaded state={state}>{({ total, items }) => {
      if (!items.length) return <p className="message" role="status">{offset
        ? <>На этой странице прогонов нет. <Link to={pageUrl(1)}>К началу списка</Link></>
        : filtered ? "По выбранным фильтрам прогонов нет" : "Прогонов пока нет"}</p>;
      const navigation = <div className="job-results">
        <span className="sub" role="status">Показано {offset + 1}–{offset + items.length} из {total}</span>
        <PageLinks label="Страницы прогонов" page={page} total={total} size={PAGE_SIZE} pageUrl={pageUrl} />
      </div>;
      return <>
        {navigation}
        <div className="table-wrap history compact-list">
          <table>
            <thead><tr><th>Набор и проект</th><th>Начало</th><th>Стенд и ветка тестов</th><th>Результат</th><th>Кто</th></tr></thead>
            <tbody>{items.map(run => {
              const modules = run.modules.filter(name => name !== run.suite);
              return <tr key={run.id}>
                <td><Link to={`/runs/${run.id}`} state={{ fromRuns }} title={run.id}>{run.suite}</Link>
                  <div className="sub">{[run.project, ...modules].join(" · ")}</div></td>
                <td className="nowrap" data-label="Начало">{formatDate(run.started)}</td>
                <td data-label="Стенд и ветка">{run.stand_name ?? run.stand_url ?? "-"}<div className="sub">{[run.tests_branch, run.tests_commit?.slice(0, 8)].filter(Boolean).join(" · ")}</div></td>
                <td data-label="Результат"><RunResult run={run} /></td>
                <td data-label="Кто">{run.who ?? "-"}</td>
              </tr>;
            })}</tbody>
          </table>
        </div>
        <PageLinks label="Страницы прогонов внизу" page={page} total={total} size={PAGE_SIZE} pageUrl={pageUrl} />
      </>;
    }}</Loaded>
  </>;
}

const FILTERS = [
  ["all", "Все"],
  ["failed", "Упавшие"],
  ["passed", "Прошедшие"],
  ["error", "Ошибки"],
  ["skipped", "Пропущенные"],
  ["no-checks", "Без проверок"],
] as const;

function RunResults({ run }: { run: RunDetail }) {
  const [filter, setFilter] = useState<string>(run.failed ? "failed" : run.errors ? "error" : "all");
  const [search, setSearch] = useState("");
  const term = search.trim().toLowerCase();
  const rows = useMemo(
    () => run.results.filter(r => (filter === "all" || r.verdict === filter)
      && (!term || [r.path, r.name, r.method, r.code].some(value => String(value ?? "").toLowerCase().includes(term)))),
    [run.results, filter, term],
  );
  return (
    <>
      <div className="segments" role="group" aria-label="Фильтр тестов">
        {FILTERS.filter(([value]) => ["all", "failed", "passed"].includes(value) || run.results.some(r => r.verdict === value)).map(([value, label]) => (
          <button key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>
            {label}
          </button>
        ))}
        <input type="search" aria-label="Поиск тестов в прогоне" placeholder="Тест, метод или код" value={search} onChange={e => setSearch(e.target.value)} />
        <span className="sub" role="status">{rows.length} из {run.results.length}</span>
      </div>
      {!rows.length ? <p className="message">{run.results.length ? "Подходящих тестов нет" : "Нет подробных результатов тестов"}</p> :
      <div className="table-wrap compact-list">
        <table>
          <thead>
            <tr>
              <th>Тест</th>
              <th>Запрос</th>
              <th>Код</th>
              <th>Время</th>
              <th>Итог</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.position}>
                <td className="wide">{r.path}</td>
                <td data-label="Запрос" className="nowrap">{r.method ?? "-"}</td>
                <td data-label="Код">{r.code ?? "-"}</td>
                <td data-label="Время" className="nowrap">{r.time_ms === null ? "-" : `${r.time_ms} мс`}</td>
                <td data-label="Итог" className="nowrap">
                  <Verdict value={r.verdict} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>}
    </>
  );
}

function RunReport({ id }: { id: string }) {
  const state = useLoad(() => getText(`/api/runs/${id}/report`), [id]);
  return <Loaded state={state}>{(text) => <Markdown>{text}</Markdown>}</Loaded>;
}

export function RunPage() {
  const from = useLocation().state?.fromRuns;
  const { id = "" } = useParams();
  const state = useLoad(() => getJson<RunDetail>(`/api/runs/${id}`), [id]);
  const [tab, setTab] = useState("tests");
  return (
    <Loaded state={state}>
      {(run) => (
        <>
          <header className="page-head">
            <div>
              <Link to={typeof from === "string" && /^\/runs(?:\?|$)/.test(from) ? from : `/runs?project=${encodeURIComponent(run.project)}`}>← К прогонам</Link>
              <h1>{run.suite}</h1>
              <div className="sub">{run.id}</div>
            </div>
          </header>
          <dl className="facts">
            <div><dt>Результат</dt><dd><RunResult run={run} /></dd></div>
            <div><dt>Проверки</dt><dd>{run.checks - run.checks_failed} из {run.checks}</dd></div>
            <div><dt>Стенд</dt><dd>{run.stand_name ?? "-"}<div className="sub">{run.stand_url}</div></dd></div>
            <div><dt>Сборка</dt><dd>{run.build ?? "-"}</dd></div>
            <div><dt>Тесты</dt><dd>{run.tests_branch ?? "-"} {run.tests_commit}</dd></div>
            <div><dt>Начало</dt><dd>{formatDate(run.started)}</dd></div>
            <div><dt>Кто</dt><dd>{run.who ?? "-"}</dd></div>
            <div><dt>Исполнитель</dt><dd>{run.runner ?? "-"}</dd></div>
          </dl>
          {run.bug_ids.length > 0 && (
            <p className="links">
              Баги: {run.bug_ids.map((b) => <Link key={b} to={`/bugs/${b}`}>{b}</Link>)}
            </p>
          )}
          <div className="segments" role="tablist">
            <button role="tab" aria-selected={tab === "tests"} onClick={() => setTab("tests")}>Тесты</button>
            <button role="tab" aria-selected={tab === "report"} disabled={!run.has_report} onClick={() => setTab("report")}>Отчёт</button>
            {run.has_allure ? (
              <a href={`/api/runs/${run.id}/allure`} target="_blank" rel="noreferrer">Allure</a>
            ) : (
              <span className="sub" title="Allure хранится вне git и в этой копии отсутствует">Allure нет</span>
            )}
          </div>
          {tab === "tests" ? <RunResults key={run.id} run={run} /> : <RunReport id={run.id} />}
        </>
      )}
    </Loaded>
  );
}

const CLOSED = new Set(["closed", "fixed", "verified", "resolved", "rejected", "duplicate", "wontfix", "закрыт", "исправлен"]);
export const isOpenBug = (bug: Bug) => !CLOSED.has((bug.status ?? "").trim().toLowerCase());

export function BugsPage() {
  const [params, setParams] = useSearchParams();
  const project = params.get("project") ?? "";
  const severity = params.get("severity") ?? "";
  const open = params.get("open") === "1";
  const search = params.get("q") ?? "";
  const term = search.trim().toLowerCase();
  const fromBugs = "/bugs" + useLocation().search;
  const state = useLoad(() => getJson<Bug[]>(`/api/bugs${project ? `?project=${encodeURIComponent(project)}` : ""}`), [project]);
  return (
    <>
      <header className="page-head"><h1>Баги</h1></header>
      <div className="filter-bar history-tools" role="search" aria-label="Фильтры багов">
        <ProjectPicker />
        <label>Серьезность <select aria-label="Серьёзность" value={severity} onChange={e => setParams(updated(params, "severity", e.target.value))}>
          <option value="">Любая серьёзность</option>
          <option value="critical">critical</option>
          <option value="major">major</option>
          <option value="minor">minor</option>
          <option value="trivial">trivial</option>
        </select></label>
        <input type="search" aria-label="Поиск багов" placeholder="Номер, заголовок, модуль или стенд" value={search}
          onChange={e => setParams(updated(params, "q", e.target.value), { replace: true })} />
        <label className="check"><input type="checkbox" checked={open}
          onChange={e => setParams(updated(params, "open", e.target.checked ? "1" : ""))} />Только открытые</label>
        {(project || severity || search || open) && <Link to="/bugs">Сбросить фильтры</Link>}
      </div>
      <Loaded state={state}>
        {(bugs) => {
          const rows = bugs.filter(b => (!severity || b.severity === severity) && (!open || isOpenBug(b))
            && (!term || [b.id, b.title, b.module, b.stand].some(v => v?.toLowerCase().includes(term))));
          if (!rows.length) return <p role="status" className="message">{project || open || search || severity ? "По выбранным фильтрам багов нет" : "Багов пока нет"}</p>;
          return <>
          <div className="job-results"><span role="status" className="sub">Показано {rows.length} из {bugs.length}</span></div>
          <div className="table-wrap history compact-list">
            <table>
              <thead>
                <tr>
                  <th>Номер</th>
                  <th>Заголовок</th>
                  <th>Серьёзность</th>
                  <th>Статус</th>
                  <th>Найден</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((bug) => (
                    <tr key={bug.id}>
                      <td className="nowrap"><Link to={`/bugs/${bug.id}`} state={{ fromBugs }}>{bug.id}</Link></td>
                      <td className="wide">
                        {bug.title}
                        {bug.restricted && <span className="tag muted">закрытый</span>}
                      </td>
                      <td data-label="Серьезность"><Severity value={bug.severity} /></td>
                      <td data-label="Статус">{bug.status ?? "-"}</td>
                      <td data-label="Найден" className="nowrap">{bug.found_date ?? "-"}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
          </>;
        }}
      </Loaded>
    </>
  );
}

export function BugPage() {
  const fromBugs = useLocation().state?.fromBugs;
  const from=useLocation().state?.fromCase;
  const { id = "" } = useParams();
  const state = useLoad(() => getJson<BugDetail>(`/api/bugs/${id}`), [id]);
  return (
    <Loaded state={state}>
      {(bug) => (
        <>
          {typeof fromBugs === "string" && /^\/bugs(?:\?|$)/.test(fromBugs) && <Link to={fromBugs}>← К багам</Link>}
          {typeof from==="string"&&from.startsWith("/tests?")&&<Link to={from}>← К тесту</Link>}
          {bug.run_id && <p className="links">Прогон <Link to={`/runs/${bug.run_id}`}>{bug.run_id}</Link>
            {bug.has_allure
              ? <a href={`/api/runs/${bug.run_id}/allure`} target="_blank" rel="noreferrer">Allure</a>
              : <span className="sub">{bug.has_allure === false ? "Отчет Allure отсутствует на этом портале" : "Доступность Allure не проверена"}</span>}
          </p>}
          <Markdown>{bug.body}</Markdown>
        </>
      )}
    </Loaded>
  );
}

const CHART = { width: 760, height: 220, left: 34, right: 8, top: 10, bottom: 8 };

/** Высота столбца - число тестов, поэтому разный объём наборов виден сразу, а доли читаются по сегментам. */
export function Trend({ points }: { points: TrendPoint[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const max = Math.max(1, ...points.map((p) => p.passed + p.failed + p.other));
  const plot = CHART.height - CHART.top - CHART.bottom;
  const step = (CHART.width - CHART.left - CHART.right) / points.length;
  const bar = Math.min(28, Math.max(4, step - 4));
  const y = (value: number) => (value / max) * plot;
  const baseline = CHART.height - CHART.bottom;
  const active = hover === null ? null : points[hover];
  return (
    <figure className="chart">
      <div className="legend">
        <span><i className="swatch pass" /> прошли</span>
        <span><i className="swatch critical" /> упали</span>
        <span><i className="swatch muted" /> прочее</span>
      </div>
      <div className="plot">
        <svg viewBox={`0 0 ${CHART.width} ${CHART.height}`} role="img" aria-label="Итоги последних прогонов" onMouseLeave={() => setHover(null)}>
          {[0, 0.5, 1].map((share) => (
            <g key={share}>
              <line className={share === 0 ? "axis" : "grid"} x1={CHART.left} x2={CHART.width - CHART.right} y1={baseline - share * plot} y2={baseline - share * plot} />
              <text className="tick" x={CHART.left - 6} y={baseline - share * plot + 4} textAnchor="end">{Math.round(max * share)}</text>
            </g>
          ))}
          {points.map((point, index) => {
            const x = CHART.left + index * step + (step - bar) / 2;
            let top = baseline;
            const segments = (
              [["pass", point.passed], ["critical", point.failed], ["muted", point.other]] as const
            ).filter(([, value]) => value > 0);
            return (
              <g key={point.id} onMouseEnter={() => setHover(index)}>
                <rect className="hit" x={CHART.left + index * step} y={CHART.top} width={step} height={plot} />
                {segments.map(([tone, value], i) => {
                  const height = Math.max(1, y(value) - (i > 0 ? 2 : 0));
                  top -= height + (i > 0 ? 2 : 0);
                  return <rect key={tone} className={`fill ${tone}`} x={x} y={top} width={bar} height={height} rx={i === segments.length - 1 ? 2 : 0} />;
                })}
              </g>
            );
          })}
        </svg>
        {active && hover !== null && (
          <div className="tooltip" style={{ left: `${((CHART.left + (hover + 0.5) * step) / CHART.width) * 100}%` }}>
            <b>{active.suite}</b>
            <div className="sub">{formatDate(active.started)}</div>
            <div>✓ прошли: {active.passed}</div>
            <div>✕ упали: {active.failed}</div>
            {active.other > 0 && <div>○ прочее: {active.other}</div>}
          </div>
        )}
      </div>
      <details>
        <summary>Таблица</summary>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Прогон</th><th>Прошли</th><th>Упали</th><th>Прочее</th></tr></thead>
            <tbody>
              {points.map((p) => (
                <tr key={p.id}><td><Link to={`/runs/${p.id}`}>{p.id}</Link></td><td>{p.passed}</td><td>{p.failed}</td><td>{p.other}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

export function StatsPage() {
  const [params] = useSearchParams();
  const project = params.get("project") ?? "";
  const state = useLoad(() => getJson<Stats>(`/api/stats${project ? `?project=${encodeURIComponent(project)}` : ""}`), [project]);
  return (
    <>
      <header className="page-head"><h1>Статистика</h1></header>
      <div className="filter-bar" role="group" aria-label="Фильтры статистики">
        <ProjectPicker />
        {project && <Link to="/stats">Сбросить фильтр</Link>}
      </div>
      <Loaded state={state}>
        {(stats) => (
          <>
            <div className="tiles">
              <div><span>Прошло тестов</span><b>{stats.pass_rate === null ? "-" : `${Math.round(stats.pass_rate * 100)} %`}</b></div>
              <div><span>Прогонов</span><b>{stats.runs}</b></div>
              <div><span>Выполнено тестов</span><b>{stats.tests_executed}</b></div>
              <div>
                <span>Баги</span>
                <b>{stats.bugs_by_severity.reduce((sum, item) => sum + item.count, 0)}</b>
                <div className="tag-row">
                  {stats.bugs_by_severity.map((item) => <span key={item.name}><Severity value={item.name} /> {item.count}</span>)}
                </div>
              </div>
            </div>
            <h2>Последние прогоны</h2>
            <Trend points={stats.trend} />
          </>
        )}
      </Loaded>
    </>
  );
}
