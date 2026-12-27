"""Offline portal-layout fixture -> Python parser -> Courses filter; internal diagnostic data must not appear in the public interface."""
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import Mock
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, wait

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from sdo_reborn.curriculum import parse_plan


def main():
    html = '''<button class="dropdown-toggle">Семестр 5</button>
    <a class="dropdown-item" href="/?pid=12&amp;sid=789&amp;private=TOP_SECRET">Семестр 2</a>
    <a class="dropdown-item" href="javascript:privateSwitch()">Семестр 4</a>
    <div class="columnGrid"><h5>Новая дисциплина</h5><span class="rate-span">В процессе изучения</span></div>'''
    client=Mock()
    result=parse_plan(client,BeautifulSoup(html,'html.parser'),'12','https://sdo.i-spo.ru/?pid=12')
    client._get.assert_not_called()
    report=result.diagnostics
    # Ensure untrusted extra fields from a bridge/cache cannot escape the UI export whitelist.
    report['personalInfo']='TOP_SECRET'
    for sem in report['semesters']:
        for target in sem['targets']:
            target['hints'].append('TOP_SECRET')
    response=json.dumps(dict(items=list(result),selectedSemester=result.selected,semesters=result.semesters,
                             complete=result.complete,diagnostics=report,ok=True),ensure_ascii=False)
    script=MOCK.replace('VERSION','fixture')+'\nwindow.pywebview.api.curriculum=async()=>('+response+');'
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
            args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        ctx=browser.new_context()
        net=[]; errors=[]
        ctx.add_init_script(script=script)
        ctx.route(re.compile('^https?://'),lambda r:(net.append(r.request.url),r.abort())[-1])
        page=ctx.new_page()
        page.on('pageerror',lambda e: errors.append(str(e)))
        page.goto((ROOT/'web/index.html').as_uri())
        page.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
        page.locator('.app-header [data-page=courses]:visible').first.click()
        field=page.locator('#course-semester')
        wait(page,"Array.from($('course-semester').options).some(x=>x.value==='2')")
        for selected in ['2','5','']:
            field.select_option(selected)
            txt=page.locator('#courses-list').inner_text()
            assert 'Скопировать диагностику' not in txt and 'Один отчёт' not in txt and 'TOP_SECRET' not in txt
            assert 'Не все семестры' not in txt
            if selected=='2': assert 'Не удалось загрузить этот семестр' in txt
            else: assert 'Новая дисциплина' in txt
        assert not net and not errors,(net,errors)
        browser.close()
    print('PASS: backend plan + real Courses UI + three filters, short local empty state; no global warnings or diagnostic controls.')
if __name__=='__main__':main()
