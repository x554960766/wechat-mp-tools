"""Local HTTP downloads → durable item lookup → constrained file-manager action."""
import json
import os
from pathlib import Path
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def local_app(tmp_path, monkeypatch):
    monkeypatch.setenv('WECHAT_MP_TOOLS_DATA_ROOT', str(tmp_path))
    from backend import douyin
    from backend import douyin_locations
    root = tmp_path / 'data/douyin_downloads'
    root.mkdir(parents=True)
    monkeypatch.setattr(douyin, 'DOUYIN_DIR', root)
    monkeypatch.setattr(douyin, 'HISTORY_FILE', tmp_path / 'data/douyin_history.json')
    monkeypatch.setattr(douyin, 'PROGRESS_FILE', tmp_path / 'data/douyin_progress.json')
    monkeypatch.setattr(douyin, '_queue_instance', None)
    monkeypatch.setattr(douyin, 'get_proxies_dict', lambda: {})
    monkeypatch.setattr(douyin, 'report_proxy_status', lambda *a, **k: None)
    douyin._task_cancel_event.clear()
    app = Flask(__name__)
    app.register_blueprint(douyin.douyin_bp)
    opened = []
    monkeypatch.setattr(douyin_locations, 'show_in_file_manager', opened.append)
    return SimpleNamespace(client=app.test_client(), douyin=douyin, root=root, opened=opened,
                           index=tmp_path / 'data/douyin_download_locations.json')


@pytest.fixture
def media_server():
    class Handler(BaseHTTPRequestHandler):
        calls = []
        def do_GET(self):
            self.calls.append(self.path)
            content = b'local-media-response-' + self.path.encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(content)))
            self.end_headers(); self.wfile.write(content)
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    yield f'http://127.0.0.1:{server.server_port}', Handler.calls
    server.shutdown(); server.server_close(); thread.join()


def lookup(app, post_id):
    response = app.client.post('/api/douyin/download-locations', json={'aweme_ids':[post_id]})
    assert response.status_code == 200
    return response.json['locations'][post_id]


def download(app, monkeypatch, media_server, post_id='7300000000000000001', image=False):
    base, _ = media_server
    media = {'aweme_id':post_id, 'title':'本地测试作品', 'nickname':'测试作者',
             'type':'image' if image else 'video',
             'urls':[base + '/1.jpeg', base + '/2.jpeg'] if image else [base + '/video.mp4']}
    class Client:
        def resolve_share_url(self, value): return f'https://www.douyin.com/video/{value}'
        @staticmethod
        def extract_aweme_id(value): return value.rsplit('/', 1)[1]
        def get_video_detail(self, *args, **kwargs): return media
        @staticmethod
        def parse_media_info(value): return value
    monkeypatch.setattr(app.douyin, 'DouyinClient', Client)
    return app.client.post('/api/douyin/download-single', json={'url':post_id})


def test_download_response_persistence_refresh_and_exact_reveal(local_app, monkeypatch, media_server):
    app = local_app; post_id = '7300000000000000001'
    response = download(app, monkeypatch, media_server)
    assert response.status_code == 200 and response.json['data']['location']['state'] == 'downloaded'
    path = next(app.root.rglob('*.mp4'))
    assert path.read_bytes() == b'local-media-response-/video.mp4'
    # New lookup reads JSON on disk, not process memory or the previous response.
    saved = json.loads(app.index.read_text())
    assert saved[post_id][0]['path'] == str(path)
    app.douyin.HISTORY_FILE.write_text('[]')  # visible history can age out
    assert lookup(app, post_id)['available']
    reveal = app.client.post('/api/douyin/reveal-download', json={'aweme_id':post_id})
    assert reveal.status_code == 200 and app.opened == [path]
    assert 'path' not in lookup(app, post_id)


def test_repeat_download_keeps_one_location_and_updates_real_file(local_app, monkeypatch, media_server):
    app = local_app
    for _ in range(2): assert download(app, monkeypatch, media_server).status_code == 200
    assert len(list(app.root.rglob('*.mp4'))) == 1
    assert len(json.loads(app.index.read_text())['7300000000000000001']) == 1
    assert media_server[1] == ['/video.mp4', '/video.mp4']


def test_album_partial_manifest_wins_over_same_path_legacy_history(local_app, monkeypatch, media_server):
    app = local_app; post_id='7300000000000000001'
    assert download(app, monkeypatch, media_server, image=True).status_code == 200
    location=lookup(app,post_id); assert location['kind']=='directory' and location['file_count']==2
    folder=next(p for p in app.root.iterdir() if p.is_dir())
    (folder/'2.jpeg').unlink()
    # The visible history does not have a files manifest; it must not replace it.
    old = json.loads(app.douyin.HISTORY_FILE.read_text()); assert 'files' not in old[0]
    state=lookup(app,post_id)
    assert state['state']=='partial' and state['file_count']==1 and state['missing_count']==1
    assert app.client.post('/api/douyin/reveal-download',json={'aweme_id':post_id}).status_code==200
    assert app.opened==[folder]
    (folder/'1.jpeg').unlink()
    assert lookup(app,post_id)['available'] is False
    assert app.client.post('/api/douyin/reveal-download',json={'aweme_id':post_id}).status_code==404


def test_missing_file_updates_status_and_does_not_open(local_app, monkeypatch, media_server):
    app=local_app
    download(app,monkeypatch,media_server)
    next(app.root.rglob('*.mp4')).unlink()
    assert lookup(app,'7300000000000000001')['state']=='missing'
    assert app.client.post('/api/douyin/reveal-download',json={'aweme_id':'7300000000000000001'}).status_code==404
    assert app.opened==[]


def test_old_history_exact_prefix_and_existing_duplicate_fallback(local_app):
    app=local_app
    older=app.root/'123456_旧标题.mp4';older.write_bytes(b'exists')
    near=app.root/'1234567_另一个作品.mp4';near.write_bytes(b'other')
    history=[{'path':str(app.root/'123456_新标题.mp4'),'type':'视频'},
             {'path':str(near),'type':'视频'}, {'path':str(older),'type':'视频'}]
    app.douyin.HISTORY_FILE.write_text(json.dumps(history))
    assert lookup(app,'123456')['name']==older.name
    assert lookup(app,'1234567')['name']==near.name
    assert lookup(app,'1234568')['state']=='not_downloaded'
    assert app.client.post('/api/douyin/reveal-download',json={'aweme_id':'123456'}).status_code==200
    assert app.opened==[older]


@pytest.mark.parametrize('bad', ['../../etc/passwd','123456;open',123456,None,'12345'])
def test_invalid_id_rejected(local_app,bad):
    assert local_app.client.post('/api/douyin/reveal-download',json={'aweme_id':bad}).status_code==400
    assert local_app.client.post('/api/douyin/download-locations',json={'aweme_ids':[bad]}).status_code==400
    assert not local_app.opened


def test_outside_path_symlink_and_client_path_are_rejected(local_app,tmp_path):
    app=local_app
    outside=tmp_path/'123456_secret.mp4';outside.write_bytes(b'private')
    link=app.root/'123456_link.mp4';link.symlink_to(outside)
    for path in [outside,link,app.root/'../123456_secret.mp4']:
        app.douyin.HISTORY_FILE.write_text(json.dumps([{'aweme_id':'123456','path':str(path),'type':'视频'}]))
        assert not lookup(app,'123456')['available']
        assert app.client.post('/api/douyin/reveal-download',json={'aweme_id':'123456'}).status_code==404
    assert app.client.post('/api/douyin/reveal-download',json={'aweme_id':'123456','path':str(outside)}).status_code==400
    assert not app.opened


def test_file_manager_arguments_never_use_shell(tmp_path,monkeypatch):
    from backend import douyin_locations as loc
    calls=[];monkeypatch.setattr(loc.sys,'platform','darwin')
    monkeypatch.setattr(loc.subprocess,'run',lambda args,**kw:calls.append((args,kw)))
    file=tmp_path/'123456_$(touch pwned).mp4';file.write_bytes(b'x')
    loc.show_in_file_manager(file);loc.show_in_file_manager(tmp_path)
    assert calls[0][0]==['open','-R',str(file)]
    assert calls[1][0]==['open',str(tmp_path)]
    assert all('shell' not in kw and kw['check'] for _,kw in calls)


def test_existing_homepage_queue_receipt_locates_video_and_album(local_app):
    app=local_app; directory=app.root/'作者__author_a';directory.mkdir()
    video=directory/'7300000000000000001_队列视频.mp4';video.write_bytes(b'video')
    album=directory/'7300000000000000002_队列图集';album.mkdir()
    (album/'1.jpeg').write_bytes(b'photo')
    receipt={video.name:{'post_id':'7300000000000000001','resource_id':'video','size':5},
             album.name+'/1.jpeg':{'post_id':'7300000000000000002','resource_id':'image:1','size':5},
             album.name+'/2.jpeg':{'post_id':'7300000000000000002','resource_id':'image:2','size':5}}
    (directory/'.下载资源记录.json').write_text(json.dumps(receipt))
    app.douyin.HISTORY_FILE.write_text(json.dumps([{'title':'作者的主页作品','type':'主页队列','path':str(directory)}]))
    assert lookup(app,'7300000000000000001')['state']=='downloaded'
    assert lookup(app,'7300000000000000002')['state']=='partial'
    assert app.client.post('/api/douyin/reveal-download',json={'aweme_id':'7300000000000000001'}).status_code==200
    assert app.opened==[video]


def test_queue_receipt_cannot_escape_author_or_download_root(local_app,tmp_path):
    app=local_app; directory=app.root/'author';directory.mkdir()
    outside=tmp_path/'secret.mp4';outside.write_bytes(b'private')
    receipt={str(outside):{'post_id':'123456','resource_id':'video','size':7},
             '../outside.mp4':{'post_id':'123456','resource_id':'video','size':7}}
    (directory/'.下载资源记录.json').write_text(json.dumps(receipt))
    assert lookup(app,'123456')['state']=='not_downloaded'
