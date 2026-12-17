import { useState } from "react";
import { getJson } from "./api";
import { Loaded, useLoad, Verdict } from "./common";

type Step = { name:string; depth:number; stage:string; status:string|null; image:boolean };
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
    <h4>Обмен HTTP · results.json</h4>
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

function EvidenceBody({url,allure}:{url:string;allure?:string}) {
  const state = useLoad(()=>getJson<Evidence>(url),[url]);
  return <Loaded state={state}>{({notes,checks,steps,http})=>{
    const stages = [["setup","Подготовка"],["steps","Шаги"],["teardown","Завершение"]];
    return <>
      {notes.map(text=><p className="sub" key={text}>{text}</p>)}
      {stages.map(([id,label])=>{
        const rows=steps.filter(s=>s.stage===id);
        if(!rows.length)return null;
        return <details key={id} open={id==="steps"}>
          <summary>{label} · Allure · {rows.length}</summary>
          {rows.map((s,i)=><div key={i} className="case-event" style={{marginLeft:s.depth*12}}>
            {s.status && <Verdict value={s.status==="broken"?"error":s.status}/>}
            {s.image && <small>Снимок</small>}<span>{s.name}</span>
          </div>)}
        </details>;
      })}
      {checks.length>0 && <details open>
        <summary>Проверки · results.json · {checks.length}</summary>
        {checks.map((c,i)=><div key={i} className="case-event"><Verdict value={c.status}/>
          <span>{c.name}{c.message && <pre>{c.message}</pre>}</span></div>)}
      </details>}
      {!checks.length && !steps.some(s=>s.stage==="steps" && s.status) && <p className="sub">Отдельные результаты проверок не записаны.</p>}
      {http ? <Exchange http={http}/> : <p className="sub">Нет записи HTTP-обмена для этого выполнения.</p>}
      {allure && <a target="_blank" rel="noreferrer" href={allure}>Полный отчет Allure ↗</a>}
    </>;
  }}</Loaded>;
}

export function Execution({base,visit,latest=false}:{base:string;visit:{run:string;position:number;allure:boolean};latest?:boolean}) {
  const [expanded,expand]=useState(latest);
  const url=base+"&run="+encodeURIComponent(visit.run)+"&position="+visit.position;
  return <details className="case-proof" open={expanded} onToggle={e=>expand(e.currentTarget.open)}>
    <summary>{latest?"Последнее выполнение · ":""}Шаги, проверки и обмен</summary>
    {expanded && <EvidenceBody key={url} url={url} allure={visit.allure?"/api/runs/"+encodeURIComponent(visit.run)+"/allure":undefined}/>}
  </details>;
}
