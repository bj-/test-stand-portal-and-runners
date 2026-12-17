import { Navigate, NavLink, Outlet, useLocation, useParams } from "react-router-dom";
import { canReadProjects, type Me } from "./api";

const SETTINGS_SECTIONS = [
  { id: "users", label: "Пользователи", roles: ["admin"] },
  { id: "updates", label: "Обновления", roles: ["admin"] },
  { id: "scheduler", label: "Планировщик", roles: ["admin"] },
  { id: "registrations", label: "Заявки", roles: ["admin", "tester"] },
] as const;

type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

export function visibleSettingsSections(me: Me): SettingsSection[] {
  return me.is_guest ? [] : SETTINGS_SECTIONS.filter(({ roles }) => roles.some((role) => role === me.role));
}

export function PortalHeader({ me, hasSettings, signOut }: { me: Me; hasSettings: boolean; signOut: () => void }) {
  return (
    <header className="top">
      <NavLink to="/" end className="brand" title="Обзор">Test Portal</NavLink>
      <nav className="top-sections" aria-label="Основные разделы">
        {canReadProjects(me) && <NavLink to="/projects">Проекты</NavLink>}
        {canReadProjects(me) && <NavLink to="/tests">Тесты</NavLink>}
        <NavLink to="/runs">Прогоны</NavLink>
        <NavLink to="/summaries">Сводки</NavLink>
        <NavLink to="/stands">Стенды</NavLink>
        <NavLink to="/test-system">Test System</NavLink>
        {!me.is_guest && me.role === "admin" && <NavLink to="/infrastructure">Инфраструктура</NavLink>}
        <NavLink to="/jobs">Задачи</NavLink>
        <NavLink to="/bugs">Баги</NavLink>
        <NavLink to="/stats">Статистика</NavLink>
      </nav>
      <div className="top-actions">
        <div className="who">
          {me.is_guest ? <><NavLink to="/register">Регистрация</NavLink><NavLink to="/login">Войти</NavLink></> : <>
            <NavLink to="/profile">{me.name}</NavLink>
            <button className="link" onClick={signOut}>Выйти</button>
          </>}
        </div>
        <nav className="top-tools" aria-label="Справка и настройки">
          <NavLink to="/help" className="top-icon" aria-label="Справка" title="Справка">
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false" fill="none"
              stroke="currentColor" strokeWidth="1.7" strokeLinecap="round">
              <circle cx="12" cy="12" r="9" />
              <path d="M9.1 8.8a3 3 0 1 1 4.3 2.7c-1 .5-1.4 1.1-1.4 2.2M12 17h.01" />
            </svg>
          </NavLink>
          {hasSettings && (
            <NavLink to="/settings" className="top-icon" aria-label="Настройки" title="Настройки">
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false" fill="none"
                stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round">
                <path d="M10 3h4l.6 2.4 1.5.9 2.4-.7 2 3.4-1.8 1.8v2.4l1.8 1.8-2 3.4-2.4-.7-1.5.9-.6 2.4h-4l-.6-2.4-1.5-.9-2.4.7-2-3.4 1.8-1.8v-2.4L3.5 9l2-3.4 2.4.7 1.5-.9z" />
                <circle cx="12" cy="12" r="3" />
              </svg>
            </NavLink>
          )}
        </nav>
      </div>
    </header>
  );
}

export function SettingsLayout({ sections }: { sections: SettingsSection[] }) {
  return (
    <>
      <nav className="settings-tabs" aria-label="Разделы настроек">
        {sections.map(({ id, label }) => <NavLink key={id} to={id}>{label}</NavLink>)}
      </nav>
      <Outlet />
    </>
  );
}

// Старые прямые ссылки продолжают открывать тот же раздел, включая параметры и якорь.
export function SettingsRedirect({ pathname }: { pathname: string }) {
  const { search, hash } = useLocation();
  return <Navigate to={{ pathname, search, hash }} replace />;
}

export function UserSettingsRedirect() {
  const { login = "" } = useParams();
  return <SettingsRedirect pathname={`/settings/users/card/${encodeURIComponent(login)}`} />;
}
