"""Offline verified interval GETs, production Bridge, and Courses UI. No external accounts."""
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, wait

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
from sdo_reborn.app import Bridge,SessionLock
from sdo_reborn.client import SDOClient
from sdo_reborn.sections import StudentSections
from test_personal_semesters import page,url
from test_semester_curriculum import card


def main():
    p,u='12','607'; periods={'3':'608','1':'146','4':'404'}
    current=card('Текущий предмет','В процессе изучения','/course/view.php?id=1093')
    extra=card('Только в другом интервале','В процессе изучения','/course/view.php?id=1094')
    old=card('Предмет из архива','Зачтено')
    responses={'/':'<nav class="side-nav"><div class="myprograms"><a href="/?pid=12">Программа</a></div></nav>',
      '/?pid=12':page(p,u,periods,'3',periods=[('608','16'),('608','92')],content=current),
      url(p,u,'146'):page(p,u,periods,'1',periods=[('146','8'),('146','88')],content=old),
      url(p,u,'404'):page(p,u,periods,'4',content='<p>Доступ закрыт</p>'+card('Скрытая дисциплина','Зачтено')),
      url(p,u,'608','92'):page(p,u,periods,'3',periods=[('608','92'),('608','16')],content=current+extra),
      url(p,u,'146','88'):page(p,u,periods,'1',periods=[('146','88'),('146','8')],content=old)}
    b=Bridge.__new__(Bridge);b._lock=SessionLock();b.client=SDOClient();b.client.username='fixture'
    b.student_sections=StudentSections(b.client)
    with patch.object(b.client,'_get',side_effect=responses.__getitem__) as read:
        result=b.curriculum(p)
    b.client.close()
    assert result['complete'] and [x.args[0] for x in read.call_args_list]==list(responses)
    js=MOCK.replace('VERSION','fixture')+'\nwindow.pywebview.api.curriculum=async()=>('+json.dumps(result,ensure_ascii=False)+');'
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
            args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        ctx=browser.new_context()
        net=[];errors=[]
        ctx.add_init_script(script=js);ctx.route(re.compile('^https?://'),lambda r:(net.append(r.request.url),r.abort())[-1])
        tab=ctx.new_page();tab.on('pageerror',lambda e: errors.append(str(e)))
        tab.goto((ROOT/'web/index.html').as_uri())
        tab.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
        tab.locator('.app-header [data-page=courses]:visible').first.click()
        wait(tab,"Array.from($('course-semester').options).some(x=>x.value==='1')")
        listing=tab.locator('#courses-list');sel=tab.locator('#course-semester')
        for s in ('1','3','4'):
            sel.select_option(s)
            state=listing.inner_text()
            assert not any(t in state for t in ('Показаны дисциплины выбранного','Не все семестры','Скопировать диагностику','Скрытая дисциплина')),state
            if s=='1':
                assert state.count('Предмет из архива')==1 and listing.locator('a,button.course-card').count()==0,state
            elif s=='3':
                assert state.count('Текущий предмет')==1 and state.count('Только в другом интервале')==1,state
            else:
                assert 'закрыт' in state.lower() and listing.locator('a,button.course-card').count()==0,state
        assert not net and not errors,(net,errors)
        browser.close()
    print('PASS: full Courses page, archived deduplication, current second interval, locked view; no false partial warnings.')
if __name__=='__main__':main()
