"""Hermetic rules, scheduling, persistence and resource regression tests."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.douyin_rules import RuleError, normalize_rules, select_items
from backend.douyin_queue import DownloadQueue, ProfileRunner, JobContext, Interrupted, stream_transfer

NOW = 1800000000


def post(number, age=1, likes=1, collect=1, play=0, image=False):
    item = {"aweme_id": str(number), "desc": f"作品 {number}", "create_time": NOW - age * 86400,
            "statistics": {"digg_count": likes, "collect_count": collect, "play_count": play},
            "author": {"nickname": "同名作者"}, "video": {"play_addr": {"url_list": [f"https://fixture.invalid/{number}.mp4"]}}}
    if image:
        item["images"] = [{"url_list": ["https://fixture.invalid/1.jpeg"]}]
    return item


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError("condition did not become true")


def test_time_before_rank_type_threshold_and_count():
    rules = normalize_rules({"days": 30, "sort": "likes", "limit": 2, "images": False, "thresholds": {"collect": 5}}, NOW)
    chosen, coverage = select_items([post(1, 60, 9999, 100), post(2, 5, 200, 6), post(3, 1, 300, 8, image=True), post(4, 2, 150, 9), post(5, 1, 999, 1), post(2, 5, 200, 6)], rules)
    assert [p["aweme_id"] for p in chosen] == ["2", "4"]
    assert coverage["likes"] == {"available": 3, "total": 3}


def test_custom_end_is_exclusive_and_start_inclusive():
    rules = normalize_rules({"start_date": "2020-01-01", "end_date": "2020-01-02"}, NOW)
    first, last = rules["after"], rules["before"]
    items = [dict(post(1), create_time=first), dict(post(2), create_time=last - 1), dict(post(3), create_time=last)]
    chosen, _ = select_items(items, rules)
    assert [p["aweme_id"] for p in chosen] == ["2", "1"]


def test_pinned_order_does_not_define_latest():
    chosen, _ = select_items([post(1, 50), post(2, 1), post(3, 2)], normalize_rules({"limit": 2}, NOW))
    assert [p["aweme_id"] for p in chosen] == ["2", "3"]


def test_missing_and_placeholder_metrics_block_ranking():
    missing = post(2)
    del missing["statistics"]["digg_count"]
    with pytest.raises(RuleError, match="1/2"):
        select_items([post(1), missing], normalize_rules({"sort": "likes"}, NOW))
    with pytest.raises(RuleError, match="播放"):
        select_items([post(1, play=0)], normalize_rules({"sort": "play"}, NOW))
    with pytest.raises(RuleError, match="收藏"):
        select_items([post(1, collect=0)], normalize_rules({"sort": "collect"}, NOW))
    # Real, explicit zero likes is not missing.
    assert len(select_items([post(1, likes=0)], normalize_rules({"sort": "likes"}, NOW))[0]) == 1
    assert select_items([post(1, play=8), post(2, play=9)], normalize_rules({"sort": "play", "limit": 1}, NOW))[0][0]["aweme_id"] == "2"


def test_only_text_includes_video_and_images():
    rules = normalize_rules({"videos": False, "images": False, "text": True}, NOW)
    assert len(select_items([post(1), post(2, image=True)], rules)[0]) == 2


@pytest.mark.parametrize('raw', [{"limit": 0}, {"limit": -2}, {"limit": True}, {"limit": 1.5}, {"days": 12}, {"start_date": "2020-01-03", "end_date": "2020-01-02"}, {"videos": False, "images": False, "text": False}, {"thresholds": {"likes": -1}}, {"sort": "magic"}, []])
def test_invalid_rules(raw):
    with pytest.raises(RuleError):
        normalize_rules(raw, NOW)


def test_parallel_five_serial_one_and_author_isolation(tmp_path):
    release = threading.Event()
    active, maxima = set(), []
    lock = threading.Lock()
    def runner(ctx):
        uid = ctx.job["sec_uid"]
        with lock:
            assert uid not in active
            active.add(uid); maxima.append(len(active))
        try:
            ctx.update(status="downloading", total=1)
            while not release.is_set():
                ctx.wait(.02)
            ctx.update(completed=1)
        finally:
            with lock: active.remove(uid)
    queue = DownloadQueue(tmp_path, runner)
    try:
        queue.enqueue([{"sec_uid":f"author_{i}"} for i in range(6)])
        wait_until(lambda: len(active) == 5)
        assert sum(j["status"] == "queued" for j in queue.snapshot()["jobs"]) == 1
        queue.enqueue([{"sec_uid":"author_0"}], {"limit":10})
        queue.set_mode("serial")
        wait_until(lambda: len(active) == 1 and len(queue.running) == 1)
        assert len(queue.running) == 1
        queue.set_mode("parallel")
        wait_until(lambda: len(active) == 5)
        release.set()
        wait_until(lambda: len(queue.running) == 0 and all(j["status"] == "completed" for j in queue.snapshot()["jobs"]))
        assert max(maxima) == 5
    finally:
        release.set();queue.close()


def test_pause_cancel_independent_and_restart_safe(tmp_path):
    release = threading.Event()
    def runner(ctx):
        ctx.update(status="downloading",total=1)
        while not release.is_set(): ctx.wait(.02)
        ctx.update(completed=1)
    queue = DownloadQueue(tmp_path, runner)
    ids = queue.enqueue([{"sec_uid":"author_a"},{"sec_uid":"author_b"}])["added"]
    try:
        wait_until(lambda: len(queue.running)==2)
        queue.control(ids[0], "pause")
        wait_until(lambda: queue.jobs[ids[0]]["status"] == "paused")
        assert ids[1] in queue.running
        queue.control(ids[1], "cancel")
        wait_until(lambda: queue.jobs[ids[1]]["status"] == "cancelled")
        queue.control(ids[0], "resume")
        wait_until(lambda: ids[0] in queue.running)
    finally:
        queue.close()
    restored = DownloadQueue(tmp_path, runner, autostart=False)
    assert restored.jobs[ids[0]]["status"] == "paused"
    assert restored.jobs[ids[1]]["status"] == "cancelled"
    assert "重启" in restored.jobs[ids[0]]["message"]


def test_pause_racing_network_exception_cannot_stick(tmp_path):
    entered, fail = threading.Event(), threading.Event()
    def runner(ctx):
        entered.set();fail.wait(3);raise OSError('network error')
    queue=DownloadQueue(tmp_path,runner)
    job_id=queue.enqueue([{"sec_uid":"author_a"}])["added"][0]
    try:
        assert entered.wait(2)
        queue.control(job_id,"pause");fail.set()
        wait_until(lambda: not queue.running)
        assert queue.jobs[job_id]["status"] == "paused"
    finally:fail.set();queue.close()


def test_duplicate_enqueue_immutable_rules_and_delta(tmp_path):
    queue=DownloadQueue(tmp_path,lambda ctx:None,autostart=False)
    first=queue.enqueue([{"sec_uid":"author_a"}],{"days":30})
    second=queue.enqueue([{"sec_uid":"author_a"}],{"days":30})
    assert not second["added"] and second["existing"]==first["added"]
    snapshot=queue.snapshot()
    assert queue.snapshot(snapshot["revision"])["jobs"] == []
    queue.control(first["added"][0],"pause")
    assert queue.snapshot(snapshot["revision"])["jobs"][0]["status"] == "paused"


class Client:
    def __init__(self, pages):
        self.pages=pages;self.calls=[];self.session=SimpleNamespace(close=lambda:None)
    def get_user_detail(self, uid):return {"user":{"nickname":"同名作者","signature":"博主简介","aweme_count":len(self.pages)}}
    def get_user_videos(self, uid, cursor):
        self.calls.append(cursor)
        return self.pages[cursor]


def simple_parse(item):
    return {"type":"image" if item.get('images') else "video","aweme_id":item['aweme_id'],"title":item['desc'],
            "urls":["image-url"] if item.get('images') else item['video']['play_addr']['url_list'],
            "live_photo_urls":item.get('live_photo_urls',[]),"music_url":""}


def profile_queue(tmp_path, client, transfer, rules=None, parse_media=simple_parse):
    runner=ProfileRunner(tmp_path/'downloads',lambda:client,parse_media,lambda text,max_length=80:text[:max_length],transfer,rate_seconds=0,text_enabled=lambda:True)
    queue=DownloadQueue(tmp_path/'state',runner,autostart=False)
    job_id=queue.enqueue([{"sec_uid":"author_a"}],rules)["added"][0]
    queue.jobs[job_id]["rules"]=normalize_rules(rules,NOW)
    return queue,job_id


def test_all_posts_beyond_ten_pages_text_only(tmp_path):
    pages={i:([post(i+1)],i+1,i<11) for i in range(12)}
    client=Client(pages)
    queue,job=profile_queue(tmp_path,client,lambda *args:pytest.fail('text-only must not transfer media'),{'videos':False,'images':False,'text':True})
    queue._run(job)
    assert queue.jobs[job]['status']=='completed' and queue.jobs[job]['completed']==12
    assert len(client.calls)==12
    path=Path(queue.jobs[job]['save_path'])
    assert len(list(path.glob('*.txt')))==13
    assert '博主简介' in next(path.glob('博主资料_*.txt')).read_text()


@pytest.mark.parametrize('pages',[{0:([post(1)],0,True)},{0:([post(1)],1,True),1:([],2,True)}])
def test_incomplete_pagination_never_downloads(tmp_path,pages):
    queue,job=profile_queue(tmp_path,Client(pages),lambda *args:pytest.fail('incomplete scan must not transfer'))
    queue._run(job)
    assert queue.jobs[job]['status']=='needs_attention'
    assert not (tmp_path/'downloads').exists()


def test_existing_media_does_not_block_text_or_live_companion(tmp_path):
    item=post(1,image=True);item['live_photo_urls']=['live-url']
    calls=[]
    def transfer(url,path,ctx):calls.append(url);path.write_bytes(b'complete')
    queue,job=profile_queue(tmp_path,Client({0:([item],0,False)}),transfer,{'text':True})
    queue._run(job)
    assert calls==['image-url','live-url']
    target=Path(queue.jobs[job]['save_path']);image_folder=next(p for p in target.iterdir() if p.is_dir())
    (image_folder/'1_live.mp4').unlink()
    (image_folder/'文案.txt').unlink()
    calls.clear();queue.control(job,'retry') if queue.jobs[job]['status']=='failed' else None
    queue._run(job)
    assert calls==['live-url'] and (image_folder/'文案.txt').exists()
    # Truncation is detected using the recorded completed byte count.
    (image_folder/'1.jpeg').write_bytes(b'x');calls.clear();queue._run(job)
    assert calls==['image-url']


def test_refresh_expired_manifest_preserves_selected_id(tmp_path):
    item=post(1);client=Client({0:([item],0,False)})
    fresh=copy.deepcopy(item);fresh['video']['play_addr']['url_list']=['fresh-url']
    client.get_video_detail=lambda item_id:fresh
    calls=[]
    def transfer(url,path,ctx):
        calls.append(url)
        if url!='fresh-url':raise OSError('HTTP 403')
        path.write_bytes(b'complete')
    queue,job=profile_queue(tmp_path,client,transfer,{'text':False})
    queue._run(job)
    assert queue.jobs[job]['status']=='completed'
    assert len(calls)==2 and calls[-1]=='fresh-url'
    manifest=json.loads((queue.directory/'manifests'/f'{job}.json').read_text())
    assert manifest['items'][0]['id']=='1' and manifest['items'][0]['media']['urls']==['fresh-url']


@pytest.mark.parametrize('images',[None,[{'url_list':['image-url']},{}],[{'url_list':['image-url'],'video':{'play_addr':{'url_list':[]}}}]])
def test_incomplete_image_components_refresh_once_then_fail(tmp_path,monkeypatch,images):
    monkeypatch.setenv('WECHAT_MP_TOOLS_DATA_ROOT',str(tmp_path))
    from backend.douyin import DouyinClient
    item=post(1);item.pop('video');item['aweme_type']=68
    if images is not None:item['images']=images
    client=Client({0:([item],0,False)});refreshes=[]
    def refresh(item_id):refreshes.append(item_id);return copy.deepcopy(item)
    client.get_video_detail=refresh
    queue,job=profile_queue(tmp_path,client,lambda *args:pytest.fail('incomplete resources must not transfer'),
                            {'videos':False,'images':True,'text':False},DouyinClient.parse_media_info)
    queue._run(job)
    result=queue.jobs[job]
    assert result['status']=='partial_failed' and result['completed']==result['skipped']==0 and result['failed']==1
    assert refreshes==['1']


def test_image_detail_repairs_missing_components_without_index_shift(tmp_path,monkeypatch):
    monkeypatch.setenv('WECHAT_MP_TOOLS_DATA_ROOT',str(tmp_path))
    from backend.douyin import DouyinClient
    item=post(1);item['images']=[{'url_list':['image-one']},{'video':{}}]
    repaired=copy.deepcopy(item)
    repaired['images'][1]={'url_list':['image-two'],'video':{'play_addr':{'url_list':['live-two']}}}
    client=Client({0:([item],0,False)});client.get_video_detail=lambda item_id:repaired
    calls=[]
    def transfer(url,path,ctx):calls.append((url,path.name));path.write_bytes(b'complete')
    queue,job=profile_queue(tmp_path,client,transfer,{'videos':False,'images':True,'text':False},DouyinClient.parse_media_info)
    queue._run(job)
    assert queue.jobs[job]['status']=='completed'
    assert calls==[('image-one','1.jpeg'),('image-two','2.jpeg'),('live-two','2_live.mp4')]


def test_text_only_does_not_require_media_parser_or_resources(tmp_path):
    item=post(1);item.pop('video');item['aweme_type']=68
    queue,job=profile_queue(tmp_path,Client({0:([item],0,False)}),lambda *args:pytest.fail('text-only transfer'),
                            {'videos':False,'images':False,'text':True},lambda item:pytest.fail('text-only media parser'))
    queue._run(job)
    assert queue.jobs[job]['status']=='completed' and queue.jobs[job]['completed']==1
    assert len(list(Path(queue.jobs[job]['save_path']).glob('*.txt')))==2


@pytest.mark.parametrize('text',[False,True])
def test_author_and_post_renames_reuse_identity_and_resources(tmp_path,text):
    item=post(1);client=Client({0:([item],0,False)})
    profile={'nickname':'原昵称','signature':'简介'}
    client.get_user_detail=lambda uid:{'user':profile}
    calls=[]
    def transfer(url,path,ctx):calls.append(url);path.write_bytes(b'complete')
    rules={'images':False,'text':text,'use_folders':True}
    queue,job=profile_queue(tmp_path,client,transfer,rules)
    queue._run(job)
    first_path=queue.jobs[job]['save_path']
    for title,nickname in [('修改作品标题','原昵称'),('再次修改标题','新昵称')]:
        item['desc']=title;profile['nickname']=nickname
        new_job=queue.enqueue([{'sec_uid':'author_a'}],rules)['added'][0]
        queue.jobs[new_job]['rules']=normalize_rules(rules,NOW)
        queue._run(new_job)
        assert queue.jobs[new_job]['status']=='completed'
        assert queue.jobs[new_job]['save_path']==first_path
        if not text:assert queue.jobs[new_job]['skipped']==1
    assert len(calls)==1 and len(list(Path(first_path).glob('*.mp4')))==1
    assert len(list((tmp_path/'downloads').iterdir()))==1
    if text:
        captions=[p for p in Path(first_path).glob('*.txt') if not p.name.startswith('博主资料_')]
        assert len(captions)==1 and '再次修改标题' in captions[0].read_text()
        assert '新昵称' in next(Path(first_path).glob('博主资料_*.txt')).read_text()


def test_legacy_reuse_matches_unique_id_not_author_name(tmp_path):
    legacy=tmp_path/'downloads'/'同名作者';legacy.mkdir(parents=True)
    existing=legacy/'1_旧标题.mp4';existing.write_bytes(b'complete')
    (legacy/'999_另一个同名作者.mp4').write_bytes(b'other')
    calls=[]
    def transfer(url,path,ctx):calls.append(url);path.write_bytes(b'new')
    queue,job=profile_queue(tmp_path,Client({0:([post(1),post(2)],0,False)}),transfer,{'text':False})
    queue._run(job)
    assert len(calls)==1 and '/2.mp4' in calls[0]
    target=Path(queue.jobs[job]['save_path'])
    assert existing.read_bytes()==b'complete'
    assert not any(p.name.startswith('1_') for p in target.glob('*.mp4')), 'legacy media stays in its original folder'
    assert existing.exists() and queue.jobs[job]['skipped']==1


class Response:
    def __init__(self,status,headers,chunks):self.status_code=status;self.headers=headers;self.chunks=chunks
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def raise_for_status(self):
        if self.status_code>=400:raise OSError(f'HTTP {self.status_code}')
    def iter_content(self,chunk_size):yield from self.chunks


class TransferContext:
    def checkpoint(self):pass
    def wait(self,seconds):pass


def test_transfer_range_validation_and_atomic_completion(tmp_path):
    path=tmp_path/'video.mp4';partial=tmp_path/'video.mp4.part';partial.write_bytes(b'abc')
    received=[]
    def get(url,**kwargs):
        received.append(kwargs['headers'])
        return Response(206,{'Content-Range':'bytes 3-5/6','Content-Length':'3'},[b'def'])
    stream_transfer('url',path,TransferContext(),get=get,proxies={},headers={})
    assert path.read_bytes()==b'abcdef' and not partial.exists()
    assert received[0]['Range']=='bytes=3-'


def test_incomplete_transfer_never_creates_final_file(tmp_path):
    path=tmp_path/'video.mp4'
    with pytest.raises(OSError):
        stream_transfer('url',path,TransferContext(),get=lambda *a,**kw:Response(200,{'Content-Length':'100'},[b'short']),proxies={},headers={})
    assert not path.exists() and (tmp_path/'video.mp4.part').exists()


def test_pause_mid_transfer_preserves_partial(tmp_path):
    class Pause(TransferContext):
        count=0
        def checkpoint(self):
            self.count+=1
            if self.count==3:raise Interrupted('paused')
    path=tmp_path/'video.mp4'
    with pytest.raises(Interrupted):
        stream_transfer('url',path,Pause(),get=lambda *a,**kw:Response(200,{'Content-Length':'6'},[b'abc',b'def']),proxies={},headers={})
    assert not path.exists() and (tmp_path/'video.mp4.part').read_bytes()==b'abc'


def test_runtime_override_is_absolute_and_keeps_resources(tmp_path):
    repo=Path(__file__).resolve().parents[1]
    code='from backend.runtime import app_dir,resource_dir,log_file;from backend.config import DATA_DIR,SCRIPT_DIR;print(app_dir());print(resource_dir());print(log_file());print(DATA_DIR);print(SCRIPT_DIR)'
    env={**os.environ,'WECHAT_MP_TOOLS_DATA_ROOT':str(tmp_path)}
    lines=subprocess.check_output([sys.executable,'-c',code],cwd=repo,env=env,text=True).splitlines()
    assert lines==[str(tmp_path),str(repo),str(tmp_path/'wechat_mp_tools.log'),str(tmp_path/'data'),str(tmp_path)]
    env['WECHAT_MP_TOOLS_DATA_ROOT']='relative/path'
    result=subprocess.run([sys.executable,'-c',code],cwd=repo,env=env,capture_output=True,text=True)
    assert result.returncode and 'must be an absolute path' in result.stderr


def test_client_rejects_missing_page_fields(tmp_path,monkeypatch):
    monkeypatch.setenv('WECHAT_MP_TOOLS_DATA_ROOT',str(tmp_path))
    from backend import douyin
    client=object.__new__(douyin.DouyinClient);client.session=SimpleNamespace(headers={})
    for data in ({'status_code':0},{'status_code':0,'aweme_list':[]},{'status_code':0,'aweme_list':[],'has_more':2}):
        client.api_get=lambda *a,**kw:data
        with pytest.raises(RuleError):client.get_user_videos('author_a')
    client.api_get=lambda *a,**kw:{'status_code':0,'aweme_list':[],'has_more':0}
    assert client.get_user_videos('author_a')==([],0,False)


def test_legacy_guard_and_enqueue_during_legacy(tmp_path,monkeypatch):
    monkeypatch.setenv('WECHAT_MP_TOOLS_DATA_ROOT',str(tmp_path))
    from backend import douyin
    from flask import Flask
    queue=DownloadQueue(tmp_path/'queue',lambda ctx:None,autostart=False)
    monkeypatch.setattr(douyin,'_queue_instance',queue)
    app=Flask(__name__);app.register_blueprint(douyin.douyin_bp);http=app.test_client()
    response=http.post('/api/douyin/queue',json={'authors':[{'sec_uid':'author_a'}]})
    job=response.json['added'][0];queue.running[job]=object()
    assert http.post('/api/douyin/download-single',json={'url':'https://example.invalid'}).status_code==409
    queue.running.clear()
    monkeypatch.setitem(douyin._task_state,'status','running')
    assert http.post('/api/douyin/download-user',json={'sec_uid':'author_b','types':['post']}).status_code==200
    assert http.delete('/api/douyin/history').status_code==409


def test_queue_routes_reject_non_object_json(tmp_path,monkeypatch):
    monkeypatch.setenv('WECHAT_MP_TOOLS_DATA_ROOT',str(tmp_path))
    from backend import douyin
    from flask import Flask
    queue=DownloadQueue(tmp_path/'queue',lambda ctx:None,autostart=False)
    monkeypatch.setattr(douyin,'_queue_instance',queue)
    app=Flask(__name__);app.register_blueprint(douyin.douyin_bp);http=app.test_client()
    for endpoint in ('queue','queue/mode','download-user','download-profile'):
        for body in ([],['post'],'invalid',False):
            response=http.post('/api/douyin/'+endpoint,json=body)
            assert response.status_code==400
            assert response.json['error']=='请求格式错误'
    assert not queue.jobs
