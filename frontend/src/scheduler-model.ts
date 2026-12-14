export type SchedulerAgent = { id: string; name: string; online: boolean; version: string; last_seen_at: string | null; actions: string[] };
export type SchedulerRun = { id: string; task_id: string; task_name: string; status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "timed_out" | "skipped"; trigger: "manual" | "schedule"; started_at: string | null; finished_at: string | null; exit_code: number | null; attempt: number; message: string };
export type TaskInput = { name: string; agent_id: string; action: string; cron: string; timezone: string; enabled: boolean; timeout_seconds: number; retries: number; depends_on: string | null };
export type SchedulerTask = TaskInput & { id: string; revision: number; next_run_at: string | null; last_run: SchedulerRun | null };
export type SchedulerData = { agents: SchedulerAgent[]; tasks: SchedulerTask[]; runs: SchedulerRun[] };
export const RUN_LABELS: Record<SchedulerRun["status"], string> = { queued: "В очереди", running: "Выполняется", succeeded: "Успешно", failed: "Ошибка", cancelled: "Отменено", timed_out: "Превышено время", skipped: "Пропущено" };
export const runTone = (status: SchedulerRun["status"]) => status === "succeeded" ? "good" : ["failed", "timed_out"].includes(status) ? "critical" : ["running", "queued"].includes(status) ? "warning" : "muted";
export const activeRun = (task: SchedulerTask, runs: SchedulerRun[]) => runs.find((run) => run.task_id === task.id && ["running", "queued"].includes(run.status)) ?? (task.last_run && ["running", "queued"].includes(task.last_run.status) ? task.last_run : null);
export function taskPayload(task: TaskInput): TaskInput {
  const { name, agent_id, action, cron, timezone, enabled, timeout_seconds, retries, depends_on } = task;
  return { name: name.trim(), agent_id, action, cron: cron.trim(), timezone: timezone.trim(), enabled, timeout_seconds, retries, depends_on: depends_on || null };
}
export function cronFor(mode: string, time: string, weekday = "1", interval = "15") {
  const [hour, minute] = time.split(":").map(Number);
  if (mode === "interval") return `*/${interval} * * * *`;
  if (mode === "hourly") return `${minute} * * * *`;
  return `${minute} ${hour} * * ${mode === "weekly" ? weekday : mode === "weekdays" ? "1-5" : "*"}`;
}
export function validateTask(task: TaskInput): string | null {
  if (!task.name.trim() || task.name.trim().length > 120) return "Введите название задачи (до 120 символов).";
  if (!task.agent_id || !task.action) return "Выберите исполнителя и доступное действие.";
  const fields = task.cron.trim().split(/\s+/);
  const limits = [[0, 59], [0, 23], [1, 31], [1, 12], [0, 7]];
  if (fields.length !== 5 || fields.some((field, index) => field.split(",").some((piece) => {
    const match = /^(\*|\d+(?:-\d+)?)(?:\/(\d+))?$/.exec(piece);
    if (!match || (match[2] !== undefined && Number(match[2]) < 1)) return true;
    if (match[1] === "*") return false;
    const [start, end = start] = match[1].split("-").map(Number);
    return start < limits[index][0] || end > limits[index][1] || start > end;
  }))) return "Cron должен содержать 5 числовых полей: минута, час, день, месяц, день недели. Допустимы *, диапазоны, списки и шаги.";
  try { new Intl.DateTimeFormat("ru", { timeZone: task.timezone.trim() }); } catch { return "Укажите часовой пояс IANA, например Europe/Moscow или UTC."; }
  if (!Number.isInteger(task.timeout_seconds) || task.timeout_seconds < 1 || task.timeout_seconds > 86400) return "Таймаут: целое число от 1 до 86400 секунд.";
  if (!Number.isInteger(task.retries) || task.retries < 0 || task.retries > 5) return "Число повторов: от 0 до 5.";
  return null;
}
export function dependencyOptions(tasks: SchedulerTask[], agentId: string, ownId?: string) {
  return tasks.filter((task) => {
    if (task.agent_id !== agentId || task.id === ownId) return false;
    const seen = new Set<string>();
    let current: SchedulerTask | undefined = task;
    while (current) {
      if (current.id === ownId || seen.has(current.id)) return false;
      seen.add(current.id);
      current = tasks.find((item) => item.id === current?.depends_on);
    }
    return true;
  });
}
export const upcomingTasks = (tasks: SchedulerTask[]) => tasks.filter((task) => task.enabled && task.next_run_at).sort((a, b) => Date.parse(a.next_run_at!) - Date.parse(b.next_run_at!));
