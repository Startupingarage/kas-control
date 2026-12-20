import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {ArrowDown, AudioLines, LogOut, Pin, PinOff, Radio, Unplug} from 'lucide-react';
import {call} from './api';
import logo from '../../assets/kas-control.png';
import './dialogue.css';

type Line = {id:number;role:'assistant'|'user';text:string;clipped?:boolean};
export type Frame = {
  phase:'starting'|'connecting'|'active'|'idle'|'offline';
  cursor?:string;session?:string;limited?:boolean;messages?:Line[];
};
const labels = {
  starting:'Проверяю связь',connecting:'Подключение',active:'В эфире',
  idle:'На связи',offline:'Нет связи',
};
const empty = {
  starting:['Ищу Станцию','Проверяю подключение к колонке.'],
  connecting:['Соединяюсь с Касом','Реплики появятся, когда начнется разговор.'],
  idle:['Можно говорить','Откройте разговор голосом на Станции или нажмите «Новый разговор» в пульте.'],
  offline:['Станция недоступна','Проверяю связь автоматически. Окно можно оставить открытым.'],
  active:['Слушаю','Здесь появятся ваши слова и ответ Каса.'],
};

type Viewer = {read:(cursor:string)=>Promise<Frame>;leave:()=>void};
export function Dialogue({viewer}:{viewer?:Viewer}={}){
  const [frame,setFrame]=useState<Frame>({phase:'starting'});
  const [pinned,setPinned]=useState(false),[pinError,setPinError]=useState(false);
  const [down,setDown]=useState(false);
  const log=useRef<HTMLDivElement>(null),following=useRef(true);
  useLayoutEffect(()=>{
    document.documentElement.dataset.finish=new URLSearchParams(location.search).get('finish')==='aluminium'?'aluminium':'graphite';
  },[]);
  useEffect(()=>{
    let active=true,timer=0,cursor='';
    async function read(){
      let delay=350;
      try{
        const next=await (viewer?viewer.read(cursor):call<Frame>('dialogue_frame',cursor));
        if(!active)return;
        if(next.phase!=='active')delay=950;
        if(!cursor || cursor!==next.cursor || next.phase!=='active'){
          setFrame(next);
          cursor=next.cursor||'';
        }
      }catch{
        cursor='';delay=2000;
        if(active)setFrame({phase:'offline'});
      }
      if(active)timer=window.setTimeout(read,delay);
    }
    void read();
    return ()=>{active=false;clearTimeout(timer);};
  },[viewer]);
  function scrollDown(){
    following.current=true;setDown(false);
    if(log.current)log.current.scrollTop=log.current.scrollHeight;
  }
  useLayoutEffect(scrollDown,[frame.session]);
  useLayoutEffect(()=>{if(following.current)scrollDown();},[frame.messages]);
  async function pin(){
    try{setPinned(await call<boolean>('dialogue_pin',pinned?'off':'on'));setPinError(false);}
    catch{setPinError(true);}
  }
  const messages=frame.messages||[];
  const [title,hint]=empty[frame.phase];
  const playing=frame.phase==='active';
  return <main className="kas-dialogue" data-dialogue={frame.phase} data-limited={!!frame.limited}>
    <header>
      <img src={logo} alt=""/>
      <div><h1>Кас</h1><span role="status"><i/>{labels[frame.phase]}</span></div>
      {viewer?<button className="leave" onClick={viewer.leave} aria-label="Закрыть просмотр" title="Закрыть просмотр">
        <LogOut size={19}/>
      </button>:<button onClick={()=>void pin()} aria-label="Поверх окон" title="Поверх окон" aria-pressed={pinned}>
        {pinned?<PinOff size={17}/>:<Pin size={17}/>}
      </button>}
    </header>
    {pinError&&<div role="alert">Не удалось закрепить окно</div>}
    {frame.limited&&<aside>Старая версия на Станции. Доступны только текущие субтитры Каса.</aside>}
    <section>
      <div className="dialogue-log" role="log" aria-label="Разговор со Станцией" ref={log}
        onScroll={e=>{
          const el=e.currentTarget;
          following.current=el.scrollHeight-el.scrollTop-el.clientHeight<35;
          setDown(!following.current);
        }}>
        {messages.length?messages.map(line=>
          <article key={frame.session+'-'+line.id} data-author={line.role}>
            <b>{line.role==='user'?'Вы':'Кас'}</b>
            <p dir="auto">{line.text}{line.clipped&&<small>Показано начало длинной реплики</small>}</p>
          </article>):
          <div className="dialogue-empty">
            <div>{frame.phase==='offline'?<Unplug size={32}/>:playing?<AudioLines size={34}/>:<Radio size={34}/>}</div>
            <h2>{title}</h2><p>{frame.limited&&playing?'Жду субтитры Каса.':hint}</p>
          </div>}
      </div>
      {down&&<button className="jump" onClick={scrollDown}><ArrowDown size={15}/>К последней реплике</button>}
    </section>
    <footer><i aria-hidden="true"/>Только текущий разговор<i aria-hidden="true"/></footer>
  </main>;
}
