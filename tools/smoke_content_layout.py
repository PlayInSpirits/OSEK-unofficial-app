"""Offline responsive regression for inner pages. No active college account or service calls."""
import argparse, json, os, re
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
SCENES='courses curriculum course messages notifications document-check settings contacts profile schedule grades news library webinars documents assignment quiz quiz-choice history book pdf key-modal notice-modal update-modal title-modal'.split()
SIZES=[(1920,1080),(1580,855),(1366,768),(1024,600),(850,600),(850,400),(900,1100),(768,1050),(390,650),(320,568),(2560,720)]
METRICS="""() => {
 const root=document.querySelector('dialog[open]') || document.querySelector('.page:not(.hidden)');
 const out=new Set(), W=innerWidth, r=root.getBoundingClientRect();
 function name(e){return e.id||[e.tagName,e.classList[0]].filter(Boolean).join('.');}
 if(r.left< -2||r.right>W+2||r.width<1)out.add('panel:'+name(root));
 if(root.matches('dialog')&&(r.bottom>innerHeight+2||r.top< -2))out.add('dialog-height');
 function excluded(e){return e.closest('.visually-hidden,.hidden,.theme-preview,[aria-hidden=true]')||e.type==='radio'&&e.closest('.theme-option');}
 for (const e of root.querySelectorAll('*')) {
   const a=e.getBoundingClientRect(), sty=getComputedStyle(e);
   if(!a.width||!a.height||excluded(e)||sty.visibility==='hidden')continue;
   // Long timetable/grade matrices retain a contained, independently scrollable table.
   if(e.closest('table') && e.closest('.resource-block,.quiz-results-scroll'))continue;
   if(a.width&& (a.right>r.right+2||a.left<r.left-2))out.add('outside:'+name(e));
   if(e.clientWidth>0 && e.scrollWidth>e.clientWidth+2 && !e.matches('input,select,textarea')
      &&(sty.overflowX==='visible'||e.matches('.activity-form,.student-card-dialog')) && !e.closest('svg') )
      out.add('overflow:'+name(e));
   if(e.matches('button,input,select,textarea')&&!e.disabled) {
    for(let n=e.parentElement;n&&n!==root;n=n.parentElement) {
     let s=getComputedStyle(n),b=n.getBoundingClientRect();
     if((s.overflowX==='hidden'||s.overflowX==='clip')&&(a.left<b.left-2||a.right>b.right+2))out.add('clipped:'+name(e));
    }
   }
   if(!['grid','flex','inline-flex'].includes(sty.display))continue;
   const kids=Array.from(e.children).filter(k=>!excluded(k)&&!['absolute','fixed'].includes(getComputedStyle(k).position)&&k.getClientRects().length);
   for(let i=0;i<kids.length;i++){let b=kids[i].getBoundingClientRect();
    for(let j=i+1;j<kids.length;j++){let c=kids[j].getBoundingClientRect();
     if(Math.min(b.right,c.right)-Math.max(b.left,c.left)>2&& Math.min(b.bottom,c.bottom)-Math.max(b.top,c.top)>2)
       out.add('overlap:'+name(kids[i])+'/'+name(kids[j]));
    }}
 }
 return [...out].sort();
}"""
def main():
 a=argparse.ArgumentParser()
 a.add_argument('--app-root',type=Path,default=ROOT);a.add_argument('--out',type=Path);a.add_argument('--baseline',action='store_true');a.add_argument('--fast',action='store_true')
 args=a.parse_args(); out=args.out
 if out:out.mkdir(parents=True,exist_ok=True)
 with sync_playwright() as pw:
  b=pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or None,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--single-process','--no-zygote'])
  p=b.new_page(reduced_motion='reduce',bypass_csp=True)
  errors=[];blocked=[]
  p.on('pageerror',lambda e: errors.append(str(e)))
  p.route(re.compile('^https?://'),lambda r:(blocked.append(r.request.url),r.abort())[-1])
  p.goto((args.app_root.resolve()/'web/index.html').as_uri())
  version=(args.app_root/'web/version.txt').read_text().strip().removesuffix('.0')
  p.evaluate((ROOT/'tools/fixture_content_layout.js').read_text().replace('__APP_VERSION__','v'+version))
  defects=[]; n=0
  for s in SCENES:
   try:p.evaluate('name=>loadContentScene(name)',s)
   except Exception as e:raise RuntimeError('Fixture '+s) from e
   for w,h in ([(850,400),(320,568),(390,650),(1024,600)] if args.fast else SIZES):
    p.set_viewport_size(dict(width=w,height=h))
    for scale in ([1,1.5] if args.fast else [1,1.25,1.5]):
     # Readability setting: enlarge all actual text, including author CSS specified in px.
     p.evaluate("""scale=>{if(!window.baseFontMap) window.baseFontMap=new WeakMap();
      const elements=[document.documentElement, ...document.querySelectorAll('body *:not(svg):not(svg *)')];
      const data=elements.map(e=>{if(!baseFontMap.has(e))baseFontMap.set(e,e.style.fontSize||'');e.style.fontSize=baseFontMap.get(e);return e;});
      const nums=data.map(e=>parseFloat(getComputedStyle(e).fontSize)); if(scale!==1) data.forEach((e,i)=>e.style.fontSize=(nums[i]*scale)+'px');
     }""",scale)
     failures=p.evaluate(METRICS); n+=1
     if failures:defects.append([s,w,h,scale,failures])
     if out and (w,h,scale,s) in [(850,400,1,'assignment'),(390,650,1,'profile'),(320,568,1,'quiz'),(390,650,1,'messages'),(850,400,1,'course'),(320,568,1,'settings'),(390,650,1,'course'),(1920,1080,1,'quiz'),(390,650,1,'document-check')]:
      p.screenshot(path=str(out/f'{s}_{w}x{h}.png'))
   p.evaluate("""()=>{if(window.baseFontMap) for(const e of [document.documentElement,...document.querySelectorAll('*')]) if(baseFontMap.has(e))e.style.fontSize=baseFontMap.get(e);}""")
  if out:(out/'measurements.json').write_text(json.dumps({'cases':n,'errors':errors,'failures':defects,'blocked':blocked},ensure_ascii=False,indent=2))
  print(f'{n} rendered cases, {len(defects)} failed. Unhandled JS: {errors}. External requests blocked: {len(blocked)}.')
  for s in SCENES:
   ds=[e for e in defects if e[0]==s]
   if ds:print(s,len(ds), sorted(set(x for row in ds for x in row[-1])))
  b.close()
  if not args.baseline and (errors or defects or blocked):raise SystemExit(1)
if __name__=='__main__':main()
