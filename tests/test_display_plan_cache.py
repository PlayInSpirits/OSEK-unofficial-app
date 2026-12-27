"""Private cache across actual Bridge instances. No network, URLs or access decisions in a plan snapshot."""
import json
import os
from pathlib import Path
from stat import S_IMODE
import tempfile
import time
import unittest
from unittest.mock import patch

from sdo_reborn import app
from test_overall_snapshot import fixture


class DisplayPlanCacheTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        server=patch.object(app,"LOG_DIR",Path(tmp.name));server.start();self.addCleanup(server.stop)
        self.a=fixture("first"); self.b=fixture("second");self.t=int(time.time()*1000)-10_000
        self.row={"title":"Экология","grade":"В процессе изучения","semester":"8","status":"active","courseId":"307",
             "teacher":"Преподаватель","hours":"24","control":"Экзамен","progress":{"completed":1,"total":4,"time":self.t}}
        self.plan={"program":"41","time":self.t,"complete":True,"rows":[self.row]}
        self.aggregate={"schema":2,"ids":["41"],"pct":25,"observed":1,"expected":1,
                        "programs":1,"eligiblePrograms":1,"exact":True,"time":self.t}
        self.roster=[{"id":"41","label":"Программа"}]
        self.cache={"programs":self.roster,"overallProgress":self.aggregate,
             "dashboard":{"courses":[]},"days":[["day",[]]],"planPresentation":{"schema":1,"plans":[self.plan]}}

    def save(self,data):self.a.save_home_cache("first",data)
    def plans(self):return self.a.load_home_cache().get("planPresentation",{}).get("plans",[])

    def test_only_safe_semester_menu_survives_without_grant_or_id(self):
        self.plan.update(selectedSemester='3',semesters=[{"semester":"3","status":"loaded","url":"/sensitive","id":"99"},
                {"semester":"4","status":"locked","message":"Private portal content"}])
        self.save(self.cache)
        data=self.plans()[0]
        self.assertEqual(data["selectedSemester"],"3")
        self.assertEqual(data["semesters"],[{"semester":"3","status":"loaded"},{"semester":"4","status":"locked"}])
        self.assertNotIn("sensitive",self.a._home_cache_path('first').read_text())
        self.plan['semesters'].append({"semester":"4","status":"loaded"})
        self.plan['time']+=1
        self.save(self.cache)
        self.assertNotIn("semesters",self.plans()[0]);self.assertEqual(self.plans()[0]["rows"],[self.row])

    def test_roundtrip_allowlist_and_permissions(self):
        secret={"url":"https://private.invalid/a","teacher_url":"/user/profile.php?id=555","html":"<div>private</div>",
                "cookie":"private-value","accessible":True,"readOnly":True,"token":"sensitive","user_id":555}
        self.plan.update(secret);self.row.update(secret);self.row["progress"].update(secret)
        self.cache["plans"]=[secret]
        self.cache["progress"]=[["https://private.invalid/a",{}]]
        self.save(self.cache)
        data=fixture('first').load_home_cache()
        row=data["planPresentation"]["plans"][0]["rows"][0]
        self.assertEqual(set(row),{"title","grade","semester","status","courseId","progress","teacher","hours","control"})
        self.assertEqual(set(row['progress']),{'completed','total','time'})
        self.assertEqual(row['teacher'],'Преподаватель');self.assertEqual(row['progress']['completed'],1)
        stored=self.a._home_cache_path('first')
        for s in ('private','/user/','token','accessible','"readOnly"','"plans": [{"url"'):
            self.assertNotIn(s,stored.read_text())
        self.assertNotIn('plans',data);self.assertEqual(data['overallProgress'],self.aggregate)
        if os.name=='posix':
            self.assertEqual(S_IMODE(stored.stat().st_mode),0o600)
            self.assertEqual(S_IMODE(stored.parent.stat().st_mode),0o700)

    def test_stale_partial_blank_and_unrelated_writes_do_not_erase_full_plan(self):
        self.save(self.cache)
        for plan in [dict(self.plan,time=self.t-1,rows=[]),
                     dict(self.plan,time=self.t+1,rows=[],complete=False),
                     dict(self.plan,time=self.t+1,rows=[dict(self.row,title='Из части ответа')],complete=False),
                     dict(self.plan,rows=[dict(self.row,title='<script>bad</script>')]),
                     dict(self.plan,program='68'),dict(self.plan,time='broken')]:
            self.save({'planPresentation':{'schema':1,'plans':[plan]}})
            self.assertEqual(self.plans(),[self.plan])
        self.save({"panels":{"calendar":{}}})
        self.assertEqual(self.plans(),[self.plan]);self.assertEqual(self.a.load_home_cache()['days'],self.cache['days'])
        self.assertEqual(self.a.load_home_cache()['overallProgress'],self.aggregate)
        # A newer confirmed empty plan is different from a failed read.
        self.save({'planPresentation':{'schema':1,'plans':[dict(self.plan,rows=[],time=self.t+1)]},'overallProgress':None})
        self.assertEqual(self.plans()[0]['rows'],[]);self.assertIsNone(self.a.load_home_cache()['overallProgress'])

    def test_per_course_time_and_roster_change(self):
        self.save(self.cache)
        clean=dict(self.row);clean.pop('progress')
        new=dict(self.plan,time=self.t+1,rows=[clean])
        self.save({'planPresentation':{'schema':1,'plans':[new]}})
        self.assertEqual(self.plans()[0]['rows'][0]['progress'],self.row['progress'])
        # Same title and id in another semester gets no historical percentage.
        new['rows'][0]['semester']='9'
        self.save({'planPresentation':{'schema':1,'plans':[new]}})
        self.assertNotIn('progress',self.plans()[0]['rows'][0])
        self.save({'programs':[{"id":"55"}]})
        self.assertEqual(self.plans(),[]);self.assertIsNone(self.a.load_home_cache()['overallProgress'])

    def test_legacy_or_corrupt_file_and_moved_account(self):
        self.save(self.cache);first=self.a._home_cache_path('first');second=self.b._home_cache_path('second')
        self.assertEqual(self.b.load_home_cache(),{})
        self.assertEqual(self.a.load_home_cache("second"),{})
        self.assertEqual(self.a.load_home_cache("first")["programs"],self.roster)
        self.b.save_home_cache("first",{});self.assertEqual(self.plans(),[self.plan])
        second.write_bytes(first.read_bytes());self.assertEqual(self.b.load_home_cache(),{})
        raw=self.cache|{"plans":[{"accessible":True}],"overallProgress":self.aggregate|{'schema':1}}
        first.write_text(json.dumps(raw)); data=self.a.load_home_cache()
        self.assertEqual(data['programs'],self.roster);self.assertNotIn('planPresentation',data)
        self.assertNotIn('plans',data);self.assertIsNone(data['overallProgress'])
        first.write_bytes(b'{"broken":');self.assertEqual(self.a.load_home_cache(),{})
        self.a.client.username=None; self.assertEqual(self.a.load_home_cache(),{})
        self.a.save_home_cache('first',self.cache);self.assertEqual(first.read_bytes(),b'{"broken":')

    def test_corrupt_measurement_does_not_invent_zero(self):
        for bad in ({"completed":-1,"total":4,"time":self.t},{"completed":True,"total":4,"time":self.t},
                    {"completed":9,"total":2,"time":self.t},{"completed":0,"total":3,"time":self.t*2}):
            self.row['progress']=bad;self.save(self.cache)
            self.assertNotIn("progress",self.plans()[0]['rows'][0])


    def test_new_measurement_survives_partial_plan_without_losing_full_list(self):
        self.plan['rows'].append(dict(self.row,title='Другой предмет',courseId='773'))
        self.save(self.cache)
        observed=dict(self.row,title='Из частичного плана',progress={'completed':3,'total':4,'time':self.t+250})
        incoming=dict(self.plan,complete=False,rows=[observed],time=self.t+125)
        self.save({'planPresentation':{'schema':1,'plans':[incoming]}})
        self.assertEqual(len(self.plans()[0]['rows']),2)
        self.assertEqual(self.plans()[0]['rows'][0]['title'],self.row['title'])
        self.assertEqual(self.plans()[0]['time'],self.t)
        self.assertEqual(self.plans()[0]['rows'][0]['progress'],observed['progress'])

    def test_explicit_refresh_bypasses_memory_ttl_only_when_requested(self):
        from sdo_reborn.client import SDOClient
        from sdo_reborn.sections import StudentSections
        from test_semester_curriculum import pages, PLAN
        origin=pages(); client=SDOClient(); self.addCleanup(client.close)
        client.username="first"; self.a.client=client; self.a._lock=app.SessionLock()
        self.a.student_sections=StudentSections(client)
        with patch.object(client,'_get',side_effect=origin.__getitem__) as read:
            self.assertTrue(self.a.curriculum('12')['ok'])
            first=sum(c.args[0]==PLAN for c in read.call_args_list)
            self.assertTrue(self.a.curriculum('12', False)['ok'])
            self.assertTrue(self.a.curriculum('12', 'true')['ok'])
            self.assertEqual(sum(c.args[0]==PLAN for c in read.call_args_list),first)
            self.assertTrue(self.a.curriculum('12', True)['ok'])
            self.assertEqual(sum(c.args[0]==PLAN for c in read.call_args_list),first+1)

    def test_saved_bookmarks_are_exact_safe_routes_only(self):
        route='https://sdo.i-spo.ru/course/view.php?id=307&pid=41'
        teacher='https://sdo.i-spo.ru/user/profile.php?id=711'
        self.row.update(courseUrl=route,teacherId='711',teacherUrl=teacher)
        self.save(self.cache)
        stored=self.plans()[0]['rows'][0]
        self.assertEqual(stored['courseUrl'],route);self.assertEqual(stored['teacherUrl'],teacher)
        self.row['courseUrl']=route+'&sesskey=secret';self.row['teacherUrl']='https://evil.invalid/user/profile.php?id=711';self.plan['time']+=1
        self.save(self.cache);stored=self.plans()[0]['rows'][0]
        self.assertNotIn('courseUrl',stored);self.assertNotIn('teacherUrl',stored)

    def test_synced_teachers_allowlist_merge_and_complete_pruning(self):
        teacher_a = {"userId": "101", "name": "Преподаватель А",
                     "profileUrl": "https://sdo.i-spo.ru/user/profile.php?id=101",
                     "subjects": ["Математика"], "programs": ["41"]}
        teacher_b = {"userId": "202", "name": "Преподаватель Б",
                     "profileUrl": "https://sdo.i-spo.ru/user/profile.php?id=202",
                     "subjects": ["Физика"], "programs": ["41"]}
        bad_url = {"userId": "303", "name": "Плохой",
                   "profileUrl": "https://evil.invalid/user/profile.php?id=303",
                   "subjects": ["Х"], "programs": ["41"]}
        bad_prog = {"userId": "404", "name": "Чужая программа",
                    "profileUrl": "https://sdo.i-spo.ru/user/profile.php?id=404",
                    "subjects": ["Y"], "programs": ["999"]}
        self.save({"programs": self.roster, "syncedTeachers": {"schema": 1, "items": [teacher_a, bad_url, bad_prog]}})
        stored = self.a.load_home_cache().get("syncedTeachers", {})
        self.assertEqual(stored.get("items"), [teacher_a])
        # Second account cannot read first account's teachers.
        self.assertNotIn("syncedTeachers", self.b.load_home_cache())
        # Partial update merges subjects and keeps prior teacher.
        teacher_a_more = {**teacher_a, "subjects": ["Алгебра"]}
        self.save({"syncedTeachers": {"schema": 1, "complete": False, "items": [teacher_a_more, teacher_b]}})
        items = {x["userId"]: x for x in self.a.load_home_cache()["syncedTeachers"]["items"]}
        self.assertEqual(set(items), {"101", "202"})
        self.assertEqual(items["101"]["subjects"], ["Математика", "Алгебра"])
        # Complete update prunes removed teacher.
        self.save({"syncedTeachers": {"schema": 1, "complete": True, "items": [teacher_b]}})
        self.assertEqual(self.a.load_home_cache()["syncedTeachers"]["items"], [teacher_b])
        # Changing program roster drops teachers from removed programs.
        self.save({"programs": [{"id": "55"}]})
        self.assertNotIn("syncedTeachers", self.a.load_home_cache())

    def test_synced_teachers_preserves_safe_avatar_only(self):
        good = "https://sdo.i-spo.ru/pluginfile.php/101/user/icon/boost/f1?rev=7"
        base = {"userId": "101", "name": "Преподаватель А",
                "profileUrl": "https://sdo.i-spo.ru/user/profile.php?id=101",
                "subjects": ["Математика"], "programs": ["41"]}
        self.save({"programs": self.roster, "syncedTeachers": {"schema": 1, "items": [{**base, "avatar": good}]}})
        self.assertEqual(self.a.load_home_cache()["syncedTeachers"]["items"][0]["avatar"], good)
        for bad in ("https://evil.invalid/pluginfile.php/1/user/icon/f1", good + "&sesskey=secret",
                    "https://sdo.i-spo.ru/other/path.png"):
            self.save({"syncedTeachers": {"schema": 1, "complete": True, "items": [{**base, "avatar": bad}]}})
            self.assertNotIn("avatar", self.a.load_home_cache()["syncedTeachers"]["items"][0])
