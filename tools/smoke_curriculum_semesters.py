"""Public teacher-directory screen: program-specific, offline semester filters, 4 themes, responsive sizing."""
import argparse
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright
from smoke_semester_ui import MOCK, ROOT, wait

DIRECTORY="""
(() => {
  const api=pywebview.api;window.loads=0;window.teachers=[];window.catalogOpens=[];
  const data={'12':{name:'40.02.04 Юриспруденция',n:4,selected:3},'23':{name:'09.02.07 Информационные системы и программирование',n:8,selected:5}};
  api.programs=async()=>({ok:true,data:Object.entries(data).map(([id,d])=>({id,label:d.name,active:id==='12'}))});
  const names=['Основы права','Гражданское право','Трудовое право','История России','Физическая культура','Экология','Основы финансовой грамотности'];
  window.row=(program,sem,idx,title,status,teacher,teacherId)=>{
    const accessible=status!=='completed',cid=Number(program)*100+idx,url=accessible?'https://sdo.i-spo.ru/course/view.php?id='+cid+'&pid='+program:'';
    return {program,semester:String(sem),title,status,accessible,url,course_id:accessible?String(cid):'',
      teacher,teacher_url:teacherId?'https://sdo.i-spo.ru/user/profile.php?id='+teacherId:'',
      grade:status==='completed'?'Зачтено':status==='debt'?'Не зачтено':'В процессе изучения',hours:String(36+idx*2),control:idx%2?'Экзамен':'Зачёт'};
  };
  window.plans={};
  for(const [id,d] of Object.entries(data)){
    const items=[row(id,1,1,'Введение в специальность','completed','Анна Сергеевна Дёмина',501),
      row(id,1,2,'Ознакомительная практика','completed','Иван Михайлович Ветров',null),
      row(id,2,3,'Теория государства и права','debt','Ирина Андреевна Соколова',502),
      ...names.map((name,i)=>row(id,d.selected,11+i,name,'active',['Ольга Сергеевна Никитина','Александр Игоревич Степанов','Наталья Олеговна Миронова'][i%3],510+i))];
    plans[id]={ok:true,complete:true,selectedSemester:String(d.selected),items,semesters:Array.from({length:d.n},(_,i)=>({
      semester:String(i+1),status:i+1>d.selected?'locked':items.some(r=>r.semester===String(i+1))?'loaded':'empty',
      message:i+1>d.selected?'Доступ закрыт. Завершите предыдущие дисциплины.':''}))};
  }
  api.curriculum=async id=>{++loads;return structuredClone(plans[id]);};
  api.course_progress=async()=>({ok:true,data:{completed:2,total:5}});
  api.topics=async u=>{catalogOpens.push(u);return {ok:true,data:{items:[],overview:[]}};};
  api.student_section=async(k,p,u)=>{if(k==='teacher')teachers.push(u);return {ok:true,data:k==='profile'?{identity:{}}:k==='teacher'?{title:'Профиль преподавателя',blocks:[],forms:[]}:{events:[]}}};
})();
"""


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--shots',type=Path);args=parser.parse_args()
    if args.shots: args.shots.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        ctx=browser.new_context(viewport={'width':1896,'height':1026},device_scale_factor=1,reduced_motion='reduce')
        errors=[];network=[]
        ctx.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        ctx.add_init_script(MOCK.replace('VERSION','v'+(ROOT/'web/version.txt').read_text().strip().removesuffix('.0'))+';'+DIRECTORY)
        p=ctx.new_page();p.set_default_timeout(5000);p.on('pageerror',lambda e: errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri());p.evaluate("dispatchEvent(new Event('pywebviewready'))")
        wait(p,"overallSnapshot?.pct===40 && !progressLoading")
        p.locator('.app-header .nav-group > summary').first.click();p.locator('.app-header [data-page=curriculum]:visible').first.click()
        sel=p.locator('#curriculum-semester');prog=p.locator('#curriculum-program');cards=p.locator('#curriculum-list')
        wait(p,"$('curriculum-semester').options.length===5")
        assert sel.input_value()=='' and cards.locator('article').count()==8
        assert 'Введение в специальность' not in cards.inner_text() and 'Теория государства и права' in cards.inner_text()
        assert 'Семестр 3 · Действующий' in sel.locator('option').all_text_contents()
        assert p.locator('#app-version').inner_text()=='v'+(ROOT/'web/version.txt').read_text().strip().removesuffix('.0')
        calls=p.evaluate('loads')
        sel.select_option('4');assert cards.locator('article').count()==0 and 'Доступ закрыт' in cards.inner_text()
        sel.select_option('1');assert cards.locator('article').count()==2
        assert cards.get_by_role('link',name='Введение в специальность').count()==0
        assert cards.get_by_role('link',name='Иван Михайлович Ветров').count()==0
        cards.get_by_role('link',name='Анна Сергеевна Дёмина').click()
        wait(p,"teachers.length===1 && !$('page-reader').classList.contains('hidden')")
        assert p.evaluate("teachers[0]==='https://sdo.i-spo.ru/user/profile.php?id=501'")
        p.locator('#reader-back').click(); wait(p,"!$('page-curriculum').classList.contains('hidden')")
        assert sel.input_value()=='1' and cards.locator('article').count()==2
        sel.select_option('3');cards.get_by_role('link',name='Трудовое право').click();wait(p,"catalogOpens.length===1")
        p.locator('#course-back').click();wait(p,"!$('page-curriculum').classList.contains('hidden')")
        assert sel.input_value()=='3'
        if args.shots:
            p.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · без подключения к СДО'")
            p.screenshot(path=str(args.shots/'01-Предметы-и-преподаватели.png'),animations='disabled')
            sel.click();p.wait_for_timeout(175);p.screenshot(path=str(args.shots/'02-Список-семестров.png'),animations='disabled');p.keyboard.press('Escape')
        prog.select_option('23');wait(p,"$('curriculum-semester').options.length===9")
        assert sel.input_value()=='' and 'Семестр 5 · Действующий' in sel.locator('option').all_text_contents()
        sel.select_option('3');assert 'нет дисциплин' in cards.inner_text()
        sel.select_option('8');assert 'Доступ закрыт' in cards.inner_text()
        prog.select_option('12');wait(p,"$('curriculum-semester').options.length===5")
        assert sel.input_value()=='' and 'Семестр 8' not in sel.locator('option').all_text_contents()
        assert p.evaluate('loads')==calls
        for width in (320,390,768,1280,1896):
            p.set_viewport_size({'width':width,'height':768})
            for theme in ('graphite','pearl','night','plum'):
                p.evaluate('t=>applyAppearance(t)',theme)
                assert p.evaluate("""() => {let [a,b]=['curriculum-program','curriculum-semester'].map(x=>$(x).getBoundingClientRect());
                  const h=$('page-curriculum').querySelector('h1').getBoundingClientRect();
                  const apart=(a,b)=>a.right<=b.left+1||b.right<=a.left+1||a.bottom<=b.top+1||b.bottom<=a.top+1;
                  return [h,a,b].every(x=>x.left>=0 && x.right<=innerWidth+1 && x.width>0) && apart(a,b) && apart(h,a) && apart(h,b);}"""),(width,theme)
        assert not errors and not network,(errors,network)
        browser.close()
    print('PASS 1.74 teacher directory: 4/8 dynamic terms, 3/5 differing active labels, program switch/reset, current + debt, closed/empty history and independent teacher/course links, no filter fetches, 4 themes × 5 widths.')


if __name__=='__main__':main()
