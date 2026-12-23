"""Offline and anonymous HTML contract tests (NOT captured pages from the portal)."""
import unittest
from unittest.mock import patch

from sdo_reborn.app import Bridge, SessionLock
from sdo_reborn.client import SDOClient, SDOError
from sdo_reborn.sections import StudentSections


PID = '12'
SITE = 'https://sdo.i-spo.ru'
PLAN = '/?pid=12'
HOMEPAGE = '<nav class="side-nav"><div class="myprograms"><a href="/?pid=12">Программа</a></div></nav>'


def nav(n):
    return '<select aria-label="Семестр">' + ''.join(
        f'<option value="/?pid=12&amp;semester={i}" '+ ('selected' if i == n else '') +f'>Семестр {i}</option>'
        for i in [1,2,3,4]) + '</select>'


def card(title, grade, href='', attrs='', color=''):
    header = f'<a href="{href}" {attrs}>{title}</a>' if href else title
    return (f'<article class="columnGrid"><h5>{header}</h5><span class="rate-span">{grade}</span>'
            f'<span class="control-div">Экзамен</span><i style="background:{color}"></i></article>')


def pages():
    return {
        '/':HOMEPAGE,
        PLAN: nav(3) + card('История России','В процессе изучения','/course/view.php?id=204&amp;pid=12'),
        SITE+'/?pid=12&semester=1':nav(1) + card('Физкультура','Зачтено',color="green"),
        SITE+'/?pid=12&semester=2':nav(2) + card('Физкультура','Хорошо','/course/view.php?id=202',attrs='aria-disabled="true"')
                    + card('Литература','Не зачтено',color="red")
                    + card('История','Не зачтено','/course/view.php?id=208'),
        SITE+'/?pid=12&semester=4':nav(4)+'<div>ДОСТУП ЗАКРЫТ. НЕОБХОДИМО: ЗАВЕРШИТЬ ИЗУЧЕНИЕ ПРЕДЫДУЩИХ ДИСЦИПЛИН</div>',
    }


class SemesterCurriculumTests(unittest.TestCase):
    def setUp(self):
        self.client = SDOClient()
        self.client.username = 'fixture'
        self.addCleanup(self.client.close)
        self.b = Bridge.__new__(Bridge)
        self.b._lock = SessionLock()
        self.b.client = self.client
        self.b.student_sections = StudentSections(self.client)
        self.pages = pages()
        self.seen = []

        def get(url):
            self.seen.append(url)
            data = self.pages[url]
            if isinstance(data, Exception):
                raise data
            return data
        self.addCleanup(patch.stopall)
        patch.object(self.client, "_get", side_effect=get).start()

    def test_saved_course_legacy_self_program_without_personal_period_marker_uses_fresh_full_plan(self):
        # Generic read-only semester menu has no profile/viewuser marker: the narrow personal
        # route cannot establish a scope. The same account's declared program and its own
        # explicitly selected legacy semester still provide an exact, allowed course URL.
        url=SITE+'/course/view.php?id=204&pid=12'
        self.pages[url]='<div id="region-main"></div>'
        desc={"kind":"course","courseId":"204","title":"История России"}
        with patch.object(self.client,'topics',return_value=[]):
            r=self.b.saved_plan_target("fixture",PID,"3",desc)
        self.assertTrue(r["ok"]);self.assertEqual(r["data"]["index"],0)
        self.assertEqual(self.seen.count(PLAN),2);self.assertEqual(self.seen.count(url),1)
        self.assertEqual(self.seen[-1],url)

    def test_bridge_compiles_distinct_semesters_results_and_offered_actions(self):
        result = self.b.curriculum(PID)
        self.assertTrue(result['ok'])
        self.assertTrue(result['complete'])
        self.assertEqual(self.seen, list(self.pages))
        self.assertEqual(result['selectedSemester'],'3')
        self.assertEqual([x['semester'] for x in result['semesters'] if x['selected']], ['3'])
        self.assertEqual({s['semester']:s['status'] for s in result['semesters']},
                         {'1':'loaded','2':'loaded','3':'loaded','4':'locked'})
        self.assertEqual([(r['semester'],r['title'],r['status'],r['accessible']) for r in result['items']], [
            ('3','История России','active',True), ('1','Физкультура','completed',False),
            ('2','Физкультура','completed',False), ('2','Литература','debt',False), ('2','История','debt',True)])
        self.assertEqual([r['url'] for r in result['items'] if r['accessible']], [
            SITE+'/course/view.php?id=204&pid=12', SITE+'/course/view.php?id=208'])
        self.assertTrue(all(not row['url'] and not row['course_id'] for row in result['items'] if not row['accessible']))

    def test_bridge_topics_and_progress_reject_even_a_cached_completed_course_before_fetch(self):
        self.b.curriculum(PID)
        closed = SITE+'/course/view.php?id=202'
        self.b.student_sections._courses[closed]=(float('inf'),{'progress':{'completed':0,'total':2}})
        before = list(self.seen)
        for url in (closed, SITE+'/course/view.php?id=204', SITE+'/course/view.php?id=404'):
            with self.subTest(url=url):
                self.assertFalse(self.b.topics(url)['ok'])
                self.assertFalse(self.b.course_progress(url)['ok'])
        self.assertEqual(self.seen, before)
        url=SITE+'/course/view.php?id=204&pid=12'
        self.pages[url]='<div id="region-main"></div>'
        with patch.object(self.client, 'topics', return_value=[{'completed':True}]):
            self.assertTrue(self.b.topics(url)['ok'])
            self.assertEqual(self.b.course_progress(url)['data'], {'completed':1,'total':1})

    def test_unknown_color_or_disabled_or_cross_program_link_never_grants_a_course(self):
        self.pages[PLAN]=(card('A','', color='red')
                         +card('Б','Срок истёк','/course/view.php?id=112',attrs='class="disabled"')
                         +card('В','Неудовлетворительно','/course/view.php?id=113&pid=99')
                         +card('Г','В процессе изучения','/course/view.php?id=114&action=unrelated')
                         +card('Д','В процессе изучения','/course/view.php?id=115',attrs='onclick="return false"')
                         +card('Е','Доступ закрыт','/course/view.php?id=116')
                         +card('Ж','В процессе изучения','https://invalid.example/course/view.php?id=117'))
        r = self.b.curriculum(PID)
        self.assertFalse(r['complete'])
        self.assertEqual([i['status'] for i in r['items']],['unknown','overdue','debt','active','active','unknown','active'])
        self.assertFalse(any(i['accessible'] or i['course_id'] or i['url'] for i in r['items']))
        self.assertEqual(self.seen, ['/',PLAN])

    def test_numeric_options_unknown_js_or_wrong_program_do_not_generate_requests(self):
        self.pages[PLAN]=('<select onchange="go(this)"><option value="1">Семестр 1</option>'
                          '<option value="/?pid=99&semester=2">Семестр 2</option>'
                          '<option selected value="3">Семестр 3</option>'
                          '<option value="/?pid=12&start=4">Семестр 4</option></select>'
                          +card('Текущий','В процессе изучения'))
        r=self.b.curriculum(PID)
        self.assertFalse(r['complete']);self.assertEqual(self.seen,['/',PLAN])
        self.assertEqual({i['semester'] for i in r['semesters'] if i['status']=='unavailable'}, {'1','2','4'})
        self.assertEqual(r['items'][0]['semester'],'3')

    def test_partial_refresh_does_not_drop_old_debt_or_keep_stale_authority(self):
        self.b.curriculum(PID)
        path=SITE+'/?pid=12&semester=2'
        self.pages[path]=SDOError("Недоступно")
        sections=self.b.student_sections
        sections._curriculum[PID]=(0,sections._curriculum[PID][1])
        result=self.b.curriculum(PID)
        self.assertFalse(result['complete'])
        old=[row for row in result['items'] if row['semester']=='2']
        self.assertEqual(len(old),3); self.assertTrue(all(row['stale'] and not row['accessible'] and not row['url'] for row in old))
        self.assertFalse(self.b.topics(SITE+'/course/view.php?id=208')['ok'])
        self.assertNotIn(SITE+'/course/view.php?id=208',self.seen)
        self.pages[path]=nav(2)+'Доступ закрыт'
        sections._curriculum[PID]=(0,sections._curriculum[PID][1])
        self.assertFalse(any(r['semester']=='2' for r in self.b.curriculum(PID)['items']))

    def test_nonselected_response_is_not_attached_to_the_wrong_semester(self):
        self.pages[SITE+'/?pid=12&semester=1']=self.pages[PLAN]
        result=self.b.curriculum(PID)
        self.assertFalse(result['complete'])
        self.assertFalse(any(i['semester']=='1' for i in result['items']))

    def test_semester_switch_exact_safe_get_form_and_no_duplicate_fetch(self):
        def form(n):
            return ('<form action="/" method="get"><input type="hidden" name="pid" value="12"><select name="sem">'
                    +''.join(f'<option value="{i}" '+('selected' if i==n else '')+f'>Семестр {i}</option>' for i in [1,2])
                    +'</select></form>')
        self.pages[PLAN]=form(2)+card('Нынешний','В процессе изучения','/course/view.php?id=222')
        self.pages[SITE+'/?pid=12&sem=1']=form(1)+card('Старый','Зачтено')
        self.assertTrue(self.b.curriculum(PID)['complete'])
        self.assertEqual(self.seen,['/',PLAN,SITE+'/?pid=12&sem=1'])

    def test_dates_or_identity_of_another_program_never_choose_semester(self):
        r=self.b.curriculum('99')
        self.assertFalse(r['ok'])
        self.assertEqual(self.seen,['/'])

    def test_explicit_viewable_completed_course_is_readonly_no_actions_or_links(self):
        course = SITE+'/course/view.php?id=333'
        self.pages[PLAN] = card('Завершён', 'Хорошо', '/course/view.php?id=333')
        self.pages[course] = '<div id="region-main"><div class="course-content"><div class="section-summary"><div class="summarytext"><a href="/mod/quiz/view.php?id=100">Тест</a></div></div></div></div>'
        with patch.object(self.client, 'topics', return_value=[{'completed':True, 'title':'Тест','url':SITE+'/mod/quiz/view.php?id=100'}]):
            self.assertTrue(self.b.curriculum(PID)['items'][0]['readOnly'])
            result = self.b.topics(course)['data']
            self.assertTrue(result['readOnly']); self.assertEqual(result['items'][0]['url'],'')
            self.assertNotIn('/mod/quiz', str(result))

    def test_explicitly_empty_semester_differs_from_locked_or_unavailable(self):
        self.pages[SITE+'/?pid=12&semester=1'] = nav(1)+'<p>В этом семестре нет дисциплин.</p>'
        result = self.b.curriculum(PID)
        self.assertTrue(result['complete'])
        self.assertEqual({i['semester']:i['status'] for i in result['semesters']},
                         {'1':'empty','2':'loaded','3':'loaded','4':'locked'})

    def test_explicit_semester_lock_wins_over_stale_card_markup(self):
        self.pages[PLAN] = nav(3)+'<p>Доступ закрыт. Завершите предыдущие дисциплины.</p>'+card('Старое','В процессе изучения','/course/view.php?id=204')
        result = self.b.curriculum(PID)
        self.assertEqual(next(s['status'] for s in result['semesters'] if s['semester']=='3'),'locked')
        self.assertFalse(any(row['semester']=='3' for row in result['items']))

    def test_hidden_unselected_pane_cannot_supply_a_course_or_a_lock(self):
        self.pages[PLAN] += '<div class="tab-pane">'+card('Скрытый','В процессе изучения','/course/view.php?id=123')+'Доступ закрыт.</div>'
        result = self.b.curriculum(PID)
        self.assertEqual([row['title'] for row in result['items'] if row['semester']=='3'],['История России'])

    def test_explicit_course_open_rechecks_latest_plan_without_reusing_old_permission(self):
        self.b.curriculum(PID)
        self.pages[PLAN] = nav(3)+card('История России','Зачтено')
        course = SITE+'/course/view.php?id=204&pid=12'
        self.assertFalse(self.b.topics(course)['ok'])
        self.assertNotIn(course,self.seen)

    def test_explicit_selected_label_bootstrap_and_js_options_retain_current_rows(self):
        self.pages[PLAN] = ('<div class="dropdown"><div><small>Выбран</small> <strong>Семестр 3</strong></div>'
            '<ul>' + ''.join(f'<li><a href="#" class="dropdown-item" onclick="selectSemester({n})">Семестр {n}</a></li>'
                             for n in range(1,7)) + '</ul></div>'
            +card('Изучаю','В процессе изучения','/course/view.php?id=204'))
        result=self.b.curriculum(PID)
        self.assertEqual(result['selectedSemester'],'3'); self.assertEqual(result['items'][0]['semester'],'3')
        self.assertEqual(len(result['semesters']),6); self.assertFalse(result['complete'])
        self.assertEqual(self.seen,['/',PLAN])
        self.assertEqual(next(s for s in result['semesters'] if s['semester']=='1')['reason'],'no_read_link')
        self.assertIn('customHandler',result['diagnostics']['controlKinds'])

    def test_active_parent_and_bootstrap_trigger_point_to_same_semester(self):
        self.pages[PLAN]=('<button class="dropdown-toggle" data-bs-toggle="dropdown"><span>Семестр 3</span></button>'
            '<ul><li class="active"><a href="#">Семестр 3</a></li><li><a href="#">Семестр 2</a></li></ul>'
            +card('Текущий','В процессе изучения','/course/view.php?id=204'))
        r = self.b.curriculum(PID)
        self.assertEqual(r['selectedSemester'],'3')
        self.assertEqual(set(r['diagnostics']['selectionSignals']),{'current','label'})

    def test_explicit_tab_targets_local_panels_keeping_disabled_or_nested_hidden_closed(self):
        self.pages[PLAN]=('''<div role="tablist">
            <button role="tab" aria-controls="x1">Семестр 1</button>
            <button role="tab" aria-controls="x2" aria-selected="true">Семестр 2</button>
            <button role="tab" aria-controls="x3">Семестр 3</button>
            <button role="tab" aria-controls="x4" disabled>Семестр 4</button></div>'''
            +'<div id="x1" role="tabpanel" hidden>'+card('Бывший','Зачтено')+'</div>'
            +'<div id="x2" role="tabpanel" class="tab-pane active">'+card('Текущий','В процессе изучения','/course/view.php?id=204')
            +'<div hidden>'+card('Внутренне скрыт','В процессе изучения','/course/view.php?id=999')+'</div></div>'
            +'<div id="x3" role="tabpanel" hidden><p>Доступ закрыт</p>'+card('За условием','В процессе изучения','/course/view.php?id=555')+'</div>'
            +'<div id="x4" role="tabpanel" hidden>'+card('За выключенной вкладкой','В процессе изучения','/course/view.php?id=444')+'</div>')
        r = self.b.curriculum(PID)
        self.assertEqual([(i['semester'],i['title']) for i in r['items']], [('2','Текущий'),('1','Бывший')])
        self.assertEqual({s['semester']:s['status'] for s in r['semesters']},
                         {'1':'loaded','2':'loaded','3':'locked','4':'unavailable'})
        self.assertEqual(self.seen,['/',PLAN])

    def test_readonly_semester_get_form_submit_onchange(self):
        def form(n):
            return ('<form action="/" method="get"><input type="hidden" name="pid" value="12"><select name="sem" onchange="this.form.submit();">'
                    +''.join(f'<option value="{i}" '+('selected' if i==n else '')+f'>Семестр {i}</option>' for i in [1,2])
                    +'</select></form>')
        self.pages[PLAN]=form(2)+card('Нынешний','В процессе изучения','/course/view.php?id=222')
        self.pages[SITE+'/?pid=12&sem=1']=form(1)+card('Старый','Зачтено')
        self.assertTrue(self.b.curriculum(PID)['complete'])
        self.assertEqual(self.seen,['/',PLAN,SITE+'/?pid=12&sem=1'])

    def test_diagnostics_are_schema_only_including_when_unrecognized_urls_or_actions_occur(self):
        url = '/?pid=12&privateKey=SECRET&semester=5'
        self.pages[PLAN]=(f'<a data-url="{url}">Семестр 5</a><button role="combobox">Семестр 3</button>'
            +'<select><option value="DEMO_TOKEN">Семестр 4</option></select>'
            +card('Личная фамилия','Зачтено','/course/view.php?id=37937'))
        r=self.b.curriculum(PID); diag=r['diagnostics']
        self.assertTrue(all(term not in str(diag) for term in [
            'SECRET','privateKey', 'DEMO_TOKEN','Личная фамилия','Зачтено','37937',SITE,'/course','pid']))
        self.assertEqual(set(diag),{'format','selectedSemester','visibleCards','selectionSignals','controlKinds','semesters'})
        self.assertEqual(diag['format'],'osek-plan-2')
        self.assertTrue(all(set(s)=={'semester','state','reason','source','targets'} for s in diag['semesters']))
        bad=next(s for s in diag['semesters'] if s['semester']=='5')
        self.assertEqual(bad['targets'],[{'via':'data-url','kind':'root',
                                  'hints':['mixedValues','otherKey','programMatches','semester']}])
        self.assertEqual(self.seen,['/',PLAN])

    def test_program_specific_reports_explain_rejected_controls_without_navigation(self):
        for pid,current,other in [('45','2','1'),('601','8','7')]:
            with self.subTest(program=pid):
                base=f'/?pid={pid}'
                self.seen.clear()
                self.pages['/']=f'<nav class="side-nav"><div class="myprograms"><a href="{base}">Обучение</a></div></nav>'
                self.pages[base]=(f'<button class="dropdown-toggle">Семестр {current}</button>'
                      f'<a href="/private-path?pid={pid}&sid=777&otherUserField=XXXXXXXX">Семестр {other}</a>'
                      +'<a href="javascript:privateHandler()">Семестр 9</a>'
                      +'<button role="option" disabled>Семестр 10</button>'
                      +card('Безымянный','В процессе изучения'))
                # Each run represents another independent plan / account session.
                self.b.student_sections=StudentSections(self.client)
                r=self.b.curriculum(pid)
                self.assertEqual(self.seen,['/',base])
                self.assertEqual(r['selectedSemester'],current)
                sems={e['semester']:e for e in r['diagnostics']['semesters']}
                self.assertEqual(set(sems),{current,other,'9','10'})
                self.assertEqual(sems[other]['targets'],[{'kind':'otherPath','via':'href',
                    'hints':['mixedValues','otherKey','programMatches','sid']}])
                self.assertEqual(sems['9']['targets'][0]['kind'],'script')
                self.assertEqual(sems['10']['targets'][0]['kind'],'disabled')
                self.assertEqual(sems[current]['targets'][0]['kind'],'dropdown')
                self.assertTrue(all(value not in str(r['diagnostics']) for value in [
                    '777','XXXXXXXX','otherUserField','private-path','privateHandler', 'Безымянный']))
                self.assertFalse(r['complete'])
                self.assertTrue(all(not row['accessible'] for row in r['items']))

    def test_explicit_same_plan_get_with_document_anchor_is_normalized_not_invented(self):
        self.pages[PLAN]=('<button class="dropdown-toggle">Семестр 6</button>'
            '<a href="/index.php?pid=12&amp;term=719#grid">Семестр 5</a>'
            '<a href="#unrelated">Семестр 2</a>'+card('Сейчас','В процессе изучения'))
        allowed=SITE+'/index.php?pid=12&term=719'
        self.pages[allowed]='<h2>Семестр 5</h2>'+card('Архив','Зачтено')
        r=self.b.curriculum(PID)
        self.assertEqual(self.seen,['/',PLAN,allowed])
        self.assertEqual([(i['semester'],i['status'],i['accessible']) for i in r['items']],
                         [('6','active',False),('5','completed',False)])
        self.assertEqual(next(s for s in r['diagnostics']['semesters'] if s['semester']=='2')['state'],'unavailable')

    def test_conflicting_current_labels_are_not_resolved_by_course_names(self):
        self.pages[PLAN]=('<button role="combobox">Семестр 1</button><button role="option" aria-selected="true">Семестр 3</button>'
            +card('Трудовое право (3 семестр)','В процессе изучения','/course/view.php?id=204'))
        r=self.b.curriculum(PID)
        self.assertFalse(r['complete']);self.assertEqual(r['selectedSemester'],''); self.assertEqual(r['items'][0]['semester'],'')

    def test_single_caption_and_unrelated_select_do_not_certify_full_plan(self):
        self.pages[PLAN]=('<span>Выбран: Семестр 3</span><select><option>Студенты</option></select>'
                         +card('Курс','В процессе изучения','/course/view.php?id=204'))
        r=self.b.curriculum(PID)
        self.assertEqual(r['selectedSemester'],'3'); self.assertFalse(r['complete'])

    def test_data_url_or_simple_literal_redirect_reads_only_safe_same_plan_section(self):
        def links(n):
            return (f'<span class="select2-selection__rendered">Семестр {n}</span>'
                    '<a data-url="/index.php?pid=12&amp;semester=1">Семестр 1</a>'
                    '''<a onclick="location.href='/?pid=12&amp;semester=2';">Семестр 2</a>'''
                    '<a data-url="/?pid=99&amp;semester=3">Семестр 3</a>'
                    '''<a onclick="location.href='/?pid=12&amp;semester=4';other()">Семестр 4</a>''')
        self.pages[PLAN]=links(1)+card('Предмет','В процессе изучения','/course/view.php?id=204')
        self.pages[SITE+'/?pid=12&semester=2']=links(2)+card('Долг','Не зачтено')
        r=self.b.curriculum(PID)
        self.assertFalse(r['complete']); self.assertEqual(self.seen,['/',PLAN,SITE+'/?pid=12&semester=2'])
        self.assertEqual([(i['semester'],i['accessible']) for i in r['items']], [('1',True),('2',False)])
