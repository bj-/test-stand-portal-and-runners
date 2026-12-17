import { useEffect, useState, useMemo, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getJson, permits, sendJson, type Catalog, type Job, type Me, type Project } from "./api";
import { formatDate, Loaded, useLoad, Verdict } from "./common";
import { StandScreen, type Screen } from "./stand-screen";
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
type Routes = Record<string,Record<string,string>>;
type Detail = { item: Card; routes:Routes; history: Visit[]; more: boolean };
type Branches = { empty_ref?: string; refs: string[]; current: string | null };
type Page = { items: Summary[]; snapshot: string; total: number; size: number; issues: string[];
  runner: string; commit: string | null; ref: string; offset: number };
type Context = { project: string; page: TreePage; me: Me; queued:(jobs:Marker[])=>void; chosen?:Screen };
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
    const timer = setTimeout(() => update({q: input, id: "", node:"", offset: ""}, true), 350);
    return () => clearTimeout(timer);
  }, [input, url]);
  const kind = url.get("kind") ?? "";
  const filter = {id: "", node:"", offset: ""};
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
    <label className="case-ref">Ветка тестов<select value={ref} onChange={e => pick({ref:e.target.value, id:"", node:"", offset:""})}>
      {b.refs.map(v => <option key={v} value={v}>{v}</option>)}</select></label>
    {b.empty_ref && ref===b.current && <p className="sub">В ветке {b.empty_ref} нет наборов. Показана последняя ветка с наборами · {b.current}.</p>}
    <Results key={args} {...{args, project, me, pick}} id={url.get("id")} />
  </>}</Loaded>;
}

type Leaf = Summary & {tree:string[]};
type TreePage = Omit<Page,"items"> & {items:Leaf[]; bindings:Record<string,string[]>; screens:Screen[]};
type Folder = {name:string; path:string[]; key:string; children:Map<string,Folder>; leaves:Leaf[]; ids:string[]};
type Marker = {id:number; ids:string[]; target:string; status:string; run:string|null; score?:{total:number;passed:number;failed:number}};
const status:Record<string,string> = {queued:"В очереди", running:"Выполняется", done:"Завершено", failed:"Ошибка", cancelled:"Отменено"};
const active = (j:Marker) => ["queued","running"].includes(j.status);
function indexTree(items:Leaf[]) {
  const nodes = new Map<string,Folder>();
  function folder(name:string,path:string[]):Folder {
    const key=JSON.stringify(path);
    const node:Folder={name,path,key,children:new Map(),leaves:[],ids:[]};
    nodes.set(key,node);
    return node;
  }
  const root=folder("Все тесты",[]);
  for (const leaf of [...items].sort((a,b)=>(a.documented?a.id:a.title).localeCompare(b.documented?b.id:b.title,"ru",{numeric:true}))) {
    let node=root;
    node.ids.push(leaf.id);
    for (const name of leaf.tree) {
      if (!node.children.has(name)) node.children.set(name,folder(name,[...node.path,name]));
      node=node.children.get(name)!;
      node.ids.push(leaf.id);
    }
    node.leaves.push(leaf);
  }
  return {nodes,root};
}

type Pick = (s:Record<string,string>)=>void;
function Results({args, project, me, pick, id}: {args:string; project:string; me:Me; pick:Pick; id:string|null}) {
  const state = useLoad(() => getJson<TreePage>(endpoint(project) + "/tree?" + args), [args,project]);
  return <Loaded state={state}>{page => <>
      <div className="case-line sub"><span>Найдено {page.total} из {page.size} · {page.runner}</span>
        <span>{page.commit ? "Версия тестов " + page.commit.slice(0,12) : "Рабочая копия без Git"}</span></div>
      {page.issues.length>0 && <details className="message"><summary>Не удалось разобрать наборы ({page.issues.length})</summary>{page.issues.join(", ")}</details>}
      {!page.size && <p className="message">В этой ветке нет доступных наборов для исполнителя {page.runner}. Проверьте ветку и папку suites.</p>}
      {page.size>0 && !page.total && <p className="message">Нет совпадений. Измените поиск или направление.</p>}
      {page.total>0 && <Explorer {...{page,project,me,pick,id}}/>}
    </>}</Loaded>;
}

function Explorer({page,project,me,pick,id}:{page:TreePage;project:string;me:Me;pick:Pick;id:string|null}) {
  const [url]=useSearchParams();
  const {nodes,root}=useMemo(()=>indexTree(page.items),[page]);
  const group=nodes.get(url.get("node")||"");
  const leaf=group?undefined:id?page.items.find(i=>i.id===id):page.items[0];
  const path=group?.path??leaf?.tree??[];
  const selected=JSON.stringify(path);
  const [expanded,expand]=useState(new Set<string>());
  const [jobs,show]=useState<Marker[]>([]);
  const [watch,view]=useState<number>();
  const [stale,warn]=useState(false);
  const [revision,refresh]=useState(0);
  const [screen,selectScreen]=useState("");
  const chosen=page.screens.find(s=>s.url===screen);
  const [notice,say]=useState("");
  useEffect(()=>{
    expand(old=>{
      const next=new Set(old);
      for(let i=0;i<=path.length;i++) next.add(JSON.stringify(path.slice(0,i)));
      return next;
    });
  },[selected,leaf?.id]);
  useEffect(()=>{
    const list=document.querySelector(".case-scroll");
    const target=list?.querySelector('[aria-pressed="true"]');
    if(list && target){
      const dy=target.getBoundingClientRect().top-list.getBoundingClientRect().top;
      if(dy<0||dy+target.clientHeight>list.clientHeight)list.scrollTop+=dy-list.clientHeight/3;
    }
  },[expanded,selected,leaf?.id]);
  useEffect(()=>{
    let alive=true, timer=0;
    async function poll(){
      let delay=9000;
      try{
        const rows=await getJson<Marker[]>(endpoint(project)+"/activity?"+params({ref:page.ref,snapshot:page.snapshot}));
        if(!alive)return;
        if(rows.some(active))delay=1800;
        show(rows);warn(false);
      }catch{if(alive)warn(true)}
      if(alive)timer=window.setTimeout(poll,delay);
    }
    poll();
    return ()=>{alive=false;clearTimeout(timer)};
  },[page,revision]);
  function queued(rows:Marker[]) {
    show(old=>[...rows,...old.filter(x=>!rows.some(r=>r.id===x.id))]);
    refresh(v=>v+1);
    if(page.runner==="pytest" && path[0]!=="API")view(rows[0].id);
  }
  const running=new Map<string,Marker>(), latest=new Map<string,Marker>();
  for(const j of jobs)for(const key of j.ids){
    if(active(j)&&(!running.has(key)||j.status==="running"))running.set(key,j);
    if(!latest.has(key))latest.set(key,j);
  }
  function choose(node:Folder){
    say("");
    pick({node:node.key,id:""});
    expand(old=>new Set(old).add(node.key));
  }
  function locate(token:string){
    const dest=page.bindings[token];
    const node=dest && nodes.get(JSON.stringify(dest));
    if(node)choose(node);
    else say(dest?"Нет тестов для «"+dest.join(" › ")+"» в текущей выборке.":"Для элемента пока нет привязки.");
  }
  function branch(n:Folder):ReactNode{
    const open=expanded.has(n.key);
    const count=n.ids.reduce((v,key)=>v+Number(running.has(key)),0);
    return <div key={n.key} className="case-branch">
      <div className="case-folder">
        <button aria-label={(open?"Свернуть ":"Раскрыть ")+n.name} aria-expanded={open} onClick={()=>{
          const next=new Set(expanded);open?next.delete(n.key):next.add(n.key);expand(next);
        }}>{open?"−":"+"}</button>
        <button aria-pressed={group===n} onClick={()=>choose(n)}><strong>{n.name}</strong>
          {!!count && <span className="case-badge" title="В очереди или выполняются">В работе {count}</span>}<span className="sub">{n.ids.length}</span></button>
      </div>
      {open && <div className="case-children">
        {Array.from(n.children.values()).sort((a,b)=>a.name.localeCompare(b.name,"ru")).map(branch)}
        {n.leaves.map(i=>{
          const j=running.get(i.id)||latest.get(i.id);
          return <button key={i.id} className="case-choice" aria-pressed={i===leaf} onClick={()=>{
            say("");pick({id:i.id,node:""});
            if(matchMedia("(max-width:810px)").matches)document.getElementById("case-detail")?.scrollIntoView();
          }}>
            {i.documented && <span className="sub">{i.id}</span>}<strong>{i.title}</strong>
            {j&&<span data-state={j.status} className="case-badge">{status[j.status]} · №{j.id}</span>}
          </button>})}
      </div>}
    </div>;
  }
  const ids=new Set(group?.ids??(leaf?[leaf.id]:[]));
  const related=jobs.filter(j=>j.ids.some(key=>ids.has(key)));
  const shown=related.filter(active);
  const current=jobs.find(j=>j.id===watch);
  return <>
    {page.screens.length>0 && <div className="case-line">
      <label>Интерфейс стенда<select value={screen} onChange={e=>{selectScreen(e.target.value);say("")}}>
        <option value="">Без просмотра</option>
        {page.screens.map(s=><option key={s.url} value={s.url}>{s.name}</option>)}</select></label>
    </div>}
    <div className="case-grid">
      <div id="case-list"><div className="case-scroll">{branch(root)}</div>
        {stale && <p role="alert">Статусы временно не обновляются.</p>}
      </div>
      <section id="case-detail">
        {chosen&&<StandScreen key={screen} screen={chosen} locate={locate}/>}
        {notice&&<p role="status" className="message">{notice}</p>}
        {current&&<Frames key={current.id} job={current} close={()=>view(undefined)}/>}
        <div className="case-crumb">{path.map((p,i)=><button key={i} onClick={()=>choose(nodes.get(JSON.stringify(path.slice(0,i+1)))!)}>{p}</button>)}</div>
        <div aria-live="polite">
          {[...shown,...related.filter(j=>!active(j)).slice(0,2)].map(j=><div className="case-task" data-state={j.status} key={j.id}>
            <Link to={"/jobs/"+j.id}>№{j.id}</Link> {status[j.status]} · {j.target} · тестов {j.ids.length}
            {j.score&&<span>Успешно {j.score.passed}/{j.score.total} · ошибок {j.score.failed}</span>}
            {j.run&&<Link to={"/runs/"+j.run}>Прогон</Link>}
            {active(j)&&page.runner==="pytest"&&watch!==j.id&&<button onClick={()=>view(j.id)}>Смотреть</button>}
          </div>)}
        </div>
        {group?<GroupView key={group.key+screen} {...{page,project,me,queued,group,chosen}}/>:
          leaf?<CardView key={leaf.id+screen} {...{me,page,project,queued,chosen}} id={leaf.id} finished={related.find(j=>!active(j))?.id}/>:
          <p>Выбор отсутствует в текущей версии. Выберите группу или тест.</p>}
      </section>
    </div>
  </>;
}

type Plan = {routes:Routes; common:string[]; skipped:string[]; tasks:{suite:string; name:string; items:string[]; destructive:boolean; gate:boolean}[]};
function targetsFor(catalog:Catalog, routes:Routes, suites:string[], chosen?:Screen) {
  const legacy=catalog.legacy_environments??catalog.environments;
  const options=Object.keys(routes).length?Object.values(routes).flatMap(mapping=>{
    const names=suites.map(s=>Object.entries(mapping).find(([prefix])=>s.startsWith(prefix))?.[1]);
    const env=names[0];
    if(!env||names.some(n=>!n||!legacy.includes(n)))return [];
    return [{env,stand_id:null,name:[...new Set(names)].join(" + ")}];
  }):legacy.map(env=>({env,stand_id:null,name:env}));
  return [...options.filter(t=>!chosen||chosen.environments.includes(t.env)),
    ...(chosen?[]:(catalog.run_stands??[]).flatMap(s=>s.bindings.map(b=>({env:b.id,stand_id:s.id,name:s.name+" · "+b.title}))))];
}

function GroupView({group,project,page,me,queued,chosen}:Context & {group:Folder}) {
  const [url]=useSearchParams();
  const [suite,choose]=useState("");
  const [target,setTarget]=useState("");
  const [partial,allow]=useState(false);
  const [confirmed,confirm]=useState(false);
  const [error,fail]=useState("");
  const [pending,wait]=useState(false);
  const [sent,done]=useState(false);
  const body={path:group.path,ref:page.ref,snapshot:page.snapshot,suite:suite||null,q:url.get("q")||"",kind:url.get("kind")||null};
  const can=permits(me,"run.create");
  const state=useLoad(async()=>({
    plan:await sendJson<Plan>(endpoint(project)+"/plan","POST",body),
    catalog:can?await getJson<Catalog>("/api/projects/"+encodeURIComponent(project)+"/catalog"):null
  }),[suite,can]);
  return <>
    <h2>{group.name} · {group.ids.length}</h2>
    {body.q&&<p className="message">Выполнятся только совпадения поиска «{body.q}».</p>}
    <Loaded state={state}>{({plan,catalog})=>{
      const targets=catalog?targetsFor(catalog,plan.routes,plan.tasks.map(t=>t.suite),chosen):[];
      const dest=targets.find((_,i)=>String(i)===target);
      const danger=plan.tasks.some(t=>t.destructive);
      const blocked=danger&&!permits(me,"run.destructive");
      const disabled=pending||!dest||blocked||(danger&&!confirmed)|| (!!plan.skipped.length&&!partial)||!plan.tasks.length;
      return <form className="case-launch" onSubmit={e=>{
        e.preventDefault();
        if(disabled||!dest)return;
        wait(true);fail("");
        sendJson<{jobs:Marker[]}>(endpoint(project)+"/launch-group","POST",{...body,env:dest.env,stand_id:dest.stand_id,
          destructive:confirmed,allow_partial:partial}).then(r=>{queued(r.jobs);done(true)})
          .catch((e:Error)=>fail(e.message)).finally(()=>wait(false));
      }}>
        <div className="sub">К запуску {group.ids.length-plan.skipped.length} · заданий {plan.tasks.length} · {page.commit?.slice(0,12)||"без Git"}</div>
        {plan.common.length>0&&<label>Набор<select disabled={pending} value={suite} onChange={e=>{choose(e.target.value);setTarget("");allow(false);confirm(false);done(false)}}>
          <option value="">Автоматически · без повторов</option>{plan.common.map(s=><option key={s}>{s}</option>)}</select></label>}
        {plan.tasks.map((t,i)=><details key={i}><summary>{t.name} · {t.items.length}{t.gate?" · обязательные проверки":""}{t.destructive?" · разрушающий":""}</summary>
          <p className="sub">{t.suite}</p>
          {t.items.map(id=><div key={id}>{page.items.find(x=>x.id===id)?.title}</div>)}</details>)}
        {!!plan.skipped.length&&<div className="message">Нужен специальный исполнитель · {plan.skipped.join(", ")}
          {!!plan.tasks.length&&can&&<label className="check"><input type="checkbox" checked={partial} onChange={e=>allow(e.target.checked)}/> Запустить только доступные тесты</label>}</div>}
        {page.runner==="pytest"&&<span className="sub">Выполнятся все параметры выбранных функций в указанных наборах.</span>}
        {!can?<p>Запуск недоступен для текущей роли.</p>:!!plan.tasks.length&&<>
          <label>Стенд или окружение<select disabled={pending} required value={target} onChange={e=>{setTarget(e.target.value);confirm(false);done(false)}}>
            <option value="">Выберите окружение</option>{targets.map((t,i)=><option key={i} value={String(i)}>{t.name}</option>)}</select></label>
          {!targets.length&&<p>Нет доступных окружений. <Link to="/stands">Стенды</Link></p>}
          {blocked?<p>Нет права на разрушающие тесты.</p>:danger&&<label className="check"><input type="checkbox" checked={confirmed} onChange={e=>confirm(e.target.checked)}/> Разрешаю разрушающий запуск</label>}
          {error&&<p role="alert" className="message error">{error}</p>}
          <button className="primary" disabled={disabled}>{pending?"Отправка…":sent?"Запустить повторно":"Запустить группу"}</button>
        </>}
      </form>;
    }}</Loaded>
  </>;
}

function Frames({job,close}:{job:Marker;close:()=>void}){
  const [frame,set]=useState<{number:number;png:string}>();
  const [info,say]=useState("Ожидание кадров от исполнителя");
  useEffect(()=>{
    let alive=true,timer=0,after=0;
    async function read(){
      let delay=650;
      try{
        const data=await getJson<{number:number;png:string;status:string}>("/api/jobs/"+job.id+"/frame?after="+after);
        if(!alive)return;
        if(data.number){
          after=data.number;set(data);say("Шаг "+after);delay=420;
        }else if(!["queued","running"].includes(data.status)){
          say(after?"Показ завершен · последний кадр "+after:"Кадры не поступили. Проверьте отчет и поддержку показа в адаптере.");return;
        }else if(!after)say(data.status==="queued"?"В очереди":"Ожидание первого кадра от адаптера");
      }catch{if(alive)say("Показ временно недоступен");delay=2500}
      if(alive)timer=window.setTimeout(read,delay);
    }
    read();return()=>{alive=false;clearTimeout(timer)};
  },[job.id]);
  return <section className="case-frames">
    <div className="case-line"><strong>Ход задания №{job.id}</strong><button onClick={close}>Закрыть показ</button></div>
    <p className="sub">{info}</p>
    {frame&&<img src={"data:image/png;base64,"+frame.png} alt={"Кадр "+frame.number}/>}
  </section>;
}

function CardView(ctx: Context & {id:string;finished?:number}) {
  const {me, project, page, id} = ctx;
  const [tab, open] = useState("Сценарий");
  const [onlyFailures, failures] = useState(false);
  const [offset, paginate] = useState(0);
  const url = endpoint(project) + "/detail?" + params({ref:page.ref, identity:id, snapshot:page.snapshot, offset:String(offset)});
  const state = useLoad(()=>getJson<Detail>(url),[url,ctx.finished]);
  return <Loaded state={state}>{({item:c, history, more,routes})=><>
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
    {tab==="Запуск" && (permits(me,"run.create") ? <Launch {...ctx} item={c} routes={routes}/> : <p>Запуск недоступен для текущей роли.</p>)}
  </>}</Loaded>;
}

function Launch({item, page, me, project, queued, chosen,routes}:Context & {item:Card;routes:Routes}) {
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
    const targets = targetsFor(catalog,routes,[suite.path],chosen);
    const dest = targets.find((_,i)=>String(i)===target);
    return <form className="case-launch" onSubmit={e=>{
      e.preventDefault();
      if(pending || !dest || blocked || (suite.destructive&&!confirmed)) return;
      wait(true); fail("");
      sendJson<Job>(endpoint(project)+"/launch","POST",{ref:page.ref, snapshot:page.snapshot, identity:item.id,
        suite:suite.path, env:dest.env, stand_id:dest.stand_id, destructive:confirmed, variant:variant||null})
        .then(j=>queued([{...j,run:j.run_id,ids:[item.id]}])).catch((err:Error)=>fail(err.message)).finally(()=>wait(false));
    }}>
      <label>Набор<select disabled={pending} value={suite.path} onChange={e=>{
        choose(item.suites.find(s=>s.path===e.target.value));select("");setTarget("");confirm(false);fail("");
      }}>{item.suites.map(s=><option key={s.path} disabled={s.hidden} value={s.path}>{s.name}{s.hidden?" · специальный запуск":""}</option>)}</select></label>
      <label>Стенд или окружение<select disabled={pending} required value={target} onChange={e=>{setTarget(e.target.value);confirm(false)}}>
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
