"""Anonymous curriculum -> bridge tests; numeric values are invented, not student data."""
import json
import unittest
from unittest.mock import patch, Mock

from sdo_reborn.app import Bridge, SessionLock
from sdo_reborn.client import SDOClient, SDOError
from sdo_reborn.sections import StudentSections
from test_semester_curriculum import card, SITE


def own(user):
    return '<div class="usermenu"><a href="/user/profile.php?id='+user+'">Профиль</a></div>'


def url(pid, student, period, interval=None):
    return SITE+f'/?pid={pid}&viewuser={student}&periodid={period}'+('&intervalid='+interval if interval else '')


def page(pid,student,mapping,current, *, marker=True, periods=None, content='', extra=''):
    choices=''.join(f'<a class="dropdown-item" href="{url(pid,student,v)}#">Семестр {s}</a>' for s,v in mapping.items())
    dates=''.join(f'<li'+(' class="active"' if i==0 else '')+f'><a href="{url(pid,student,period,iv)}">01.01.2033 - 07.01.2033</a></li>'
                  for i,(period,iv) in enumerate(periods or []))
    return ((own(student) if marker else '')+'<div class="eduplan-header"><div class="header-btns">'
        +f'<a class="dropdown-toggle" data-toggle="dropdown" id="synthetic-toggle-{current}" '
         f'aria-haspopup="true" aria-expanded="false" href="#">Семестр {current}</a>'+choices+
        '<div class="frame jce"><ul class="slidee">'+dates+'</ul></div></div></div>'+extra+content)


class PersonalSemesterTests(unittest.TestCase):
    def setUp(self):
        self.c=SDOClient(); self.addCleanup(self.c.close)
        self.c.username="synthetic account"
        self.b=Bridge.__new__(Bridge);self.b._lock=SessionLock();self.b.client=self.c
        self.b.student_sections=StudentSections(self.c)
        self.pages={};self.seen=[]
        def read(k):
            self.seen.append(k)
            return self.pages[k]
        fake=patch.object(self.c,'_get',side_effect=read);fake.start();self.addCleanup(fake.stop)

    def plan(self, pid, html):
        self.pages['/']=f'<nav class="side-nav"><div class="myprograms"><a href="/?pid={pid}">Программа</a></div></nav>'
        self.pages['/?pid='+pid]=html
        self.b.student_sections=StudentSections(self.c)
        return self.b.curriculum(pid)

    def test_two_accounts_opaque_period_ids_current_completed_debt_locked(self):
        for pid,u,now,old,debt,locked,nums in [
                ('108','853','5','3','2','7',('5402','98','327','611')),
                ('992','696','9','6','4','12',('78','7312','477','65'))]:
            with self.subTest(school_plan=pid):
                self.seen.clear()
                choices=dict(zip((now,old,debt,locked),nums))
                for n,data in ((old,card('Повторяющееся имя','Зачтено')),
                    (debt,card('Повторяющееся имя','Не зачтено','/course/view.php?id=1089')),
                    (locked,'<div>Доступ закрыт</div>'+card('Не показывать','В процессе изучения','/course/view.php?id=1002'))):
                    self.pages[url(pid,u,choices[n])]=page(pid,u,choices,n,periods=[(choices[n],'87')],content=data)
                initial=page(pid,u,choices,now,periods=[(choices[now],'88')],content=card('Сейчас','В процессе изучения','/course/view.php?id=1098'))
                r=self.plan(pid,initial)
                self.assertTrue(r['ok'] and r['complete'])
                self.assertEqual(self.seen,['/','/?pid='+pid]+[url(pid,u,choices[n]) for n in (old,debt,locked)])
                self.assertEqual([(i['semester'],i['status'],i['accessible']) for i in r['items']],
                    [(now,'active',True),(old,'completed',False),(debt,'debt',True)])
                self.assertEqual(next(s for s in r['semesters'] if s['semester']==locked)['status'],'locked')
                diag=json.dumps(r['diagnostics'])
                for value in (pid,u,*nums, 'intervalid=', 'viewuser=','periodid=','./','Повторяющееся'):self.assertNotIn(value,diag)

    def test_response_requires_current_and_period_and_self_not_just_any_menu_link(self):
        pid,u='301','448'; m={'5':'5137','2':'8861'}
        for mode in ('wrongSemester','wrongPeriod','wrongAccount','noCorroboration'):
            with self.subTest(mode=mode):
                rpage=(page(pid,u,m,'5' if mode=='wrongSemester' else '2',periods=[('999' if mode=='wrongPeriod' else m['2'],'69')])
                       if mode!='noCorroboration' else own(u)+'<h2>Семестр 2</h2>')
                if mode=='wrongAccount':rpage=rpage.replace('/user/profile.php?id='+u,'/user/profile.php?id=888')
                self.pages[url(pid,u,m['2'])]=rpage+card('Не тот период','В процессе изучения','/course/view.php?id=131')
                r=self.plan(pid,page(pid,u,m,'5',content=card('Текущий','В процессе изучения')))
                self.assertTrue(all(i['title']!='Не тот период' for i in r['items']))
                row=next(s for s in r['semesters'] if s['semester']=='2')
                self.assertIn(row['reason'],('period_conflict','scope_mismatch'));self.assertFalse(r['complete'])

    def test_explicit_intervals_are_read_once_not_promoted_to_semesters(self):
        p,u='144','190'; m={'2':'389','1':'722'}
        a,b='100','202'
        self.pages[url(p,u,'722')]=page(p,u,m,'1',periods=[('722',a),('722',b)],content=card('Бывший','Зачтено'))
        self.pages[url(p,u,'722',b)]=page(p,u,m,'1',periods=[('722',b),('722',a)],content=card('Бывший','Зачтено')+card('Другой','Хорошо'))
        r=self.plan(p,page(p,u,m,'2',content=card('Текущий','В процессе изучения')))
        self.assertEqual(self.seen,['/','/?pid=144',url(p,u,'722'),url(p,u,'722',b)])
        self.assertTrue(r['complete']);self.assertEqual({s['semester']:s['reason'] for s in r['semesters']},{'1':'confirmed','2':'confirmed'})
        self.assertEqual([(i['title'],i['accessible']) for i in r['items']], [('Текущий',False),('Бывший',False),('Другой',False)])

    def test_interval_mismatch_cannot_free_a_closed_course(self):
        p,u='144','190';m={'2':'389'}
        first=page(p,u,m,'2',periods=[('389','101'),('389','204')],content=card('Закрытая','Зачтено'))
        link=url(p,u,'389','204')
        for bad in (page(p,u,m,'2',periods=[('389','101')]),
                    page(p,u,m,'1',periods=[('389','204')]),
                    page(p,'993',m,'2',periods=[('389','204')]),
                    page(p,u,m,'2',periods=[('822','204')])):
            self.pages[link]=bad+card('Чужие данные','В процессе изучения','/course/view.php?id=23')
            r=self.plan(p,first)
            self.assertFalse(r['complete']);self.assertEqual(r['semesters'][0]['status'],'partial')
            self.assertEqual([x['title'] for x in r['items']],['Закрытая'])
            self.assertFalse(r['items'][0]['accessible'])

    def test_current_semester_reconciles_explicit_empty_locked_and_conflicting_rows(self):
        p,u,period='144','190','389';m={'2':period}
        first_rows=card('Общий','В процессе изучения','/course/view.php?id=404')
        initial=page(p,u,m,'2',periods=[(period,'100'),(period,'200'),(period,'300')],content=first_rows)
        def interval(i,body):return page(p,u,m,'2',periods=[(period,i)],content=body)
        self.pages[url(p,u,period,'200')]=interval('200','<p>Доступ закрыт</p>'+card('Скрытый','В процессе изучения','/course/view.php?id=301'))
        self.pages[url(p,u,period,'300')]=interval('300','<p>Нет дисциплин</p>')
        r=self.plan(p,initial)
        self.assertTrue(r['complete']);self.assertEqual([(row['title'],row['accessible']) for row in r['items']],[('Общий',True)])
        for body in (card('Общий','Зачтено','/course/view.php?id=404'),card('Общий','Зачтено')):
            self.pages[url(p,u,period,'300')]=interval('300',body)
            r=self.plan(p,initial)
            self.assertFalse(r['complete']);self.assertEqual(r['semesters'][0]['reason'],'period_conflict')
            self.assertTrue(all(not row['accessible'] and not row['url'] and row['status']=='unknown' for row in r['items']))

    def test_no_active_date_requires_each_explicit_response_to_confirm_its_own_interval(self):
        p,u,period='144','190','389';m={'2':period}
        initial=page(p,u,m,'2',periods=[(period,'100'),(period,'200')],content=card('Контекст без даты','В процессе изучения','/course/view.php?id=77')).replace(' class="active"','')
        for i in ('100','200'):
            self.pages[url(p,u,period,i)]=page(p,u,m,'2',periods=[(period,i)],content=card('Дисциплина '+i,'Зачтено'))
        r=self.plan(p,initial)
        self.assertTrue(r['complete']);self.assertEqual([x['title'] for x in r['items']],['Дисциплина 100','Дисциплина 200'])
        for i in ('100','200'):self.pages[url(p,u,period,i)]='<h2>Семестр 2</h2>'+card('Непроверенный','Зачтено')
        r=self.plan(p,initial);self.assertFalse(r['complete']);self.assertFalse(r['items'][0]['accessible'])

    def test_interval_budget_shared_with_semesters_and_no_disabled_foreign_clicks(self):
        p,u='144','190';m={'2':'389','5':'720'}
        initial=page(p,u,m,'2',periods=[('389','100'),('389','200'),('389','300')],content=card('Сейчас','В процессе изучения'))
        first=url(p,u,'720');second=url(p,u,'389','200');third=url(p,u,'389','300')
        self.pages[first]=page(p,u,m,'5',periods=[('720','301'),('720','302')],content='<p>Доступ закрыт</p>')
        self.pages[second]=page(p,u,m,'2',periods=[('389','200')],content='<p>Нет дисциплин</p>')
        with patch('sdo_reborn.curriculum.PLAN_GET_BUDGET',3):r=self.plan(p,initial)
        self.assertFalse(r['complete']);self.assertEqual(self.seen,['/','/?pid=144',first,second])
        self.assertNotIn(third,self.seen);self.assertEqual(r['semesters'][-1]['status'],'locked')
        self.seen.clear()
        bad=initial.replace(url(p,u,'389','200'),url(p,'888','389','200')).replace('<li><a href="'+third,'<li class="disabled"><a href="'+third)
        r=self.plan(p,bad);self.assertFalse(r['complete']);self.assertEqual(self.seen,['/','/?pid=144',first])

    def test_own_identity_from_authorized_dashboard_not_from_link_or_other_account_cache(self):
        p,u='221','301'; m={'5':'613','1':'71'}
        plan=page(p,u,m,'5',marker=False,content=card('Сегодня','В процессе изучения'))
        self.pages['/my/']=own(u)
        self.pages[url(p,u,'71')]=page(p,u,m,'1',marker=False,content=card('Прошлый','Зачтено'))
        r=self.plan(p,plan); self.assertTrue(r['complete']);self.assertIn('/my/',self.seen)
        self.c.username='different synthetic account';self.seen.clear()
        self.pages['/my/']=own('911')
        r=self.plan(p,plan)
        self.assertFalse(r['complete']);self.assertEqual(self.seen,['/','/?pid=221','/my/']);self.assertFalse(r['items'])
        self.c._plan_identity=None; self.seen.clear(); self.pages['/my/']='<div class="columnGrid">'+own(u)+'</div>'
        r=self.plan(p,plan);self.assertEqual(self.seen,['/','/?pid=221','/my/'])
        self.assertEqual(next(s for s in r['semesters'] if s['semester']=='1')['reason'],'account_unconfirmed')

    def test_foreign_or_ambiguous_options_and_identity_conflict_fail_closed(self):
        p,u='509','607'
        links=(f'<a href="{url(p,u,"401")}">Семестр 2</a><a href="{url(p,u,"401")}">Семестр 4</a>'
             f'<a href="{url("990",u,"902")}">Семестр 8</a><a href="{url(p,"819","46")}">Семестр 7</a>'
             f'<a href="{url(p,u,"100")}&amp;extra=yes">Семестр 9</a>')
        r=self.plan(p,page(p,u,{},'5',extra=links,content=card('Текущий','В процессе изучения')))
        self.assertEqual(self.seen,['/','/?pid=509'])
        self.assertFalse(r['complete'])
        self.seen.clear()
        conflict=page(p,u,{'3':'55','1':'63'},'3',extra='<span data-region="notification-area" data-user-id="82"></span>'
                           '<a href="/?pid=509&amp;term=840">Семестр 4</a>',
                      content=card('Нельзя подтвердить контекст','В процессе изучения','/course/view.php?id=555'))
        r=self.plan(p,conflict);self.assertEqual(self.seen,['/','/?pid=509']);self.assertFalse(r['items'])

    def test_redirect_cannot_follow_a_foreign_program_account_or_period(self):
        source=url('43','818','33')
        for other in (url('44','818','33'),url('43','134','33'),url('43','818','82'),SITE+'/my/'):
            response=Mock(is_redirect=True,status_code=302,headers={'Location':other})
            with patch.object(self.c.session,'request',return_value=response) as get,patch('time.sleep'):
                with self.assertRaises(SDOError):self.c._request('GET',source)
                self.assertEqual(get.call_count,1)
