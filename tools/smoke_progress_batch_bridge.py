"""Actual Home UI → real Bridge batch, live-plan parser and measured overlap using strictly offline transports."""
import io
import os
import re
import socket
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import requests
from playwright.sync_api import sync_playwright
from smoke_home_cache import Synthetic
from smoke_period_bridge import ADAPTER, MOCK, ROOT, app
from smoke_semester_ui import wait


class OfflineCourses(Synthetic):
    def __init__(self, resources):
        super().__init__(resources)
        self.waves=[];self.barrier=None;self.guard=threading.Lock();self.now=0;self.peak=0;self.reads=0

    def dispatch(self, op, args):
        if op!='course_progress_batch':return super().dispatch(op,args)
        size=len(args[0]);assert 1<=size<=3
        self.waves.append(size);self.barrier=threading.Barrier(size)
        return self.native.course_progress_batch(*args)

    def send(self,req,**kwargs):
        # The real coordinator, spacing, GET validation, isolation and HTML parser run normally.
        # Rendezvous at the transport proves actual overlap, independent of CPU speed.
        u=urlsplit(req.url)
        assert req.method=='GET' and u.hostname=='sdo.i-spo.ru' and u.path=='/course/view.php'
        assert ('allow_redirects' not in kwargs or kwargs['allow_redirects'] is False) and kwargs.get('timeout')
        with self.guard:
            self.now+=1;self.peak=max(self.now,self.peak);self.reads+=1
        try:
            self.barrier.wait(timeout=4)
            cid=parse_qs(u.query)['id'][0]
            html=f'<body class="course-{cid}"><a href="/login/logout.php">Выйти</a>'+self.fetch(self.who,req.url)+'</body>'
            class Body(io.BytesIO):
                def read1(self, cap, **_): return self.read(cap)
            r=requests.Response();r.raw=Body(html.encode());r.status_code=200;r.url=req.url
            return r
        finally:
            with self.guard:self.now-=1


def main():
    with ExitStack() as stack:
        stack.enter_context(patch.object(app,'LOG_DIR',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        fixture=OfflineCourses(stack)
        blocked=[];real_connect=socket.socket.connect;real_lookup=socket.getaddrinfo
        def local(sock,address):
            if sock.family in (socket.AF_INET,socket.AF_INET6) and address[0] not in ('127.0.0.1','::1'):
                blocked.append('unexpected network');raise AssertionError(blocked[-1])
            return real_connect(sock,address)
        def lookup(name,*args,**kwargs):
            if name not in (None,'127.0.0.1','::1','localhost'):
                blocked.append('unexpected DNS');raise AssertionError(blocked[-1])
            return real_lookup(name,*args,**kwargs)
        stack.enter_context(patch.object(socket.socket,'connect',local))
        stack.enter_context(patch.object(socket,'getaddrinfo',lookup))
        block=stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('unexpected transport')))
        stack.enter_context(patch.object(requests.adapters.HTTPAdapter,'send',side_effect=fixture.send))
        stack.enter_context(patch.object(requests.Session,'send',side_effect=fixture.send))
        pw=stack.enter_context(sync_playwright());browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
          args=['--no-sandbox','--disable-gpu','--disable-dev-shm-usage','--no-zygote']);stack.callback(browser.close)
        ctx=browser.new_context(viewport={'width':1500,'height':900})
        network=[];errors=[]
        ctx.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
        ctx.expose_function('periodBridge',fixture.dispatch)
        ctx.add_init_script(MOCK+';'+ADAPTER+""";pywebview.api.course_progress_batch=(...args)=>window.periodBridge('course_progress_batch',args);
            pywebview.api.course_progress=()=>{throw Error('Legacy fallback must not run');};""")
        p=ctx.new_page();p.on('pageerror',lambda e: errors.append(str(e)))
        p.goto((ROOT/'web/index.html').as_uri());p.evaluate("dispatchEvent(new Event('pywebviewready'))")
        wait(p,"overallSnapshot?.pct===23.6 && !progressLoading")
        assert p.locator('#home-progress .progress-value').all_text_contents()==['69%','0%','0%','17%','61%','9%','0%','80%','0%','0%']
        assert fixture.waves==[3,3,3,1] and fixture.reads==10 and fixture.peak==3 and fixture.now==0
        assert p.evaluate("overallSnapshot.exact && overallSnapshot.expected===10") and not fixture.violations
        assert block.call_count==0 and not errors and not network and not blocked,(errors,network,blocked)
    print('PASS 1.74 end-to-end Home → native Bridge → 10 synthetic personal course pages: 4 bounded waves, peak 3 concurrent read-only responses, 23.6% and ten correct rows, zero external HTTP.')


if __name__=='__main__':main()
