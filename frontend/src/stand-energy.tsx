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
  async function submit(action: string) {
    setPending(true);
    setMessage("");
    const { enabled, minutes, wake_http, wake_run } = values;
    try {
      await sendJson("/api/projects/" + encodeURIComponent(project) + "/stands/" +
        encodeURIComponent(stand.name) + "/energy", "PUT", {action, enabled, minutes, wake_http, wake_run});
      if (action === "save") setForm({});
      callback.current();
    } catch (error) {
      setMessage((error as Error).message);
    } finally { setPending(false); }
  }
  const remaining = e.due && Math.max(0, Math.ceil((Date.parse(e.due)-Date.now())/60000));
  return <details className="energy">
    <summary><strong>Энергосбережение</strong>
      <span>{e.enabled ? "Сон через " + e.minutes + " мин простоя" : "Автосон выключен"}</span>
      <span className="sub">{!e.online ? "Шлюз не отвечает" : e.requested ? "Ожидает проверки простоя" :
        hold ? "Без сна до " + stamp(e.pinned!) : e.active ? "Стенд занят" :
        remaining != null ? "До сна " + remaining + " мин" : ""}</span>
    </summary>
    <div className="energy-body">
      <span className="sub">Последняя активность · {stamp(e.activity)}</span>
      <fieldset disabled={pending || !e.can_edit}>
        <label><input type="checkbox" checked={values.enabled} onChange={ev=>setForm({...form, enabled:ev.target.checked})}/> Автоматический сон</label>
        <label>Простой, мин <input type="number" min="1" max="10080" value={values.minutes || ""}
          onChange={ev=>setForm({...form, minutes:Number(ev.target.value)})}/></label>
        <label><input type="checkbox" checked={values.wake_http} onChange={ev=>setForm({...form, wake_http:ev.target.checked})}/> Будить при обращении</label>
        <label><input type="checkbox" checked={values.wake_run} onChange={ev=>setForm({...form, wake_run:ev.target.checked})}/> Будить перед прогоном</label>
      </fieldset>
      {e.can_edit && <div className="energy-buttons">
        <button type="button" disabled={!Object.keys(form).length || pending || !Number.isInteger(values.minutes) || values.minutes<1 || values.minutes>10080}
          onClick={()=>void submit("save")}>Сохранить</button>
        <button type="button" className="secondary" disabled={pending || transition || !e.enabled || phase!=="ready"}
          onClick={()=>void submit(hold?"release":"hold")}>{hold?"Снять отсрочку":"Не усыплять 2 часа"}</button>
        <button type="button" className="secondary" disabled={pending || transition || !e.online || e.active || phase!=="ready"}
          onClick={()=>void submit("sleep")}>Усыпить сейчас</button>
      </div>}
      {message && <span role="alert" className="stand-power-error">{message}</span>}
      <span className="sub">Сон сохраняет постоянные данные. После ручной остановки или паузы нужен ручной запуск.</span>
    </div>
  </details>;
}
