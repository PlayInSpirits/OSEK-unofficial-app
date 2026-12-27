"""Offline smoke through the launcher shell. Only a synthetic student and bridge; no SDO login."""
import argparse
import os
import re
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MOCK = """(() => {
 const uri=id=>'https://sdo.i-spo.ru/course/view.php?id='+id+'&pid=12';
 const row=(title,semester,status,id,grade)=>({title,semester,program:'12',status,accessible:!!id,
   course_id:id?String(id):'',url:id?uri(id):'',grade,control:'Зачёт',hours:'36'});
 window.rows=[row('Русский язык','1','completed',0,'Зачтено'),row('Литература','2','completed',0,'Хорошо'),
   row('Математика','2','debt',21,'Не зачтено'),row('История России','3','active',31,'В процессе изучения'),
   row('Основы финансовой грамотности','3','active',32,'В процессе изучения'),
   row('Теория государства и права','3','active',33,'В процессе изучения')];
 window.semesters=[1,2,3].map(n=>({semester:String(n),status:'loaded',message:''}));
 semesters.push({semester:'4',status:'locked',message:'Доступ закрыт. Завершите изучение предыдущих дисциплин.'});
 window.coverage=true;window.reads=[];window.opens=[];window.mutations=0;window.reply=true;
 const cached={plans:[['12',[{title:'Старый кэш',url:uri(999)}]]]};
 const result={ok:true,username:'local-fixture',data:{courses:[{title:'Лишний курс',url:uri(991)},
   {title:'Русский язык',url:uri(992)},{title:'История России',url:uri(993)}],profile:{name:'Демо'},deadlines:[],events:[],notifications:[]}};
 window.pywebview={api:{
   settings:async()=>({theme:'graphite'}), bootstrap:async()=>({saved:true,username:'local-fixture'}),resume:async()=>result,
   login:async()=>result,log_event:async()=>{},get_log_path:async()=>'',app_version:async()=>'VERSION',
   check_for_update:async()=>({}),load_home_cache:async()=>cached,save_home_cache:async()=>({}),
   dashboard_panel:async p=>({ok:true,data:{[p==='calendar'?'events':p]:[]}}),
   programs:async()=>({ok:true,data:[{id:'12',label:'Юриспруденция · демонстрационный учебный план',active:true}]}),
   curriculum:async()=>reply?({ok:true,complete:coverage,selectedSemester:'3',items:structuredClone(rows),semesters:structuredClone(semesters)}):({ok:false,error:'План недоступен'}),
   course_progress:async u=>{reads.push(u);const id=new URL(u).searchParams.get('id');return {ok:true,data:{completed:({21:2,31:5,32:0,33:3})[id],total:10}}},
   topics:async u=>{if(!rows.some(r=>r.url===u && r.accessible))return {ok:false,denied:true,error:'Учебный план не подтверждает доступ к этому курсу.'};opens.push(u);return {ok:true,data:{overview:[],items:[{kind:'quiz',title:'Тест по дисциплине',url:'https://sdo.i-spo.ru/mod/quiz/view.php?id=99'}]}}},course_filter:async()=>false,
   student_section:async()=>({ok:true,data:{events:[]}}),activity_submit:async()=>{++mutations;throw Error('POST unexpected')},
 }};
})()"""

def wait(p, expr):
    start=time.monotonic()
    while time.monotonic()-start<7:
        if p.evaluate(expr):
            return
        p.wait_for_timeout(30)
    raise AssertionError((expr,p.locator('.page:not(.hidden)').inner_text()[:1000],p.evaluate('({reads,opens})')))

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--shots',type=Path)
    args=parser.parse_args()
    version=(ROOT/'web/version.txt').read_text().strip().removesuffix('.0')
    errors=[];network=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
            args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        ctx=browser.new_context(viewport={'width':1580,'height':855},device_scale_factor=1.2,reduced_motion='reduce')
        ctx.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        ctx.add_init_script(MOCK.replace('VERSION',version))
        p=ctx.new_page()
        p.on('pageerror',lambda e: errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri());p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
        def shot(name):
            if args.shots:
                p.locator('#client-caption').evaluate("e=>e.textContent='Демонстрационные данные · не подключено к СДО'")
                args.shots.mkdir(parents=True,exist_ok=True)
                p.screenshot(path=str(args.shots/f'{name}.png'),animations='disabled')
        wait(p,"$('home-progress-total-value').textContent==='25%'")
        assert p.locator('#home-progress .progress-course-name').all_inner_texts()==[
            'Математика','История России','Основы финансовой грамотности','Теория государства и права']
        assert p.locator('#home-plan a',has_text='Русский язык').count()==0
        assert p.evaluate("reads.length===4 && reads.every(x=>['21','31','32','33'].includes(new URL(x).searchParams.get('id')))")

        p.locator('.app-header [data-page=courses]:visible').first.click()
        wait(p,"$('courses-list').querySelectorAll('button.course-card').length===4")
        assert p.locator('#courses-list h2').all_inner_texts()==['Семестр 2','Семестр 3']
        assert not any(t in p.locator('#courses-list').inner_text() for t in ['Литература','Русский язык','Лишний курс','Старый кэш'])
        p.locator('#course-semester').select_option('3')
        assert p.locator('#courses-list button').count()==3

        p.locator('#course-semester').select_option('1')
        assert p.locator('#courses-list article',has_text='Русский язык').count()==1
        assert p.locator('#courses-list button, #courses-list a').count()==0

        p.locator('#course-semester').select_option('4')
        assert 'Доступ закрыт' in p.locator('#courses-list').inner_text()
        assert p.locator('#courses-list button, #courses-list a').count()==0

        p.locator('#course-semester').select_option('2')
        assert p.locator('#courses-list article',has_text='Литература').count()==1
        p.locator('#courses-list').get_by_role('button',name=re.compile('Математика')).click()
        wait(p,"opens.length===1 && opens[0].includes('id=21&pid=12')")
        p.locator('#course-back').click()
        p.locator('.app-header .nav-group > summary').first.click()
        p.locator('.app-header [data-page=curriculum]:visible').first.click()
        wait(p,"$('curriculum-semester').options.length===5")
        p.locator('#curriculum-semester').select_option('4')
        wait(p,"$('curriculum-list').textContent.includes('Завершите изучение')")
        p.locator('#curriculum-semester').select_option('')
        assert p.locator('#curriculum-list').get_by_role('link',name='Русский язык').count()==0
        assert p.locator('#curriculum-list').get_by_role('link',name='Литература').count()==0
        assert p.locator('#curriculum-list').get_by_role('link',name='Математика').count()==1
        p.evaluate("$('course-semester').value='';paintCourseCatalog()")
        # Ambiguous/missing grades and unlinked debts never become zero or acquire a link from an enrolment.
        p.evaluate("""() => {rows[2].accessible=false; rows[2].url='';
        rows[3].status='unknown'; coverage=false; planTimes.clear();}""")
        p.locator('.app-header [data-page=courses]:visible').first.click()
        wait(p,"$('courses-list').querySelectorAll('button.course-card').length===2")
        assert p.locator('#courses-list article',has_text='Математика').count()==1
        assert 'История России' not in p.locator('#courses-list').inner_text()
        assert 'Не все семестры' not in p.locator('#courses-list').inner_text()
        p.locator('.app-header [data-page=home]:visible').first.click()
        assert p.locator('#home-progress-total-value').inner_text()=='15%'
        assert p.locator('#home-progress-explanation').inner_text()=='По доступным данным'
        assert p.locator('#home-progress',has_text='Математика').is_visible()
        assert p.locator('#home-progress a').count()==2
        assert p.locator('#home-progress').get_by_role('link',name='Математика').count()==0
        # A visible card older than freshness interval must revalidate before opening it.
        p.locator('.app-header [data-page=courses]:visible').first.click()
        wait(p,"$('courses-list').querySelectorAll('button.course-card').length===2")
        p.wait_for_timeout(150)
        p.evaluate("() => {rows[4].status='completed';rows[4].grade='Хорошо';rows[4].accessible=false;rows[4].url='';planTimes.clear();}")
        p.locator('#courses-list').get_by_role('button',name=re.compile('Основы финансовой')).click()
        wait(p,"$('assignment-list').textContent.includes('не подтверждает доступ')")
        assert p.locator('#page-course').is_visible()
        p.locator('#course-back').click()
        assert p.evaluate('opens.length===1 && mutations===0')
        # On an explicitly accessible completed course the topics are visible but no attempt can be started.
        p.evaluate("rows[1].accessible=true; rows[1].readOnly=true; rows[1].url='https://sdo.i-spo.ru/course/view.php?id=51&pid=12';planTimes.clear()")
        p.locator('.app-header [data-page=courses]:visible').first.click()
        wait(p,"homePlanCache.get('12')?.[1]?.readOnly")
        p.locator('#course-semester').select_option('2')
        p.locator('#courses-list').get_by_role('button',name=re.compile('Литература')).click()
        wait(p,"$('assignment-list').textContent.includes('без повторной сдачи')")
        assert 'Тест по дисциплине' in p.locator('#assignment-list').inner_text()
        assert p.locator('#assignment-list a,#assignment-list button').count()==0
        assert p.evaluate("opens.length===2 && mutations===0")
        p.evaluate("reply=false;planTimes.clear()")
        p.locator('.app-header [data-page=home]:visible').first.click()
        p.locator('.app-header [data-page=courses]:visible').first.click()
        wait(p,"planFailures.has('12') && !$('courses-list').querySelector('button.course-card:not([data-saved-target])')")
        assert 'Лишний курс' not in p.locator('#courses-list').inner_text()
        if args.shots:
            # Separate clean shell: a previous negative access test must not leak its message into screenshots.
            p.close(); p=ctx.new_page()
            p.on('pageerror',lambda e: errors.append(str(e)))
            p.goto((ROOT/'web/index.html').as_uri())
            p.evaluate("""() => {
              const finished=['Русский язык','Литература','Иностранный язык','Информатика','История','Физическая культура','Основы безопасности и защиты Родины','Математика','Обществознание'];
              const current=['Экология','История России','Иностранный язык в профессиональной деятельности','Физическая культура','Основы бережливого производства','Основы финансовой грамотности','Теория государства и права','Информационные технологии в юридической деятельности','История государства и права','Трудовое право'];
              const row=(title,semester,status,course_id,grade)=>({title,semester,program:'12',status,
                accessible:!!course_id,course_id:course_id?String(course_id):'',
                url:course_id?'https://sdo.i-spo.ru/course/view.php?id='+course_id+'&pid=12':'',grade});
              rows=[...finished.map(t=>row(t,'1','completed',0,'Зачтено')),
                 row('Учебный пример задолженности','2','debt',21,'Не зачтено'),
                 ...current.map((t,i)=>row(t,'3','active',50+i,'В процессе изучения'))];
              pywebview.api.course_progress=async url=>{
                 const id=Number(new URL(url).searchParams.get('id'));
                 return {ok:true,data:{completed:id===21?2:Math.min(10,Math.max(0,id-50)),total:10}};
              };
              reply=true; coverage=true;
            }""")
            p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
            wait(p,"homePlanCache.get('12')?.length===20 && $('home-progress-total').hasAttribute('aria-valuenow')")
            assert p.locator('#message').is_hidden()
            p.locator('#app-version').evaluate('(e,v)=>e.textContent=v', 'v'+version)
            shot('05-ОСЭК-Главная-демо')
            p.locator('.app-header [data-page=courses]:visible').first.click()
            assert p.locator('#course-semester').input_value()==''
            shot('04-ОСЭК-Актуальные-и-долги-демо')
            p.locator('#app-version').evaluate('(e,v)=>e.textContent=v', 'v'+version)
            for sem,number,expected in [('3','01-ОСЭК-Текущий-семестр-демо',10),('1','02-ОСЭК-Прошлый-семестр-демо',9),('4','03-ОСЭК-Закрытый-семестр-демо',0)]:
                p.locator('#course-semester').select_option(sem)
                assert p.locator('#courses-list .course-card').count()==expected
                assert p.locator('#courses-list button').count()==(10 if sem=='3' else 0)
                assert p.locator('#message').is_hidden()
                shot(number)
            for w,h in [(320,568),(768,780),(1200,580)]:
                p.set_viewport_size(dict(width=w,height=h));p.locator('#course-semester').select_option('3')
                assert p.locator('#course-semester').is_visible()
                p.wait_for_timeout(350)
                dims=p.evaluate("({w:innerWidth, page:document.documentElement.scrollWidth,list:$('courses-list').scrollWidth,client:$('courses-list').clientWidth})")
                # Fractional CSS pixels may round to one extra pixel on Linux.
                assert dims['page']<=dims['w']+1 and dims['list']<=dims['client']+1,dims
        assert not errors and not network,(errors,network)
        print('PASS: real navigation; active/debt only on Home; completed history retained in Courses; lock, stale access, missing/mixed results; 0 network/POST.')
        browser.close()

if __name__=='__main__':
    main()
