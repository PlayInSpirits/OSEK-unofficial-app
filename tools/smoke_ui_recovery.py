"""Offline login/theme and layout regression; SYNTHETIC data, no network."""
from pathlib import Path
import tempfile, os, sys, json, re
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from sdo_reborn.appearance import read_theme, write_theme, THEMES
SIZES=[(1580,855),(1024,768),(768,768),(390,650),(320,568)]
SYNTH="""(() => {
 let names=['Основы финансовой грамотности','Информационные технологии','Теория государства и права','Основы бережливого производства'];
 let programs=Array.from({length:10},(_,i)=>({id:String(i+1),label:i?'Учебная программа '+(i+1):'40.02.04 Юриспруденция',active:i===0}));
 let plans=Object.fromEntries(programs.map((o,i)=>[o.id,names.map((title,j)=>({title,program:o.id,semester:'3',status:'active',accessible:true,url:'https://sdo.i-spo.ru/course/view.php?id='+(100+4*i+j),teacher:'Преподаватель',hours:36,control:'Диф. зачет'}))]));
 let course=url=>Math.floor((Number(new URL(url).searchParams.get('id'))-100)/4)<5?10:100;
 let cache={programs,plans:Object.entries(plans),progress:Object.values(plans).flat().map(x=>[x.url,{data:{completed:course(x.url),total:100},time:Date.now()}])};
 let data={courses:plans['1'],profile:{name:'Демо'},events:[],deadlines:[],notifications:[]};
 let events=[{title:'Консультация по ДЭ (ДЭ)',when:'09:00'},{title:'Учебный семинар (семинар)',when:'10:00'},{title:'Практическое занятие (пз)',when:'11:00'}];
 window.calls=[];window.denySave=false;
 window.pywebview={api:{
   settings:async()=>({theme:await readTestTheme(),sounds:false}),set_appearance: async t=>({ok:!denySave&&await writeTestTheme(t)}),
   bootstrap:async()=>{calls.push('bootstrap');return {saved:SIGNED,username:SIGNED?'demo':''}},resume:async()=>{calls.push('resume');return {ok:true,username:'demo',data}},
   login:async()=>{throw Error('unexpected sign-in')},log_event:async()=>{},get_log_path:async()=>{calls.push('done');return ''},
   app_version:async()=>VERSION,check_for_update:async()=>({}),load_home_cache:async()=>cache,save_home_cache:async()=>({}),
   programs:async()=>({ok:true,data:programs}),curriculum:async id=>({ok:true,complete:true,items:plans[id]}),course_progress:async u=>({ok:true,data:{completed:course(u),total:100}}),
   student_section:async s=>({ok:true,data:s==='calendar_day'?{events}:{identity:{}}}),dashboard_panel:async p=>({ok:true,data:{[p==='calendar'?'events':p]:[]}}),
   study_ai_settings:async()=>({ok:true,profiles:[]}),conversations:async()=>({ok:true,items:[]})}};
 if(!SIGNED){window.framesSeen=[];let start;const sample=t=>{let b=document.querySelector('.login-book-reveal');if(b){start??=t;let s=getComputedStyle(b);
  window.framesSeen.push([s.opacity,s.animationDuration,getComputedStyle(document.querySelector('.login-card')).animationName,getComputedStyle(document.querySelector('#login-form')).animationName]);
  if(t-start>1180)return;}requestAnimationFrame(sample);};requestAnimationFrame(sample);}
})()"""
layout=r"""e=>{const r=e.getBoundingClientRect();const lines=[...e.childNodes].filter(n=>n.nodeType===3).flatMap(n=>{const a=new Range();a.selectNodeContents(n);return [...a.getClientRects()].map(r=>[r.left,r.right,r.top]);});
const ts=[...document.querySelector('.login-title').children].map(el=>{const a=new Range();a.selectNodeContents(el);return [...a.getClientRects()].map(r=>[r.x,r.width]);});
return {lines,ts,step:getComputedStyle(e).lineHeight,mid:(r.right+r.left)/2,gap:document.querySelector('label[for=username]').getBoundingClientRect().top-r.bottom,overflow:document.documentElement.scrollWidth-innerWidth,footer:getComputedStyle(document.querySelector('.login-disclaimer')).textAlign};}"""
access="""() => {let bad=[]; const rg=s=> (s.match(/[.\\d]+/g)||[]).map(Number);
const lum=v=>v.slice(0,3).map(x=>x/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4).reduce((a,c,i)=>a+c*[.2126,.7152,.0722][i],0);
for(const n of document.querySelectorAll('body *')){if(!n.checkVisibility({checkOpacity:true})||!n.getClientRects().length||n.matches('script,style')||![...n.childNodes].some(c=>c.nodeType===3&&c.textContent.trim())||n.closest(':disabled'))continue;
 let bg=null;for(let a=n;a;a=a.parentElement){let s=getComputedStyle(a);if(s.backgroundImage!=='none')break;let c=rg(s.backgroundColor);if(c.length===3||(c[3]===1)){bg=c;break;}}
 if(!bg)continue;let st=getComputedStyle(n),a=lum(bg),b=lum(rg(st.color)),q=(Math.max(a,b)+.05)/(Math.min(a,b)+.05),big=parseFloat(st.fontSize)>=24||parseFloat(st.fontSize)>=18.66&&Number(st.fontWeight)>=700;
 if(q<(big?3:4.5))bad.push([n.className||n.tagName,n.innerText.slice(0,40),q.toFixed(2)]);}
return bad;}"""
def main():
 output=Path(os.environ['SCREEN_DIR']) if 'SCREEN_DIR' in os.environ else None
 if output:output.mkdir(parents=True,exist_ok=True)
 entry=(ROOT/'web/index.html').as_uri()
 with tempfile.TemporaryDirectory() as d,sync_playwright() as pw:
  prefs=Path(d)/'appearance.txt';browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
  allissues={}
  def open_page(signed=False):
   ctx=browser.new_context(viewport={'width':1580,'height':855},device_scale_factor=1.2)
   requests=[];errors=[];ctx.route(re.compile('^https?://'),lambda r:(requests.append(r.request.url),r.abort())[-1])
   ctx.expose_function('readTestTheme',lambda:read_theme(prefs));ctx.expose_function('writeTestTheme',lambda t:write_theme(prefs,t))
   ctx.add_init_script(SYNTH.replace('SIGNED',str(signed).lower()).replace('VERSION',json.dumps((ROOT/'web/version.txt').read_text().strip().removesuffix('.0'))))
   pg=ctx.new_page();pg.on('pageerror',lambda e:errors.append(str(e)))
   pg.goto(entry);pg.evaluate("window.dispatchEvent(new Event('pywebviewready'))");pg.wait_for_function("calls.includes('done')")
   return ctx,pg,errors,requests
  for theme in THEMES:
   write_theme(prefs,theme);ctx,p,errors,req=open_page()
   assert p.locator('#login-form').is_visible() and p.locator('#app').is_hidden() and p.locator('#username').input_value()==''
   assert p.locator('#password').evaluate("""e=>e.type==='text' && e.autocomplete==='current-password' && e.spellcheck===false && e.getAttribute('autocorrect')==='off' && e.autocapitalize==='none'""")
   p.locator('#password').fill('local'+'-test');p.locator('#password').fill('');p.locator('#password').blur()
   assert p.locator('.login-intro').inner_text()=='Войдите в свой аккаунт колледжа, чтобы начать пользоваться лаунчером.\nПароль хранится локально в системном хранилище устройства.'
   assert p.locator('.login-title').inner_text().replace('\n',' ')=='Ваши знания в одном месте'
   p.wait_for_timeout(1250);frames=p.evaluate('framesSeen');assert frames[-1][0]=='1' and any(0<float(row[0])<1 for row in frames) and all(row[1:]==['1s','none','none'] for row in frames)
   if output:p.screenshot(path=str(output/f'Login_{theme}.png'))
   assert not p.evaluate(access),(theme,p.evaluate(access))
   for w,h in SIZES:
    p.set_viewport_size(dict(width=w,height=h));m=p.locator('.login-intro').evaluate(layout)
    assert m['overflow']==0 and m['footer']=='center' and m['gap'] in (6,12) and m['step']=='22.5px', (theme,w,m)
    assert all(len(group)==1 for group in m['ts']) and all(abs((a+b)/2-m['mid'])<1 for a,b,y in m['lines']), (theme,w,m)
    arr=[row[2] for row in m['lines']];assert all(abs((b-a)-22.5)<.05 for a,b in zip(arr,arr[1:])),(theme,w,m)
   p.emulate_media(reduced_motion='reduce');assert p.locator('.login-book-reveal').evaluate("e=>getComputedStyle(e).opacity==='1' && e.getAnimations().length===0")
   assert not errors and not req,(theme,errors,req);ctx.close()
  prefs.write_text('cream');ctx,p,errors,req=open_page(True)
  assert prefs.read_text()=='graphite' and p.locator('#app').is_visible()
  p.locator('.account-menu > summary').click();p.get_by_role('button',name='Настройки',exact=True).click()
  assert p.locator('#theme-options input').evaluate_all('(xs)=>xs.map(x=>x.value)')==list(THEMES)
  for theme in THEMES:
   p.locator('#theme-options input[value='+theme+']').check();p.wait_for_function("document.body.dataset.theme==="+json.dumps(theme));assert read_theme(prefs)==theme
   for page in ['settings','home','courses','document-check','notifications','messages']:
    p.evaluate('n=>showPage(n)',page);p.wait_for_timeout(350)
    if output and page in ('home','settings'):
     p.screenshot(path=str(output/f'{page.title()}_{theme}.png'))
    issues=p.evaluate(access)
    if issues:allissues[f'{theme}:{page}']=issues
   p.evaluate("showPage('settings')")
   p.locator('#theme-options input[value='+theme+']').focus();p.keyboard.press('Tab')
  p.evaluate("window.denySave=true")
  p.locator('#theme-options input[value=night]').click();p.wait_for_function("document.querySelector('#theme-status').textContent.includes('Не удалось')")
  assert p.evaluate("document.body.dataset.theme")=='plum' and prefs.read_text()=='plum'
  p.evaluate("showPage('home')")
  for w,h in SIZES:
   p.set_viewport_size(dict(width=w,height=h));m=p.evaluate("({w:innerWidth, scroll:document.documentElement.scrollWidth, nav:document.querySelector('.app-nav').scrollWidth, navWidth:document.querySelector('.app-nav').clientWidth})");print('home layout',m,flush=True)
   if m['scroll']>m['w']:allissues['home-layout-'+str(w)]=m
  print('issues',json.dumps(allissues,ensure_ascii=False),flush=True)
  print('bridge-errors',errors,'network',req,flush=True)
  assert not errors and not req,(errors,req)
  ctx.close();ctx,p,err,req=open_page(False);assert p.locator('body').get_attribute('data-theme')=='plum';ctx.close();browser.close()
  if output:(output/'observations.json').write_text(json.dumps(allissues,ensure_ascii=False,indent=2))
  print('PASS 4 palettes: entry, 20 layout combinations, themes, persisted restart, rollback, reduced motion; report contains any non-blocking findings.')
if __name__=='__main__':main()
