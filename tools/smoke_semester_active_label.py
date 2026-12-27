"""Public semester labels in the actual catalog, with independent synthetic profiles and plans."""
import argparse
import os
import re
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright
from smoke_period_bridge import ADAPTER, MOCK, OfflineBridge, PROGRAMS, ROOT, app, page as plan_page
from smoke_semester_ui import wait


class PeriodSelection(OfflineBridge):
    def __init__(self, resources, selected):
        self.selected = selected
        super().__init__(resources)

    def fetch(self, who, url):
        path = urlsplit(url)
        query = parse_qs(path.query)
        if path.path == '/' and set(query) == {'pid'} and query['pid'][0] in PROGRAMS[who]:
            pid = query['pid'][0]
            self.fetched.append((who,url))
            return plan_page(who,pid,self.selected[pid])
        return super().fetch(who,url)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shots', type=Path)
    args = parser.parse_args()
    if args.shots: args.shots.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        network, errors = [], []
        deny = stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('unexpected HTTP')))
        stack.enter_context(patch.object(app,'LOG_DIR',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        fixture = PeriodSelection(stack,{'701':3,'702':3})
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
                                     args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        stack.callback(browser.close)

        def session(who, selected):
            fixture.selected=selected; fixture.activate(who)
            ctx = browser.new_context(viewport={'width':1896,'height':1026},device_scale_factor=1,reduced_motion='reduce')
            ctx.route(re.compile('^https?://'), lambda r: (network.append(r.request.url),r.abort())[-1])
            ctx.expose_function('periodBridge',fixture.dispatch); ctx.add_init_script(MOCK + ';' + ADAPTER)
            p=ctx.new_page(); p.on('pageerror',lambda e: errors.append(str(e)))
            p.goto((ROOT/'web/index.html').as_uri()); p.evaluate("dispatchEvent(new Event('pywebviewready'))")
            wait(p,"overallSnapshot!==null && !progressLoading")
            p.locator('.app-header [data-page=courses]:visible').first.click()
            wait(p,"!$('page-courses').classList.contains('hidden') && $('course-semester').options.length>1")
            return p,ctx

        def check(p,sem):
            opts=p.locator('#course-semester option').all_text_contents()
            assert [o for o in opts if 'Действующий' in o]==([f'Семестр {sem} · Действующий'] if sem else []),opts
            assert not any('выбран на сайте' in o.lower() for o in opts)
            release=(ROOT/'web/version.txt').read_text(encoding='ascii').strip()
            assert p.locator('#app-version').inner_text()=='v'+release.removesuffix('.0')

        p,c=session('a',{'701':3,'702':3}); check(p,3)
        sem=p.locator('#course-semester')
        sem.select_option('1'); check(p,3)
        sem.select_option('3'); check(p,3)
        if args.shots:
            p.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · проверка без подключения к СДО'")
            p.screenshot(path=str(args.shots/'01-ОСЭК-Действующий-семестр.png'),animations='disabled')
            sem.click(); p.wait_for_timeout(250)
            p.screenshot(path=str(args.shots/'02-ОСЭК-Меню-семестров.png'),animations='disabled')
            p.keyboard.press('Escape')
        c.close()

        p,c=session('b',{'701':2}); check(p,2); c.close()
        p,c=session('a',{'701':1,'702':3}); check(p,None)
        p.locator('#course-program').select_option('701');check(p,1)
        p.locator('#course-program').select_option('702');check(p,3)
        c.close()
        assert not network and not errors and not fixture.violations and deny.call_count==0, (network,errors,fixture.violations)
    print('PASS: catalog shows exactly «Семестр N · Действующий» for the confirmed semester only; 2 profiles, 2 programs, mismatched selections, old semester browsing; real release label, no live SDO.')


if __name__ == '__main__':
    main()
