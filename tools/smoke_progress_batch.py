"""Home through index.html/bridge-ready: bounded groups, agreed per-item native protocol, atomic total, isolation."""
import os
import re
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, ROOT, wait

GROUPS = """
(() => {
 const api=pywebview.api, values=[69,0,0,17,61,9,0,80,0,0];
 window.waves=[];window.single=0;window.owner='a';window.changed=false;window.errorsInBridge=[];
 window.planLoads=0;window.rawAccount=()=>({ok:true,username:owner,data:{profile:{name:'Демо'},courses:[],events:[],deadlines:[],notifications:[]}});
 api.resume=api.login=async()=>rawAccount();api.logout=async()=>({});
 api.load_home_cache=async()=>({});api.save_home_cache=async()=>({});
 api.student_section=async tab=>({ok:true,data:tab==='profile'?{identity:{avatar:''}}:{events:[]}});
 const url=id=>'https://sdo.i-spo.ru/course/view.php?id='+id+'&pid=12';
 const row=i=>({title:'Учебный предмет '+i,program:'12',semester:'1',status:'active',accessible:true,url:url(i)});
 api.curriculum=async()=>(++planLoads,{ok:true,complete:true,items:[...Array.from({length:owner==='a'?10:3},(_,i)=>row(i+1)),
  {...row(99),status:'completed',url:'',accessible:false}]});
 api.course_progress=async()=>{++single;throw Error('Do not bypass a present batch endpoint');};
 api.course_progress_batch=jobs=>new Promise(resolve=>{
   const ids=jobs.map(o=>Number(new URL(o.url).searchParams.get('id')));
   if(jobs.length!==1 || !Number.isInteger(ids[0]) || ids[0]<1 || ids[0]>10 || typeof jobs[0].refresh!=='boolean')
      errorsInBridge.push('invalid batch');
   const who=owner;
   const items=ids.map(id=>({ok:true,data:{completed:who==='a'?(changed?40:values[id-1]):0,total:100}}));
   waves.push({ids,jobs,who,finish:(mode='ok')=>{
     resolve(mode==='limited' ? {ok:false,deferred:true,reason:'rate_limit',retryAfter:30} : mode==='whole' ? {ok:false,deferred:true} : {ok:true,items:mode==='short' ? items.slice(1) :
       items.map((item,i)=>mode==='partial'&&i===1?{ok:false,deferred:true,reason:'plan_refresh'}:item)});
   }});
 });
 window.age=()=>{for(const r of progressCache.values())r.time=1;document.dispatchEvent(new Event('visibilitychange'));};
 window.readBatch=(i,mode='ok')=>waves[i].finish(mode);
 window.paintLog=[];
 new MutationObserver(()=>{const v=document.querySelector('#home-progress-total')?.getAttribute('aria-valuenow');
   if(v!==null && v!==paintLog.at(-1))paintLog.push(v);}).observe(document,{subtree:true,attributes:true,attributeFilter:['aria-valuenow']});
})();
"""


def main():
    network=[];errors=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
          args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        c=browser.new_context(viewport={'width':1500,'height':900})
        c.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        c.add_init_script(MOCK.replace('VERSION',(ROOT/'web/version.txt').read_text().strip())+';'+GROUPS)
        p=c.new_page();p.set_default_timeout(5000);p.on('pageerror',lambda e: errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri());p.evaluate("dispatchEvent(new Event('pywebviewready'))")
        def wave(i):
            wait(p,f'waves.length==={i+1}')
            return p.evaluate(f'waves[{i}].ids')
        def release(i,kind='ok'):
            p.evaluate('([i,kind])=>readBatch(i,kind)',[i,kind])
        field=p.locator('#home-progress-total-value');names=p.locator('#home-progress .progress-value')
        for i in range(10):
            assert wave(i)==[i+1]
            assert p.evaluate("!overallSnapshot") and field.inner_text() in ('','—')
            if i==1:assert names.all_text_contents()[:1]==['69%']
            release(i)
        wait(p,'!progressLoading && overallSnapshot?.pct===23.6')
        assert field.inner_text()=='23,6%' and p.evaluate("paintLog.join(',')==='23.6' && overallSnapshot.expected===10")
        # A dirty measurement yields to foreground work without changing the published denominator.
        p.evaluate("""()=>{window.changed=true;dirtyProgress.add(courseKey(rowsForTest()[1].url));age();
          function rowsForTest(){return homePlanCache.get('12');}}""")
        assert wave(10)==[1];release(10)
        assert wave(11)==[2];assert p.evaluate('waves[11].jobs[0].refresh')
        release(11,'partial');wait(p,"!progressLoading && !!retryStudyTimer")
        assert field.inner_text()=='23,6%' and names.all_text_contents()[:2]==['40%','0%']
        assert p.evaluate("!courseFailures.size && !planFailures.size && dirtyProgress.size===1 && !planTimes.has('12') && planLoads===1 && homePlanCache.get('12').length===11")
        p.wait_for_timeout(120);assert p.evaluate('waves.length===12')
        assert wave(12)==[2] and p.evaluate('waves[12].jobs[0].refresh && planLoads===2')
        release(12)
        for idx,cid in enumerate((3,4,5,6,7,8,9,10), start=13):
            assert wave(idx)==[cid];release(idx)
        wait(p,"!progressLoading && overallSnapshot?.pct===40 && !dirtyProgress.size")
        assert p.evaluate("paintLog.join(',')==='23.6,40' && !single")
        # A malformed response must not shift a returned result onto a different URL and must not fan out retries.
        p.evaluate('age()');assert wave(21)==[1];release(21,'short')
        wait(p,"!progressLoading && overallPhase==='incomplete'")
        assert field.inner_text()=='40%' and p.evaluate('courseFailures.size===1 && waves.length===22 && !single')
        # A pending reply from A arrives after a real logout and a second validated sign-in with overlapping IDs.
        p.evaluate("courseFailures.clear();age()");assert wave(22)==[1]
        p.locator('.account-menu > summary').click();p.locator('.account-menu [data-page=settings]').click();p.locator('#logout').click()
        p.evaluate("window.owner='b'");p.locator('#username').fill('b');p.locator('#password').fill('fixture')
        p.locator('#login-form button[type=submit]').click();assert wave(23)==[1]
        release(22);assert p.evaluate("homeCacheOwner==='b' && !overallSnapshot && !progressCache.size")
        release(23);assert wave(24)==[2];release(24);assert wave(25)==[3];release(25)
        wait(p,'!progressLoading && overallSnapshot?.pct===0 && overallSnapshot.observed===3')
        assert names.all_text_contents()==['0%','0%','0%']
        # A portal-specified pause applies even if the Home tab or visibility listener is triggered repeatedly.
        p.evaluate('age()');assert wave(26)==[1];release(26,'limited')
        wait(p,"!progressLoading && progressRateResumeAt-Date.now()>29000")
        p.locator('.app-header [data-page=courses]:visible').first.click();p.locator('.app-header [data-page=home]:visible').first.click()
        p.evaluate("for(let i=0;i<6;i++)document.dispatchEvent(new Event('visibilitychange'))")
        p.wait_for_timeout(850);assert p.evaluate('waves.length===27 && !courseFailures.size && !single')
        p.evaluate("window.originalClock=Date.now.bind(Date);Date.now=()=>originalClock()+31_000;document.dispatchEvent(new Event('visibilitychange'))")
        assert wave(27)==[1];release(27);assert wave(28)==[2];release(28);assert wave(29)==[3];release(29)
        wait(p,'!progressLoading && overallSnapshot.pct===0')
        assert not errors and not network and p.evaluate('!single && !errorsInBridge.length'),(errors,network)
        browser.close()
    print('PASS sequential Home reads: 10 courses one by one, 23.6% atomic, deferred retry (no hot loop), malformed result ignored, no duplicate fallback, isolated second login; offline.')


if __name__=='__main__':main()
