import { useEffect, useRef, useState } from "react";

export type Shot = { name: string; src: string };

function Picture({shot, preview=false}:{shot:Shot;preview?:boolean}) {
  const [failed,fail] = useState(false);
  if (failed) return <span role="status">Снимок недоступен</span>;
  return <img alt={shot.name} src={shot.src} decoding="async" loading={preview?"lazy":"eager"}
    onLoad={e=>{
        const image=e.currentTarget;
        image.style.setProperty("--ratio", String(image.naturalWidth/image.naturalHeight));
      }} onError={()=>fail(true)}/>;
}

export function Thumbnail({shot,show}:{shot:Shot;show:()=>void}) {
  return <button className="case-preview" type="button" onClick={show} aria-label={"Открыть снимок · "+shot.name}>
    <Picture shot={shot} preview/>
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="M4 10V4h6m4 0h6v6M4 14v6h6m4 0h6v-6"/>
    </svg>
  </button>;
}

export function Gallery({shots,start,close}:{shots:Shot[];start:number;close:()=>void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [index,select] = useState(start);
  const [zoom,resize] = useState(false);
  const shot = shots[index];
  useEffect(()=>{
    const viewer = dialog.current!;
    viewer.showModal();
    return ()=>viewer.close();
  },[]);
  function move(by:number) {
    resize(false);
    select(i=>(i+shots.length+by)%shots.length);
  }
  return <dialog ref={dialog} className="case-viewer" aria-label="Скриншоты выполнения"
    onClose={e=>{if(!e.currentTarget.open)close()}}
    onClick={e=>{if(e.target===dialog.current)e.currentTarget.close()}}
    onKeyDown={e=>{
      if(e.key==="ArrowLeft" || e.key==="ArrowRight"){
        e.preventDefault();
        move(e.key==="ArrowLeft"?-1:1);
      }
    }}>
    <header>
      <span aria-live="polite"><b>{index+1} / {shots.length}</b> {shot.name}</span>
      <button type="button" onClick={()=>dialog.current?.close()} aria-label="Закрыть просмотр">✕</button>
    </header>
    <div className="case-canvas" key={index} data-zoom={zoom}>
      <Picture shot={shot}/>
    </div>
    <footer>
      <button type="button" aria-label="Предыдущий снимок" disabled={shots.length<2} onClick={()=>move(-1)}>←</button>
      <button type="button" aria-pressed={zoom} onClick={()=>resize(!zoom)}>{zoom?"Вписать в окно":"Увеличить"}</button>
      <button type="button" aria-label="Следующий снимок" disabled={shots.length<2} onClick={()=>move(1)}>→</button>
    </footer>
  </dialog>;
}
