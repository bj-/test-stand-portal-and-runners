import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { ApiError, getJson, sendJson, type Me, type Stand } from "./api";
import { ConfirmDialog } from "./confirm";

export const POWER_ACTIONS = ["start", "stop", "pause", "resume"];
const ACTIVE = new Set(["pending", "queued", "running", "waiting", "building", "deploying", "checking", "deleting"]);
const LABELS: Record<string, string> = { start: "Запустить", stop: "Остановить", pause: "Пауза", resume: "Продолжить" };

/** Разрешения API - источник истины; состояние только сужает набор кнопок. */
export function StandPower({ project, stand, me, disabled = false, onRefresh, onBusy }: {
  project: string; stand: Stand; me: Me; disabled?: boolean; onRefresh: () => void; onBusy?: (busy: boolean) => void;
}) {
  const [confirmStop, setConfirmStop] = useState(false);
  const [pending, setPending] = useState(false);
  const [queued, setQueued] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(false);
  const callbacks = useRef({ onRefresh, onBusy });
  callbacks.current = { onRefresh, onBusy };
  const serverActive = ACTIVE.has(stand.power_status ?? "");
  const activeJob = stand.jobs.find((job) => ACTIVE.has(job.status));
  const jobId = queued ?? (serverActive ? stand.power_job_id : null) ?? activeJob?.id;
  const busy = pending || !!jobId || serverActive;
  useEffect(() => { callbacks.current.onBusy?.(busy); }, [busy]);
  useEffect(() => {
    if (!jobId || me.is_guest) return;
    let alive = true;
    let timer = 0;
    async function tick() {
      try {
        const job = await getJson<{ status: string; recovery_job_id?: number | null }>(`/api/jobs/${jobId}`);
        if (!alive) return;
        if (!ACTIVE.has(job.status)) {
          setQueued(job.recovery_job_id ?? null);
          callbacks.current.onRefresh();
          return;
        }
      } catch {
        if (!alive) return;
        setError("Не удалось обновить задачу. Проверьте журнал и обновите состояние стенда.");
      }
      if (alive) timer = window.setTimeout(tick, 2500);
    }
    timer = window.setTimeout(tick, 1500);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [jobId, me.is_guest]);

  const stateActions = stand.state === "stopped" ? ["start"] : stand.state === "paused" ? ["resume"]
    : ["ready", "limited"].includes(stand.state ?? "") ? ["pause", "stop"] : [];
  const allowed = !me.is_guest && !stand.busy && !busy && !stand.jobs.some((job) => ACTIVE.has(job.status))
    ? stateActions.filter((name) => stand.actions.some((action) => action.name === name && action.allowed === true)) : [];

  async function change(action: string) {
    if (request.current || disabled || !allowed.includes(action)) { setConfirmStop(false); return; }
    request.current = true;
    setPending(true);
    setError(null);
    try {
      const job = await sendJson<{ id: number }>(`/api/projects/${encodeURIComponent(project)}/stands/${encodeURIComponent(stand.name)}/${action}`, "POST", action === "stop" ? { confirm: true } : {});
      setQueued(job.id);
    } catch (cause) {
      setError(cause instanceof ApiError ? `Действие отклонено: ${cause.message}`
        : "Ответ на запрос не получен. Задача могла быть создана. Обновите состояние и проверьте журнал.");
    } finally {
      request.current = false;
      setPending(false);
      setConfirmStop(false);
      callbacks.current.onRefresh();
    }
  }
  const journal = queued ?? (serverActive || stand.power_status === "failed" ? stand.power_job_id : null) ?? activeJob?.id;
  return <span className="stand-power" onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()} onKeyUp={(event) => event.stopPropagation()}>
    {allowed.map((action) => <button type="button" className={`secondary stand-power-button${action === "stop" ? " danger" : action === "start" ? " stand-power-start" : ""}`} key={action}
      title={LABELS[action]} aria-label={LABELS[action]} aria-disabled={disabled}
      onClick={() => {
        if (disabled) return;
        if (action === "stop") setConfirmStop(true);
        else void change(action);
      }}>
      <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false" fill="currentColor">
        {action === "stop" ? <rect x="5" y="5" width="14" height="14" rx="1" />
          : action === "pause" ? <><rect x="5" y="4" width="5" height="16" rx="1" /><rect x="14" y="4" width="5" height="16" rx="1" /></>
          : <path d="M7 4v16l13-8z" />}
      </svg>
    </button>)}
    {(busy || stand.busy) && <span className="tag warning" role="status">{pending ? "Отправка…" : stand.power_status === "queued" || activeJob?.status === "queued" ? "В очереди" : "Выполняется"}</span>}
    {!me.is_guest && journal != null && <Link to={`/jobs/${journal}`}>Журнал №{journal}</Link>}
    {error && <span className="stand-power-error" role="alert">{error}</span>}
    {stand.power_message && <span className="sub">{stand.power_message}</span>}
    {confirmStop && createPortal(<ConfirmDialog title={`Остановить стенд «${stand.title}»?`} danger confirmLabel="Остановить стенд"
      info={{ what: ["Остановить все контейнеры стенда, сохранив постоянные данные и сборку."],
        risks: ["Стенд будет недоступен до запуска. Текущие запросы могут прерваться.",
          "Если база хранится в памяти, изменения после сборки будут потеряны. Следующий запуск восстановит исходные данные."] }}
      onConfirm={() => change("stop")} onClose={() => setConfirmStop(false)} />, document.body)}
  </span>;
}

/** Ручная остановка и сон имеют приоритет над последней проверкой доступности. */
export function standHealth(stand: Stand) {
  const phase = stand.energy?.phase;
  if (phase === "error") return "broken";
  if (["asleep", "sleeping", "waking"].includes(phase ?? "") ||
      ["stopped", "paused"].includes(stand.state ?? "")) return "inactive";
  return stand.health.state;
}

export function StandState({ stand }: { stand: Stand }) {
  const phase = stand.energy?.phase;
  if (phase === "asleep") return <span className="tag info">☾ Спит</span>;
  if (phase === "sleeping") return <span className="tag warning">Засыпает</span>;
  if (phase === "waking") return <span className="tag warning">Пробуждается</span>;
  if (phase === "error") return <span className="tag critical">Ошибка {stand.power_action === "start" ? "запуска" : "остановки"}</span>;
  if (stand.state === "paused") return <span className="tag muted">На паузе</span>;
  if (stand.state === "stopped") return <span className="tag muted">Остановлен</span>;
  const health = ({ ok: ["good", "✓ работает"], limited: ["warning", "⚠ Работает с ограничениями"], broken: ["critical", "✕ не работает"], unknown: ["muted", "? не проверен"] } as Record<string, string[]>)[stand.health.state];
  return <span className={`tag ${health?.[0] ?? "muted"}`}>{health?.[1] ?? "Состояние уточняется"}</span>;
}
