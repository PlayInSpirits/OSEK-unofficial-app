"""Authenticated restart → Courses while inbox/calendar and full plan are stalled. Synthetic; no HTTP."""
import os
import re
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from smoke_cached_targets import Targets,ADAPTER,MOCK,ROOT,NAME,app,wait
from sdo_reborn.client import SDOError

GATE="""
const local=pywebview.api;
for(const op of ['dashboard_panel','curriculum']) {
 const read=local[op];local[op]=async(...args)=>{
   if(window.blockStartup) await new Promise(resolve=>{(window.startupBlocks ||= []).push({op,resolve});});
   return read(...args);
 };
}
local.open_saved_link=async(...args)=>{
 const out=await periodBridge('open_saved_link',args);
 if(window.delayClick)await new Promise(r=>window.finishClick=r);
 return out;
};
"""

class PartialTargets(Targets):
    def fetch(self,who,url):
        if self.state=='partial-dates' and 'intervalid=291' in url:
            self.fetched.append((who,url));raise SDOError('Соседняя дата недоступна')
        html=super().fetch(who,url)
        if self.state=='partial-dates' and urlsplit(url).path=='/' and 'pid=' in url:
            page=BeautifulSoup(html,'html.parser');dates=page.select_one('ul.slidee')
            if dates:
                current=dates.select_one('a')['href']
                second=page.new_tag('li');link=page.new_tag('a',href=current.split('&intervalid=')[0]+'&intervalid=291')
                link.string='01.01.2034 - 01.02.2034';second.append(link);dates.append(second)
            return str(page)
        return html


def main():
    with ExitStack() as stack:
        deny=stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('unexpected HTTP')))
        stack.enter_context(patch.object(app,'LOG_DIR',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        fixture=PartialTargets(stack);fixture.lectures=0;fixture.clicked=[]
        pw=stack.enter_context(sync_playwright());browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
          args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote']);stack.callback(browser.close)
        ctx=browser.new_context(viewport={'width':1896,'height':1026},device_scale_factor=1,reduced_motion='reduce')
        errors=[];blocked=[]
        ctx.route(re.compile('^https?://'),lambda r:(blocked.append(r.request.url),r.abort())[-1])
        ctx.expose_function('periodBridge',fixture.dispatch);ctx.add_init_script(MOCK+';'+ADAPTER+';'+GATE)
        def launch(block=True,prime=False):
            fixture.activate('a')
            if prime:assert fixture.native.curriculum('701',True)['ok']
            p=ctx.new_page();p.on('pageerror',lambda e: errors.append(str(e)))
            p.goto((ROOT/'web/index.html').as_uri());p.evaluate(f"window.blockStartup={str(block).lower()};dispatchEvent(new Event('pywebviewready'))")
            if block:
                p.locator('.app-header [data-page=courses]:visible').first.click()
                wait(p,"$('courses-list').querySelector('[data-saved-target=course]')!==null")
                assert p.evaluate("homePlanCache.size===0 && startupBlocks.length>0")
            return p
        p=launch(False);wait(p,'overallSnapshot?.pct===23.6 && !progressLoading');p.evaluate('flushHomeCache()')
        menu=fixture.native.load_home_cache()['planPresentation']['plans'][0]
        assert menu['selectedSemester']=='3' and any(x=={'semester':'4','status':'locked'} for x in menu['semesters'])
        p.close();p=launch();sel=p.locator('#course-semester');catalog=p.locator('#courses-list')
        assert sel.locator('option').all_text_contents()==['Актуальные','Семестр 1','Семестр 2','Семестр 3 · Действующий','Семестр 4']
        assert catalog.locator('button[data-saved-target=course]').count()==10
        assert 'Дубль прежнего долга' not in catalog.inner_text() and 'Экология' in catalog.inner_text()
        sel.select_option('1');assert catalog.locator('article.plan-course-closed').count()==25 and not catalog.locator('button').count()
        sel.select_option('4');assert 'закрыт' in catalog.inner_text().lower() and not catalog.locator('button').count()
        sel.select_option('');catalog.get_by_role('button',name=re.compile(NAME)).click()
        wait(p,"!$('page-course').classList.contains('hidden') && $('assignment-list').textContent.includes('Тема')")
        cost=fixture.clicked[-1]
        assert [x for x in cost if x!='/']==['https://sdo.i-spo.ru/course/view.php?id=901&pid=701'],cost
        assert not fixture.opened and p.evaluate('startupBlocks.length>0')
        p.close();p=launch()
        p.evaluate('window.delayClick=true')
        button=p.locator('#courses-list').get_by_role('button',name=re.compile(NAME));clicked=len(fixture.clicked)
        button.evaluate("e=>{e.click();e.click();}")
        wait(p,'!!window.finishClick')
        assert len(fixture.clicked)==clicked+1 and p.locator('#page-course').is_visible()
        p.locator('#course-back').click()
        assert p.locator('[data-saved-target-status]').count()==0
        assert 'Проверяю доступ' not in p.locator('#page-courses').inner_text()
        p.locator('#course-semester').select_option('1');p.evaluate('finishClick()')
        wait(p,"studyNavigation.size===0")
        assert p.locator('#page-courses').is_visible() and p.locator('#course-semester').input_value()=='1'
        assert not p.locator('[data-saved-target-status]').count()
        p.close();fixture.state='partial-dates';p=launch(prime=True)
        p.locator('.app-header [data-page=home]:visible').first.click()
        before=fixture.native.load_home_cache()['planPresentation']['plans'][0]
        p.locator('#home-plan').get_by_role('link',name=NAME,exact=True).click()
        wait(p,"!$('page-course').classList.contains('hidden') && $('assignment-list').textContent.includes('Тема')")
        cost=fixture.clicked[-1]
        assert [x for x in cost if '/course/' in x]==['https://sdo.i-spo.ru/course/view.php?id=901&pid=701']
        assert not any('intervalid=' in x for x in cost)
        assert len([x for x in cost if parse_qs(urlsplit(x).query).get('periodid') and 'intervalid=' not in x])==0
        p.evaluate('cacheWrites')
        after=fixture.native.load_home_cache()['planPresentation']['plans'][0]
        assert {(r['semester'],r['title']) for r in before['rows']}=={(r['semester'],r['title']) for r in after['rows']}
        assert not p.locator('[data-saved-target-status]').count()
        p.close();fixture.state='revoked';p=launch(prime=True)
        p.locator('#courses-list').get_by_role('button',name=re.compile(NAME)).click()
        wait(p,"$('assignment-list').textContent.includes('Не удалось открыть предмет')")
        assert not any('/course/' in u for u in fixture.clicked[-1])
        p.locator('#course-back').click()
        assert p.locator('#courses-list').get_by_role('button',name=re.compile(NAME)).count()==0
        assert not errors and not blocked and not deny.called,(errors,blocked)
        print('PASS: cached Courses opens immediately with blocked baseline; actual/debt dedup, 4 remembered menus incl. locked, archive muted; no program, semester or interval re-read; changed filter ignores late results, revoked course not fetched.')
if __name__=='__main__':main()
