import { useEffect, useRef, useState } from "react";

export type Screen = {name:string; url:string; environments:string[]};
type Step = {action:string;page:string;area:string;control:string;index:number};
const modes = {follow:"Стенд + тесты",use:"Только стенд",pick:"Только выбор"};
const hints = {
  follow:"Клики выполняются на стенде и выбирают связанные тесты в дереве.",
  use:"Действия выполняются на стенде. Выбор в дереве сохраняется.",
  pick:"Обычные клики и ввод заблокированы. Нажмите на элемент для поиска тестов.",
  record:"Идет запись. Действия выполняются на стенде. Значения полей не сохраняются."
};
type Mode = keyof typeof modes | "record";
function stepOf(data:Step):Step|null {
  if(!["email","password","help","close","show","hide","submit","click","change","Escape","Tab","Enter","logout"].includes(data.action)
    ||!["login","sessions","stories","documents","settings","other"].includes(data.page)
    ||!["form","page","dialog"].includes(data.area)
    ||!["a","button","input","textarea","select","div","none"].includes(data.control)
    ||!Number.isInteger(data.index)||data.index< -1||data.index>9999)return null;
  return {action:data.action,page:data.page,area:data.area,control:data.control,index:data.index};
}

type ScreenProps = {
  screen:Screen; screens:Screen[]; started:boolean;
  onChoose:(screen:Screen)=>void; locate:(token:string)=>void;
};
export function StandScreen({screen,screens,started,onChoose,locate}:ScreenProps){
  const [open,show]=useState(started);
  const popup=useRef<Window|null>(null);
  const frame=useRef<HTMLIFrameElement>(null);
  const [outside,detach]=useState(false);
  const [revision,reload]=useState(0);
  const [mode,switchTo]=useState<Mode>("follow");
  const [ready,connected]=useState(false);
  const [legacy,compatibility]=useState(false);
  const [steps,save]=useState<Step[]>([]);
  const [notice,report]=useState("");
  const [wide,expand]=useState(false);
  const origin=new URL(screen.url).origin;
  const locateRef=useRef(locate);
  locateRef.current=locate;

  function reset(){
    connected(false);
    compatibility(false);
    if(mode!=="record")switchTo("follow");
    report("");
    reload(v=>v+1);
  }
  function inline(){
    popup.current?.close();
    popup.current=null;
    detach(false);
    reset();
  }
  function launch(){
    if(popup.current&&!popup.current.closed&&ready){popup.current.focus();return}
    popup.current?.close();
    const width=Math.max(480,Math.round(window.screen.availWidth*0.53));
    const height=Math.max(620,window.screen.availHeight-110);
    popup.current=window.open(screen.url,"_blank","popup=yes,width="+width+",height="+height+",left="+(window.screen.availWidth-width)+",top=20");
    if(!popup.current){report("Браузер заблокировал открытие окна.");return}
    expand(false);
    detach(true);
    reset();
  }
  useEffect(()=>()=>{popup.current?.close();popup.current=null},[]);
  useEffect(()=>{
    if(!outside)return;
    const timer=setInterval(()=>{if(popup.current?.closed)inline()},800);
    return ()=>clearInterval(timer);
  },[outside]);
  useEffect(()=>{
    if(!started||!open||ready)return;
    const id=setTimeout(()=>report("Нет связи с интерфейсом. Проверьте стенд или откройте его в отдельном окне."),8000);
    return ()=>clearTimeout(id);
  },[started,open,ready,revision]);
  useEffect(()=>{
    if(!started)return;
    const target=outside?popup.current:frame.current?.contentWindow;
    if(!target)return;
    function sync(next:Mode){
      target?.postMessage({type:"portal.mode",mode:next},origin);
    }
    function receive(e:MessageEvent){
      if(e.source!==target||e.origin!==origin||!e.data)return;
      if(e.data.type==="portal.hello"){
        const old=e.data.follow!==true;
        compatibility(old);
        if(old&&mode==="follow"){
          switchTo("use");
          sync("use");
        }else sync(mode);
        return;
      }
      if(e.data.type==="portal.ready"&&(!e.data.mode||e.data.mode===mode)){
        connected(true);report("");return;
      }
      if(!ready)return;
      if((mode==="follow"||mode==="pick")&&e.data.type==="portal.pick"&&typeof e.data.token==="string")
        locateRef.current(e.data.token);
      if(mode==="record"&&e.data.type==="portal.step"&&e.data.step){
        const step=stepOf(e.data.step);
        if(step)save(old=>old.length<500?[...old,step]:old);
      }
    }
    window.addEventListener("message",receive);
    if(ready)sync(mode);
    return ()=>window.removeEventListener("message",receive);
  },[started,mode,origin,ready,outside,revision]);
  useEffect(()=>{if(steps.length===500)switchTo("use")},[steps]);
  function download(){
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([JSON.stringify({format:"webui-v1",steps},null,2)],{type:"application/json"}));
    a.download="webui.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000);
  }
  const recording=mode==="record";
  const stop=()=>switchTo(legacy?"use":"follow");
  function toggle(){
    if(open){
      if(outside)inline();
      if(recording)stop();
      expand(false);
    }else if(!started)onChoose(screen);
    show(!open);
  }
  function record(){
    if(recording){stop();return}
    if(!started)onChoose(screen);
    show(true);
    switchTo("record");
  }
  return <section className="case-screen" aria-label="Приложение" data-wide={wide}>
    <div className="case-screen-top">
      <button className="case-toggle" aria-expanded={open} aria-controls="case-application" onClick={toggle}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="2" y="4" width="20" height="14" rx="2"/><path d="M8 21h8m-4-3v3"/></svg>
        {open?"Скрыть приложение":"Показать приложение"}
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </button>
      <button className="case-record" aria-pressed={recording} onClick={record} disabled={steps.length>=500}>
        {recording?"Стоп":"Запись действий"}
      </button>
    </div>
    <div id="case-application" hidden={!open}>
      <div className="case-screen-actions">
        {screens.length===1?<strong>{screen.name}</strong>:
          <select aria-label="Интерфейс стенда" value={screen.url} onChange={e=>{
            if(!steps.length||confirm("При смене приложения запись будет удалена. Продолжить?"))
              onChoose(screens.find(s=>s.url===e.target.value)!);
          }}>{screens.map(s=><option key={s.url} value={s.url}>{s.name}</option>)}</select>}
        {!outside && <button onClick={()=>expand(v=>!v)}>{wide?"Показать дерево":"На всю ширину"}</button>}
        {outside && <button onClick={inline}>Встроить</button>}
        <button onClick={launch}>{outside&&ready?"Перейти в окно":"В отдельном окне"}</button>
        {!outside && <button onClick={reset}>Перезагрузить</button>}
      </div>
      <div className="segments" role="group" aria-label="Режим стенда">
        {(Object.keys(modes) as (keyof typeof modes)[]).map(v=>
          <button key={v} disabled={!ready||recording||v==="follow"&&legacy}
            aria-pressed={v===mode} onClick={()=>switchTo(v)}>{modes[v]}</button>)}
      </div>
      <p className="sub" role="status">{notice||(!ready?"Подключение к стенду…":hints[mode])}</p>
      {(recording||!!steps.length)&&<div className="case-line">
        <strong>{steps.length} / 500</strong>
        <button disabled={!steps.length} onClick={download}>Скачать webui.json</button>
        <button disabled={recording} onClick={()=>{if(confirm("Удалить записанные действия?"))save([])}}>Очистить</button>
        <span className="sub">Скачайте запись перед сменой проекта, фильтра или стенда.</span>
      </div>}
      {started&&!outside && <iframe ref={frame} key={revision} title={"Интерфейс стенда · "+screen.name}
        src={screen.url} referrerPolicy="no-referrer"
        onLoad={e=>{connected(false);e.currentTarget.contentWindow?.postMessage({type:"portal.connect"},origin)}}/>}
    </div>
  </section>;
}
