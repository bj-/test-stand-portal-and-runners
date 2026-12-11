import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, getJson, sendJson, type Me } from "./api";
import { Loaded, useLoad } from "./common";
import { canRunProjectScript, environmentTargets, frameProfileCommand, parseEnvironmentData, type FrameTargetChoice } from "./script-policy";

export type Script = { id: string; title: string; description: string; can_run: boolean; can_download: boolean; has_launch: boolean; has_archive: boolean; has_preview?: boolean; frame_profiles?: boolean };
type Environment = { id: string; title: string; target_urls: string[]; stand_id: string | null; data: Record<string, unknown>; available: boolean; can_destructive: boolean; reason: string | null };
type Catalog = { destructive: "none" | "mixed" | "only"; targets: { url: string }[]; destructive_targets: string[];
  stands: { id: string; title: string; target_urls: string[]; destructive_targets: string[] }[];
  environments: Environment[]; can_manage: boolean; requires_environment: boolean };
type LaunchSession = { id: string; schema_version: 1; environment: Pick<Environment, "id" | "title" | "target_urls" | "stand_id" | "data"> | null; destructive: boolean; builtin?: string };
type DialogChoice = FrameTargetChoice & { canDestroy: boolean };
type FrameDialog =
  | { kind: "create"; sessionId: string; title: string; copy: boolean; choices: DialogChoice[];
      standId: string | null; data: Record<string, unknown>; allowMode: boolean }
  | { kind: "mode"; sessionId: string; profile: Environment; enabled: boolean };
const enc = encodeURIComponent;
const errorText = (error: unknown) => error instanceof Error ? error.message : "Не удалось выполнить запрос";
const restartMessage = "Сессия завершена или недоступна. Нажмите «Запустить», чтобы создать новую сессию.";

export function ScriptLaunchPanel({ project, script, me }: { project: string; script: Script; me: Me }) {
  const allowed = canRunProjectScript(me, script);
  const api = `/api/projects/${enc(project)}/scripts/${enc(script.id)}`;
  return <><h2>{script.title}</h2><p className="project-description">{script.description}</p>{allowed
    ? <LaunchControls key={`${project}/${script.id}`} api={api} script={script} />
    : script.has_preview
      ? <iframe className="project-script-frame" title={`Просмотр скрипта: ${script.title}`} src={`${api}/preview`} sandbox="" />
    : <section className="project-panel"><button className="primary" disabled>Запустить</button><p className="sub">{!script.has_launch ? "Файлы запуска скрипта недоступны." : me.is_guest ? "Гость может просматривать скрипты. Для запуска войдите с правом создания прогонов." : me.role === "viewer" ? "Наблюдатель может просматривать скрипты. Запуск доступен другим ролям с правом создания прогонов." : "Для запуска нужны права на создание прогонов."}</p></section>}</>;
}

function LaunchControls({ api, script }: { api: string; script: Script }) {
  const state = useLoad(() => getJson<Catalog>(`${api}/environments`), [api]);
  return <Loaded state={state}>{(catalog) => <LaunchForm api={api} script={script} initialCatalog={catalog} />}</Loaded>;
}

function LaunchForm({ api, script, initialCatalog }: { api: string; script: Script; initialCatalog: Catalog }) {
  const [catalog, setCatalog] = useState(initialCatalog);
  const [environmentId, setEnvironmentId] = useState("");
  const [destructive, setDestructive] = useState(false);
  const [session, setSession] = useState<LaunchSession | null>(null);
  const activeSession = useRef<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [closed, setClosed] = useState(false);
  const [error, setError] = useState("");
  const [editor, setEditor] = useState<Environment | "new" | null>(null);
  const [dialog, setDialog] = useState<FrameDialog | null>(null);
  const [deleting, setDeleting] = useState(false);
  const version = useRef(0);
  const managingFrame = useRef(false);
  // There must be a way to make the first profile before a collection that
  // requires one (or offers exclusively destructive checks) can even open.
  const frameProfiles = !!script.frame_profiles && !catalog.requires_environment && catalog.destructive !== "only";
  const restartHint = frameProfiles ? "Сессия завершена или недоступна. Откройте скрипт заново." : restartMessage;
  const selected = catalog.environments.find((item) => item.id === environmentId);
  const canDestroy = !!selected?.available && selected.can_destructive;
  const destructiveReason = !selected ? "Для разрушающих проверок выберите личный профиль окружения."
    : !canDestroy ? selected.reason || "Нужна разрешенная цель и права владельца стенда, тестировщика или администратора."
    : "Разрушающие проверки могут изменять и удалять данные выбранного окружения.";
  const blocked = environmentId && !selected ? "Профиль больше недоступен. Выберите окружение заново."
    : selected && !selected.available ? selected.reason || "Профиль недоступен."
    : !selected && catalog.requires_environment ? "Выберите или создайте профиль для управляемого стенда."
    : catalog.destructive === "only" && (!destructive || !canDestroy) ? "Этот скрипт содержит только разрушающие проверки. Выберите разрешенный профиль и явно включите их запуск." : "";
  const dropSession = useCallback((id: string) => {
    void sendJson(`${api}/sessions/${enc(id)}`, "DELETE", {}).catch(() => undefined);
  }, [api]);
  const closeSession = useCallback(() => {
    const id = activeSession.current; activeSession.current = null;
    if (id) dropSession(id);
  }, [dropSession]);
  function clearSession() { version.current++; closeSession(); setSession(null); setStarting(false); setError(""); setDialog(null); }
  useEffect(() => () => { version.current++; closeSession(); }, [closeSession]);
  function remember(item: Environment) {
    setCatalog((current) => ({ ...current, environments: [
      ...current.environments.filter(({ id }) => id !== item.id), item,
    ].sort((a, b) => a.title.localeCompare(b.title, "ru")) }));
  }
  function forget(id: string) {
    setCatalog((current) => ({ ...current, environments: current.environments.filter((item) => item.id !== id) }));
  }
  const openSession = useCallback(async (id: string | null, dangerous: boolean, builtin?: string) => {
    const current = ++version.current;
    setStarting(true);
    setError("");
    try {
      const next = await sendJson<LaunchSession>(`${api}/sessions`, "POST", { environment_id: id, destructive: dangerous });
      if (!next.id || typeof next.id !== "string" || next.schema_version !== 1) throw new Error("Сервер не вернул корректные параметры сессии.");
      if (current !== version.current) { dropSession(next.id); return; }
      closeSession();
      activeSession.current = next.id;
      setEnvironmentId(id ?? "");
      setDestructive(next.destructive);
      setClosed(false);
      setSession({ ...next, builtin });
    } finally { if (current === version.current) setStarting(false); }
  }, [api, closeSession, dropSession]);
  useEffect(() => {
    if (!frameProfiles) return;
    let active = true;
    // Defer to the next microtask so StrictMode's discarded mount does not
    // allocate a session. Opening the frame never sends a test request.
    queueMicrotask(() => {
      if (active) void openSession(null, false).catch((failure: unknown) => {
        if (active) setError(errorText(failure));
      });
    });
    return () => { active = false; };
  }, [frameProfiles, openSession]);
  async function start() {
    if (starting || (!frameProfiles && (blocked || (destructive && !canDestroy)))) return;
    try {
      await openSession(frameProfiles ? (selected?.available ? selected.id : null) : selected?.id ?? null,
                        !frameProfiles && destructive);
    }
    catch (failure) { setError(errorText(failure)); }
  }
  async function remove() {
    if (!selected || deleting) return;
    clearSession(); setDeleting(true);
    try { await sendJson(`${api}/environments/${enc(selected.id)}`, "DELETE"); forget(selected.id); setEnvironmentId(""); setDestructive(false); }
    catch (failure) { setError(errorText(failure)); }
    finally { setDeleting(false); }
  }
  async function frameProfile(raw: unknown, sessionId: string) {
    if (!frameProfiles || !session || sessionId !== activeSession.current) throw new Error("Управление окружениями скрипта недоступно.");
    const command = frameProfileCommand(raw);
    if (command.op === "list") return { can_manage: catalog.can_manage, profiles: catalog.environments.map(({ id, title, available }) => ({ id, title, available })) };
    if (!catalog.can_manage) throw new Error("Для сохранения окружений нужна браузерная сессия.");
    if (managingFrame.current || starting || dialog) throw new Error("Дождитесь завершения операции с окружением.");
    const current = session.environment;
    // A collection may open the portal's dialog, but it cannot opt in to
    // destructive operations via a message. Only the dialog's submit does that.
    if (command.op === "prepare") {
      const standId = current?.stand_id ?? null;
      const allowed = environmentTargets(catalog, standId ?? "");
      const stand = catalog.stands.find(({ id }) => id === standId);
      const dangerous = standId ? stand?.destructive_targets ?? [] : catalog.destructive_targets ?? [];
      const choices = command.choices.filter(({ target_urls }) =>
        !!target_urls.length === !!allowed.length && (!standId || target_urls.length > 0)
        && target_urls.length === new Set(target_urls).size && target_urls.every((url) => allowed.includes(url))
      ).map((choice) => ({ ...choice, canDestroy: choice.target_urls.some((url) => dangerous.includes(url)) }));
      if (!choices.length) throw new Error("В скрипте нет доступного окружения для нового профиля.");
      setDialog({ kind: "create", sessionId, title: command.title, copy: command.copy, choices, standId,
        data: command.data, allowMode: catalog.destructive !== "none" });
      return { ok: true };
    }
    if (command.op === "mode") {
      const profile = catalog.environments.find((item) => item.id === current?.id && item.available);
      if (!profile || catalog.destructive === "none") throw new Error("Сначала выберите сохраненное окружение.");
      setDialog({ kind: "mode", sessionId, profile, enabled: session.destructive });
      return { ok: true };
    }
    managingFrame.current = true;
    try {
      let id: string | null;
      let builtin: string | undefined;
      if (command.op === "select") {
        if (command.id && !catalog.environments.some((profile) => profile.id === command.id && profile.available)) {
          throw new Error("Выбранное окружение недоступно.");
        }
        id = command.id;
        builtin = command.builtin;
      } else if (command.op === "create") {
        // The API rechecks the targets. A copy keeps its stand binding, it
        // cannot claim a different stand or select a destructive mode.
        const item = await sendJson<Environment>(`${api}/environments`, "POST", {
          title: command.title, data: command.data, target_urls: command.target_urls, stand_id: current?.stand_id ?? null,
        });
        remember(item);
        id = item.id;
      } else {
        if (!current) throw new Error("Сначала выберите сохраненное окружение.");
        const path = `${api}/environments/${enc(current.id)}`;
        if (command.op === "update") {
          const item = await sendJson<Environment>(path, "PUT", {
            title: current.title, target_urls: current.target_urls, stand_id: current.stand_id, data: command.data,
          });
          remember(item);
          id = item.id;
        } else {
          await sendJson(path, "DELETE");
          forget(current.id);
          id = null;
        }
      }
      if (sessionId === activeSession.current) {
        try { await openSession(id, false, builtin); }
        catch {
          // Saving can have succeeded independently of starting a new lease.
          clearSession();
          setEnvironmentId(id ?? "");
          setDestructive(false);
          setError("Не удалось открыть окружение. Нажмите «Запустить».");
        }
      }
      return { ok: true };
    } finally { managingFrame.current = false; }
  }
  async function submitFrameDialog(title: string, choice: number, dangerous: boolean) {
    if (!dialog || dialog.sessionId !== activeSession.current) throw new Error("Сессия изменилась. Откройте настройки заново.");
    if (dialog.kind === "mode") {
      if (dangerous && !dialog.profile.can_destructive) throw new Error("Этой роли нельзя включить разрушающие проверки.");
      if (dangerous !== dialog.enabled) await openSession(dialog.profile.id, dangerous);
      setDialog(null);
      return;
    }
    const target = dialog.choices[choice];
    if (!target || (dangerous && !target.canDestroy)) throw new Error("Цель или режим недоступны.");
    const item = await sendJson<Environment>(`${api}/environments`, "POST", {
      title, target_urls: target.target_urls, stand_id: dialog.standId, data: dialog.data,
    });
    remember(item);
    setDialog(null);
    if (dialog.sessionId !== activeSession.current) return;
    try {
      await openSession(item.id, dangerous && item.can_destructive);
      if (dangerous && !item.can_destructive) setError("Профиль создан. Право на разрушающий режим изменилось, запущен обычный режим.");
    } catch (failure) {
      clearSession();
      setEnvironmentId(item.id);
      setDestructive(false);
      setError(`Профиль сохранен. ${errorText(failure)}`);
    }
  }
  return <>
    {frameProfiles ? <div className="links project-script-controls">
      {session ? <button type="button" className="secondary" disabled={starting} onClick={() => { clearSession(); setClosed(true); }}>Завершить сессию</button>
        : starting || (!closed && !error) ? <p className="sub" role="status">Открываем скрипт…</p>
        : <button type="button" className="primary" onClick={() => void start()}>{error ? "Повторить" : "Открыть снова"}</button>}
      {error && <p className="message error" role="alert">{error}</p>}
    </div> : <section className="project-panel form">
      <label>Окружение<select value={environmentId} disabled={starting || deleting} onChange={(event) => { clearSession(); setEnvironmentId(event.target.value); setDestructive(false); }}>
        <option value="">{catalog.requires_environment ? "Выберите личный профиль" : "Встроенное окружение скрипта"}</option>
        {catalog.environments.map((item) => <option key={item.id} value={item.id}>{item.title}{item.available ? "" : " (недоступно)"}</option>)}
      </select></label>
      <p className="sub">Личные профили хранятся в базе портала и доступны только вам.{!catalog.requires_environment && " Профиль необязателен для обычного запуска."}</p>
      {selected && <p className="sub">{selected.target_urls.length ? selected.target_urls.join(", ") : "Без сетевых целей"}{selected.reason && ` · ${selected.reason}`}</p>}
      {catalog.can_manage && <div className="links"><button type="button" className="secondary" disabled={starting || deleting} onClick={() => { clearSession(); setEditor("new"); }}>Создать профиль</button>{selected && <><button type="button" className="secondary" disabled={starting || deleting} onClick={() => { clearSession(); setEditor(selected); }}>Изменить профиль</button><button type="button" className="secondary danger" disabled={starting || deleting} onClick={() => void remove()}>Удалить профиль</button></>}</div>}
      {catalog.destructive !== "none" && <div><label className="check"><input type="checkbox" checked={destructive} disabled={!canDestroy || starting || deleting} onChange={(event) => { clearSession(); setDestructive(event.target.checked); }} />Включить разрушающие проверки</label><p className="sub">{destructiveReason}</p></div>}
      {blocked && <p className="message">{blocked}</p>}
      <button type="button" className="primary" disabled={!!blocked || starting || deleting || !!editor} onClick={() => void start()}>{starting ? "Подготовка…" : "Запустить"}</button>
      {session && <button type="button" className="secondary" onClick={clearSession}>Завершить сессию</button>}
      {error && <p className="message error" role="alert">{error}</p>}
    </section>}
    {editor && <EnvironmentEditor key={editor === "new" ? "new" : editor.id} api={api} catalog={catalog} initial={editor === "new" ? undefined : editor} close={() => setEditor(null)} saved={(item) => { clearSession(); remember(item); setEnvironmentId(item.id); setDestructive(false); setEditor(null); }} />}
    {session && <ScriptFrame key={session.id} api={api} script={script} session={session} frameProfile={frameProfiles ? frameProfile : undefined} restartHint={restartHint} expired={() => { clearSession(); setError(restartHint); }} />}
    {dialog && <ScriptProfileDialog model={dialog} close={() => setDialog(null)} save={submitFrameDialog} />}
  </>;
}

function ScriptProfileDialog({ model, close, save }: {
  model: FrameDialog; close: () => void; save: (title: string, choice: number, destructive: boolean) => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [title, setTitle] = useState(model.kind === "create" ? model.title : "");
  const [choice, setChoice] = useState(0);
  const [destructive, setDestructive] = useState(model.kind === "mode" && model.enabled);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const canDestroy = model.kind === "mode" ? model.profile.can_destructive : model.choices[choice].canDestroy;
  const allowMode = model.kind === "mode" || model.allowMode;
  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || (model.kind === "create" && !title.trim())) return;
    setBusy(true);
    setError("");
    try { await save(title.trim(), choice, destructive); }
    catch (failure) { setError(errorText(failure)); }
    finally { setBusy(false); }
  }
  return <dialog className="script-profile-dialog" ref={dialog} aria-labelledby="script-profile-dialog-title"
    onCancel={(event) => { event.preventDefault(); if (!busy) close(); }}>
    <form className="form" onSubmit={submit}>
      <h3 id="script-profile-dialog-title">{model.kind === "mode" ? "Режим проверок" : model.copy ? "Копия окружения" : "Новое окружение"}</h3>
      {model.kind === "create" ? <>
        <label>Название<input autoFocus required maxLength={160} value={title} disabled={busy} onChange={(event) => setTitle(event.target.value)} /></label>
        <label>Окружение<select value={choice} disabled={busy} onChange={(event) => { setChoice(Number(event.target.value)); setDestructive(false); }}>
          {model.choices.map((item, index) => <option key={index} value={index}>{item.title}</option>)}
        </select></label>
        {model.copy && <p className="sub">Пароли, ключи и токены в копию не записываются.</p>}
      </> : <p>{model.profile.title}</p>}
      {allowMode && <div><label className="check"><input type="checkbox" checked={destructive} disabled={busy || (!canDestroy && !destructive)}
        onChange={(event) => setDestructive(event.target.checked)} />Включить разрушающие проверки</label>
        <p className="sub">{canDestroy ? "Разрешение действует только в этой сессии. Проверки могут изменить данные окружения."
          : "Нужна разрешенная цель и права владельца стенда, тестировщика или администратора."}</p></div>}
      <p className="sub">При смене окружения или режима результаты в открытом скрипте сбросятся.</p>
      {error && <p className="message error" role="alert">{error}</p>}
      <div className="links"><button type="button" className="secondary" disabled={busy} onClick={close}>Отмена</button>
        <button className="primary" disabled={busy}>{model.kind === "mode" ? "Применить" : "Создать"}</button></div>
    </form>
  </dialog>;
}

function EnvironmentEditor({ api, catalog, initial, close, saved }: { api: string; catalog: Catalog; initial?: Environment; close: () => void; saved: (item: Environment) => void }) {
  const [title, setTitle] = useState(initial?.title ?? "");
  const [standId, setStandId] = useState(initial?.stand_id ?? "");
  const [targets, setTargets] = useState(initial?.target_urls ?? []);
  const [json, setJson] = useState(JSON.stringify(initial?.data ?? {}, null, 2));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const stand = catalog.stands.find((item) => item.id === standId);
  const allowedTargets = environmentTargets(catalog, standId);
  async function submit(event: FormEvent) {
    event.preventDefault(); if (saving) return;
    try {
      const data = parseEnvironmentData(json);
      if (!title.trim()) throw new Error("Введите название профиля.");
      if (standId && !stand) throw new Error("Выберите доступный стенд.");
      if (targets.some((url) => !allowedTargets.includes(url))) throw new Error("Выберите только цели, объявленные для этого скрипта и стенда.");
      if ((catalog.requires_environment || allowedTargets.length > 0) && !targets.length) throw new Error("Выберите хотя бы одну сетевую цель.");
      setSaving(true); setError("");
      const item = await sendJson<Environment>(`${api}/environments${initial ? `/${enc(initial.id)}` : ""}`, initial ? "PUT" : "POST", { title: title.trim(), target_urls: targets, stand_id: standId || null, data });
      saved(item);
    } catch (failure) { setError(errorText(failure)); }
    finally { setSaving(false); }
  }
  return <form className="project-panel form project-environment-form" onSubmit={submit}><h3>{initial ? "Изменение личного профиля" : "Новый личный профиль"}</h3><fieldset disabled={saving}>
    <label>Название<input required maxLength={160} value={title} onChange={(event) => setTitle(event.target.value)} /></label>
    <label>Стенд<select value={standId} onChange={(event) => { const id = event.target.value; setStandId(id); setTargets((current) => current.filter((url) => environmentTargets(catalog, id).includes(url))); }}><option value="">Без привязки к стенду</option>{standId && !stand && <option value={standId}>Недоступный стенд</option>}{catalog.stands.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
    <div><p>Сетевые цели</p>{allowedTargets.length ? allowedTargets.map((url) => <label className="check project-target" key={url}><input type="checkbox" checked={targets.includes(url)} onChange={(event) => setTargets((current) => event.target.checked ? [...current, url] : current.filter((item) => item !== url))} />{url}</label>) : <p className="sub">{catalog.requires_environment ? "Выберите управляемый стенд с доступными целями." : "Для этого скрипта сетевые цели не нужны."}</p>}</div>
    {targets.filter((url) => !allowedTargets.includes(url)).map((url) => <label className="check project-target" key={url}><input type="checkbox" checked onChange={() => setTargets((current) => current.filter((item) => item !== url))} />{url} (больше недоступна, снимите выбор)</label>)}
    <label>Параметры скрипта (JSON)<textarea rows={10} spellCheck={false} value={json} onChange={(event) => setJson(event.target.value)} /></label>
    <p className="sub">Произвольный JSON-объект с параметрами скрипта. Не сохраняйте реальные пароли и токены. Сетевые адреса задавайте только выбором объявленных целей выше.</p>
    </fieldset>{error && <p className="message error" role="alert">{error}</p>}<div className="links"><button className="primary" disabled={saving}>{saving ? "Сохранение…" : "Сохранить профиль"}</button><button type="button" className="secondary" disabled={saving} onClick={close}>Отмена</button></div></form>;
}

function ScriptFrame({ api, script, session, expired, frameProfile, restartHint }: {
  api: string; script: Script; session: LaunchSession; expired: () => void; restartHint: string;
  frameProfile?: (raw: unknown, sessionId: string) => Promise<unknown>;
}) {
  const iframe = useRef<HTMLIFrameElement>(null);
  const onExpired = useRef(expired); onExpired.current = expired;
  const onProfile = useRef(frameProfile); onProfile.current = frameProfile;
  useLayoutEffect(() => {
    let active = true;
    let sessionExpired = false;
    const onMessage = (event: MessageEvent) => {
      const source = iframe.current?.contentWindow;
      if (!source || event.source !== source || event.origin !== "null") return;
      const request: unknown = event.data;
      if (!request || typeof request !== "object") return;
      const message = request as Record<string, unknown>;
      if (message.type !== "portal-script-request" || typeof message.id !== "string"
          || (message.action !== "send" && message.action !== "reset" && message.action !== "environment" && message.action !== "profile")) return;
      const reply = (result: { data?: unknown; error?: string }) => { if (active) source.postMessage({ type: "portal-script-response", id: message.id, ...result }, "*"); };
      if (sessionExpired) { reply({ error: restartHint }); return; }
      if (message.action === "environment") {
        reply({ data: { schema_version: session.schema_version, environment: session.environment, destructive: session.destructive, builtin: session.builtin } }); return;
      }
      if (message.action === "profile") {
        if (!onProfile.current) { reply({ error: "Управляйте окружениями на странице запуска." }); return; }
        void onProfile.current(message.data, session.id).then((data) => reply({ data })).catch((failure: unknown) => reply({ error: errorText(failure) }));
        return;
      }
      void sendJson(`${api}/sessions/${enc(session.id)}/${message.action}`, "POST", message.data)
        .then((data) => reply({ data }))
        .catch((failure: unknown) => {
          if (!active) return;
          if (failure instanceof ApiError && [404, 409].includes(failure.status)) { sessionExpired = true; reply({ error: restartHint }); onExpired.current(); }
          else reply({ error: errorText(failure) });
        });
    };
    window.addEventListener("message", onMessage);
    return () => { active = false; window.removeEventListener("message", onMessage); };
  }, [api, session, restartHint]);
  return <iframe ref={iframe} className="project-script-frame" title={`Тестовый скрипт: ${script.title}`} src={`${api}/launch`} sandbox="allow-scripts allow-downloads allow-modals" />;
}
