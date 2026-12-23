"""Public UI entry → real course/reader/form navigation under synthetic native delays. No live SDO."""
import json
import os
import re
from pathlib import Path

from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, wait

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = r"""
(() => {
 const api=pywebview.api;
 window.trace=[]; window.postCount=0; window.mode='MODE';
 window.courseURL='https://sdo.i-spo.ru/course/view.php?id=31&pid=12';
 const routes={
   quiz:['Тест по дисциплине','quiz','https://sdo.i-spo.ru/mod/quiz/attempt.php?attempt=11&cmid=22'],
   assign:['Самостоятельная работа','assign','https://sdo.i-spo.ru/mod/assign/view.php?id=44'],
   control:['Контрольная работа','assignpractice','https://sdo.i-spo.ru/mod/assignpractice/view.php?id=55'],
   attest:['Итоговая аттестация','page','https://sdo.i-spo.ru/mod/page/view.php?id=66'],
 };
 const [title,kind,url]=routes[mode];
 const hold=name=>new Promise(r=>window[name]=r);
 const realPlan=api.curriculum,realMarks=api.course_progress;
 api.curriculum=async(...args)=>{trace.push('plan');return realPlan(...args);};
 api.course_progress=async(...args)=>{trace.push('mark');return realMarks(...args);};
 api.topics=async()=>{trace.push('course');await hold('openCourse');return {ok:true,data:{overview:[],items:[{title,kind,url}]}};};
 api.dashboard_panel=async panel=>{
   trace.push('panel:'+panel);
   return {ok:true,data:{[panel==='calendar'?'events':panel]:[]}};
 };
 api.student_section=async(section,unused,address,foreground,active)=>{
   trace.push([section,foreground===true,active===true]);
   if(section==='calendar_day' && window.tickDay){trace.push('tick-day');if(!window.firstTick){
     window.firstTick=true;await hold('releasePanel');return {ok:false,deferred:true,reason:'foreground'};
   }}
   if(section==='material'){
     await hold('openJob');return {ok:true,data:{title,url,blocks:[],forms:[{token:'demo',buttons:['Сохранить ответ'],groups:[
       {question:false,content:'Учебный вопрос',widgets:[{kind:'text',name:'response',label:'Ваш ответ',value:'',options:[]}]}
     ]}]}};
   }
   return {ok:true,data:section==='profile'?{identity:{avatar:''}}:{events:[]}};
 };
 api.activity_submit=async()=>{postCount++;trace.push('post');await hold('releasePost');
    return {ok:true,data:{url:mode==='quiz'?'https://sdo.i-spo.ru/mod/quiz/review.php?attempt=11':url,blocks:[],forms:[],attemptCompleted:mode==='quiz'}};};
 api.logout=async()=>{trace.push('logout');return {ok:true};};
})();
"""


def check_deferred(browser,version,network,errors):
    # The portal did not fail when lower-priority reads yielded to a course. Neither a grant, known mark
    # nor the complete aggregate should be lost; the interrupted read must run again after the user returns.
    for target in ('curriculum','course_progress'):
        c=browser.new_context(viewport={'width':1500,'height':900})
        c.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        c.add_init_script(MOCK.replace('VERSION',version))
        p=c.new_page();p.on('pageerror',lambda e: errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri());p.evaluate("dispatchEvent(new Event('pywebviewready'))")
        wait(p,'overallSnapshot?.pct===25 && !progressLoading')
        p.evaluate("""op=>{
          const api=pywebview.api;window.lowCount=0;window.tapped=0;
          const original=api[op];api[op]=async(...a)=>{if(++lowCount===1){
            await new Promise(r=>window.yieldLow=r); return {ok:false,deferred:true,reason:'foreground'};
          }return original(...a);};
          api.topics=async()=>{++tapped;await new Promise(r=>window.releaseTopics=r);return {ok:true,data:{overview:[],items:[]}};};
          if(op==='curriculum')planTimes.set('12',1);else for(const v of progressCache.values())v.time=1;
          document.dispatchEvent(new Event('visibilitychange'));
        }""",target)
        wait(p,'!!window.yieldLow')
        p.locator('#home-progress').get_by_role('link',name='История России').click()
        wait(p,'!!window.releaseTopics');p.evaluate('yieldLow()');p.wait_for_timeout(950)
        assert p.evaluate("lowCount===1 && tapped===1 && homePlanCache.get('12').length===6 && overallSnapshot.pct===25 && !planFailures.size && !courseFailures.size")
        assert p.locator('#home-progress a').count()==4
        p.evaluate('releaseTopics()');p.locator('#course-back').click()
        wait(p,'lowCount>1 && !progressLoading && overallSnapshot.exact && overallSnapshot.pct===25')
        c.close()


def check_owner(browser,version,network,errors):
    c=browser.new_context(viewport={'width':1500,'height':900})
    c.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
    c.add_init_script(MOCK.replace('VERSION',version))
    p=c.new_page();p.on('pageerror',lambda e: errors.append(str(e)));p.goto((ROOT/'web/index.html').as_uri())
    p.evaluate("""()=>{
      pywebview.api.logout=async()=>({});
      pywebview.api.topics=async()=>{await new Promise(r=>window.releasePreviousCourse=r);return {ok:true,data:{overview:[],
        items:[{title:'Материал предыдущего профиля',url:'',kind:'page'}],progress:{completed:99,total:100}}};};
      const login=pywebview.api.login,read=pywebview.api.course_progress;
      pywebview.api.login=async()=>{const r=await login();window.other=true;
        rows=rows.filter(x=>x.title==='История России').map(x=>({...x,title:'Новый предмет'}));
        return {...r,username:'other-fixture',data:{...r.data,profile:{name:'Другой профиль'}}};};
      pywebview.api.course_progress=(...a)=>window.other?Promise.resolve({ok:true,data:{completed:0,total:10}}):read(...a);
      dispatchEvent(new Event('pywebviewready'));
    }""")
    wait(p,'overallSnapshot?.pct===25 && !progressLoading')
    p.locator('#home-progress').get_by_role('link',name='История России').click(); wait(p,'!!window.releasePreviousCourse')
    p.locator('.account-menu > summary').click();p.locator('.account-menu [data-page=settings]').click();p.locator('#logout').click()
    p.locator('#username').fill('other-fixture');p.locator('#password').fill('synthetic')
    p.locator('#login-form button[type=submit]').click()
    wait(p,"homeCacheOwner==='other-fixture' && overallSnapshot?.pct===0 && !progressLoading")
    p.evaluate('releasePreviousCourse()');p.wait_for_timeout(100)
    assert p.locator('#home-progress').get_by_role('link',name='Новый предмет').count()==1
    assert 'Материал предыдущего профиля' not in p.locator('#assignment-list').text_content()
    assert p.evaluate("overallSnapshot?.pct===0 && [...progressCache.values()].every(r=>r.data.completed===0)")
    c.close()

def run():
    version=(ROOT/'web/version.txt').read_text().strip().removesuffix('.0')
    network=[];errors=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
          args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        for mode in ('quiz','assign','control','attest'):
            c=browser.new_context(viewport={'width':1500,'height':900})
            c.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
            c.add_init_script(MOCK.replace('VERSION',version)+';'+FIXTURE.replace('MODE',mode))
            p=c.new_page();p.on('pageerror',lambda e:errors.append(str(e)));p.on('dialog',lambda d:d.accept())
            p.goto((ROOT/'web/index.html').as_uri());p.evaluate("dispatchEvent(new Event('pywebviewready'))")
            home=lambda:p.locator('.app-header [data-page=home]:visible').first.click()
            wait(p,"overallSnapshot?.pct===25 && !progressLoading")
            # A native push after startup changes today: app.js schedules a read of this specific day.
            p.evaluate("""()=>{window.tickDay=true;
              refreshInbox(homeCacheOwner,'calendar',{events:[]});
              refreshInbox(homeCacheOwner,'calendar',{events:[{id:'one',title:'Пример',url:'https://sdo.i-spo.ru/calendar/view.php?time='+Math.round(selectedDay.getTime()/1000)}]});
            }""")
            wait(p,'!!window.releasePanel')
            assert p.locator('#refresh-home-learning').count()==0
            # This row is old enough for an access recheck, but a full-plan GET must NOT precede the course click.
            p.evaluate("planTimes.set('12',Date.now()-115000)")
            p.locator('#home-progress').get_by_role('link',name='История России').click()
            wait(p,"!!window.openCourse && trace.includes('course')")
            assert p.evaluate("trace.filter(x=>x==='plan').length===1 && trace.filter(x=>x==='tick-day').length===1")
            p.evaluate("releasePanel();openCourse()")
            p.locator('#assignment-list a').first.click(); wait(p,'!!window.openJob')
            assert p.evaluate('trace.some(x=>x[0]==="material" && x[1] && x[2])')
            # Simulated timer/visibility and slow GET across job startup: never enqueue a new unrelated SDO read.
            p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            p.wait_for_timeout(475)
            assert p.evaluate("trace.filter(x=>x==='panel:deadlines').length===1")
            p.evaluate('openJob()');p.locator('[name=response]').fill('Черновик')
            # Park and revisit through actual navigation; forecasts/expired progress may wait, but the draft must survive.
            home();p.locator('#return-to-quiz').wait_for()
            p.evaluate("()=>{for(const r of progressCache.values())r.time=1;document.dispatchEvent(new Event('visibilitychange'));}")
            assert p.evaluate("trace.filter(x=>x==='mark').length===4 && trace.filter(x=>x==='tick-day').length===1")
            assert p.locator('#home-progress-total-value').inner_text()=='25%'
            p.locator('#return-to-quiz').click()
            assert p.locator('[name=response]').input_value()=='Черновик'
            p.locator('.activity-form button[type=submit]').last.click();wait(p,"postCount===1 && !!window.releasePost")
            # A second form submit and clicks away must not duplicate, abandon or re-render a pending response.
            p.locator('.activity-form').evaluate("f=>f.requestSubmit()")
            home();p.locator('#reader-back').click()
            assert p.locator('#page-reader').is_visible() and p.evaluate("postCount===1 && trace.filter(x=>x==='tick-day').length===1")
            p.evaluate('releasePost()');wait(p,"!$('reader-status').textContent.includes('сервер') && !submittingWork")
            home();wait(p,"trace.filter(x=>x==='tick-day').length===2 && trace.filter(x=>x==='mark').length>4")
            assert p.evaluate("postCount===1 && trace.filter(x=>x==='panel:deadlines').length===1 && !trace.includes('logout')")
            c.close()
        check_deferred(browser,version,network,errors);check_owner(browser,version,network,errors)
        browser.close()
    assert not errors and not network,(errors,network)
    print(json.dumps({'passed':['course access without full-plan preflight','busy reader and visibility timer','park/restore draft',
       'single uninterruptible submission','automatic resume after completion','deferred plan and marks retain coverage','late previous-account course ignored'],'jobs':['quiz','assignment','control','attestation by title'],
       'external_requests':len(network)},ensure_ascii=False))


if __name__=='__main__':run()
