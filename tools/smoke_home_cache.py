"""Fresh-launch and cache regression through Chromium → actual Bridge → strictly offline personal plans."""
import argparse
import os
import re
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright
from smoke_period_bridge import ADAPTER, MOCK, ROOT, OfflineBridge, app, page as semester_page
from smoke_semester_ui import wait
from sdo_reborn.client import SDOError


# The unrounded fractions average to 23.5% at one decimal; the ten displayed integers average to 23.6%.
VALUES = [(11,16),(0,12),(0,7),(1,6),(14,23),(2,23),(0,9),(4,5),(0,6),(0,8)]
TITLES = ['Экология','История России','Иностранный язык','Физическая культура','Бережливое производство',
          'Финансовая грамотность','Теория государства и права','Информационные технологии','История государства и права','Трудовое право']


class Synthetic(OfflineBridge):
    state='normal'
    def fetch(self,who,url):
        parsed=urlsplit(url); q=parse_qs(parsed.query)
        self.fetched.append((who,url))
        if url=='/':
            return '<nav class="side-nav"><div class="myprograms"><b class="sidenav-title">Тестовый план</b><a href="/?pid=701" class="active">План</a></div></nav>'
        if parsed.path=='/' and q.get('pid')==['701']:
            if self.state=='offline': raise SDOError('Учебный план временно недоступен')
            n={'1731':1,'1422':2,'1983':3,'1574':4}.get(q.get('periodid',['1983'])[0])
            assert n in (1,2,3,4) and ('viewuser' not in q or q['viewuser']==[{'a':'83001','b':'83002'}[who]])
            if self.state=='partial' and n==2: raise SDOError('Нет ответа по семестру')
            from bs4 import BeautifulSoup
            doc=BeautifulSoup(semester_page(who,'701',n),'html.parser')
            header=str(doc.select_one('.usermenu'))+str(doc.select_one('.eduplan-header'))
            if n==4:return header+'<p>Доступ закрыт. Завершите предыдущие дисциплины.</p>'
            def card(name,grade,index=None):
                label=name if index is None else f'<a href="/course/view.php?id={900+index}&amp;pid=701">{name}</a>'
                return f'<article class="columnGrid"><h5>{label}</h5><span class="rate-span">{grade}</span><span class="control-div">Зачёт</span></article>'
            if n==1:return header+''.join(card(f'Архив {i}','Зачтено') for i in range(25))
            if n==2:return header+card('Зачтённый прошлый предмет','Хорошо') + (
                card(TITLES[0],'Не зачтено',0) if who=='a' and self.state!='archived' else '')
            if who=='b':return header+card('Курс другого профиля','В процессе изучения',3)
            if self.state=='archived':return header+card('Историческая запись','Хорошо')
            # One Moodle course occurs twice (old debt and current), but Home must display/count it once.
            return header+''.join(card(t,'В процессе изучения',i) for i,t in enumerate(TITLES) if i)+card('Дубль прежнего долга','В процессе изучения',0)
        if parsed.path=='/course/view.php' and q.get('pid')==['701']:
            i=int(q['id'][0])-900
            done,total=(0,0) if self.state=='no-marks' else (0,10) if who=='b' else VALUES[i]
            return '<div id="region-main"><div class="course-content">'+''.join(
                f'<div class="activity"><a href="/mod/page/view.php?id={j+1000}">Тема {j}</a>'
                f'<span class="automatic-completion-conditions">{"Выполнено" if j<done else "Сделать"}: изучить</span></div>'
                for j in range(total))+'</div></div>'
        raise AssertionError('unexpected fixture read')


GATE="""
(() => {
 let original=pywebview.api.curriculum;window.planCalls=0;window.markCalls=0;
 const marks=pywebview.api.course_progress;
 pywebview.api.course_progress=(...a)=>{markCalls++;return marks(...a);};
 pywebview.api.curriculum=async(...args)=>{planCalls++;if(window.waitForPlan) {
   window.waitForPlan=false;await new Promise(r=>window.continuePlan=r);
 }return original(...args);};
})();
"""


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--shots',type=Path);args=parser.parse_args()
    if args.shots:args.shots.mkdir(parents=True,exist_ok=True)
    with ExitStack() as stack:
        deny=stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('unexpected HTTP')))
        stack.enter_context(patch.object(app,'LOG_DIR',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        fixture=Synthetic(stack); errors=[];network=[]
        pw=stack.enter_context(sync_playwright());browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
          args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote']);stack.callback(browser.close)
        ctx=browser.new_context(viewport={'width':1896,'height':1026},device_scale_factor=1,reduced_motion='reduce')
        ctx.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        ctx.expose_function('periodBridge',fixture.dispatch);ctx.add_init_script(MOCK+';'+ADAPTER+';'+GATE)
        def launch(who='a',gate=False):
            fixture.activate(who);p=ctx.new_page();p.on('pageerror',lambda e: errors.append(str(e)))
            p.goto((ROOT/'web/index.html').as_uri());p.evaluate(f"window.waitForPlan={str(gate).lower()};dispatchEvent(new Event('pywebviewready'))")
            return p
        def shot(p,name):
            if args.shots:
                p.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · проверка без подключения к СДО'")
                p.screenshot(path=str(args.shots/f'{name}.png'),animations='disabled')
        def check(p):
            assert p.locator('#home-progress-total-value').inner_text()=='23,6%'
            assert p.locator('#home-progress .progress-value').all_text_contents()==['69%','0%','0%','17%','61%','9%','0%','80%','0%','0%']
            assert p.locator('#home-plan .home-plan-row').count()==10
            assert 'Архив' not in p.locator('#home-plan').inner_text() and 'Зачтённый прошлый предмет' not in p.locator('#home-plan').inner_text()
            assert p.locator('#home-progress').get_by_text('Экология',exact=True).count()==1
        p=launch();wait(p,"overallSnapshot?.pct===23.6 && !progressLoading");check(p)
        assert p.evaluate('markCalls===10 && overallSnapshot.schema===2 && overallSnapshot.expected===10')
        assert round(100*sum(n/d for n,d in VALUES)/10,1)==23.5
        assert p.locator('#home-plan').get_by_text('Дубль прежнего долга',exact=True).count()==0
        assert p.evaluate('restoreOverall({...overallSnapshot,schema:1,pct:76},overallProgramIds())===null')
        shot(p,'01-Актуальные-предметы')
        p.locator('.app-header [data-page=courses]:visible').first.click(); p.locator('#course-semester').select_option('1')
        assert p.locator('#courses-list article.plan-course-closed').count()==25
        p.locator('#course-semester').select_option('2')
        assert p.locator('#courses-list button',has_text='Экология').count()==1 and p.locator('#courses-list article',has_text='Зачтённый прошлый предмет').count()==1
        p.locator('.app-header [data-page=home]:visible').first.click(); check(p)
        assert p.evaluate("markCalls===10 && planCalls===1")
        # Save was initiated with the coherent plan/aggregate, not solely by the 250ms timer.
        p.evaluate('cacheWrites')
        saved=fixture.native.load_home_cache()
        assert saved['overallProgress']['schema']==2 and saved['overallProgress']['pct']==23.6 and saved['planPresentation']['plans']
        # Only the actual previously confirmed course bookmark can be persisted here.
        # This fixture has no teacher profile URLs. A bookmark is not current access.
        for plan in saved['planPresentation']['plans']:
            for row in plan['rows']:
                identity=row.get('courseId','')
                wanted=f"https://sdo.i-spo.ru/course/view.php?id={identity}&pid={plan['program']}" if identity else None
                assert row.get('courseUrl')==wanted and 'teacherUrl' not in row
                assert not any(key in row for key in ('accessible','url','teacher_url','readOnly','granted','token'))
                assert all(not isinstance(v,str) or not v.startswith(('https:','http:')) or
                           k=='courseUrl' and v==wanted for k,v in row.items())
        p.close()
        # Restore BEFORE any plan result, so cached rows can never grant access to a student.
        p=launch(gate=True);wait(p,'!!window.continuePlan');check(p)
        assert p.locator('#home-plan a[data-saved-target=course], #home-progress a[data-saved-target=course]').count()==20
        assert p.locator('#home-plan-cache-state').is_hidden() and p.locator('#refresh-home-learning').count()==0
        assert p.evaluate('markCalls===0 && homePlanCache.size===0')
        shot(p,'02-Повторный-запуск')
        p.evaluate('continuePlan()');wait(p,"!progressLoading && $('home-progress').querySelectorAll('a').length===10")
        check(p);assert p.evaluate('markCalls===0 && planCalls===1')
        # Simulate cache age, then re-enter the real Home page. Reads refresh themselves, without a dedicated button.
        def expire_on_return(page):
            page.locator('.app-header [data-page=courses]:visible').first.click()
            page.evaluate("()=>{for(const r of progressCache.values())r.time=1;for(const id of planTimes.keys())planTimes.set(id,1);}")
            page.locator('.app-header [data-page=home]:visible').first.click()
        expire_on_return(p);wait(p,'!progressLoading && markCalls===10')
        assert p.evaluate('planCalls===2')
        p.close()
        fixture.state='offline';p=launch();wait(p,"overallPhase==='incomplete' && !progressLoading")
        check(p);assert p.locator('#home-plan a[data-saved-target=course],#home-progress a[data-saved-target=course]').count()==20
        assert p.locator('#home-plan-cache-state').inner_text()=='Не удалось обновить.'
        assert 'не все данные' in p.locator('#home-progress-explanation').inner_text()
        p.close()
        # Partial response: the old debt can request a fresh check; the ID is not a permission.
        fixture.state='partial'; p=launch();wait(p,"homePlanCache.size>0 && !progressLoading")
        assert p.locator('#home-plan').get_by_text('Экология',exact=True).count()==1
        assert p.locator('#home-plan a[data-saved-target=course]',has_text='Экология').count()==1
        assert p.locator('#home-progress-total-value').inner_text()=='23,6%'
        assert p.locator('#home-plan').get_by_role('link',name='Трудовое право').count()==1
        p.close()
        fixture.state='normal';p=launch('b',True);wait(p,'!!window.continuePlan')
        assert p.locator('#home-progress-total').get_attribute('aria-valuenow') is None
        assert p.locator('#home-progress').get_by_text('Экология',exact=True).count()==0
        p.evaluate('continuePlan()');wait(p,"overallSnapshot?.pct===0 && !progressLoading")
        assert p.locator('#home-plan .home-plan-row').count()==1
        p.close()
        # A confirmed tracker with zero topics replaces earlier numeric measurements; it is not 0%.
        fixture.state='no-marks';p=launch()
        wait(p,"!progressLoading && overallProgramsConfirmed && homePlanCache.size>0")
        expire_on_return(p); wait(p,"!progressLoading && !overallSnapshot && overallPhase==='settled'")
        p.evaluate('cacheWrites')
        stored=fixture.native.load_home_cache()['planPresentation']['plans'][0]['rows']
        assert all(r.get('progress',{}).get('total')==0 for r in stored if r['status'] in {'active','debt'})
        p.close()
        fixture.state='archived';p=launch();wait(p,"overallPhase==='settled' && !overallSnapshot && !progressLoading")
        assert p.locator('#home-progress-total').get_attribute('aria-valuenow') is None
        assert 'Нет актуальных дисциплин' in p.locator('#home-progress-explanation').inner_text()
        assert 'Нет актуальных дисциплин' in p.locator('#home-plan').inner_text()
        assert not network and not errors and not fixture.violations and deny.call_count==0, (network,errors,fixture.violations)
    print('PASS 1.73: 23.6% for ten displayed marks despite 26 archived grades; atomically persisted snapshot; real bridge restart / offline / partial / automatic refresh / second account / archive-only scope; no external HTTP.')


if __name__=='__main__':main()
