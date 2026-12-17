import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { getJson, permits, sendJson, type Catalog, type Job, type Me, type Project } from "./api";
import { formatDate, Loaded, useLoad, Verdict } from "./common";
import "./cases.css";

type Summary = { id: string; kind: string; title: string; selector: string; version: string; documented: boolean };
type Suite = { path: string; name: string; destructive: boolean; hidden: boolean; gate: boolean };
type Card = Summary & {
  goal: string; prerequisites: string[]; resources: string[]; requirements: string[]; tags: string[];
  steps: [string, string][]; variants: Record<string, string[]>; suites: Suite[]; limits: string;
  priority: string | null; source: string; line: number | null; method: string | null; fingerprint: string;
};
type Visit = { run: string; job: number | null; verdict: string; when: string | null; env: string | null;
  build: string | null; branch: string | null; commit: string | null; ms: number | null; path: string;
  version: string | null; matched_by: string; allure: boolean; bugs: string[] };
type Detail = { item: Card; history: Visit[]; more: boolean };
type Branches = { empty_ref?: string; refs: string[]; current: string | null };
type Page = { items: Summary[]; snapshot: string; total: number; size: number; issues: string[];
  runner: string; commit: string | null; ref: string; offset: number };
type Context = { project: string; page: Page; me: Me };
const groups = ["", "Web", "E2E", "API", "Mobile", "Other"];
const endpoint = (code: string) => "/api/projects/" + encodeURIComponent(code) + "/cases";
const params = (values: Record<string, string>) => new URLSearchParams(values).toString();

export function CasePage({ me }: { me: Me }) {
  const [url, setUrl] = useSearchParams();
  const projects = useLoad(() => getJson<Project[]>("/api/projects"), []);
  const project = url.get("project") ?? projects.data?.[0]?.code ?? "";
  const [input, setInput] = useState(url.get("q") ?? "");
  const q = url.get("q") ?? "";
  const [refresh, reload] = useState(0);
  function update(fields: Record<string, string>, replace = false) {
    const next = new URLSearchParams(url);
    for (const [key, value] of Object.entries(fields)) value ? next.set(key, value) : next.delete(key);
    setUrl(next, {replace});
  }
  useEffect(() => { setInput(q); }, [q]);
  useEffect(() => {
    if (input === q) return;
    const timer = setTimeout(() => update({q: input, id: "", offset: ""}, true), 350);
    return () => clearTimeout(timer);
  }, [input, url]);
  const kind = url.get("kind") ?? "";
  const filter = {id: "", offset: ""};
  return <div className="case-page">
    <header className="page-head"><div><h1>Тесты</h1><div className="sub">Сценарии, результаты и точечный запуск</div></div>
      <button onClick={() => reload(refresh + 1)}>Обновить</button></header>
    <Loaded state={projects}>{list => !list.length ? <p>Нет проектов.</p> : <>
      <div className="case-tools">
        <label>Проект<select value={project} onChange={e => update({...filter, project: e.target.value, ref: ""})}>
          <option value="*">Все проекты</option>
          {list.map(p => <option key={p.code} value={p.code}>{p.title} · {p.code}</option>)}
        </select></label>
        <label>Поиск по сценарию, ID, требованию, приоритету или метке
          <input type="search" placeholder="Например, история или GET" maxLength={300} value={input} onChange={e => setInput(e.target.value)}/>
        </label>
      </div>
      <div className="segments" aria-label="Направление">{groups.map(g =>
        <button key={g} aria-pressed={g===kind} onClick={() => update({...filter, kind:g})}>{g === "Other" ? "Прочие" : g || "Все"}</button>)}</div>
      {project==="*" ? <AcrossProjects key={refresh} list={list} q={q} kind={kind} /> : <Inventory key={project + ":" + refresh} project={project} me={me} />}
    </>}</Loaded>
  </div>;
}

function AcrossProjects({list, q, kind}: {list: Project[]; q: string; kind: string}) {
  const search = useLoad(async () => {
    const sections: {project: Project; page?: Page; error?: string}[] = [];
    let next = 0;
    async function scan() {
      while (next < list.length) {
        const i = next++;
        const project = list[i];
        const path = endpoint(project.code);
        try {
          const {current} = await getJson<Branches>(path + "/branches");
          if (!current) {
            sections[i] = {project, error:"Нет подключенной ветки"};
            continue;
          }
          const query = params({ref:current, limit:"8", q, ...(kind?{kind}:{})});
          sections[i] = {project, page:await getJson<Page>(path+"?"+query)};
        } catch (e) { sections[i] = {project, error:(e as Error).message}; }
      }
    }
    await Promise.all([scan(),scan()]);
    return sections;
  },[q,kind,list]);
  return <Loaded state={search}>{sections => <>
    <p className="sub">В текущих ветках найдено {sections.reduce((total,s)=>total+(s.page?.total??0),0)}. Показаны первые восемь совпадений каждого проекта.</p>
    {sections.map(({project:p, page, error})=>{
      const url = "/tests?"+params({project:p.code,ref:page?.ref??"",q,kind});
      return <section className="card case-all" key={p.code}>
        <div className="case-line"><Link to={url}>{p.title} · {p.code}</Link><span className="sub">{page?.ref} {page && " · "+page.total}</span></div>
        {error && <p className="sub">{error}</p>}
        {page?.items.map(i=><Link className="case-result" key={i.id} to={url+"&"+params({id:i.id})}>
          <span className="sub">{i.kind}{i.documented?" · "+i.id:""}</span>{i.title}
        </Link>)}
        {page && page.total>8 && <Link to={url}>Все совпадения в проекте</Link>}
      </section>;
    })}
  </>}</Loaded>;
}

function Inventory({project, me}: {project: string; me: Me}) {
  const [url, setUrl] = useSearchParams();
  const branches = useLoad(() => getJson<Branches>(endpoint(project) + "/branches"), [project]);
  const ref = url.get("ref") || branches.data?.current || "";
  const offset = Math.max(0, Number(url.get("offset")) || 0);
  const args = params({ref, offset: String(offset), q: url.get("q") || ""}) +
    (url.get("kind") ? "&" + params({kind: url.get("kind")!}) : "");
  function pick(fields: Record<string,string>) {
    const next = new URLSearchParams(url);
    next.set("project", project);
    next.set("ref", ref);
    for (const [key,value] of Object.entries(fields)) value ? next.set(key,value) : next.delete(key);
    setUrl(next);
  }
  return <Loaded state={branches}>{b => b.refs.length === 0 ? <p className="message">Репозиторий тестов еще не подключен.</p> : <>
    <label className="case-ref">Ветка тестов<select value={ref} onChange={e => pick({ref:e.target.value, id:"", offset:""})}>
      {b.refs.map(v => <option key={v} value={v}>{v}</option>)}</select></label>
    {b.empty_ref && ref===b.current && <p className="sub">В ветке {b.empty_ref} нет наборов. Показана последняя ветка с наборами · {b.current}.</p>}
    <Results key={args} {...{args, project, me, pick}} id={url.get("id")} />
  </>}</Loaded>;
}

function Results({args, project, me, pick, id}: {args:string; project:string; me:Me; pick:(s:Record<string,string>)=>void; id:string|null}) {
  const state = useLoad(() => getJson<Page>(endpoint(project) + "?" + args), [args,project]);
  return <Loaded state={state}>{page => {
    const current = id || page.items[0]?.id;
    return <>
      <div className="case-line sub"><span>Найдено {page.total} из {page.size} · {page.runner}</span>
        <span>{page.commit ? "Версия тестов " + page.commit.slice(0,12) : "Рабочая копия без Git"}</span></div>
      {page.issues.length>0 && <details className="message"><summary>Не удалось разобрать наборы ({page.issues.length})</summary>{page.issues.join(", ")}</details>}
      {!page.size && <p className="message">В этой ветке нет доступных наборов для исполнителя {page.runner}. Проверьте ветку и папку suites.</p>}
      {page.size>0 && !page.total && <p className="message">Нет совпадений. Измените поиск или направление.</p>}
      {page.total>0 && <div className="case-grid">
        <div id="case-list"><div className="case-scroll">
          {page.items.map(s => <button key={s.id} className="case-choice" aria-pressed={current===s.id} onClick={()=>{
            pick({id:s.id});
            if (window.matchMedia("(max-width: 810px)").matches) document.getElementById("case-detail")?.scrollIntoView();
          }}>
            <span className="sub">{s.kind} · {s.documented?s.id:s.selector}</span>
            <strong>{s.title}</strong>
          </button>)}
        </div>
        {page.total>50 && <div className="case-line">
          <button disabled={page.offset===0} onClick={()=>pick({id:"",offset:String(page.offset-50)})}>Назад</button>
          {page.offset+1}–{page.offset+page.items.length}
          <button disabled={page.offset+50>=page.total} onClick={()=>pick({id:"",offset:String(page.offset+50)})}>Далее</button>
        </div>}</div>
        <section id="case-detail">{current && <CardView key={current} {...{me,page,project}} id={current}/>}</section>
      </div>}
    </>;
  }}</Loaded>;
}

function CardView(ctx: Context & {id:string}) {
  const {me, project, page, id} = ctx;
  const [tab, open] = useState("Сценарий");
  const [onlyFailures, failures] = useState(false);
  const [offset, paginate] = useState(0);
  const url = endpoint(project) + "/detail?" + params({ref:page.ref, identity:id, snapshot:page.snapshot, offset:String(offset)});
  const state = useLoad(()=>getJson<Detail>(url),[url]);
  return <Loaded state={state}>{({item:c, history, more})=><>
    <button className="case-back" onClick={()=>document.getElementById("case-list")?.scrollIntoView()}>К списку</button>
    <div className="sub">{c.kind} · {c.id} · версия {c.version}</div>
    <h2>{c.title}</h2>
    {c.goal && <p>{c.goal}</p>}
    {history.length>0 && offset===0 && <div className="case-line"><Verdict value={history[0].verdict}/><span className="sub">Последнее выполнение · {formatDate(history[0].when)} · {history[0].env} · {history[0].path} · {history[0].version?"версия "+history[0].version:"по пути"}</span></div>}
    <div className="segments">{["Сценарий","История","Запуск"].map(t=><button key={t} aria-pressed={tab===t} onClick={()=>open(t)}>{t}</button>)}</div>
    {tab==="Сценарий" && <>
      {!c.documented && <p className="message">Карточка собрана из исходников. Подробный сценарий не опубликован. При переименовании теста его автоматический ID изменится.</p>}
      {c.prerequisites.length>0 && <><h3>До начала</h3><ul>{c.prerequisites.map((x,i)=><li key={i}>{x}</li>)}</ul></>}
      {c.steps.length>0 && <><h3>Действия и ожидаемый результат</h3><ol>{c.steps.map(([action,result],i)=><li key={i}><strong>{action}</strong><div>{result}</div></li>)}</ol></>}
      {c.limits && <p className="message">{c.limits}</p>}
      <dl>{[["Метод",c.method],["Приоритет",c.priority],["Основания",c.requirements.join(" · ")],["Ресурсы",c.resources.join(" · ")],
        ["Метки",c.tags.join(" · ")],["Исходник",c.source+(c.line?" · строка "+c.line:"")],["Наборы",c.suites.map(s=>s.name).join(" · ")]]
        .map(([k,v])=>v?<div key={k}><dt>{k}</dt><dd>{v}</dd></div>:null)}</dl>
      <button className="primary" onClick={()=>open("Запуск")}>Условия запуска</button>
    </>}
    {tab==="История" && <>
      {!history.length && <p>Нет связанных результатов.</p>}
      {history.some(h=>h.matched_by==="path") && <p className="sub">Без постоянного ID совпадение определяется по пути. Версия сценария для таких результатов неизвестна.</p>}
      {history.length>0 && <>
        <p>На странице выполнений {history.length}, из них успешных {history.filter(h=>h.verdict==="passed").length}, с ошибками {history.filter(h=>["failed","error"].includes(h.verdict)).length}.</p>
        <label className="check"><input type="checkbox" checked={onlyFailures} onChange={e=>failures(e.target.checked)}/> Только ошибки на странице</label>
      </>}
      {history.filter(h=>!onlyFailures||["failed","error"].includes(h.verdict)).map((h,i)=><article key={i} className="case-visit">
        <div className="case-line"><Verdict value={h.verdict}/><span>{formatDate(h.when)} · {h.ms??"–"} мс</span></div>
        <p>{h.env} {h.build}</p>
        <div className="sub">{h.path}<br/>{h.branch} {h.commit} · {h.version?"версия "+h.version:"по пути"}</div>
        <div className="case-links"><Link to={"/runs/"+h.run}>Прогон</Link>{h.job && <Link to={"/jobs/"+h.job}>№{h.job}</Link>}
          {h.allure && <a href={"/api/runs/"+h.run+"/allure"} target="_blank" rel="noreferrer">Allure ↗</a>}
          {h.bugs.map(b=><Link key={b} to={"/bugs/"+b}>Баг прогона · {b}</Link>)}</div>
      </article>)}
      {(!!offset||more) && <div className="case-line"><button disabled={!offset} onClick={()=>paginate(offset-30)}>Новее</button><button disabled={!more} onClick={()=>paginate(offset+30)}>Старее</button></div>}
    </>}
    {tab==="Запуск" && (permits(me,"run.create") ? <Launch {...ctx} item={c}/> : <p>Запуск недоступен для текущей роли.</p>)}
  </>}</Loaded>;
}

function Launch({item, page, me, project}:Context & {item:Card}) {
  const navigate = useNavigate();
  const catalog = useLoad(()=>getJson<Catalog>("/api/projects/"+encodeURIComponent(project)+"/catalog"),[project]);
  const [suite, choose] = useState(item.suites.find(s=>!s.hidden && !s.destructive) ?? item.suites.find(s=>!s.hidden));
  const [variant, select] = useState("");
  const [target, setTarget] = useState("");
  const [confirmed, confirm] = useState(false);
  const [pending, wait] = useState(false);
  const [error, fail] = useState("");
  if (!suite) return <p className="message">Для запуска требуется специальный исполнитель проекта. Прямой запуск скрыт в настройках набора.</p>;
  const variants = item.variants[suite.path] || [];
  const blocked = suite.destructive && !permits(me,"run.destructive");
  return <Loaded state={catalog}>{catalog=>{
    const targets = [...(catalog.legacy_environments??catalog.environments).map(env=>({env,stand_id:null,name:env})),
      ...(catalog.run_stands??[]).flatMap(s=>s.bindings.map(b=>({env:b.id,stand_id:s.id,name:s.name+" · "+b.title})))];
    const dest = targets.find((_,i)=>String(i)===target);
    return <form className="case-launch" onSubmit={e=>{
      e.preventDefault();
      if(pending || !dest || blocked || (suite.destructive&&!confirmed)) return;
      wait(true); fail("");
      sendJson<Job>(endpoint(project)+"/launch","POST",{ref:page.ref, snapshot:page.snapshot, identity:item.id,
        suite:suite.path, env:dest.env, stand_id:dest.stand_id, destructive:confirmed, variant:variant||null})
        .then(j=>navigate("/jobs/"+j.id)).catch((err:Error)=>{fail(err.message);wait(false)});
    }}>
      <label>Набор<select disabled={pending} value={suite.path} onChange={e=>{
        choose(item.suites.find(s=>s.path===e.target.value));select("");confirm(false);fail("");
      }}>{item.suites.map(s=><option key={s.path} disabled={s.hidden} value={s.path}>{s.name}{s.hidden?" · специальный запуск":""}</option>)}</select></label>
      <label>Стенд или окружение<select disabled={pending} required value={target} onChange={e=>setTarget(e.target.value)}>
        <option value="">Выберите окружение</option>{targets.map((t,i)=><option value={String(i)} key={i}>{t.name}</option>)}</select></label>
      {!targets.length && <p>Нет доступных окружений. <Link to="/stands">Стенды</Link></p>}
      {variants.length>0 && <label>Вариант<select disabled={pending} value={variant} onChange={e=>select(e.target.value)}>
        <option value="">Все варианты ({variants.length})</option>{variants.map(v=><option key={v}>{v}</option>)}</select></label>}
      <div className="message">Один сценарий · {page.commit?.slice(0,12)??"без фиксации Git"} · {suite.path}
        {page.runner==="pytest" && !variant && <div>Выполнятся все варианты параметров этой функции.</div>}
        {suite.gate && <div>Сначала выполнятся обязательные проверки набора.</div>}
        {item.resources.length>0 && <div>Потребуются {item.resources.join(", ")}.</div>}</div>
      {blocked?<p>Нет права на разрушающие тесты.</p>:suite.destructive&&<label className="check"><input type="checkbox" checked={confirmed} onChange={e=>confirm(e.target.checked)}/> Разрешаю разрушающий запуск</label>}
      {error && <p role="alert" className="message error">{error}</p>}
      <button className="primary" disabled={pending||!dest||blocked||(suite.destructive&&!confirmed)}>{pending?"Отправка…":"Запустить"}</button>
    </form>;
  }}</Loaded>;
}
