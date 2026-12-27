"""Offline geometry regression for the frameless window (real DOM, synthetic native bridge)."""
from pathlib import Path
import json
import os
import re
from playwright.sync_api import sync_playwright
from smoke_ui_recovery import ROOT, SYNTH

SIZES = [(1580, 855), (1341, 770), (1340, 770), (1180, 780), (1171, 780),
         (1170, 780), (1024, 768), (850, 600), (768, 650), (521, 660),
         (520, 660), (390, 650), (320, 568)]
GEOM = """() => {
 const q=s=>document.querySelector(s), r=e=>{let b=e.getBoundingClientRect();return [b.x,b.y,b.width,b.height]},
       g=q('.window-controls'), m=q('.account-menu > summary'), b=q('.app-brand');
 let hit=s=>[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length).every(e=>{
    const a=e.getBoundingClientRect(),at=document.elementFromPoint(a.x+a.width/2,a.y+a.height/2);
    return at===e || e.contains(at);
 });
 return {controls:r(g), brand:r(b), account:r(m), nav:r(q('.app-nav')), header:r(q('.app-header')),
    home:r(q('.study-hero')), frameStyle:[...g.children].map(e=>{
        const s=getComputedStyle(e), v=e.querySelector('svg:not(.window-icon-restore)');
        return [r(e).slice(2),r(v).slice(2),s.border,s.borderRadius,s.color,s.backgroundColor]}),
    ok:hit('.window-controls button, .app-brand, .account-menu > summary, .account-actions .quick-icon, .app-nav > button, .app-nav > details > summary'),
    scroll:document.documentElement.scrollWidth };
}"""

def center(box):
    return box[1] + box[3] / 2

def button_states(p):
    # Force pseudo-states only to sample the cascade; actual mouse/keyboard
    # forwarding and accessibility names are exercised separately below.
    cd=p.context.new_cdp_session(p)
    cd.send('DOM.enable');cd.send('CSS.enable')
    root=cd.send('DOM.getDocument')['root']['nodeId']; rows={}
    try:
        for name in ('minimize','maximize','close'):
            selector='#window-'+name; el=p.locator(selector)
            node=cd.send('DOM.querySelector',{'nodeId':root,'selector':selector})['nodeId']
            for state in ([],['hover'],['hover','active'],['focus','focus-visible']):
                cd.send('CSS.forcePseudoState',{'nodeId':node,'forcedPseudoClasses':state})
                p.wait_for_timeout(175)  # let real transitions settle, including reverse transitions
                rows[(name,tuple(state))]=el.evaluate("""e=>{
                  let s=getComputedStyle(e); void s.backgroundColor;
                  e.getAnimations().filter(x=>x.effect.target===e).forEach(x=>x.finish());
                  let svg=e.querySelector('svg:not(.window-icon-restore)');
                  return [s.width,s.height,s.border,s.borderRadius,s.color,s.backgroundColor,
                          s.outline,s.outlineOffset,s.opacity,s.transitionProperty,s.transitionDuration,
                          getComputedStyle(svg).width,getComputedStyle(svg).height];}""")
            cd.send('CSS.forcePseudoState',{'nodeId':node,'forcedPseudoClasses':[]})
    finally:
        cd.detach()
        p.wait_for_timeout(200)
    return rows

def run(root, base=False):
    version=(root/'web/version.txt').read_text().strip().removesuffix('.0')
    out=Path(os.environ['SCREEN_DIR']) if 'SCREEN_DIR' in os.environ else None
    if out: out.mkdir(parents=True,exist_ok=True)
    records={};interactions={};errors=[];net=[]
    signed=SYNTH.replace('SIGNED','false').replace('VERSION',json.dumps(version))
    signed=signed.replace("login:async()=>{throw Error('unexpected sign-in')}", """logout:async()=>({ok:true}),login:async()=>({ok:true,username:'demo',data}),
       window_command:async cmd=>{(window.cmds??=[]).push(cmd);if(cmd==='toggle_maximize'){window.mockMax=!window.mockMax;window.setWindowMaximized(window.mockMax)}}""").replace('sounds:false','sounds:false,nativeDrag:true,maximized:false')
    with sync_playwright() as pw:
        br=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        for theme in ('graphite','pearl','night','plum'):
            c=br.new_context(viewport={'width':1580,'height':855},device_scale_factor=1.2)
            c.route(re.compile('^https?://'),lambda r:(net.append(r.request.url),r.abort())[-1])
            c.expose_function('readTestTheme',lambda:theme)
            c.expose_function('writeTestTheme',lambda t:True)
            c.add_init_script(signed)
            p=c.new_page();p.on('pageerror',lambda e:errors.append(str(e)))
            p.goto((root/'web/index.html').as_uri());p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
            p.locator('#window-maximize[data-maximized=false]').wait_for()
            p.wait_for_timeout(1250)
            login=p.evaluate(GEOM); assert login['controls'][1]==8
            interactions[(theme,'login')]=button_states(p)
            if out and not base:p.screenshot(path=str(out/f'Login_{theme}.png'))
            p.locator('#username').fill('demo');p.locator('#password').fill('demo');p.get_by_role('button',name='Войти',exact=True).click()
            p.get_by_text('55%',exact=True).first.wait_for()
            p.wait_for_timeout(1100);p.mouse.move(900,620)
            if out and not base:p.screenshot(path=str(out/f'Home_{theme}.png'))
            interactions[(theme,'home')]=button_states(p)
            records[theme]={}
            for w,h in SIZES:
                p.set_viewport_size(dict(width=w,height=h));p.evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))');m=p.evaluate(GEOM);records[theme][str(w)]=m
                if not base:
                    if m['brand'][2]: assert abs(center(m['controls'])-center(m['brand']))<.03,(theme,w,m)
                    assert abs(center(m['controls'])-center(m['account']))<.03,(theme,w,m)
                    assert m['ok'] and m['scroll']==w,(theme,w,m)
                    assert m['controls'][0]+m['controls'][2]==w-9 and m['controls'][3]==32,(theme,w,m)
                    assert m['frameStyle']==login['frameStyle'],(theme,w,m,login)
            if not base:
                p.set_viewport_size(dict(width=850,height=600))
                controls=p.get_by_role('group',name='Управление окном');mini=p.locator('#window-minimize')
                mini.click();p.keyboard.press('Tab');maxi=p.locator('#window-maximize')
                assert maxi.evaluate("e=>e===document.activeElement && e.matches(':focus-visible')")
                p.keyboard.press('Enter');assert maxi.get_attribute('aria-label')=='Восстановить размер' and maxi.locator('.window-icon-restore').is_visible()
                p.keyboard.press('Space');assert maxi.get_attribute('aria-label')=='Развернуть' and maxi.locator('.window-icon-maximize').is_visible()
                p.get_by_role('button',name='Закрыть',exact=True).first.click()
                assert p.evaluate('window.cmds')==['minimize','toggle_maximize','toggle_maximize','close']
                p.locator('.app-brand').dblclick();assert p.evaluate('window.cmds.slice(-3)')==['drag','drag','toggle_maximize']
                p.locator('.account-menu > summary').click();p.get_by_role('button',name='Настройки',exact=True).click();p.locator('#logout').click()
                p.get_by_role('button',name='Войти',exact=True).wait_for();assert p.locator('.window-controls').evaluate('e=>e.parentNode===document.body && e.getBoundingClientRect().y===8')
            c.close()
        br.close()
    assert not errors and not net,(errors,net)
    return records,interactions

if __name__=='__main__':
    baseline=os.environ.get('BASELINE_ROOT')
    before,ib=run(Path(baseline).resolve(),True) if baseline else (None,None)
    after,ia=run(ROOT)
    if before:
        for key in ia:
            for state,v in ia[key].items():
                assert v==ib[key][state],(key,state,ib[key][state],v)
        print('All four pseudo-states, colours, frame, SVG dimensions, focus and transitions match 1.62 on login and home')
        for t in after:
            for w,m in after[t].items():
                if int(w)<1500: continue  # Smaller headers intentionally use the new fluid layout.
                assert all(m[key]==before[t][w][key] for key in ('brand','account','nav','header','home','frameStyle')),(t,w,m,before[t][w])
        print('Baseline comparison: all non-control rectangles and frame styles unchanged')
        for w in ('1580','1180','850','521','520','320'):
            b=before['graphite'][w];a=after['graphite'][w];print(w,'center offset (old → new):',center(b['controls'])-center(b['brand']),center(a['controls'])-center(a['brand']))
    if os.environ.get('SCREEN_DIR'):
        (Path(os.environ['SCREEN_DIR'])/'geometry.json').write_text(json.dumps(after,ensure_ascii=False))
    print('PASS 4 palettes × 13 widths, actual login/home/logout, pointer/keyboard, maximize/restore, drag and no network')
