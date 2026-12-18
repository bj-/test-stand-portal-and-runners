import { Link, useParams, useSearchParams } from "react-router-dom";
import { useState } from "react";
import { getJson, type Project } from "./api";
import { Loaded, Markdown, useLoad } from "./common";

type ProjectSummary = {
  id: string;
  project: string;
  title: string;
  date: string;
  module: string;
  description: string;
  has_presentation: boolean;
};

type CoverageStatus = "covered" | "gap" | "blocked" | "unreachable" | "not-reviewed";
type Coverage = {
  schema: "test-coverage-v1";
  module: string;
  sources: { id: string; kind: "code" | "documentation"; repository: string; commit: string }[];
  items: {
    id: string; source: string; path: string; anchor: string; line_start?: number; line_end?: number;
    kind: "branch" | "condition" | "boundary" | "requirement"; operation?: string;
    invariant: string; status: CoverageStatus; tests: { id: string; evidence: string }[]; reason: string;
  }[];
};
type ProjectSummaryDetail = ProjectSummary & {
  markdown: string; coverage_state?: "absent" | "unavailable" | "available"; coverage?: Coverage | null;
};

const coverageLabels: Record<CoverageStatus, string> = {
  covered: "Доказано", gap: "Пробелы", blocked: "Заблокировано", unreachable: "Недостижимо", "not-reviewed": "Не проверено",
};
const coverageKinds = { branch: "Ветвь", condition: "Условие", boundary: "Граница", requirement: "Требование" };

function CoverageReview({ summary }: { summary: ProjectSummaryDetail }) {
  const [source, setSource] = useState("");
  const [status, setStatus] = useState("");
  const coverage = summary.coverage;
  if (summary.coverage_state !== "available" || !coverage) return (
    <section aria-label="Ревью покрытия">
      <h2>Ревью покрытия</h2>
      <p className="sub">{summary.coverage_state === "unavailable"
        ? "Артефакт покрытия недоступен или не соответствует схеме. Покрытие не подтверждено."
        : "Артефакт покрытия не опубликован. Покрытие не измерено."}</p>
    </section>
  );
  const scoped = coverage.items.filter((item) => !source || item.source === source);
  const items = scoped.filter((item) => !status || item.status === status);
  return <section className="coverage-review" aria-label="Ревью покрытия">
    <h2>Ревью покрытия · {coverage.module}</h2>
    <p className="sub">Аналитическое сопоставление кода и документации с проверками. «Доказано» означает наличие
      описанного утверждения в тесте. Это не трасса выполнения, не результат прогона и не измерение покрытия строк или ветвей.</p>
    <div className="summary-meta" aria-label="Количество пунктов по статусам">
      {(Object.keys(coverageLabels) as CoverageStatus[]).map((value) => (
        <span className="tag muted" key={value}>{coverageLabels[value]}: {scoped.filter((item) => item.status === value).length}</span>
      ))}
    </div>
    <div className="summary-meta">
      <label className="summary-filter">Источник
        <select value={source} onChange={(event) => setSource(event.target.value)}>
          <option value="">Все источники</option>
          {coverage.sources.map((entry) => <option key={entry.id} value={entry.id}>{entry.id} · {entry.repository}</option>)}
        </select>
      </label>
      <label className="summary-filter">Статус
        <select value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="">Все статусы</option>
          {Object.entries(coverageLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
    </div>
    <p className="sub">Показано {items.length} из {coverage.items.length} опубликованных пунктов. Это не полный знаменатель продукта.</p>
    {items.length === 0 ? <p className="message">Нет пунктов для выбранных фильтров.</p> : <div className="table-wrap">
      <table className="coverage-table">
        <thead><tr><th scope="col">Пункт и источник</th><th scope="col">Якорь</th><th scope="col">Ожидаемый результат</th>
          <th scope="col">Статус / причина</th><th scope="col">ID проверки / доказательство</th></tr></thead>
        <tbody>{items.map((item) => {
          const origin = coverage.sources.find((entry) => entry.id === item.source)!;
          return <tr key={item.id}>
            <td><strong>{item.id}</strong><div>{origin.id} · {origin.repository}</div>
              <div className="sub">{origin.kind === "code" ? "Код" : "Документация"}</div>
              <code title="Commit источника">{origin.commit}</code></td>
            <td><code>{item.path}</code><div>{item.anchor}</div>
              {item.line_start != null && <div className="sub">Строки: {item.line_start}{item.line_end != null && item.line_end !== item.line_start ? `–${item.line_end}` : ""}</div>}
              <div className="sub">{coverageKinds[item.kind]}</div></td>
            <td>{item.operation && <code>{item.operation}</code>}<div>{item.invariant}</div></td>
            <td><strong>{coverageLabels[item.status]}</strong>{item.reason && <div>{item.reason}</div>}</td>
            <td>{item.tests.length === 0 ? "Доказательства не указаны" : item.tests.map((test, index) => (
              <div key={`${test.id}-${index}`}><code>{test.id}</code><div>{test.evidence}</div></div>
            ))}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>}
  </section>;
}

const listUrl = (project: string) => `/summaries?project=${encodeURIComponent(project)}`;
const itemUrl = (project: string, id: string) => `/summaries/${encodeURIComponent(project)}/${encodeURIComponent(id)}`;
const listApi = (project: string) => `/api/projects/${encodeURIComponent(project)}/summaries`;
const itemApi = (project: string, id: string) => `${listApi(project)}/${encodeURIComponent(id)}`;

function SummaryDate({ date }: { date: string }) {
  const [year, month, day] = date.split("-");
  return <time dateTime={date}>{day}.{month}.{year}</time>;
}

export function ProjectSummariesTile({ project }: { project: string }) {
  const state = useLoad(() => getJson<ProjectSummary[]>(listApi(project)), [project]);
  const latest = state.data?.[0];
  return (
    <section className="gpanel summary-tile" aria-label="Сводки тестирования">
      <header>
        <h2>Сводки тестирования</h2>
        <Link className="more" to={listUrl(project)}>Все сводки →</Link>
      </header>
      <div className="gpanel-body">
        {state.error ? <p className="sub">Не удалось загрузить сводки.</p>
          : state.data === null ? <p className="sub">Загрузка сводок…</p>
          : latest ? (
            <div className="summary-latest">
              <div>
                <strong><Link to={itemUrl(latest.project, latest.id)}>{latest.title}</Link></strong>
                {latest.description && <p>{latest.description}</p>}
              </div>
              <span className="sub"><SummaryDate date={latest.date} /> · всего {state.data.length}</span>
            </div>
          ) : <p className="sub">У проекта пока нет сводок.</p>}
      </div>
    </section>
  );
}

function SummaryList({ project }: { project: string }) {
  const state = useLoad(() => getJson<ProjectSummary[]>(listApi(project)), [project]);
  return <Loaded state={state}>{(items) => items.length === 0 ? (
    <p className="message">У проекта пока нет сводок.</p>
  ) : (
    <ul className="summary-list">
      {items.map((summary) => (
        <li className="gpanel" key={summary.id}>
          <div className="gpanel-body">
            <div className="summary-meta sub">
              <SummaryDate date={summary.date} />
              {summary.module && <span className="tag info">{summary.module}</span>}
              {summary.has_presentation && <span className="tag muted">HTML-презентация</span>}
            </div>
            <h2><Link to={itemUrl(summary.project, summary.id)}>{summary.title}</Link></h2>
            {summary.description && <p>{summary.description}</p>}
          </div>
        </li>
      ))}
    </ul>
  )}</Loaded>;
}

export function ProjectSummariesPage() {
  const [params, setParams] = useSearchParams();
  const projects = useLoad(() => getJson<Project[]>("/api/projects"), []);
  const requested = params.get("project");
  return (
    <>
      <header className="page-head">
        <h1>Сводки тестирования</h1>
        <p className="notice summary-development">Раздел находится в разработке</p>
      </header>
      <p className="sub">Срезы по модулям и проектам: состав тестов, покрытие, результаты и выводы о готовности.</p>
      <Loaded state={projects}>{(items) => {
        const active = requested === null ? items[0] : items.find((project) => project.code === requested);
        return <>
          {items.length > 0 && (
            <div className="filter-bar" role="group" aria-label="Проект сводок">
              <label>Проект
              <select value={active?.code ?? ""} onChange={(event) => setParams({project: event.target.value})}>
                {!active && <option value="" disabled>Выберите проект</option>}
                {items.map((project) => <option key={project.code} value={project.code}>{project.title}</option>)}
              </select></label>
            </div>
          )}
          {active ? <SummaryList key={active.code} project={active.code} />
            : <p className="message">{items.length > 0 ? "Проект из ссылки не найден." : "Проектов нет."}</p>}
        </>;
      }}</Loaded>
    </>
  );
}

export function ProjectSummaryPage() {
  const { project = "", id = "" } = useParams();
  const url = itemApi(project, id);
  return <SummaryArticle key={url} project={project} url={url} />;
}

function SummaryArticle({ project, url }: { project: string; url: string }) {
  const state = useLoad(() => getJson<ProjectSummaryDetail>(url), [url]);
  return (
    <>
      <p className="summary-back"><Link to={listUrl(project)}>← К сводкам проекта</Link></p>
      <Loaded state={state}>{(summary) => (
        <>
          <header className="page-head summary-head">
            <div>
              <div className="summary-meta sub">
                <SummaryDate date={summary.date} />
                {summary.module && <span className="tag info">{summary.module}</span>}
              </div>
              <h1>{summary.title}</h1>
            </div>
            <div className="summary-downloads">
              <a href={`${url}/report`}>Скачать Markdown</a>
              {summary.has_presentation && <a className="button" href={`${url}/presentation`}>Скачать презентацию HTML</a>}
            </div>
          </header>
          <Markdown resolveUrl={(link) => link === "slides.html" ? `${url}/presentation` : undefined}>
            {summary.markdown}
          </Markdown>
          <CoverageReview summary={summary} />
        </>
      )}</Loaded>
    </>
  );
}
