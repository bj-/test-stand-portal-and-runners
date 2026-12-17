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
  const popup=useRef<Window|null>(null);
  const [mode,switchTo]=useState<Mode>("pick");
  const [ready,connected]=useState(false);
  const [steps,save]=useState<Step[]>([]);
  const [notice,report]=useState("");
  const origin=new URL(screen.url).origin;
  function launch(){
    if(popup.current&&!popup.current.closed&&ready){popup.current.focus();return}
    popup.current?.close();
    switchTo("pick");
    const width=Math.max(480,Math.round(window.screen.availWidth*0.53));
    popup.current=window.open(screen.url,"_blank","popup=yes,width="+width+",height="+Math.max(620,screenHeight()-110)+",left="+(window.screen.availWidth-width)+",top=20");
    report(popup.current?"Ожидание ответа стенда…":"Браузер заблокировал открытие окна.");
    connected(false);
  }
  function screenHeight(){return window.screen.availHeight}
  useEffect(()=>{
    const timer=setInterval(()=>{
      if(popup.current?.closed){
        connected(false);popup.current=null;switchTo("pick");report("Окно стенда закрыто.");
      }
    },800);
    return ()=>{clearInterval(timer);popup.current?.close();popup.current=null};
  },[]);
  useEffect(()=>{
    if(!popup.current||ready)return;
    const id=setTimeout(()=>report("Нет связи. Проверьте питание стенда и адрес Test Portal."),6000);
    return ()=>clearTimeout(id);
  },[ready,notice]);
  function sync(){
    popup.current?.postMessage({type:"portal.mode",mode},origin);
  }
  useEffect(()=>{
    function receive(e:MessageEvent){
      if(!popup.current||e.source!==popup.current||e.origin!==origin||!e.data)return;
      if(e.data.type==="portal.hello"){sync();return}
      if(e.data.type==="portal.ready"){connected(true);return}
      if(mode==="pick"&&e.data.type==="portal.pick"&&typeof e.data.token==="string")locate(e.data.token);
      if(mode==="record"&&e.data.type==="portal.step"&&e.data.step){
        const step=stepOf(e.data.step);
        if(step)save(old=>old.length<500?[...old,step]:old);
      }
    }
    window.addEventListener("message",receive);
    if(ready)sync();
    return ()=>window.removeEventListener("message",receive);
  },[mode,origin,locate,ready]);
  useEffect(()=>{if(steps.length===500)switchTo("pick")},[steps]);
  function download(){
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([JSON.stringify({format:"webui-v1",steps},null,2)],{type:"application/json"}));
    a.download="webui.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000);
  }
  return <section className="case-screen">
    <div className="case-line"><strong>{screen.name}</strong>
      <button className="primary" onClick={launch}>{ready?"Перейти в окно стенда":"Открыть рядом"}</button></div>
    <div className="segments">{(Object.keys(modes) as Mode[]).map(v=>
      <button key={v} disabled={!ready||v==="record"&&steps.length===500} aria-pressed={v===mode} onClick={()=>switchTo(v)}>{modes[v]}</button>)}</div>
    {!ready?<p className="sub">{notice||"Откройте окно и разместите рядом с деревом тестов."}</p>:
      <p className="sub">{mode==="pick"?"Щелкните элемент для поиска тестов. Для входа и переходов включите работу со стендом.":
      mode==="record"?"Идет запись. Действия выполняются на стенде. Значения полей не сохраняются.":"Действия выполняются на стенде. Для поиска включите выбор тестов."}</p>}
    {(mode==="record"||!!steps.length)&&<div className="case-line">
      <strong>{steps.length} / 500</strong>
      {mode==="record"&&<button onClick={()=>switchTo("pick")}>Стоп</button>}
      <button disabled={!steps.length} onClick={download}>Скачать webui.json</button>
      <button disabled={mode==="record"} onClick={()=>{if(confirm("Удалить записанные действия?"))save([])}}>Очистить</button>
      <span className="sub">Скачайте запись перед сменой проекта, фильтра или стенда.</span>
    </div>}
  </section>;
}
