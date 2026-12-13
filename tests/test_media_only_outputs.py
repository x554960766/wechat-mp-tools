"""Exercise actual download writers against a local HTTP server, never accounts."""
from concurrent.futures import ThreadPoolExecutor
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from types import SimpleNamespace
from urllib.request import urlopen

import pytest

from backend import config, media_output
from backend.douyin_locations import lookup_locations


@pytest.fixture
def source():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            content=b"local-media-fixture:"+self.path.encode()
            self.send_response(200);self.send_header("Content-Length",str(len(content)));self.end_headers();self.wfile.write(content)
        def log_message(self,*args): pass
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown();server.server_close();thread.join()


@pytest.fixture
def settings(monkeypatch,tmp_path):
    data={"download_dir":str(tmp_path/"downloads"), "save_media_text":False,
          "bili_download_subtitle":True,"bili_download_danmaku":True}
    monkeypatch.setattr(config,"get_settings",lambda:data)
    return data


def test_no_legacy_default_opt_in(settings,tmp_path):
    settings.pop("save_media_text")
    assert media_output.write_caption(tmp_path/"text.txt","caption")==0
    assert not list(tmp_path.iterdir())
    settings["save_media_text"]=True
    media_output.write_caption(tmp_path/"text.txt","caption")
    assert (tmp_path/"text.txt").read_text()=="caption"


def test_unicode_filename_bound_and_atomic_reservations(tmp_path):
    name=media_output.media_stem("7300000000000000001","../标题"*100)
    assert len(name.encode())<=220 and "/" not in name and name.startswith("7300000000000000001_")
    with ThreadPoolExecutor(max_workers=8) as pool:
        paths=list(pool.map(lambda _:media_output.reserve_filename(tmp_path/"same.mp4"),range(20)))
    assert len(set(paths))==20 and all(p.exists() for p in paths)


@pytest.mark.parametrize("folders",[False,True])
@pytest.mark.parametrize("is_video",[True,False])
def test_xhs_real_writer_media_only_and_unique_ids(monkeypatch,tmp_path,source,settings,is_video,folders):
    settings["media_use_folders"]=folders
    from backend import xiaohongshu as xhs
    root=tmp_path/"xhs";history=tmp_path/"history.json"
    monkeypatch.setattr(xhs,"XHS_DIR",root);monkeypatch.setattr(xhs,"XHS_HISTORY_FILE",history)
    monkeypatch.setattr(xhs,"get_settings",lambda:settings);monkeypatch.setattr(xhs,"get_proxies_dict",lambda:{})
    monkeypatch.setattr(xhs,"lognormal_sleep",lambda **_:None);monkeypatch.setattr(xhs.time,"sleep",lambda _:None)
    cls=xhs.XhsClient;client=object.__new__(cls)
    client.get_headers=lambda:{};client.extract_note_id=lambda u:u
    client.get_note_detail=lambda note_id:dict(note_id=note_id,title="同名标题",desc="文案",author={"nickname":"测试作者"},publish_time="2026-11-15 12:00:00",type="视频" if is_video else "图文",video=source+"/video" if is_video else None,images=[] if is_video else [source+"/image1",source+"/image2"],lives=[] if is_video else [source+"/live1",None])
    monkeypatch.setattr(xhs,"XhsClient",lambda:client)
    xhs._download_tasks["test"]={"status":"running","completed":0,"failed":0,"skipped":0,"results":[]}
    xhs._do_xhs_download_thread("test",["noteA","noteB"],"")
    assert xhs._download_tasks["test"]["completed"]==2
    rows=json.loads(history.read_text())
    assert all(Path(r["path"]).exists() for r in rows)
    files=[p for p in root.rglob("*") if p.is_file()]
    if is_video:
        assert len(files)==2 and all(p.suffix==".mp4" and p.parent==(root/"测试作者" if folders else root) for p in files)
        assert all(Path(r["path"]).is_file() for r in rows)
    else:
        assert len(files)==6 and all(p.suffix in (".png",".mp4") for p in files)
        assert len({p.parent for p in files})==2
        assert all(p.parent.parent==(root/"测试作者" if folders else root) for p in files)
    assert all(p.read_bytes().startswith(b"local-media-fixture:") for p in files)


@pytest.mark.parametrize("folders",[False,True])
def test_bili_multi_part_flat_no_default_sidecars(monkeypatch,tmp_path,source,settings,folders):
    settings["media_use_folders"]=folders
    from backend import bilibili as bili
    monkeypatch.setattr(bili,"get_settings",lambda:settings);monkeypatch.setattr(bili,"HISTORY_FILE",tmp_path/"history.json")
    detail={"pubdate":1794724200,"title":"同名视频","owner":{"name":"测试UP主"},"pages":[{"cid":"1","part":"甲"},{"cid":"2","part":"乙"}],"pic":source+"/poster","desc":"作品文案","subtitle":{"subtitles":[{"subtitle_url":source+"/subtitle"}]}}
    def transfer(urls,path,**kwargs):
        path.write_bytes(urlopen(urls[0]).read());return path.stat().st_size
    client=SimpleNamespace(get_video_detail=lambda *a:detail,get_playurl=lambda *a,**k:([source+"/video"],[]),download_file=transfer,session=SimpleNamespace(get=lambda *a,**k:pytest.fail("no default caption/poster/subtitle network")))
    first=bili.download_video_item(client,"BV1234567890",1,tmp_path/"media")
    second=bili.download_video_item(client,"BV1234567890",2,tmp_path/"media")
    files=list((tmp_path/"media").rglob("*"));files=[p for p in files if p.is_file()]
    assert len(files)==2 and all(p.suffix==".mp4" and p.parent==(tmp_path/"media"/"测试UP主" if folders else tmp_path/"media") for p in files)
    assert first["path"]!=second["path"]
    assert all(p.name.startswith("测试UP主_20261115143000_") for p in files)
    assert bili.download_video_item(client,"BV1234567890",1,tmp_path/"media")["skipped"]


def test_douyin_queue_private_receipt_reuse_and_location(monkeypatch,tmp_path,settings):
    from test_douyin_queue import profile_queue, Client, post
    number=7300000000000000001;calls=[]
    def transfer(url,path,ctx):calls.append(url);path.write_bytes(b"media")
    queue,job=profile_queue(tmp_path,Client({0:([post(number)],0,False)}),transfer,{"text":True})
    queue.runner.text_enabled=media_output.media_text_enabled
    queue._run(job)
    root=tmp_path/"downloads";directory=Path(queue.jobs[job]["save_path"])
    assert [p.suffix for p in directory.iterdir()]==[".mp4"]
    assert not list(root.rglob("*.json")) and not list(root.rglob("*.txt"))
    assert len(list((tmp_path/"media_receipts/douyin").glob("*.json")))==1
    assert lookup_locations([str(number)],[],root,tmp_path/"locations.json")[0][str(number)]["available"]
    calls.clear();queue._run(job);assert not calls


def test_channels_cancel_reservation_and_real_download(monkeypatch,tmp_path,source,settings):
    from backend import channels
    monkeypatch.setattr(channels,"get_settings",lambda:settings);monkeypatch.setattr(channels,"CHANNELS_HISTORY_FILE",tmp_path/"history.json")
    root=Path(settings["download_dir"])/"channels"
    event=threading.Event();event.set()
    channels._download_tasks["cancel"]={"cancel_event":event,"status":"pending"}
    channels._do_async_download_video("cancel",source+"/video","同名标题","1",None)
    assert not root.exists() or not list(root.iterdir())
    channels._do_async_download_video("missing",source+"/video","同名标题","1",None)
    assert not root.exists() or not list(root.iterdir())
    for key in ("a","b"):
        channels._download_tasks[key]={"cancel_event":threading.Event(),"status":"pending"}
        channels._do_async_download_video(key,source+"/video"+key,"同名标题","1",None)
        assert channels._download_tasks[key]["status"]=="success"
    files=list(root.iterdir());assert len(files)==2 and all(p.suffix==".mp4" and p.read_bytes().startswith(b"local-media-fixture:") for p in files)
