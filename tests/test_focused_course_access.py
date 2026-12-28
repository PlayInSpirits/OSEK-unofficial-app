"""Actual foreground Bridge.topics entrypoint on synthetic personal semester/interval pages."""
import json
import unittest
from unittest.mock import patch
from sdo_reborn.app import Bridge,SessionLock
from sdo_reborn.client import SDOClient,SDOError
from sdo_reborn.sections import StudentSections
from test_personal_semesters import page,url
from test_semester_curriculum import card,SITE


class FocusedCourseAccessTests(unittest.TestCase):
    def setUp(self):
        self.p,self.u='209','889'
        self.periods={'1':'97','2':'81','3':'99','5':'88','7':'116'}
        self.current='3';self.course=SITE+'/course/view.php?id=2405&pid=209'
        self.base='/?pid=209'
        self.visible=card('Трудовое право','В процессе изучения',self.course)
        self.pages={'/':'<nav class="side-nav"><div class="myprograms"><a href="/?pid=209">Программа</a></div></nav>',
                    self.course:'<main id="region-main"></main>'}
        self.pages[self.base]=self.sem_page('3',self.visible,('122',))
        for sem in ('1','2','5','7'):
            self.pages[self.route(sem)]=self.sem_page(sem,card('Архив '+sem,'Зачтено'),('122',))
        self.seen=[]
        def get(target):
            self.seen.append(target);data=self.pages[target]
            if isinstance(data,Exception):raise data
            return data
        self.b=Bridge.__new__(Bridge);self.b._lock=SessionLock()
        self.c=self.b.client=SDOClient();self.addCleanup(self.c.close)
        self.c.username="synthetic";self.b.student_sections=StudentSections(self.c)
        f=patch.object(self.c,'_get',side_effect=get);f.start();self.addCleanup(f.stop)
        t=patch.object(self.c,'topics',return_value=[]);t.start();self.addCleanup(t.stop)

    def route(self,sem,i=None):return url(self.p,self.u,self.periods[sem],i)
    def sem_page(self,sem,body,intervals=()):return page(self.p,self.u,self.periods,sem,
            periods=[(self.periods[sem],interval) for interval in intervals],content=body)
    def prime(self):
        data=self.b.curriculum(self.p)
        self.assertTrue(data['ok'] and data['complete'])
        self.assertNotIn('period_contexts',json.dumps(data));self.assertNotIn('viewuser=',json.dumps(data))
        self.seen.clear()

    def test_expired_hint_current_one_plan_get_then_course_not_five_semesters(self):
        self.prime()
        items=self.b.student_sections._curriculum[self.p][1]
        self.b.student_sections._curriculum[self.p]=(float('-inf'),items)
        r=self.b.topics(self.course)
        self.assertTrue(r['ok']);self.assertEqual(self.seen,[self.base,self.course])

    def test_other_semester_is_still_offered_by_fresh_root_before_its_get(self):
        self.pages[self.base]=self.sem_page('3',card('Сегодня','В процессе изучения'),('122','123'))
        self.pages[self.route('3','123')]=self.sem_page('3','<p>Нет дисциплин</p>',('123',))
        self.pages[self.route('2')]=self.sem_page('2',self.visible,('514',))
        self.prime()
        self.assertTrue(self.b.topics(self.course)['ok'])
        self.assertEqual(self.seen,[self.base,self.route('2'),self.course])
        self.seen.clear()
        removed={key:v for key,v in self.periods.items() if key!='2'}
        self.pages[self.base]=page(self.p,self.u,removed,'3',content=card('Сегодня','В процессе изучения'))
        self.assertFalse(self.b.topics(self.course)['ok'])
        self.assertEqual(self.seen,[self.base])

    def test_revoked_link_returns_explicit_denial_without_course_request(self):
        self.prime();self.pages[self.base]=self.sem_page('3',card('Трудовое право','Зачтено'),('122',))
        r=self.b.topics(self.course)
        self.assertTrue(r.get('denied'));self.assertFalse(r['ok']);self.assertEqual(self.seen,[self.base])
        self.assertFalse(self.b.course_progress(self.course)['ok']);self.assertNotIn(self.course,self.seen)

    def test_no_new_gain_on_conflicting_date_and_fast_retry_after_interruption(self):
        second=self.route('3','123')
        self.pages[self.base]=self.sem_page('3',self.visible,('122','123'))
        self.pages[second]=self.sem_page('3',self.visible,('123','122'))
        self.prime()
        self.pages[second]=self.sem_page('3',card('Трудовое право','Зачтено',self.course),('123',))
        r=self.b.topics(self.course)
        self.assertFalse(r['ok']);self.assertFalse(r.get('denied'));self.assertEqual(self.seen,[self.base,second])
        self.seen.clear();self.pages[second]=SDOError("СДО временно недоступна")
        r=self.b.topics(self.course)
        self.assertTrue(r['ok']);self.assertEqual(self.seen,[self.base,second,self.course])
        self.seen.clear();self.pages[second]=self.sem_page('3',self.visible,('123',))
        self.assertTrue(self.b.topics(self.course)['ok'])
        self.assertEqual(self.seen,[self.base,second,self.course])

    def test_locked_or_replaced_period_and_other_account(self):
        self.prime()
        self.pages[self.base]=self.sem_page('3','<p>Доступ закрыт</p>'+self.visible,('122',))
        self.assertTrue(self.b.topics(self.course).get('denied'));self.assertEqual(self.seen,[self.base])
        self.pages[self.base]=self.sem_page('3',self.visible,('122',))
        self.b.student_sections=StudentSections(self.c);self.prime()
        bad=dict(self.periods);bad['3']='704'
        self.pages[self.base]=page(self.p,self.u,bad,'3',periods=[('704','122')],content=self.visible)
        self.assertFalse(self.b.topics(self.course)['ok']);self.assertEqual(self.seen,[self.base])
        self.seen.clear();self.pages[self.base]=self.sem_page('3',self.visible,('122',)).replace(
            '/user/profile.php?id='+self.u,'/user/profile.php?id=783')
        self.assertFalse(self.b.topics(self.course)['ok']);self.assertEqual(self.seen,[self.base])


    def saved(self,kind="course",**changes):
        request={"kind":kind,"title":"Трудовое право","courseId":"2405"}
        if kind=="teacher":request.update(teacher="Преподаватель К.",teacherId="497")
        request.update(changes)
        return self.b.saved_plan_target("synthetic",self.p,"3",request)

    def test_cold_saved_course_one_semester_then_actual_topics_in_same_call(self):
        r=self.saved()
        self.assertTrue(r['ok']);self.assertEqual(r['data']['index'],0);self.assertIn('topics',r['data'])
        self.assertEqual(self.seen,['/',self.base,self.course])
        self.assertEqual(self.b.student_sections._curriculum[self.p][0],float('-inf'))
        self.seen.clear();self.assertTrue(self.b.topics(self.course)['ok'])
        self.assertEqual(self.seen,[self.base,self.course])

    def test_cold_target_denied_or_offline_never_fetch_and_verified_active_interval_can_open(self):
        self.assertFalse(self.b.saved_plan_target("someone-else",self.p,'3',{})['ok'])
        self.assertFalse(self.seen)
        self.pages[self.base]=self.sem_page('3',card('Трудовое право','В процессе изучения'),('122',))
        self.assertEqual(self.saved()['data']['index'],-1)
        self.pages[self.base]=SDOError("Сеть недоступна");self.assertFalse(self.saved()['ok'])
        self.pages[self.base]=self.sem_page('3',self.visible,('122','123'))
        self.pages[self.route('3','123')]=SDOError("Нет интервала")
        r=self.saved()
        self.assertTrue(r['ok']);self.assertEqual(r['data']['semester']['status'],'partial')
        self.assertEqual(len(r['data']['items']),1);self.assertEqual(self.seen[-1],self.course)

    def test_no_access_from_unverified_date_unconfirmed_account_or_mismatched_course(self):
        second=self.route('3','123')
        self.pages[self.base]=self.sem_page('3',self.visible,('122','123')).replace('class="active"','class="not-active"')
        self.pages[self.route('3','122')]=self.pages[second]=SDOError('Дата не открыта')
        self.assertFalse(self.saved()['ok']);self.assertNotIn(self.course,self.seen)
        self.pages[self.base]=self.sem_page('3',self.visible,('122','123'))
        self.pages[second]=self.sem_page('3',self.visible,('123',)).replace('/user/profile.php?id='+self.u,'/user/profile.php?id=97')
        self.assertFalse(self.saved()['ok']);self.assertNotIn(self.course,self.seen)
        self.pages[second]=SDOError('Дата недоступна')
        self.assertFalse(self.saved(courseId='732')['ok']);self.assertNotIn(self.course,self.seen)

    def test_partial_three_semesters_locked_future_and_no_fallback_for_actual_lock(self):
        for sem,title in [('1','Прошлый 1'),('2','Прошлый 2'),('3','Трудовое право')]:
            target=self.base if sem=='3' else self.route(sem)
            self.pages[target]=self.sem_page(sem,self.visible if sem=='3' else card(title,'Зачтено'),('122','123'))
            self.pages[self.route(sem,'123')]=SDOError('Соседний интервал ещё недоступен')
        self.pages[self.route('5')]=self.sem_page('5','<p>Доступ закрыт</p>')
        plan=self.b.curriculum(self.p)
        states={s['semester']:s['status'] for s in plan['semesters']}
        self.assertEqual([states[n] for n in ('1','2','3','5')],['partial','partial','partial','locked'])
        self.seen.clear();self.assertTrue(self.saved()['data']['topics'] is not None)
        self.assertEqual(self.seen,[self.base,self.route('3','123'),self.course])
        self.seen.clear()
        req={'kind':'course','title':'Трудовое право','courseId':'2405'}
        locked=self.b.saved_plan_target('synthetic',self.p,'5',req)
        self.assertEqual(locked['data']['semester']['status'],'locked');self.assertEqual(locked['data']['index'],-1)
        self.assertEqual(self.seen,[self.base,self.route('5')])

    def test_cold_teacher_exact_row_and_identity_legacy_name_and_changed_id(self):
        profile=SITE+"/user/profile.php?id=497"
        def teacher(link):return self.visible.replace('</h5>','</h5><span class="course-teacher-plan-name">'+link+'</span>')
        def setpage(link):self.pages[self.base]=self.sem_page('3',teacher(link),('122',))
        setpage('<a href="'+profile+'">Преподаватель К.</a>')
        with patch.object(self.b.student_sections,"student_contact",return_value={"name":"Преподаватель К."}) as read:
            self.assertEqual(self.saved("teacher")['data']['reader']['title'],"Преподаватель К.")
            self.assertEqual(self.saved("teacher",teacherId=None)['data']['index'],0)
            self.assertEqual(read.call_count,2);read.assert_called_with(profile)
            for link in ['<a href="/user/profile.php?id=498">Преподаватель К.</a>',
                         '<a href="/user/profile.php?id=497">Другой преподаватель</a>',
                         '<a aria-disabled="true" href="/user/profile.php?id=497">Преподаватель К.</a>',
                         '<a href="/user/profile.php?id=497&amp;token=not-real">Преподаватель К.</a>']:
                setpage(link);self.assertEqual(self.saved("teacher")['data']['index'],-1)
            self.assertEqual(read.call_count,2);self.assertNotIn(self.course,self.seen)

    def test_bookmark_current_and_saved_open_only_official_course_page(self):
        descriptor={'kind':'course','title':'Трудовое право','courseId':'2405'}
        self.prime()
        with patch.object(self.b,'load_home_cache',return_value={}):
            live=self.b.open_saved_link('synthetic',self.p,'3',descriptor)
        self.assertTrue(live['ok']);self.assertFalse(live['data']['cached'])
        self.assertEqual(self.seen,[self.course]);self.seen.clear()
        self.b.student_sections=StudentSections(self.c)
        snapshot={'planPresentation':{'plans':[{'program':self.p,'rows':[{'title':'Трудовое право','semester':'3','courseId':'2405','courseUrl':self.course,'status':'active'}]}]}}
        with patch.object(self.b,'load_home_cache',return_value=snapshot):
            result=self.b.open_saved_link('synthetic',self.p,'3',descriptor)
            self.assertTrue(result['ok']);self.assertTrue(result['data']['cached']);self.assertEqual(self.seen,[self.course])
            self.assertFalse(self.b.student_sections._curriculum);self.assertFalse(self.b.student_sections._courses)
            self.seen.clear()
            self.assertFalse(self.b.open_saved_link('other',self.p,'3',descriptor)['ok'])
            self.assertFalse(self.b.open_saved_link('synthetic',self.p,'3',{**descriptor,'courseId':'998'})['ok']);self.assertFalse(self.seen)
            self.b.student_sections._curriculum[self.p]=(0, __import__('sdo_reborn.curriculum',fromlist=['CurriculumRows']).CurriculumRows(semesters=[{'semester':'3','status':'locked'}]))
            denied=self.b.open_saved_link('synthetic',self.p,'3',descriptor)
            self.assertFalse(denied['ok']);self.assertTrue(denied['denied']);self.assertFalse(self.seen)

    def test_legacy_active_bookmark_canonical_route_and_invalid_url_are_distinct(self):
        descriptor={'kind':'course','title':'Трудовое право','courseId':'2405'}
        row={'title':'Трудовое право','semester':'3','courseId':'2405','status':'active'}
        snapshot={'planPresentation':{'plans':[{'program':self.p,'rows':[row]}]}}
        canonical=SITE+'/course/view.php?id=2405';self.pages[canonical]=self.pages[self.course]
        with patch.object(self.b,'load_home_cache',return_value=snapshot):
            self.assertTrue(self.b.open_saved_link('synthetic',self.p,'3',descriptor)['ok']);self.assertEqual(self.seen,[canonical])
            self.seen.clear();row['courseUrl']=canonical+'&sesskey=not-a-bookmark'
            self.assertFalse(self.b.open_saved_link('synthetic',self.p,'3',descriptor)['ok']);self.assertFalse(self.seen)
            row.pop('courseUrl');row['status']='completed'
            self.assertFalse(self.b.open_saved_link('synthetic',self.p,'3',descriptor)['ok']);self.assertFalse(self.seen)

    def test_saved_plan_target_verify_only_skips_course_fetch(self):
        request = {"kind": "course", "title": "Трудовое право", "courseId": "2405"}
        r = self.b.saved_plan_target("synthetic", self.p, "3", request, False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["data"]["index"], 0)
        self.assertNotIn("topics", r["data"])
        self.assertIn("semesterPeriod", r["data"])
        self.assertEqual(self.seen, ["/", self.base])
        self.assertIn(self.p, self.b.student_sections._curriculum)
        self.assertEqual(self.b.student_sections._curriculum[self.p][0], float("-inf"))
        self.assertTrue(any(row.get("course_id") == "2405" and row.get("accessible") is True
                            for row in self.b.student_sections._curriculum[self.p][1]))

        self.seen.clear()
        self.pages[self.base] = self.sem_page("3", card("Трудовое право", "В процессе изучения"), ("122",))
        revoked = self.b.saved_plan_target("synthetic", self.p, "3", request, False)
        self.assertTrue(revoked["ok"])
        self.assertEqual(revoked["data"]["index"], -1)
        self.assertNotIn("topics", revoked["data"])
        self.assertNotIn(self.course, self.seen)

        self.seen.clear()
        self.pages[self.base] = self.sem_page("3", self.visible, ("122",))
        self.pages[self.route("5")] = self.sem_page("5", "<p>Доступ закрыт</p>")
        locked = self.b.saved_plan_target("synthetic", self.p, "5", request, False)
        self.assertTrue(locked["ok"])
        self.assertEqual(locked["data"]["semester"]["status"], "locked")
        self.assertEqual(locked["data"]["index"], -1)
        self.assertNotIn("topics", locked["data"])
        self.assertNotIn(self.course, self.seen)

        self.seen.clear()
        self.pages[self.base] = self.sem_page("3", self.visible, ("122", "123"))
        self.pages[self.route("3", "123")] = SDOError("Нет интервала")
        partial = self.b.saved_plan_target("synthetic", self.p, "3", request, False)
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["data"]["semester"]["status"], "partial")
        self.assertEqual(partial["data"]["index"], 0)
        self.assertEqual(len(partial["data"]["items"]), 1)
        self.assertNotIn("topics", partial["data"])
        self.assertNotIn(self.course, self.seen)

    def test_bookmarked_teacher_no_plan_or_arbitrary_recipient(self):
        profile=SITE+'/user/profile.php?id=497'
        row={'title':'Трудовое право','semester':'3','courseId':'2405','status':'active',
             'teacher':'Преподаватель К.','teacherId':'497','teacherUrl':profile}
        snapshot={'planPresentation':{'plans':[{'program':self.p,'rows':[row]}]}}
        descriptor={'kind':'teacher','title':row['title'],'courseId':'2405','teacher':row['teacher'],'teacherId':'497'}
        with patch.object(self.b,'load_home_cache',return_value=snapshot), patch.object(self.b.student_sections,'student_contact',return_value={'name':row['teacher']}) as read:
            self.assertTrue(self.b.open_saved_link('synthetic',self.p,'3',descriptor)['ok']);read.assert_called_once_with(profile)
            self.assertFalse(self.seen)
            self.assertFalse(self.b.open_saved_link('synthetic',self.p,'3',{**descriptor,'teacherId':'411'})['ok']);read.assert_called_once()
