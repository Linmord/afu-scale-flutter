#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 mock GitHub Gist：模拟 api.github.com/gists/{id} 的 GET 与 PATCH。
存储文件由 --store 指定（JSON：{"content": "..."}）。仅用于离线联调 gist_pull.py。
"""
import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer

GIST_FILE = 'records.json'          # 与 gist_pull.py / App 端一致


class Handler(BaseHTTPRequestHandler):
    store = {'content': ''}

    def log_message(self, fmt, *args):  # 静默
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        m = re.match(r'^/gists/([0-9a-zA-Z_]+)$', self.path.split('?')[0])
        if not m:
            self._send(404, {'message': 'Not Found'})
            return
        self._send(200, {
            'files': {GIST_FILE: {'content': Handler.store['content']}},
        })

    def do_PATCH(self):
        m = re.match(r'^/gists/([0-9a-zA-Z_]+)$', self.path.split('?')[0])
        if not m:
            self._send(404, {'message': 'Not Found'})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
            new = body['files'][GIST_FILE]['content']
            Handler.store['content'] = new
        except Exception as e:
            self._send(400, {'message': str(e)})
            return
        self._send(200, {'files': {GIST_FILE: {'content': new}}})


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--store', default='mock_gist_store.json')
    args = ap.parse_args()
    try:
        Handler.store['content'] = json.load(open(args.store, encoding='utf-8'))['content']
    except Exception:
        Handler.store['content'] = ''
    HTTPServer(('127.0.0.1', args.port), Handler).serve_forever()
