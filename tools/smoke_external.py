from pathlib import Path
from playwright.sync_api import sync_playwright
import os
base=Path(__file__).resolve().parents[1]
with sync_playwright() as pw:
 b=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None)
 p=b.new_page()
 network=[]
 p.on('request',lambda r:network.append(r.url) if r.url.startswith(('http://','https://')) else None)
 p.add_init_script("window.externalCalls=[]; window.pywebview={api:{document_open_link: async url => {externalCalls.push(url);return {ok:true};}}}")
 p.goto((base/'web/index.html').as_uri())
 for group in ('general','academic'):
  p.locator(f'input[name=document-group][value={group}]').evaluate("(el) => {el.checked=true; el.dispatchEvent(new Event('change', {bubbles:true}));}")
  for label, url in [('Plagiat.AI','https://plagiat.ai/'),('Анти-Плагио','https://anti-plagio.ru/')]:
   card=p.locator('#document-services article').filter(has=p.get_by_text(label,exact=True))
   assert card.count()==1, (group,label,card.count())
   assert p.evaluate('externalCalls.length')==0
   card.locator('button').evaluate('el => el.click()')
   p.wait_for_function('externalCalls.length === 1')
   assert p.evaluate('externalCalls.pop()')==url
 assert not network, network
 b.close()
print('PASS: both document modes, exact links, no external traffic or file transfer')
