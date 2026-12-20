import {test,expect} from '@playwright/test';

test.use({viewport:{width:393,height:852},isMobile:true,hasTouch:true});

test('phone shows captions only after approval and drops them when the call ends',async({page})=>{
  let reads=0,ended=0;
  let phase='active';
  const unexpected:string[]=[];
  await page.route(/\/(pair|frame|end)$/,async route=>{
    const req=route.request(),headers=req.headers();
    const method=req.url().split('/').pop();
    if(req.method()!=='POST'||headers['x-kas-viewer']!=='1')unexpected.push('request');
    if(method==='pair'){
      if(!/^\d{4}$/.test(headers['x-kas-screen']))unexpected.push('screen');
      return route.fulfill({json:{key:'test-access'}});
    }
    if(headers.authorization!=='Bearer test-access')unexpected.push('auth');
    if(method==='end'){ended++;return route.fulfill({json:{}});}
    reads++;
    if(phase==='idle')return route.fulfill({json:{phase,messages:[]}});
    const cursor='12.1.2';
    if(headers['x-kas-cursor']===cursor)return route.fulfill({json:{phase,cursor}});
    return route.fulfill({json:{phase,session:'12.1',cursor,messages:[
      {id:1,role:'user',text:'Проверка'},
      {id:2,role:'assistant',text:'Принято <img src=x>'},
    ]}});
  });
  await page.goto('/phone.html');
  await expect(page.getByText('Только просмотр')).toBeVisible();
  expect(reads).toEqual(0);
  await page.getByRole('button',{name:'Открыть диалог'}).click();
  await expect(page.getByText('Проверка')).toBeVisible();
  await expect(page.getByText('Принято <img src=x>')).toBeVisible();
  await expect(page.locator('article img')).toHaveCount(0);
  await expect(page.getByRole('button')).toHaveCount(1);
  await expect.poll(()=>reads).toBeGreaterThan(1);
  await expect(page.locator('article')).toHaveCount(2);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));
  await expect(page.locator('article')).toHaveCount(0);
  await page.evaluate(()=>window.dispatchEvent(new Event('pageshow')));
  await expect(page.locator('article')).toHaveCount(2);
  phase='idle';
  await expect(page.getByText('Можно говорить')).toBeVisible();
  await expect(page.locator('article')).toHaveCount(0);
  await page.getByRole('button',{name:'Закрыть просмотр'}).click();
  await expect(page.getByText('Просмотр закрыт')).toBeVisible();
  await expect.poll(()=>ended).toBe(1);
  expect(unexpected).toEqual([]);
  expect(await page.evaluate(()=>[localStorage.length,sessionStorage.length,document.cookie])).toEqual([0,0,'']);
});

test('approval denial never starts polling',async({page})=>{
  let reads=0;
  await page.route('**/pair',route=>route.fulfill({status:403}));
  await page.route('**/frame',route=>{reads++;return route.abort();});
  await page.goto('/phone.html');
  await page.setViewportSize({width:320,height:570});
  await page.getByRole('button',{name:'Открыть диалог'}).click();
  await expect(page.getByText('Нет подключения к ПК')).toBeVisible();
  expect(reads).toBe(0);
});

test('connection loss clears the last frame and cannot fall back to the desktop bridge',async({page})=>{
  await page.route('**/pair',route=>route.fulfill({json:{key:'test-access'}}));
  let reads=0;
  await page.route('**/frame',route=>++reads===1?
    route.fulfill({json:{phase:'active',cursor:'1.2.3',session:'1.2',messages:[{id:1,role:'user',text:'Привет'}]}}):
    route.abort());
  await page.goto('/phone.html?demo=1');
  await page.getByRole('button',{name:'Открыть диалог'}).click();
  await expect(page.getByText('Привет')).toBeVisible();
  await expect(page.getByText('Нет подключения к ПК')).toBeVisible();
  await expect(page.locator('article')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__demoCalls)).toBeUndefined();
});
