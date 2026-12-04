"""Real browser smoke. Point at a local headless Chrome/Edge debugging endpoint.

No fake AI responses: --live uses real providers and consumes their quota.
The normal check only loads the UI and the deliberately flawed sample input.
"""
import argparse
import base64
import json
from pathlib import Path
import time
from urllib.request import urlopen
from websockets.sync.client import connect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    parser.add_argument('--debug-url', default='http://127.0.0.1:9223')
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--screenshot', type=Path)
    args = parser.parse_args()
    with urlopen(args.debug_url.rstrip('/') + '/json', timeout=10) as response:
        pages = json.load(response)
    page = next(p for p in pages if p['type'] == 'page')
    with connect(page['webSocketDebuggerUrl'], max_size=10000000) as ws:
        counter = 0

        def call(method, params=None):
            nonlocal counter
            counter += 1
            request_id = counter
            ws.send(json.dumps({'id': request_id, 'method': method, 'params': params or {}}))
            while True:
                value = json.loads(ws.recv(timeout=30))
                if value.get('id') == request_id:
                    if 'error' in value:
                        raise RuntimeError(value['error'])
                    return value.get('result', {})

        def evaluate(expression):
            result = call('Runtime.evaluate', {'expression': expression, 'returnByValue': True, 'awaitPromise': True})
            if 'exceptionDetails' in result:
                raise RuntimeError(result['exceptionDetails'])
            return result.get('result', {}).get('value')

        call('Page.enable')
        call('Runtime.enable')
        call('Emulation.setDeviceMetricsOverride', {'width': 1500, 'height': 1050, 'deviceScaleFactor': 1, 'mobile': False})
        call('Page.navigate', {'url': args.url.rstrip('/') + '/demo/'})
        for _ in range(80):
            if evaluate("document.readyState==='complete' && !!document.getElementById('example')"):
                break
            time.sleep(.25)
        evaluate("window.demoErrors=[];window.addEventListener('error',e=>window.demoErrors.push(e.message));document.getElementById('example').click()")
        assert evaluate("document.getElementById('raw-text').value.includes('2015') && document.getElementById('raw-text').value.includes('2012')"), evaluate('window.demoErrors')
        assert evaluate('window.demoErrors.length') == 0
        # Layout must remain usable without horizontal scrolling on a phone.
        call('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
        assert evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile layout overflows'
        call('Emulation.setDeviceMetricsOverride', {'width': 1500, 'height': 1050, 'deviceScaleFactor': 1, 'mobile': False})
        if args.screenshot:
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            shot = call('Page.captureScreenshot', {'format': 'png', 'captureBeyondViewport': False})
            args.screenshot.write_bytes(base64.b64decode(shot['data']))
        print('Browser: sample input, JavaScript execution and responsive layout passed', flush=True)
        if not args.live:
            return
        evaluate("document.getElementById('analyse').click()")
        previous = ''
        deadline = time.monotonic() + 370
        while time.monotonic() < deadline:
            progress = evaluate("document.getElementById('progress').textContent")
            if progress != previous:
                print('Browser:', progress, flush=True)
                previous = progress
            if not evaluate("document.getElementById('error').hidden"):
                raise RuntimeError(evaluate("document.getElementById('error').textContent"))
            if not evaluate("document.body.classList.contains('busy')"):
                assert evaluate("document.querySelectorAll('#claims .claim').length") > 0
                print('Browser analysis passed:', evaluate("document.getElementById('coverage').textContent"), flush=True)
                return
            time.sleep(2)
        raise TimeoutError('Browser analysis did not complete')


if __name__ == '__main__':
    main()
