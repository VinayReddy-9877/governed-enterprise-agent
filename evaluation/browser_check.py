import os, subprocess, sys, tempfile, time
import httpx
from playwright.sync_api import sync_playwright
with tempfile.TemporaryDirectory() as state:
    env = {**os.environ, 'OPS_STATE': state, 'OPS_DEMO': '1'}
    port = 8765
    p = subprocess.Popen(
        [
            sys.executable,
            '-m',
            'uvicorn',
            'ops_agent.api:app',
            '--host',
            '127.0.0.1',
            '--port',
            str(port)
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )
    try:
        url = f'http://127.0.0.1:{port}'
        for _ in range(100):
            try:
                if httpx.get(url + '/health', timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError('Server startup failed')
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv('CHROMIUM_PATH') or None,
                headless=True,
                args=['--no-sandbox']
            )
            page = browser.new_page(viewport={'width': 1440, 'height': 1050})
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            def local_fetch(path, options):
                response = httpx.request(
                    options.get('method', 'GET'),
                    url + path,
                    headers=options.get('headers', {}),
                    content=options.get('body'),
                    timeout=10
                )
                return {'ok': response.is_success, 'body': response.json()}
            page.expose_function('localFetch', local_fetch)
            html = httpx.get(url).text
            bridge = '<script>window.fetch=async(path,options)=>{const r=await window.localFetch(path,options);return {ok:r.ok,json:async()=>r.body}};</script>'
            if os.getenv('OPS_BROWSER_BRIDGE') == '1':
                page.set_content(html.replace('<script>', bridge + '<script>', 1))
            else:
                page.goto(url)
            page.locator('#token').fill('demo-north-alex')
            page.locator('#connect').click()
            page.wait_for_function("document.querySelector('#identity').textContent.includes('north / alex')")
            page.locator('#request').fill('expense policy')
            page.locator('#submit').click()
            page.wait_for_function("document.querySelector('#result').textContent.includes('30 days')")
            page.locator('#request').fill('request access to analytics')
            page.locator('#submit').click()
            page.wait_for_function("document.querySelector('#result').textContent.includes('waiting_approval')")
            page.locator('#token').fill('demo-north-morgan')
            page.locator('#connect').click()
            page.wait_for_function("document.querySelector('#identity').textContent.includes('north / morgan')")
            page.get_by_role('button', name='Approve', exact=True).click()
            page.wait_for_function("document.querySelector('#result').textContent.includes('approved')")
            page.locator('#verify').click()
            page.wait_for_function("document.querySelector('#controls').textContent.includes('true')")
            page.screenshot(path='docs/console.png', full_page=True)
            page.locator('#token').fill('demo-north-alex')
            page.locator('#connect').click()
            page.wait_for_function("document.querySelector('#identity').textContent.includes('north / alex')")
            page.wait_for_function("document.querySelector('#tasks').textContent.includes('resolved')")
            page.locator('#tasks tr').filter(has_text='request access to analytics').get_by_role('button', name='Inspect').click()
            page.wait_for_function("document.querySelector('#trace').textContent.includes('grant_saved')")
            page.locator('#token').fill('demo-south-alex')
            page.locator('#connect').click()
            page.wait_for_function("document.querySelector('#identity').textContent.includes('south / alex')")
            page.wait_for_function("document.querySelector('#tasks').textContent.trim()==='' && document.querySelector('#trace').textContent.trim()===''")
            assert not errors, errors
            browser.close()
            print('Browser smoke passed: employee login, cited answer, access request, manager approval, audit verification, trace and tenant switch. No page errors.')
    finally:
        p.terminate()
        p.wait(timeout=15)
