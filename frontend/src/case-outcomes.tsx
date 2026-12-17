import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { getJson } from "./api";
import { formatDate, Severity } from "./common";

type Last = {verdict:string; run:string; env:string|null; when:string|null; variants:number};
type LinkInfo = {id:string; title:string; status:string|null; severity:string|null;run:string|null};
export type Outcomes = {latest:Record<string,Last>; bugs:Record<string,LinkInfo[]>};
const types:Record<string,[string,string]> = {
  failed:["✕","Упал"],error:["!","Ошибка"],passed:["✓","Прошел"],skipped:["–","Пропущен"],
  "no-checks":["○","Без проверок"],unknown:["?","Неизвестный результат"],none:["○","Нет результатов"]
};

export function useOutcomes(url:string, changed:string) {
  const [response,update]=useState<{key:string;data:Outcomes}>();
  const [error,fail]=useState(false);
  useEffect(()=>{
    let stopped=false,timer=0;
    async function read(){
      try{
        const data=await getJson<Outcomes>(url);
        if(!stopped){update({key:url,data});fail(false)}
      }catch{if(!stopped)fail(true)}
      if(!stopped)timer=window.setTimeout(read,60000);
    }
    read();
    return ()=>{stopped=true;clearTimeout(timer)};
  },[url,changed]);
  return {data:response?.key===url?response.data:undefined,error};
}

export function OutcomeBar({ids,data}:{ids:string[];data?:Outcomes}){
  if(!data)return null;
  const counts:Record<string,number>={};
  for(const id of ids){
    const value=data.latest[id]?.verdict??"none";
    counts[value]=(counts[value]||0)+1;
  }
  const keys=Object.keys(types).filter(k=>counts[k]);
  const title=keys.map(k=>types[k][1]+" · "+counts[k]).join(", ");
  return <span className="case-bar" role="img" title={title} aria-label={title}>
    {keys.map(k=><span key={k} data-verdict={k} style={{flex:counts[k]}}/>)}
  </span>;
}

export function LastResult({last}:{last?:Last}){
  const value=last?.verdict??"none";
  const [symbol,label]=types[value]??types.unknown;
  const title=last?[label,formatDate(last.when),last.env,last.variants>1?"Вариантов "+last.variants:"",last.run].filter(Boolean).join(" · "):label;
  return <span className="case-symbol" data-verdict={value} role="img" title={title} aria-label={title}>{symbol}</span>;
}

export function CaseBugs({items}:{items?:LinkInfo[]}){
  const location=useLocation();
  if(!items?.length)return null;
  return <section className="case-bugs">
    <h3>Связанные баги · {items.length}</h3>
    {items.map(b=><div key={b.id}>
      <Link to={"/bugs/"+b.id} state={{fromCase:location.pathname+location.search}}>{b.id}</Link>
      {b.severity&&<Severity value={b.severity}/>}
      {b.status&&<span className="sub">{b.status}</span>}
      <span>{b.title}</span>
      {b.run&&<Link to={"/runs/"+b.run}>Исходный прогон</Link>}
    </div>)}
  </section>;
}
