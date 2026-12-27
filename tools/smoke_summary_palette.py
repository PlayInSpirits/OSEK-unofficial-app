"""Offline regression: Courses → Ecology → quiz review and section summaries in each theme."""
import argparse
import os
import re
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from smoke_semester_ui import MOCK as SHELL

ROOT = Path(__file__).resolve().parents[1]
THEMES = ('pearl', 'graphite', 'night', 'plum')
QUIZ = 'Тестовые вопросы к разделу 1'
SAVED = 'Выжимка раздела сохранена'
CREATE = 'Создать выжимку раздела'

FIXTURE = r"""(() => {
  const api=window.pywebview.api, base='https://sdo.i-spo.ru';
  const node=(tag,...children)=>({tag,attrs:{},children}), section=title=>({kind:'раздел',title}),
    topic=(id,title)=>({title,kind:'page',url:base+'/mod/page/view.php?id='+id});
  const quiz={title:'Тестовые вопросы к разделу 1',kind:'quiz',url:base+'/mod/quiz/view.php?id=31'};
  const topics=[section('О дисциплине'),section('Раздел 1. Общая экология'),
    topic(11,'Тема 1.1 Введение в экологию. Организм и среда.'),topic(12,'Тема 1.2 Надорганизменные системы.'),
    topic(13,'Тема 1.3 Биосфера.'),quiz,section('Раздел 2. Охрана окружающей среды'),
    topic(21,'Тема 2.1 Воздействие человека на природу.'),topic(22,'Тема 2.2 Природные ресурсы и их охрана.')];
  rows=[{...rows[3],title:'Экология'}];
  api.settings=async()=>({theme:'__THEME__',sounds:false});
  api.topics=async()=>({ok:true,data:{overview:[],items:topics}});
  const tab=(data,heading=false)=>node('table',node('tbody',...data.map((r,i)=>
    node('tr',...r.map((v,j)=>node((heading?i===0:j===0)?'th':'td',v))))));
  const overview=tab([['Тест начат','пятница, 11 декабря 2026, 18:57'],['Состояние','Завершены'],
    ['Завершен','пятница, 11 декабря 2026, 19:13'],['Прошло времени','15 мин. 57 сек.'],
    ['Баллы','20,00 / 20,00'],['Оценка','100,00 из 100,00'],['Отзыв','Поздравляем! Тест сдан. Успехов в изучении следующей темы.']]);
  api.student_section=async(s,program,url)=>{
    if(s!=='material') return {ok:true,data:{events:[]}};
    if(url.includes('/mod/page/')) return {ok:true,data:{blocks:[node('p','Текст учебного материала для локального теста.')] }};
    return {ok:true,data:{title:quiz.title,url,blocks:[overview,
      node('h2','История попыток'),tab([['Попытка','Состояние','Баллы / 20,00','Оценка / 100,00'],
      ['1','Завершены','20,00','100,00']],true)]}};
  };
  api.study_ai_settings=async()=>({active:'demo',profiles:[{mode:'gemini',id:'demo'}]});
  window.cacheChecks=0;window.generations=0;
  api.study_pdf_topics=async(items,mode)=>{
    if(mode==='cached') {++cacheChecks; await new Promise(resolve=>setTimeout(resolve,30));
      return {ok:true,data:items.map((t,i)=>({index:i,markdown:t.title.startsWith('Тема 1.')?'Демо':''}))};}
    if(mode!=='generate') throw Error('Unexpected mode: '+mode);
    ++generations; await new Promise(resolve=>{window.finishDemo=resolve;});
    return {ok:true,data:items.map((t,i)=>({index:i,markdown:'Демо'}))};
  };
})()"""

STYLE = """e => {const s=getComputedStyle(e); return {color:s.color,bg:s.backgroundColor,
  opacity:Number(s.opacity),outline:s.outlineColor,style:s.outlineStyle,width:s.outlineWidth,
  outside:getComputedStyle(e.closest('.reference-section')).backgroundColor};}"""


def luminance(rgb):
    values = [int(x) / 255 for x in re.fullmatch(r'rgb\((\d+), (\d+), (\d+)\)', rgb).groups()]
    return sum(k * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4)
               for k, v in zip((.2126, .7152, .0722), values))


def ratio(a, b):
    lo, hi = sorted((luminance(a), luminance(b)))
    return (hi + .05) / (lo + .05)


def readable(control, *, keyboard=False):
    style = control.evaluate(STYLE)
    assert style['opacity'] == 1, style
    contrast = ratio(style['color'], style['bg'])
    assert contrast >= 4.5, (contrast, style)
    if keyboard:
        assert style['style'] == 'solid' and style['width'] == '2px', style
        assert ratio(style['outline'], style['outside']) >= 3, style
    return contrast


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shots', type=Path)
    opt = parser.parse_args()
    version = (ROOT / 'web/version.txt').read_text().strip().removesuffix('.0')
    results = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
             args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        for theme in THEMES:
            ctx = browser.new_context(viewport={'width':1580,'height':855},device_scale_factor=1.2,
                                      reduced_motion='reduce')
            errors,network=[],[]
            def block(route):
                network.append(route.request.url)
                route.abort()
            ctx.route(re.compile('^https?://'),block)
            ctx.add_init_script(SHELL.replace('VERSION',version)+';'+FIXTURE.replace('__THEME__',theme))
            page = ctx.new_page()
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto((ROOT/'web/index.html').as_uri())
            page.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
            page.locator('.app-header [data-page=courses]:visible').first.click()
            page.locator('#courses-list').get_by_role('button',name=re.compile('Экология')).click()
            page.get_by_role('link',name=QUIZ,exact=True).click()
            saved=page.get_by_role('button',name=SAVED,exact=True)
            create=page.get_by_role('button',name=CREATE,exact=True)
            expect(saved).to_be_disabled()
            expect(create).to_be_enabled()
            expect(page.locator('#reader-title')).to_have_text(QUIZ)
            expect(page.locator('#course-reference-name')).to_have_text('Экология')
            page.mouse.move(2,2)
            result={'saved':readable(saved),'create':readable(create)}
            if opt.shots:
                opt.shots.mkdir(parents=True,exist_ok=True)
                page.locator('#client-caption').evaluate(
                  "e=>e.textContent='Демонстрационные данные · не подключено к СДО'")
                page.screenshot(path=str(opt.shots/f'summary-{theme}.png'),animations='disabled')
            create.hover()
            result['hover']=readable(create)
            page.mouse.move(2,2)
            prev=page.locator('#course-reference-content .reference-topic-link').nth(2)
            prev.focus(); page.keyboard.press('Tab')
            expect(create).to_be_focused()
            result['focus']=readable(create,keyboard=True)
            page.keyboard.press('Enter')
            expect(create).to_be_disabled()
            until = time.monotonic() + 5
            while not page.evaluate("typeof window.finishDemo === 'function'"):
                if time.monotonic() > until:
                    raise AssertionError((page.locator('.study-ai-status').all_text_contents(), errors))
                page.wait_for_timeout(30)
            result['pending']=readable(create)
            expect(saved).to_be_disabled()
            page.evaluate("window.finishDemo()")
            expect(saved).to_have_count(2)
            for btn in saved.all():
                expect(btn).to_be_disabled()
                assert readable(btn) == result['saved']
            assert page.evaluate('generations===1 && cacheChecks>=3')
            assert not errors and not network,(errors,network)
            print(f'{theme}: '+', '.join(f'{k}={v:.2f}:1' for k,v in result.items()))
            results[theme]=result
            ctx.close()
        browser.close()
    print('PASS: 4 themes, real navigation; create, hover, keyboard focus, pending, saved; zero external requests.')


if __name__ == '__main__':
    main()
