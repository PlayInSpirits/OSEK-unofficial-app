"""Offline update lifecycle and real release-notice UI. No external API or credentials."""
import argparse
import json
import os
import re
import time
from pathlib import Path
from playwright.sync_api import sync_playwright
from smoke_ui_recovery import SYNTH

ROOT = Path(__file__).resolve().parents[1]
NOTE = {
    'id': 'demo-1.65-to-1.66',
    'fromVersion': '1.65.0', 'toVersion': '1.66.0', 'partial': False, 'more': 0,
    'items': ['Автообновление при запуске.',
              'Тесты и черновики не прерываются.',
              'Краткая история изменений.'],
}
BRIDGE = r"""(() => {
  const api=window.pywebview.api;
  window.stats={installs:0,acks:[],notices:0}; window.sessionMock=SETUP;
  api.check_for_update=async()=>window.getCheck ? window.getCheck() : sessionMock.state;
  api.refresh_update=async()=>sessionMock.state;
  api.install_update=async()=>{++stats.installs; return window.onInstall ? await onInstall() : {ok:true};};
  api.update_notice=async()=>{++stats.notices; return sessionMock.notice && !localStorage.getItem('mock-ack:'+sessionMock.notice.id)?sessionMock.notice:null;};
  api.acknowledge_update_notice=async id=>{stats.acks.push(id);localStorage.setItem('mock-ack:'+id,'1');return {ok:true};};
  api.conversations=async()=>({ok:true,items:[{id:1,name:'Куратор программы'}]});
  api.conversation_messages=async()=>({ok:true,items:[{text:'Здравствуйте!',mine:false}]});
  api.mark_conversation_read=async()=>({ok:true});
  api.send_message=async()=>new Promise(resolve=>window.finishMessage=resolve);
  api.study_ai_settings=async()=>({ok:true,profiles:[],active:''});
  api.study_ai=async()=>({ok:false});
  api.student_section=async (kind,sub,url)=> kind==='material'?
    (window.readingCall ? readingCall(url) : {ok:true,data:{url,title:'Тест по дисциплине',blocks:[],forms:[]}}):
    {ok:true,data:kind==='calendar_day'?{events:[]}:{identity:{}}};
  api.activity_submit=async()=>new Promise(resolve=>window.finishPost=resolve);
  api.activity_pick=async()=>new Promise(resolve=>window.finishPick=resolve);
  api.logout=async()=>({ok:true});
  window.quizURL='https://sdo.i-spo.ru/mod/quiz/attempt.php?attempt=42&cmid=9';
  window.assignmentURL='https://sdo.i-spo.ru/mod/assign/view.php?id=51';
  window.formsFor=(upload=false)=>[{token:'demo',buttons:[upload?'Сохранить ответ':'Закончить попытку'],upload,
    existingCount:0,existingFiles:[],maxFiles:1,allowedExtensions:['.pdf'],uploadRules:'Формат PDF',
    groups:[{question:false,content:'Учебный вопрос',widgets:[{kind:'text',name:'response',label:'Ваш ответ',value:'',options:[]}]}]}];
})()"""
ENTRY = (ROOT / 'web' / 'index.html').as_uri()
IDLE={'supported':True,'checked':True}
READY={**IDLE,'ready':True,'version':'1.66.0'}
DOWNLOAD={**IDLE,'working':True,'version':'1.66.0'}


def wait(p, predicate, timeout=5):
    # Playwright's own wait_for_function uses in-page eval in some engines;
    # keep the application's original CSP enabled in this test instead.
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        if p.evaluate(predicate): return
        p.wait_for_timeout(40)
    raise AssertionError('Not reached: '+predicate+' '+str(p.evaluate('window.stats')))


def run(args):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
                  args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        issues=[]; network=[]; passed=[]
        def start(theme='graphite',state=None,notice=None,signed=True,size=(1896,1026),dispatch=True):
            c=browser.new_context(viewport=dict(width=size[0],height=size[1]),reduced_motion='reduce')
            c.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
            c.add_init_script(SYNTH.replace('SIGNED',str(signed).lower()).replace('VERSION',"'1.66'").replace('await readTestTheme()',json.dumps(theme))+
                ';'+BRIDGE.replace('SETUP',json.dumps({'state':state if state is not None else IDLE,'notice':notice})))
            p=c.new_page();p.set_default_timeout(5000);p.on('pageerror',lambda e:issues.append(str(e)))
            p.on('dialog',lambda d:d.accept());p.goto(ENTRY)
            if dispatch: p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
            return c,p
        def home(p):p.wait_for_selector('#app:not(.hidden)')
        def state(p,data):p.evaluate('async s=>{sessionMock.state=s;await refreshUpdateDisplay();}',data)
        def screenshot(theme,size,stem):
            c,p=start(theme=theme,notice=NOTE,size=size)
            try:
                home(p); d=p.locator('#release-notice');d.wait_for()
                wait(p,"document.querySelector('#home-progress-total-value').textContent==='55%'")
                dim=d.bounding_box();assert dim['x']>=0 and dim['y']>=0 and dim['width']+dim['x']<=size[0]+1 and dim['y']+dim['height']<=size[1]+1
                assert d.locator('li').count()==3
                if args.out:
                    p.wait_for_timeout(300)
                    p.screenshot(path=str(args.out/(stem+'.png')))
                assert d.evaluate("e=>document.activeElement.id === (e.scrollHeight>e.clientHeight+1 ? 'release-title' : 'release-done')")
                p.keyboard.press('Escape');assert d.is_hidden()
                wait(p,'stats.acks.length===1')
                p.reload();p.evaluate("window.dispatchEvent(new Event('pywebviewready'))");home(p)
                wait(p,'stats.notices>0');assert d.is_hidden() and p.evaluate('stats.acks.length')==0
                passed.append('notice:'+stem)
            finally: c.close()
        if args.out: args.out.mkdir(parents=True,exist_ok=True)
        for theme in ('graphite','pearl','night','plum'): screenshot(theme,(1896,1026),theme+'-1896x1026')
        for size in [(320,568),(850,400),(390,300)]:screenshot('graphite',size,f'narrow-{size[0]}x{size[1]}')
        if not args.shots_only:
            regress(start,home,state,passed)
        browser.close()
        assert not issues and not network,(issues,network)
        print(json.dumps({'passed':passed,'errors':issues,'externalRequests':network},ensure_ascii=False,indent=2))


def regress(start,home,state,passed):
    def ok(name,c,p,installs=0):
        assert p.evaluate('stats.installs')==installs,(name,p.evaluate('stats'))
        passed.append(name);c.close()
    def expect_installed(p,n=1):
        wait(p,'stats.installs==='+str(n))
    def expect_safe(p):
        assert p.locator('#update-dialog').is_hidden() and p.evaluate('stats.installs')==0
        assert p.locator('#update-waiting').is_visible()
    def menu(p,page):
        if page=='settings':p.locator('.account-menu > summary').click()
        p.locator(f'.app-header [data-page="{page}"]:visible').first.click()
    def go_course(p):
        menu(p,'courses');p.locator('#courses-list .course-card').first.click()
    def topics(p):
        p.evaluate("""() => {
          pywebview.api.course_filter=async()=>false;
          pywebview.api.topics=async()=>({ok:true,data:{overview:[],items:[
            {kind:'quiz',title:'Тест по дисциплине',url:quizURL},
            {kind:'assign',title:'Самостоятельная работа',url:assignmentURL},
            {kind:'assignpractice',title:'Контрольная работа',url:'https://sdo.i-spo.ru/mod/assignpractice/view.php?id=23'}]}});
          window.readingCall=async u=>{(window.reads||=[]).push(u);return {ok:true,data:{url:u,title:'Учебная работа',blocks:[],forms:formsFor(u!==quizURL)}}};
        }""")
    # Startup is independent of being signed in. Close/start duplicate UI events:
    # even with a verified release from cold launch, no login / duplicate install.
    c,p=start(state=READY,signed=False);expect_installed(p)
    p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
    assert not p.evaluate("calls.includes('bootstrap')")
    ok('ready before login; no double install',c,p,1)

    c,p=start(state={'supported':True,'checked':False},signed=True)
    p.wait_for_timeout(250)
    assert not p.evaluate("calls.includes('bootstrap')") and p.locator('#login-form button[type=submit]').is_disabled()
    state(p,DOWNLOAD);p.locator('#update-dialog').wait_for()
    assert not p.evaluate("calls.includes('resume')")
    state(p,READY);expect_installed(p);ok('metadata pending at cold startup; release arrives before authentication',c,p,1)

    c,p=start(state={'supported':True,'checked':False},signed=True)
    wait(p,"calls.includes('resume')",timeout=14)
    home(p);ok('12-second metadata deadline opens offline startup',c,p)

    c,p=start(signed=True,dispatch=False)
    p.evaluate("""()=>{pywebview.api.bootstrap=async()=>new Promise(r=>window.finishBootstrap=r);
      window.dispatchEvent(new Event('pywebviewready'));}""")
    wait(p,'!!window.finishBootstrap');state(p,READY);expect_installed(p)
    p.evaluate("finishBootstrap({saved:true,username:'demo'})")
    p.wait_for_timeout(200)
    assert not p.evaluate("calls.includes('resume')")
    ok('release arrives during credentials read; no late resume behind installer',c,p,1)

    c,p=start(state=DOWNLOAD,signed=True)
    p.locator('#update-dialog').wait_for()
    assert not p.evaluate("calls.includes('resume')")
    p.keyboard.press('Escape');assert p.locator('#update-dialog').is_visible()
    state(p,{**IDLE,'error':'Нет сети'});home(p)
    p.locator('#update-continue').click()
    assert p.locator('#update-dialog').is_hidden()
    ok('download before auto-login; offline releases interface',c,p)

    c,p=start(state=DOWNLOAD,signed=False)
    p.locator('#update-dialog').wait_for()
    p.evaluate("waitingSince=Date.now()-245000")
    state(p,DOWNLOAD);p.locator('#update-continue').click()
    wait(p,"calls.includes('bootstrap')")
    state(p,READY);expect_installed(p)
    ok('stalled downloader releases login / later verified package resumes',c,p,1)

    c,p=start(state={**IDLE,'error':'Вне сети'})
    home(p);menu(p,'courses');assert p.locator('#courses-list').is_visible()
    ok('offline startup is usable',c,p)

    # Real course-card + topic + submit. A late check cannot race a live quiz.
    c,p=start();home(p);topics(p);go_course(p)
    p.evaluate("""()=>{window.getCheck=()=>new Promise(r=>window.finishCheck=r);refreshUpdateDisplay();}""")
    p.get_by_role('link',name='Тест по дисциплине').click()
    p.locator('[name=response]').fill('Мой ответ')
    p.evaluate('s=>{delete window.getCheck;sessionMock.state=s;finishCheck(s)}',READY)
    expect_safe(p)
    menu(p,'home');p.locator('#return-to-quiz').click()
    assert p.locator('[name=response]').input_value()=='Мой ответ'
    p.locator('.activity-form button[type=submit]').last.click()
    wait(p,'!!window.finishPost')
    expect_safe(p)
    p.evaluate("finishPost({ok:false,error:'После 404 статус попытки не подтверждён'})")
    wait(p,"document.querySelector('.activity-form').innerText.includes('не подтверждён')")
    expect_safe(p);assert p.locator('[name=response]').input_value()=='Мой ответ'
    assert p.locator('.activity-form button[type=submit]').last.is_disabled()
    p.evaluate("""window.readingCall=async()=>({ok:true,data:{url:'https://sdo.i-spo.ru/mod/quiz/review.php?attempt=42&cmid=9',
      blocks:[],forms:[],notice:'Попытка завершена.',attemptCompleted:true}})""")
    p.get_by_role('button',name='Обновить форму').click()
    expect_installed(p);ok('quiz race: parked answer, unconfirmed 404, explicit success (no auto-post)',c,p,1)

    c,p=start();home(p);topics(p);go_course(p)
    p.get_by_role('link',name='Самостоятельная работа').click()
    p.locator('[name=response]').fill('Сохранить содержимое ответа')
    p.get_by_role('button',name='Прикрепить файл',exact=True).click()
    state(p,READY);expect_safe(p)
    p.evaluate("finishPick({ok:true,names:['Работа.pdf'],sizes:[300]})")
    menu(p,'courses');p.locator('#courses-list .course-card').first.click()
    p.get_by_role('link',name='Контрольная работа').click()
    assert p.locator('#page-course').is_visible() and p.evaluate('reads.length')==1
    expect_safe(p);p.locator('#return-to-quiz').click()
    assert 'Работа.pdf' in p.locator('.activity-form').inner_text() and p.locator('[name=response]').input_value()=='Сохранить содержимое ответа'
    p.locator('.activity-form button[type=submit]').last.click();expect_safe(p)
    p.evaluate("finishPost({ok:true,data:{url:assignmentURL,blocks:[],forms:[]}})")
    expect_installed(p);ok('assignment and selected file survive navigation; new work denied, submit then install',c,p,1)

    c,p=start();home(p);topics(p);go_course(p)
    p.get_by_role('link',name='Самостоятельная работа').click()
    p.locator('[name=response]').fill('Частичный ответ');state(p,READY)
    p.locator('.activity-form button[type=submit]').last.click()
    p.evaluate("""()=>{const f=formsFor(true); f[0].groups[0].widgets[0].value='Частичный ответ';
      finishPost({ok:true,data:{url:assignmentURL,blocks:[],forms:f,notice:'Проверьте поля'}});}""")
    wait(p,"document.querySelector('#reader-status').textContent==='Проверьте поля'")
    expect_safe(p);assert p.locator('[name=response]').input_value()=='Частичный ответ'
    p.locator('.activity-form button[type=submit]').last.click()
    p.evaluate("finishPost({ok:true,data:{url:assignmentURL,blocks:[],forms:[]}})")
    expect_installed(p);ok('HTTP 200 and editable form does not mean work completed',c,p,1)

    c,p=start();home(p);menu(p,'messages');p.locator('.conversation-row').first.click()
    f=p.locator('#message-text');f.fill('Первый черновик')
    state(p,DOWNLOAD);expect_safe(p);state(p,READY);expect_safe(p)
    p.locator('#message-form button').click();wait(p,'!!window.finishMessage')
    f.fill('Следующее сообщение')
    p.evaluate("finishMessage({ok:true})")
    wait(p,"!document.querySelector('#message-form button').disabled")
    assert f.input_value()=='Следующее сообщение';expect_safe(p)
    p.locator('#message-form button').click();p.evaluate("finishMessage({ok:false,error:'Нет связи'})")
    assert f.input_value()=='Следующее сообщение';expect_safe(p)
    f.fill('');expect_installed(p);ok('draft, in-flight message, edit during send, failed send',c,p,1)

    c,p=start();home(p);menu(p,'settings')
    p.evaluate("window.onInstall=async()=>({ok:false,error:'Недостаточно места'})")
    state(p,READY);expect_installed(p);p.locator('#update-continue').click()
    for _ in range(3):state(p,READY)
    assert p.locator('#update-dialog').is_hidden()
    p.evaluate("window.onInstall=async()=>({ok:true})")
    p.locator('#install-update').click();expect_installed(p,2)
    ok('failed install releases UI; only explicit retry repeats',c,p,2)

    c,p=start();home(p)
    p.evaluate("window.onInstall=async()=>stats.installs===1?{ok:false,deferred:true}:{ok:true}")
    state(p,READY);expect_installed(p,1)
    p.wait_for_timeout(200)
    assert p.evaluate('stats.installs')==1 and p.locator('#update-continue').is_hidden()
    expect_installed(p,2);ok('native write in progress; bounded retry without extra install',c,p,2)

    # The real "Создать черновик" button drives the entire hand-off, including
    # awaiting the native save dialog after generation, even when the user
    # reads another tab before finishing the save.
    c,p=start();home(p);topics(p)
    p.evaluate("""() => {
      const topics=pywebview.api.topics;
      pywebview.api.topics=async(...args)=>{const a=await topics(...args);
        a.data.items.push({kind:'book',title:'Тема 1. Основы права',url:'https://sdo.i-spo.ru/mod/book/view.php?id=17'});
        return a;};
      pywebview.api.study_ai_settings=async()=>({ok:true,active:'test',profiles:[{mode:'gemini',id:'test'}]});
      window.readingCall=async u=>({ok:true,data:{url:u,title:'Самостоятельная работа',assignmentInstructions:'Подготовьте работу по теме.',blocks:[],forms:formsFor(true)}});
      pywebview.api.study_assignment_doc=async()=>{await new Promise(r=>window.finishGeneration=r);
        await new Promise(r=>window.finishSaving=r);return {ok:true,saved:true,opened:false};};
    }""")
    go_course(p);p.get_by_role('link',name='Самостоятельная работа').click()
    p.get_by_role('combobox',name='Учебный материал для этой работы').select_option('0')
    p.get_by_role('button',name='Создать черновик',exact=True).click()
    wait(p,'!!window.finishGeneration');state(p,READY);expect_safe(p)
    menu(p,'home');expect_safe(p)
    p.evaluate('finishGeneration()');wait(p,'!!window.finishSaving');expect_safe(p)
    p.evaluate('finishSaving()');expect_installed(p)
    ok('Gemini draft + native save: finish both, even after switching tabs',c,p,1)

    c,p=start();home(p)
    p.evaluate("""() => {
      const old=pywebview.api.student_section;
      pywebview.api.student_section=async(s,...args)=>s!=='teacher'?old(s,...args):{ok:true,data:{
        title:'Преподаватель',contact:{id:5,canMessage:true,name:'Тестовый преподаватель'}}};
      openReader('teacher','Преподаватель','https://sdo.i-spo.ru/user/view.php?id=5');
    }""")
    teacher=p.get_by_role('textbox',name='Вопрос преподавателю')
    teacher.fill('Вопрос по работе');state(p,READY);expect_safe(p);menu(p,'home')
    expect_safe(p);p.get_by_role('button',name='Вернуться к сообщению').click()
    assert teacher.input_value()=='Вопрос по работе'
    p.get_by_role('button',name='Отправить вопрос').click();wait(p,'!!window.finishMessage')
    menu(p,'home');expect_safe(p)
    p.evaluate("finishMessage({ok:true})");expect_installed(p)
    ok('teacher draft survives tab switch / late successful send releases parked draft',c,p,1)

    c,p=start(notice=NOTE,signed=False,dispatch=False)
    p.evaluate("pywebview.api.acknowledge_update_notice=async()=>({ok:false})")
    p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
    p.locator('#release-notice').wait_for()
    p.locator('#release-ack-status').wait_for()
    p.locator('#release-done').click();p.evaluate('pollReleaseNotice()')
    assert p.locator('#release-notice').is_hidden()
    ok('journal ack failure: warn and do not show twice within process',c,p)

    # Shrink-wrap the real modal with the maximum length of release notes
    # and increased OS text, not just the short screenshot captions.
    c,p=start(size=(320,280),signed=False,dispatch=False)
    p.evaluate("""() => {document.documentElement.style.fontSize='24px';
      sessionMock.notice={id:'long',fromVersion:'1.60',toVersion:'1.66',
        items:Array.from({length:3},(_,i)=>'Учебные материалы: '+('подробности изменения '.repeat(5))+i),more:12,partial:false};
      window.dispatchEvent(new Event('pywebviewready'));}""")
    p.locator('#release-notice').wait_for()
    assert p.evaluate("document.activeElement.id==='release-title' && document.querySelector('#release-notice').scrollTop===0")
    p.keyboard.press('Tab')
    assert p.evaluate("document.activeElement.id==='release-done' && document.activeElement.getBoundingClientRect().bottom<=innerHeight")
    p.keyboard.press('Enter');assert p.locator('#release-notice').is_hidden()
    ok('large text plus long changelog starts at heading and exposes button by Tab',c,p)

    c,p=start(signed=True,dispatch=False)
    p.evaluate("""()=>{pywebview.api.log_event=async(k,d)=>{if(k==='startup')calls.push(d)};
      window.dispatchEvent(new Event('pywebviewready'));}""")
    home(p)
    assert p.evaluate("calls.includes('interface_ready') && calls.indexOf('interface_ready')<calls.indexOf('bootstrap') && calls.indexOf('bootstrap')<calls.indexOf('resume')")
    ok('native acknowledgement follows local interface and precedes network login',c,p)

    c,p=start(signed=False,dispatch=False)
    p.evaluate("""()=>{pywebview.api.log_event=async(k,d)=>calls.push(d);
      pywebview.api.settings=async()=>{throw Error('Local settings missing')};
      window.dispatchEvent(new Event('pywebviewready'));}""")
    wait(p,"calls.includes('done')")
    assert not p.evaluate("calls.includes('interface_ready')")
    ok('broken local settings never acknowledge an upgraded launch',c,p)

    c,p=start(signed=False,notice={**NOTE,'fromVersion':None,'items':[],'partial':True})
    d=p.locator('#release-notice');d.wait_for()
    assert p.locator('#release-meta').is_visible() and '→' not in p.locator('#release-range').inner_text()
    wait(p,'stats.acks.length===1')
    p.reload();p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
    wait(p,'stats.notices>0');assert d.is_hidden()
    ok('unknown previous version / no published descriptions; restart without dismissal',c,p)



if __name__=='__main__':
    a=argparse.ArgumentParser(description=__doc__);a.add_argument('--out',type=Path);a.add_argument('--shots-only',action='store_true');run(a.parse_args())
