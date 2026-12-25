"""Optional isolated mobile browser test using installed Chromium and Playwright."""
import asyncio
import os
import shutil
import tempfile

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

from cricket import deliver
from server import create, DB


async def smoke():
    os.environ['LLM_API_KEY'] = ''
    with tempfile.TemporaryDirectory() as temp:
        async with TestServer(create(temp+'/test.db',.45)) as server, async_playwright() as pw:
            browser = await pw.chromium.launch(
                executable_path=os.getenv('CHROMIUM_PATH') or shutil.which('chromium'))
            page = await browser.new_page(viewport={'width':360,'height':800})
            page.set_default_timeout(6000)
            errors = []
            page.on('pageerror',lambda e: errors.append(str(e)))
            await page.goto(str(server.make_url('/')))
            await page.wait_for_selector('#feed .row')
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            await page.keyboard.press('Tab')
            await page.wait_for_selector('.skip:focus')
            await page.keyboard.press('Enter')
            await page.wait_for_selector('#question:focus')
            await page.focus('#account')
            await page.keyboard.press('Enter')
            await page.get_by_role('dialog',name='Sign in').wait_for()
            await page.focus('#switch')
            await page.keyboard.press('Enter')
            await page.get_by_role('dialog',name='Create account').wait_for()
            await page.fill('#auth input[type=email]','cancelled@example.org')
            await page.keyboard.press('Escape')
            await page.wait_for_selector('#account:focus')
            await page.click('#account')
            await page.get_by_role('dialog',name='Sign in').wait_for()
            assert not await page.input_value('#auth input[type=email]')
            await page.click('#switch')
            for item,value in zip(await page.locator('#auth input').all(),
                                  ['test@example.org','longpassword','Eve']):
                await item.fill(value)
            await page.click('#auth button:first-of-type')
            await page.wait_for_selector('dialog',state='hidden')
            await page.click('.choices button')
            await page.wait_for_selector('#pick:not(:empty)')
            await page.fill('#chat input','Great shot!')
            await page.click('#chat button')
            await page.wait_for_selector('#messages p')
            await page.fill('#ask input','Who is the top scorer?')
            await page.click('#ask button:last-child')
            await page.wait_for_selector('#answer:has-text("leads")')
            await page.wait_for_selector('#answer .snapshot:has-text("Delivery")')
            await page.focus('nav button[aria-controls=leaders]')
            await page.keyboard.press('Space')
            await page.wait_for_selector('#leaders:visible')
            await page.keyboard.press('Tab')
            await page.wait_for_selector('#leaders:focus')
            await page.set_viewport_size({'width':320,'height':700})
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            await page.evaluate('navigator.serviceWorker.ready.then(()=>true)')
            await page.context.set_offline(True)
            await page.reload()
            await page.wait_for_selector('#feed .row')
            await page.wait_for_selector('#connection:has-text("Offline")')
            await page.context.set_offline(False)
            await page.wait_for_selector('#connection:has-text("LIVE")')
            await page.set_viewport_size({'width':1280,'height':900})
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            assert not errors, errors
            await page.close()

            # Reproduce a restrictive reverse proxy on a separate origin.
            denied = asyncio.Event()

            @web.middleware
            async def deny_worker(request, handler):
                if request.path == '/sw.js':
                    denied.set()
                    raise web.HTTPForbidden()
                return await handler(request)

            restricted = create(temp+'/restricted.db',.45)
            restricted.middlewares.insert(0,deny_worker)
            async with TestServer(restricted) as proxy:
                page = await browser.new_page()
                page.on('pageerror',lambda e: errors.append(str(e)))
                page.set_default_timeout(6000)
                await page.goto(str(proxy.make_url('/')))
                await asyncio.wait_for(denied.wait(),5)
                await page.wait_for_selector('#offline-note:has-text("unavailable")')
                await page.wait_for_selector('#connection:has-text("LIVE")')
                await page.wait_for_selector('#feed .row:nth-child(2)')
                assert not await page.locator('#error').inner_text()
                assert await page.locator('#alerts').is_hidden()
                assert not errors, errors
                print('Worker 403 handled without an alert, live updates continue')
            restored = create(temp+'/restored.db', 0, worker=False)
            first = deliver(restored[DB], '4')
            async with TestServer(restored) as demo:
                page = await browser.new_page(service_workers='block')
                page.set_default_timeout(8000)
                page.on('pageerror',lambda e: errors.append(str(e)))
                await page.goto(str(demo.make_url('/')))
                await page.wait_for_selector('#score[data-seq="1"]')
                await page.close()
                for _ in range(300):
                    deliver(restored[DB], '1')
                page = await browser.new_page(service_workers='block')
                page.set_default_timeout(8000)
                page.on('pageerror',lambda e: errors.append(str(e)))
                await page.goto(str(demo.make_url('/')))
                await page.wait_for_selector('#connection:has-text("LIVE")')
                await page.evaluate('b => localStorage.match = JSON.stringify([b])', first)
                await page.reload()
                await page.wait_for_selector('#connection:has-text("LIVE")')
                assert await page.evaluate('JSON.parse(localStorage.match).map(b=>b.seq)') == list(range(301,265,-1))
                for value in ('broken JSON', '[]', '[{"seq":301}]'):
                    await page.evaluate('s => localStorage.match = s', value)
                    await page.reload()
                    await page.wait_for_selector('#score[data-seq="301"]')
                for seq in (301, 901):
                    stale = dict(first, seq=seq, ts=1)
                    await page.evaluate('b => localStorage.match = JSON.stringify([b])', stale)
                    await page.reload()
                    await page.wait_for_selector('#connection:has-text("LIVE")')
                    assert await page.evaluate('JSON.parse(localStorage.match).map(b=>b.seq)') == list(range(301,265,-1))
                    assert await page.locator('#feed .row').count() == 36
                deliver(restored[DB], '2')
                await page.wait_for_selector('#score[data-seq="302"]')
                assert not errors, errors
                await page.close()
                print('Long replay, corrupt cache, restored timeline and live resumption passed')
            cycle = create(temp+'/cycle.db',0)
            pending, release = asyncio.Event(), asyncio.Event()

            @web.middleware
            async def delay_answer(request, handler):
                response = await handler(request)
                if request.path.endswith('/ask') and (await request.json())['question']=='last ball':
                    pending.set()
                    await asyncio.wait_for(release.wait(), 10)
                return response

            cycle.middlewares.insert(0,delay_answer)
            for _ in range(59):
                deliver(cycle[DB],'1')
            async with TestServer(cycle) as demo:
                page = await browser.new_page(viewport={'width':360,'height':800})
                page.set_default_timeout(6000)
                await page.goto(str(demo.make_url('/')))
                await page.wait_for_selector('#innings:has-text("Cycle 1 · Innings 2/2")')
                await page.wait_for_selector('#prompt:has-text("Cycle 2 · Innings 1/2")')
                await page.fill('#question','score')
                await page.press('#question','Enter')
                await page.wait_for_selector('#answer .snapshot')
                snapshot = await page.inner_text('#answer .snapshot')
                assert snapshot == 'Australia · Cycle 1 · Innings 2/2 · Delivery 59', snapshot
                deliver(cycle[DB],'1')
                deliver(cycle[DB],'Wd')
                await page.wait_for_selector('#innings:has-text("Cycle 2 · Innings 1/2")')
                await page.wait_for_selector('#feed h3:has-text("Australia · Cycle 1 · Innings 2/2")')
                await page.wait_for_selector('#summary h2:has-text("Australia · Cycle 1 · Innings 2/2")')
                assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                assert (await page.locator('#score').inner_text()).startswith('1/0')
                assert await page.inner_text('#answer .snapshot') == snapshot
                await page.fill('#question','last ball')
                await page.press('#question','Enter')
                await asyncio.wait_for(pending.wait(), 5)
                await page.fill('#question','run rate')
                await page.press('#question','Enter')
                await page.wait_for_selector('#answer:has-text("Run rate")')
                async with page.expect_request_finished(predicate=lambda r:r.url.endswith('/ask')):
                    release.set()
                await page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))')
                assert 'Run rate' in await page.inner_text('#answer')
                assert 'Delivery 61' in await page.inner_text('#answer .snapshot')
                assert not errors, errors
                await page.close()
                print('Cycle rollover, prediction label, previous feed and summary passed')
            await browser.close()
            print('Mobile signup, pick, chat, question, offline reload and recovery passed')


if __name__ == '__main__':
    asyncio.run(smoke())
