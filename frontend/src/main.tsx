import { StrictMode, useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Navigate, Outlet, Route, Routes, useNavigate } from "react-router-dom";
import { ApiError, canReadProjects, getJson, permits, sendJson, type Me } from "./api";
import { ChangePassword, LoginPage, PasswordSuggestion, ProfilePage, UserCardPage, UsersPage } from "./access";
import { DashboardPage, HelpPageView } from "./dashboard";
import { HelpCenter } from "./helpcenter";
import { CasePage } from "./cases";
import { BatchPage, JobPage, JobsPage, StartPage } from "./jobs";
import { LegacyStandPage, SeedPage, StandsPage } from "./stands";
import { StandCreatePage } from "./stand-create";
import { StandCatalogPage, StandProjectCreatePage } from "./stand-catalog";
import { StandDetailPage } from "./stand-detail";
import { applyTheme } from "./confirm";
import { BugPage, BugsPage, RunPage, RunsPage, StatsPage } from "./pages";
import { ProjectSummariesPage, ProjectSummaryPage } from "./project-summaries";
import { ProjectsRoutes } from "./projects";
import { TestSystemPage } from "./test-system";
import { InfrastructurePage } from "./infrastructure";
import { UpdatesPage } from "./updates";
import { RegisterPage, RegistrationsPage } from "./registration";
import { RoleSettingsPage } from "./role-settings";
import { SchedulerPage } from "./scheduler";
import { PortalHeader, SettingsLayout, SettingsRedirect, UserSettingsRedirect, visibleSettingsSections } from "./navigation";
import "./style.css";

function App() {
  const [me, setMe] = useState<Me | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const refreshing = useRef(false);
  const navigate = useNavigate();
  const refresh = useCallback(() => {
    if (refreshing.current) return;
    refreshing.current = true;
    setMe(undefined);
    setError(null);
    getJson<Me>("/api/auth/me")
      .then((value) => {
        applyTheme(value.theme);
        setMe(value);
      })
      .catch((e: Error) => setError(e.message))
      .finally(() => { refreshing.current = false; });
  }, []);

  useEffect(refresh, [refresh]);
  useEffect(() => {
    const signedOut = () => {
      if (me && !me.is_guest) refresh();
    };
    window.addEventListener("portal:signed-out", signedOut);
    return () => window.removeEventListener("portal:signed-out", signedOut);
  }, [me, refresh]);

  if (me === undefined && error) return <div className="message error" role="alert">
    <p>Не удалось загрузить портал: {error}</p>
    <button onClick={refresh}>Повторить</button>
  </div>;
  if (me === undefined) return <p className="message">Загрузка…</p>;
  if (me.must_change_password) return <ChangePassword onDone={refresh} forced />;

  const canRun = permits(me, "run.create");
  const canViewTestData = permits(me, "test_data.read");
  const settingsSections = visibleSettingsSections(me);
  const canOpen = (id: (typeof settingsSections)[number]["id"]) => settingsSections.some((section) => section.id === id);
  const denied = me.is_guest
    ? <p className="message">Для этой страницы нужно <Link to="/login">войти</Link>.</p>
    : <p className="message">Недостаточно прав для этой страницы.</p>;
  const signedIn = (value: Me) => {
    applyTheme(value.theme);
    setMe(value);
    setError(null);
    navigate("/", { replace: true });
  };
  const signOut = () => {
    setError(null);
    sendJson("/api/auth/logout", "POST")
      .then(() => { navigate("/", { replace: true }); refresh(); })
      .catch((e: Error) => {
        if (e instanceof ApiError && e.status === 401) {
          navigate("/", { replace: true });
          refresh();
        } else setError(e.message);
      });
  };
  return (
    <>
      <PortalHeader me={me} hasSettings={settingsSections.length > 0} signOut={signOut} />
      <main>
        {error && <p className="message error" role="alert">{error}</p>}
        {!me.is_guest && me.password_change_suggested && (
          <PasswordSuggestion key={me.name} onDismiss={() => setMe((current) =>
            current && !current.is_guest && current.name === me.name ? { ...current, password_change_suggested: false } : current
          )} />
        )}
        <Routes>
          <Route path="/login" element={me.is_guest ? <LoginPage onDone={signedIn} /> : <Navigate to="/" replace />} />
          <Route path="/register" element={me.is_guest ? <RegisterPage /> : <Navigate to="/" replace />} />
          <Route path="/" element={<DashboardPage key={me.is_guest ? "guest" : me.name} canRun={canRun} infrastructureAdmin={!me.is_guest && me.role === "admin"} />} />
          <Route path="/infrastructure" element={!me.is_guest && me.role === "admin" ? <InfrastructurePage /> : denied} />
          <Route path="/tests" element={canReadProjects(me) ? <CasePage key={me.name} me={me} /> : denied} />
          <Route path="/runs" element={<RunsPage canRun={canRun} />} />
          <Route path="/runs/:id" element={<RunPage />} />
          <Route path="/summaries" element={<ProjectSummariesPage />} />
          <Route path="/summaries/:project/:id" element={<ProjectSummaryPage />} />
          <Route path="/test-system" element={<TestSystemPage canEdit={!me.is_guest && me.role === "admin"} />} />
          <Route path="/projects/*" element={canReadProjects(me) ? <ProjectsRoutes key={me.name} me={me} /> : denied} />
          <Route path="/help" element={<HelpCenter />} />
          <Route path="/help/:slug" element={<HelpPageView />} />
          <Route path="/stands" element={<StandsPage key={me.is_guest ? "guest" : me.name} me={me} storageScope={me.is_guest ? "guest" : `user:${me.name}`} />} />
          <Route path="/stands/new" element={permits(me, "stand.create") ? <StandCreatePage key={me.name} me={me} /> : denied} />
          <Route path="/stands/projects/new" element={!me.is_guest && me.role === "admin" ? <StandProjectCreatePage /> : denied} />
          <Route path="/stands/catalog/:project" element={!me.is_guest && me.role === "admin" ? <StandCatalogPage /> : denied} />
          <Route path="/stands/:project/:id" element={!me.is_guest && ["admin", "tester", "developer", "viewer"].includes(me.role) ? <StandDetailPage key={me.name} me={me} /> : denied} />
          <Route path="/stands/:project/:name/status" element={!me.is_guest ? <LegacyStandPage key={me.name} me={me} /> : denied} />
          <Route path="/stands/:project/:name/seed" element={canViewTestData ? <SeedPage /> : denied} />
          <Route path="/jobs" element={<JobsPage canRun={canRun} />} />
          <Route path="/batches/:id" element={<BatchPage />} />
          <Route path="/jobs/:id" element={<JobPage me={me} />} />
          <Route path="/start" element={canRun ? <StartPage canDestroy={permits(me, "run.destructive")} /> : denied} />
          <Route path="/bugs" element={<BugsPage />} />
          <Route path="/bugs/:id" element={<BugPage />} />
          <Route path="/stats" element={<StatsPage />} />
          <Route path="/password" element={me.is_guest ? denied : <ChangePassword onDone={refresh} />} />
          <Route path="/profile" element={me.is_guest ? denied : <ProfilePage onPasswordChanged={refresh} />} />
          <Route path="/settings" element={settingsSections.length ? <SettingsLayout sections={settingsSections} /> : denied}>
            <Route index element={settingsSections.length ? <Navigate to={settingsSections[0].id} replace /> : denied} />
            <Route path="users" element={canOpen("users") ? <Outlet /> : denied}>
              <Route index element={<UsersPage />} />
              <Route path="card/:login" element={<UserCardPage me={me.name} />} />
              <Route path="roles" element={<RoleSettingsPage />} />
            </Route>
            <Route path="updates" element={canOpen("updates") ? <UpdatesPage /> : denied} />
            <Route path="scheduler" element={canOpen("scheduler") ? <SchedulerPage /> : denied} />
            <Route path="registrations" element={canOpen("registrations") ? <RegistrationsPage /> : denied} />
          </Route>
          <Route path="/users" element={<SettingsRedirect pathname="/settings/users" />} />
          <Route path="/users/:login" element={<UserSettingsRedirect />} />
          <Route path="/admin/role-permissions" element={<SettingsRedirect pathname="/settings/users/roles" />} />
          <Route path="/admin/updates" element={<SettingsRedirect pathname="/settings/updates" />} />
          <Route path="/registrations" element={<SettingsRedirect pathname="/settings/registrations" />} />
          <Route path="*" element={<p className="message">Страница не найдена</p>} />
        </Routes>
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {/* Фильтры управляются адресом. Следующий ввод должен видеть предыдущий выбор. */}
    <BrowserRouter useTransitions={false}><App /></BrowserRouter>
  </StrictMode>,
);
