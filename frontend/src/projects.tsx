import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, NavLink, Outlet, Route, Routes, useNavigate, useOutletContext, useParams } from "react-router-dom";
import { ApiError, getJson, permits, sendJson, type Me, type Project } from "./api";
import { Loaded, Markdown, useLoad } from "./common";
import { documentStatus } from "./document-status";
import "./projects.css";

type ProjectDetail = Project & { description: string; documents_origin?: "repository" };
type ProjectContext = { refreshProject: () => void; repositoryDocuments: boolean };
type Document = { id: string; title: string; source_url: string; markdown: string; origin?: "repository" | "manual"; source_id?: string; kind?: string; version?: string; status?: string; path?: string; commit?: string; available?: boolean };
type Stage = { id: string; title: string; description: string; position: number; document_ids: string[] };
type Script = { id: string; title: string; description: string; can_run: boolean; can_download: boolean };
const enc = encodeURIComponent;
const base = (project: string) => `/api/projects/${enc(project)}`;
const page = (project: string) => `/projects/${enc(project)}`;
const errorText = (error: unknown) => error instanceof Error ? error.message : "Не удалось выполнить запрос";
const safeSource = (url: string) => /^https?:\/\//i.test(url) ? url : undefined;
function useProject() { return useParams().project ?? ""; }
function useRepositoryDocuments() { return useOutletContext<ProjectContext>().repositoryDocuments; }
const kindLabel = (kind?: string) => ({ chtz: "ЧТЗ", pmi: "ПМИ", specification: "Спецификация" }[kind?.toLowerCase() ?? ""] ?? kind ?? "Документы");
const documentLabel = (document: Document) => [document.kind && kindLabel(document.kind), document.title, document.version && `версия ${document.version}`].filter(Boolean).join(" · ");
const documentRequest = <T,>(url: string) => getJson<T>(url).catch((failure: unknown) => {
  if (failure instanceof ApiError && failure.status === 503) throw new Error("Репозиторий документации временно недоступен. Проверьте подключение и настройку реестра источников или повторите загрузку позже.");
  throw failure;
});

function RepositoryNotice() {
  return <p className="project-repository-notice">Документация подключена из Git. Правки вносятся в репозитории.</p>;
}

function DocumentMetadata({ document, detail = false }: { document: Document; detail?: boolean }) {
  const status = documentStatus(document.status);
  return <><div className="project-document-meta">
    {document.kind && <span className="tag">{kindLabel(document.kind)}</span>}
    {document.version && <span>Версия {document.version}</span>}
    <span className="project-doc-badge" data-doc-tone={status.tone}>{status.label}</span>
    {status.note && <span className="sub">{status.note}</span>}
    {document.origin === "manual" && <span className="sub">Добавлен вручную</span>}
  </div>{detail && <dl className="project-document-details">
    {document.source_id && <><dt>Источник в реестре</dt><dd>{document.source_id}</dd></>}
    {document.path && <><dt>Путь в репозитории</dt><dd><code>{document.path}</code></dd></>}
    {document.commit && <><dt>Коммит</dt><dd><code>{document.commit}</code></dd></>}
  </dl>}</>;
}

function DocumentCard({ project, document }: { project: string; document: Document }) {
  const status = documentStatus(document.status);
  const source = safeSource(document.source_url);
  const type = document.kind ? kindLabel(document.kind) : "Документ";
  return <li className="project-doc-card" data-doc-tone={status.tone}>
    <div className="project-doc-row">
      <span className="project-doc-kind" title={document.source_id}>{type}</span>
      <Link className="project-doc-title" to={`${page(project)}/documents/${enc(document.id)}`}>{document.title}</Link>
      {document.version && <span className="project-doc-version">{document.version}</span>}
      <span className="project-doc-badge">{status.label}</span>
      {source && <a className="project-doc-source" href={source} target="_blank" rel="noreferrer">Источник</a>}
    </div>
    {(status.note || document.available === false) && <p className="project-doc-note">
      {status.note}
      {document.available === false && <span className="project-doc-missing">{status.note && " · "}Нет .md в репозитории</span>}
    </p>}
  </li>;
}

export function ProjectsRoutes({ me }: { me: Me }) {
  const admin = me.role === "admin";
  const denied = <p className="message">Недостаточно прав для изменения проекта.</p>;
  return <div className="projects"><Routes>
    <Route index element={<ProjectList admin={admin} />} />
    <Route path="create/new" element={admin ? <ProjectEditor /> : denied} />
    <Route path=":project" element={<ProjectLayout />}>
      <Route index element={<ProjectOverview admin={admin} />} />
      <Route path="edit" element={admin ? <ProjectEdit /> : denied} />
      <Route path="documents" element={<Documents admin={admin} />} />
      <Route path="documents/new" element={admin ? <DocumentCreate /> : denied} />
      <Route path="documents/:id" element={<DocumentPage admin={admin} />} />
      <Route path="documents/:id/edit" element={admin ? <DocumentEdit /> : denied} />
      <Route path="stages" element={<Stages admin={admin} />} />
      <Route path="stages/new" element={admin ? <StageEditor /> : denied} />
      <Route path="stages/:id" element={<StagePage admin={admin} />} />
      <Route path="stages/:id/edit" element={admin ? <StageEdit /> : denied} />
      <Route path="scripts" element={<Scripts me={me} />} />
      <Route path="scripts/:id/launch" element={<ScriptLaunch me={me} />} />
      <Route path="*" element={<p className="message">Страница проекта не найдена.</p>} />
    </Route>
  </Routes></div>;
}

function ProjectList({ admin }: { admin: boolean }) {
  const state = useLoad(() => getJson<Project[]>("/api/projects"), []);
  return <><header className="page-head"><h1>Проекты</h1>{admin && <Link to="/projects/create/new">Создать проект</Link>}</header>
    <Loaded state={state}>{(projects) => projects.length ? <div className="project-grid">{projects.map((project) => <article className="project-panel" key={project.code}><h2><Link to={page(project.code)}>{project.title}</Link></h2><p className="sub">{project.code}</p></article>)}</div> : <p className="message">Проектов пока нет.{admin && <> <Link to="/projects/create/new">Создать первый проект</Link>.</>}</p>}</Loaded></>;
}

function ProjectLayout() {
  const project = useProject();
  const [revision, setRevision] = useState(0);
  const state = useLoad(() => getJson<ProjectDetail>(base(project)), [project, revision]);
  return <><Link to="/projects">Все проекты</Link><Loaded state={state}>{(item) => <>
    <header className="page-head"><h1>{item.title}</h1><span className="sub">{item.code}</span></header>
    <nav className="settings-tabs" aria-label="Разделы проекта">
      <NavLink to={page(project)} end>Обзор</NavLink>
      <NavLink to={`${page(project)}/documents`}>Документация</NavLink>
      <NavLink to={`${page(project)}/stages`}>Этапы</NavLink>
      <NavLink to={`${page(project)}/scripts`}>Тестовые скрипты</NavLink>
    </nav><Outlet context={{ refreshProject: () => setRevision((value) => value + 1), repositoryDocuments: item.documents_origin === "repository" } satisfies ProjectContext} />
  </>}</Loaded></>;
}

function ProjectOverview({ admin }: { admin: boolean }) {
  const project = useProject();
  const state = useLoad(() => getJson<ProjectDetail>(base(project)), [project]);
  return <Loaded state={state}>{(item) => <section className="project-panel"><h2>О проекте</h2><p className="project-description">{item.description || "Описание проекта пока не добавлено."}</p>{admin && <div className="links"><Link to={`${page(project)}/edit`}>Изменить проект</Link><Link to={`/stands/catalog/${enc(project)}`}>Каталог стендов</Link></div>}</section>}</Loaded>;
}

function ProjectEdit() {
  const project = useProject();
  const state = useLoad(() => getJson<ProjectDetail>(base(project)), [project]);
  return <Loaded state={state}>{(item) => <ProjectEditor key={project} initial={item} />}</Loaded>;
}

function ProjectEditor({ initial }: { initial?: ProjectDetail }) {
  const navigate = useNavigate();
  const context = useOutletContext<{ refreshProject: () => void } | undefined>();
  const [code, setCode] = useState(initial?.code ?? "");
  const [title, setTitle] = useState(initial?.title ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    if (!code.trim() || [...code].length > 32 || /[/\\\p{C}]/u.test(code)) { setError("Код: от 1 до 32 печатных символов, без / и \\. "); return; }
    if (!title.trim()) { setError("Введите название проекта."); return; }
    setSaving(true); setError("");
    try {
      await sendJson(initial ? base(initial.code) : "/api/projects", initial ? "PATCH" : "POST", initial ? { title, description } : { code, title, description, configuration: {} });
      context?.refreshProject();
      navigate(page(code));
    } catch (failure) { setError(errorText(failure)); } finally { setSaving(false); }
  }
  return <><h2>{initial ? "Изменение проекта" : "Новый проект"}</h2><form className="form project-panel" onSubmit={submit}>
    <fieldset disabled={saving}><label>Код проекта<input required readOnly={!!initial} value={code} onChange={(event) => setCode(event.target.value)} /></label>
      {!initial && <p className="sub">До 32 символов; / и \\ запрещены. Код используется в прямых ссылках.</p>}
      <label>Название<input required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} /></label>
      <label>Описание<textarea rows={5} value={description} onChange={(event) => setDescription(event.target.value)} /></label></fieldset>
    {error && <p className="message error" role="alert">{error}</p>}
    <div className="links"><button className="primary" disabled={saving}>{saving ? "Сохранение…" : initial ? "Сохранить" : "Создать проект"}</button><Link to={initial ? page(code) : "/projects"}>Отмена</Link></div>
  </form></>;
}

function Documents({ admin }: { admin: boolean }) {
  const project = useProject();
  const repository = useRepositoryDocuments();
  const [revision, setRevision] = useState(0);
  const state = useLoad(() => documentRequest<Document[]>(`${base(project)}/documents`), [project, revision]);
  return <><header className="page-head project-doc-heading"><h2>Документация</h2><div className="links"><button className="link" onClick={() => setRevision((value) => value + 1)}>Обновить</button>{admin && !repository && <Link to={`${page(project)}/documents/new`}>Добавить документ</Link>}</div></header>
    {repository && <RepositoryNotice />}
    <Loaded state={state}>{(documents) => {
      if (!documents.length) return <p className="message">{repository ? "В реестре репозитория пока нет документов. Добавьте источники и Markdown в Git, затем обновите каталог." : admin ? "Документов пока нет. Добавьте Markdown вручную или загрузите файл .md." : "Документов пока нет. Администратор может добавить документы проекта."}</p>;
      const groups = new Map<string, Document[]>();
      for (const document of documents) {
        const group = document.origin === "repository"
          ? kindLabel(document.kind)
          : repository ? "Добавленные ранее вручную" : "Документы";
        const items = groups.get(group) ?? [];
        items.push(document);
        groups.set(group, items);
      }
      return <div className="project-doc-groups">
        {[...groups].map(([group, items]) => <section className="project-doc-group" aria-label={group} key={group}>
          {groups.size > 1 && <h3 className="project-doc-group-title">{group}</h3>}
          <ul className="project-doc-catalog">
            {items.map((document) => <DocumentCard project={project} document={document} key={document.id} />)}
          </ul>
        </section>)}
      </div>;
    }}</Loaded></>;
}

function Source({ url }: { url: string }) {
  const source = safeSource(url);
  return <p className="sub project-source">{source ? <a href={source} target="_blank" rel="noreferrer">Источник</a> : "Источник не указан."}</p>;
}

function DocumentPage({ admin }: { admin: boolean }) {
  const project = useProject(); const { id = "" } = useParams();
  const repository = useRepositoryDocuments();
  const [revision, setRevision] = useState(0);
  const state = useLoad(() => documentRequest<Document>(`${base(project)}/documents/${enc(id)}`), [project, id, revision]);
  return <><div className="links"><Link to={`${page(project)}/documents`}>К документации</Link><button className="link" onClick={() => setRevision((value) => value + 1)}>Обновить</button></div><Loaded state={state}>{(document) => <article className="project-panel project-doc-detail" data-doc-tone={documentStatus(document.status).tone}><header className="page-head"><h2>{documentLabel(document)}</h2>{admin && !repository && document.origin !== "repository" && <Link to={`${page(project)}/documents/${enc(id)}/edit`}>Изменить документ</Link>}</header><DocumentMetadata document={document} detail /><Source url={document.source_url} />{document.available === false ? <p className="message">Markdown этого документа недоступен. Используйте ссылку на первоисточник; текст появится после добавления .md в репозиторий.</p> : document.markdown ? <Markdown>{document.markdown}</Markdown> : <p className="sub">Документ пока пуст.</p>}</article>}</Loaded></>;
}

function DocumentCreate() {
  const repository = useRepositoryDocuments();
  return repository ? <RepositoryNotice /> : <DocumentEditor />;
}

function DocumentEdit() {
  const project = useProject(); const { id = "" } = useParams();
  const repository = useRepositoryDocuments();
  const state = useLoad(() => getJson<Document>(`${base(project)}/documents/${enc(id)}`), [project, id]);
  if (repository) return <RepositoryNotice />;
  return <Loaded state={state}>{(document) => document.origin === "repository" ? <RepositoryNotice /> : <DocumentEditor key={`${project}/${id}`} initial={document} />}</Loaded>;
}

function DocumentEditor({ initial }: { initial?: Document }) {
  const project = useProject(); const navigate = useNavigate();
  const [title, setTitle] = useState(initial?.title ?? "");
  const [source, setSource] = useState(initial?.source_url ?? "");
  const [markdown, setMarkdown] = useState(initial?.markdown ?? "");
  const [saving, setSaving] = useState(false); const [reading, setReading] = useState(false); const [error, setError] = useState("");
  const fileVersion = useRef(0);
  useEffect(() => () => { fileVersion.current++; }, []);
  async function readFile(file?: File) {
    const version = ++fileVersion.current;
    setError(""); if (!file) { setReading(false); return; }
    setReading(true);
    try { const text = await file.text(); if (version === fileVersion.current) { setMarkdown(text); if (!title) setTitle(file.name.replace(/\.md$/i, "")); } }
    catch (failure) { if (version === fileVersion.current) setError(errorText(failure)); }
    finally { if (version === fileVersion.current) setReading(false); }
  }
  async function submit(event: FormEvent) {
    event.preventDefault(); if (saving || reading) return;
    if (!title.trim()) { setError("Введите название документа."); return; }
    setSaving(true); setError("");
    try { const result = await sendJson<Document>(`${base(project)}/documents${initial ? `/${enc(initial.id)}` : ""}`, initial ? "PUT" : "POST", { title, source_url: source, markdown }); navigate(`${page(project)}/documents/${enc(initial?.id ?? result.id)}`); }
    catch (failure) { setError(errorText(failure)); } finally { setSaving(false); }
  }
  return <><h2>{initial ? "Изменение документа" : "Новый документ"}</h2><form className="form project-document-form project-panel" onSubmit={submit}><fieldset disabled={saving}>
    <label>Название<input required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} /></label>
    <label>Ссылка на источник<input value={source} onChange={(event) => setSource(event.target.value)} /></label>
    <label>Загрузить .md<input type="file" accept=".md,text/markdown,text/plain" onChange={(event) => void readFile(event.target.files?.[0])} /></label>
    <p className="sub">Содержимое файла заменит текст ниже. После загрузки его можно изменить.</p>
    <label>Markdown<textarea rows={20} disabled={reading} value={markdown} onChange={(event) => setMarkdown(event.target.value)} /></label></fieldset>
    {reading && <p role="status">Чтение файла…</p>}{error && <p className="message error" role="alert">{error}</p>}
    <div className="links"><button className="primary" disabled={saving || reading}>{saving ? "Сохранение…" : "Сохранить"}</button><Link to={`${page(project)}/documents${initial ? `/${enc(initial.id)}` : ""}`}>Отмена</Link></div>
    <details><summary>Предпросмотр</summary><Markdown>{markdown}</Markdown></details>
  </form></>;
}

function Stages({ admin }: { admin: boolean }) {
  const project = useProject();
  const state = useLoad(() => getJson<Stage[]>(`${base(project)}/stages`), [project]);
  return <><header className="page-head"><h2>Этапы проекта</h2>{admin && <Link to={`${page(project)}/stages/new`}>Добавить этап</Link>}</header><Loaded state={state}>{(stages) => stages.length ? <ol className="project-items">{[...stages].sort((a, b) => a.position - b.position).map((stage) => <li className="project-panel" key={stage.id}><h3><Link to={`${page(project)}/stages/${enc(stage.id)}`}>{stage.title}</Link></h3><p className="project-description">{stage.description}</p></li>)}</ol> : <p className="message">Этапов пока нет. {admin ? "Добавьте этап и свяжите его с документами проекта." : "Администратор может добавить этапы проекта."}</p>}</Loaded></>;
}

function StagePage({ admin }: { admin: boolean }) {
  const project = useProject(); const { id = "" } = useParams();
  const state = useLoad(() => Promise.all([getJson<Stage>(`${base(project)}/stages/${enc(id)}`), documentRequest<Document[]>(`${base(project)}/documents`)]), [project, id]);
  return <><Link to={`${page(project)}/stages`}>К этапам</Link><Loaded state={state}>{([stage, documents]) => <article className="project-panel"><header className="page-head"><h2>{stage.title}</h2>{admin && <Link to={`${page(project)}/stages/${enc(id)}/edit`}>Изменить этап</Link>}</header><p className="project-description">{stage.description || "Описание этапа пока не добавлено."}</p><h3>Документы этапа</h3>{stage.document_ids.length ? <ul>{stage.document_ids.map((documentId) => {
    const document = documents.find((item) => item.id === documentId);
    return <li key={documentId}><Link to={`${page(project)}/documents/${enc(documentId)}`}>{document ? documentLabel(document) : documentId}</Link>{document?.available === false && <span className="sub"> · Markdown недоступен</span>}</li>;
  })}</ul> : <p className="sub">Документы не привязаны.</p>}</article>}</Loaded></>;
}

function StageEdit() {
  const project = useProject(); const { id = "" } = useParams();
  const state = useLoad(() => getJson<Stage>(`${base(project)}/stages/${enc(id)}`), [project, id]);
  return <Loaded state={state}>{(stage) => <StageEditor key={`${project}/${id}`} initial={stage} />}</Loaded>;
}

function StageEditor({ initial }: { initial?: Stage }) {
  const project = useProject(); const navigate = useNavigate();
  const documents = useLoad(() => documentRequest<Document[]>(`${base(project)}/documents`), [project]);
  const [title, setTitle] = useState(initial?.title ?? ""); const [description, setDescription] = useState(initial?.description ?? "");
  const [position, setPosition] = useState(initial?.position ?? 0); const [ids, setIds] = useState(initial?.document_ids ?? []);
  const [saving, setSaving] = useState(false); const [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault(); if (saving) return;
    if (!title.trim() || !Number.isInteger(position) || position < 0) { setError("Введите название и целую неотрицательную позицию этапа."); return; }
    if (ids.some((id) => !initial?.document_ids.includes(id) && documents.data?.find((document) => document.id === id)?.available === false)) { setError("К этапу можно добавлять только документы с доступным Markdown."); return; }
    setSaving(true); setError("");
    try { const result = await sendJson<Stage>(`${base(project)}/stages${initial ? `/${enc(initial.id)}` : ""}`, initial ? "PUT" : "POST", { title, description, position, document_ids: ids }); navigate(`${page(project)}/stages/${enc(initial?.id ?? result.id)}`); }
    catch (failure) { setError(errorText(failure)); } finally { setSaving(false); }
  }
  return <><h2>{initial ? "Изменение этапа" : "Новый этап"}</h2><form className="form project-panel" onSubmit={submit}><fieldset disabled={saving}>
    <label>Название<input required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} /></label>
    <label>Описание<textarea rows={5} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
    <label>Позиция в списке<input type="number" min={0} step={1} required value={position} onChange={(event) => setPosition(event.target.valueAsNumber)} /></label>
    <h3>Документы этапа</h3><Loaded state={documents}>{(items) => <>
      {!items.length && <p className="sub">В каталоге пока нет документов. Проверьте раздел «Документация».</p>}
      {items.map((document) => <div className="project-document-choice" key={document.id}><div><label className="check"><input type="checkbox" checked={ids.includes(document.id)} disabled={document.available === false && !ids.includes(document.id)} onChange={(event) => setIds((current) => event.target.checked ? [...current, document.id] : current.filter((id) => id !== document.id))} />{documentLabel(document)}</label>{document.available === false && <p className="sub">Markdown недоступен. {ids.includes(document.id) ? "Существующую связь можно снять." : "Добавление к этапу недоступно."}</p>}</div><Link to={`${page(project)}/documents/${enc(document.id)}`} target="_blank" rel="noreferrer">Открыть документ</Link></div>)}
      {ids.filter((id) => !items.some((document) => document.id === id)).map((id) => <div className="project-document-choice" key={id}><span>Документ отсутствует в каталоге: {id}</span><button type="button" className="link" onClick={() => setIds((current) => current.filter((item) => item !== id))}>Снять связь</button></div>)}
    </>}</Loaded>
    </fieldset>{error && <p className="message error" role="alert">{error}</p>}<div className="links"><button className="primary" disabled={saving || !documents.data}>{saving ? "Сохранение…" : "Сохранить"}</button><Link to={`${page(project)}/stages${initial ? `/${enc(initial.id)}` : ""}`}>Отмена</Link></div></form></>;
}

function Scripts({ me }: { me: Me }) {
  const project = useProject();
  const state = useLoad(() => getJson<Script[]>(`${base(project)}/scripts`), [project]);
  return <><h2>Тестовые скрипты</h2><Loaded state={state}>{(scripts) => scripts.length ? <div className="project-grid">{scripts.map((script) => <article className="project-panel" key={script.id}><h3>{script.title}</h3><p className="project-description">{script.description}</p><div className="links">{permits(me, "run.create") && script.can_run && <Link to={`${page(project)}/scripts/${enc(script.id)}/launch`}>Запустить</Link>}{script.can_download && <a href={`${base(project)}/scripts/${enc(script.id)}/download`} download>Скачать ZIP</a>}</div>{!script.can_run && <p className="sub">Запуск в портале недоступен.</p>}{script.can_run && !permits(me, "run.create") && <p className="sub">Для запуска нужны права на создание прогонов.</p>}</article>)}</div> : <p className="message">В проекте пока нет готовых тестовых скриптов.</p>}</Loaded></>;
}

function ScriptLaunch({ me }: { me: Me }) {
  const project = useProject(); const { id = "" } = useParams();
  const state = useLoad(() => getJson<Script[]>(`${base(project)}/scripts`), [project]);
  if (!permits(me, "run.create")) return <p className="message">Недостаточно прав для запуска скриптов.</p>;
  return <><Link to={`${page(project)}/scripts`}>К тестовым скриптам</Link><Loaded state={state}>{(scripts) => {
    const script = scripts.find((item) => item.id === id);
    return script?.can_run ? <ScriptFrame key={`${project}/${id}`} project={project} script={script} /> : <p className="message">Скрипт не найден или запуск недоступен.</p>;
  }}</Loaded></>;
}

function ScriptFrame({ project, script }: { project: string; script: Script }) {
  const iframe = useRef<HTMLIFrameElement>(null);
  const session = useRef<Promise<string> | null>(null);
  const api = `${base(project)}/scripts/${enc(script.id)}`;
  useEffect(() => {
    let active = true;
    const onMessage = (event: MessageEvent) => {
      if (!iframe.current?.contentWindow || event.source !== iframe.current.contentWindow || event.origin !== "null") return;
      const request: unknown = event.data;
      if (!request || typeof request !== "object") return;
      const message = request as Record<string, unknown>;
      if (message.type !== "portal-script-request" || typeof message.id !== "string" || (message.action !== "send" && message.action !== "reset")) return;
      const source = iframe.current.contentWindow;
      const action = message.action;
      if (!session.current) {
        session.current = sendJson<{ id: string }>(`${api}/sessions`, "POST", {}).then((result) => {
          if (typeof result.id !== "string" || !result.id) throw new Error("Сервер не вернул идентификатор сессии.");
          return result.id;
        }).catch((failure: unknown) => { session.current = null; throw failure; });
      }
      void session.current.then((sessionId) => active ? sendJson(`${api}/sessions/${enc(sessionId)}/${action}`, "POST", message.data) : undefined)
        .then((data) => { if (active) source.postMessage({ type: "portal-script-response", id: message.id, data }, "*"); })
        .catch((failure: unknown) => {
          if (!active) return;
          if (failure instanceof ApiError && failure.status === 404) session.current = null;
          source.postMessage({ type: "portal-script-response", id: message.id, error: errorText(failure) }, "*");
        });
    };
    window.addEventListener("message", onMessage);
    return () => { active = false; window.removeEventListener("message", onMessage); };
  }, [api]);
  return <><h2>{script.title}</h2><iframe ref={iframe} className="project-script-frame" title={`Тестовый скрипт: ${script.title}`} src={`${api}/launch`} sandbox="allow-scripts allow-downloads allow-modals" /></>;
}
