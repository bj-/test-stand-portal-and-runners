import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { getJson, sendJson } from "./api";
import { ConfirmDialog } from "./confirm";
import { activeRun, cronFor, dependencyOptions, RUN_LABELS, runTone, taskPayload, upcomingTasks, validateTask, type SchedulerData, type SchedulerRun, type SchedulerTask, type TaskInput, type SchedulerAgent } from "./scheduler-model";
import "./scheduler.css";

const endpoint = "/api/scheduler";
const taskUrl = (id: string) => `${endpoint}/tasks/${encodeURIComponent(id)}`;
const date = (value: string | null) => value ? new Date(value).toLocaleString("ru-RU") : "Нет данных";
function RunStatus({ run }: { run: SchedulerRun }) { return <span className={`tag ${runTone(run.status)}`}>{RUN_LABELS[run.status]}</span>; }

export function SchedulerTaskForm({ task, data, busy, onSave, onClose }: {
  task: SchedulerTask | null; data: SchedulerData; busy: boolean; onSave: (body: TaskInput) => Promise<void>; onClose: () => void;
}) {
  const [draft, setDraft] = useState<TaskInput>(() => task ? taskPayload(task) : {
    name: "", agent_id: data.agents[0]?.id ?? "", action: data.agents[0]?.actions[0] ?? "", cron: "0 9 * * *", timezone: "Europe/Moscow", enabled: true, timeout_seconds: 3600, retries: 0, depends_on: null,
  });
  const [mode, setMode] = useState(task ? "cron" : "daily");
  const [time, setTime] = useState("09:00");
  const [weekday, setWeekday] = useState("1");
  const [interval, setInterval] = useState("15");
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof TaskInput>(key: K, value: TaskInput[K]) => setDraft((current) => ({ ...current, [key]: value }));
  const cron = mode === "cron" ? draft.cron : cronFor(mode, time, weekday, interval);
  const agent = data.agents.find((item) => item.id === draft.agent_id);
  const current = task && data.tasks.find((item) => item.id === task.id);
  const changed = !!task && (!current || current.revision !== task.revision);
  const active = !!current && !!activeRun(current, data.runs);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const body = taskPayload({ ...draft, cron });
    const invalid = validateTask(body);
    if (invalid) { setError(invalid); return; }
    setError(null);
    try { await onSave(body); } catch (err) { setError((err as Error).message); }
  };
  return <section className="scheduler-panel scheduler-editor" aria-labelledby="scheduler-form-title">
    <div className="page-head"><h2 id="scheduler-form-title">{task ? `Изменить: ${task.name}` : "Новая задача"}</h2><button type="button" className="link" disabled={busy} onClick={onClose}>Закрыть</button></div>
    {changed && <p className="message error" role="alert">Задача изменена или удалена в другой сессии. Введенные данные сохранены в форме. Закройте форму и откройте актуальную задачу перед сохранением.</p>}
    {active && <p role="status">Задача выполняется или стоит в очереди. Дождитесь завершения, чтобы сохранить изменения.</p>}
    <form className="scheduler-form" onSubmit={submit}>
      <fieldset disabled={busy}>
        <div className="scheduler-fields">
          <label className="scheduler-full">Название<input autoFocus required maxLength={120} value={draft.name} onChange={(e) => set("name", e.target.value)} /></label>
          <label>Исполнитель<select aria-label="Исполнитель" required disabled={!!task} value={draft.agent_id} onChange={(e) => {
            const selected = data.agents.find((item) => item.id === e.target.value);
            setDraft((value) => ({ ...value, agent_id: e.target.value, action: selected?.actions[0] ?? "", depends_on: null }));
          }}><option value="" disabled>Выберите исполнителя</option>{data.agents.map((item) => <option key={item.id} value={item.id}>{item.name}{item.online ? "" : " (нет связи)"}</option>)}</select></label>
          <label>Действие<select aria-label="Действие" required value={draft.action} onChange={(e) => set("action", e.target.value)}><option value="" disabled>Выберите действие</option>{draft.action && !agent?.actions.includes(draft.action) && <option value={draft.action}>{draft.action} (недоступно)</option>}{agent?.actions.map((action) => <option key={action}>{action}</option>)}</select></label>
          {!agent?.actions.length && <p className="sub scheduler-full">Исполнитель сообщит доступные действия после подключения. Сначала подключите его и дождитесь синхронизации.</p>}
          {agent && !agent.online && <p className="scheduler-offline scheduler-full" role="status">Исполнитель не на связи. Изменения и запрос остановки будут переданы после подключения. До этого исполнитель продолжает работать по последнему сохраненному расписанию.</p>}
          <label>Расписание<select aria-label="Расписание" value={mode} onChange={(e) => {
            if (e.target.value === "cron") set("cron", cron);
            setMode(e.target.value);
          }}><option value="daily">Ежедневно</option><option value="weekdays">По будням</option><option value="weekly">Еженедельно</option><option value="hourly">Каждый час</option><option value="interval">Каждые N минут</option><option value="cron">Cron (вручную)</option></select></label>
          <label>Часовой пояс<input required list="scheduler-timezones" value={draft.timezone} onChange={(e) => set("timezone", e.target.value)} /><datalist id="scheduler-timezones"><option value="Europe/Moscow" /><option value="UTC" /><option value="Asia/Yekaterinburg" /><option value="Asia/Novosibirsk" /></datalist></label>
          {mode === "cron" ? <label className="scheduler-full">Cron<input required value={draft.cron} spellCheck={false} placeholder="0 9 * * 1-5" onChange={(e) => set("cron", e.target.value)} /><span className="sub">Минута · час · день месяца · месяц · день недели (0/7 = воскресенье). Например: 0 9 * * 1-5.</span></label> : <>
            {mode !== "interval" && <label>{mode === "hourly" ? "На какой минуте часа" : "Время"}{mode === "hourly" ? <input type="number" required min={0} max={59} value={Number(time.split(":")[1])} onChange={(e) => setTime(`09:${e.target.value.padStart(2, "0")}`)} /> : <input type="time" required value={time} onChange={(e) => setTime(e.target.value)} />}</label>}
            {mode === "weekly" && <label>День недели<select aria-label="День недели" value={weekday} onChange={(e) => setWeekday(e.target.value)}>{["Воскресенье", "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота"].map((name, i) => <option key={i} value={i}>{name}</option>)}</select></label>}
            {mode === "interval" && <label>Интервал<select aria-label="Интервал" value={interval} onChange={(e) => setInterval(e.target.value)}>{[1, 5, 10, 15, 20, 30].map((n) => <option key={n} value={n}>{n} мин.</option>)}</select></label>}
            <p className="sub scheduler-full">Cron: <code>{cron}</code>. Время указано в часовом поясе задачи.</p>
          </>}
          <label>Таймаут, секунд<input required type="number" min={1} max={86400} value={draft.timeout_seconds} onChange={(e) => set("timeout_seconds", Number(e.target.value))} /></label>
          <label>Повторы после ошибки<input required type="number" min={0} max={5} value={draft.retries} onChange={(e) => set("retries", Number(e.target.value))} /></label>
          <label className="scheduler-full">Зависит от успешного результата<select aria-label="Зависит от успешного результата" value={draft.depends_on ?? ""} onChange={(e) => set("depends_on", e.target.value || null)}><option value="">Без зависимости</option>{dependencyOptions(data.tasks, draft.agent_id, task?.id).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select><span className="sub">Доступны задачи этого же исполнителя без циклических зависимостей.</span></label>
          <label className="check scheduler-full"><input type="checkbox" checked={draft.enabled} onChange={(e) => set("enabled", e.target.checked)} />Запускать автоматически по расписанию</label>
        </div>
      </fieldset>
      {error && <p className="message error" role="alert">{error}</p>}
      <div className="scheduler-actions"><button className="primary" disabled={busy || changed || active || !agent?.actions.includes(draft.action)}>{busy ? "Сохраняю…" : "Сохранить задачу"}</button><button type="button" className="secondary" disabled={busy} onClick={onClose}>Отмена</button></div>
    </form>
  </section>;
}

export function SchedulerCalendar({ tasks, agents }: Pick<SchedulerData, "tasks" | "agents">) {
  const upcoming = upcomingTasks(tasks);
  const groups: Record<string, SchedulerTask[]> = {};
  for (const task of upcoming) {
    const day = new Date(task.next_run_at!).toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    (groups[day] ??= []).push(task);
  }
  return <section aria-label="Календарь ближайших запусков"><p className="sub">Ближайший автоматический запуск каждой включенной задачи. Календарь отображается в часовом поясе браузера: {Intl.DateTimeFormat().resolvedOptions().timeZone}.</p>
    {!upcoming.length && <p className="message">Нет запланированных запусков. Создайте задачу и включите расписание.</p>}
    <div className="scheduler-calendar">{Object.entries(groups).map(([day, items]) => <section className="scheduler-panel" key={day}><h3>{day}</h3>{items.map((task) => <div className="scheduler-calendar-event" key={task.id}><time dateTime={task.next_run_at!}>{new Date(task.next_run_at!).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })}</time><div><strong>{task.name}</strong><div className="sub">{agents.find((agent) => agent.id === task.agent_id)?.name ?? "Исполнитель удален"} · {task.action}</div><div className="sub"><code>{task.cron}</code> · {task.timezone}</div></div></div>)}</section>)}</div>
  </section>;
}

export function SchedulerHistory({ runs, tasks }: Pick<SchedulerData, "runs" | "tasks">) {
  const [taskId, setTaskId] = useState("");
  const [onlyErrors, setOnlyErrors] = useState(false);
  const names = new Map([...runs.map((run) => [run.task_id, run.task_name] as const), ...tasks.map((task) => [task.id, task.name] as const)]);
  const rows = runs.filter((run) => (!taskId || run.task_id === taskId) && (!onlyErrors || ["failed", "timed_out"].includes(run.status)));
  return <section aria-label="История запусков"><div className="job-filters"><label className="job-filter-select">Задача<select value={taskId} onChange={(e) => setTaskId(e.target.value)}><option value="">Все задачи</option>{[...names].map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></label><label className="check"><input type="checkbox" checked={onlyErrors} onChange={(e) => setOnlyErrors(e.target.checked)} />Только ошибки</label><span className="sub">Последняя история: {rows.length} запусков</span></div>
    {!rows.length ? <p className="message">Запусков по выбранным условиям пока нет.</p> : <div className="table-wrap scheduler-history"><table><thead><tr><th>Задача / результат</th><th>Начало / окончание</th><th>Запуск</th><th>Диагностика</th></tr></thead><tbody>{rows.map((run) => <tr key={run.id}><td data-label="Задача / результат"><strong>{run.task_name}</strong><div><RunStatus run={run} /></div></td><td data-label="Начало / окончание">{date(run.started_at)}<div className="sub">{run.finished_at ? date(run.finished_at) : "Еще не завершен"}</div></td><td data-label="Запуск">{run.trigger === "manual" ? "Вручную" : "По расписанию"}<div className="sub">Попытка {run.attempt}</div><div className="sub">Код: {run.exit_code ?? "—"}</div></td><td data-label="Диагностика" className="scheduler-log">{run.message || "Нет сообщения"}<details><summary>Идентификатор запуска</summary><code>{run.id}</code></details></td></tr>)}</tbody></table></div>}
  </section>;
}

export function SchedulerPage() {
  const [data, setData] = useState<SchedulerData | null>(null);
  const [tab, setTab] = useState("tasks");
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [updated, setUpdated] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editor, setEditor] = useState<{ task: SchedulerTask | null; key: number } | null>(null);
  const [deletion, setDeletion] = useState<{ kind: "task" | "agent"; item: SchedulerTask | SchedulerAgent } | null>(null);
  const [agentName, setAgentName] = useState("");
  const [credential, setCredential] = useState<{ id: string; token: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const mounted = useRef(false);
  const loading = useRef(false);
  const mutating = useRef(false);
  const generation = useRef(0);
  const refresh = useCallback(async () => {
    if (loading.current || mutating.current) return;
    loading.current = true;
    const version = generation.current;
    try {
      const value = await getJson<SchedulerData>(endpoint);
      if (mounted.current && version === generation.current) { setData(value); setUpdated(new Date().toISOString()); setLoadError(null); }
    } catch (err) { if (mounted.current && version === generation.current) setLoadError((err as Error).message); }
    finally { loading.current = false; }
  }, []);
  useEffect(() => {
    mounted.current = true;
    void refresh();
    const timer = window.setInterval(() => { if (!document.hidden) void refresh(); }, 10000);
    const visible = () => { if (!document.hidden) void refresh(); };
    document.addEventListener("visibilitychange", visible);
    return () => { mounted.current = false; window.clearInterval(timer); document.removeEventListener("visibilitychange", visible); };
  }, [refresh]);
  const mutate = async <T,>(operation: () => Promise<T>) => {
    if (mutating.current) throw new Error("Дождитесь завершения текущей операции.");
    mutating.current = true; generation.current++; setBusy(true); setError(null);
    try { return await operation(); }
    finally { mutating.current = false; if (mounted.current) { setBusy(false); void refresh(); } }
  };
  const action = (task: SchedulerTask, suffix: string, body: unknown = {}) => {
    void mutate(() => sendJson(taskUrl(task.id) + suffix, suffix ? "POST" : "PUT", body)).catch((err: Error) => setError(err.message));
  };
  const createAgent = async (event: FormEvent) => {
    event.preventDefault();
    try {
      const result = await mutate(() => sendJson<{ id: string; token: string }>(`${endpoint}/agents`, "POST", { name: agentName.trim() }));
      setCredential(result); setCopied(false); setAgentName("");
    } catch (err) { setError((err as Error).message); }
  };
  const failed = data?.tasks.filter(task => task.last_run && ["failed", "timed_out"].includes(task.last_run.status)) ?? [];
  return <div className="scheduler">
    <div className="page-head"><h1>Планировщик</h1><button className="secondary" disabled={busy} onClick={() => void refresh()}>Обновить</button>{tab === "tasks" && <button className="primary" disabled={busy || !data?.agents.length || !!editor} onClick={() => setEditor({ task: null, key: Date.now() })}>Новая задача</button>}</div>
    <p className="sub">Автоматические операции на подключенных исполнителях. Пауза отключает расписание, ручной запуск остается доступен.</p>
    {error && <p className="message error" role="alert">{error} <button className="link" onClick={() => setError(null)}>Закрыть</button></p>}
    {loadError && <p className="message error" role="alert">{data ? "Не удалось обновить данные. Показаны последние полученные сведения. " : "Не удалось загрузить планировщик. "}{loadError} <button className="link" onClick={() => void refresh()}>Повторить</button></p>}
    {!data && !loadError && <p className="message" role="status">Загрузка планировщика…</p>}
    {data && <>
      {failed.length > 0 && <div className="message error" role="alert">
        Ошибки последнего запуска у задач ({failed.length}) · {failed.slice(0, 3).map(task => task.name).join(", ")}{failed.length > 3 && "…"}{" "}
        {tab !== "history" && <button className="link" onClick={() => setTab("history")}>К истории</button>}
      </div>}
      <div className="segments" aria-label="Представление планировщика">{[["tasks", `Задачи (${data.tasks.length})`], ["agents", `Исполнители (${data.agents.length})`], ["calendar", "Календарь"], ["history", "История и ошибки"]].map(([id, title]) => <button key={id} aria-pressed={tab === id} onClick={() => setTab(id)}>{title}</button>)}</div>
      <p className="sub">Автообновление каждые 10 секунд · Обновлено: {date(updated)}</p>
      {editor && <div hidden={tab !== "tasks"}><SchedulerTaskForm key={editor.key} task={editor.task} data={data} busy={busy} onClose={() => setEditor(null)} onSave={async (body) => {
        await mutate(() => sendJson(editor.task ? taskUrl(editor.task.id) : `${endpoint}/tasks`, editor.task ? "PUT" : "POST", editor.task ? { ...body, revision: editor.task.revision } : body));
        setEditor(null);
      }} /></div>}
      {tab === "tasks" && <section aria-label="Задачи планировщика">
        {!data.tasks.length ? <div className="scheduler-panel"><h2>Пока нет задач</h2><p>{data.agents.length ? "Создайте задачу: выберите действие исполнителя и задайте расписание." : "Сначала добавьте исполнителя на вкладке «Исполнители» и подключите его к порталу."}</p>{!data.agents.length && <button className="secondary" onClick={() => setTab("agents")}>Добавить исполнителя</button>}</div> : <div className="scheduler-task-list">{data.tasks.map((task) => {
          const active = activeRun(task, data.runs);
          const agent = data.agents.find((item) => item.id === task.agent_id);
          return <article className="scheduler-panel" key={task.id}><div className="page-head"><h2>{task.name}</h2><span className={`tag ${task.enabled ? "good" : "muted"}`}>{task.enabled ? "Расписание включено" : "На паузе"}</span>{active && <RunStatus run={active} />}</div><p className="sub">{agent?.name ?? "Исполнитель удален"} · {agent?.online ? "На связи" : "Нет связи"} · <code>{task.action}</code></p><dl className="scheduler-facts"><div><dt>Расписание</dt><dd><code>{task.cron}</code> · {task.timezone}</dd></div><div><dt>Ближайший запуск</dt><dd>{task.enabled ? task.next_run_at ? date(task.next_run_at) : "Ожидание синхронизации" : "На паузе"}</dd></div><div><dt>Последний результат</dt><dd>{task.last_run ? <RunStatus run={task.last_run} /> : "Запусков нет"}</dd></div><div><dt>Ограничения</dt><dd>{task.timeout_seconds} сек. · Повторов: {task.retries}</dd></div></dl>{task.depends_on && <p className="sub">После успеха: {data.tasks.find((item) => item.id === task.depends_on)?.name ?? "Задача недоступна"}</p>}{task.last_run?.message && <p className="scheduler-log sub">{task.last_run.message}</p>}
            <div className="scheduler-actions"><button className="secondary" disabled={busy || !!active} onClick={() => action(task, "/run")}>Запустить</button><button className="secondary" disabled={busy || !active} onClick={() => action(task, "/stop")}>Остановить</button><button className="secondary" disabled={busy || !!active} onClick={() => action(task, "", { ...taskPayload(task), enabled: !task.enabled, revision: task.revision })}>{task.enabled ? "Пауза" : "Возобновить"}</button><button className="link" disabled={busy || !!active || !!editor} onClick={() => setEditor({ task, key: Date.now() })}>Изменить</button><button className="link scheduler-danger" disabled={busy || !!active} onClick={() => setDeletion({ kind: "task", item: task })}>Удалить</button></div>{!agent?.online && <p className="scheduler-offline" role="status">Исполнитель не на связи. Изменения расписания, запросы запуска и остановки будут переданы после подключения. До этого исполнитель продолжает работать по последнему сохраненному расписанию.</p>}</article>;
        })}</div>}
      </section>}
      {tab === "agents" && <section aria-label="Исполнители планировщика">
        <form className="scheduler-panel scheduler-agent-create" onSubmit={createAgent}><label>Имя нового исполнителя<input required maxLength={120} value={agentName} onChange={(e) => setAgentName(e.target.value)} placeholder="Например, Windows runner" /></label><button className="primary" disabled={busy || !!credential || !agentName.trim()}>Добавить исполнителя</button></form>
        {credential && <section className="scheduler-panel scheduler-credential" aria-labelledby="scheduler-token-title"><h2 id="scheduler-token-title">Сохраните токен исполнителя</h2><p>Токен показывается только сейчас. Сохраните его в защищенной конфигурации исполнителя перед закрытием этого сообщения.</p><label>ID исполнителя<input readOnly value={credential.id} /></label><label>Токен<input readOnly autoComplete="off" spellCheck={false} value={credential.token} onFocus={(e) => e.target.select()} /></label><div className="scheduler-actions"><button className="secondary" onClick={async () => { try { await navigator.clipboard.writeText(credential.token); setCopied(true); } catch { setError("Не удалось скопировать токен. Выделите и скопируйте его вручную."); } }}>{copied ? "Скопировано" : "Скопировать токен"}</button><button className="secondary" onClick={() => setCredential(null)}>Токен сохранен, закрыть</button></div></section>}
        {!data.agents.length && <p className="message">Исполнители еще не подключены. Создайте исполнителя и сохраните выданный токен.</p>}
        <div className="scheduler-agent-list">{data.agents.map((agent) => <article className="scheduler-panel" key={agent.id}><div className="page-head"><h2>{agent.name}</h2><span className={`tag ${agent.online ? "good" : "warning"}`}>{agent.online ? "На связи" : "Нет связи"}</span></div><p className="sub">Версия: {agent.version || "Не сообщена"}<br />Последняя связь: {date(agent.last_seen_at)}</p><p>Действия: {agent.actions.length ? agent.actions.map((name) => <code className="tag" key={name}>{name}</code>) : "Ожидание первой синхронизации"}</p><p className="sub">Задач: {data.tasks.filter((task) => task.agent_id === agent.id).length}</p><button className="secondary danger" disabled={busy || data.tasks.some((task) => task.agent_id === agent.id)} title="Удаление доступно после удаления всех задач исполнителя" onClick={() => setDeletion({ kind: "agent", item: agent })}>Отозвать доступ и удалить</button></article>)}</div>
      </section>}
      {tab === "calendar" && <SchedulerCalendar tasks={data.tasks} agents={data.agents} />}
      {tab === "history" && <SchedulerHistory tasks={data.tasks} runs={data.runs} />}
    </>}
    {deletion && <ConfirmDialog title={`Удалить ${deletion.kind === "task" ? "задачу" : "исполнителя"} «${deletion.item.name}»?`} danger confirmLabel="Удалить" info={{ what: [deletion.kind === "task" ? "Задача будет удалена. История ее запусков сохранится." : "Исполнитель будет удален, его токен больше не сможет подключаться к порталу."], risks: [deletion.kind === "task" ? "Автоматические запуски этой задачи прекратятся." : "Для повторного подключения потребуется новый исполнитель и новый токен."] }} onClose={() => setDeletion(null)} onConfirm={async () => {
      await mutate(() => sendJson(deletion.kind === "task" ? `${taskUrl(deletion.item.id)}?revision=${(deletion.item as SchedulerTask).revision}` : `${endpoint}/agents/${encodeURIComponent(deletion.item.id)}`, "DELETE"));
      if (credential?.id === deletion.item.id) setCredential(null);
      setDeletion(null);
    }} />}
  </div>;
}
