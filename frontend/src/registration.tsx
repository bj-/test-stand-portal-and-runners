import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { getJson, sendJson } from "./api";
import { ROLES, roleTitle } from "./access";
import { Loaded, formatDate, useLoad } from "./common";

type Status = "pending" | "approved" | "rejected";
type Registration = {
  login: string;
  name: string;
  requested_role: string;
  status: Status;
  created_at: string;
  reviewed_at: string | null;
  reviewed_by: string | null;
};

export function RegisterPage() {
  const [draft, setDraft] = useState({ login: "", name: "", requested_role: "viewer", password: "" });
  const [accepted, setAccepted] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setError(null);
    sendJson<Registration>("/api/auth/register", "POST", draft)
      .then((item) => { setAccepted(item.login); setDraft((form) => ({ ...form, password: "" })); })
      .catch((e: Error) => setError(e.message))
      .finally(() => setSaving(false));
  };

  if (accepted) return <section className="card narrow">
    <h1>Заявка отправлена</h1>
    <p role="status">Когда администратор или тестировщик одобрит заявку, вы сможете войти с логином <strong>{accepted}</strong> и выбранным паролем.</p>
    <Link to="/login">К форме входа</Link>
  </section>;

  return <form className="card narrow" onSubmit={submit}>
    <h1>Регистрация</h1>
    <p className="sub">Укажите желаемую роль. Доступ откроется после одобрения заявки администратором или тестировщиком.</p>
    <label>Логин<input autoComplete="username" value={draft.login} minLength={3} maxLength={80} autoFocus required
      onChange={(e) => setDraft({ ...draft, login: e.target.value })} /><span className="sub">От 3 символов. Латиница, цифры и знаки . _ @ + -</span></label>
    <label>Имя (необязательно)<input autoComplete="name" value={draft.name} maxLength={200}
      onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></label>
    <label>Желаемая роль<select value={draft.requested_role} onChange={(e) => setDraft({ ...draft, requested_role: e.target.value })}>
      {ROLES.filter(([role]) => role !== "admin").map(([role, title]) => <option key={role} value={role}>{title}</option>)}
    </select></label>
    <label>Пароль, от 10 символов<input type="password" autoComplete="new-password" minLength={10} maxLength={256} required
      value={draft.password} onChange={(e) => setDraft({ ...draft, password: e.target.value })} /></label>
    {error && <p className="message error" role="alert">{error}</p>}
    <button className="primary" disabled={saving}>{saving ? "Отправка…" : "Отправить заявку"}</button>
    <Link to="/login">У меня уже есть аккаунт</Link>
  </form>;
}

export function RegistrationsPage() {
  const [status, setStatus] = useState<Status>("pending");
  const [version, setVersion] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const state = useLoad(() => getJson<Registration[]>(`/api/registrations?status=${status}`), [status, version]);

  function decide(login: string, decision: "approved" | "rejected") {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    setError(null);
    sendJson<Registration>(`/api/registrations/${encodeURIComponent(login)}/decision`, "POST", { decision })
      .then(() => setNotice(decision === "approved" ? `Заявка ${login} одобрена.` : `Заявка ${login} отклонена.`))
      .catch((e: Error) => setError(e.message))
      .finally(() => { setBusy(false); setVersion((v) => v + 1); });
  }

  return <>
    <header className="page-head"><h1>Заявки на регистрацию</h1></header>
    <p className="sub">При одобрении пользователь получает запрошенную роль и входит со своим паролем.</p>
    <label>Состояние<select value={status} disabled={busy} onChange={(e) => setStatus(e.target.value as Status)}>
      <option value="pending">Ожидают решения</option><option value="approved">Одобрены</option><option value="rejected">Отклонены</option>
    </select></label>
    {notice && <p className="message" role="status">{notice}</p>}
    {error && <p className="message error" role="alert">{error}</p>}
    <Loaded state={state}>{(items) => items.length === 0 ? <p className="message">Заявок нет.</p> : <div className="table-wrap">
      <table><thead><tr><th>Логин</th><th>Имя</th><th>Желаемая роль</th><th>Подана</th><th>Решение</th></tr></thead>
        <tbody>{items.map((item) => <tr key={item.login}>
          <td>{item.login}</td><td>{item.name || "-"}</td><td>{roleTitle(item.requested_role)}</td><td>{formatDate(item.created_at)}</td>
          <td>{item.status === "pending" ? <div className="actions">
            <button className="primary" disabled={busy} onClick={() => decide(item.login, "approved")}>Одобрить</button>
            <button className="secondary" disabled={busy} onClick={() => decide(item.login, "rejected")}>Отклонить</button>
          </div> : <>{item.reviewed_by} · {formatDate(item.reviewed_at)}</>}</td>
        </tr>)}</tbody>
      </table>
    </div>}</Loaded>
  </>;
}
