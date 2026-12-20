import {expect, test, type Page} from '@playwright/test';
import {setupStudio} from './studio-fixture';

async function open(page:Page,finish='graphite'){
  await page.setViewportSize({width:340,height:380});
  await page.addInitScript(()=>{
    const w=window as any;
    w.data={phase:'idle',messages:[]};
    w.reads=[];
    w.pywebview={api:{
      dialogue_frame:async(after:string)=>{
        w.reads.push(after);
        const data=after&&after===w.data.cursor?{phase:'active',cursor:after}:structuredClone(w.data);
        return {ok:true,data};
      },
      dialogue_pin:async(mode:string)=>({ok:true,data:mode==='on'}),
    }};
  });
  await page.goto('/?view=dialogue&finish='+finish);
  await expect(page.getByRole('status')).toHaveText('На связи');
}

test('studio opens dialogue with its finish without starting a voice session',async({page})=>{
  await page.setViewportSize({width:980,height:640});
  await setupStudio(page,{view:'conversation'});
  await page.evaluate(()=>{
    const w=window as any;
    w.pywebview.api.open_dialogue=async(finish:string)=>{w.opened=finish;return {ok:true,data:{}};};
  });
  await page.getByRole('button',{name:'Алюминий',exact:true}).click();
  const button=page.getByRole('button',{name:'Окно диалога'});
  await expect(button).toBeInViewport();
  await button.click();
  await expect.poll(()=>page.evaluate(()=>(window as any).opened)).toBe('aluminium');
  await expect(page.getByRole('heading',{name:'Готов к разговору'})).toBeVisible();
});

test('updates in place, renders text safely, clears on close and honors pin',async({page})=>{
  await open(page,'aluminium');
  await expect(page.locator('html')).toHaveAttribute('data-finish','aluminium');
  const pin=page.getByRole('button',{name:'Поверх окон'});
  await pin.click();
  await expect(pin).toHaveAttribute('aria-pressed','true');
  await page.evaluate(()=>{(window as any).data={phase:'active',session:'1.1',cursor:'1.1.1',
    messages:[{role:'user',id:1,text:'Тест <img src=x>'},{role:'assistant',id:2,text:'О'}]};});
  await expect(page.locator('article p')).toHaveText(['Тест <img src=x>','О']);
  await expect(page.locator('article img')).toHaveCount(0);
  await page.evaluate(()=>{const w=window as any;w.data.cursor='1.1.2';w.data.messages[1].text='Один';});
  await expect(page.locator('article p')).toHaveText(['Тест <img src=x>','Один']);
  await expect.poll(()=>page.evaluate(()=>(window as any).reads.at(-1))).toBe('1.1.2');
  expect(await page.evaluate(()=>JSON.stringify(localStorage))).not.toContain('Один');
  await page.evaluate(()=>{(window as any).data={phase:'idle',messages:[]};});
  await expect(page.locator('article')).toHaveCount(0);
  await expect(page.getByRole('heading',{name:'Можно говорить'})).toBeVisible();
});

test('no overflow and no scroll jumps while reading older replies',async({page})=>{
  await open(page);
  await page.evaluate(()=>{(window as any).data={phase:'active',session:'1.2',cursor:'1.2.1',
    messages:Array.from({length:18},(_,id)=>({role:id%2?'user':'assistant',id:id+1,text:'пример'.repeat(26)}))};});
  await expect(page.locator('article')).toHaveCount(18);
  const log=page.getByRole('log');
  expect(await log.evaluate(el=>el.scrollWidth===el.clientWidth&&el.scrollTop>0)).toBe(true);
  await log.evaluate(el=>el.scrollTop=0);
  const down=page.getByRole('button',{name:'К последней реплике'});
  await expect(down).toBeVisible();
  await page.evaluate(()=>{const w=window as any;w.data.cursor='1.2.2';w.data.messages[17].text='Еще одна фраза';});
  await expect(page.locator('article p').last()).toHaveText('Еще одна фраза');
  expect(await log.evaluate(el=>el.scrollTop)).toBe(0);
  await down.click();
  await expect(down).toHaveCount(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
});

test('shows limited subtitles and clears them on disconnection',async({page})=>{
  await open(page);
  await page.evaluate(()=>{(window as any).data={phase:'active',limited:true,session:'2.1',
    messages:[{id:1,role:'assistant',text:'Только ответ'}]};});
  await expect(page.getByText('Только ответ')).toBeVisible();
  await expect(page.locator('aside')).toContainText('только текущие субтитры');
  await page.evaluate(()=>{(window as any).data={phase:'offline',messages:[]};});
  await expect(page.getByRole('status')).toHaveText('Нет связи');
  await expect(page.locator('article')).toHaveCount(0);
});
