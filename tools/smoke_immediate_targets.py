"""Actual frontend click + actual native session lock; zero external requests or student data.
The account's saved presentation is visible while startup polling is held. An independent native
ACTIVE_WORK operation holds the real session: we inspect the destination immediately BEFORE it
can receive topics or a contact. The current native plan is primed separately for positive cases.
"""
import asyncio
import os
import re
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from playwright.async_api import async_playwright
from smoke_cached_targets import Targets,MOCK,ADAPTER,ROOT,NAME,TEACHER,app
from sdo_reborn.session_priority import ACTIVE_WORK,NAVIGATION

ADAPT="""
const local=pywebview.api;
for(const op of ['dashboard_panel','curriculum']) {
 const read=local[op];local[op]=async(...a)=>{
    if(window.coldDisplay)await new Promise(r=>{(window.bootHolds ||= []).push(r);});
    return read(...a);
 };
}
for(const op of ['saved_plan_target','open_saved_link']){
 local[op]=(...a)=>periodBridge(op,a);
}
"""

class Observed(Targets):
    def dispatch(self,op,args):
        if op in ('open_saved_link','saved_plan_target'):
            native=self.native; self.calls.append((op,args[-1].get('kind')))
            return getattr(native,op)(*args)
        if op=='topics':self.calls.append((op,'course'))
        return super().dispatch(op,args)

async def until(p,expr,arg=None):
    for _ in range(250):
        if await p.evaluate(expr,arg):return
        await asyncio.sleep(.035)
    raise AssertionError((expr,await p.locator('.page:not(.hidden)').inner_text()))

async def check():
    with ExitStack() as stack:
        network=stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('unexpected HTTP')))
        stack.enter_context(patch.object(app,'LOG_DIR',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        fixture=Observed(stack);fixture.lectures=0;fixture.clicked=[];fixture.calls=[]
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
                args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
            ctx=await browser.new_context(viewport={'width':1896,'height':1026},device_scale_factor=1,reduced_motion='reduce')
            blocked=[];errors=[];extra=[]
            async def block(route):
                blocked.append(route.request.url);await route.abort()
            async def invoke(op,args):
                return await asyncio.to_thread(fixture.dispatch,op,args)
            await ctx.route(re.compile('^https?://'),block)
            await ctx.expose_function('periodBridge',invoke);await ctx.add_init_script(MOCK+';'+ADAPTER+';'+ADAPT)
            async def launch(block_startup=True,prime=True):
                fixture.activate('a')
                if prime:assert fixture.native.curriculum('701',True)['ok']
                p=await ctx.new_page();p.on('pageerror',lambda e: errors.append(str(e)))
                await p.goto((ROOT/'web/index.html').as_uri())
                await p.evaluate(f"window.coldDisplay={str(block_startup).lower()};dispatchEvent(new Event('pywebviewready'))")
                if block_startup:
                    await p.locator('#home-plan [data-saved-target=course]').first.wait_for()
                    assert await p.evaluate('homePlanCache.size===0')
                return p
            async def tab(p,destination):
                buttons=p.locator(f'.app-header [data-page="{destination}"]:visible')
                if not await buttons.count():
                    await p.locator(f'.app-header details:has([data-page="{destination}"]) > summary').first.click()
                await p.locator(f'.app-header [data-page="{destination}"]:visible').first.click()
            p=await launch(False,False)
            await until(p,'overallSnapshot?.pct===23.6 && !progressLoading')
            await p.evaluate('flushHomeCache()');await p.close()

            async def scenario(source,kind,leave=False,denied=False,prime=True):
                fixture.state='normal';p=await launch(prime=prime)
                if denied:
                    # Fresh server/plan denies this subject; the old click must not confer a grant.
                    fixture.state='revoked' if kind=='course' else 'changed'
                    assert fixture.native.curriculum('701',True)['ok']
                parent={'catalog':'courses','directory':'curriculum'}.get(source,'home')
                if parent!='home':await tab(p,parent)
                section={'plan':'home-plan','progress':'home-progress','catalog':'courses-list','directory':'curriculum-list'}[source]
                name=NAME if kind=='course' else TEACHER
                choice=p.locator('#'+section).get_by_role('button' if source=='catalog' else 'link',name=re.compile(re.escape(name)))
                await choice.first.wait_for()
                dest='course' if kind=='course' else 'reader'
                heading='course-heading' if kind=='course' else 'reader-title'
                body='assignment-list' if kind=='course' else 'reader-content'
                lock=fixture.native._lock;release=threading.Event();held=threading.Event()
                def active():
                    with lock.hold(ACTIVE_WORK):
                        held.set()
                        if not release.wait(25):raise AssertionError('foreground test event timed out')
                running=asyncio.create_task(asyncio.to_thread(active))
                try:
                    assert await asyncio.to_thread(held.wait,4)
                    before=len(fixture.fetched); prev=len(fixture.calls); contacts=fixture.lectures
                    # Dispatch from the real rendered button/link. Capture immediately in the same JS task,
                    # so even a fast future backend cannot disguise a front-end await before navigation.
                    instant=await choice.first.evaluate("""(e,v)=>{
                      e.click();
                      return [document.querySelector('.page:not(.hidden)')?.id,document.getElementById(v[0]).textContent,
                        document.getElementById(v[1]).querySelectorAll('a,form,button:not([disabled])').length];
                    }""",[heading,body])
                    assert instant==['page-'+dest,name,0],(source,kind,instant)
                    # Verify that native reads are genuinely waiting, not merely a JS timer.
                    waited=False
                    for _ in range(100):
                        with lock.condition: waited=bool(lock.waiters[NAVIGATION]) and lock.level==ACTIVE_WORK
                        if waited:break
                        await asyncio.sleep(.02)
                    assert waited,(source,kind,fixture.calls[prev:])
                    assert len(fixture.fetched)==before and fixture.lectures==contacts
                    assert await p.locator('#'+dest+'-back').is_enabled()
                    if leave:
                        await p.locator('#'+dest+'-back').click()
                        assert await p.locator('#page-'+parent).is_visible()
                    release.set();await running
                    if leave:
                        await until(p,"pendingSavedTargets.size===0")
                        assert await p.locator('#page-'+parent).is_visible()
                    elif denied:
                        await until(p,"v=>/не |закрыт|недоступ/i.test(v.map(id=>document.getElementById(id)?.textContent || '').join(' '))",
                            arg=[body,'reader-status' if kind=='teacher' else body])
                        assert await p.locator('#page-'+dest).is_visible()
                        assert not await p.locator('#'+body+' form').count()
                        assert not await p.locator('[data-saved-target-status]').count()
                    elif kind=='course':
                        await until(p,"document.getElementById('assignment-list').textContent.includes('Тема')")
                    else:
                        await until(p,"document.getElementById('reader-content').textContent.includes('Мария')")
                    await until(p,"pendingSavedTargets.size===0")
                    calls=fixture.calls[prev:]
                    assert len(calls)==1,(source,kind,calls)
                    reads=[u for _,u in fixture.fetched[before:]]
                    if [u for u in reads if 'pid=' in u and '/course/' not in u]:extra.append((source,kind,calls,reads))
                    if denied:
                        assert not [u for u in reads if '/course/' in u] and fixture.lectures==contacts
                    elif kind=='course':
                        assert len([u for u in reads if '/course/view.php?' in u])==1,(source,reads)
                    else:assert fixture.lectures==contacts+1
                    if not leave:
                        await p.locator('#'+dest+'-back').click()
                        assert await p.locator('#page-'+parent).is_visible()
                    print('PASS',source,kind,'back-while-held' if leave else 'denied-in-destination' if denied else 'content')
                finally:
                    release.set();await running;await p.close()
            try:
                for source in ('plan','progress','catalog','directory'):
                    await scenario(source,'course')
                await scenario('plan','teacher')
                await scenario('directory','teacher')
                await scenario('catalog','course',prime=False)
                await scenario('plan','teacher',prime=False)
                await scenario('catalog','course',leave=True)
                await scenario('directory','teacher',leave=True)
                await scenario('plan','course',denied=True)
                await scenario('directory','teacher',denied=True)
                assert not errors and not blocked and not network.called,(errors,blocked)
                assert not extra,('unnecessary plan reads',extra)
            finally:await browser.close()

if __name__=='__main__':asyncio.run(check())
