import { useState } from "react";
import { Thumbnail, Gallery, type Shot } from "./case-gallery";
import { getJson } from "./api";
import { Loaded, useLoad, Verdict } from "./common";

type Step = { name:string; depth:number; stage:string; status:string|null; image:boolean; screenshot?:string };
type Check = { name:string; status:string; message:string };
type Call = { method:string; url:string; code:number|null };
type Http = Call & { request:string|null; response:string|null; request_headers:string; response_headers:string; calls:Call[] };
type Evidence = { notes:string[]; checks:Check[]; steps:Step[]; http:Http|null };
export type Outline = { notes:string[]; url?:string; template?:string };

export function SourceOutline({value,method,documented}:{value?:Outline;method:string|null;documented:boolean}) {
  if(!value || !(value.notes.length || value.url || value.template)) return null;
  return <details className="case-proof" open={!documented}>
    <summary>{method?"Что проверяет запрос · из коллекции":"Вызовы и проверки в коде теста"}</summary>
    {value.url && <strong>{method} {value.url}</strong>}
    {method ? value.notes.map((text,i)=><p key={i}>{text}</p>) :
      <><p className="sub">Прямые вызовы и assert в порядке строк. Условия, циклы и вложенные функции не раскрыты.</p>
        <pre>{value.notes.join("\n")}</pre></>}
    {value.template && <details><summary>Шаблон тела запроса</summary><pre>{value.template}</pre></details>}
  </details>;
}

function Exchange({http:h}:{http:Http}) {
  return <>
    <h3>Обмен HTTP</h3>
    {h.calls.length>0 && <details><summary>Вспомогательные запросы · {h.calls.length}</summary>
      {h.calls.map((c,i)=><p key={i}>{c.method} {c.url} → {c.code??"нет кода ответа"}</p>)}
    </details>}
    {!h.method && h.code===null ? <p>Отправка запроса не зафиксирована.</p> : <>
      <div className="case-line"><strong>{h.method} {h.url}</strong><strong>{h.code??"Нет кода ответа"}</strong></div>
      <div className="case-http">
        {([["Запрос",h.request,h.request_headers],["Ответ",h.response,h.response_headers]] as const).map(([name,text,headers])=>
          <section key={name}><strong>{name}</strong>
            <pre>{text??(name==="Ответ" && h.code===null?"Ответ не зафиксирован":"Тело пустое или не записано")}</pre>
            {headers && <details><summary>Заголовки</summary><pre>{headers}</pre></details>}
          </section>)}
      </div>
      <p className="sub">Чувствительные поля и значения параметров URL скрыты.</p>
    </>}
  </>;
}

function EvidenceBody({url}:{url:string}) {
  const state = useLoad(()=>getJson<Evidence>(url),[url]);
  const [current,view] = useState<number>();
  return <Loaded state={state}>{({notes,checks,steps,http})=>{
    const shots:Shot[] = [];
    const events = steps.map(step=>{
      const index=step.screenshot ? shots.push({
        name:step.name,
        src:url.replace("/execution?", "/execution/screenshot?")+"&image="+encodeURIComponent(step.screenshot)
      })-1 : null;
      return {...step,index};
    });
    function stage(id:string,label:string) {
      const rows=events.filter(s=>s.stage===id);
      if(!rows.length)return null;
      const list=rows.map((s,i)=><div key={i} className="case-event" style={{marginInlineStart:s.depth*10}}>
        <span className="case-number">{i+1}</span>
        <div className="case-event-name">
          {s.status && <Verdict value={s.status==="broken"?"error":s.status}/>}
          <span>{s.name}</span>
          {s.image && s.index===null && <small>Снимок недоступен</small>}
        </div>
        {s.index!==null && <Thumbnail shot={shots[s.index]} show={()=>view(s.index!)}/>}
      </div>);
      return id==="steps" ? <section className="case-steps">
        <h3>{label} <small>{rows.length}</small></h3>{list}
      </section> : <details className="case-fixture"><summary>{label} · {rows.length}</summary>{list}</details>;
    }
    return <div className="case-proof case-actual">
      {notes.map(text=><p className="sub" key={text}>{text}</p>)}
      {!!shots.length && <button type="button" className="case-photos" onClick={()=>view(0)}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m4 19 5-5 3 3 4-5 5 6"/>
        </svg>Скриншоты · {shots.length}
      </button>}
      {stage("steps","Шаги")}
      {!!checks.length && <section>
        <h3>Проверки <small>{checks.filter(c=>c.status==="passed").length} из {checks.length} пройдено</small></h3>
        {checks.map((c,i)=><div key={i} className="case-event"><Verdict value={c.status}/>
          <span>{c.name}{c.message && <pre>{c.message}</pre>}</span></div>)}
      </section>}
      {http && <Exchange http={http}/>}
      {stage("setup","Подготовка")}
      {stage("teardown","Завершение")}
      {!checks.length&&!steps.length&&!http&&!notes.length && <p className="sub">Шаги и проверки не записаны.</p>}
      {current!==undefined && <Gallery start={current} shots={shots} close={()=>view(undefined)}/>}
    </div>;
  }}</Loaded>;
}

export function Execution({base,visit,latest=false}:{base:string;visit:{run:string;position:number};latest?:boolean}) {
  const [expanded,expand]=useState(false);
  const url=base+"&run="+encodeURIComponent(visit.run)+"&position="+visit.position;
  if(latest)return <EvidenceBody key={url} url={url}/>;
  return <details className="case-proof case-history-proof" onToggle={e=>expand(e.currentTarget.open)}>
    <summary>Шаги, проверки и обмен</summary>
    {expanded && <EvidenceBody key={url} url={url}/>}
  </details>;
}
