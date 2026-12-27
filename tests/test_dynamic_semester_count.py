"""Different students, programs and advertised semester counts; portal period IDs are opaque."""
import unittest
from unittest.mock import patch
from sdo_reborn.app import Bridge,SessionLock
from sdo_reborn.client import SDOClient
from sdo_reborn.sections import StudentSections
from test_personal_semesters import page,url
from test_semester_curriculum import card,SITE


def portal_fixture(count):
    p,u,active=('761','931','3') if count==4 else ('386','782','8')
    period_codes=('8537','52','6902','417','982','39','3150','624')
    mapping={str(n+1):period for n,period in enumerate(period_codes[:count])}
    path='/?pid='+p
    course=SITE+'/course/view.php?id=1087&pid='+p
    docs={'/':f'<nav class="side-nav"><div class="myprograms"><a href="{path}">Программа</a></div></nav>',
          course:'<main id="region-main"></main>'}
    for sem,period in mapping.items():
        locked=count==4 and sem=='4'
        name='Дисциплина '+sem
        body=('<p>Доступ закрыт</p>'+card('Не показывать','В процессе изучения',course) if locked else
              card(name,'В процессе изучения',course) if sem==active else card(name,'Зачтено'))
        def render(i,other):
            return page(p,u,mapping,sem,periods=[(period,i),(period,other)],content=body)
        docs[path if sem==active else url(p,u,period)]=render('351','892')
        if not locked:docs[url(p,u,period,'892')]=render('892','351')
    return p,active,course,docs


class DynamicSemesterCountTests(unittest.TestCase):
    def test_discovered_schedule_and_open_cost_for_distinct_four_and_eight_semester_students(self):
        plan_reads=[];open_reads=[]
        for count in (4,8):
            with self.subTest(count=count):
                p,active,course,docs=portal_fixture(count)
                c=SDOClient();self.addCleanup(c.close);c.username='test-student-'+p
                b=Bridge.__new__(Bridge);b._lock=SessionLock();b.client=c;b.student_sections=StudentSections(c)
                with patch.object(c,'_get',side_effect=docs.__getitem__) as reads,patch.object(c,'topics',return_value=[]):
                    result=b.curriculum(p)
                    self.assertTrue(result['ok'] and result['complete'])
                    self.assertEqual(result['selectedSemester'],active)
                    expected={str(n) for n in range(1,count+1)}
                    states={s['semester']:s['status'] for s in result['semesters']}
                    self.assertEqual(set(states),expected)
                    self.assertEqual({s['semester'] for s in result['diagnostics']['semesters']},expected)
                    self.assertEqual({s for s,state in states.items() if state=='locked'},{'4'} if count==4 else set())
                    self.assertEqual({i['semester'] for i in result['items'] if i['accessible']},{active})
                    self.assertEqual(len(result['items']),len(expected)-(count==4))
                    plan_reads.append(len(reads.call_args_list)-1)  # exclude the program-directory GET
                    reads.reset_mock()
                    self.assertTrue(b.topics(course)['ok'])
                    calls=[c.args[0] for c in reads.call_args_list]
                    self.assertEqual(calls[0],'/?pid='+p);self.assertEqual(calls[-1],course)
                    self.assertIn('intervalid=892',calls[1]);open_reads.append(len(calls)-1)
        self.assertEqual(plan_reads,[7,16])  # locked semester does not fetch another date
        self.assertEqual(open_reads,[2,2])  # the selected semester's two dates, never all 4/8
