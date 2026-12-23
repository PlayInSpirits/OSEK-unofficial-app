"""Offline app/Bridge regression. Every student, period, date, and course below is synthetic.

Only SDOClient._get and login are fixtures. Programs, curriculum parsing, permissions, activity
counts, per-account aggregate cache and presentation run through the production Python/JS code.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import threading
from contextlib import ExitStack
from html import escape
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, ROOT, wait

sys.path.insert(0, str(ROOT))
from sdo_reborn import app
from sdo_reborn.client import SDOClient
from sdo_reborn.sections import StudentSections


PROGRAMS = {'a': ('701', '702'), 'b': ('701',)}
STUDENTS = {'a': '83001', 'b': '83002'}
SITE = 'https://sdo.i-spo.ru'
LABELS = {'a': 'Альфа', 'b': 'Бета'}
# Nonsequential values: the ordinal displayed on screen is NOT the portal's periodid.
PERIODS = {p: dict(enumerate((1731, 1422, 1983, 1574, 1175), 1))
           for p in set(PROGRAMS['a'])}
PERIODS['702'] = dict(enumerate((517, 563, 602, 514), 1))


def q_plan(pid, owner, n):
    return f'/?pid={pid}&viewuser={STUDENTS[owner]}&periodid={PERIODS[pid][n]}'


def self_marker(who):
    return f'<div class="usermenu"><a href="/user/profile.php?id={STUDENTS[who]}">Профиль</a></div>'


def menu(who):
    return self_marker(who) + '<nav class="side-nav">' + ''.join(
        f'<div class="myprograms"><b class="sidenav-title">План {p}</b>'
        f'<a href="/?pid={p}" class="{"active" if i == 0 else ""}">План</a></div>'
        for i, p in enumerate(PROGRAMS[who])) + '</nav>'


def course_id(pid, semester):
    return f'{pid}{semester}0'


def activities(done):
    return '<div id="region-main"><div class="course-content">' + ''.join(
        f'<div class="activity"><a href="/mod/page/view.php?id={n+1000}">Материал {n}</a>'
        f'<span class="automatic-completion-conditions">{"Выполнено" if n<done else "Сделать"}: изучить</span></div>'
        for n in range(2)) + '</div></div>'


def page(who, pid, n):
    name = LABELS[who]
    sel = (f'<span>Выбран</span><a class="dropdown-toggle" data-toggle="dropdown" id="id{int(pid)*719+n}" '
           f'aria-haspopup="true" aria-expanded="false" href="#">Семестр {n}</a>')
    options = []
    for sem in range(1, 6 if who == 'b' else 5):
        owner = 'a' if who == 'b' and sem == 5 else who
        href = escape(q_plan(pid, owner, sem) + '#', quote=True)
        active = ' active' if sem == n else ''
        options.append(f'<li class="{active.strip()}"><a class="dropdown-item{active}" href="{href}">Семестр {sem}</a></li>')
    when = escape(q_plan(pid, who, n) + '&intervalid=' + str(932+n) + '#', quote=True)
    dates = (f'<div class="header-btns"><div class="frame jce"><ul class="slidee"><li class="active">'
             f'<a href="{when}">01.09.2025 - 31.12.2025</a></li></ul></div></div>')
    header = self_marker(who) + '<div class="eduplan-header"><div class="dropdown">' + sel + '<ul class="dropdown-menu">' + ''.join(options) + '</ul></div>' + dates + '</div>'
    if n == 4:
        return header + '<p>ДОСТУП ЗАКРЫТ. НЕОБХОДИМО: ЗАВЕРШИТЬ ИЗУЧЕНИЕ ПРЕДЫДУЩИХ ДИСЦИПЛИН</p>'
    if pid == '702' and n < 3:
        return header + '<p>В этом семестре нет дисциплин.</p>'
    if n == 1 or (who == 'b' and n == 2):
        title, grade = f'{name} · Архив {n}', 'Зачтено'
    else:
        subject = 'Долг' if n == 2 else 'Практика'
        title = f'<a href="/course/view.php?id={course_id(pid,n)}&amp;pid={pid}">{name} · {subject} {pid}</a>'
        grade = 'Не зачтено' if n == 2 else 'В процессе изучения'
    return header + f'<article class="columnGrid"><h5>{title}</h5><span class="rate-span">{grade}</span><span class="control-div">Зачёт</span></article>'


class OfflineBridge:
    def __init__(self, resources):
        self.resources = resources
        self.who = 'a'
        self.native = None
        self.fetched, self.violations, self.opened, self.plans = [], [], [], []
        self.activate('a')

    def activate(self, who):
        self.who = who
        client = SDOClient()
        self.resources.callback(client.close)
        client.username = 'fixture-' + who
        self.resources.enter_context(patch.object(client, '_get', side_effect=lambda url: self.fetch(who,url)))
        self.native = app.Bridge.__new__(app.Bridge)
        self.native._installed_version = (ROOT / 'web' / 'version.txt').read_text(encoding='ascii').strip()
        self.native._lock = app.SessionLock()
        self.native._home_cache_lock = threading.Lock()
        self.native.client = client
        self.native.student_sections = StudentSections(client)

    def fetch(self, who, url):
        u = urlsplit(url)
        query = parse_qs(u.query)
        self.fetched.append((who, url))
        if u.netloc not in ('', 'sdo.i-spo.ru'):
            self.violations.append('foreign host')
        elif not u.fragment and u.path in ('/', '/message/index.php') and not query:
            return menu(who)
        elif not u.fragment and len(query.get('pid', [])) == 1 and query['pid'][0] in PROGRAMS[who]:
            p = query['pid'][0]
            if u.path == '/' and len(query) == 1:
                return page(who,p,3)
            if (u.path == '/' and set(query) == {'pid','viewuser','periodid'} and query['viewuser'] == [STUDENTS[who]]):
                for n, value in PERIODS[p].items():
                    if n <= 4 and query['periodid']==[str(value)]:
                        return page(who,p,n)
            if u.path == '/course/view.php' and set(query)=={'pid','id'}:
                for n in (2,3):
                    if query['id'] == [course_id(p,n)] and (n==3 or (p=='701' and who=='a')):
                        return activities(2 if p=='702' or who=='b' else 1 if n==2 else 0)
        self.violations.append('request not offered to current synthetic student')
        raise AssertionError('unexpected fixture read')

    def dispatch(self, op, args):
        if op == 'account':
            return {'ok': True, 'username':'fixture-'+self.who, 'data':{'profile':{'name':LABELS[self.who]},
                    'courses':[], 'events':[], 'notifications':[], 'deadlines':[]}}
        assert op in {'app_version', 'programs', 'curriculum', 'course_progress', 'topics', 'load_home_cache', 'save_home_cache'}
        result = getattr(self.native, op)(*args)
        if op == 'curriculum':
            self.plans.append((self.who,args[0],result))
        if op == 'topics':
            self.opened.append((self.who,args[0],result['ok']))
        return result


ADAPTER = """
(() => {
 const api=window.pywebview.api;
 for(const op of ['app_version','programs','curriculum','course_progress','topics','load_home_cache','save_home_cache'])
   api[op]=(...args)=>window.periodBridge(op,args);
 api.resume=api.login=()=>window.periodBridge('account',[]);
 api.logout=async()=>({});
 api.student_section=async tab=>({ok:true,data:tab==='profile'?{identity:{avatar:''}}:{events:[]}});
 api.course_filter=async()=>false;
 const base=api.course_progress;
 api.course_progress=async(...args)=>{if(window.holdNext){window.holdNext=false;
    await new Promise(resolve=>{window.releaseRead=resolve;});}
    return base(...args);
 };
})();
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shots', type=Path, help='optional synthetic 1896×1026 UI evidence directory')
    shots = parser.parse_args().shots
    if shots: shots.mkdir(parents=True, exist_ok=True)
    network, errors = [], []
    with ExitStack() as stack:
        # Even an accidental native HTTP call cannot leave this offline fixture.
        deny = stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('unexpected HTTP')))
        stack.enter_context(patch.object(app,'LOG_DIR',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        fixture = OfflineBridge(stack)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
                                     args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        stack.callback(browser.close)
        ctx = browser.new_context(viewport={'width':1896,'height':1026},reduced_motion='reduce')
        ctx.route(re.compile('^https?://'), lambda r: (network.append(r.request.url),r.abort())[-1])
        ctx.expose_function('periodBridge',fixture.dispatch)
        ctx.add_init_script(MOCK + ';' + ADAPTER)
        p = ctx.new_page()
        p.on('pageerror',lambda error: errors.append(str(error)))
        p.goto((ROOT/'web/index.html').as_uri())
        p.evaluate("dispatchEvent(new Event('pywebviewready'))")
        home, courses = (p.locator(f'.app-header [data-page="{tab}"]:visible').first for tab in ('home','courses'))
        def capture(name):
            if shots:
                p.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · проверка без подключения к СДО'")
                p.screenshot(path=str(shots / (name+'.png')), animations='disabled')
        bar, catalog = p.locator('#home-progress-total'), p.locator('#courses-list')
        sel, programs = p.locator('#course-semester'), p.locator('#course-program')
        wait(p,"overallSnapshot?.pct===62.5 && overallSnapshot.exact && !progressLoading")
        assert p.evaluate("overallSnapshot.observed===3 && overallSnapshot.programs===2")
        release = (ROOT / 'web' / 'version.txt').read_text(encoding='ascii').strip()
        assert p.locator('#app-version').inner_text() == 'v' + release.removesuffix('.0')
        capture('01-ОСЭК-Общий-прогресс')
        # A: active program means 25% and 100% => 62.5%, not the pooled 50%. Program selection is presentation only.
        p.locator('#nav-program').select_option('702')
        assert bar.get_attribute('aria-valuenow')=='62.5'
        courses.click()
        programs.select_option('701')
        assert catalog.get_by_role('button',name=re.compile('Альфа · Долг 701')).count()==1
        assert 'Архив' not in catalog.inner_text()
        sel.select_option('1')
        assert catalog.locator('article',has_text='Альфа · Архив 1').is_visible()
        assert catalog.get_by_role('button',name=re.compile('Архив')).count()==0
        archived = catalog.locator('article.plan-course-closed',has_text='Альфа · Архив 1')
        assert archived.evaluate("e=>getComputedStyle(e).borderTopStyle==='dashed' && getComputedStyle(e).cursor==='default'")
        assert archived.locator('.course-mark-completed').inner_text()=='✓'
        capture('02-ОСЭК-Семестр-1')
        sel.select_option('2')
        card=catalog.get_by_role('button',name=re.compile('Альфа · Долг 701'))
        assert 'Задолженность' in card.inner_text()
        capture('03-ОСЭК-Семестр-2')
        card.click()
        wait(p,"$('course-heading').textContent==='Альфа · Долг 701'")
        assert fixture.opened==[('a',f'{SITE}/course/view.php?id={course_id("701",2)}&pid=701',True)]
        p.locator('#course-back').click()
        sel.select_option('3')
        assert catalog.get_by_role('button',name=re.compile('Альфа · Практика 701')).is_visible()
        capture('04-ОСЭК-Семестр-3')
        sel.select_option('4')
        assert 'закрыт' in catalog.inner_text().lower() and catalog.locator('button.course-card').count()==0
        capture('05-ОСЭК-Семестр-4')
        programs.select_option('702'); sel.select_option('1')
        assert 'нет дисциплин' in catalog.inner_text().lower()
        assert all(r['complete'] for who,_,r in fixture.plans if who=='a')
        # A same-value refresh after a complete catalog tour keeps its prior snapshot throughout.
        p.evaluate("""() => {window.holdNext=true;for(const v of progressCache.values()) v.time=1; planTimes.clear();
           window.historyPct=[];new MutationObserver(()=>historyPct.push($('home-progress-total').getAttribute('aria-valuenow')))
           .observe($('home-progress-total'),{attributes:true,attributeFilter:['aria-valuenow']});}""")
        home.click();wait(p,"!!window.releaseRead")
        assert bar.get_attribute('aria-valuenow')=='62.5' and 'обновляем' in p.locator('#home-progress-explanation').inner_text()
        p.evaluate('releaseRead()');wait(p,"!progressLoading && overallSnapshot.exact")
        assert p.evaluate("historyPct.every(n=>n==='62.5')")
        # Logout/login through the real form. Account B shares a program/course ID, not progress/permissions.
        p.locator('.app-header .account-menu summary').click()
        p.locator('.account-menu [data-page=settings]').click(); p.locator('#logout').click()
        p.locator('#login-form').wait_for()
        assert bar.get_attribute('aria-valuenow') is None
        fixture.activate('b')
        p.locator('#username').fill('fixture-b');p.locator('#password').fill('offline-fixture')
        p.locator('#login-form button[type=submit]').click()
        wait(p,"homeCacheOwner==='fixture-b' && !progressLoading && overallSnapshot?.pct===100")
        assert p.evaluate("overallSnapshot.programs===1 && !overallSnapshot.exact && overallSnapshot.observed===1")
        assert 'По доступным данным' in p.locator('#home-progress-explanation').inner_text()
        courses.click()
        sel.select_option('5')
        assert 'Бета · Архив' not in catalog.inner_text() and not catalog.locator('button.course-card').count()
        assert 'закрыт' not in catalog.locator('.plan-course-note p').first.inner_text().lower()
        sel.select_option('2')
        assert catalog.locator('article',has_text='Бета · Архив 2').is_visible()
        assert 'Альфа' not in catalog.inner_text() and not catalog.locator('button.course-card').count()
        assert not network and not errors and not fixture.violations and deny.call_count==0, (network,errors,fixture.violations)
    print('PASS 1.71: real JS → Python Bridge → offline SDO HTML; two accounts/two plans; semester 1/2/3 historical/debt/active, explicit future lock and empty; profile-bound period links only, no date fetches; stable 62.5% and independent 100% preliminary; zero HTTP.')


if __name__ == '__main__':
    main()
