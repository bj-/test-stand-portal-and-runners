import { useEffect, useRef, useState, type ReactNode, type SyntheticEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { projectOwner, getJson, permits, sendJson, type Me, type Project, type Stand, type StandAction, type StandInfo, type StandRun } from "./api";
import { StandEnergy } from "./stand-energy";
import { StandPower, StandState, standHealth, standStatus, POWER_ACTIONS } from "./stand-power";
import { Loaded, Markdown, formatDate, useLoad } from "./common";
import { ConfirmDialog, Modal, type Consequences } from "./confirm";
import { TestDatasets } from "./test-data";
import { BranchRef, CommitDate, CommitRef, RevisionStatus } from "./stand-revisions"
import { ProjectFilter } from "./pages";
import { standJobsUrl } from "./jobs";

const JOB_STATUS: Record<string, { icon: string; tone: string }> = {
  queued: { icon: "○", tone: "muted" },
  running: { icon: "▶", tone: "warning" },
  done: { icon: "✓", tone: "good" },
  failed: { icon: "✕", tone: "critical" },
  cancelled: { icon: "–", tone: "muted" },
};

// В хранилище попадает только раскрытие, без содержимого карточек и доступов.
function useDisclosure(storageScope: string, identity: string[], initiallyOpen: boolean) {
  const key = `portal:stands:disclosure:v1:${JSON.stringify([storageScope, ...identity])}`;
  const [open, setOpen] = useState(() => {
    try {
      const saved = localStorage.getItem(key);
      return saved === "true" ? true : saved === "false" ? false : initiallyOpen;
    } catch {
      return initiallyOpen;
    }
  });
  const update = (value: boolean) => {
    setOpen(value);
    try { localStorage.setItem(key, String(value)); } catch { /* Без storage раскрытие работает в текущей странице. */ }
  };
  return { open, onToggle: (event: SyntheticEvent<HTMLDetailsElement>) => {
    if (event.target === event.currentTarget) update(event.currentTarget.open);
  } };
}

// При обновлении оставляем карточки на месте, сохраняя раскрытие и открытые диалоги.
function useRefresh<T>(url: string, reload: number) {
  const [state, setState] = useState<{ data: T | null; error: string | null; loading: boolean }>({ data: null, error: null, loading: true });
  useEffect(() => {
    let active = true;
    setState((previous) => ({ ...previous, error: null, loading: true }));
    getJson<T>(url)
      .then((data) => { if (active) setState({ data, error: null, loading: false }); })
      .catch((error: Error) => { if (active) setState((previous) => ({ ...previous, error: error.message, loading: false })); });
    return () => { active = false; };
  }, [url, reload]);
  return state;
}

export function StandsPage({ storageScope, me }: { storageScope: string; me: Me }) {
  const [reload, setReload] = useState(0);
  const projects = useRefresh<Project[]>("/api/projects", reload);
  const canCreate = permits(me, "stand.create");
  const [params] = useSearchParams();
  const selected = params.get("project");
  const stand = params.get("stand");
  const visible = projects.data?.filter(p => !selected || p.code === selected);
  return (
    <>
      <header className="page-head stands-heading">
        <h1>Стенды</h1>
        {!me.is_guest && me.role === "admin" && <Link to="/stands/projects/new">Создать проект</Link>}
        {canCreate && <Link className="button" to={selected ? `/stands/new?project=${encodeURIComponent(selected)}` : "/stands/new"}>Создать стенд</Link>}
      </header>
      <div className="filter-bar stand-toolbar" role="group" aria-label="Отбор стендов">
        {projects.data && <ProjectFilter projects={projects.data} />}
        {stand && <Link to={selected ? `/stands?project=${encodeURIComponent(selected)}` : "/stands"}>Все стенды проекта</Link>}
        {selected && <Link to="/stands">Сбросить фильтр</Link>}
        <button className="secondary" onClick={() => setReload(value => value + 1)}>Обновить</button>
      </div>
      {projects.error && <p className="message error" role="alert">Не удалось загрузить проекты: {projects.error}</p>}
      {projects.loading && !projects.data && <p className="message" role="status">Загрузка проектов…</p>}
      {projects.data?.length === 0 && <p className="message">Проекты в установке не описаны</p>}
      {selected && projects.data && !visible?.length && <p className="message">Проект недоступен. <Link to="/stands">Все проекты</Link></p>}
      <div className="stand-projects">
        {visible?.map((project) => <ProjectStands key={project.code} selectedStand={stand} project={project} reload={reload} storageScope={storageScope} me={me} />)}
      </div>
    </>
  );
}

function ProjectStands({ project, reload, storageScope, me, selectedStand }: { selectedStand: string | null; project: Project; reload: number; storageScope: string; me: Me }) {
  const [refresh, setRefresh] = useState(0);
  const stands = useRefresh<Stand[]>(`/api/projects/${encodeURIComponent(project.code)}/stands`, reload + refresh);
  const disclosure = useDisclosure(storageScope, ["project", project.code], true);
  return (
    <details className="stand-project" {...(selectedStand ? { open: true } : disclosure)}>
      <summary className="project-head">
        <h2>{project.title}</h2>
        {!project.title.toUpperCase().includes(project.code.toUpperCase()) && <span className="project-code">{project.code}</span>}
        {stands.data && <span className="stand-count">{selectedStand ? `Показано ${stands.data.filter(s => s.name === selectedStand).length} из ${stands.data.length}` : `Стендов: ${stands.data.length}`}</span>}
        {stands.loading && !stands.data && <span className="sub">Загрузка…</span>}
        {stands.error && <span className="tag critical">Ошибка загрузки</span>}
      </summary>
      <div className="project-stands-body" aria-busy={stands.loading}>
        {(permits(me, "stand.create") || me.role === "admin") && <div className="links project-commands">
          {permits(me, "stand.create") && <Link to={`/stands/new?project=${encodeURIComponent(project.code)}`}>Создать стенд в проекте</Link>}
          {me.role === "admin" && <Link to={`/stands/catalog/${encodeURIComponent(project.code)}`}>Каталог проекта</Link>}
        </div>}
        {stands.error && <p className="message error" role="alert">Не удалось загрузить стенды: {stands.error}</p>}
        {stands.loading && !stands.data && <p className="message" role="status">Загрузка стендов…</p>}
        {stands.data?.length === 0 && <p className="sub empty-stands">В проекте пока нет стендов</p>}
        <div className="stands">
          {selectedStand && stands.data && !stands.data.some(s => s.name === selectedStand) && <p className="message">Стенд недоступен</p>}
          {stands.data?.filter(s => !selectedStand || s.name === selectedStand).map((stand) => <StandCard focused={!!selectedStand} key={stand.name} project={project.code} stand={stand} storageScope={storageScope} me={me} disabled={stands.loading || !!stands.error} onRefresh={() => setRefresh((value) => value + 1)} />)}
        </div>
      </div>
    </details>
  );
}

function StandCard({ project, stand, storageScope, me, disabled, onRefresh, focused }: { focused: boolean; project: string; stand: Stand; storageScope: string; me: Me; disabled: boolean; onRefresh: () => void }) {
  const disclosure = useDisclosure(storageScope, ["stand", project, stand.name], false);
  const { tone } = standStatus(stand);
  return (
    <details className="card stand" data-tone={tone} {...(focused ? { open: true } : disclosure)}>
      <summary className="stand-head">
        <h3>{stand.title}</h3>
        {stand.mode === "ephemeral" && <span className="tag info">Временный{stand.expires && <> · до <time dateTime={stand.expires}>{formatDate(stand.expires)}</time></>}</span>}
        <StandPower project={project} stand={stand} me={me} disabled={disabled} onRefresh={onRefresh} />
        <StandState stand={stand} />
      </summary>
      <StandContents project={project} stand={stand} me={me} refresh={onRefresh} />
    </details>
  );
}

export function LegacyStandPage({ me }: { me: Me }) {
  const { project = "", name = "" } = useParams();
  const projects=useLoad(()=>getJson<Project[]>("/api/projects"),[]);
  const owner=projectOwner(projects.data??[],project)?.code??project;
  return <LegacyStandDetail key={`${owner}/${name}`} me={me} project={owner} name={name} />;
}

function LegacyStandDetail({ me, project, name }: { me: Me; project: string; name: string }) {
  const [reload, setReload] = useState(0);
  const state = useRefresh<Stand[]>(`/api/projects/${encodeURIComponent(project)}/stands`, reload);
  const stand = state.data?.find((item) => item.name === name);
  return <>
    <p className="links"><Link to={`/stands?project=${encodeURIComponent(project)}`}>← Стенды проекта</Link></p>
    {state.error && <p className="message error" role="alert">{state.error}</p>}
    {state.loading && <p className="sub" role="status">Обновление…</p>}
    {stand?.source === "yaml" ? <>
      <header className="page-head">
        <div><h1>{stand.title}</h1><p className="sub">Сборки и состояние · {project}</p></div>
        <StandPower project={project} stand={stand} me={me} disabled={state.loading || !!state.error} onRefresh={() => setReload((value) => value + 1)} />
        <StandState stand={stand} />
        <button className="link" onClick={() => setReload((value) => value + 1)}>Обновить</button>
      </header>
      <section className="card stand">
        <StandContents project={project} stand={stand} me={me} detailsPage refresh={() => setReload(value => value + 1)} />
      </section>
    </> : !state.loading && <p className="message">Стенд не найден в конфигурации проекта.</p>}
  </>;
}

export function StandContents({ project, stand, me, refresh, detailsPage = false }: { refresh: () => void; project: string; stand: Stand; me: Me; detailsPage?: boolean }) {
  const health = standHealth(stand);
  const limited = health === "limited";
  const broken = health === "broken";
  const modules = new Map<string, boolean>();
  for (const check of stand.health.checks) {
    if (check.component) modules.set(check.component, check.ok && modules.get(check.component) !== false);
  }
  const reasons = stand.health.reasons.filter((reason) => reason !== "известная проблема");
  const managed = stand.source === "database";
  const standUrl = `/stands/${encodeURIComponent(project)}/${encodeURIComponent(stand.name)}${managed ? "" : "/status"}`;
  const startQuery = new URLSearchParams({ project, [managed ? "stand" : "legacyStand"]: stand.name });
  return (
      <div className="stand-body">
        <p className="links">
          {!me.is_guest && !detailsPage && <Link to={standUrl}>Сборки и состояние</Link>}
          {!me.is_guest && stand.can_run && <Link to={`/start?${startQuery}`}>Запустить прогон</Link>}
          <Link to={standJobsUrl(project, stand.name)}>Задачи стенда</Link>
        </p>

        {stand.energy && <StandEnergy project={project} stand={stand} energy={stand.energy} refresh={refresh} />}
        {health !== "inactive" && health !== "unknown" && modules.size > 0 && (
          <Block title="Доступность модулей">
            <ul className="module-probes">
              {[...modules].map(([name, ok]) => (
                <li key={name} className={ok ? "" : "probe-failed"}>
                  <strong>{name}</strong> {ok ? "отвечает" : "не прошел проверку доступности"}
                </li>
              ))}
            </ul>
          </Block>
        )}
        {(limited || broken) && (
          <div className={`alert ${limited ? "stand-health-limited" : ""}`}>
            {broken && <strong>Стенд не готов к работе</strong>}
            {stand.problem && <Markdown>{stand.problem}</Markdown>}
            {reasons.length > 0 && (
              <ul>{reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
            )}
          </div>
        )}
        {health === "unknown" && !stand.energy && (
          <p className="sub">Доступность текущей сборки пока не подтверждена.</p>
        )}

        {stand.description && <Markdown>{stand.description}</Markdown>}

        {stand.links.length > 0 && (
          <Block title="Адреса">
            <table className="kv">
              <tbody>
                {stand.links.filter((link) => !me.is_guest || !link.url.startsWith("/api/stand-builds/")).map((link) => (
                  <tr key={link.url}>
                    <th>{link.title}</th>
                    <td><a href={link.url} target="_blank" rel="noreferrer">{link.url}</a></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Block>
        )}

        {stand.access && stand.access.length > 0 && (
          <Block title="Доступы">
            <table className="kv">
              <tbody>{stand.access.map((a) => <AccessRow key={a.title} {...a} />)}</tbody>
            </table>
          </Block>
        )}

        {stand.info ? <BuildInfo info={stand.info} /> : detailsPage && <p className="sub">Нет сохраненных сведений о последней сборке.</p>}

        <Block title="Окружения тестов и последние прогоны">
          <ul className="plain environment-runs">
            {stand.environments.map((env) => (
              <li key={env}>
                <span>{env}</span>
                <RunLine run={stand.runs.find((r) => r.env === env)} />
              </li>
            ))}
          </ul>
        </Block>

        {stand.health.checks.length > 0 && (
          <details>
            <summary className="sub">Проверка стенда{stand.health.checked ? `, ${formatDate(stand.health.checked)}` : ""}</summary>
            <ul className="plain checks">
              {stand.health.checks.map((c) => (
                <li key={c.name}>
                  <span className={`tag ${c.ok ? "good" : "critical"}`}>{c.ok ? "✓" : "✕"}</span> {c.name}
                  {c.detail && <span className="sub"> - {c.detail}</span>}
                </li>
              ))}
            </ul>
          </details>
        )}

        <StandActions project={project} stand={stand} />

        {stand.jobs.length > 0 && (
          <Block title="Последние действия">
            <ul className="plain">
              {stand.jobs.map((job) => {
                const s = JOB_STATUS[job.status] ?? { icon: "?", tone: "muted" };
                return (
                  <li key={job.id}>
                    <span className={`tag ${s.tone}`}>{s.icon}</span>{" "}
                    <Link to={`/jobs/${job.id}`}>{job.title}</Link>{" "}
                    <span className="sub">{job.created_by}, {formatDate(job.created)}</span>
                  </li>
                );
              })}
            </ul>
          </Block>
        )}
      </div>
  );
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="block">
      <h3>{title}</h3>
      {children}
    </div>
  );
}

function AccessRow({ title, value, secret }: { title: string; value: string; secret: boolean }) {
  const [shown, setShown] = useState(!secret);
  const [copied, setCopied] = useState(false);
  const copy = () =>
    navigator.clipboard?.writeText(value).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  return (
    <tr>
      <th>{title}</th>
      <td>
        <code>{shown ? value : "••••••••"}</code>{" "}
        {secret && <button className="link" onClick={() => setShown(!shown)}>{shown ? "скрыть" : "показать"}</button>}
        <button className="link" onClick={copy}>{copied ? "скопировано" : "копировать"}</button>
      </td>
    </tr>
  );
}

export function BuildInfo({ info }: { info: StandInfo }) {
  const components = info.components ?? [];
  return (
    <Block title="Что на стенде">
      <table className="kv">
        <tbody>
          <tr><th>Собран</th><td>{info.built ? formatDate(info.built) : "нет сведений"}{info.built_on === "server" ? ", на сервере" : ""}</td></tr>
          <tr><th>Развёрнут</th><td>{info.deployed ? formatDate(info.deployed) : "нет сведений"}</td></tr>
          {info.migrations?.last && (
            <tr>
              <th>Миграции</th>
              <td>
                применено {info.migrations.applied}
                {info.migrations.in_build !== undefined ? ` из ${info.migrations.in_build}` : ""}, последняя <code>{info.migrations.last}</code>
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {components.length > 0 ? (
        <div className="table-wrap">
          <table className="components">
            <thead>
              <tr><th>Компонент</th><th>Ветка</th><th>Коммит</th><th>Состояние</th><th>Дата коммита</th><th>Версия</th><th>API</th></tr>
            </thead>
            <tbody>
              {components.map((c) => (
                <tr key={c.name}>
                  <td>{c.name}</td>
                  <td><BranchRef value={c.ref} /></td>
                  <td><CommitRef sha={c.commit} href={c.commit_url} subject={c.subject} /></td>
                  <td><RevisionStatus revision={c} /></td>
                  <td className="nowrap"><CommitDate value={c.commit_date} /></td>
                  <td>{c.version || "-"}</td>
                  <td>{c.api_version || "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="sub">Ревизии и версии появятся после пересборки из портала.</p>
      )}
    </Block>
  );
}

function RunLine({ run }: { run: StandRun | undefined }) {
  if (!run) return <span className="sub">Прогонов не было</span>;
  return (
    <span className="run-line">
      <Link to={`/runs/${run.id}`}>{run.suite}</Link>
      <span className="sub">{formatDate(run.started)}</span>
      <span>
        {run.gate_failed && "Остановлен на стартовой проверке · "}
        Прошло {run.passed} из {run.tests}
        {run.failed > 0 && ` · Не прошли ${run.failed}`}
        {run.errors > 0 && ` · Ошибки ${run.errors}`}
      </span>
    </span>
  );
}

// Что делает каждое действие и чем грозит - показывается в окне подтверждения. Общее для любых стендов: устройство
// конкретного стенда описано в его манифесте (описание, засев).
const ACTION_INFO: Record<string, Consequences> = {
  stop: {
    what: ["Остановить сервисы стенда, сохранив данные и сборку"],
    risks: ["Стенд будет недоступен до запуска. Текущие запросы могут прерваться."],
  },
  deploy: {
    what: [
      "Собрать образы компонентов стенда из указанных веток или коммитов",
      "Накатить миграции базы и перезапустить приложения",
      "Применить включённые наборы с автоприменением; ошибка набора останавливает цепочку",
      "Обновить сведения о стенде и запустить смоук-прогон",
    ],
    risks: [
      "Стенд недоступен на время сборки и перезапуска (обычно несколько минут)",
      "Если на стенде идёт прогон, пересборка дождётся его окончания, а новые прогоны будут ждать пересборку",
      "Код на стенде сменится на выбранные ревизии; неудачная ревизия сделает стенд нерабочим до следующей пересборки",
      "Данные стенда сохраняются, но миграции из выбранной ревизии изменят схему базы",
    ],
  },
  restart: {
    what: [
      "Поднять все сервисы стенда без пересборки, пересоздать изменённые контейнеры",
      "Обновить проверку стенда и запустить смоук-прогон",
    ],
    risks: [
      "Сервисы стенда кратковременно недоступны, идущие запросы могут оборваться",
      "Если на стенде идёт прогон, перезапуск дождётся его окончания",
      "Данные стенда сохраняются",
    ],
  },
  reset: {
    what: [
      "Удалить ВСЕ данные стенда: базу, файлы, кэш и почту",
      "Развернуть стенд заново, накатить миграции",
      "Засеять тестовые данные, если засев описан у стенда, и запустить смоук-прогон",
      "До смоук-прогона применить включённые наборы с автоприменением; ошибка набора останавливает цепочку",
    ],
    risks: [
      "Необратимо: всё, что создано на стенде вручную и тестами, пропадёт без возможности восстановления",
      "Коллеги, работающие со стендом, потеряют свои данные и сеансы",
      "Стенд недоступен несколько минут",
    ],
  },
};

const MANAGED_ACTION_INFO: Record<string, Consequences> = {
  deploy: {
    what: ["Повторно собрать и развернуть последние сохранённые версии исходников (SHA).",
      "Выполнить этапы шаблона, сохранённый план тестовых данных и проверки стенда. Результат появится в истории сборок."],
    risks: ["Стенд будет недоступен во время сборки и развёртывания.",
      "Данные сохраняются; миграции и сохранённый план подготовки данных могут изменить их по правилам шаблона."],
  },
  restart: {
    what: ["Перезапустить сервисы существующего стенда без пересборки и применения тестовых данных.",
      "Результат появится в журнале задачи."],
    risks: ["Сервисы кратковременно недоступны. Перезапуск дождётся освобождения стенда.", "Данные и тома стенда сохраняются."],
  },
};

export function StandActions({ project, stand, disabled = false, onQueued }: {
  project: string; stand: Stand; disabled?: boolean; onQueued?: () => void;
}) {
  const navigate = useNavigate();
  const [open, setOpen] = useState<StandAction | null>(null);
  const [params, setParams] = useState<Record<string, string>>({});
  const [testDataOpen, setTestDataOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const pendingRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [queued, setQueued] = useState<{ id: number; message: string } | null>(null);

  const allowed = stand.actions.filter((a) => a.allowed && !POWER_ACTIONS.includes(a.name) && a.name !== "seed" && a.name !== "reset");
  if (allowed.length === 0 && !stand.can_view_test_data) return null;

  const queue = async (action: StandAction, body: object) => {
    if (pendingRef.current || disabled) return;
    pendingRef.current = true;
    setPending(true);
    setError(null);
    setQueued(null);
    try {
      const job = await sendJson<{ id: number; message?: string }>(`/api/projects/${encodeURIComponent(project)}/stands/${encodeURIComponent(stand.name)}/${action.name}`, "POST", body);
      if (stand.source === "database") {
        setQueued({ id: job.id, message: job.message ?? "Действие поставлено в очередь." });
        setOpen(null);
        onQueued?.();
      } else navigate(`/jobs/${job.id}`);
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "Не удалось получить результат запроса. Обновите состояние стенда.";
      setError(message);
      throw cause;
    } finally {
      pendingRef.current = false;
      setPending(false);
    }
  };
  const start = (action: StandAction) => {
    if (!ACTION_INFO[action.name]) {
      void queue(action, {}).catch(() => undefined); // «Состояние», «Логи» - подтверждение не нужно
      return;
    }
    setParams(Object.fromEntries(stand.params.map((p) => [p.name, p.default])));
    setOpen(action);
  };

  return (
    <>
      <div className="stand-actions" role="group" aria-label={`Действия стенда ${stand.title}`}>
        <div className="actions stand-actions-main">
          {allowed.filter((action) => !["status", "logs"].includes(action.name)).map((action) => (
            <button key={action.name} className={action.name === "deploy" ? "primary" : "secondary"}
              disabled={disabled || pending} onClick={() => start(action)}>{action.title}</button>
          ))}
          {stand.can_view_test_data && <button className="secondary" onClick={() => setTestDataOpen(true)}>Тестовые данные</button>}
        </div>
        <div className="actions stand-actions-tools">
          {allowed.filter((action) => ["status", "logs"].includes(action.name)).map((action) => (
            <button key={action.name} className="secondary" disabled={disabled || pending} onClick={() => start(action)}>
              <span aria-hidden="true">{action.name === "status" ? "↻" : "≡"}</span> {action.title}
            </button>
          ))}
        </div>
      </div>
      {error && !open && <p className="message error" role="alert">{error}</p>}
      {queued && <p className="notice" role="status">{queued.message} <Link to={`/jobs/${queued.id}`}>Журнал задачи №{queued.id} →</Link></p>}
      {testDataOpen && <TestDataDialog project={project} stand={stand} onClose={() => setTestDataOpen(false)} />}
      {open && (
        <ConfirmDialog
          title={`${open.title}: ${stand.title}`}
          info={stand.source === "database" && open.name !== "stop" ? MANAGED_ACTION_INFO[open.name] : ACTION_INFO[open.name]}
          danger={open.destructive}
          confirmWord={open.destructive && open.name !== "stop" ? stand.name : undefined}
          confirmLabel={open.name === "stop" ? "Остановить" : open.destructive ? "Удалить данные и развернуть" : "Поставить в очередь"}
          onClose={() => setOpen(null)}
          onConfirm={() => queue(open, open.name === "deploy" ? { params } : open.destructive ? { confirm: true } : {})}
        >
          {open.name === "deploy" && stand.params.length > 0 && (
            <div className="form">
              {stand.params.map((p) => (
                <label key={p.name}>{p.title}
                  <input value={params[p.name] ?? ""} placeholder={p.default}
                    onChange={(e) => setParams({ ...params, [p.name]: e.target.value })} />
                </label>
              ))}
              <span className="sub">Ветка или коммит. Пустое поле - ревизия по умолчанию.</span>
            </div>
          )}
        </ConfirmDialog>
      )}
    </>
  );
}

const SEED_INFO: Consequences = {
  what: [
    "Выполнить базовый засев, описанный в конфигурации стенда",
    "Применить включённые наборы с автоприменением в заданном порядке",
  ],
  risks: [
    "Данные изменятся по правилам засева и подключённых наборов",
    "Ошибка применения набора остановит цепочку; изменения предыдущих целей могут сохраниться",
    "Если на стенде идёт прогон, засев дождётся его окончания",
  ],
};

/** Просмотр не создаёт задач. Засев и сброс запускаются только после подтверждения. */
function TestDataDialog({ project, stand, onClose }: { project: string; stand: Stand; onClose: () => void }) {
  const navigate = useNavigate();
  const [action, setAction] = useState<StandAction | null>(null);
  if (!stand.can_view_test_data) return <p className="message">Недостаточно прав для просмотра тестовых данных.</p>;
  const confirmation = action ? (
    <ConfirmDialog
      title={`${action.title}: ${stand.title}`}
      info={action.name === "seed" ? SEED_INFO : ACTION_INFO.reset}
      danger={action.destructive}
      confirmWord={action.destructive ? stand.name : undefined}
      confirmLabel={action.destructive ? "Удалить данные и развернуть" : "Засеять"}
      onClose={() => setAction(null)}
      onConfirm={() => sendJson<{ id: number }>(`/api/projects/${project}/stands/${stand.name}/${action.name}`, "POST", action.destructive ? { confirm: true } : {})
        .then((job) => navigate(`/jobs/${job.id}`))}
    />
  ) : null;

  const seed = stand.actions.find((a) => a.name === "seed");
  const reset = stand.actions.find((a) => a.name === "reset");
  return (
    <>
    <Modal title={`Тестовые данные: ${stand.title}`} className="test-data-dialog" onClose={onClose}>
        <div className="modal-body">
          <p><Link to="/help#test-datasets" onClick={onClose}>Как создавать наборы</Link></p>
          <section>
            <h3>Состав тестовых данных</h3>
            {stand.seed_info ? <Markdown>{stand.seed_info}</Markdown> : <p className="sub">Состав тестовых данных для этого стенда не описан в конфигурации установки.</p>}
          </section>
          <p className="sub">Открытие окна не меняет данные стенда и не запускает задачи.</p>
          <TestDatasets key={`${project}/${stand.name}`} project={project} stand={stand.name} />
          {(seed?.allowed || reset?.allowed) && <section className="test-data-actions">
            <h3>Управление данными</h3>
            {seed?.allowed && <div>
              <button className="primary" onClick={() => setAction(seed)}>Засеять</button>
              <p className="sub">Выполнить засев стенда и применить включённые наборы с автоприменением. Перед запуском — подтверждение.</p>
            </div>}
            {reset?.allowed && <div>
              <button className="secondary danger" onClick={() => setAction(reset)}>Сбросить данные</button>
              <p className="sub">Удалить ВСЕ данные стенда и развернуть заново. Потребуется ввести название стенда.</p>
            </div>}
          </section>}
          {!seed && <p className="sub">У этого стенда команда засева не описана.</p>}
        </div>
        <footer><button className="secondary" onClick={onClose}>Закрыть</button></footer>
    </Modal>
    {confirmation}
    </>
  );
}

/** Совместимость со ссылками на прежнюю страницу засева. */
export function SeedPage() {
  const { project = "", name = "" } = useParams();
  const navigate = useNavigate();
  const state = useLoad(() => getJson<Stand[]>(`/api/projects/${project}/stands`), [project]);
  return (
    <>
      <p className="links"><Link to={`/stands?project=${encodeURIComponent(project)}`}>← Стенды проекта</Link></p>
      <Loaded state={state}>
        {(stands) => {
          const stand = stands.find((s) => s.name === name);
          if (!stand) return <p className="message">Стенд не найден</p>;
          return <TestDataDialog project={project} stand={stand} onClose={() => navigate("/stands")} />;
        }}
      </Loaded>
    </>
  );
}
