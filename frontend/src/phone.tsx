import {useEffect, useMemo, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ArrowRight, LockKeyhole, MonitorCheck, Unplug} from 'lucide-react';
import {Dialogue, type Frame} from './Dialogue';
import logo from '../../assets/kas-control.png';
import './tactile/tactile.css';
import './phone.css';

async function post(path:string,headers:Record<string,string>,timeout=4500){
  const cancel=new AbortController();
  const timer=window.setTimeout(()=>cancel.abort(),timeout);
  try{
    const response=await fetch('/'+path,{
      method:'POST',headers:{'X-Kas-Viewer':'1',...headers},cache:'no-store',
      credentials:'omit',mode:'same-origin',redirect:'error',signal:cancel.signal,
    });
    if(!response.ok)throw Error();
    return await response.json();
  }finally{clearTimeout(timer);}
}

function Phone(){
  const [key,setKey]=useState('');
  const [mode,setMode]=useState<'ready'|'waiting'|'closed'|'lost'>('ready');
  const [visible,setVisible]=useState(!document.hidden);
  const [screen]=useState(()=>String(1000+crypto.getRandomValues(new Uint32Array(1))[0]%9000));
  useEffect(()=>{
    function show(){setVisible(!document.hidden);}
    function hide(){setVisible(false);}
    document.addEventListener('visibilitychange',show);
    window.addEventListener('pagehide',hide);
    window.addEventListener('pageshow',show);
    return ()=>{
      document.removeEventListener('visibilitychange',show);
      window.removeEventListener('pagehide',hide);
      window.removeEventListener('pageshow',show);
    };
  },[]);
  async function connect(){
    setMode('waiting');
    try{
      const data=await post('pair',{'X-Kas-Screen':screen},65000);
      if(!data.key)throw Error();
      setKey(data.key);setMode('ready');
    }catch{setMode('lost');}
  }
  const viewer=useMemo(()=>{
    const auth={Authorization:'Bearer '+key};
    return {
      async read(cursor:string):Promise<Frame>{
        try{return await post('frame',{...auth,'X-Kas-Cursor':cursor});}
        catch{setKey('');setMode('lost');throw Error();}
      },
      leave(){
        setKey('');setMode('closed');
        void post('end',auth).catch(()=>{});
      },
    };
  },[key]);
  if(!visible)return null;
  if(key)return <Dialogue viewer={viewer}/>;
  const waiting=mode==='waiting',ready=mode==='ready';
  return <main className="kas-dialogue phone-connect">
    <header><img src={logo} alt=""/><div><h1>Кас</h1><span>Яндекс Станция</span></div></header>
    <section><div className="dialogue-empty">
      <div>{ready?<LockKeyhole size={32}/>:waiting?<MonitorCheck size={32}/>:<Unplug size={32}/>}</div>
      <h2>{ready?'Живой диалог':waiting?'Экран '+screen:mode==='closed'?'Просмотр закрыт':'Нет подключения к ПК'}</h2>
      <p>{ready?'Читайте свои реплики и ответы Каса, пока говорите со Станцией.':waiting?
        'Сверьте номер экрана и разрешите просмотр в окне на компьютере.':
        'Для нового подключения запустите «Кас — Android» на компьютере.'}</p>
      {ready&&<button onClick={()=>void connect()}>Открыть диалог <ArrowRight size={17}/></button>}
    </div></section>
    <footer><i aria-hidden="true"/>Только просмотр<i aria-hidden="true"/></footer>
  </main>;
}
createRoot(document.getElementById('root')!).render(<Phone/>);
