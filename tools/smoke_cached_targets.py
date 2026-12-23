"""Home → saved course/teacher before any plan poll, through the real Bridge. No HTTP."""
import argparse
import os
import re
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from smoke_home_cache import ADAPTER,GATE,MOCK,ROOT,Synthetic,TITLES,app,wait
from sdo_reborn.client import SDOError

TEACHER='Мария Сергеевна · демо'
NAME=TITLES[1]
class Targets(Synthetic):
    def activate(self,who):
        super().activate(who)
        self.resources.enter_context(patch.object(self.native.client,'_message_context',return_value=('',15)))
        def ajax(html,method,payload):
            if method=='core_message_get_member_info':
                assert payload['userids']==[311];self.lectures+=1
                return [{'id':311,'fullname':TEACHER}]
            assert method=='core_message_get_conversation_between_users'
            return {}
        self.resources.enter_context(patch.object(self.native.client,'_ajax',side_effect=ajax))

    def fetch(self,who,url):
        if urlsplit(url).path=='/course/view.php' and self.state=='offline':
            self.fetched.append((who,url));raise SDOError('Учебный портал недоступен')
        doc=super().fetch(who,url)
        if urlsplit(url).path=='/course/view.php':
            ident=parse_qs(urlsplit(url).query)['id'][0]
            return f'<html><body class="course-{ident}">{doc}</body></html>'
        if urlsplit(url).path=='/' and 'pid=' in url:
            out=BeautifulSoup(doc,'html.parser')
            for heading in out.select('.columnGrid h5'):
                if heading.get_text(strip=True)!=NAME: continue
                teacher=out.new_tag('span',attrs={'class':'course-teacher-plan-name'})
                link=out.new_tag('a',href='/user/profile.php?id='+('512' if self.state=='changed' else '311'))
                link.string=TEACHER;teacher.append(link);heading.insert_after(teacher)
                if self.state=='revoked':heading.clear();heading.string=NAME
            return str(out)
        return doc

    def dispatch(self,op,args):
        if op in ('open_saved_link','saved_plan_target'):
            start=len(self.fetched);data=getattr(self.native,op)(*args)
            self.clicked.append([url for _,url in self.fetched[start:]]);return data
        return super().dispatch(op,args)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--shot',type=Path);args=parser.parse_args()
    with ExitStack() as stack:
        deny=stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('unexpected HTTP')))
        stack.enter_context(patch.object(app,'LOG_DIR',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        fixture=Targets(stack); fixture.lectures=0;fixture.clicked=[]
        pw=stack.enter_context(sync_playwright());browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
          args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote']);stack.callback(browser.close)
        ctx=browser.new_context(viewport={'width':1896,'height':1026},device_scale_factor=1,reduced_motion='reduce')
        errors=[];blocked=[]
        ctx.route(re.compile('^https?://'),lambda r:(blocked.append(r.request.url),r.abort())[-1])
        ctx.expose_function('periodBridge',fixture.dispatch);ctx.add_init_script(MOCK+';'+ADAPTER+';'+GATE+
          ";pywebview.api.open_saved_link=(...a)=>periodBridge('open_saved_link',a)")
        def launch(who='a',gate=True,prime=False):
            fixture.activate(who)
            if prime:assert fixture.native.curriculum('701',True)['ok']
            p=ctx.new_page();p.on('pageerror',lambda e: errors.append(str(e)))
            p.goto((ROOT/'web/index.html').as_uri());p.evaluate(f"window.waitForPlan={str(gate).lower()};dispatchEvent(new Event('pywebviewready'))")
            if gate:wait(p,'!!window.continuePlan')
            return p
        def precheck(p):
            assert p.evaluate("homePlanCache.size===0 && markCalls===0")
            for panel in ['#home-plan','#home-progress']:
                x=p.locator(panel).get_by_role('link',name=NAME,exact=True)
                assert x.get_attribute('data-saved-target')=='course' and x.get_attribute('href')=='#'
            assert p.locator('#home-plan').get_by_role('link',name=TEACHER).get_attribute('data-saved-target')=='teacher'
        p=launch(gate=False);wait(p,'overallSnapshot?.pct===23.6 && !progressLoading');p.evaluate('flushHomeCache()')
        saved=fixture.native.load_home_cache()['planPresentation']
        hist=next(r for r in saved['plans'][0]['rows'] if r['title']==NAME)
        assert hist['teacherId']=='311' and hist['courseId']=='901' and hist['courseUrl']=='https://sdo.i-spo.ru/course/view.php?id=901&pid=701'
        assert hist['teacherUrl']=='https://sdo.i-spo.ru/user/profile.php?id=311' and 'accessible' not in hist
        p.close();p=launch();precheck(p)
        if args.shot:
            args.shot.parent.mkdir(parents=True,exist_ok=True)
            p.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · до фонового запроса к учебному плану'")
            p.screenshot(path=str(args.shot),animations='disabled')
        p.locator('#home-progress').get_by_role('link',name=NAME,exact=True).click()
        wait(p,"$('page-course').classList.contains('hidden')===false && $('assignment-list').textContent.includes('Тема')")
        assert fixture.clicked[-1]==['https://sdo.i-spo.ru/course/view.php?id=901&pid=701']
        assert not fixture.opened,"A second topics()/plan recheck should not happen."
        p.close();p=launch();precheck(p)
        p.locator('#home-plan').get_by_role('link',name=TEACHER).click()
        wait(p,"!$('page-reader').classList.contains('hidden') && $('reader-content').textContent.includes('Мария')")
        assert fixture.lectures==1 and fixture.clicked[-1]==[]
        p.close();fixture.state='offline';p=launch();precheck(p)
        p.locator('#home-plan').get_by_role('link',name=NAME,exact=True).click()
        wait(p,"$('assignment-list').textContent.includes('Не удалось открыть предмет')")
        assert fixture.clicked[-1]==['https://sdo.i-spo.ru/course/view.php?id=901&pid=701'] and p.locator('#page-course').is_visible()
        p.close();fixture.state='changed';p=launch(prime=True);precheck(p)
        p.locator('#home-plan').get_by_role('link',name=TEACHER).click()
        wait(p,"$('reader-status').textContent.includes('Не удалось открыть профиль преподавателя')")
        assert fixture.lectures==1
        p.close();fixture.state='revoked';p=launch(prime=True)
        p.locator('#home-plan').get_by_role('link',name=NAME,exact=True).click()
        wait(p,"$('assignment-list').textContent.includes('Не удалось открыть предмет')")
        p.evaluate('cacheWrites')
        assert fixture.clicked[-1]==[] and p.locator('#page-course').is_visible()
        p.close();p=launch()
        assert p.locator('#home-plan').get_by_role('link',name=NAME).count()==0
        assert p.locator('#home-plan').get_by_text(NAME,exact=True).is_visible()
        p.close();p=launch('b')
        assert p.locator('#home-plan').get_by_role('link',name=TEACHER).count()==0
        assert p.locator('#home-plan').get_by_role('link',name=NAME).count()==0
        assert not deny.called and not blocked and not errors,(blocked,errors)
        print('PASS: cached home names and teacher link before sync; one official course GET, no plan GET; same-session teacher; offline, revocation persisted, changed identity and account isolation.')

if __name__=='__main__':main()
