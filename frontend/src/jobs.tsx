import { PageLinks } from "./pagination";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { projectOwner, getJson, permits, sendJson, type Catalog, type BugSuites, type TestCatalog, type Job, type JobDetail, type JobBatch, type JobListItem, type JobProjectFilter, type JobStandFilter, type Me, type Project } from "./api";
import { Loaded, formatDate, useLoad } from "./common";
import { ConfirmDialog, Modal } from "./confirm";
import { TestTree } from "./test-tree";
import { SuiteTree } from "./suite-tree";
import { JobWaitReason } from "./job-wait";
import { launchPlan, type LaunchPreview, type LaunchRequest } from "./job-launch";

const STATUS: Record<string, { icon: string; label: string; tone: string }> = {
  queued: { icon: "○", label: "в очереди", tone: "muted" },
  running: { icon: "▶", label: "выполняется", tone: "warning" },
  done: { icon: "✓", label: "завершена", tone: "good" },
  failed: { icon: "✕", label: "сбой", tone: "critical" },
  cancelled: { icon: "–", label: "отменена", tone: "muted" },
};

function Status({ value }: { value: string }) {
  const status = STATUS[value] ?? { icon: "?", label: value, tone: "muted" };
  return <span className={`tag ${status.tone}`}>{status.icon} {status.label}</span>;
}

const active = (status: string) => status === "queued" || status === "running";

function JobDuration({ job }: { job: Job }) {
  if (job.status === "queued" || job.status === "pending") {
    return <span title="Ещё не запущена">—</span>;
  }
  const started = job.started ? Date.parse(job.started) : NaN;
  const finished = job.finished ? Date.parse(job.finished) : job.status === "running" ? Date.now() : NaN;
  if (!Number.isFinite(started) || !Number.isFinite(finished) || finished < started) {
    return <span title="Длительность недоступна: нет корректного времени начала или завершения">—</span>;
  }
  const seconds = Math.floor((finished - started) / 1000);
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds / 3600) % 24;
  const minutes = Math.floor(seconds / 60) % 60;
  const compact = seconds < 60 ? "<1m" : [
    days > 0 ? `${days}d` : "",
    hours > 0 ? `${hours}h` : "",
    days === 0 && minutes > 0 ? `${minutes}m` : "",
  ].filter(Boolean).join(" ");
  const full = [
    days > 0 ? `${days}d` : "",
    `${hours}h`, `${minutes}m`, `${seconds % 60}s`,
  ].filter(Boolean).join(" ");
  return <span title={full}>{compact}</span>;
}

function usePolling<T>(url: string, stop: (value: T) => boolean) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const stopRef = useRef(stop);
  stopRef.current = stop;
  useEffect(() => {
    let alive = true;
    let timer = 0;
    const tick = () =>
      getJson<T>(url)
        .then((value) => {
          if (!alive) return;
          setData(value);
          setError(null);
          if (!stopRef.current(value)) timer = window.setTimeout(tick, 2000);
        })
        .catch((e: Error) => alive && setError(e.message));
    tick();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [url]);
  return { data, error };
}

export function DestructiveLaunchDialog({ plan, canDestroy, busy, error, onChoose, onClose }: {
  plan: ReturnType<typeof launchPlan>; canDestroy: boolean; busy: boolean; error: string | null;
  onChoose: (destructive: boolean) => void; onClose: () => void;
}) {
  const hasSafe = plan.safe.suites.length > 0;
  return <Modal className="launch-choice" title="Выберите состав прогона" busy={busy} onClose={onClose}>
    <div className="modal-body">
      <p>{plan.destructiveCount === null ? "В выбранных наборах могут быть разрушающие тесты."
        : `Разрушающих тестов в выбранных наборах — ${plan.destructiveCount}.`}</p>
      <p className="message">Разрушающие тесты могут заблокировать учетные записи на стенде или изменить его данные.</p>
      {plan.uncertain && <p>Точный состав части наборов определить не удалось. Без разрешения разрушающие тесты будут отключены при выполнении.</p>}
      {hasSafe ? <p>При запуске без разрушающих тестов остальные проверки выполнятся как обычно.</p>
        : <p role="status">В выбранных наборах нет безопасных тестов. Измените выбор или отмените запуск.</p>}
      {plan.skipped.length > 0 && <div>
        <p>Эти наборы будут пропущены целиком ({plan.skipped.length})</p>
        <ul>{plan.skipped.map(suite => <li key={suite}>{suite}</li>)}</ul>
      </div>}
      {!canDestroy && <p>У вас нет права на запуск разрушающих тестов.</p>}
      {error && <p className="message error" role="alert">{error}</p>}
    </div>
    <footer>
      <button type="button" className="primary" disabled={busy || !hasSafe} onClick={() => onChoose(false)}>Запустить без разрушающих</button>
      {canDestroy && <button type="button" className="secondary danger" disabled={busy} onClick={() => onChoose(true)}>Запустить с разрушающими</button>}
      <button type="button" className="link" disabled={busy} onClick={onClose}>Отмена</button>
    </footer>
  </Modal>;
}

export function StartPage({ canDestroy }: { canDestroy: boolean }) {
  const [params] = useSearchParams();
  const query = params.toString();
  const requestedProject = params.get("project") || "";
  const jobStand = params.get("jobStand");
  const projects = useLoad(() => getJson<Project[]>("/api/projects"), []);
  const [project, setProject] = useState({ query, code: requestedProject });
  const code = (project.query === query ? project.code : requestedProject) || projects.data?.[0]?.code || "";
  const owner=projectOwner(projects.data??[],code);
  const fromProject=owner?.code===(projectOwner(projects.data??[],requestedProject)?.code??requestedProject);
  function chooseCode(nextCode:string){
    setProject({query,code:nextCode});
    setTarget({key:"",value:""});
    setSuites([]);setSelected({});setSearch("");
    setForm({...form,ref:"",destructive:false});
  }
  // useLoad сохраняет предыдущие данные до запуска эффекта: проверяем их проект.
  const catalogLoad = useLoad(async () => ({ code, data: code ? await getJson<Catalog>(`/api/projects/${encodeURIComponent(code)}/catalog?picker=true`) : null }), [code]);
  const catalog = { ...catalogLoad, data: catalogLoad.data?.code === code ? catalogLoad.data : null };
  const data = catalog.data?.data;
  // В истории задач есть ID стенда, тип назначения определяет актуальный каталог.
  const legacyJob = jobStand && data?.legacy_stands && Object.hasOwn(data.legacy_stands, jobStand);
  const requestedStand = jobStand && !legacyJob ? jobStand : params.get("stand");
  const requestedLegacy = legacyJob ? jobStand : params.get("legacyStand");
  const targetKey = JSON.stringify([code, query]);
  const [target, setTarget] = useState<{ key: string; value: string; message?: string }>({ key: "", value: "" });
  const legacyStandEnvs = fromProject && requestedLegacy !== null && data?.legacy_stands
    && Object.hasOwn(data.legacy_stands, requestedLegacy) ? data.legacy_stands[requestedLegacy] : undefined;
  const legacyEnvironments = legacyStandEnvs ?? (fromProject&&owner?.profiles&&requestedLegacy ? [] :
    data?.legacy_environments ?? data?.environments ?? []);
  const runStands = legacyStandEnvs ? [] : data?.run_stands ?? [];
  const legacyValue = (env: string) => JSON.stringify(["legacy", env]);
  const managedValue = (stand: string, binding: string) => JSON.stringify(["managed", stand, binding]);
  const targetValue = target.key === targetKey ? target.value : "";
  const selectedStand = runStands.find((stand) => stand.bindings.some((binding) => managedValue(stand.id, binding.id) === targetValue));
  const selectedBinding = selectedStand?.bindings.find((binding) => managedValue(selectedStand.id, binding.id) === targetValue);
  const selectedEnv = legacyEnvironments.find((env) => legacyValue(env) === targetValue);
  const validTarget = !!data && !(fromProject && requestedLegacy && !legacyStandEnvs && owner?.profiles) && (!!selectedBinding || selectedEnv !== undefined);
  useEffect(() => {
    if (!data || target.key === targetKey) return;
    const stand = code === requestedProject && requestedStand !== null ? data.run_stands?.find((item) => item.id === requestedStand) : undefined;
    const binding = stand?.bindings.find((item) => item.id === "baseUrl") ?? stand?.bindings[0];
    setTarget({ key: targetKey, value: stand && binding ? managedValue(stand.id, binding.id)
        : legacyStandEnvs?.length === 1 ? legacyValue(legacyStandEnvs[0]) : "",
      ...(legacyStandEnvs && legacyStandEnvs.length > 1 ? { message: "Выберите окружение этого стенда." }
        : fromProject && ((requestedStand !== null && !binding) || (requestedLegacy !== null && !legacyStandEnvs))
          ? { message: "Стенд из ссылки недоступен для запуска. Выберите окружение или стенд вручную." } : {}) });
  }, [data, target.key, targetKey, code, requestedProject, requestedStand, requestedLegacy, legacyStandEnvs]);
  const [form, setForm] = useState({ ref: "", tags: "", groups: "", destructive: false });
  const [branches, setBranches] = useState<{ code: string; data?: string[]; error?: string }>({ code: "" });
  useEffect(() => {
    let alive = true;
    setBranches({ code });
    setForm((previous) => ({ ...previous, ref: "" }));
    if (code) {
      Promise.all([
        getJson<string[]>(`/api/projects/${encodeURIComponent(code)}/catalog/branches`),
        owner?.profiles && code!==owner.code ?
          getJson<{current:string|null}>(`/api/projects/${encodeURIComponent(code)}/cases/branches`).catch(()=>null) : null
      ])
        .then(([data,defaults]) => {
          if (!alive) return;
          setBranches({ code, data });
          setForm((previous) => ({ ...previous, ref: defaults?.current??(data.includes("main") ? "main" : "") }));
        })
        .catch((e: Error) => { if (alive) setBranches({ code, error: e.message }); });
    }
    return () => { alive = false; };
  }, [code,owner]);
  const currentBranches = branches.code === code ? branches.data : undefined;
  const branchesError = branches.code === code ? branches.error : undefined;
  const [suites, setSuites] = useState<string[]>([]);
  const [mode, setMode] = useState<"all" | "exact" | "filter">("all");
  const [filterDraft, setFilterDraft] = useState("");
  const [selected, setSelected] = useState<Record<string, string[]>>({});
  const [search, setSearch] = useState("");
  const linkedBug = code === requestedProject ? (params.get("bug") || "").trim() : "";
  const [byBug, setByBug] = useState(!!linkedBug);
  const [bug, setBug] = useState(linkedBug);
  const [lookup, setLookup] = useState<{key: string; result?: BugSuites; error?: string}>({key:""});
  const bugKey = JSON.stringify([code, form.ref, byBug, bug.trim()]);
  const match = lookup.key === bugKey ? lookup : undefined;
  const availableSuites = byBug ? match?.result?.suites : data?.suites;
  const bugReady = !!form.ref && !!currentBranches?.includes(form.ref) && !!bug.trim();
  function resetSelection() {
    setSuites([]); setSelected({}); setSearch(""); setFilterDraft(""); setMode("all");
    setForm(prev => ({...prev, destructive:false, tags:"", groups:""}));
    setError(null);
  }
  useEffect(() => {
    setByBug(!!linkedBug); setBug(linkedBug); resetSelection();
  }, [code, linkedBug]);
  useEffect(() => {
    if (!byBug || !bugReady) return;
    let live = true;
    const timer = window.setTimeout(() => {
      const search = new URLSearchParams({bug:bug.trim(),ref:form.ref});
      getJson<BugSuites>(`/api/projects/${encodeURIComponent(code)}/catalog/bug-suites?${search}`)
        .then(result => {
          if (!live) return;
          const allowed = result.suites.filter(s => !s.hidden_from_picker);
          setLookup({ key:bugKey, result:{...result,suites:allowed} });
          // Только однозначный безопасный вариант. Запуск всегда отдельным действием.
          setSuites(allowed.length === 1 && !allowed[0].destructive ? [allowed[0].path] : []);
        })
        .catch((e: Error) => { if (live) setLookup({key:bugKey,error:e.message}); });
    }, 300);
    return () => { live=false; window.clearTimeout(timer); };
  }, [bugKey, bugReady, canDestroy]);
  useEffect(() => {
    if (!data || byBug) return;
    const available = new Set(data.suites.filter((suite) => !suite.hidden_from_picker).map((suite) => suite.path));
    setSuites((previous) => previous.every((path) => available.has(path)) ? previous : previous.filter((path) => available.has(path)));
    setSelected((previous) => Object.keys(previous).every((path) => available.has(path)) ? previous
      : Object.fromEntries(Object.entries(previous).filter(([path]) => available.has(path))));
  }, [data, canDestroy, byBug]);
  useEffect(() => {
    setSuites([]);
    setSelected({});
    setSearch("");
    setForm((previous) => ({ ...previous, destructive: false }));
  }, [code]);
  const [testCatalog, setTestCatalog] = useState<{ key: string; data?: Record<string, TestCatalog>; error?: string }>({ key: "" });
  const catalogKey = JSON.stringify([code, form.ref, suites]);
  useEffect(() => {
    let alive = true;
    setTestCatalog({ key: catalogKey });
    if (mode === "exact" && code && suites.length && form.ref.trim()) {
      Promise.all(suites.map(async (suite) => [suite, await getJson<TestCatalog>(`/api/projects/${encodeURIComponent(code)}/catalog/test-ids?suite=${encodeURIComponent(suite)}&ref=${encodeURIComponent(form.ref)}`)] as const))
        .then((entries) => { if (alive) setTestCatalog({ key: catalogKey, data: Object.fromEntries(entries) }); })
        .catch((e: Error) => { if (alive) setTestCatalog({ key: catalogKey, error: e.message }); });
    }
    return () => { alive = false; };
  }, [catalogKey, mode]);
  const currentCatalog = testCatalog.key === catalogKey ? testCatalog.data : undefined;
  const catalogError = testCatalog.key === catalogKey ? testCatalog.error : undefined;
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [pendingLaunch, setPendingLaunch] = useState<{ key: string; plan: ReturnType<typeof launchPlan> } | null>(null);
  const inFlight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (!canDestroy) setForm(previous => previous.destructive ? { ...previous, destructive: false } : previous);
  }, [canDestroy]);
  const navigate = useNavigate();
  const invalidSelection = !validTarget || !suites.length || suites.length > 20 || suites.some((path) => !availableSuites?.some((suite) => suite.path === path && !suite.hidden_from_picker)) || !currentBranches?.includes(form.ref) ||
    (form.destructive && !canDestroy) ||
    (mode === "exact" && (!currentCatalog || !!catalogError || suites.some((name) => !selected[name]?.length || selected[name].length > 500)));
  const words = (value: string) => value.split(/[\s,]+/).filter(Boolean);
  const launchRequest: LaunchRequest = {
    project: owner?.code ?? code, ...(owner?.profiles ? { profile: code } : {}),
    env: selectedBinding?.id ?? selectedEnv!, ...(selectedStand ? { stand_id: selectedStand.id } : {}),
    ref: form.ref, tags: words(form.tags), groups: words(form.groups), destructive: form.destructive && canDestroy,
    suites: suites.map(suite => ({ suite, ...(byBug && match?.result?.commit ? { tests_commit: match.result.commit } : {}),
      ...(mode === "exact" ? { test_ids: selected[suite], tests_commit: currentCatalog?.[suite]?.commit }
        : mode === "filter" ? { tests: filterDraft.split(/\r?\n/).map(value => value.trim()).filter(Boolean) } : {}) })),
  };
  const launchKey = JSON.stringify([launchRequest, code, query, byBug, bugKey, mode, canDestroy, catalogKey]);
  const launchVersion = useRef({ key: launchKey, revision: 0 });
  if (launchVersion.current.key !== launchKey) launchVersion.current = { key: launchKey, revision: launchVersion.current.revision + 1 };
  const launchToken = `${launchVersion.current.revision}:${launchKey}`;
  const launchState = useRef({ key: launchToken, valid: !invalidSelection, canDestroy });
  launchState.current = { key: launchToken, valid: !invalidSelection, canDestroy };
  const currentLaunch = (key: string) => mounted.current && launchState.current.valid && launchState.current.key === key;
  useEffect(() => { setPendingLaunch(null); }, [launchToken]);
  const blocked = invalidSelection || submitting || !!pendingLaunch;
  const toggleSuite = (name: string, checked: boolean) => {
    setSuites((previous) => checked ? [...previous, name] : previous.filter((s) => s !== name));
    if (!checked) setSelected((previous) => { const next = { ...previous }; delete next[name]; return next; });
  };
  const enqueue = async (request: LaunchRequest, key: string) => {
    if (!currentLaunch(key) || (request.destructive && !launchState.current.canDestroy)) return;
    if (!request.suites.length) throw new Error("В выбранных наборах нет безопасных тестов. Задачи не созданы.");
    const { suites: entries, ...common } = request;
    if (entries.length === 1) {
      const job = await sendJson<Job>("/api/jobs", "POST", { ...common, ...entries[0] });
      if (mounted.current) navigate(`/jobs/${job.id}`);
    } else {
      const batch = await sendJson<JobBatch>("/api/job-batches", "POST", request);
      if (mounted.current) navigate(`/batches/${batch.id}`);
    }
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (blocked || inFlight.current) return;
    const key = launchToken;
    inFlight.current = true;
    setError(null); setSubmitting(true);
    try {
      const preview = await sendJson<LaunchPreview>("/api/job-batches/preview", "POST", launchRequest);
      if (!currentLaunch(key)) return;
      const plan = launchPlan(launchRequest, preview);
      if (plan.hasDestructive && !launchRequest.destructive) setPendingLaunch({ key, plan });
      else await enqueue(launchRequest.destructive ? plan.withDestructive : plan.safe, key);
    } catch (e) {
      if (currentLaunch(key)) setError((e as Error).message);
    } finally {
      inFlight.current = false;
      if (mounted.current) setSubmitting(false);
    }
  };
  const confirmLaunch = async (destructive: boolean) => {
    if (!pendingLaunch || !currentLaunch(pendingLaunch.key) || inFlight.current || (destructive && !launchState.current.canDestroy)) return;
    inFlight.current = true;
    setSubmitting(true); setError(null);
    try {
      await enqueue(destructive ? pendingLaunch.plan.withDestructive : pendingLaunch.plan.safe, pendingLaunch.key);
      if (mounted.current) setPendingLaunch(null);
    } catch (e) {
      if (currentLaunch(pendingLaunch.key)) setError((e as Error).message);
    } finally {
      inFlight.current = false;
      if (mounted.current) setSubmitting(false);
    }
  };
  return <>
    <header className="page-head"><h1>Запуск прогона</h1><Link to={`/tests?project=${encodeURIComponent(code)}`}>Каталог тестов</Link></header>
    {!!projects.data?.length && <div className="filter-bar" role="group" aria-label="Проект и исполнитель">
      <label>Проект <select value={owner?.code??code} onChange={e=>chooseCode(e.target.value)}>
        {!owner&&<option value={code}>Проект из ссылки недоступен</option>}
        {projects.data.map(p=><option key={p.code} value={p.code}>{p.title}</option>)}
      </select></label>
      {owner?.profiles&&<label>Исполнитель тестов <select value={code} onChange={e=>chooseCode(e.target.value)}>
        {owner.profiles.map(p=><option key={p.code} value={p.code}
          disabled={!!(fromProject && requestedLegacy && !p.stands.some(s=>s.name===requestedLegacy))}>
          {p.title} · {p.runner}
        </option>)}
      </select></label>}
    </div>}
    <Loaded state={catalog}>{({ data }) => !data ? <p className="message">Проектов нет</p> : <form className="card form run-form" onSubmit={submit}>
      <fieldset className="test-picker"><legend>Наборы (выбрано {suites.length} из 20)</legend>
        <p className="sub">Каждый набор запускается отдельной задачей с собственным отчётом. Общий тест в двух наборах выполнится дважды.</p>
        <div className="selection-actions" role="group" aria-label="Способ выбора набора">
          <label className="check"><input type="radio" name="source" checked={!byBug} onChange={()=>{resetSelection();setByBug(false);}} /> Из каталога</label>
          <label className="check"><input type="radio" name="source" checked={byBug} onChange={()=>{resetSelection();setByBug(true);setLookup({key:""});}} /> По ID бага</label>
        </div>
        {byBug ? <>
          <label>ID или номер бага<input type="search" placeholder="BUG-BFF-0225 или 225" value={bug}
            onKeyDown={e=>{if (e.key==="Enter") e.preventDefault();}}
            onChange={e=>{resetSelection();setLookup({key:""});setBug(e.target.value);}} /></label>
          <div role="status" className={match?.error ? "message error" : "sub"}>
            {!bug.trim() ? "Введите полный ID или номер. Поиск выполняется в выбранной ветке тестов."
              : !bugReady ? "Выберите ветку тестов." : match?.error || (!match?.result ? "Ищем наборы…" :
              !availableSuites?.length ? "В этой ветке нет доступных наборов для указанного бага." :
              <><Link to={`/bugs/${encodeURIComponent(match.result.bug!)}`}>{match.result.bug}</Link> · Ветка {form.ref} · Наборов {availableSuites.length}</>)}
          </div>
          {availableSuites?.map(s=><label key={s.path} className="check test-option">
            <input type="checkbox" checked={suites.includes(s.path)} disabled={!suites.includes(s.path) && suites.length>=20}
              onChange={e=>toggleSuite(s.path,e.target.checked)} />
            <span><strong>{s.title || s.path}{s.destructive ? " · разрушающий" : ""}</strong>
              <span className="sub suite-description">{s.description}</span><span className="sub suite-description">{s.path}</span>
            </span>
          </label>)}
        </> : <SuiteTree key={code} groups={data.suite_groups} suites={data.suites.filter(s => !s.hidden_from_picker)} selected={suites} toggleSuite={toggleSuite} />}
        {suites.length > 0 && <p className="sub">Выбрано: {suites.map((path) => availableSuites?.find((suite) => suite.path === path)?.title || path).join("; ")}</p>}
      </fieldset>
      <label>Окружение или стенд<select required value={validTarget ? targetValue : ""} onChange={(e) => setTarget({ key: targetKey, value: e.target.value })}>
        <option value="">Выберите окружение или сервис стенда</option>
        {legacyEnvironments.length > 0 && <optgroup label="Окружения">{legacyEnvironments.map((env) => <option key={env} value={legacyValue(env)}>{env}</option>)}</optgroup>}
        {runStands.map((stand) => <optgroup key={stand.id} label={`${stand.name}${stand.status === "limited" ? " · работает с ограничениями" : ""}`}>
          {stand.bindings.map((binding) => <option key={binding.id} value={managedValue(stand.id, binding.id)}>{stand.name} · {binding.title || binding.id}{stand.status === "limited" ? " · работает с ограничениями" : ""}</option>)}
        </optgroup>)}
      </select></label>
      {target.key === targetKey && target.message && <p className="message">{target.message}</p>}
      {targetValue && !validTarget && <p className="message">Выбранное окружение или сервис больше недоступны. Сделайте выбор вручную.</p>}
      <label>Ветка тестов<select required value={form.ref} disabled={!currentBranches?.length} onChange={(e) => { setForm({ ...form, ref: e.target.value }); setSelected({}); setSearch(""); if (byBug) {resetSelection();setLookup({key:""});} }}><option value="">{branchesError ? "Ветки недоступны" : !currentBranches ? "Загрузка веток…" : !currentBranches.length ? "Ветки не найдены" : "Выберите ветку"}</option>{currentBranches?.map((branch) => <option key={branch} value={branch}>{branch}</option>)}</select></label>
      {branchesError && <p className="message error">Не удалось загрузить ветки: {branchesError}</p>}
      <label>Метки, через пробел (необязательно)<input value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} /></label>
      <label>Группы безопасности sg-..., через пробел (необязательно)<input value={form.groups} onChange={(e) => setForm({ ...form, groups: e.target.value })} /></label>
      <fieldset className="test-picker"><legend>Какие тесты запустить</legend>
        <label className="check"><input type="radio" name="test-mode" checked={mode === "all"} onChange={() => setMode("all")} /> Весь набор</label>
        <label className="check"><input type="radio" name="test-mode" checked={mode === "exact"} onChange={() => setMode("exact")} /> Выбрать существующие тесты</label>
        <label className="check"><input type="radio" name="test-mode" checked={mode === "filter"} onChange={() => setMode("filter")} /> Фильтр по названию</label>
        {mode === "filter" && <label>Названия или их части, по одному на строку<textarea rows={3} value={filterDraft} onChange={(e) => setFilterDraft(e.target.value)} /><span className="sub">Совпадение по подстроке без учёта регистра. Пустой фильтр запускает весь набор.</span></label>}
        {mode === "exact" && suites.length > 0 && (!form.ref.trim() ? <p className="sub">Укажите ветку.</p> : catalogError ? <p className="message error">Не удалось загрузить тесты: {catalogError}</p> : !currentCatalog ? <p className="sub">Загрузка списков тестов…</p> : <>
          <p className="sub">Выберите хотя бы один тест в каждом наборе, не более 500 на набор.</p><label>Поиск по списку<input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Название или путь теста" /></label>
          {suites.map((name) => { const c = currentCatalog[name]; const ids = selected[name] ?? []; const visible = c.items.filter((item) => `${item.label} ${item.id}`.toLowerCase().includes(search.toLowerCase()));
            return <details className="test-selection" key={name} open><summary>{data.suites.find((suite) => suite.path === name)?.title || name}</summary><p className="sub">{name}</p><p className="sub">Ветка: {c.ref}{c.commit ? ` · ${c.commit.slice(0, 12)}` : ""}. {c.gate && "Gate запустится дополнительно. "}{c.runner === "pytest" && "Выбор теста pytest включает все варианты его параметров."}</p>
              {c.destructive && <p className="message">Набор содержит разрушающие тесты. Перед запуском портал проверит выбранные тесты. {canDestroy ? "Можно разрешить разрушающие тесты ниже или выбрать безопасный запуск." : "Разрешен только безопасный запуск."}</p>}
              <div className="selection-actions"><span>Выбрано: {ids.length} из {c.items.length} (не более 500){!ids.length && " · выберите хотя бы один тест"}</span><button type="button" className="secondary" disabled={!visible.length} onClick={() => setSelected((previous) => ({ ...previous, [name]: [...new Set([...(previous[name] ?? []), ...visible.map((item) => item.id)])].slice(0, 500) }))}>Выбрать видимые</button><button type="button" className="secondary" disabled={!ids.length} onClick={() => setSelected((previous) => ({ ...previous, [name]: [] }))}>Очистить</button></div><TestTree items={c.items} visible={visible} runner={c.runner} selected={ids} setSelected={(value) => setSelected((previous) => ({ ...previous, [name]: value }))} searching={search.length > 0} />
            </details>; })}
        </>)}
      </fieldset>
      {canDestroy && <label className="check"><input type="checkbox" checked={form.destructive} onChange={(e) => setForm({ ...form, destructive: e.target.checked })} /> Разрешить разрушающие тесты. Возможна блокировка учетных записей на стенде</label>}
      {error && <p className="message error" role="alert">{error}</p>}<button className="primary" disabled={blocked}>{submitting ? "Проверяем и отправляем…" : "Запустить"}</button>
    </form>}</Loaded>
    {pendingLaunch?.key === launchToken && !invalidSelection && <DestructiveLaunchDialog plan={pendingLaunch.plan}
      canDestroy={canDestroy} busy={submitting} error={error} onChoose={confirmLaunch}
      onClose={() => { if (!inFlight.current) { setPendingLaunch(null); setError(null); } }} />}
  </>;
}

function useJobsReturn() {
  const from = useLocation().state?.fromJobs;
  return typeof from === "string" && /^\/jobs(?:\?|$)/.test(from) ? from : "/jobs";
}

export function BatchPage() {
  const fromJobs = useJobsReturn();
  const { id = "" } = useParams();
  const state = usePolling<JobBatch>(`/api/job-batches/${encodeURIComponent(id)}`, (batch) => !active(batch.status));
  return <Loaded state={state}>{(batch) => <>
    <Link to={fromJobs}>← К задачам</Link>
    <header className="page-head"><div><h1>Пакет прогонов</h1><div className="sub">{batch.id} · {batch.project} · {batch.created_by} · {formatDate(batch.created)}</div></div></header>
    <p className="message">Задачи завершены: {batch.finished} из {batch.total}. В очереди: {batch.counts.queued}, выполняются: {batch.counts.running}, завершены: {batch.counts.done}, сбой: {batch.counts.failed}, отменены: {batch.counts.cancelled}.</p>
    <progress value={batch.finished} max={batch.total} aria-label="Завершено задач" />
    <div className="table-wrap"><table><thead><tr><th>Задача</th><th>Состояние</th><th>Прогон</th></tr></thead><tbody>{batch.jobs.map((job) => <tr key={job.id}><td><Link to={`/jobs/${job.id}`} state={{ fromJobs }}>{job.title}</Link></td><td data-label="Состояние"><Status value={job.status} /><JobWaitReason job={job} /></td><td data-label="Отчет">{job.run_id ? <Link to={`/runs/${job.run_id}`}>открыть отчёт</Link> : "-"}</td></tr>)}</tbody></table></div>
  </>}</Loaded>;
}

const JOB_PAGE_SIZE = 50;

function jobParams(project: string, stand: string, onlyRuns: boolean, status = "") {
  const result = new URLSearchParams();
  if (project) result.set("project", project);
  if (stand) result.set("stand", stand);
  if (onlyRuns) result.set("kind", "run");
  if (status) result.set("status", status);
  return result;
}

export function standJobsUrl(project: string, stand: string) {
  return `/jobs?${jobParams(project, stand, false)}`;
}

function standFilterTitle(stand: JobStandFilter) {
  if (!stand.historical) return stand.title;
  const suffix = stand.title === stand.id ? "" : ` ${stand.id.slice(-8)}`;
  return `${stand.title} · архив${suffix}`;
}

export function JobsPage({ canRun }: { canRun: boolean }) {
  const [params, setParams] = useSearchParams();
  const filters = useLoad(() => getJson<JobProjectFilter[]>("/api/jobs/filters"), []);
  const project = params.get("project") ?? "";
  const stand = params.get("stand") ?? "";
  const onlyRuns = params.get("kind") === "run";
  const requestedPage = Number(params.get("page") ?? 1);
  const page = Number.isSafeInteger(requestedPage) && requestedPage >= 1
    && requestedPage < Number.MAX_SAFE_INTEGER / JOB_PAGE_SIZE ? requestedPage : 1;
  const projects = filters.data ?? [];
  const standOptions = projects.filter((item) => !project || item.code === project).flatMap((item) =>
    item.stands.map((entry) => ({
      stand: entry.id, project: item.code, value: JSON.stringify([item.code, entry.id]),
      title: project ? standFilterTitle(entry) : `${item.title} · ${standFilterTitle(entry)}`,
    })),
  );
  const matches = standOptions.filter((option) => option.stand === stand);
  const selectedStand = matches.length === 1 ? matches[0].value : stand;
  const status = params.get("status") ?? "";
  const query = jobParams(project, stand, onlyRuns, status);
  const start = new URLSearchParams();
  if (project) start.set("project", project);
  const target = projects.find(p => p.code === project)?.stands.find(s => s.id === stand);
  if (target && !target.historical) start.set("jobStand", target.id);
  const filtered = query.toString() !== "";
  const offset = (page - 1) * JOB_PAGE_SIZE;
  const request = new URLSearchParams(query);
  request.set("limit", String(JOB_PAGE_SIZE));
  if (offset) request.set("offset", String(offset));
  const url = `/api/jobs?${request}`;
  return (
    <>
      <header className="page-head">
        <h1>Задачи</h1>
        {canRun && <Link className="button" to={start.size ? `/start?${start}` : "/start"}>Запустить прогон</Link>}
      </header>
      <div className="filter-bar job-filters" role="group" aria-label="Фильтры задач">
        <label>Проект
          <select value={project} onChange={(e) => setParams(jobParams(e.target.value, "", onlyRuns, status))}>
            <option value="">Все проекты</option>
            {project && !projects.some((item) => item.code === project) && <option value={project}>{project}</option>}
            {projects.map((item) => <option key={item.code} value={item.code}>{item.title}</option>)}
          </select>
        </label>
        <label className="job-stand-filter">Стенд
          <select value={selectedStand} onChange={(e) => {
            const choice = standOptions.find((option) => option.value === e.target.value);
            setParams(jobParams(choice?.project ?? project, choice?.stand ?? "", onlyRuns, status));
          }}>
            <option value="">Все стенды</option>
            {stand && matches.length !== 1 && <option value={stand}>{stand}{matches.length > 1 ? " · все проекты" : ""}</option>}
            {standOptions.map((option) => <option key={option.value} value={option.value}>{option.title}</option>)}
          </select>
        </label>
        <label>Состояние
          <select value={status} onChange={e => setParams(jobParams(project, stand, onlyRuns, e.target.value))}>
            <option value="">Все состояния</option>
            {status && !Object.hasOwn(STATUS, status) && <option value={status}>{status}</option>}
            {Object.entries(STATUS).map(([value, item]) => <option value={value} key={value}>{item.label}</option>)}
          </select>
        </label>
        <label className="check">
          <input type="checkbox" checked={onlyRuns} onChange={(e) => setParams(jobParams(project, stand, e.target.checked, status))} />
          Только прогоны
        </label>
        {filtered && <Link to="/jobs">Сбросить фильтры</Link>}
      </div>
      {filters.error && <p className="sub" role="status">Варианты фильтров недоступны. Список задач можно открыть по сохраненной ссылке.</p>}
      <JobsTable key={url} url={url} query={query} filtered={filtered} page={page} offset={offset} projects={projects} />
    </>
  );
}

function JobsTable({ url, query, filtered, page, offset, projects }: {
  url: string; query: URLSearchParams; filtered: boolean; page: number; offset: number; projects: JobProjectFilter[];
}) {
  const state = usePolling<{ total: number; items: JobListItem[] }>(url, (data) => !data.items.some((job) => active(job.status)));
  const fromJobs = "/jobs" + useLocation().search;
  const projectByCode = new Map(projects.map((item) => [item.code, item]));
  for(const project of projects)for(const profile of project.profiles??[]){
    projectByCode.set(profile.code,{...project,title:project.title+" · "+profile.title});
  }
  function pageUrl(target: number) {
    const next = new URLSearchParams(query);
    if (target > 1) next.set("page", String(target));
    return next.toString() ? `/jobs?${next}` : "/jobs";
  }
  return (
    <Loaded state={state}>
      {(data) => data.total === 0 ? (
        <p className="message">{filtered ? "По выбранным фильтрам задач нет" : "Задач пока нет"}</p>
      ) : data.items.length === 0 ? (
        <p className="message">На этой странице задач нет. <Link to={pageUrl(1)}>К началу списка</Link></p>
      ) : (
        <>
          <div className="job-results">
            <span className="sub" role="status">Показано {offset + 1}–{offset + data.items.length} из {data.total}</span>
            <PageLinks label="Страницы задач" page={page} total={data.total} size={JOB_PAGE_SIZE} pageUrl={pageUrl} />
          </div>
          <div className="table-wrap compact-list">
            <table>
              <thead><tr><th>№</th><th>Задача</th><th>Состояние</th><th>Длительность</th><th>Создана</th><th>Кто</th><th>Отчет</th></tr></thead>
              <tbody>
                {data.items.map((job) => {
                  const project = projectByCode.get(job.project);
                  const stand = project?.stands.find((item) => item.id === job.stand);
                  return <tr key={job.id}>
                    <td><Link to={`/jobs/${job.id}`} state={{ fromJobs }}>{job.id}</Link></td>
                    <td className="wide">
                      {job.title}{job.batch_id && <> · <Link to={`/batches/${job.batch_id}`} state={{ fromJobs }}>пакет</Link></>}
                      <div className="sub">{project?.title ?? job.project}{job.stand && <> · {stand ? standFilterTitle(stand) : job.stand}</>}</div>
                    </td>
                    <td data-label="Состояние"><Status value={job.status} /><JobWaitReason job={job} /></td>
                    <td className="nowrap" data-label="Длительность"><JobDuration job={job} /></td>
                    <td data-label="Создана" className="nowrap">{formatDate(job.created)}</td>
                    <td data-label="Кто">{job.created_by}</td>
                    <td data-label="Отчет">{job.run_id ? <Link to={`/runs/${job.run_id}`}>открыть</Link> : "-"}</td>
                  </tr>;
                })}
              </tbody>
            </table>
          </div>
          <PageLinks label="Страницы задач внизу" page={page} total={data.total} size={JOB_PAGE_SIZE} pageUrl={pageUrl} />
        </>
      )}
    </Loaded>
  );
}

export function JobPage({ me }: { me: Me }) {
  const fromJobs = useJobsReturn();
  const { id = "" } = useParams();
  const state = usePolling<JobDetail>(`/api/jobs/${id}`, (job) => !active(job.status));
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const cancel = () =>
    sendJson(`/api/jobs/${id}/cancel`, "POST").then(() => setAsking(false)).catch((e: Error) => setError(e.message));
  return (
    <Loaded state={state}>
      {(job) => (
        <>
          <header className="page-head">
            <div>
              <Link to={fromJobs}>← К задачам</Link>
              <h1>{job.title}</h1>
              <div className="sub">Задача {job.id}, запустил {job.created_by}{job.agent ? `, агент ${job.agent}` : ""}</div>
            </div>
            <Status value={job.status} />
            {active(job.status) && (permits(me, "job.cancel_any") || (permits(me, "job.cancel_own") && job.created_by === me.name)) && (
              <button className="link" disabled={job.cancel_requested} onClick={() => setAsking(true)}>
                {job.cancel_requested ? "Отменяется…" : "Отменить"}
              </button>
            )}
          </header>
          {error && <p className="message error">{error}</p>}
          {asking && (
            <ConfirmDialog
              title={`Отменить задачу ${job.id}`}
              info={{
                what: [job.status === "queued" ? "Убрать задачу из очереди" : "Остановить выполнение задачи"],
                risks: job.kind === "stand-build"
                  ? [job.status === "queued"
                    ? "Экземпляр стенда и резервации портов сохранятся"
                    : "Текущая стадия прервётся; контейнеры, данные и предыдущие отчёты сохранятся. Состояние стенда может потребовать проверки"]
                  : job.kind === "stand"
                  ? ["Действие со стендом прервётся на середине: стенд может остаться в промежуточном состоянии, понадобится перезапуск или пересборка"]
                  : ["Прогон прервётся, результатов не будет", "Начатые на стенде изменения тестов не откатываются"],
              }}
              confirmLabel="Отменить задачу"
              danger
              onClose={() => setAsking(false)}
              onConfirm={cancel}
            />
          )}
          {job.batch_id && <p className="links">Пакет: <Link to={`/batches/${job.batch_id}`} state={{ fromJobs }}>{job.batch_id}</Link></p>}
          {job.message && <p className="message">{job.message}</p>}
          {job.run_id && <p className="links">Прогон: <Link to={`/runs/${job.run_id}`}>{job.run_id}</Link></p>}
          <JobWaitReason job={job} fallback />
          <pre className="log">{job.log || "Лог пока пуст"}</pre>
        </>
      )}
    </Loaded>
  );
}
