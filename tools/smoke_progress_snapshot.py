"""Regression through index.html/bridge-ready: atomic data, full reload, timeouts, profile handoff."""
import os
import re
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, ROOT, wait as wait_for

FIXTURE = r"""
(() => {
 let wall = 0;
 const original = Date.now.bind(Date); Date.now=()=>original()+wall;
 window.tickAge=n=>{wall+=n;};
 window.user=()=>sessionStorage.getItem('fixture.user') || 'a';
 window.mode=()=>sessionStorage.getItem('fixture.mode') || 'initial';
 const store=(u)=>'fixture.cache.' + u;
 const api=pywebview.api;
 const accountResult=()=>({ok:true,username:user(),data:{profile:{name:'Демо'},courses:[],events:[],deadlines:[],notifications:[]}});
 api.resume=api.login=async()=>accountResult();
 api.bootstrap=async()=>({saved:true,username:user()});
 api.student_section=async tab=>({ok:true,data:tab==='profile'?{identity:{avatar:''}}:{events:[]}});
 api.logout=async()=>({});
 api.load_home_cache=async()=>{
    const d=JSON.parse(sessionStorage.getItem(store(user())) || '{}');
    if (mode()==='hold') for(const plan of d.planPresentation?.plans||[]) for(const row of plan.rows)
      if(row.progress) row.progress.time=1; // prior process TTL elapsed
    return d;
 };
 api.save_home_cache=async(u,d)=>{if(u===user())sessionStorage.setItem(store(u),JSON.stringify(d));};
 api.programs=async()=>({ok:true,data:[{id:'12',label:'Программа',active:true}]});
 api.curriculum=async()=>({ok:true,complete:true,items:Array.from({length:user()==='a'?10:3},(_,i)=>({
   title:'Предмет '+(i+1),program:'12',semester:'1',status:'active',accessible:true,
   url:'https://sdo.i-spo.ru/course/view.php?id='+(1+i)+'&pid=12'}))});
 pythonStyleTimers();
 function pythonStyleTimers(){
   const set=window.setTimeout.bind(window);
   window.setTimeout=(fn,t,...args)=>set(fn,t===20000 && mode()==='timeout'?60:t,...args);
 }
 window.rawReads=[];
 api.course_progress=async url=>{
   const id=Number(new URL(url).searchParams.get('id')), who=user(), stage=mode();
   rawReads.push([id,who,stage]);
   if ((stage==='hold' && id===6) || (stage==='cross' && id===1) || (stage==='timeout' && id===1)
       || (stage==='b-hold' && id===2))
     await new Promise(resolve=>{(window.gates ||= {})[who]=resolve;});
   if(stage==='fail' && id===2) return {ok:false,error:'offline'};
   if(stage==='unknown') return {ok:true,data:{total:0,completed:0}};
   let completed=who==='b'?0:stage==='initial'?id-1:stage==='hold'?8:4;
   if(stage==='hold' && id===7) tickAge(305000); // The first replies must not drop out by the time the last arrives.
   return {ok:true,data:{completed,total:10}};
 };
 window.ready=()=>{
    window.painted=[];
    const meter=document.getElementById('home-progress-total');
    new MutationObserver(()=>{const n=meter.getAttribute('aria-valuenow');
      if(!painted.length || painted[painted.length-1]!==n) painted.push(n);
    }).observe(meter,{attributes:true,attributeFilter:['aria-valuenow']});
    window.dispatchEvent(new Event('pywebviewready'));
 };
 window.homeAgain=mode=>{
   sessionStorage.setItem('fixture.mode',mode);
   for(const v of progressCache.values())v.time=1; planTimes.clear(); courseFailures.clear();
   showPage('home');
 };
 window.asUser=async who=>{sessionStorage.setItem('fixture.user',who); return signedIn(accountResult());};
})();
"""


def main():
    network, errors = [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
                                     args=['--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage', '--no-zygote'])
        ctx = browser.new_context(viewport={'width': 1580, 'height': 855}, reduced_motion='reduce')
        ctx.route(re.compile('^https?://'), lambda r: (network.append(r.request.url), r.abort())[-1])
        ctx.add_init_script(MOCK + ';' + '\n' + FIXTURE)
        p = ctx.new_page()
        p.on('pageerror', lambda e: errors.append(str(e)))
        p.goto((ROOT / 'web/index.html').as_uri())
        meter = p.locator('#home-progress-total')
        caption = p.locator('#home-progress-explanation')
        def wait(expr):
            try:
                wait_for(p,expr)
            except AssertionError:
                print(errors,p.evaluate("({overallPhase,overallProgramsConfirmed,homeCacheOwner,cachedPrograms,plans:[...planTimes],loaded:progressLoading,rawReads,page:document.hidden})"))
                raise
        value = lambda: meter.get_attribute('aria-valuenow')
        p.evaluate('ready()')
        wait("overallSnapshot?.observed===10 && !progressLoading && sessionStorage.getItem('fixture.cache.a')?.includes('overallProgress')")
        assert value()=='45' and caption.is_hidden()
        assert p.evaluate('rawReads.length===10 && overallSnapshot.expected===10')
        # Real document reload with a separately restored per-user native-style disk snapshot.
        p.evaluate("sessionStorage.setItem('fixture.mode','hold')")
        p.reload(); p.evaluate('ready()')
        wait('!!window.gates?.a')
        assert value()=='45' and 'обновляем' in caption.inner_text()
        assert p.evaluate("rawReads.length===6 && !painted.some(n=>n!==null && n!=='45')")
        p.evaluate('gates.a()')
        wait("!progressLoading && overallSnapshot?.pct===80")
        assert p.evaluate("overallSnapshot.observed===10 && overallSnapshot.expected===10 && painted.filter(n=>n!=null).join(',')==='45,80'"),p.evaluate('painted')
        # One failed response, and then one hanging response: neither is a zero nor a new denominator.
        p.evaluate("homeAgain('fail')")
        wait("!progressLoading && overallPhase==='incomplete'")
        assert value()=='80' and 'не все данные' in caption.inner_text()
        p.evaluate("homeAgain('timeout')")
        wait("!progressLoading && overallPhase==='incomplete' && rawReads.some(v=>v[2]==='timeout')")
        assert value()=='80' and p.evaluate("rawReads.filter(v=>v[2]==='timeout').length===1")
        p.evaluate('gates.a()')
        assert value()=='80'  # discarded late bridge result
        p.evaluate("homeAgain('healthy')")
        wait("!progressLoading && overallSnapshot?.pct===40")
        # Switch accounts while A has an outstanding reply. B uses the same program and course identifiers.
        p.evaluate("homeAgain('cross')")
        wait("rawReads.some(v=>v[2]==='cross')")
        p.evaluate("""() => {sessionStorage.setItem('fixture.mode','b-hold'); return asUser('b');}""")
        wait("!!window.gates?.b")
        assert value() is None and not p.evaluate('overallSnapshot')
        p.evaluate('gates.a()'); assert value() is None
        p.evaluate('gates.b()')
        wait("!progressLoading && overallSnapshot?.observed===3")
        assert value()=='0' and caption.is_hidden()
        # The site explicitly returns zero tracked topics: no false 0%, unlike a legitimate 0/10.
        p.evaluate("homeAgain('unknown')")
        wait("!progressLoading && overallPhase==='settled' && !overallSnapshot")
        assert value() is None and 'нет подтверждённых отметок' in caption.inner_text()
        assert not errors and not network,(errors,network)
        browser.close()
        print('PASS 1.70: real entry + document reload; ten fresh readings; 45→80 once despite 305s clock advance; failure/timeout hold; 40 on recovery; late reply isolated across two logins; zero vs unknown.')


if __name__ == '__main__':
    main()
