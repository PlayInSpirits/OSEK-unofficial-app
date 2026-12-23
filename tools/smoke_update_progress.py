"""Measure the shipped updater DOM/CSS under its CSP. Synthetic release bytes, no external traffic."""
import argparse
import json
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright
from smoke_ui_recovery import SYNTH
from smoke_update_ui import BRIDGE, ENTRY, IDLE, wait


def run(out):
    seen, errs, network = [], [], []
    if out:
        out.mkdir(parents=True, exist_ok=True)
    total = 64 * 1024**2
    goal = '1.71.0'  # demo next release, does not imply publication
    def drive(p, phase, **fields):
        p.evaluate('s=>{sessionMock.state=s}', {**IDLE,'working':True,'version':goal,'phase':phase,**fields})
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None,
                                      args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        def start(theme, size=(1896,1026), motion='no-preference'):
            c=browser.new_context(viewport=dict(width=size[0],height=size[1]),reduced_motion=motion)
            c.route(re.compile('^https?://'),lambda r:(network.append(r.request.url),r.abort())[-1])
            c.add_init_script(SYNTH.replace('SIGNED','true').replace('VERSION',"'1.70'").replace('await readTestTheme()',json.dumps(theme))+
                              ';'+BRIDGE.replace('SETUP',json.dumps({'state':IDLE,'notice':None})))
            p=c.new_page();p.on('pageerror',lambda e:errs.append(str(e)));p.goto(ENTRY)
            p.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
            p.locator('#app:not(.hidden)').wait_for()
            return c,p
        for theme in ('graphite','pearl','night','plum'):
            c,p=start(theme)
            meter = p.locator('#dialog-update-progress')
            drive(p, 'download', received=8*1024**2, total=total)
            p.locator('#update-dialog[open]').wait_for()
            wait(p,"document.querySelector('#update-phase').textContent.includes('12%')")
            drive(p, 'download', received=27*1024**2, total=total)
            wait(p,"document.querySelector('#dialog-update-progress').getAttribute('aria-valuenow')==='42'")
            assert '27 МиБ из 64 МиБ' in p.locator('#update-amount').inner_text()
            track=meter.bounding_box();fill=meter.locator('span').bounding_box()
            assert abs(fill['width']/track['width']-.42)<.01 and fill['height']>=4
            if out: p.screenshot(path=str(out/f'{theme}-download-1896x1026.png'))
            drive(p,'download',received=7810,total=None)
            wait(p,"document.querySelector('#update-amount').textContent.startsWith('Скачано')")
            assert meter.get_attribute('aria-valuenow') is None and '%' not in p.locator('#update-phase').inner_text()
            drive(p,'verify',received=total,total=total)
            wait(p,"document.querySelector('#update-phase').textContent==='Проверка архива'")
            assert meter.get_attribute('aria-valuenow') is None and p.locator('#update-amount').inner_text()==''
            if out: p.screenshot(path=str(out/f'{theme}-verify-1896x1026.png'))
            p.evaluate("sessionMock.state={checked:true,supported:true,ready:true,version:'1.71.0'}")
            wait(p,"stats.installs===1 && document.querySelector('#update-phase').textContent==='Установка'")
            a=meter.locator('span').evaluate('e=>e.getBoundingClientRect().x')
            p.wait_for_timeout(175)
            b=meter.locator('span').evaluate('e=>e.getBoundingClientRect().x')
            assert abs(b-a)>1, ('The installing marker is static',theme,a,b)
            assert meter.get_attribute('aria-valuenow') is None and p.locator('#update-amount').inner_text()==''
            if out: p.screenshot(path=str(out/f'{theme}-install-1896x1026.png'))
            c.close();seen.append(theme+': 2 measured byte counts, unknown size, verification, moving installation')
        c,p=start('pearl',size=(320,568),motion='reduce')
        drive(p,'verify')
        p.locator('#update-dialog[open]').wait_for()
        assert p.locator('#dialog-update-progress > span').evaluate("e=>getComputedStyle(e).animationName==='none' && getComputedStyle(e).backgroundImage.includes('repeating') && e.clientWidth>150")
        box=p.locator('#update-dialog').bounding_box()
        assert box['x']>=0 and box['x']+box['width']<=320.5
        seen.append('reduced motion 320 px: labelled striped verification, within viewport')
        c.close()
        c,p=start('plum')
        p.locator('.app-header [data-page="messages"]:visible').first.click()
        p.locator('.conversation-row').first.click()
        p.locator('#message-text').fill('Незавершённое сообщение')
        drive(p,'download',received=32*1024**2,total=total)
        wait(p,"document.querySelector('#update-inline-meter').getAttribute('aria-valuenow')==='50'")
        assert p.locator('#update-waiting').is_visible() and p.locator('#update-dialog').is_hidden()
        assert p.locator('#message-text').evaluate("e=>document.activeElement===e")
        assert p.locator('#message-text').input_value()=='Незавершённое сообщение' and p.evaluate('stats.installs')==0
        if out: p.screenshot(path=str(out/'plum-background-1896x1026.png'))
        c.close();seen.append('nonblocking background readout, draft and focus preserved')
        browser.close()
    assert not errs and not network,(errs,network)
    print(json.dumps({'passed':seen,'errors':errs,'externalRequests':network},ensure_ascii=False,indent=2))


if __name__=='__main__':
    a=argparse.ArgumentParser(description=__doc__);a.add_argument('--out',type=Path);run(a.parse_args().out)
