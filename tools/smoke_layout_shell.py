"""Offline responsive checks for sign-in, home, window, navigation and footer.

CHROMIUM=/path/to/chromium [SCREEN_DIR=/tmp/frames] python tools/smoke_layout_shell.py
Uses only local fixtures; native window and remote SDO are not exercised.
"""
import json
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright
from smoke_ui_recovery import ROOT, SYNTH

LONG = 'Организация правового обеспечения профессиональной деятельности в государственных и муниципальных учреждениях'
TOKEN = 'МеждисциплинарнаяПреддипломнаяПрактикаБезПробелов' * 3
SIZES = [(1920,1080), (1580,855), (1366,768), (1171,680), (1024,600), (900,1100),
         (850,600), (850,400), (768,1050), (641,650), (640,650), (390,844),
         (320,568), (2560,720), (1920,420)]
TEXT = [(1580,855,1.5), (1366,768,1.5), (850,400,1.5), (850,600,1.25),
        (640,450,1.5), (320,568,1.5)]
# Scale computed text only, not the viewport or control hit areas.
SCALE = """([scope,zoom])=>{if(zoom===1)return;
const all=[...document.querySelector(scope).querySelectorAll('*')].filter(e=>
e.namespaceURI==='http://www.w3.org/1999/xhtml'&&!e.closest('svg')&&e.matches('button,summary,h1,h2,input,label,small,span,strong,p,div,select,footer,a'));
const sz=all.map(e=>parseFloat(getComputedStyle(e).fontSize));all.forEach((e,i)=>e.style.fontSize=sz[i]*zoom+'px');}"""

GEOMETRY = """() => {
const q=s=>document.querySelector(s), A=s=>Array.from(document.querySelectorAll(s)),
  box=e=>e.getBoundingClientRect(), shown=e=>e.checkVisibility() && box(e).width>0,
  label=e=>e.id||e.className||e.tagName, fail=[],tol=1.1;
function bounds(e,p){let r=box(e),b=box(p);if(r.left<b.left-tol||r.right>b.right+tol||r.top<b.top-tol||r.bottom>b.bottom+tol)fail.push(['outside',label(e),label(p),[r.x,r.y,r.width,r.height],[b.x,b.y,b.width,b.height]]);}
function separate(els){els=els.filter(shown);for(let i=0;i<els.length;i++)for(let j=i+1;j<els.length;j++){
 let a=box(els[i]),b=box(els[j]);if(Math.min(a.right,b.right)-Math.max(a.left,b.left)>tol &&Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>tol)fail.push(['overlap',label(els[i]),label(els[j])]);}}
function hit(e){if(!shown(e))return;let b=box(e);const at=document.elementFromPoint(b.x+b.width/2,b.y+b.height/2);if(!(at===e||e.contains(at)))fail.push(['miss',label(e),at?.id||at?.className]);}
const hdr=q('.app-header'), main=q('main.content'), footer=q('.release-footer'), cards=q('.dashboard-cards');
if(document.documentElement.scrollWidth>innerWidth || main.scrollWidth>main.clientWidth+1)fail.push(['horizontal-overflow',document.documentElement.scrollWidth,main.scrollWidth,main.clientWidth,A('#app *').filter(el=>shown(el)&&box(el).right>innerWidth+tol).slice(0,8).map(el=>[label(el),Math.round(box(el).right)])]);
if(box(main).bottom>box(footer).top+1||box(main).top<box(hdr).bottom-1)fail.push(['blocked-main']);
const tops=A('.app-header > .app-brand,.account-actions > .quick-icon,.account-menu > summary,.window-controls button,.app-nav > button,.app-nav > details > summary');
const rail=q('.app-nav'), clipped=hdr.hasAttribute('data-scroll-rail');
const inside=e=>!clipped || !rail.contains(e) || (box(e).left>=box(rail).left-1 && box(e).right<=box(rail).right+1);
const visibleTops=tops.filter(inside);separate(visibleTops);visibleTops.forEach(hit);
for(const el of visibleTops.filter(shown))bounds(el,hdr);
if(clipped&&innerWidth>=320)fail.push(['unnecessary rail scroll',innerWidth]);
for(const panel of cards.children){for(const kid of [...panel.children].filter(shown))bounds(kid,panel);}
separate([...cards.children]);separate([q('.study-hero'),cards,q('.dashboard-calendar')]);
for(const sel of ['.study-hero h1','#home-program-name'])bounds(q(sel),q('.study-hero'));
for(const el of A('.progress-heading,.aggregate-heading'))separate([...el.children]);
const regions=A('#home-progress,#home-plan,#home-deadlines,#mini-events');
for(const e of regions)if(e.clientHeight<Math.min(42,e.scrollHeight)||e.scrollWidth>e.clientWidth+1) fail.push(['unreadable region',e.id,e.clientHeight,e.scrollHeight,e.scrollWidth,e.clientWidth]);
for(const e of A('.progress-course-name,.home-plan-row strong,#mini-events .internal-link,#home-program-name,#home-program-status')) {
 if(!shown(e)||!e.textContent)continue;
 const rr=new Range();rr.selectNodeContents(e);const r=box(e);
 for(const l of rr.getClientRects())if(l.left<r.left-2||l.right>r.right+2)fail.push(['text',label(e),l.width,r.width]);
}
return {fail,header:box(hdr).height,main:box(main).height,plan:q('#home-plan').clientHeight};
}"""
# Scroll the LAST item into view in both its inner list and main; check that a
# visible pixel belongs to it, not to the app footer, another panel or overlay.
REACH = """sel=>{let e=document.querySelector(sel);if(!e)return false;
e.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
let b=e.getBoundingClientRect(),l=b.left,r=b.right,t=b.top,d=b.bottom;
for(let a=e.parentElement;a;a=a.parentElement){let s=getComputedStyle(a);if(/auto|scroll|hidden|clip/.test(s.overflowY)){
let q=a.getBoundingClientRect();l=Math.max(l,q.left);r=Math.min(r,q.right);t=Math.max(t,q.top);d=Math.min(d,q.bottom);}if(s.position==='fixed')break;}
t=Math.max(0,t);d=Math.min(innerHeight,d);const at=document.elementFromPoint((l+r)/2,(t+d)/2);
return d>t+1 && r>l+1 && !!at && (e===at||e.contains(at));}"""


def script(long):
    v=(ROOT/'web/version.txt').read_text().strip().removesuffix('.0')
    source=SYNTH.replace('SIGNED','false').replace('VERSION',json.dumps(v))
    source=source.replace("login:async()=>{throw Error('unexpected sign-in')}",
          "login:async(u,p)=>p==='mistake'?{ok:false,error:'Проверка ввода: '+%s}:{ok:true,username:'demo',data},logout:async()=>({ok:true})"%json.dumps(TOKEN))
    if long:
        source=source.replace("let programs=", "names[1]=%s;names[3]=%s;let programs="%(json.dumps(LONG),json.dumps(TOKEN)))
        source=source.replace("'40.02.04 Юриспруденция'",json.dumps('40.02.04 '+ LONG))
        source=source.replace("profile:{name:'Демо'}","profile:{name:'Демонстрационная-Фамилия Имя Отчество'}")
        source=source.replace("window.calls=[];", "events[2].title="+json.dumps(LONG)+";window.calls=[];")
        source=source.replace("[p==='calendar'?'events':p]:[]","[p==='calendar'?'events':p]:p==='deadlines'?[{title:"+json.dumps(LONG)+"}]:[]")
    return source


def navigation(p):
    p.get_by_role('button',name='Курсы',exact=True).click()
    assert p.locator('#page-courses').is_visible()
    p.locator('.app-nav details').first.locator('summary').click()
    p.get_by_role('button',name='Учебный план',exact=True).click()
    assert p.locator('#page-curriculum').is_visible()
    assert p.locator('.app-nav details').first.locator('summary').get_attribute('aria-current')=='location'
    assert p.locator('.home-shortcut').get_attribute('aria-current') is None
    college=p.locator('.app-nav details').last.locator('summary')
    college.click()
    assert p.evaluate(REACH,".app-nav details:last-child .nav-popover button:last-child")
    p.keyboard.press('Escape')
    assert college.evaluate("e=>e===document.activeElement && !e.parentElement.open")
    college.click()
    p.get_by_role('button',name='Контакты колледжа',exact=True).click()
    assert p.locator('#page-resources').is_visible() and p.locator('#resource-title').inner_text()=='Контакты колледжа'
    p.locator('.account-menu > summary').click()
    assert p.evaluate(REACH,'.account-menu .nav-popover button:last-child')
    p.get_by_role('button',name='Настройки',exact=True).click()
    assert p.locator('#page-settings').is_visible()
    p.get_by_role('button',name='Главная',exact=True).click()


def main():
    out=Path(os.environ['SCREEN_DIR']).resolve() if os.environ.get('SCREEN_DIR') else None
    if out:out.mkdir(parents=True,exist_ok=True)
    records={};errors=[];net=[]
    frame={(1580,855):'Home_FullHD',(850,600):'Home_850x600',(320,568):'Home_320x568',
           (2560,720):'Home_ultrawide',(900,1100):'Home_portrait',(1920,420):'Home_1920x420'}
    cases=[(w,h,1,False) for w,h in SIZES]+[(w,h,z,True) for w,h,z in TEXT]
    # Browser zoom-equivalent viewports (1.25x/1.5x) in addition to independent
    # text-only magnification above; DPR affects density, not layout CSS px.
    cases.extend([(680,480,1,True),(567,400,1,True),(213,379,1,True)])
    if os.environ.get('SHELL_CASE'):
        cases=[c for c in cases if f'{c[0]}x{c[1]}@{c[2]}'.startswith(os.environ['SHELL_CASE'])]
        assert cases, 'Unknown SHELL_CASE'
    with sync_playwright() as pw:
        br=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        for idx,(w,h,z,long) in enumerate(cases):
            key=f'{w}x{h}@{z}';theme=('graphite','night','plum','pearl')[idx%4]
            c=br.new_context(viewport={'width':w,'height':h},device_scale_factor=1.2 if (w,h)==(1580,855) else 1,reduced_motion='reduce')
            c.route(re.compile('^https?://'),lambda r:(net.append(r.request.url),r.abort())[-1])
            c.expose_function('readTestTheme',lambda:theme);c.expose_function('writeTestTheme',lambda t:True)
            c.add_init_script(script(long));p=c.new_page();p.on('pageerror',lambda e:errors.append(str(e)))
            p.set_default_timeout(5000);p.goto((ROOT/'web/index.html').as_uri());p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
            p.wait_for_function("calls.includes('done')")
            p.evaluate(SCALE,['#login',z])
            if w>=760 and h<=460 and z==1:
                assert p.evaluate('''() => {
                  const card=document.querySelector('.login-card'), f=document.querySelector('#login-form').getBoundingClientRect();
                  if(card.scrollHeight>card.clientHeight+1||document.querySelector('.login-title').getBoundingClientRect().right>f.left) return false;
                  return [...document.querySelectorAll('#login-form input,#login-form button')].every(e=>{
                    const r=e.getBoundingClientRect();return e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));});
                }'''),(key,'unnecessary scroll or inaccessible side-by-side login')
            if out and not long and (w,h)==(850,400):p.screenshot(path=str(out/'Login_850x400.png'))
            p.locator('#username').fill('demo');p.locator('#password').fill('mistake');p.get_by_role('button',name='Войти',exact=True).click()
            p.wait_for_function("document.querySelector('#login-status').textContent.includes('Проверка ввода')")
            for sel in ['#login-status','.login-disclaimer','#password']:
                assert p.evaluate(REACH,sel),(key,'login reach',sel)
            assert p.evaluate("!document.documentElement.scrollLeft && document.documentElement.scrollWidth===innerWidth && document.querySelector('.login-card').scrollWidth<=document.querySelector('.login-card').clientWidth+1"),key
            p.locator('#password').fill('fixture');p.get_by_role('button',name='Войти',exact=True).click()
            p.wait_for_function("document.querySelector('#home-progress-total-value').textContent==='55%'")
            p.evaluate(SCALE,['#app',z]);p.evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>requestAnimationFrame(r))))')
            data=p.evaluate(GEOMETRY);print(key,theme,data,flush=True)
            assert not data['fail'],(key,theme,data)
            if out and not long and (w,h) in frame:p.screenshot(path=str(out/(frame[(w,h)]+'.png')))
            if out and (w,h,z)==(850,600,1.25):p.screenshot(path=str(out/'Home_text_125.png'))
            for css in ['#home-progress .progress-row:last-child','#home-plan .home-plan-row:last-child','#home-deadlines > :last-child','#mini-events > :last-child']:
                assert p.evaluate(REACH,css),(key,'reach',css)
            navigation(p)
            if out and (w,h,z)==(320,568,1):
                p.locator('.account-menu > summary').click();p.screenshot(path=str(out/'Account_320x568.png'));p.keyboard.press('Escape')
            # Returned quizzes, global notices and failure text use their real
            # UI containers; no real attempt is opened/submitted for this test.
            p.evaluate("""txt=>{for(const id of ['message','home-program-status']){let e=document.getElementById(id);e.textContent=txt;e.classList.remove('hidden')}document.querySelector('#return-to-quiz').classList.remove('hidden');}""",LONG+' '+TOKEN)
            assert p.evaluate(REACH,'#home-program-status'),(key,'unreachable program status')
            assert p.evaluate(REACH,'#message'),(key,'unreachable status')
            assert p.evaluate(REACH,'#return-to-quiz'),(key,'unreachable return')
            assert p.evaluate('document.documentElement.scrollWidth===innerWidth'),(key,'notice overflow')
            records[key]=dict(theme=theme,**data);c.close()
        br.close()
    assert not errors and not net,(errors,net)
    if out:(out/'shell_metrics.json').write_text(json.dumps(records,ensure_ascii=False))
    print('PASS:',len(cases),'offline cases, including text enlargement, real login errors, single-row navigation, account, curriculum, footer, last items, no requests')

if __name__=='__main__':main()
