"""Offline regression: selected plan, equal program weights, deduplication and unknowns."""
from pathlib import Path
import os
import re
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
with sync_playwright() as pw:
    with pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
                            args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote']) as browser:
        p = browser.new_page(viewport={'width': 1580, 'height': 855}, reduced_motion='reduce')
        errors = []
        p.on('pageerror', lambda e: errors.append(str(e)))
        p.route(re.compile(r'^https?://'), lambda r: r.abort())
        p.goto((root/'web/index.html').as_uri())
        p.evaluate("""() => {
          const view = (n,pid)=>'https://sdo.i-spo.ru/course/view.php?id='+n+'&pid='+pid;
          const programs=Array.from({length:10},(_,i)=>({id:String(i+1),label:'План '+(i+1),active:i===0}));
          // Programs 1..5 have four 100% disciplines, programs 6..10 one 10% discipline.
          const plans=Object.fromEntries(programs.map(({id})=>[id,Array.from({length:id<=5?4:1},(_,i)=>({
            program:id,semester:'3',accessible:true,status:'active',url:view(Number(id)*10+i,id),title:'Дисциплина '+id+'-'+i
          }))]));
          // Same course in two different programs via separate pid: count in each program, read once.
          plans['2'][0]={program:'2',semester:'3',accessible:true,status:'active',url:view(10,'2'),title:'Совместная дисциплина'};
          plans['2'].push(plans['2'][0]);
          window.calls=[];window.plansRead=[];window.hold=null;
          window.pywebview={api:{
            load_home_cache:async()=>({}),student_section:async()=>({ok:false}),programs:async()=>({ok:true,data:programs}),
            curriculum:async id=>{plansRead.push(id);return {ok:true,complete:true,items:plans[id]};},
            course_progress:async u=>{calls.push(u);const id=Number(new URL(u).searchParams.get('id'));
              if(id===100 && !window.allowLast) await new Promise(resolve=>window.hold=resolve);
              return {ok:true,data:{completed:id<60?10:1,total:10}};
            }
          }};
          return signedIn({username:'fixture',data:{courses:[...plans['1'],{title:'Вне плана',url:view(991,1)}]}});
        }""")
        p.wait_for_function('!!window.hold')
        meter=p.locator('#home-progress-total')
        # The initial partial responses are not an overall snapshot; show a neutral bar until collection settles.
        assert meter.is_visible() and meter.get_attribute('aria-valuenow') is None
        assert 'Собираем данные' in p.locator('#home-progress-explanation').inner_text()
        p.evaluate('window.allowLast=true;window.hold()')
        p.wait_for_function("document.querySelector('#home-progress-total').getAttribute('aria-valuenow')==='55'")
        number=p.locator('#home-progress-total-value')
        assert p.locator('#home-progress-explanation').is_hidden()
        if number.count():
            assert number.inner_text()=='55%'
        assert p.locator('#home-progress .progress-course-name').count()==4
        assert p.locator('#home-progress a.progress-course-name').count()==4
        assert p.get_by_text('Вне плана', exact=True).count()==0
        assert p.evaluate("calls.length === 24 && new Set(calls.map(x=>new URL(x).searchParams.get('id'))).size===24 && calls.every(x=>new URL(x).searchParams.has('pid'))"),p.evaluate('calls')
        assert p.evaluate('plansRead.length===10 && new Set(plansRead).size===10'),p.evaluate('plansRead')
        p.locator('#nav-program').select_option('8')
        p.wait_for_function("document.querySelector('.progress-course-name').textContent==='Дисциплина 8-0'")
        assert meter.get_attribute('aria-valuenow')=='55'
        assert p.locator('#home-progress .progress-value').inner_text()=='10%'
        # Returning to a plan with cached results must not duplicate empty-network work.
        p.locator('#nav-program').select_option('1')
        p.evaluate("""() => {let u=urls=> 'https://sdo.i-spo.ru/course/view.php?id='+urls+'&pid=1';
                      saveProgress(u(10),{completed:2,total:10});
                      saveProgress(u(10),{completed:10,total:10});}""")
        assert p.locator('#home-progress .progress-course-name').all_text_contents()[-1]=='Дисциплина 1-0'
        assert not errors,errors
        print('PASS: mean = 55%, two program sizes, no partial/false 0, selected plan only, done last, 24 unique reads, 10 unique plans.')
