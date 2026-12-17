import { useEffect, useRef, useState } from "react";

export type Screen = {name:string; url:string; environments:string[]};
type Step = {action:string;page:string;area:string;control:string;index:number};
const modes = {pick:"Выбор тестов",use:"Работа со стендом",record:"Запись действий"};
type Mode = keyof typeof modes;
function stepOf(data:Step):Step|null {
  if(!["email","password","help","close","show","hide","submit","click","change","Escape","Tab","Enter","logout"].includes(data.action)
    ||!["login","sessions","stories","documents","settings","other"].includes(data.page)
    ||!["form","page","dialog"].includes(data.area)
    ||!["a","button","input","textarea","select","div","none"].includes(data.control)
    ||!Number.isInteger(data.index)||data.index< -1||data.index>9999)return null;
  return {action:data.action,page:data.page,area:data.area,control:data.control,index:data.index};
}

export function StandScreen({screen,locate}:{screen:Screen;locate:(token:string)=>void}){
  const frame=useRef<HTMLIFrameElement>(null);
  const [mode,switchTo]=useState<Mode>("pick");
  const [ready,connected]=useState(false);
  const [steps,save]=useState<Step[]>([]);
  const [retry,reload]=useState(0);
  const origin=new URL(screen.url).origin;
  function sync(){
    frame.current?.contentWindow?.postMessage({type:"portal.mode",mode},origin);
  }
  useEffect(()=>{
    function receive(e:MessageEvent){
      if(e.source!==frame.current?.contentWindow||e.origin!==origin||!e.data)return;
      if(e.data.type==="portal.ready"){connected(true);return}
      if(mode==="pick"&&e.data.type==="portal.pick"&&typeof e.data.token==="string")locate(e.data.token);
      if(mode==="record"&&e.data.type==="portal.step"&&e.data.step){
        const step=stepOf(e.data.step);
        if(step)save(old=>old.length<500?[...old,step]:old);
      }
    }
    window.addEventListener("message",receive);
    sync();
    return ()=>window.removeEventListener("message",receive);
  },[mode,origin,locate]);
  useEffect(()=>{if(steps.length===500)switchTo("pick")},[steps]);
  function download(){
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([JSON.stringify({format:"webui-v1",steps},null,2)],{type:"application/json"}));
    a.download="webui.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000);
  }
  return <section className="case-screen">
    <div className="segments">{(Object.keys(modes) as Mode[]).map(v=>
      <button key={v} disabled={!ready||v==="record"&&steps.length===500} aria-pressed={v===mode} onClick={()=>switchTo(v)}>{modes[v]}</button>)}</div>
    {!ready?<p className="message">Нет связи со стендом. Проверьте питание и подключение адаптера.
      <button onClick={()=>{switchTo("pick");reload(retry+1)}}>Обновить экран</button></p>:
      <p className="sub">{mode==="pick"?"Щелкните элемент для поиска тестов. Для входа и переходов включите работу со стендом.":
      mode==="record"?"Идет запись. Действия выполняются на стенде. Значения полей не сохраняются.":"Действия выполняются на стенде. Для поиска включите выбор тестов."}</p>}
    {(mode==="record"||!!steps.length)&&<div className="case-line">
      <strong>{steps.length} / 500</strong>
      {mode==="record"&&<button onClick={()=>switchTo("pick")}>Стоп</button>}
      <button disabled={!steps.length} onClick={download}>Скачать webui.json</button>
      <button disabled={mode==="record"} onClick={()=>{if(confirm("Удалить записанные действия?"))save([])}}>Очистить</button>
      <span className="sub">Скачайте запись перед сменой проекта, фильтра или стенда.</span>
    </div>}
    <iframe key={retry} title={screen.name} src={screen.url} sandbox="allow-forms allow-scripts allow-same-origin"
      onLoad={()=>{connected(false);sync()}} style={{pointerEvents:ready?"auto":"none"}}/>
  </section>;
}
