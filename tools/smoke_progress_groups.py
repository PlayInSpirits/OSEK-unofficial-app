"""Offline 1.69: exercise dashboard, real progress polling, keyboard focus and group separators."""
import argparse
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, wait

ROOT = Path(__file__).resolve().parents[1]
GROUPS = "Array.from($('home-progress').children,x=>x.dataset.progressGroup)"
SETUP = """() => {
  const cases={21:2,31:5,32:10};
  window.demoCases=cases;
  rows=rows.filter(x => x.status==='completed' || ['21','31','32'].includes(x.course_id));
  // Reverse source order, so the resulting groups are not an accident of the fixture.
  rows.reverse();
  pywebview.api.course_progress=async url=>{
    reads.push(url);return {ok:true,data:{completed:cases[new URL(url).searchParams.get('id')],total:10}};
  };
  window.emitProgress=(id,n)=>{
    const row=rows.find(x=>x.course_id===id);
    cases[id]=n;progressCache.get(courseKey(row.url)).time=0;
    document.dispatchEvent(new Event('visibilitychange')); // the ordinary refresh handler
  };
  window.dispatchEvent(new Event('pywebviewready'));
}"""

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--shots',type=Path)
    args=parser.parse_args()
    version=(ROOT/'web/version.txt').read_text().strip().removesuffix('.0')
    errors=[];network=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
            args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        ctx=browser.new_context(viewport={'width':1896,'height':1026},device_scale_factor=1,reduced_motion='reduce')
        ctx.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        ctx.add_init_script(MOCK.replace('VERSION',version))
        page=ctx.new_page()
        page.on('pageerror',lambda e: errors.append(str(e)))
        page.goto((ROOT/'web/index.html').as_uri());page.evaluate(SETUP)
        wait(page,"!progressLoading && $('home-progress-total-value').textContent==='56,7%'")
        assert page.evaluate(GROUPS)==['debt','current','done']
        assert page.locator('#home-progress .progress-course-name').all_inner_texts()==[
            'Математика','История России','Основы финансовой грамотности']
        assert not page.locator('#home-progress').get_by_text('Русский язык',exact=True).count()
        page.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · не подключено к СДО'")
        for n,theme in enumerate(['graphite','pearl','night','plum'],1):
            page.evaluate("theme=>applyAppearance(theme)",theme)
            border=page.evaluate("""() => {
              const root=$('home-progress'), groups=[...root.querySelectorAll(':scope > [role=group]')];
              const line=getComputedStyle(document.querySelector('.home-plan-row')).borderBottomColor;
              const bounds=root.getBoundingClientRect();
              const ok=groups.every(g => g.getAttribute('aria-label') && g.firstElementChild &&
                getComputedStyle(g).borderTopWidth==='1px' && getComputedStyle(g).borderTopColor===line &&
                g.getBoundingClientRect().top>=bounds.top-1 &&
                g.getBoundingClientRect().bottom<=bounds.bottom+1);
              return {ok, count:groups.length, bottom:bounds.bottom, last:groups.at(-1).getBoundingClientRect().top};
            }""")
            assert border['count']==3 and border['ok'],(theme,border)
            if args.shots:
                args.shots.mkdir(parents=True,exist_ok=True)
                page.screenshot(path=str(args.shots/f'{n:02d}-ОСЭК-Прогресс-{theme}.png'),animations='disabled')
        # Completing an activity tracker moves an ordinary course; title, interactive node and focus survive.
        link=page.locator('#home-progress').get_by_role('link',name='История России')
        link.focus();page.evaluate("window.originalFocus=document.activeElement;emitProgress('31',10)")
        wait(page,"!progressLoading && originalFocus.closest('[role=group]').dataset.progressGroup==='done'")
        assert page.evaluate('document.activeElement===originalFocus')
        assert page.evaluate(GROUPS)==['debt','done']
        assert page.locator('[data-progress-group=done] .progress-course-name').all_inner_texts()==['Основы финансовой грамотности','История России']
        # A debt remains a debt even if every tracked activity is completed. No duplicate/empty groups.
        page.evaluate("emitProgress('21',10)")
        wait(page,"!progressLoading && document.querySelector('[data-progress-group=debt] .progress-value').textContent==='100%'")
        assert page.evaluate(GROUPS)==['debt','done']
        # Fallback for WebKit versions without Element.moveBefore; source order and focus are restored.
        page.evaluate("() => {Element.prototype.moveBefore=undefined; emitProgress('31',3);}")
        wait(page,"!progressLoading && originalFocus.closest('[role=group]').dataset.progressGroup==='current'")
        assert page.evaluate('document.activeElement===originalFocus')
        assert page.evaluate(GROUPS)==['debt','current','done']
        # Full re-render when plan changes must restore focus as well, but never invent closed items.
        page.evaluate("renderProgress(homePlanCache.get('12'))")
        assert page.evaluate("document.activeElement.textContent==='История России'")
        for w,h in [(320,568),(768,780),(1200,580)]:
            page.set_viewport_size(dict(width=w,height=h));page.wait_for_timeout(200)
            assert page.evaluate("""() => {const e=$('home-progress');return document.documentElement.scrollWidth<=innerWidth+1 &&
              e.scrollWidth<=e.clientWidth+1 && [...e.querySelectorAll('[role=group]')].every(g=>g.scrollWidth<=g.clientWidth+1);}"""),(w,h)
        # A genuine keyboard action still reaches the authorised course with the original pid.
        page.keyboard.press('Enter')
        wait(page,"opens.length===1 && opens[0].includes('id=31&pid=12') && $('course-heading').textContent==='История России'")
        page.locator('#course-back').click()
        assert page.locator('#page-home').is_visible()
        assert not errors and not network and page.evaluate('mutations===0'),(errors,network)
        browser.close()
        print('PASS 1.69: 4 palettes, dividers only for nonempty groups, debt+100%, dynamic DOM order, focus native/fallback and refresh, keyboard navigation; 3 narrow sizes; no network or submissions.')

if __name__=='__main__':
    main()
