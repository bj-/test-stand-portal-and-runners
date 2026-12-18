import { useEffect, useRef, useState } from "react";
import { sendJson, type Stand } from "./api";
import "./stand-energy.css";

export type Energy = {
  enabled: boolean; minutes: number; wake_http: boolean; wake_run: boolean;
  phase: string; online: boolean; active: boolean; requested: boolean; can_edit: boolean;
  activity: string; due: string | null; pinned: string | null;
};

const stamp = (date: string) => new Date(date).toLocaleString("ru-RU",
  { day:"numeric", month:"short", hour:"2-digit", minute:"2-digit" });

export function StandEnergy({ project, stand, energy: e, refresh }: {
  project: string; stand: Stand; energy: Energy; refresh: () => void;
}) {
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const [saved, setSaved] = useState(false);
  const [form, setForm] = useState<Partial<Energy>>({});
  const callback = useRef(refresh);
  callback.current = refresh;
  const phase = e.phase;
  const transition = e.requested || phase === "sleeping" || phase === "waking";
  const hold = e.pinned && Date.parse(e.pinned) > Date.now();
  const values = { ...e, ...form };
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) callback.current();
    }, transition ? 3000 : 30000);
    return () => clearInterval(timer);
  }, [transition]);
  const invalid = !Number.isInteger(values.minutes) || values.minutes < 1 || values.minutes > 10080;
  const changed = values.enabled !== e.enabled || values.minutes !== e.minutes ||
    values.wake_http !== e.wake_http || values.wake_run !== e.wake_run;
  function edit(patch: Partial<Energy>) {
    setForm(current => ({ ...current, ...patch }));
    setMessage("");
    setSaved(false);
  }
  async function submit(action: "save" | "hold" | "release" | "sleep") {
    if (pending || !e.can_edit) return;
    setSaved(false);
    setPending(true);
    setMessage("");
    const { enabled, minutes, wake_http, wake_run } = action === "save" ? values : e;
    try {
      await sendJson("/api/projects/" + encodeURIComponent(project) + "/stands/" +
        encodeURIComponent(stand.name) + "/energy", "PUT", {action, enabled, minutes, wake_http, wake_run});
      if (action === "save") { setForm({}); setSaved(true); }
      callback.current();
    } catch (error) {
      setMessage((error as Error).message);
    } finally { setPending(false); }
  }
  const remaining = e.due ? Math.max(0, Math.ceil((Date.parse(e.due) - Date.now()) / 60000)) : null;
  const status = !e.online ? "Шлюз не отвечает" : e.requested ? "Проверка простоя" :
    phase === "asleep" ? "Спит" : phase === "sleeping" ? "Засыпает" : phase === "waking" ? "Пробуждение" :
    phase === "error" ? "Ошибка управления" : phase !== "ready" ? "" :
    hold ? "Без сна до " + stamp(e.pinned!) : e.active ? "Стенд занят" :
    remaining !== null ? remaining > 0 ? `До сна ${remaining} мин` : "Ожидает сна" : "";
  return <details className="energy">
    <summary>
      <span className="energy-policy">
        <strong>Энергосбережение</strong>
        <span className="sub">{e.enabled ? `Сон через ${e.minutes} мин простоя` : "Автосон выключен"}</span>
      </span>
      {status && <span className={`energy-status${!e.online || phase === "error" ? " problem" : ""}`}>{status}</span>}
    </summary>
    <div className="energy-body">
      <div className="energy-last sub">Последняя активность <time dateTime={e.activity}>{stamp(e.activity)}</time></div>
      <fieldset disabled={pending || !e.can_edit} aria-label="Настройки энергосбережения">
        <div className="energy-timeout">
          <label><input type="checkbox" checked={values.enabled} onChange={ev => edit({ enabled: ev.target.checked })} />Автоматический сон</label>
          <label>Простой, мин
            <input type="number" required min="1" max="10080" value={values.minutes || ""} aria-invalid={invalid}
              onChange={ev => edit({ minutes: Number(ev.target.value) })} />
          </label>
        </div>
        {invalid && <span className="stand-power-error" role="alert">Введите целое число от 1 до 10 080 минут.</span>}
        <label><input type="checkbox" checked={values.wake_http} onChange={ev => edit({ wake_http: ev.target.checked })} />Будить при обращении</label>
        <label><input type="checkbox" checked={values.wake_run} onChange={ev => edit({ wake_run: ev.target.checked })} />Будить перед прогоном</label>
      </fieldset>
      {e.can_edit && <>
        <div className="energy-buttons">
          <button type="button" className="primary" disabled={!changed || pending || invalid || transition}
            onClick={() => void submit("save")}>Сохранить настройки</button>
          {changed && <button type="button" className="link" disabled={pending} onClick={() => {
            setForm({}); setSaved(false); setMessage("");
          }}>Отменить изменения</button>}
          {saved && !changed && <span role="status" className="sub">Настройки сохранены</span>}
        </div>
        <div className="energy-once" role="group" aria-label="Разовые действия">
          <strong>Разовые действия</strong>
          <div className="energy-buttons">
            <button type="button" className="secondary" disabled={pending || transition || (!hold && (!e.enabled || phase !== "ready"))}
              onClick={() => void submit(hold ? "release" : "hold")}>{hold ? "Снять отсрочку" : "Не усыплять 2 часа"}</button>
            <button type="button" className="secondary" disabled={pending || transition || !e.online || e.active || phase !== "ready"}
              onClick={() => void submit("sleep")}>Усыпить сейчас</button>
          </div>
          <span className="sub">Сон сохраняет постоянные данные. После ручной остановки или паузы нужен ручной запуск.</span>
        </div>
      </>}
      {message && <span role="alert" className="stand-power-error">{message}</span>}
    </div>
  </details>;
}
