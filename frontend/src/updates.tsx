import { useEffect, useRef, useState } from "react";
import { ApiError, getJson, sendJson } from "./api";
import { formatDate } from "./common";

type Channel = "stable" | "dev";
type Channels = Partial<Record<Channel, string>>;
const CHANNEL_TITLE: Record<Channel, string> = { stable: "Стабильный", dev: "Разработка" };
function channelLabel(channel: Channel, ref?: string) {
  const branch = ref?.replace(/^refs\/(heads|tags)\//, "");
  return branch ? `${CHANNEL_TITLE[channel]} · ${branch}` : CHANNEL_TITLE[channel];
}

type UpdateOperation = {
  id?: string;
  action?: string;
  phase: string;
  message: string;
  current_version?: string;
  available_version?: string;
  current_revision?: string;
  available_revision?: string;
  failure_phase?: string;
  error_code?: string;
  checked_channel?: Channel;
};
type UpdateStatus = UpdateOperation & {
  enabled: boolean;
  pause_supported?: boolean;
  paused?: boolean;
  maintenance: boolean;
  last_checked_at?: string;
  last_operation_id?: string;
  channels?: Channels;
  channel?: Channel;
};
type VersionInfo = { release: string; modules: Record<string, string> };

export function ReleaseModules({ versions }: { versions: VersionInfo }) {
  return <details>
    <summary>Модули в составе выпуска {versions.release}</summary>
    <p>Версии из сборки портала. Состояние отдельно установленных служб здесь не проверяется.</p>
    <dl className="facts">{Object.entries(versions.modules).map(([name, version]) => <div key={name}>
      <dt>{name === "monitoring" ? "Мониторинг" : name === "scheduler" ? "Планировщик" : name}</dt><dd><code>{version}</code></dd>
    </div>)}</dl>
  </details>;
}

const STORAGE_KEY = "portal:update-operation";
const TERMINAL = new Set(["unchanged", "available", "succeeded", "failed", "recovery_required", "done",
  "rolled_back", "paused", "channel_changed", "channel_behind"]);
const BUSY = new Set(["queued", "checking", "preparing", "draining", "backing_up", "activating", "verifying",
  "resuming", "rolling_back", "building", "applying", "restarting"]);
const PHASE_TITLES: Record<string, string> = {
  queued: "ожидание запроса", idle: "ожидание проверки", checking: "проверка обновлений",
  preparing: "подготовка версии", draining: "ожидание задач", backing_up: "резервное копирование",
  activating: "установка", verifying: "проверка портала", resuming: "возобновление задач",
  rolling_back: "восстановление версии", unchanged: "проверка актуальности", available: "проверка новой версии",
  succeeded: "завершение", failed: "завершение с ошибкой", recovery_required: "ручное восстановление",
  building: "сборка", applying: "установка", restarting: "перезапуск", done: "завершение",
  rolled_back: "восстановление версии", error: "завершение с ошибкой", disabled: "подключение службы",
  up_to_date: "проверка актуальности", paused: "обновления приостановлены",
};

function FailureDetail({ value }: { value: UpdateOperation }) {
  if (!value.failure_phase && !value.error_code) return null;
  return <p>
    {value.failure_phase && <>Этап ошибки: {PHASE_TITLES[value.failure_phase] ?? "неизвестен"}. </>}
    {value.error_code === "command_timeout" && "Превышено время ожидания команды."}
    {value.error_code === "update_failed" && "Не удалось выполнить обновление."}
  </p>;
}

function rememberedOperation(): string | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value && /^[0-9a-f-]{36}$/i.test(value) ? value : null;
  } catch { return null; }
}

function Version({ version, revision }: { version?: string; revision?: string }) {
  return <><code>{version ?? "Нет данных"}</code>
    {revision && <><br /><small>Коммит: <code title={revision}>{revision.slice(0, 12)}</code></small></>}
  </>;
}

export function UpdatesPage() {
  const [status, setStatus] = useState<UpdateStatus | null>(null);
  const [versions, setVersions] = useState<VersionInfo | null>(null);
  const [versionsUnavailable, setVersionsUnavailable] = useState(false);
  const [operation, setOperation] = useState<UpdateOperation | null>(null);
  const [operationId, setOperationId] = useState(rememberedOperation);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [policySending, setPolicySending] = useState(false);
  const [channelSending, setChannelSending] = useState(false);
  const [policyError, setPolicyError] = useState<string | null>(null);
  const policyPending = useRef(false);
  const policyGeneration = useRef(0);
  const installedVersion = status?.current_version;

  useEffect(() => {
    let active = true;
    void getJson<VersionInfo>("/api/version").then(value => {
      if (active) { setVersions(value); setVersionsUnavailable(false); }
    }).catch(() => { if (active) setVersionsUnavailable(true); });
    return () => { active = false; };
  }, [installedVersion]);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const generation = policyGeneration.current;
      const isCurrent = () => active && !policyPending.current && generation === policyGeneration.current;
      try {
        const current = await getJson<UpdateStatus>("/api/admin/updates");
        if (!isCurrent()) return;
        setStatus(current);
        setError(null);
        // Server tracks automatic updates as well as requests from other clients.
        const id = operationId ?? current.last_operation_id;
        if (id && current.enabled) {
          try {
            const detail = await getJson<UpdateOperation>(`/api/admin/updates/${encodeURIComponent(id)}`);
            if (!isCurrent()) return;
            setOperation(detail);
            if (operationId && TERMINAL.has(detail.phase)) {
              try { localStorage.removeItem(STORAGE_KEY); } catch { /* storage may be unavailable */ }
              setOperationId(null);
            }
          } catch (e) {
            if (e instanceof ApiError && e.status === 404) {
              if (isCurrent()) {
                setOperation(null);
                if (operationId) {
                  try { localStorage.removeItem(STORAGE_KEY); } catch { /* optional storage */ }
                  setOperationId(null);
                }
              }
            } else throw e;
          }
        }
      } catch {
        if (isCurrent()) setError("Связь с порталом временно недоступна. Повторное подключение выполняется автоматически.");
      } finally {
        if (active) timer = setTimeout(poll, 3000);
      }
    };
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [operationId]);

  const changePolicy = async () => {
    if (!status?.enabled || !status.pause_supported || policyPending.current) return;
    policyPending.current = true;
    policyGeneration.current += 1;
    setPolicySending(true);
    setPolicyError(null);
    try {
      const result = await sendJson<{ paused: boolean }>("/api/admin/updates/policy", "PUT", { paused: !status.paused });
      setStatus(current => current ? { ...current, paused: result.paused } : current);
    } catch {
      setPolicyError("Не удалось подтвердить изменение режима обновлений. Проверьте состояние перед повторной отправкой.");
    } finally {
      // Ignore polls started before or during the policy request.
      policyGeneration.current += 1;
      policyPending.current = false;
      setPolicySending(false);
    }
  };

  const changeChannel = async (channel: Channel) => {
    if (!status?.enabled || !status.channels?.[channel] || status.channel === channel || policyPending.current) return;
    policyPending.current = true;
    policyGeneration.current += 1;
    setChannelSending(true);
    setPolicyError(null);
    try {
      const result = await sendJson<{ channel: Channel }>("/api/admin/updates/channel", "PUT", { channel });
      setStatus(current => current ? {
        ...current, channel: result.channel, available_version: undefined, available_revision: undefined,
        last_checked_at: undefined, phase: "idle", message: "Ожидается проверка выбранного канала.",
      } : current);
    } catch {
      setPolicyError("Не удалось сменить канал обновлений. Проверьте состояние и попробуйте снова.");
    } finally {
      policyGeneration.current += 1;
      policyPending.current = false;
      setChannelSending(false);
    }
  };

  const request = async (action: "check" | "apply") => {
    setSending(true);
    setError(null);
    try {
      const result = await sendJson<UpdateOperation>(`/api/admin/updates/${action}`, "POST", {});
      setOperation(result);
      setOperationId(result.id ?? null);
      if (result.id) {
        try { localStorage.setItem(STORAGE_KEY, result.id); } catch { /* server remains the source of status */ }
      }
    } catch {
      setError("Не удалось подтвердить прием запроса. Проверьте состояние обновления перед повторной отправкой.");
    } finally { setSending(false); }
  };
  const busy = sending || !!operationId || BUSY.has(status?.phase ?? "") || BUSY.has(operation?.phase ?? "");
  const disabled = !status?.enabled || busy || policySending || channelSending || !!error;
  return <>
    <h1>Обновления портала</h1>
    <p>Когда обновления включены, служба проверяет Git при запуске и затем каждый час.</p>
    <p>Перед установкой служба ждет завершения выполняющихся задач. Новые задачи остаются в очереди.
      Во время перезапуска страница восстановит соединение автоматически.</p>
    {error && <p className="message error" role="alert">{error}</p>}
    {policyError && <p className="message error" role="alert">{policyError}</p>}
    {!status && !error && <p className="message">Загрузка…</p>}
    {status && <>
      {!status.enabled && <p className="message">Обновления не настроены. Администратору сервера нужно подключить службу обновлений.</p>}
      <div className="actions">
        <button role="switch" aria-label="Обновления из репозитория" aria-checked={!status.paused}
          disabled={!status.enabled || !status.pause_supported || sending || policySending || channelSending || !!error}
          onClick={() => void changePolicy()}>
          {policySending ? "Сохранение…" : status.paused ? "Включить обновления из репозитория" : "Отключить обновления из репозитория"}
        </button>
      </div>
      {status.enabled && !status.pause_supported && <p className="message">
        Чтобы включать и отключать обновления здесь, обновите службу обновлений на сервере.
      </p>}
      {status.enabled && status.paused && <p className="message" role="status">
        Проверки по расписанию и установка приостановлены. Ручная проверка доступна.
        Если обслуживание уже началось, служба завершит установку.
      </p>}
      {status.enabled && status.channels?.stable && <div className="field">
        <label>Канал обновлений{" "}
          {status.channels.dev ? <select value={status.channel ?? "stable"}
            disabled={disabled || status.maintenance} onChange={event => void changeChannel(event.target.value as Channel)}>
            <option value="stable">{channelLabel("stable", status.channels.stable)}</option>
            <option value="dev">{channelLabel("dev", status.channels.dev)}</option>
          </select> : <strong>{channelLabel("stable", status.channels.stable)}</strong>}
        </label>
        {status.channels.dev ? <p className="sub">
          Стабильный канал получает выпуски. Канал разработки получает изменения из своей ветки.
          Смена канала не откатывает установленную версию.
        </p> : <p className="sub">Чтобы включить второй канал, укажите ветку разработки в настройках службы.</p>}
      </div>}
      <dl>
        <dt>Установленная версия</dt><dd><Version version={status.current_version ?? versions?.release} revision={status.current_revision} /></dd>
        <dt>Доступная версия</dt><dd><Version version={status.available_version} revision={status.available_revision} /></dd>
        <dt>Последняя проверка</dt><dd>{formatDate(status.last_checked_at ?? null)}</dd>
        <dt>Состояние</dt><dd>{status.message}</dd>
      </dl>
      <FailureDetail value={status} />
      {status.maintenance && <p className="message">Обслуживание: выдача новых задач приостановлена.
        Текущие задачи продолжают выполняться. Возобновлением управляет служба обновлений.</p>}
    </>}
    {versions && <ReleaseModules versions={versions} />}
    {versionsUnavailable && <p><small>Состав выпуска временно недоступен.</small></p>}
    <div className="actions">
      <button disabled={disabled} onClick={() => void request("check")}>Проверить обновления</button>
      <button disabled={disabled || status?.paused || status?.maintenance ||
        status?.phase === "recovery_required" || status?.phase === "channel_behind"}
        onClick={() => void request("apply")}>Установить обновление</button>
    </div>
    {operation && <div aria-live="polite" className="message">
      <p>{operation.action === "apply" ? "Установка" : "Проверка"}: {operation.message}</p>
      {operation.checked_channel && <p>Канал операции: {channelLabel(operation.checked_channel, status?.channels?.[operation.checked_channel])}</p>}
      {(operation.current_version || operation.available_version || operation.current_revision || operation.available_revision) && <dl>
        <dt>Текущая версия</dt><dd><Version version={operation.current_version} revision={operation.current_revision} /></dd>
        <dt>Целевая версия</dt><dd><Version version={operation.available_version} revision={operation.available_revision} /></dd>
      </dl>}
      <FailureDetail value={operation} />
      {operation.id && <p>Номер операции: <code>{operation.id}</code></p>}
    </div>}
  </>;
}
