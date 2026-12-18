import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getJson, sendJson } from "./api";
import { roleTitle } from "./access";
import { Loaded, useLoad } from "./common";

type Permission = { key: string; title: string; group: string; requires: string[] };
type RolePolicy = { role: string; permissions: string[]; defaults: string[]; editable: boolean; available: string[] };
type Matrix = { roles: RolePolicy[]; permissions: Permission[] };

export function RoleSettingsPage() {
  const state = useLoad(() => getJson<Matrix>("/api/admin/role-permissions"), []);
  return <>
    <p className="links"><Link to="/settings/users">← Пользователи</Link></p>
    <header className="page-head"><h1>Права ролей</h1></header>
    <p>Изменения действуют для всех пользователей выбранной роли. Доступ администратора, одобрение регистраций и право владельца, тестировщика и администратора запускать и останавливать стенды не меняются здесь.</p>
    <Loaded state={state}>{(matrix) => <RoleMatrix matrix={matrix} />}</Loaded>
  </>;
}

function RoleMatrix({ matrix }: { matrix: Matrix }) {
  const [roles, setRoles] = useState(matrix.roles);
  const [drafts, setDrafts] = useState<Record<string, string[]>>({});
  const [saving, setSaving] = useState<string | null>(null);
  const [message, setMessage] = useState<{ error?: string; success?: string }>({});
  useEffect(() => { setRoles(matrix.roles); setDrafts({}); }, [matrix]);

  function toggle(role: RolePolicy, key: string, checked: boolean) {
    if (!role.available.includes(key)) return;
    const keys = new Set(drafts[role.role] ?? role.permissions);
    const add = (item: string) => {
      if (!role.available.includes(item) || keys.has(item)) return;
      keys.add(item);
      matrix.permissions.find((p) => p.key === item)?.requires.forEach(add);
    };
    const remove = (item: string) => {
      keys.delete(item);
      matrix.permissions.filter((p) => p.requires.includes(item) && keys.has(p.key)).forEach((p) => remove(p.key));
    };
    if (checked) add(key); else remove(key);
    setDrafts({ ...drafts, [role.role]: [...keys].sort() });
    setMessage({});
  }

  function save(role: RolePolicy, keys: string[]) {
    setSaving(role.role);
    setMessage({});
    sendJson<RolePolicy>(`/api/admin/role-permissions/${encodeURIComponent(role.role)}`, "PUT", {
      permissions: keys.join() === role.defaults.join() ? null : keys,
    }).then((next) => {
      setRoles((previous) => previous.map((p) => p.role === role.role ? next : p));
      setDrafts((previous) => ({ ...previous, [role.role]: next.permissions }));
      setMessage({ success: `Права роли «${roleTitle(role.role)}» сохранены.` });
    }).catch((error: Error) => setMessage({ error: error.message })).finally(() => setSaving(null));
  }

  const groups = [...new Set(matrix.permissions.map((p) => p.group))];
  return <>
    <p className="sub">Зависимые права включаются вместе с базовым. Сохраните каждую измененную роль.</p>
    <div className="table-wrap role-matrix" role="region" aria-label="Права по ролям" tabIndex={0}>
      <table>
        <thead><tr><th scope="col">Действие</th>{roles.map((role) => <th key={role.role} scope="col">{roleTitle(role.role)}</th>)}</tr></thead>
        {groups.map((group) => <tbody key={group}>
          <tr><th scope="rowgroup" colSpan={roles.length + 1}><span>{group}</span></th></tr>
          {matrix.permissions.filter((p) => p.group === group).map((p) => <tr key={p.key}>
            <th scope="row">{p.title}</th>
            {roles.map((role) => <td key={role.role}>{role.available.includes(p.key) ? <input type="checkbox" checked={(drafts[role.role] ?? role.permissions).includes(p.key)}
              disabled={!role.editable || saving === role.role} aria-label={`${roleTitle(role.role)}: ${p.title}`}
              onChange={(e) => toggle(role, p.key, e.target.checked)} /> : <span className="sub" aria-label="Не применяется">-</span>}</td>)}
          </tr>)}
        </tbody>)}
        <tfoot><tr><th scope="row">Изменения</th>{roles.map((role) => {
          const keys = drafts[role.role] ?? role.permissions;
          return <td key={role.role}>{role.editable ? <div className="actions">
            <button className="primary" aria-label={`Сохранить права роли «${roleTitle(role.role)}»`} disabled={!!saving || keys.join() === role.permissions.join()} onClick={() => save(role, keys)}>Сохранить</button>
            <button className="secondary" aria-label={`По умолчанию для роли «${roleTitle(role.role)}»`} disabled={saving === role.role || keys.join() === role.defaults.join()}
              onClick={() => setDrafts({ ...drafts, [role.role]: role.defaults })}>По умолчанию</button>
          </div> : <span className="sub">Все права</span>}</td>;
        })}</tr></tfoot>
      </table>
    </div>
    {message.error && <p className="message error" role="alert">{message.error}</p>}
    {message.success && <p className="message" role="status">{message.success}</p>}
  </>;
}
