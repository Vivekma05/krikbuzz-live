"""Optional isolated mobile browser test using installed Chromium and Playwright."""
import asyncio
import os
import shutil
import tempfile

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

from server import create


async def smoke():
    os.environ['LLM_API_KEY'] = ''
    with tempfile.TemporaryDirectory() as temp:
        async with TestServer(create(temp+'/test.db',.45)) as server, async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=shutil.which('chromium'))
            page = await browser.new_page(viewport={'width':360,'height':800})
            page.set_default_timeout(6000)
            errors = []
            page.on('pageerror',lambda e: errors.append(str(e)))
            await page.goto(str(server.make_url('/')))
            await page.wait_for_selector('#feed .row')
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            await page.click('#account')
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
            await browser.close()
            print('Mobile signup, pick, chat, question, offline reload and recovery passed')


if __name__ == '__main__':
    asyncio.run(smoke())
