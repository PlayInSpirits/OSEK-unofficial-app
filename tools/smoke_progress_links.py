"""1.68 offline dashboard regression. Compare the two real navigation paths, not just tag names."""
from pathlib import Path
import argparse
import os
import re
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, wait

ROOT = Path(__file__).resolve().parents[1]
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--shots',type=Path)
    args=parser.parse_args()
    version=(ROOT/'web/version.txt').read_text().strip().removesuffix('.0')
    page_errors=[]; external=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
            args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        ctx=browser.new_context(viewport={'width':1580,'height':855},device_scale_factor=1.2,reduced_motion='reduce')
        ctx.route(re.compile('^https?://'),lambda r:(external.append(r.request.url),r.abort())[-1])
        ctx.add_init_script(MOCK.replace('VERSION',version))
        p=ctx.new_page()
        p.on('pageerror',lambda e:page_errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri())
        p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
        wait(p,"$('home-progress-total-value').textContent==='50%'")
        home=p.locator('#home-progress')
        plan=p.locator('#home-plan')
        title='История России'
        def shot(name):
            if args.shots:
                args.shots.mkdir(parents=True,exist_ok=True)
                p.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · не подключено к СДО'")
                p.screenshot(path=str(args.shots/f'{name}.png'),animations='disabled')
        # Both routes must have matching theme styling and open exactly the same program-bound course.
        for theme in ['graphite','pearl','night','plum']:
            p.evaluate('theme=>applyAppearance(theme)',theme)
            style=lambda link: link.evaluate("e=>[getComputedStyle(e).color,e.classList.contains('internal-link')]")
            assert style(home.get_by_role('link',name=title))==style(plan.get_by_role('link',name=title))
        p.evaluate("applyAppearance('graphite')")
        assert p.locator('#home-progress-explanation').is_hidden()
        shot('01-ОСЭК-Прогресс-и-план')
        for index,group in enumerate([home,plan],start=1):
            link=group.get_by_role('link',name=title)
            link.focus();p.keyboard.press('Enter')
            wait(p,"$('course-heading').textContent==='История России' && $('assignment-list').textContent.includes('Тест')")
            assert p.evaluate('opens.length')==index
            p.locator('#course-back').click()
            assert p.locator('#page-home').is_visible()
        assert p.evaluate("opens.every(u=>u==='https://sdo.i-spo.ru/course/view.php?id=31&pid=12')")
        # Change permissions on server fixture; even a stale formerly usable link cannot open that course.
        p.evaluate("""() => {rows[3].accessible=false; rows[3].url=''; coverage=false; planTimes.clear();
          const base=pywebview.api.curriculum; pywebview.api.curriculum=async pid=>({...await base(pid),
            diagnostics:{format:'osek-plan-1',selectedSemester:'3',visibleCards:6,selectionSignals:['label','sensitive'],
              controlKinds:['customHandler','nativeSelect','customHandler','sensitive',42],
              semesters:[{semester:'3',state:'partial',source:'page',reason:'unsupported_content',privateValue:'sensitive'}],
              account:'sensitive',url:'https://example.invalid/sensitive'}}); }""")
        home.get_by_role('link',name=title).click()
        wait(p,"$('message').textContent.includes('не подтверждает доступ')")
        assert p.locator('#page-home').is_visible() and p.evaluate('opens.length')==2
        assert home.get_by_role('link',name=title).count()==0 and plan.get_by_role('link',name=title).count()==0
        assert home.get_by_text(title,exact=True).is_visible()
        assert p.locator('#home-progress-explanation').inner_text()=='По доступным данным'
        assert p.locator('#home-progress-total-value').inner_text()=='50%'
        assert p.locator('#home-progress-total').get_attribute('aria-valuenow')=='50'
        # The partial screen shot represents a fresh, successful partial response, not a user hitting a stale link.
        p.evaluate("showMessage('')")
        shot('02-ОСЭК-Неполный-план')
        p.locator('.app-header [data-page=courses]:visible').first.click()
        copy=p.locator('#courses-list').get_by_role('button',name='Скопировать диагностику семестров')
        # Native clipboard is never accessed in the regression. Exercise both success and no-permission paths.
        p.evaluate("Object.defineProperty(navigator,'clipboard',{value:{writeText:async t=>window.testCopy=t},configurable:true})")
        copy.click();assert 'без' not in p.locator('.plan-diagnostic [role=status]').inner_text().lower()
        assert p.evaluate("JSON.parse(testCopy).semesters[0].reason==='unsupported_content' && !testCopy.includes('sensitive')")
        assert p.evaluate("JSON.parse(testCopy).controlKinds") == ['nativeSelect','customHandler']
        p.evaluate("() => {navigator.clipboard.writeText=async()=>{throw Error('offline test')};}")
        copy.click();assert p.locator('.plan-diagnostic textarea').input_value()==p.evaluate('testCopy')
        # Same public UI in another fresh session: no measurements vs a legitimately recorded zero.
        p.close(); p=ctx.new_page()
        p.on('pageerror',lambda e:page_errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri())
        p.evaluate("""() => {rows=rows.filter(row=>row.status==='active'); coverage=false;
           pywebview.api.course_progress=async u=>{reads.push(u);return {ok:true,data:{completed:0,total:0}}};
           window.dispatchEvent(new Event('pywebviewready'));}""")
        wait(p,"$('home-progress').textContent.includes('Нет отметок СДО') && reads.length===3")
        bar=p.locator('#home-progress-total')
        assert bar.is_visible() and bar.get_attribute('aria-valuenow') is None
        assert p.locator('#home-progress-total-value').inner_text()=='' and 'нет подтверждённых отметок' in p.locator('#home-progress-explanation').inner_text()
        p.evaluate("() => {const course=homePlanCache.get('12')[0]; saveProgress(course.url,{completed:0,total:5});}")
        assert bar.is_visible() and bar.get_attribute('aria-valuenow')=='0' and p.locator('#home-progress-total-value').inner_text()=='0%'
        assert p.locator('#home-progress-explanation').inner_text()=='По доступным данным'
        # Expired/failed activity reads and stale passing grades cannot turn a neutral track into 100% or 0%.
        p.evaluate("""() => {const rows=homePlanCache.get('12'), key=courseKey(rows[0].url);
          rows.push({title:'Старый зачёт',semester:'1',program:'12',status:'completed',stale:true});
          courseFailures.set(key,Date.now());paintOverallProgress();}""")
        assert bar.get_attribute('aria-valuenow') is None and bar.is_visible()
        p.evaluate("""() => {const key=courseKey(homePlanCache.get('12')[0].url); courseFailures.clear();
          progressCache.get(key).time=Date.now()-progressFreshMs-1;paintOverallProgress();}""")
        assert bar.get_attribute('aria-valuenow') is None
        p.evaluate("""() => {const key=courseKey(homePlanCache.get('12')[0].url);
          progressCache.get(key).time=Date.now(); planFailures.set('12',Date.now());paintOverallProgress();}""")
        assert bar.get_attribute('aria-valuenow') is None
        assert p.evaluate('mutations===0') and not page_errors and not external,(page_errors,external)
        browser.close()
        print('PASS 1.68: two actual links / same exact SDO course, themed parity (4), keyboard & return to home, expired and denied access, incomplete aggregate, redacted local diagnostics.')
if __name__=='__main__':main()
