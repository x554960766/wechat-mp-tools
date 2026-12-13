#!/usr/bin/env python3
"""Local fixture-only UI harness; never reads login data or calls a platform.

Usage: python scripts/run_douyin_queue_qa.py --data-root /absolute/private/qa --port 5217
Uses the real front-end, real selection engine, persistence and scheduler, with
six synthetic authors and in-process fake media transfers. Stop with Ctrl-C.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace

parser = argparse.ArgumentParser()
parser.add_argument('--data-root', required=True)
parser.add_argument('--port', type=int, default=5217)
args = parser.parse_args()
root = Path(args.data_root)
if not root.is_absolute():
    parser.error('--data-root must be absolute')
os.environ['WECHAT_MP_TOOLS_DATA_ROOT'] = str(root)
repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo))
from flask import Flask, jsonify, request, send_from_directory
from backend import douyin
from backend.douyin_queue import DownloadQueue, ProfileRunner

parse_media = douyin.DouyinClient.parse_media_info
NOW = time.time()
authors = [{'sec_uid': f'qa_author_{i}', 'nickname': f'示例博主 {chr(65+i)}', 'signature': '隔离验收：示例资料，未连接真实平台', 'avatar': '', 'aweme_count': 12, 'following_count': 120, 'follower_count': 12000, 'total_favorited': 180000} for i in range(6)]


class FakeClient:
    parse_media_info = staticmethod(parse_media)
    def __init__(self):
        self.session = SimpleNamespace(close=lambda: None)
    def get_user_detail(self, uid):
        return {'status_code': 0, 'user': next((a for a in authors if a['sec_uid'] == uid), authors[0])}
    def get_user_videos(self, uid, cursor=0, count=18):
        index = int(uid.rsplit('_', 1)[-1]) if uid.startswith('qa_author_') else 0
        start = int(cursor)
        items = []
        for number in range(start, min(start+4, 12)):
            item_id = str(9000000000000000000 + index*100 + number)
            items.append({'aweme_id': item_id, 'desc': f'示例作品 {number+1} · 舞蹈记录', 'create_time': int(NOW-(number+1)*86400),
                          'statistics': {'digg_count': 10000-number*100, 'collect_count': 1000-number*10, 'play_count': 0},
                          'author': authors[index], 'video': {'play_addr': {'url_list': ['https://fixture.invalid/'+item_id]}}})
        return items, start+4, start+4 < 12
    def get_video_detail(self, item_id):
        offset = int(item_id)-9000000000000000000
        index, number = divmod(offset,100)
        return self.get_user_videos(f'qa_author_{index}', (number//4)*4)[0][number%4]
    def resolve_share_url(self, url):
        return url


def transfer(url, path, context):
    context.wait(1.4)
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(b'QA fixture - not a real media file\n')


douyin.DouyinClient = FakeClient
runner = ProfileRunner(douyin.DOUYIN_DIR, FakeClient, parse_media, douyin.clean_filename, transfer, rate_seconds=.12)
douyin._queue_instance = DownloadQueue(douyin.DATA_DIR/'douyin_queue', runner,
                                       activity_lock=douyin._download_activity_lock,
                                       external_busy=lambda: douyin._task_state['status']=='running')
app = Flask(__name__, static_folder=str(repo/'frontend'), static_url_path='')
app.register_blueprint(douyin.douyin_bp)


@app.route('/')
def index():
    html=(repo/'frontend/index.html').read_text()
    # Keep fixture UI deterministic and avoid unrelated remote font/captcha requests.
    html=re.sub(r'<script src="https://[^\"]+"[^>]*></script>', '', html)
    html=re.sub(r'<link[^>]*href="https://[^\"]+"[^>]*>', '', html)
    seed=json.dumps(authors,ensure_ascii=False)
    html=html.replace('</head>',f'''<script>
    if (!localStorage.getItem('dy_queue_qa_seeded')) {{
      localStorage.setItem('dy_favorite_authors',JSON.stringify({seed}));
      localStorage.setItem('dy_queue_qa_seeded','1');
    }}
    if(!location.hash)location.hash='#dy_user';
    </script></head>''')
    html=html.replace('<body>','<body><div style="position:fixed;right:15px;bottom:8px;z-index:20000;font:11px sans-serif;color:#8a5662;background:#fff0f4;padding:4px 8px;border-radius:6px;pointer-events:none">隔离验收 · 示例数据 · 无真实平台请求</div>')
    return html


@app.route('/api/auth/status')
@app.route('/api/xhs/auth/status')
@app.route('/api/xhs-auth/status')
@app.route('/api/bilibili/login/status')
@app.route('/api/bilibili-auth/status')
def logged_out():
    return jsonify({'logged_in':False})


@app.route('/api/douyin-auth/status')
def dy_status():
    return jsonify({'logged_in':True})


@app.route('/api/version/check')
def version():
    return jsonify({'current_version':'2.3.11-qa','has_update':False})


@app.route('/api/<path:path>',methods=['GET','POST'])
def auxiliary(path):
    return jsonify({'available':True,'logged_in':False,'events':[],'mode':'full','status':'ok','version':'qa'})


@app.route('/healthz')
def health():
    return jsonify({'status':'ok','mode':'fixture','data_root':str(root)})


if __name__ == '__main__':
    app.run(host='127.0.0.1',port=args.port,threaded=True,use_reloader=False)
