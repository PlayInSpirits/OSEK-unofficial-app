from pathlib import Path
from playwright.sync_api import sync_playwright
import os
base=Path(__file__).resolve().parents[1]
with sync_playwright() as pw:
 b=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None)
 p=b.new_page(viewport={'width':1024,'height':750})
 failed=[]
 p.on('pageerror',lambda e:failed.append(str(e)))
 p.route('http*/**',lambda route:route.abort())
 p.goto((base/'web/index.html').as_uri())
 p.evaluate("""() => {
   const url=id=>'https://sdo.i-spo.ru/course/view.php?id='+id;
   window.fixture={url,plan:[{title:'Первый',url:url(1)},{title:'Второй',url:url(2)},{title:'Третий',url:url(3)},{title:'Завершён',url:url(4)},{title:'Открыть анкету',student_card:{program:'1'}}]};
   window.fixture.plan.pop();
   fixture.plan.forEach(row=>Object.assign(row,{program:'1',semester:'3',status:'active',accessible:true}));
   window.progressCalls=[];
   window.pywebview={api:{
      load_home_cache:async()=>({}), save_home_cache:async()=>({}),
      programs:async()=>({ok:true,data:[{id:'1',label:'План 1',active:true}]}),
      curriculum:async()=>({ok:true,complete:true,items:fixture.plan}),
      course_progress:async u=>{progressCalls.push(u);const id=Number(new URL(u).searchParams.get('id'));return {ok:true,data:{completed:({1:0,2:4,3:1,4:5})[id],total:5}};},
      student_section:async()=>({ok:false}), calendar_day:async()=>({ok:false}),
      log_event:async()=>({})
   }};
   return signedIn({username:'fixture',data:{courses:[{title:'Лишний',url:url(99)}, ...fixture.plan]}});
 }""")
 p.wait_for_function("document.querySelectorAll('#home-progress .progress-row').length===4 && document.querySelectorAll('#home-progress .progress-value')[3]?.textContent==='100%'")
 assert p.locator('#course-list, #courses-list').inner_text().count('Лишний')==0
 assert p.locator('#home-progress').get_by_text('Лишний').count()==0
 assert p.locator('#home-progress a, #home-progress button').count()==0
 assert p.evaluate("!progressCalls.some(u=>u===fixture.url(99))")
 assert p.locator('#home-progress .progress-value').all_text_contents()==['0%','80%','20%','100%']
 meter=p.locator('#home-progress-total')
 assert meter.get_attribute('aria-valuenow')=='50'
 assert meter.inner_text()==''
 def paint():
  return meter.locator('span').evaluate("e => [getComputedStyle(e).backgroundImage,getComputedStyle(e).animationName, getComputedStyle(e).animationDuration]")
 assert p.locator('#home-progress-total-value').inner_text()=='50%'
 styles={}
 for theme in ['graphite','pearl','night','plum']:
  p.evaluate("theme=>applyAppearance(theme)",theme)
  style=paint()
  assert style[0].count('radial-gradient(')>=3 and 'linear-gradient(' in style[0],style
  assert style[1]!='none' and style[2]=='14.5s',style
  assert meter.get_attribute('aria-valuenow')=='50'
  styles[theme]=style[0]
 assert len(set(styles.values()))==4,styles
 p.emulate_media(reduced_motion='reduce')
 assert paint()[1]=='none',paint()
 p.evaluate("saveProgress(fixture.url(1),{completed:5,total:5})")
 vals=p.locator('#home-progress .progress-value').all_text_contents()
 assert vals==['80%','20%','100%','100%'],vals
 assert p.locator('#home-progress .progress-course-name').all_text_contents()[-1]=='Первый'
 assert meter.get_attribute('aria-valuenow')=='75'
 assert failed==[], failed
 print('PASS: web entry, selected curriculum only and no links; Courses tab excludes enrolments outside the curriculum')
 b.close()
