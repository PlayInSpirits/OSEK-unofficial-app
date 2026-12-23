"""1.75 public UI scheduling and account-bound native inbox delivery. Synthetic traffic only."""
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK,wait

ROOT=Path(__file__).resolve().parents[1]
GATES="""
const a=pywebview.api;window.trace=[];window.owner="local-fixture";window.writes=0;
const note={id:"4",title:"Первое сообщение",body:"Описание",read:false};
a.begin_inbox_sync=async owner=>{trace.push(["begin",owner]);return new Promise(r=>window.finishNative=r);};
a.dashboard_panel=async(panel,background)=>{
  trace.push([panel,background===true]);
  if(panel==="deadlines" && !window.gate)await new Promise(r=>window.gate=r);
  if(panel==="notifications")return {ok:true,data:{notifications:[{...note}],unread_notifications:1}};
  return {ok:true,data:{deadlines:[]}};
};
a.conversations=async background=>{trace.push(["messages",background===true]);return {ok:true,items:[{id:7,name:"Наставник",unread:2}]};};
a.search_people=async()=>({ok:true,data:[{id:8,name:"Найденный человек"}]});
a.mark_notification_read=async()=>{writes++;return {ok:true,data:{unread:0}};};
a.conversation_messages=async()=>({ok:true,items:[]});
a.mark_conversation_read=async()=>({ok:true});
const pc=a.curriculum;a.curriculum=async (...args)=>{trace.push(["plan"]);return pc(...args);};
const pg=a.programs;a.programs=async (...args)=>{trace.push(["programs"]);return pg(...args);};
a.student_section=async(section,x,url,foreground)=>{trace.push([section,foreground===true]);
  return {ok:true,data:section==="profile"?{identity:{avatar:""}}:{events:[]}};};
a.logout=async()=>({ok:true});const orig=a.login;
a.login=async()=>{const r=await orig();return {...r,username:"second-student"};};
"""

def run():
    version=(ROOT/'web/version.txt').read_text().strip().removesuffix('.0')
    errors=[];network=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
          args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        c=browser.new_context(viewport={'width':1500,'height':930})
        c.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        c.add_init_script(MOCK.replace('VERSION',version)+';'+GATES)
        p=c.new_page();p.on('pageerror',lambda e: errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri());p.evaluate("dispatchEvent(new Event('pywebviewready'))")
        nav=lambda name:p.locator('.app-header [data-page='+name+']:visible').first.click()
        wait(p,'!!window.gate')
        assert p.evaluate("trace.some(e=>e[0]==='begin' && e[1]==='local-fixture') && !trace.some(e=>['calendar','messages','notifications','plan','programs'].includes(e[0]))")
        nav('courses');p.wait_for_timeout(60)
        assert not p.evaluate("trace.some(e=>e[0]==='plan'||e[0]==='programs')")
        # Direct reads stay live while both startup services deliberately remain unresolved.
        nav('notifications');wait(p,"$('notifications-list').textContent.includes('Первое сообщение')")
        assert p.evaluate("trace.filter(e=>e[0]==='notifications' && e[1]===false).length===1 && writes===0")
        p.locator('#notifications-list summary').click();wait(p,'writes===1')
        p.evaluate("""refreshInbox(owner,'notifications',{unread:1,items:[{id:'4',title:'Первое сообщение',body:'Обновлено',read:false},{id:'5',title:'Новое'}]})""")
        p.wait_for_timeout(80)
        assert p.locator('#notifications-list details[open]').count()==1 and p.evaluate('writes===1')
        nav('messages');wait(p,"$('conversation-list').textContent.includes('Наставник')")
        p.locator('#conversation-list button').first.click()
        p.locator('#message-text').fill('Личный черновик')
        p.locator('#people-search-input').fill('человек');p.locator('#people-search-form').evaluate('e=>e.requestSubmit()')
        wait(p,"$('conversation-list').textContent.includes('Найденный')")
        p.evaluate("""refreshInbox(owner,'messages',[{id:10,name:'Добавлен'}]);refreshInbox(owner,'calendar',{events:[{title:'Пара',url:'https://sdo.i-spo.ru/calendar/view.php?time=10000'}]})""")
        assert p.locator('#message-text').input_value()=='Личный черновик' and 'Найденный' in p.locator('#conversation-list').inner_text()
        assert p.evaluate("model.events.length===1 && cachedPanels.calendar.events.length===1")
        nav('home');p.locator('#mini-days button').first.click()
        wait(p,"trace.some(x=>x[0]==='calendar_day' && x[1]===true)")
        p.evaluate('gate()');wait(p,'overallSnapshot?.pct===25 && !progressLoading')
        assert p.evaluate("trace.findIndex(x=>x[0]==='profile')<trace.findIndex(x=>x[0]==='plan') && trace.filter(x=>x[0]==='plan').length===1")
        # No web recurring duplicate: all three have only one native registration, manual reads above
        # have no background flag, even after >1 cadence. Timer cadence itself is tested in native tests.
        p.clock.install();p.clock.fast_forward(600_001)
        assert p.evaluate("trace.filter(e=>e[0]==='begin').length===1 && trace.filter(e=>['notifications','messages'].includes(e[0])&&e[1]).length===0")
        p.locator('#message-text').evaluate('e=>e.value=""')
        p.locator('.account-menu > summary').click();p.locator('.account-menu [data-page=settings]').click();p.locator('#logout').click()
        p.locator('#username').fill('second-student');p.locator('#password').fill('synthetic');p.locator('#login-form button[type=submit]').click()
        wait(p,"homeCacheOwner==='second-student' && trace.filter(x=>x[0]==='begin').length===2")
        p.evaluate("""refreshInbox('local-fixture','calendar',{events:[{title:'Чужая пара'}]});
          refreshInbox('local-fixture','messages',[{id:99,name:'Чужая переписка'}]);
          refreshInbox('local-fixture','notifications',{unread:91,items:[{title:'Чужое уведомление'}]});""")
        assert p.evaluate("!model.events.some(i=>i.title==='Чужая пара') && model.unread_notifications!==91")
        assert 'Чужая переписка' not in p.locator('#conversation-list').text_content()
        c.close();browser.close()
    assert not errors and not network,(errors,network)
    print('PASS: idle plan ordering, synchronous user navigation, native-only 600 s ownership, no duplicate mark/read or draft reset, account switch; offline.')

if __name__=='__main__':run()
