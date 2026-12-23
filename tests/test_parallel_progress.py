"""Offline waves through the actual Bridge. Only the HTTPS transport is synthetic."""
import io
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs,urlsplit

import requests
from sdo_reborn import app,progress_batch
from sdo_reborn.client import BASE
from sdo_reborn.session_priority import ACTIVE_WORK,NAVIGATION

def url(i):return BASE+'/course/view.php?id='+str(i)
class Raw(io.BytesIO):
    def read1(self,amt,decode_content=False):return self.read(amt)
    def release_conn(self):pass

def response(req, body=None, code=200, **headers):
    c=parse_qs(urlsplit(req.url).query)['id'][0]
    html=(f'<html><head><link rel="canonical" href="{url(c)}"></head><body class="course-{c}">'
          f'<a href="/login/logout.php">Выйти</a><main id="region-main"><div class="course-content">'
          '<li class="activity"><a href="/mod/quiz/view.php?id=42">Тест</a>'
          '<div class="automatic-completion-conditions">Выполнено: завершить</div></li></div></main></body></html>')
    r=requests.Response();r.raw=Raw((html if body is None else body).encode());r.encoding='utf-8'
    r.url=req.url;r.status_code=code;r.headers.update(headers);return r

class BatchTests(unittest.TestCase):
    def setUp(self):
        stack=self.enterContext(ExitStack());tmp=stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.object(app,'LOG_DIR',Path(tmp)))
        self.b=b=app.Bridge();b.window=Mock();self.addCleanup(lambda:b.client.close())
        b.client.username='fixture';b.client.session.cookies.set('MoodleSession','test-only',domain='sdo.i-spo.ru',path='/')
        b.client.session.cookies.set('WrongPath','not-for-course',domain='sdo.i-spo.ru',path='/mod/quiz')
        b.student_sections._programs=[{'id':'1'}]
        self.rows=[{'accessible':True,'status':s,'url':url(i)} for i,s in [(10,'active'),(20,'debt'),(30,'overdue')]]
        self.grants()
    def grants(self,age=0):
        self.b.student_sections._curriculum={'1':(time.monotonic()-age,self.rows)}
    def batch(self,*ids):return self.b.course_progress_batch([{'url':url(i),'refresh':True} for i in ids])
    def test_slow_reads_overlap_with_real_origin_spacing_and_identical_results(self):
        active=peak=0; wire=[];lock=threading.Lock()
        def send(req,**kw):
            nonlocal active,peak
            self.assertEqual(req.method,'GET');self.assertEqual(req.headers.get('Cookie'),'MoodleSession=test-only')
            self.assertTrue(kw['stream']);self.assertEqual(kw['timeout'],(4,8))
            with lock: active+=1;peak=max(peak,active);wire.append((time.monotonic(),req.url))
            try:
                time.sleep(1.15)
                return response(req,**{'Set-Cookie':'MoodleSession=new-value; Path=/'})
            finally:
                with lock:active-=1
        with patch.object(requests.adapters.HTTPAdapter,'send',side_effect=send):
            t=time.monotonic();batched=self.batch(30,10,20);parallel=time.monotonic()-t
            self.assertEqual(peak,3);self.assertEqual(active,0)
            starts=[t0 for t0,_ in wire]; self.assertTrue(all(b-a>.47 for a,b in zip(starts,starts[1:])))
            t=time.monotonic();sequential=[self.batch(i)['items'][0] for i in (30,10,20)];serial=time.monotonic()-t
        self.assertEqual(batched,{'ok':True,'items':sequential})
        self.assertEqual(sequential,[{'ok':True,'data':{'completed':1,'total':1}}]*3)
        self.assertLess(parallel,serial-.35)
        self.assertEqual(self.b.client.session.cookies.get('MoodleSession'),'test-only')
        print(f'synthetic course progress: parallel {parallel:.2f}s vs serial {serial:.2f}s; peak {peak}')
    def test_no_fetch_for_unapproved_path_pid_status_or_stale_plan_and_dedup(self):
        self.rows[1]['status']='completed';self.rows[2]['accessible']=False
        with patch.object(requests.adapters.HTTPAdapter,'send',side_effect=lambda r,**kw:response(r)) as wire:
            r=self.batch(20,30,999);self.assertTrue(all(not v['ok'] for v in r['items']));wire.assert_not_called()
            for u in (BASE+'/mod/quiz/processattempt.php',url(10)+'&other=1','https://other.invalid/course/view.php?id=10',url(10)+'&pid=10'):
                self.assertFalse(self.b.course_progress_batch([{'url':u}])['items'][0]['ok'])
            wire.assert_not_called()
            self.assertFalse(self.batch(10,20,30,40)['ok']);wire.assert_not_called()
            self.grants(310); self.assertEqual(self.batch(10)['items'][0]['reason'],'plan_refresh');wire.assert_not_called()
            self.grants();self.assertEqual(len(self.batch(10,10)['items']),2);self.assertEqual(wire.call_count,1)
    def test_no_follow_relogin_or_wrong_content_and_rate_limit_backoff(self):
        b=self.b
        with patch.object(b.client,'login',side_effect=AssertionError('unexpected login')):
            for resp in (lambda r:response(r,code=302,Location='/login/index.php'),lambda r:response(r,body='<p>sign in</p>'),
                         lambda r:response(r,body='<a href="logout.php">x</a><strong>Not a course</strong>'),
                         lambda r:response(r,body='<body class="course-111"><a href="logout.php">x</a><main id="region-main"><div class="course-content"></div></main></body>')):
                with patch.object(requests.adapters.HTTPAdapter,'send',side_effect=lambda r,**k:resp(r)) as send:
                    self.assertFalse(self.batch(10)['items'][0]['ok']);self.assertEqual(send.call_count,1)
            with patch.object(requests.adapters.HTTPAdapter,'send',side_effect=lambda r,**kw:response(r,code=429,**{'Retry-After':'45'})) as send:
                current=self.batch(10);next_=self.batch(10,20)
                self.assertEqual(current['reason'],'rate_limit');self.assertTrue(next_['deferred'])
                self.assertGreaterEqual(next_['retryAfter'],44);self.assertEqual(send.call_count,1)
    def test_course_open_and_logout_preempt_unsent_siblings(self):
        for op,rank in [('course',NAVIGATION),('logout',ACTIVE_WORK)]:
            with self.subTest(op=op):
                b=self.b; held=threading.Event(); release=threading.Event(); observed=[]; out={}
                b.client._last_request=0
                def send(req,**kw):
                    observed.append(req.url);held.set()
                    if not release.wait(5):raise AssertionError('test stalled')
                    return response(req)
                with (patch.object(requests.adapters.HTTPAdapter,'send',side_effect=send),
                      patch.object(b.student_sections,'course',return_value={'items':['ok']}),
                      patch.object(app.credential_store,'get_password',return_value=None)):
                    a=threading.Thread(target=lambda:out.update(batch=self.batch(10,20,30)));a.start()
                    self.assertTrue(held.wait(3))
                    f=threading.Thread(target=lambda:out.update(fg=b.topics(url(10)) if op=='course' else b.logout()))
                    f.start()
                    with b._lock.condition:
                        self.assertTrue(b._lock.condition.wait_for(lambda:bool(b._lock.waiters[rank]),timeout=3))
                    t=time.monotonic();release.set();a.join(5);f.join(5)
                waited=time.monotonic()-t
                self.assertLess(waited,.65);self.assertEqual(len(observed),1)
                self.assertTrue(out['batch']['deferred']);self.assertNotIn('items',out['batch'])
                if op=='logout':
                    self.assertIn('fg',out);self.assertFalse(b.client.username);b.window.clear_cookies.assert_called_once()
                else:self.assertTrue(out['fg']['ok'])
                print(f'{op} after already running GET closed: {waited:.3f}s; no queued sibling started')

    def test_three_inflight_finish_before_mutating_submit_not_one_after_another(self):
        b=self.b;cv=threading.Condition(); inflight=0;out={}; release=[threading.Event() for _ in range(3)]
        def send(req,**kw):
            nonlocal inflight
            i={url(10):0,url(20):1,url(30):2}[req.url]
            with cv:
                inflight+=1;cv.notify_all()
            try:
                if not release[i].wait(4):raise AssertionError('test stalled')
                return response(req)
            finally:
                with cv:inflight-=1;cv.notify_all()
        def submit(*a):
            self.assertEqual(inflight,0)
            return {'submitted':True}
        with (patch.object(requests.adapters.HTTPAdapter,'send',side_effect=send),
              patch.object(b.student_sections,'submit_activity',side_effect=submit) as post):
            t=threading.Thread(target=lambda:out.update(batch=self.batch(10,20,30)));t.start()
            with cv:self.assertTrue(cv.wait_for(lambda:inflight==3,timeout=4))
            f=threading.Thread(target=lambda:out.update(fg=b.activity_submit('demo','finish',{},False)));f.start()
            with b._lock.condition:
                self.assertTrue(b._lock.condition.wait_for(lambda:bool(b._lock.waiters[ACTIVE_WORK]),timeout=2))
            t0=time.monotonic()
            for e in release:time.sleep(.07);e.set()
            t.join(3);f.join(3)
            self.assertFalse(t.is_alive() or f.is_alive())
            self.assertLess(time.monotonic()-t0,.7)
            self.assertTrue(out['fg']['ok']);post.assert_called_once()
            self.assertEqual(out['batch'],{'ok':False,'deferred':True,'reason':'foreground'})
            print(f'submission when three GETs in flight: {time.monotonic()-t0:.3f}s for final response; one submission')
