"""Exercise the actual navigation on offline synthetic data, with all network blocked.

    CHROMIUM=/path/to/chromium python tools/smoke_fluid_nav.py --out ./screens
    python tools/smoke_fluid_nav.py --quick --out ./screens

Defaults to the source directory containing tools/. Requires Python Playwright and
its browser or a CHROMIUM executable path. The full pass checks 300 viewport widths,
all 15 navigation routes at three text sizes and keyboard navigation at eight widths.
"""
import argparse, json, os, re
from collections import Counter
from pathlib import Path
from playwright.sync_api import sync_playwright
PROJECT=Path(__file__).resolve().parents[1]
TARGETS='home curriculum schedule grades courses document-check library news official documents contacts profile settings messages notifications'.split()
CELL='''() => {
const hdr=document.querySelector('.app-header'),nav=document.querySelector('.app-nav');
const f=e=>({x:e.x,y:e.y,w:e.width,h:e.height}),b=e=>e&&e.getBoundingClientRect();
const visible=e=>e&&e.checkVisibility() && b(e).width>0&&b(e).height>0;
const top=[...hdr.querySelectorAll('.app-brand,.app-nav>button,.app-nav>details>summary,.account-actions>.quick-icon,.account-menu>summary,.window-controls button')].filter(visible);
const centers=top.map(e=>b(e).top+b(e).height/2);
const groups=[hdr.querySelector('.app-brand'),nav,hdr.querySelector('.account-actions'),hdr.querySelector('.window-controls')].filter(visible),issues=[];
const pop=hdr.querySelector('details[open] .nav-popover');
if (!visible(nav))issues.push('whole-nav-missing');
if (Math.max(...centers)-Math.min(...centers)>6 && !pop)issues.push('multirow');
if (document.documentElement.scrollWidth>innerWidth+1 || document.querySelector('main.content').scrollWidth>document.querySelector('main.content').clientWidth+2) issues.push('page-hscroll');
for(const g of groups){
 const r=b(g);if (r.left < -1 || r.right>innerWidth+1) issues.push('group-outside:'+g.className);
}
for (const [i,g] of groups.entries()){const x=b(g);for(const q of groups.slice(i+1)){const y=b(q);
 if(Math.min(x.bottom,y.bottom)-Math.max(x.top,y.top)>1.5 && Math.min(x.right,y.right)-Math.max(x.left,y.left)>1.5)
  issues.push('groups-overlap:'+g.className+'/'+q.className);}}
let visibleBtns=0,total=0;
const R=b(nav), head=b(hdr), main=b(document.querySelector('main.content')),foot=b(document.querySelector('.release-footer'));
if(main.top<head.bottom-2||main.top>innerHeight-100||Math.min(innerHeight,main.bottom)-Math.max(0,main.top)<Math.min(190,innerHeight*.45))issues.push('not-enough-page');
if(main.top<innerHeight-5&&!(foot.top>main.bottom-2||foot.bottom<=0))issues.push('footer-over-content');
for (const e of top){const s=b(e),inNav=nav.contains(e),cx=(s.left+s.right)/2,cy=(s.top+s.bottom)/2;
  if(inNav)total++;if(inNav && (cx<R.left||cx>=R.right))continue;
  if (inNav)visibleBtns++;
  if(s.top<head.top-1||s.bottom>head.bottom+1)issues.push('beyond-header:'+(e.ariaLabel||e.textContent).trim());
  if(!pop) {const hit=document.elementFromPoint(cx,cy);if(!hit||!e.contains(hit))issues.push('obscured:'+(e.ariaLabel||e.textContent).trim());}
}
if(visible(nav)&&!visibleBtns)issues.push('no-section-center');
for (const el of [...hdr.querySelectorAll('.app-nav>button,.app-nav>details>summary,.quick-icon,.account-menu>summary'),...hdr.querySelectorAll('.window-controls button')]){
 if (visible(el)&&!(el.getAttribute('aria-label')||el.getAttribute('title')||el.textContent).trim())issues.push('unlabelled-navigation');
}
return {issues:[...new Set(issues)],h:head.height,mainHeight:Math.round(main.height),offset:Math.round(Math.max(...centers)-Math.min(...centers)),nav:f(R),visibleBtns,total,
 nativeRight:Math.round(b(hdr.querySelector('.window-controls')).right),menu:pop&&visible(pop)?f(b(pop)):null};
}'''
TEXT='''ratio=>{const es=[document.documentElement,...document.querySelectorAll('body *:not(svg):not(svg *)')];
 window.fonts??=new WeakMap();for(const e of es){if(!fonts.has(e))fonts.set(e,e.style.fontSize||'');e.style.fontSize=fonts.get(e);}
 const nums=es.map(e=>parseFloat(getComputedStyle(e).fontSize)); if(ratio!==1)es.forEach((e,i)=>{if(nums[i])e.style.fontSize=nums[i]*ratio+'px'});
}'''
def click_tabs(p,logger):
 p.set_default_timeout(1200)
 for target in TARGETS:
  try:
   option=p.locator(f'header [data-page="{target}"], header [data-section="{target}"]').first
   if target in ('messages','notifications') and not option.is_visible():
    option=p.locator(f'header .account-menu [data-page="{target}"]')
   dropdown=option.locator('xpath=ancestor::details[1]')
   if dropdown.count():
    trigger=dropdown.locator(':scope > summary')
    if not dropdown.evaluate('e=>e.open'):trigger.click()
    pos=dropdown.locator(':scope > .nav-popover').bounding_box()
    if not pos or min(pos['width'],pos['height']) < 22 or pos['x']< -1.5 or pos['x']+pos['width']>p.viewport_size['width']+1.5 or pos['y']< -1.5 or pos['y']+pos['height']>p.viewport_size['height']+1.5:
     logger('popup-bounds',target,pos)
   option.click()
   active=p.locator('.page:not(.hidden)')
   expected='resources' if option.get_attribute('data-section') else target
   if active.get_attribute('id')!='page-'+expected:logger('click-no-page',target,active.get_attribute('id'))
   if dropdown.count() and dropdown.evaluate('e=>e.open'):logger('popup-after-selection',target,None)
   current=option.get_attribute('aria-current')
   if current!='page':logger('wrong-current',target,current)
   if target!='home' and p.locator('.app-nav [data-page="home"]').get_attribute('aria-current')=='page':logger('stale-home-current',target,None)
  except Exception as e:
   logger('click-error',target,str(e)[0:500])
   p.keyboard.press('Escape')
   p.evaluate('()=>document.querySelectorAll("header details").forEach(d=>d.open=false)')
def run(args):
 root=args.root.resolve();shots=args.out.resolve();shots.mkdir(parents=True,exist_ok=True)
 counts=Counter();first={}; errs=[];net=[];records=[];clicks=[]
 def record(tag,location,data):
  counts[tag]+=1
  if tag not in first:first[tag]=[location,data]
 with sync_playwright() as pw:
  b=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None, args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
  p=b.new_page(viewport={'width':1580,'height':855},bypass_csp=True,reduced_motion='reduce')
  p.route(re.compile(r'^https?://'),lambda r:(net.append(r.request.url),r.abort())[-1]);p.on('pageerror',lambda e:errs.append(str(e)))
  p.goto((root/'web/index.html').as_uri())
  fixture=(root/'tools/fixture_content_layout.js').read_text().replace('__APP_VERSION__','v'+(root/'web/version.txt').read_text().strip().removesuffix('.0'))
  fixture=fixture.replace("'Профессиональноориентированная'.repeat(4)","'Практикум по прикладной информатике'").replace("'40.02.04 Юриспруденция · '+title","'40.02.04 Юриспруденция'")
  p.evaluate(fixture);p.evaluate("loadContentScene('courses')")
  # Resize the same window in both directions. Capture every few CSS pixels across transitions.
  widths=sorted(set(list(range(320,2561,9)) + [320,321,359,375,390,400,480,520,521,599,600,639,640,641,719,720,721,767,768,769,799,800,819,820,830,831,849,850,899,900,959,960,961,999,1000,1023,1024,1025,1050,1100,1119,1120,1121,1169,1170,1171,1200,1280,1340,1366,1440,1580,1600,1920,2048,2559,2560]))
  quick=args.quick
  if quick:widths=[320,390,520,640,720,850,1024,1170,1366,1580,1920,2560]
  for zoom,seq in [(1,widths),(1.5,widths[::-1])]:
   for w in seq:
    h=568 if w<=600 else 400 if w<=900 else 768 if w<1440 else 1440
    p.set_viewport_size(dict(width=w,height=h));p.evaluate(TEXT,zoom);p.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
    info=p.evaluate(CELL);records.append([w,h,zoom,info])
    for issue in info['issues']:record(issue,[w,h,zoom],info)
  p.evaluate(TEXT,1)
  screenmap={(320,568):'messages',(390,650):'profile',(850,400):'document-check',(850,600):'curriculum',(900,1100):'contacts',(1024,600):'curriculum',(1366,768):'settings',(1920,1080):'quiz',(2560,1440):'courses'}
  for zoom in ([1] if quick else [1,1.25,1.5]):
   for (w,h),scene in screenmap.items():
    p.set_viewport_size(dict(width=w,height=h));p.evaluate(TEXT,zoom);p.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
    if not args.geometry_only:
     issues=[];click_tabs(p,lambda typ,target,data:(issues.append([typ,target]),record(typ,[w,h,zoom,target],data)));clicks.append([w,h,zoom,len(TARGETS),issues])
    if zoom==1:
     p.evaluate('loadContentScene',scene); p.screenshot(path=str(shots/f'{w}x{h}-{scene}.png'))
     if w==320:
      profile=p.locator('header .account-menu'); profile.locator('summary').click()
      p.screenshot(path=str(shots/'320x568-account.png'))
      p.keyboard.press('Escape')
    # Check status while a menu is open as the user drags between two sizes
    if not args.geometry_only:
     menu=p.locator('header .app-nav details').last
     try:
      menu.locator('summary').click();p.set_viewport_size(dict(width=w+16,height=h-3))
      option=menu.locator('.nav-popover button').last
      if menu.evaluate('e=>e.open'):option.click()
      p.keyboard.press('Escape')
     except Exception as e: record('resize-menu',[w,h,zoom],str(e)[:250])
  b.close()
 result={'source':root.name,'widths':len(widths),'geometry':len(records),'clicks':clicks,'errors':errs,'network':net,'issues':counts,'first':first,'records':records}
 (shots/'results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print(json.dumps({k:v for k,v in result.items() if k not in ('records','clicks')},ensure_ascii=False,indent=2),flush=True)
 if not args.baseline and (errs or counts or net):raise SystemExit(1)

def keyboard(root,output):
 sizes=[(213,379),(255,400),(320,568),(390,650),(850,400),(850,600),(1024,600),(1366,768)]
 res=[];fails=[]
 with sync_playwright() as pw:
  b=pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or None, args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
  p=b.new_page(bypass_csp=True,reduced_motion='reduce')
  p.route(re.compile('^https?://'),lambda r:r.abort())
  p.goto((root/'web/index.html').resolve().as_uri())
  p.evaluate((root/'tools/fixture_content_layout.js').read_text().replace('__APP_VERSION__','демо'))
  p.set_default_timeout(1200)
  for w,h in sizes:
   p.set_viewport_size(dict(width=w,height=h));p.evaluate("()=>{showPage('courses');closeNavigation();const nav=document.querySelector('.app-nav');nav.scrollLeft=0;}")
   ids=['home','Мои программы','courses','document-check','Колледж']
   if p.locator('.account-actions > .quick-icon').first.is_visible():ids+=['messages','notifications']
   first=p.locator('header .app-nav > button').first
   first.focus()
   seen=[]; clipped=[]
   for _ in range(24):
    p.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
    state=p.evaluate("""()=>{const el=document.activeElement,nav=el.closest('.app-nav');let r=el.getBoundingClientRect(),at=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
    return [el.dataset?.page||el.dataset?.section||el.ariaLabel||el.textContent.trim().slice(0,40),!!at&&el.contains(at),nav?.scrollLeft,Math.round(r.x),Math.round(r.width),[at?.tagName,at?.id,at?.classList?.[0]]];}""")
    if len(seen)==0 or seen[-1]!=state[0]:seen.append(state[0])
    if not state[1] and state[0] in ids: clipped.append(state)
    if len(seen)>=8:break
    p.keyboard.press('Tab')
   missing=[k for k in ids if k not in seen]
   entry={'window':[w,h],'tab':seen,'focusCenterOut':clipped,'missing':missing}
   if missing or clipped:fails.append(entry)
   nav=p.locator('header .app-nav')
   # keyboard only: expand course-program menu, enter its first action.
   summary=nav.locator('details > summary').first
   summary.focus();p.keyboard.press('Enter')
   if not summary.locator('..').evaluate('e=>e.open'):fails.append([w,'Enter did not open program'])
   p.keyboard.press('Tab');p.keyboard.press('Enter');p.wait_for_timeout(30)
   if not p.locator('#page-curriculum').is_visible():fails.append([w,'Keyboard cannot reach curriculum'])
   nav.locator('details > summary').last.focus();p.keyboard.press('Enter');p.keyboard.press('Escape')
   if nav.locator('details[open]').count():fails.append([w,'Escape did not close'])
   # Scroll the strip with a real wheel where overflowing: remove pressure
   # whether the user has to discover an invisible action or fixed icon remains.
   width,height,sw,cw=nav.evaluate('e=>[e.getBoundingClientRect().width,e.getBoundingClientRect().height,e.scrollWidth,e.clientWidth]')
   entry['strip']=[sw,cw]
   if sw>cw+1:
    nav.evaluate('e=>e.scrollLeft=0'); box=nav.bounding_box()
    p.mouse.move(box['x']+box['width']/2,box['y']+box['height']/2)
    p.mouse.wheel(sw,0);p.wait_for_timeout(240)
    after=nav.evaluate('e=>e.scrollLeft')
    entry['wheelOffset']=after
    if after<1:fails.append([w,'Horizontal wheel did not move overflowing strip'])
   res.append(entry)
  b.close()
 output.mkdir(parents=True,exist_ok=True)
 (output/'keyboard.json').write_text(json.dumps({'cases':res,'failures':fails},ensure_ascii=False,indent=2))
 print('Keyboard and trackpad:',len(res),'sizes /',len(fails),'problems.');print(str(fails)[:1500])
 if fails:raise SystemExit(1)

if __name__=='__main__':
 a=argparse.ArgumentParser(description=__doc__)
 a.add_argument('--root',type=Path,default=PROJECT)
 a.add_argument('--out',type=Path,default=Path('layout-results'))
 a.add_argument('--quick',action='store_true',help='Use a shorter width/text sweep')
 a.add_argument('--geometry-only',action='store_true',help='Do not run pointer or keyboard navigation')
 a.add_argument('--baseline',action='store_true',help='Record geometry without asserting the current layout')
 opt=a.parse_args();run(opt)
 if not opt.geometry_only and not opt.baseline:keyboard(opt.root.resolve(),opt.out.resolve())
