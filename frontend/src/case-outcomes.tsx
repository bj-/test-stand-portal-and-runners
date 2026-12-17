import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { getJson } from "./api";
import { formatDate, Severity } from "./common";

type Last = {verdict:string; run:string; env:string|null; when:string|null; variants:number};
type LinkInfo = {id:string; title:string; status:string|null; severity:string|null;run:string|null};
export type Outcomes = {latest:Record<string,Last>; bugs:Record<string,LinkInfo[]>};
export const outcomeTypes:Record<string,[string,string]> = {
  failed:["✕","Упал"],error:["!","Ошибка"],passed:["✓","Прошел"],skipped:["–","Пропущен"],
  "no-checks":["○","Без проверок"],unknown:["?","Неизвестный результат"],none:["○","Нет результата"]
};

// Два исполнителя могут иметь одинаковые ID. За пределами дерева API получает исходный ID.
export const scopedId=(project:string,id:string)=>JSON.stringify([project,id]);

export function useOutcomes(scopes:{project:string;outcomesUrl:string}[], changed:string) {
  const url=JSON.stringify(scopes.map(s=>s.outcomesUrl));
  const [response,update]=useState<{key:string;data:Outcomes}>();
  const [error,fail]=useState(false);
  useEffect(()=>{
    let stopped=false,timer=0;
    async function read(){
      try{
        const results=await Promise.all(scopes.map(s=>getJson<Outcomes>(s.outcomesUrl)));
        const data:Outcomes={latest:{},bugs:{}};
        results.forEach((part,i)=>{
          const project=scopes[i].project;
          for(const [id,last] of Object.entries(part.latest))data.latest[scopedId(project,id)]=last;
          for(const [id,bugs] of Object.entries(part.bugs))data.bugs[scopedId(project,id)]=bugs;
        });
        if(!stopped){update({key:url,data});fail(false)}
      }catch{if(!stopped)fail(true)}
      if(!stopped)timer=window.setTimeout(read,60000);
    }
    read();
    return ()=>{stopped=true;clearTimeout(timer)};
  },[scopes,url,changed]);
  return {data:response?.key===url?response.data:undefined,error};
}

export function OutcomeBar({ids,data}:{ids:string[];data?:Outcomes}){
  if(!data)return null;
  const counts:Record<string,number>={};
  for(const id of ids){
    const value=data.latest[id]?.verdict??"none";
    counts[value]=(counts[value]||0)+1;
  }
  const keys=Object.keys(outcomeTypes).filter(k=>counts[k]);
  const title=keys.map(k=>outcomeTypes[k][1]+" · "+counts[k]).join(", ");
  return <span className="case-bar" role="img" title={title} aria-label={title}>
    {keys.map(k=><span key={k} data-verdict={k} style={{flex:counts[k]}}/>)}
  </span>;
}

export function LastResult({last}:{last?:Last}){
  const value=last?.verdict??"none";
  const [symbol,label]=outcomeTypes[value]??outcomeTypes.unknown;
  const title=last?[label,formatDate(last.when),last.env,last.variants>1?"Вариантов "+last.variants:"",last.run].filter(Boolean).join(" · "):label;
  return <span className="case-symbol" data-verdict={value} role="img" title={title} aria-label={title}>{symbol}</span>;
}

export function CaseBugs({items}:{items?:LinkInfo[]}){
  const location=useLocation();
  if(!items?.length)return null;
  function bug(b:LinkInfo){
    return <div key={b.id} className="case-bug">
      <Link to={"/bugs/"+b.id} state={{fromCase:location.pathname+location.search}}>{b.id}</Link>
      {b.severity&&<Severity value={b.severity}/>}
      {b.status&&<span className="sub">{b.status}</span>}
      <span>{b.title}</span>
      {b.run&&<Link to={"/runs/"+b.run}>Исходный прогон</Link>}
    </div>;
  }
  return <section className="case-bugs" aria-label="Связанные баги">
    {bug(items[0])}
    {items.length>1 && <details><summary>Еще багов · {items.length-1}</summary>{items.slice(1).map(bug)}</details>}
  </section>;
}

export function OutcomeFilter({items,data,values,change}:{
  items:{id:string}[]; data:Outcomes; values:string[]; change:(v:string[])=>void
}){
  const counts:Record<string,number>={};
  for(const item of items){
    const key=data.latest[item.id]?.verdict??"none";
    counts[key]=(counts[key]??0)+1;
  }
  return <div role="group" aria-label="Результат теста" className="case-filters">
    {["passed","failed","error","none","skipped","no-checks","unknown"].map(key=>{
      const active=values.includes(key);
      if(!active && !counts[key] && ["skipped","no-checks","unknown"].includes(key))return null;
      const [icon,label]=outcomeTypes[key];
      return <button key={key} type="button" data-verdict={key} aria-pressed={active}
        disabled={!counts[key]&&!active} onClick={()=>change(active?values.filter(k=>k!==key):[...values,key])}>
        {icon} {label} · {counts[key]??0}
      </button>;
    })}
    {!!values.length&&<button type="button" onClick={()=>change([])}>Сбросить</button>}
  </div>;
}
