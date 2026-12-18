import { createPortal } from "react-dom";
import { createContext, useContext, useEffect, useState, useMemo, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { projectOwner, getJson, permits, sendJson, type Job, type Me, type Project } from "./api";
import { formatDate, Loaded, useLoad, Verdict } from "./common";
import { StandScreen, type Screen } from "./stand-screen";
import { RunResult, type RunCounts } from "./pages";
import { scopedId, useOutcomes, type Outcomes, CaseBugs, LastResult, OutcomeBar, OutcomeFilter, outcomeTypes } from "./case-outcomes";
import { Execution, SourceOutline, type Outline } from "./case-evidence";
import "./cases.css";
import "./case-card.css";

type Summary = { id: string; kind: string; title: string; selector: string; version: string; documented: boolean };
type Suite = { path: string; name: string; destructive: boolean; hidden: boolean; gate: boolean };
type Card = Summary & {
  outline?: Outline;
  goal: string; prerequisites: string[]; resources: string[]; requirements: string[]; tags: string[];
  steps: [string, string][]; variants: Record<string, string[]>; suites: Suite[]; limits: string;
  priority: string | null; source: string; line: number | null; method: string | null; fingerprint: string;
};
type Visit = { position:number; gate:boolean; summary: RunCounts; run: string; job: number | null; verdict: string; when: string | null; env: string | null;
  build: string | null; branch: string | null; commit: string | null; ms: number | null; path: string;
  version: string | null; matched_by: string; allure: boolean; bugs: string[] };
type Routes = Record<string,Record<string,string>>;
type Detail = { item: Card; routes:Routes; history: Visit[]; more: boolean };
type Branches = { empty_ref?: string; refs: string[]; current: string | null };
type Page = { items: Summary[]; snapshot: string; total: number; size: number; issues: string[];
  runner: string; commit: string | null; ref: string; offset: number };
type Target = {key:string;name:string;env:string;stand_id:string|null};
type Module = {prefix:string;name:string;options:Target[]};
type Destinations = Record<string,Target|undefined>;
function restore(key:string):Record<string,string>{
  try{
    const data=JSON.parse(localStorage.getItem(key)||"{}");
    return data&&typeof data==="object"&&!Array.isArray(data)?data:{};
  }catch{return {}}
}
function destination(targets:Destinations,suite:string){
  const key=Object.keys(targets).find(p=>suite.startsWith(p));
  return key===undefined?undefined:targets[key];
}
// Ветка и окружения загружаются независимо. Поиск сохраняет фокус при обновлении дерева.
const SettingsSlot=createContext<HTMLDivElement|null>(null);
function SettingsFields({children}:{children:ReactNode}){
  const slot=useContext(SettingsSlot);
  return slot?createPortal(children,slot):null;
}
function Destination({targets}:{targets:(Target|undefined)[]}){
  return targets.length&&targets.every(Boolean)?<div className="case-dest">Запуск · {[...new Set(targets.map(t=>t!.name))].join(" + ")}</div>:
    <button type="button" onClick={()=>{
      const settings=document.querySelector<HTMLDetailsElement>(".case-tools details");
      if(settings)settings.open=true;
      const select=document.querySelector<HTMLSelectElement>(".case-env label[data-module] select:enabled:has(option:checked[value=''])")
        ??document.querySelector<HTMLSelectElement>(".case-env select:enabled");
      select?.focus();
      select?.scrollIntoView({block:"center"});
    }}>Выберите окружение в настройках</button>;
}

type Context = { project: string; page: TreePage; me: Me; queued:(jobs:Marker[])=>void; targets:Destinations };
const groups = ["", "Web", "E2E", "API", "Mobile", "Other"];
const endpoint = (code: string) => "/api/projects/" + encodeURIComponent(code) + "/cases";
const params = (values: Record<string, string>) => new URLSearchParams(values).toString();

export function CasePage({ me }: { me: Me }) {
  const [url, setUrl] = useSearchParams();
  const projects = useLoad(() => getJson<Project[]>("/api/projects"), []);
  const project = url.get("project") ?? projects.data?.[0]?.code ?? "";
  const [input, setInput] = useState(url.get("q") ?? "");
  const q = url.get("q") ?? "";
  const [slot, setSlot] = useState<HTMLDivElement|null>(null);
  const [refresh, reload] = useState(0);
  function update(fields: Record<string, string>, replace = false) {
    const next = new URLSearchParams(url);
    for (const [key, value] of Object.entries(fields)) value ? next.set(key, value) : next.delete(key);
    setUrl(next, {replace});
  }
  useEffect(() => { setInput(q); }, [q]);
  useEffect(() => {
    if (input === q) return;
    const timer = setTimeout(() => update({q: input, id: "", source:"", node:"", offset: ""}, true), 350);
    return () => clearTimeout(timer);
  }, [input, url]);
  const kind = url.get("kind") ?? "";
  const filter:Record<string,string> = {id:"", source:"", node:"", offset:"",ref:""};
  for(const name of url.keys())if(name.startsWith("ref."))filter[name]="";
  const owner=projectOwner(projects.data??[],project);
  const profiles=owner?.profiles;
  const requested=url.get("profile")||((owner && owner.code!==project)?project:"");
  const candidates=profiles?.filter(v=>v.directions.includes(kind))??[];
  // Старые ссылки с одной веткой относятся к одному репозиторию.
  const defaultScope=profiles && !url.has("ref") && (!kind||candidates.length!==1)
    ?"*":candidates[0]?.code??project;
  const scope=profiles && (requested==="*"||profiles.some(v=>v.code===requested))?requested:defaultScope;
  const repositories=scope==="*" ? profiles??[] : [{code:scope,title:scope}];
  function chooseProfile(code:string,direction:string){
    update({...filter,project:owner?.code??project,profile:code,kind:direction,verdict:""});
  }
  function chooseKind(direction:string){
    if(!profiles){
      update({kind:direction,id:"",node:"",source:"",offset:"",verdict:""});
      return;
    }
    const supported=profiles.filter(v=>v.directions.includes(direction));
    const next=direction && supported.length===1?supported[0].code:"*";
    if(next===scope)update({kind:direction,id:"",node:"",source:"",offset:"",verdict:"",profile:next});
    else chooseProfile(next,direction);
  }
  return <div className="case-page">
    <Loaded state={projects}>{list => !list.length ? <p>Нет проектов.</p> : <div className="case-grid">
      <section className="case-tools" aria-label="Настройки тестов">
        <header>
          <button aria-label="Обновить" onClick={() => reload(refresh + 1)} title="Обновить каталог и результаты">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11a8 8 0 1 0-2 6M20 5v6h-6"/></svg>
          </button>
        </header>
        <details open>
          <summary><h1>Тесты</h1><span>Настройки</span></summary>
          <div className="case-config">
            <div className="case-fields filter-bar" role="group" aria-label="Проект и исполнитель">
              <label>Проект <select value={owner?.code??project} onChange={e => update({...filter, project: e.target.value, profile:"", ref: "", verdict:""})}>
                <option value="*">Все проекты</option>
                {list.map(p => <option key={p.code} value={p.code}>{p.title}{p.title.endsWith(p.code)?"":" · "+p.code}</option>)}
              </select></label>
              {profiles && <label className="case-ref">Исполнитель тестов<select value={scope}
                onChange={e=>chooseProfile(e.target.value,e.target.value==="*"||profiles.find(v=>v.code===e.target.value)?.directions.includes(kind)?kind:"")}>
                {profiles.map(v=><option key={v.code} value={v.code}>{v.title} · {v.runner}</option>)}
                <option value="*">Все исполнители</option>
              </select></label>}
            </div>
            <div className="segments" role="group" aria-label="Направление">{groups.map(g =>
              <button key={g} aria-pressed={g===kind} onClick={()=>chooseKind(g)}>{g === "Other" ? "Прочие" : g || "Все"}</button>)}</div>
            <div ref={setSlot} className="case-fields"/>
          </div>
        </details>
        <label className="case-search">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
          <input type="search" aria-label="Поиск по сценарию, ID, требованию, приоритету или метке"
            placeholder="Сценарий, ID, требование или метка" maxLength={300} value={input} onChange={e => setInput(e.target.value)}/>
        </label>
      </section>
      <SettingsSlot.Provider value={slot}>
        {project==="*" ?
          <div className="case-right"><AcrossProjects key={refresh} list={list} q={q} kind={kind} /></div> :
          <Inventory key={JSON.stringify([repositories.map(r=>r.code),refresh])} repositories={repositories} me={me} />}
      </SettingsSlot.Provider>
    </div>}</Loaded>
  </div>;
}

function AcrossProjects({list:owners, q, kind}: {list: Project[]; q: string; kind: string}) {
  const list = useMemo(()=>owners.flatMap(p=>p.profiles?.map(v=>({code:v.code,title:p.title+" · "+v.title}))??[p]),[owners]);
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

type Repo = {code:string;title:string};
type Source = {project:string;title:string;page:TreePage};
function Inventory({repositories,me}:{repositories:Repo[];me:Me}) {
  const [url,setUrl]=useSearchParams();
  const multi=repositories.length>1;
  const branches=useLoad(()=>Promise.all(repositories.map(async r=>({
    ...r, field:multi?"ref."+r.code:"ref",
    ...await getJson<Branches>(endpoint(r.code)+"/branches")
  }))),[JSON.stringify(repositories.map(r=>r.code))]);
  return <Loaded state={branches}>{list=>{
    const refs=Object.fromEntries(list.map(b=>[b.field,url.get(b.field)||b.current||""]));
    const q=url.get("q")||"", kind=url.get("kind")||"";
    const queries=list.map(b=>({project:b.code,title:b.title,args:params({ref:refs[b.field],q,...(kind?{kind}:{})})}));
    function pick(fields:Record<string,string>){
      const next=new URLSearchParams(url);
      if(!next.has("project"))next.set("project",repositories[0].code);
      if(multi)next.set("profile","*");
      for(const [key,value] of Object.entries({...refs,...fields}))value?next.set(key,value):next.delete(key);
      setUrl(next);
    }
    const missing=list.filter(b=>!refs[b.field]);
    return <>
      <SettingsFields>{list.map(b=><label key={b.code} className="case-ref">Ветка тестов{multi?" · "+b.title:""}
        <select title={refs[b.field]} value={refs[b.field]} onChange={e=>pick({[b.field]:e.target.value,id:"",source:"",node:"",offset:""})}>
          {b.refs.map(v=><option key={v} value={v}>{v}</option>)}
        </select>
        {b.empty_ref && refs[b.field]===b.current && <span className="sub">В ветке {b.empty_ref} нет наборов. Показана последняя ветка с наборами · {b.current}.</span>}
      </label>)}</SettingsFields>
      {missing.length?<p className="message">Репозиторий тестов еще не подключен · {missing.map(b=>b.title).join(", ")}. Выберите доступного исполнителя.</p>:
        <Results key={JSON.stringify(queries)} {...{queries,me,pick}}/>}
    </>;
  }}</Loaded>;
}

type Leaf = Summary & {tree:string[];module:string};
type TreePage = Omit<Page,"items"> & {items:Leaf[]; bindings:Record<string,string[]>; screens:Screen[]; modules:Module[]; owner:string; shared:{name:string;title:string;envs:string[]}[]};
type Entry = Leaf & {project:string;identity:string};
type Folder = {name:string; path:string[]; key:string; children:Map<string,Folder>; leaves:Entry[]; ids:string[]};
type Marker = {id:number; ids:string[]; target:string; suite:string; env:string; status:string; run:string|null; score?:{total:number;passed:number;failed:number}};
function scopedJob(project:string,j:Marker){
  return {...j,project,ids:j.ids.map(id=>scopedId(project,id))};
}
const status:Record<string,string> = {queued:"В очереди", running:"Выполняется", done:"Завершено", failed:"Ошибка", cancelled:"Отменено"};
const active = (j:Marker) => ["queued","running"].includes(j.status);
function indexTree(items:Entry[]) {
  const nodes = new Map<string,Folder>();
  function folder(name:string,path:string[]):Folder {
    const key=JSON.stringify(path);
    const node:Folder={name,path,key,children:new Map(),leaves:[],ids:[]};
    nodes.set(key,node);
    return node;
  }
  const root=folder("Все тесты",[]);
  for (const leaf of [...items].sort((a,b)=>(a.documented?a.identity:a.title).localeCompare(b.documented?b.identity:b.title,"ru",{numeric:true}))) {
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
function Results({queries,me,pick}:{queries:{project:string;title:string;args:string}[];me:Me;pick:Pick}) {
  const state=useLoad(()=>Promise.all(queries.map(async ({project,title,args})=>{
    try{
      const page=await getJson<TreePage>(endpoint(project)+"/tree?"+args);
      return {project,title,page};
    }catch(e){throw new Error(title+" · "+(e as Error).message)}
  })),[JSON.stringify(queries)]);
  return <Loaded state={state}>{sources=>{
    const total=sources.reduce((n,s)=>n+s.page.total,0);
    const size=sources.reduce((n,s)=>n+s.page.size,0);
    return <>
      <SettingsFields><div className="case-version sub">
        <span>Найдено {total} из {size}</span>
        {sources.map(({project,page})=><span key={project} title={page.commit??undefined}>
          {page.runner} · {page.commit?.slice(0,12)??"без Git"}
        </span>)}
      </div></SettingsFields>
      <div className="case-alerts">
        {sources.map(({project,page})=>page.issues.length>0&&<details className="message" key={project}>
          <summary>{project} · Не удалось разобрать наборы ({page.issues.length})</summary>{page.issues.join(", ")}
        </details>)}
        {!size && <p className="message">Нет доступных наборов. Проверьте ветку и папку suites.</p>}
        {size>0 && !total && <p className="message">Нет совпадений. Измените поиск или направление.</p>}
      </div>
      {total>0 && <Explorer {...{sources,me,pick}}/>}
    </>;
  }}</Loaded>;
}

function Explorer({sources,me,pick}:{sources:Source[];me:Me;pick:Pick}) {
  const [url]=useSearchParams();
  const multi=sources.length>1;
  const items=useMemo(()=>sources.flatMap(({project,page})=>page.items.map(i=>({
    ...i,project,identity:i.id,id:scopedId(project,i.id)
  }))),[sources]);
  const byId=useMemo(()=>new Map(items.map(i=>[i.id,i])),[items]);
  const duplicateIds=useMemo(()=>{
    const seen=new Set<string>(), duplicates=new Set<string>();
    for(const i of items){
      if(seen.has(i.identity))duplicates.add(i.identity);
      seen.add(i.identity);
    }
    return duplicates;
  },[items]);
  const sharedStands=sources[0].page.shared;
  const [expanded,expand]=useState(new Set<string>());
  const [jobs,show]=useState<(Marker & {project:string})[]>([]);
  const [watch,view]=useState<number>();
  const [stale,warn]=useState(false);
  const [revision,refresh]=useState(0);
  const [screen,selectScreen]=useState("");
  const [screenSession,newSession]=useState(0);
  const memory=(project:string)=>"test-targets/"+me.name+"/"+project;
  const standMemory="test-stand/"+me.name+"/"+sources[0].page.owner;
  const [shared,share]=useState(()=>sharedStands.length?restore(standMemory).stand||"":"");
  const [saved,store]=useState(()=>Object.fromEntries(sources.map(s=>[s.project,restore(memory(s.project))])));
  const [notice,say]=useState("");
  const scopes=useMemo(()=>sources.map(({project,title,page})=>{
    const stand=page.shared.find(s=>s.name===shared);
    const targets:Destinations=Object.fromEntries(page.modules.map(m=>{
      const options=m.options.filter(t=>stand?.envs.includes(t.key));
      return [m.prefix,shared?(options.length===1?options[0]:undefined):m.options.find(t=>t.key===saved[project]?.[m.prefix])];
    }));
    const filters=new URLSearchParams({ref:page.ref,snapshot:page.snapshot});
    if(Object.values(targets).some(Boolean)){
      for(const m of page.modules)for(const t of m.options){
        if(!targets[m.prefix]||targets[m.prefix]?.key===t.key)filters.append("env",t.key);
      }
    }
    const targetKeys=JSON.stringify(Object.fromEntries(Object.entries(targets)
      .filter(([,dest])=>dest).map(([prefix,dest])=>[prefix,dest!.key])));
    const outcomesUrl=endpoint(project)+"/outcomes?"+params({ref:page.ref,snapshot:page.snapshot,targets:targetKeys});
    const activityUrl=endpoint(project)+"/activity?"+filters;
    return {project,title,page,targets,targetKeys,outcomesUrl,activityUrl};
  }),[sources,saved,shared]);
  function save(next:typeof saved,name:string,opening=false){
    store(next);
    share(name);
    try{
      for(const s of sources)localStorage.setItem(memory(s.project),JSON.stringify(next[s.project]));
      if(sharedStands.length)localStorage.setItem(standMemory,JSON.stringify({stand:name}));
    }catch{/* Выбор действует до закрытия страницы. */}
    view(undefined);
    if(!opening){
      selectScreen("");
      newSession(n=>n+1);
    }
    say("");
  }
  function remember(project:string,prefix:string,key:string,opening=false){
    save({...saved,[project]:{...saved[project],[prefix]:key}},"",opening);
  }
  const screens=scopes.filter(s=>s.page.items.some(i=>i.kind==="Web"||i.kind==="E2E"))
    .flatMap(({project,page,targets})=>page.screens.filter(s=>shared
    ?s.environments.some(env=>page.shared.find(v=>v.name===shared)?.envs.includes(env))
    :!Object.values(targets).some(Boolean)||Object.values(targets).some(t=>t&&s.environments.includes(t.key))
  ).map(s=>({...s,project})));
  const chosen=screens.find(s=>s.url===screen)??screens[0];
  function chooseScreen(s:Screen){
    const code=screens.find(x=>x.url===s.url)?.project;
    const scope=scopes.find(v=>v.project===code)!;
    const envs=scope.page.modules.flatMap(m=>m.options.filter(t=>s.environments.includes(t.key)).map(t=>[m.prefix,t.key]));
    if(!shared&&envs.length===1&&scope.targets[envs[0][0]]?.key!==envs[0][1])remember(scope.project,envs[0][0],envs[0][1],true);
    selectScreen(s.url);
    say("");
  }
  const outcomes=useOutcomes(scopes,jobs.filter(j=>j.score).map(j=>j.id).join(","));
  const data=outcomes.data;
  const verdictQuery=url.get("verdict")||"";
  const verdicts=useMemo(()=>Object.keys(outcomeTypes).filter(k=>verdictQuery.split(",").includes(k)),[verdictQuery]);
  const matches=useMemo(()=>!verdicts.length?items:!data?[]:items.filter(
    i=>verdicts.includes(data.latest[i.id]?.verdict??"none")
  ),[items,data,verdicts]);
  const {nodes,root}=useMemo(()=>indexTree(matches),[matches]);
  const group=matches.length?nodes.get(url.get("node")||""):undefined;
  const id=url.get("id"), source=url.get("source");
  const overview=multi&&!id&&!group&&!url.get("kind")&&!url.get("q")&&!verdicts.length;
  const leaf=group||overview?undefined:id?matches.find(i=>i.identity===id&&(!source||source===i.project))
    ??(verdicts.length?matches[0]:undefined):matches[0];
  const path=group?.path??leaf?.tree??[];
  const selected=JSON.stringify(path);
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
        const rows=(await Promise.all(scopes.map(async s=>
          (await getJson<Marker[]>(s.activityUrl)).map(j=>scopedJob(s.project,j))))).flat();
        if(!alive)return;
        if(rows.some(active))delay=1800;
        show(rows);warn(false);
      }catch{if(alive)warn(true)}
      if(alive)timer=window.setTimeout(poll,delay);
    }
    poll();
    return ()=>{alive=false;clearTimeout(timer)};
  },[scopes,revision]);
  function queued(s:Source,rows:Marker[]) {
    show(old=>[...rows.map(j=>scopedJob(s.project,j)),...old.filter(x=>!rows.some(r=>r.id===x.id))]);
    refresh(v=>v+1);
    if(s.page.runner==="pytest" && path[0]!=="API")view(rows[0].id);
  }
  const running=new Map<string,Marker>(), latest=new Map<string,Marker>();
  const visible=jobs.filter(j=>{
    const dest=destination(scopes.find(s=>s.project===j.project)!.targets,j.suite);
    return !dest||dest.key===j.env;
  });
  for(const j of visible)for(const key of j.ids){
    if(active(j)&&(!running.has(key)||j.status==="running"))running.set(key,j);
    if(!latest.has(key))latest.set(key,j);
  }
  function choose(node:Folder){
    say("");
    pick({node:node.key,id:"",source:""});
    expand(old=>new Set(old).add(node.key));
  }
  function locate(token:string){
    const dest=scopes.find(s=>s.project===chosen?.project)?.page.bindings[token];
    const node=dest && nodes.get(JSON.stringify(dest));
    if(node)choose(node);
    else say(dest?"Нет тестов для «"+dest.join(" › ")+"» в текущей выборке.":"Для элемента пока нет привязки.");
  }
  function branch(n:Folder):ReactNode{
    const open=expanded.has(n.key);
    const count=n.ids.filter(key=>running.get(key)?.status==="running").length;
    const queuedCount=n.ids.filter(key=>running.get(key)?.status==="queued").length;
    return <div key={n.key} className="case-branch">
      <div className="case-folder">
        <button aria-label={(open?"Свернуть ":"Раскрыть ")+n.name} aria-expanded={open} onClick={()=>{
          const next=new Set(expanded);open?next.delete(n.key):next.add(n.key);expand(next);
        }}>{open?"−":"+"}</button>
        <button aria-pressed={group===n} onClick={()=>choose(n)}><strong>{n.name}</strong>
          {!!count && <span className="case-badge" data-state="running" title="Выполняются">▶ {count}</span>}
          {!!queuedCount && <span className="case-badge" data-state="queued" title="В очереди">○ {queuedCount}</span>}<OutcomeBar ids={n.ids} data={data}/><span className="sub">{n.ids.length}</span></button>
      </div>
      {open && <div className="case-children">
        {Array.from(n.children.values()).sort((a,b)=>a.name.localeCompare(b.name,"ru")).map(branch)}
        {n.leaves.map(i=>{
          const j=running.get(i.id)||latest.get(i.id);
          const last=data?.latest[i.id], bugs=data?.bugs[i.id]??[];
          return <button key={i.id} className="case-choice" data-verdict={last?.verdict} aria-pressed={i===leaf} onClick={()=>{
            say("");pick({id:i.identity,source:multi?i.project:"",node:""});
            if(matchMedia("(max-width:810px)").matches)document.getElementById("case-detail")?.scrollIntoView();
          }}>
            <span className="case-leaf">
              {data&&<LastResult last={last}/>}
              <span>{duplicateIds.has(i.identity)&&<span className="sub">{i.project} · </span>}{i.documented&&<span className="sub">{i.identity} · </span>}<strong>{i.title}</strong></span>
              {!!bugs.length&&<span className="case-issue" title={bugs.map(b=>b.id+" · "+b.title).join("\n")}>Баги {bugs.length}</span>}
            </span>
            {j&&j.status!=="done"&&<span data-state={j.status} className="case-badge">{status[j.status]} №{j.id}</span>}
          </button>})}
      </div>}
    </div>;
  }
  const ids=new Set(group?.ids??(leaf?[leaf.id]:[]));
  const related=visible.filter(j=>j.ids.some(key=>ids.has(key)));
  const shown=related.filter(active);
  const last=related.find(j=>!active(j));
  const current=jobs.find(j=>j.id===watch);
  const selectedItems=[...ids].map(id=>byId.get(id)!);
  const selectedScopes=scopes.flatMap(s=>{
    const localIds=selectedItems.filter(i=>i.project===s.project).map(i=>i.identity);
    return localIds.length?[{...s,localIds,me,queued:(rows:Marker[])=>queued(s,rows)}]:[];
  });
  const selectedScope=selectedScopes[0];
  return <>
    <SettingsFields>
      <div className="case-env">
        {sharedStands.length>0&&<label>Стенд проекта<select value={shared} onChange={e=>save(Object.fromEntries(sources.map(s=>[s.project,{}])),e.target.value)}>
          <option value="">По модулям</option>
          {sharedStands.map(s=><option key={s.name} value={s.name}>{s.title}{!scopes.some(v=>v.page.shared.some(t=>t.name===s.name&&t.envs.length))?" · нет окружения":""}</option>)}
          {shared&&!sharedStands.some(s=>s.name===shared)&&<option value={shared}>Стенд недоступен</option>}
        </select></label>}
        {scopes.map(({project,page,targets})=>page.modules.map(m=><label data-module="" key={scopedId(project,m.prefix)}>Окружение · {m.name}
          <select disabled={!!shared} value={targets[m.prefix]?.key??""} onChange={e=>remember(project,m.prefix,e.target.value)}>
            <option value="">Все окружения · просмотр</option>
            {m.options.map(t=><option key={t.key} value={t.key}>{t.name}</option>)}
          </select>
          {!m.options.length&&<span className="sub">Нет доступных окружений</span>}
          {shared&&!targets[m.prefix]&&<span className="sub">Нет однозначного окружения. Доступен просмотр истории.</span>}
          {!shared&&saved[project]?.[m.prefix]&&!targets[m.prefix]&&<span className="sub">Прежнее окружение недоступно. Уточните выбор.</span>}
        </label>))}
      </div>
    </SettingsFields>
    <div id="case-list">
      <div className="case-key sub">
        <span>Последний прогон каждого теста</span>
        {data?<OutcomeFilter items={items} data={data} values={verdicts}
          change={values=>pick({verdict:values.join(","),id:"",source:""})}/>:!outcomes.error&&"Загрузка…"}
      </div>
      {outcomes.error&&<p role="alert">Не удалось обновить результаты и баги.</p>}
      <div className="case-scroll">{matches.length?branch(root):data?
        <p role="status">Нет тестов с выбранным результатом.</p>:null}</div>
      {stale && <p role="alert">Статусы временно не обновляются.</p>}
    </div>
    <div className="case-right">
      {chosen&&<StandScreen key={screenSession+chosen.url} started={!!screen} screen={chosen} screens={screens} onChoose={chooseScreen} locate={locate}/>}
      <section id="case-detail">
        {notice&&<p role="status" className="message">{notice}</p>}
        {current&&<Frames key={current.id} job={current} close={()=>view(undefined)}/>}
        <div className="case-crumb">{path.map((p,i)=><button key={i} onClick={()=>choose(nodes.get(JSON.stringify(path.slice(0,i+1)))!)}>{p}</button>)}</div>
        <div aria-live="polite">
          {[...shown,...(!group && last && !last.score?[last]:[])].map(j=><div className="case-task" data-state={j.status} key={j.id}>
            <Link to={"/jobs/"+j.id}>Задание №{j.id}</Link> {status[j.status]} · {j.target} · тестов {j.ids.length}
            {j.score&&<span>Весь прогон · {j.score.passed} из {j.score.total} · с ошибками {j.score.failed}</span>}
            {j.run&&(j.score?<Link to={"/runs/"+j.run}>Прогон</Link>:<span>Ожидается импорт отчета</span>)}
            {active(j)&&scopes.find(s=>s.project===j.project)?.page.runner==="pytest"&&watch!==j.id&&<button onClick={()=>view(j.id)}>Смотреть</button>}
          </div>)}
        </div>
        {overview?<div className="case-overview">
          <h2>Все тесты · {root.ids.length}</h2>
          {Array.from(root.children.values()).sort((a,b)=>a.name.localeCompare(b.name)).map(node=>
            <button key={node.key} onClick={()=>choose(node)}>
              <strong>{node.name}</strong><OutcomeBar ids={node.ids} data={data}/><span>{node.ids.length}</span>
            </button>)}
        </div>:group?selectedScopes.map(s=>
          <div key={JSON.stringify([s.project,group.key,s.targetKeys,verdicts.length?s.localIds:null])}>
            {multi&&<div className="sub">{s.title} · {s.page.runner} · {s.page.ref}</div>}
            <GroupView {...s} group={{...group,ids:s.localIds}} filtered={!!verdicts.length}/>
          </div>):
          leaf&&selectedScope?<>
            {multi&&<div className="sub">{selectedScope.title} · {selectedScope.page.runner} · {selectedScope.page.ref}</div>}
            <CardView key={leaf.id} {...selectedScope} id={leaf.identity} outcomes={data} finished={last&&String(last.id)+"/"+String(last.score?.total)}/>
          </>:!matches.length?null:<p>Выбор отсутствует в текущей версии. Выберите группу или тест.</p>}
      </section>
    </div>
  </>;
}

type Plan = {routes:Routes; common:string[]; skipped:string[]; tasks:{suite:string; name:string; items:string[]; destructive:boolean; gate:boolean}[]};
function GroupView({group,project,page,me,queued,targets,filtered}:Context & {group:Folder;filtered:boolean}) {
  const [url]=useSearchParams();
  const [suite,choose]=useState("");

  const [partial,allow]=useState(false);
  const [confirmed,confirm]=useState(false);
  const [error,fail]=useState("");
  const [pending,wait]=useState(false);
  const [sent,done]=useState(false);
  const body={identities:filtered?group.ids:undefined,path:group.path,ref:page.ref,snapshot:page.snapshot,suite:suite||null,q:url.get("q")||"",kind:url.get("kind")||null};
  const can=permits(me,"run.create");
  const state=useLoad(()=>sendJson<Plan>(endpoint(project)+"/plan","POST",body),[suite]);
  return <>
    <h2>{group.name} · {group.ids.length}</h2>
    {filtered&&<p className="sub">Выбраны тесты по результату. Обязательные проверки набора сохраняются.</p>}
    {body.q&&<p className="message">Выполнятся только совпадения поиска «{body.q}».</p>}
    <Loaded state={state}>{plan=>{
      const options=plan.tasks.map(t=>destination(targets,t.suite));
      const dest=options[0];
      const module_envs=dest?.stand_id?{}:Object.fromEntries(Object.entries(targets).filter(([,v])=>v).map(([k,v])=>[k,v!.env]));
      const danger=plan.tasks.some(t=>t.destructive);
      const blocked=danger&&!permits(me,"run.destructive");
      const disabled=pending||!dest||!options.every(Boolean)||blocked||(danger&&!confirmed)|| (!!plan.skipped.length&&!partial)||!plan.tasks.length;
      return <form className="case-launch" onSubmit={e=>{
        e.preventDefault();
        if(disabled||!dest)return;
        wait(true);fail("");
        sendJson<{jobs:Marker[]}>(endpoint(project)+"/launch-group","POST",{...body,module_envs,env:dest.env,stand_id:dest.stand_id,
          destructive:confirmed,allow_partial:partial}).then(r=>{queued(r.jobs);done(true)})
          .catch((e:Error)=>fail(e.message)).finally(()=>wait(false));
      }}>
        <div className="sub">К запуску {group.ids.length-plan.skipped.length} · заданий {plan.tasks.length} · {page.commit?.slice(0,12)||"без Git"}</div>
        {plan.tasks.length>1&&<div className="message">{new Set(plan.tasks.map(t=>t.suite)).size>1?
          "Общего совместимого набора нет. Тесты разнесены по наборам без повторов.":
          "Группа разделена на несколько прогонов по лимиту размера задания."}</div>}
        {plan.common.length>0&&<label>Набор<select disabled={pending} value={suite} onChange={e=>{choose(e.target.value);allow(false);confirm(false);done(false)}}>
          <option value="">Автоматически · общий набор</option>{plan.common.map(s=><option key={s}>{s}</option>)}</select></label>}
        {plan.tasks.map((t,i)=><details key={i}><summary>{t.name} · {t.items.length}{t.gate?" · обязательные проверки":""}{t.destructive?" · разрушающий":""}</summary>
          <p className="sub">{t.suite}</p>
          {t.items.map(id=><div key={id}>{page.items.find(x=>x.id===id)?.title}</div>)}</details>)}
        {!!plan.skipped.length&&<div className="message">Нужен специальный исполнитель · {plan.skipped.join(", ")}
          {!!plan.tasks.length&&can&&<label className="check"><input type="checkbox" checked={partial} onChange={e=>allow(e.target.checked)}/> Запустить только доступные тесты</label>}</div>}
        {page.runner==="pytest"&&<span className="sub">Выполнятся все параметры выбранных функций в указанных наборах.</span>}
        {!can?<p>Запуск недоступен для текущей роли.</p>:!!plan.tasks.length&&<>
          <Destination targets={options}/>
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

function VisitResult({visit}:{visit:Visit}) {
  return <div className="case-verdict">
    <span>Тест <Verdict value={visit.verdict}/>{visit.gate&&<small>обязательная проверка</small>}</span>
    <span>Весь прогон <RunResult run={visit.summary}/></span>
  </div>;
}

function VisitSummary({h,latest=false}:{h:Visit;latest?:boolean}) {
  const variant=h.path.match(/::[^[]+\[(.*)\]$/)?.[1];
  return <div className="case-summary" data-verdict={h.verdict}>
    <div className="case-summary-main">
      <VisitResult visit={h}/>
      <div className="case-links">
        {h.job && <Link to={"/jobs/"+h.job}>№{h.job}</Link>}
        <Link to={"/runs/"+h.run}>Прогон</Link>
        {h.allure && <a href={"/api/runs/"+h.run+"/allure"} target="_blank" rel="noreferrer">Allure ↗</a>}
      </div>
    </div>
    <div className="case-context">
      <span>{latest && "Последний прогон · "}{formatDate(h.when)}</span>
      {h.env && <span>{h.env}</span>}
      {variant && <span>{variant}</span>}
      {h.ms!=null && <span>{h.ms<1000?h.ms+" мс":(h.ms/1000).toLocaleString("ru-RU")+" с"}</span>}
      <details><summary>Детали</summary>
        <div>{h.path}</div>
        <div>{[h.build,h.branch,h.commit,h.version?"Версия "+h.version:"Совпадение по пути"].filter(Boolean).join(" · ")}</div>
      </details>
    </div>
  </div>;
}

function Scenario({item:c}:{item:Card}){
  return <div className="case-plan">
    {c.goal && <p>{c.goal}</p>}
    {c.prerequisites.length>0 && <><h3>До начала</h3><ul>{c.prerequisites.map((x,i)=><li key={i}>{x}</li>)}</ul></>}
    {c.steps.length>0 && <><h3>Действия и ожидаемый результат</h3>
      <ol>{c.steps.map(([action,result],i)=><li key={i}><strong>{action}</strong><div>{result}</div></li>)}</ol></>}
    <SourceOutline value={c.outline} method={c.method} documented={!!c.steps.length}/>
    {c.limits && <p className="sub">{c.limits}</p>}
    <dl>{[["Метод",c.method],["Приоритет",c.priority],["Основания",c.requirements.join(" · ")],["Ресурсы",c.resources.join(" · ")],
      ["Метки",c.tags.join(" · ")],["Исходник",c.source+(c.line?" · строка "+c.line:"")],["Наборы",c.suites.map(s=>s.name).join(" · ")]]
      .map(([k,v])=>v?<div key={k}><dt>{k}</dt><dd>{v}</dd></div>:null)}</dl>
    {!c.documented && <p className="sub">Автоматический ID зависит от имени теста · {c.id}</p>}
  </div>;
}

function Latest({history,execution}:{history:Visit[];execution:string}){
  const [choice,select]=useState<number>();
  const options=history.filter(h=>h.run===history[0]?.run);
  if(!options.length)return <p className="sub">В выбранном окружении еще нет результатов.</p>;
  const priority=["failed","error","unknown","no-checks","skipped","passed"];
  const worst=options.reduce((a,b)=>priority.indexOf(b.verdict)<priority.indexOf(a.verdict)?b:a);
  const h=options.find(h=>h.position===choice)??worst;
  return <>
    {options.length>1 && <label className="case-variants">Вариант
      <select value={h.position} onChange={e=>select(Number(e.target.value))}>
        {options.map(v=><option key={v.position} value={v.position}>
          {(outcomeTypes[v.verdict]??outcomeTypes.unknown)[1]} · {v.path.split("::").at(-1)}
        </option>)}
      </select>
    </label>}
    <VisitSummary h={h} latest/>
    <Execution base={execution} visit={h} latest/>
  </>;
}
function CardView(ctx: Context & {id:string;finished?:string;outcomes?:Outcomes}) {
  const {me, project, page, id} = ctx;
  const [tab, open] = useState("");
  const [onlyFailures, failures] = useState(false);
  const [offset, paginate] = useState(0);
  const module=page.items.find(x=>x.id===id)?.module;
  const target=ctx.targets[module??""];
  const env=target?.key;
  useEffect(()=>paginate(0),[env]);
  const query = params({ref:page.ref, identity:id, snapshot:page.snapshot,...(env?{env}:{})});
  const url = endpoint(project) + "/detail?" + query + "&offset=" + offset;
  const execution = endpoint(project) + "/execution?" + query;
  const state = useLoad(()=>getJson<Detail>(url),[url,ctx.finished]);
  function go(t:string){
    if(t!=="История")paginate(0);
    open(t);
  }
  return <Loaded state={state}>{({item:c, history, more})=>{
    const current=tab||(history.length?"Результат":"Сценарий");
    const bugs=ctx.outcomes?.bugs[scopedId(project,c.id)];
    const visits=history.filter(h=>!onlyFailures||["failed","error"].includes(h.verdict));
    return <div className="case-card">
      <button className="case-back secondary" onClick={()=>document.getElementById("case-list")?.scrollIntoView()}>К списку</button>
      <header className="case-heading">
        <div className="case-meta">
          <b>{c.documented?c.id:c.method||c.kind}</b>
          {c.documented?"Версия "+c.version:"Из исходников"}
          {c.priority && <span>{c.priority}</span>}
        </div>
        {permits(me,"run.create") && <button className="primary case-start" aria-expanded={current==="Запуск"}
          onClick={()=>go(current==="Запуск"?"":"Запуск")}>
          {current==="Запуск"?"Закрыть":<><svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 1 15 8 3 15Z" fill="currentColor"/></svg>Запуск</>}
        </button>}
        <h2>{c.title}</h2>
      </header>
      <CaseBugs items={bugs}/>
      <div className="case-tabs" role="group" aria-label="Раздел карточки">
        {["Результат","Сценарий","История"].map(t=><button type="button" key={t} aria-pressed={current===t} onClick={()=>go(t)}>{t}</button>)}
      </div>
      {current==="История" && <p className="sub case-scope">История · {target?.name||"все окружения"}</p>}
      {!history.length && current==="Сценарий" && <p className="sub">Нет результатов · {target?.name||"все окружения"}</p>}
      {current==="Результат" && <Latest key={history[0]?.run} history={history} execution={execution}/>}
      {current==="Сценарий" && <Scenario item={c}/>}
      {current==="История" && <>
        {!!history.length && <div className="case-line case-history-tools">
          <span>Выполнений на странице · {history.length}</span>
          <label className="check"><input type="checkbox" checked={onlyFailures} onChange={e=>failures(e.target.checked)}/> Только ошибки</label>
        </div>}
        {!visits.length && <p>{history.length?"На этой странице нет ошибок.":"Нет связанных результатов."}</p>}
        {visits.map(h=><article key={h.run+"/"+h.position} className="case-visit">
          <VisitSummary h={h}/>
          <Execution base={execution} visit={h}/>
          {h.bugs.filter(b=>!bugs?.some(x=>x.id===b)).map(b=><Link key={b} to={"/bugs/"+b}>Баг прогона · {b} </Link>)}
        </article>)}
        {(!!offset||more) && <div className="case-line"><button disabled={!offset} onClick={()=>paginate(offset-30)}>Новее</button><button disabled={!more} onClick={()=>paginate(offset+30)}>Старее</button></div>}
      </>}
      {current==="Запуск" && permits(me,"run.create") && <><h3>Условия запуска</h3><Launch key={env} {...ctx} item={c}/></>}
    </div>;
  }}</Loaded>;
}

function Launch({item, page, me, project, queued,targets}:Context & {item:Card}) {
  const [suite, choose] = useState(item.suites.find(s=>!s.hidden && !s.destructive) ?? item.suites.find(s=>!s.hidden));
  const [variant, select] = useState("");

  const [confirmed, confirm] = useState(false);
  const [pending, wait] = useState(false);
  const [error, fail] = useState("");
  if (!suite) return <p className="message">Для запуска требуется специальный исполнитель проекта. Прямой запуск скрыт в настройках набора.</p>;
  const variants = item.variants[suite.path] || [];
  const blocked = suite.destructive && !permits(me,"run.destructive");
  const dest=destination(targets,suite.path);
  return <form className="case-launch" onSubmit={e=>{
      e.preventDefault();
      if(pending || !dest || blocked || (suite.destructive&&!confirmed)) return;
      wait(true); fail("");
      sendJson<Job>(endpoint(project)+"/launch","POST",{ref:page.ref, snapshot:page.snapshot, identity:item.id,
        suite:suite.path, env:dest.env, stand_id:dest.stand_id, destructive:confirmed, variant:variant||null})
        .then(j=>queued([{...j,run:j.run_id,ids:[item.id],suite:suite.path,env:dest.key}])).catch((err:Error)=>fail(err.message)).finally(()=>wait(false));
    }}>
      <label>Набор<select disabled={pending} value={suite.path} onChange={e=>{
        choose(item.suites.find(s=>s.path===e.target.value));select("");confirm(false);fail("");
      }}>{item.suites.map(s=><option key={s.path} disabled={s.hidden} value={s.path}>{s.name}{s.hidden?" · специальный запуск":""}</option>)}</select></label>
      <Destination targets={[dest]}/>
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
}
