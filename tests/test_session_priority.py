"""Offline concurrency regression through real Bridge entry points and SDOClient._request."""
import threading
import time
import unittest
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from requests import Response
from sdo_reborn import app
from sdo_reborn.client import BASE
from sdo_reborn.curriculum import CurriculumRows
from sdo_reborn.session_priority import ACTIVE_WORK, BACKGROUND, NAVIGATION, BACKGROUND_GET_TIMEOUT, SessionLock


def reply(url, code=200, location=None):
    r = Response()
    r.url, r.status_code = url, code
    r._content = b'<a href="/login/logout.php">Exit</a>'
    r._content_consumed = True
    if location:
        r.headers['Location'] = location
    return r


class PriorityTests(unittest.TestCase):
    def setUp(self):
        stack=self.enterContext(ExitStack())
        tmp=stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.object(app,'LOG_DIR',Path(tmp)))
        self.b=app.Bridge()
        self.addCleanup(self.b.client.close)
        self.b.client.username='fixture'
        self.jobs={}
        self.out={}

    def start(self,label,call):
        def run():
            try: self.out[label]=call()
            except BaseException as e: self.out[label]=e
        t=threading.Thread(target=run,daemon=True); self.jobs[label]=t;t.start()

    def queued(self,level,n=1):
        cv=self.b._lock.condition
        with cv:
            self.assertTrue(cv.wait_for(lambda:len(self.b._lock.waiters[level])>=n,timeout=4))

    def join(self):
        for t in self.jobs.values():
            t.join(6);self.assertFalse(t.is_alive())
        self.assertFalse(any(isinstance(x,BaseException) for x in self.out.values()),self.out)

    def test_inflight_plan_get_then_urgent_submission_urgent_test_navigation_and_background(self):
        b=self.b; sections=b.student_sections
        first,allow=threading.Event(),threading.Event()
        sequence=[]; lock=threading.Lock(); busy=0; peak=0
        def send(method,url,**kw):
            nonlocal busy,peak
            path=urlsplit(url).path
            with lock:
                busy+=1;peak=max(peak,busy)
                sequence.append((method,path,kw['timeout']))
            try:
                if path=='/first':
                    first.set()
                    if not allow.wait(4): raise TimeoutError('fixture')
                if path=='/mod/quiz/processattempt.php':
                    return reply(url,303,'/mod/quiz/review.php?attempt=11')
                return reply(url)
            finally:
                with lock: busy-=1
        def plan(pid):
            b.client._get('/first')
            b.client._get('/second')  # must never reach transport if higher work queued
            return CurriculumRows([{'title':'new rows'}])
        def course(_):
            b.client._get('/course/view.php?id=10')
            return {'title':'opened course'}
        def submit(*a):
            return {'submitted':b.client._request('POST','/mod/quiz/processattempt.php',data={}).status_code==200}
        def section(_,__,url,*args):
            b.client._get(url)
            return {'title':'opened test' if 'quiz' in url else 'calendar'}
        previous=CurriculumRows([{'semester':'1','title':'previous'}],complete=True)
        sections._curriculum['1']=(time.monotonic()-1000,previous)
        with (patch.object(b.client.session,'request',side_effect=send),
              patch.object(b.client,'curriculum',side_effect=plan),
              patch.object(sections,'programs',return_value=[{'active':True,'id':'1'}]),
              patch.object(sections,'course',side_effect=course),
              patch.object(sections,'submit_activity',side_effect=submit),
              patch.object(sections,'read',side_effect=section)):
            self.start('plan',lambda:b.curriculum('1',True))
            try:
                self.assertTrue(first.wait(3))
                self.start('course',lambda:b.topics(BASE+'/course/view.php?id=10')); self.queued(NAVIGATION)
                self.start('submit',lambda:b.activity_submit('fixture','finish',{},False)); self.queued(ACTIVE_WORK)
                self.start('test',lambda:b.student_section('material','',BASE+'/mod/quiz/attempt.php?attempt=11',True)); self.queued(ACTIVE_WORK,2)
                self.start('calendar',lambda:b.student_section('calendar_day','',BASE+'/calendar/fixture'));self.queued(BACKGROUND)
                self.assertEqual(len(sequence),1)
            finally: allow.set()
            self.join()
        self.assertEqual(peak,1)
        self.assertEqual([r[:2] for r in sequence],[('GET','/first'),('POST','/mod/quiz/processattempt.php'),
            ('GET','/mod/quiz/review.php'),('GET','/mod/quiz/attempt.php'),('GET','/course/view.php'),('GET','/calendar/fixture')])
        self.assertEqual([r[2] for r in sequence],[BACKGROUND_GET_TIMEOUT,20,20,20,20,BACKGROUND_GET_TIMEOUT])
        self.assertEqual(self.out['plan'],{'ok':False,'deferred':True,'reason':'foreground'})
        self.assertIs(sections._curriculum['1'][1],previous)
        self.assertTrue(all(v['ok'] for k,v in self.out.items() if k!='plan'))
        self.assertEqual(b._update_work,0)

    def test_background_read_may_finish_without_interruption_and_reentry_never_downgrades(self):
        lock=SessionLock()
        with lock.hold(BACKGROUND,interruptible=True):
            self.assertEqual(lock.before_read(),BACKGROUND_GET_TIMEOUT)
            with lock.hold(ACTIVE_WORK):
                with lock.hold():
                    self.assertEqual(lock.level,ACTIVE_WORK);self.assertEqual(lock.before_read(),20)
            self.assertEqual(lock.before_read(),BACKGROUND_GET_TIMEOUT)
        self.assertIsNone(lock.owner)

    def test_navigation_does_not_cancel_post_login_or_replay_redirect(self):
        # A reauthentication GET/POST owns the session until it finishes. If an unrelated
        # background read is deferred afterwards, the foreground uses the restored session.
        b=self.b; start=threading.Event(); release=threading.Event(); sequence=[]
        def send(method,url,**kw):
            path=urlsplit(url).path
            sequence.append((method,path,kw['timeout']))
            if path=='/login/index.php' and method=='GET':
                start.set()
                if not release.wait(4): raise TimeoutError()
            return reply(url)
        def plan():
            b.client.login('fixture','synthetic')
            b.client._get('/second')
        with (patch.object(b.client.session,'request',side_effect=send),
              patch('sdo_reborn.client._parse_native',return_value=None),
              patch.object(b.student_sections,'course',return_value={'title':'ok'})):
            self.start('bg',lambda:b._section_operation('read',plan,interruptible=True))
            try:
                self.assertTrue(start.wait(3));self.start('course',lambda:b.topics(BASE+'/course/view.php?id=2'));self.queued(NAVIGATION)
            finally:release.set()
            self.join()
        self.assertEqual(sequence,[('GET','/login/index.php',20),('POST','/login/index.php',20)])
        self.assertEqual(self.out['bg']['reason'],'foreground')
        self.assertTrue(self.out['course']['ok'])

    def test_title_only_attribution_and_regular_material_have_distinct_priority(self):
        observed=[]
        with patch.object(self.b.student_sections,'read',side_effect=lambda *a:observed.append(self.b._lock.level)):
            for url,flag in [('/mod/page/view.php?id=7',False),('/mod/page/view.php?id=9',True),
                             ('/mod/assign/view.php?id=8',False)]:
                self.assertTrue(self.b.student_section('material','',BASE+url,True,flag)['ok'])
        self.assertEqual(observed,[NAVIGATION,ACTIVE_WORK,ACTIVE_WORK])

    def test_calendar_ajax_can_defer_before_send_but_never_cancel_an_active_post(self):
        for method,expected_reason,expected_count in [
            ('core_calendar_get_action_events_by_timesort','foreground',0),
            ('core_message_send_messages_to_conversation',None,1),
        ]:
            with self.subTest(method=method):
                b=self.b; before=threading.Event(); release=threading.Event()
                self.jobs.clear();self.out.clear()
                def read():
                    before.set()
                    if not release.wait(5):raise TimeoutError()
                    return b.client._ajax('"sesskey":"mock"',method,{})
                def send(m,url,**kw):
                    self.assertEqual(m,'POST')
                    self.assertEqual(kw['timeout'],20)
                    response=reply(url);response._content=b'[{"data":true}]'
                    return response
                with (patch.object(b.client.session,'request',side_effect=send) as wire,
                      patch.object(b.student_sections,'course',return_value={'title':'ok'})):
                    self.start('job',lambda:b._section_operation('operation',read,interruptible=True))
                    try:
                        self.assertTrue(before.wait(3))
                        self.start('course',lambda:b.topics(BASE+'/course/view.php?id=2'));self.queued(NAVIGATION)
                    finally:release.set()
                    self.join()
                    self.assertEqual(wire.call_count,expected_count)
                self.assertEqual(self.out['job'].get('reason'),expected_reason)
                self.assertTrue(self.out['course']['ok'])

        with self.b._lock.hold(BACKGROUND,interruptible=True):
            with patch.object(self.b.client.session,'request',return_value=reply(BASE)) as wire:
                self.b.client._ajax('"sesskey":"mock"','message_popup_get_popup_notifications',{})
                self.assertEqual(wire.call_args.kwargs['timeout'],BACKGROUND_GET_TIMEOUT)
