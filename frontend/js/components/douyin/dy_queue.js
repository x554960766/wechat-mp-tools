/* Shared homepage rules and persistent queue UI. Downloading lives in the backend. */
const DyQueueUI = {
    jobs: new Map(), revision: 0, generation: 0, mode: 'parallel', timer: null,
    controller: null, authors: [], opener: null, logs: new Map(), submitting: false,
    escape(value) { return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); },
    async request(url, body, signal) {
        const response = await fetch('/api/douyin' + url, {method: body === undefined ? 'GET' : 'POST',
            headers: body === undefined ? {} : {'Content-Type':'application/json'}, body: body === undefined ? undefined : JSON.stringify(body), signal});
        const data = await response.json();
        if (!response.ok || data.error) throw new Error(data.error || '请求失败');
        return data;
    },
    renderPanel() {
        return `<div class="card dyq-panel" id="dyq-panel"><div class="dyq-panel-head"><h3 class="card-title">主页下载队列</h3>
        <div class="dyq-flex"><select id="dyq-queue-mode" aria-label="队列下载方式" onchange="DyQueueUI.changeMode(this.value)"><option value="parallel">同时下载 · 最多 5 位博主</option><option value="serial">依次排队 · 每次 1 位博主</option></select>
        <button class="btn btn-secondary btn-sm" onclick="DyQueueUI.controlAll('pause')">暂停全部</button><button class="btn btn-secondary btn-sm" onclick="DyQueueUI.controlAll('resume')">继续全部</button>
        <button class="btn btn-secondary btn-sm" onclick="DyQueueUI.openFolder()">打开目录</button></div></div>
        <div class="dyq-total" id="dyq-total"></div><div class="dyq-progress"><span id="dyq-overall" style="width:0"></span></div>
        <div class="dyq-error" id="dyq-error" role="status"></div><div id="dyq-list"></div>
        <div class="dyq-notice" id="dyq-notice">每位博主内部逐条下载。下载时仍可切换页面、选择更多博主和添加任务。</div></div>`;
    },
    start() {
        this.stop(); this.jobs.clear(); this.logs.clear(); this.revision = 0;
        // Router caches page DOM; reset its log contents along with the cursors.
        for (const box of document.querySelectorAll('#dyq-list .dyq-logs')) box.replaceChildren();
        const generation = this.generation;
        this.controller = new AbortController();
        const poll = async () => {
            if (generation !== this.generation || Router.currentKey !== 'dy_parse') return;
            try {
                const data = await this.request('/queue?since=' + this.revision, undefined, this.controller.signal);
                if (generation !== this.generation) return;
                this.revision = data.revision; this.mode = data.mode;
                for (const job of data.jobs) this.jobs.set(job.id, job);
                const ids = new Set(data.order);
                for (const id of this.jobs.keys()) if (!ids.has(id)) this.jobs.delete(id);
                this.updatePanel(data);
                await this.refreshOpenLogs();
            } catch (error) {
                if (error.name !== 'AbortError') {
                    const target = document.getElementById('dyq-error');
                    if (target) target.textContent = error.message + '；自动重连中，已有任务在后台继续。';
                }
            }
            if (generation === this.generation) this.timer = setTimeout(poll, document.hidden ? 4000 : 1200);
        };
        poll();
    },
    stop() { this.generation++; clearTimeout(this.timer); this.controller?.abort(); this.controller = null; },
    summary(r) {
        const time = r.days ? `最近 ${r.days} 天` : r.start_date ? `${r.start_date} 至 ${r.end_date}` : '全部时间';
        const sorts = {latest:'最新',likes:'点赞',collect:'收藏',play:'播放'};
        return `${time} · ${r.limit ? (r.sort === 'latest' ? `最新 ${r.limit} 条` : `${sorts[r.sort]}前 ${r.limit} 条`) : '全部符合条件的作品'}`;
    },
    updatePanel(data) {
        const panel = document.getElementById('dyq-panel'); if (!panel) return;
        document.getElementById('dyq-error').textContent = data.error || '';
        const mode = document.getElementById('dyq-queue-mode');
        if (mode && document.activeElement !== mode) mode.value = data.mode;
        const jobs = [...this.jobs.values()];
        const active = new Set(['collecting','ranking','downloading','pausing','cancelling']);
        const fold = document.getElementById('lw-dy-queue-fold');
        if (fold && jobs.some(j=>active.has(j.status)||j.status==='queued')) fold.open=true;
        let total = 0, complete = 0, failures = 0, unknown = 0;
        for (const j of jobs.filter(j => j.status !== 'cancelled')) {
            total += j.total || 0; complete += j.completed; failures += j.failed;
            if (j.total === null && !['failed','needs_attention'].includes(j.status)) unknown++;
        }
        document.getElementById('dyq-total').innerHTML = `<span><strong>${complete}</strong> / ${total}${unknown ? '＋统计中' : ''} 条作品</span><span>进行中 <strong>${jobs.filter(j=>active.has(j.status)).length}</strong></span><span>排队中 <strong>${jobs.filter(j=>j.status==='queued').length}</strong></span><span>失败 <strong>${failures}</strong></span>`;
        document.getElementById('dyq-overall').style.width = (total ? Math.min(100, (complete + failures) / total * 100) : 0) + '%';
        const terminal = new Set(['completed','partial_failed','failed','needs_attention','cancelled']);
        const finished = jobs.filter(j=>terminal.has(j.status)).slice(-50);
        const visible = jobs.filter(j=>!terminal.has(j.status) || finished.includes(j));
        const list = document.getElementById('dyq-list');
        if (!jobs.length) list.innerHTML = '<div class="dyq-empty">还没有主页任务。在「用户主页」选择博主，或在上方解析主页链接后添加。</div>';
        else list.querySelector('.dyq-empty')?.remove();
        const visibleIds = new Set(visible.map(j=>j.id));
        for (const row of list.querySelectorAll('.dyq-row')) if (!visibleIds.has(row.dataset.id)) row.remove();
        for (const job of visible) {
            let row = document.getElementById('dyq-job-' + job.id);
            if (!row) {
                row = document.createElement('div'); row.id = 'dyq-job-' + job.id; row.className = 'dyq-row'; row.dataset.id = job.id;
                row.innerHTML = '<div class="dyq-row-main"></div><details><summary>查看任务详情</summary><div class="dyq-logs"></div></details>';
                row.querySelector('details').addEventListener('toggle', () => { if (row.querySelector('details').open) this.fetchLogs(job.id); });
                list.appendChild(row);
            }
            if (row.dataset.revision === String(job.revision)) continue;
            row.dataset.revision = job.revision;
            const labels = {queued:'排队中',collecting:'读取作品',ranking:'统计排名',downloading:'下载中',pausing:'正在暂停',paused:'已暂停',cancelling:'正在取消',cancelled:'已取消',completed:'已完成',failed:'下载失败',partial_failed:'部分失败',needs_attention:'需要处理'};
            const kinds = [job.rules.videos?'视频':null,job.rules.images?'图片（含实况）':null,job.rules.text?'文字':null].filter(Boolean).join(' · ');
            const controls = [];
            if (['queued','collecting','ranking','downloading'].includes(job.status)) controls.push(['pause','暂停']);
            if (job.status === 'paused') controls.push(['resume','继续']);
            if (['failed','partial_failed','needs_attention','cancelled'].includes(job.status)) controls.push(['retry','重试']);
            if (!terminal.has(job.status)) controls.push(['cancel','取消']);
            if (job.save_path) controls.push(['folder','目录']);
            const percent = job.total ? Math.min(100, (job.completed + job.failed) / job.total * 100) : 0;
            row.querySelector('.dyq-row-main').innerHTML = `<div class="dyq-job-title"><div class="dyq-avatar-letter">${this.escape((job.nickname || '博').slice(0,1))}</div><div><div class="dyq-name" title="${this.escape(job.nickname)}">${this.escape(job.nickname)}</div><div class="dyq-rule">${this.escape(kinds)}</div></div></div>
            <div><div class="dyq-numbers"><span>已完成 ${job.completed}${job.skipped ? `（已有 ${job.skipped}）` : ''}</span><span>/ ${job.total ?? '—'} 条</span></div><div class="dyq-progress"><span style="width:${percent}%"></span></div><div class="dyq-rule">${this.escape(this.summary(job.rules))}</div></div>
            <div class="dyq-stage ${['failed','partial_failed','needs_attention'].includes(job.status)?'error':job.status==='completed'?'complete':''}"><strong>${labels[job.status] || job.status}</strong><div class="dyq-rule">${this.escape(job.message)}</div>${job.current_title && job.status==='downloading'?`<div class="dyq-rule">${this.escape(job.current_title)}</div>`:''}</div>
            <div class="dyq-actions">${controls.map(([action,label])=>`<button data-action="${action}">${label}</button>`).join('')}</div>`;
            for (const button of row.querySelectorAll('[data-action]')) button.onclick = () => button.dataset.action === 'folder' ? this.openFolder(job.save_path) : this.control(job.id, button.dataset.action);
        }
        document.getElementById('dyq-notice').textContent = data.legacy_busy ? '其他下载任务正在进行，主页队列会在其完成后自动开始；仍可继续添加博主。' : `${visible.length < jobs.length ? '显示全部未完成及最近 50 条已结束任务。' : ''}每位博主内部逐条下载。下载时仍可切换页面、选择更多博主和添加任务。`;
    },
    async control(id, action) {
        try { await this.request(`/queue/${id}/${action}`, {}); } catch (e) { Toast.show(e.message,'error'); }
    },
    async controlAll(action) {
        const eligible = [...this.jobs.values()].filter(j => action === 'resume' ? j.status === 'paused' : ['queued','collecting','ranking','downloading'].includes(j.status));
        for (const job of eligible) await this.control(job.id, action);
    },
    async changeMode(mode) { try { await this.request('/queue/mode', {mode}); this.mode = mode; } catch(e) { Toast.show(e.message,'error'); } },
    async openFolder(path) { try { await this.request('/open-folder', path ? {path} : {}); } catch(e) { Toast.show(e.message,'error'); } },
    async fetchLogs(id) {
        const row = document.getElementById('dyq-job-' + id);
        if (!row || !row.querySelector('details').open) return;
        const generation = this.generation;
        let state = this.logs.get(id);
        if (!state) { state = {cursor:0, busy:false}; this.logs.set(id,state); }
        if (state.busy) return; state.busy = true;
        try {
            const data = await this.request(`/queue/${id}/logs?since=${state.cursor}`, undefined, this.controller?.signal);
            if (generation !== this.generation || !row.isConnected) return;
            const box = row.querySelector('.dyq-logs');
            if (!box.children.length) box.replaceChildren();
            for (const line of data.logs) { const el = document.createElement('div'); el.textContent = `[${line.time}] ${line.text}`; box.appendChild(el); }
            while (box.children.length > 150) box.firstChild.remove();
            if (!box.children.length) box.textContent = '任务尚无日志。';
            state.cursor = data.cursor;
        } catch(e) { if(e.name !== 'AbortError' && generation === this.generation && row.isConnected) row.querySelector('.dyq-logs').textContent = e.message; }
        finally { state.busy = false; }
    },
    async refreshOpenLogs() { await Promise.all([...document.querySelectorAll('#dyq-list details[open]')].map(el=>this.fetchLogs(el.parentElement.dataset.id))); },
    async open(authors, options={}) {
        this.close(); this.opener = document.activeElement;
        this.authors = authors.filter(a => a && a.sec_uid);
        if (!this.authors.length) { Toast.show('请先选择博主','warning'); return; }
        let saved = {}; try { saved = JSON.parse(localStorage.getItem('dy_download_rules') || '{}'); } catch (_) {}
        let mediaSettings={}; try {mediaSettings=await API.settings.get();} catch(_) {}
        const defaults = {sort:'likes',limit:10,days:30,videos:true,images:true,thresholds:{},...saved,text:mediaSettings.save_media_text === true,use_folders:mediaSettings.media_use_folders === true};
        if (options.single) Object.assign(defaults,{sort:'latest',limit:null,days:null,start_date:'',end_date:'',thresholds:{}});
        this.drawerMode = this.mode;
        const overlay = document.createElement('div'); overlay.id='dyq-overlay'; overlay.className='dyq-overlay';
        overlay.innerHTML = `<aside class="dyq-drawer" role="dialog" aria-modal="true" aria-labelledby="dyq-drawer-title"><div class="dyq-drawer-head"><div class="dyq-flex dyq-between"><h3 id="dyq-drawer-title">下载规则</h3><button class="dyq-close" aria-label="关闭下载规则">×</button></div><p>${this.authors.length===1?this.escape(this.authors[0].nickname || '当前博主'):`应用到已选的 ${this.authors.length} 位博主`} · 每位博主分别筛选</p></div>
        <div class="dyq-body"><section class="dyq-section"><h4>优先下载什么</h4><div class="dyq-fields"><div class="dyq-field"><label for="dyq-sort">排序依据</label><select id="dyq-sort"><option value="latest">发布时间最新</option><option value="likes">点赞最多</option><option value="collect">收藏最多</option><option value="play" disabled>播放最多（接口未提供可靠数据）</option></select></div><div class="dyq-field"><label for="dyq-limit">每位博主取</label><select id="dyq-limit"><option value="10">前 10 条</option><option value="50">前 50 条</option><option value="100">前 100 条</option><option value="200">前 200 条</option><option value="all">全部符合条件的作品</option><option value="custom">自定义数量</option></select><input id="dyq-custom-limit" aria-label="自定义数量" type="number" min="1" max="100000" style="margin-top:8px"></div></div>
        <details open><summary>热门门槛（可选）</summary><div class="dyq-thresholds"><div class="dyq-field"><label for="dyq-min-likes">点赞至少</label><input id="dyq-min-likes" type="number" min="0" placeholder="不限"></div><div class="dyq-field"><label for="dyq-min-collect">收藏至少</label><input id="dyq-min-collect" type="number" min="0" placeholder="不限"></div><div class="dyq-field"><label for="dyq-min-play">播放至少</label><input id="dyq-min-play" type="number" disabled placeholder="数据不可用"></div></div><p class="dyq-hint">多项门槛须同时满足。收藏数据缺失时会明确提示，不会当作 0 排名。</p></details></section>
        <section class="dyq-section"><h4>作品发布时间</h4><div class="dyq-field"><select id="dyq-days" aria-label="作品发布时间"><option value="all">全部时间</option><option value="7">最近一周（7 天）</option><option value="30">最近一个月（30 天）</option><option value="365">最近一年（365 天）</option><option value="custom">自定义日期范围</option></select><div class="dyq-date-range" id="dyq-date-range"><input id="dyq-start" type="date" aria-label="开始日期"><input id="dyq-end" type="date" aria-label="结束日期"></div></div><p class="dyq-hint">先限定时间范围，再从中选出排名靠前的作品。数量以作品为单位。</p></section>
        <section class="dyq-section"><h4>保存哪些内容</h4><label class="dyq-check"><input id="dyq-folders" type="checkbox"><span>是否使用文件夹下载<small>默认直接保存到下载总目录；勾选后按作者分文件夹，图集保持图片包。</small></span></label><label class="dyq-check"><input id="dyq-videos" type="checkbox"><span>视频</span></label><label class="dyq-check"><input id="dyq-images" type="checkbox"><span>图片<small>包含普通图片和实况图片</small></span></label><label class="dyq-check"><input id="dyq-text" type="checkbox"><span>同时保存文案<small>默认关闭；勾选后另存博主资料与作品文案，并应用到其他媒体下载。</small></span></label></section>
        <section class="dyq-section"><h4>多位博主如何下载</h4><div class="dyq-segment"><button data-mode="parallel">同时下载</button><button data-mode="serial">依次排队</button></div><p class="dyq-hint" id="dyq-mode-hint"></p></section></div>
        <div class="dyq-bottom"><div class="dyq-summary" id="dyq-rule-summary"></div><div id="dyq-rule-error" class="dyq-error" role="alert"></div><button class="btn btn-primary" id="dyq-submit">加入下载队列（${this.authors.length} 位）</button><p class="dyq-hint" style="text-align:center">先读取作品列表并统计排名，再下载符合条件的内容。</p></div></aside>`;
        document.body.appendChild(overlay);
        overlay.addEventListener('click',e=>{if(e.target===overlay)this.close();});
        overlay.querySelector('.dyq-close').onclick=()=>this.close();
        document.getElementById('dyq-sort').value=defaults.sort==='play'?'likes':defaults.sort;
        document.getElementById('dyq-limit').value=defaults.limit==null?'all':[10,50,100,200].includes(defaults.limit)?String(defaults.limit):'custom';
        document.getElementById('dyq-custom-limit').value=defaults.limit || 30;
        document.getElementById('dyq-days').value=defaults.start_date?'custom':defaults.days ? String(defaults.days):'all';
        document.getElementById('dyq-start').value=defaults.start_date || '';
        document.getElementById('dyq-end').value=defaults.end_date || '';
        document.getElementById('dyq-folders').checked=defaults.use_folders;
        for(const key of ['videos','images','text'])document.getElementById('dyq-'+key).checked=defaults[key];
        for(const key of ['likes','collect'])document.getElementById('dyq-min-'+key).value=defaults.thresholds?.[key] ?? '';
        for(const control of overlay.querySelectorAll('input,select'))control.addEventListener('input',()=>this.updateRules());
        for(const button of overlay.querySelectorAll('[data-mode]'))button.onclick=()=>{this.drawerMode=button.dataset.mode;this.updateRules();};
        document.getElementById('dyq-submit').onclick=()=>this.submit();
        this.keyListener=e=>{if(e.key==='Escape')this.close();if(e.key==='Tab'){const items=[...overlay.querySelectorAll('button,select,input,summary')].filter(el=>!el.disabled&&el.getClientRects().length);if(e.shiftKey&&document.activeElement===items[0]){e.preventDefault();items.at(-1).focus();}else if(!e.shiftKey&&document.activeElement===items.at(-1)){e.preventDefault();items[0].focus();}}};
        document.addEventListener('keydown',this.keyListener);
        this.updateRules();document.getElementById('dyq-sort').focus();
    },
    close() { document.getElementById('dyq-overlay')?.remove();if(this.keyListener)document.removeEventListener('keydown',this.keyListener);this.opener?.focus?.();this.opener=null; },
    readRules() {
        const val=id=>document.getElementById('dyq-'+id).value;
        const limit=val('limit'),days=val('days');
        return {sort:val('sort'),limit:limit==='all'?null:Number(limit==='custom'?val('custom-limit'):limit),
            days:['all','custom'].includes(days)?null:Number(days),start_date:days==='custom'?val('start'):'',end_date:days==='custom'?val('end'):'',
            videos:document.getElementById('dyq-videos').checked,images:document.getElementById('dyq-images').checked,text:document.getElementById('dyq-text').checked,use_folders:document.getElementById('dyq-folders').checked,
            thresholds:Object.fromEntries(['likes','collect'].filter(k=>val('min-'+k)!=='').map(k=>[k,Number(val('min-'+k))]))};
    },
    updateRules() {
        const rules=this.readRules();
        document.getElementById('dyq-custom-limit').style.display=document.getElementById('dyq-limit').value==='custom'?'block':'none';
        document.getElementById('dyq-date-range').style.display=document.getElementById('dyq-days').value==='custom'?'grid':'none';
        for(const button of document.querySelectorAll('#dyq-overlay [data-mode]'))button.classList.toggle('active',button.dataset.mode===this.drawerMode);
        document.getElementById('dyq-mode-hint').textContent=this.drawerMode==='parallel'?'最多 5 位博主同时进行，每位博主内部逐条下载。':'每次下载 1 位博主，完成后自动开始下一位。';
        const types=[rules.videos?'视频':null,rules.images?'图片':null,rules.text?'文字':null].filter(Boolean);
        const thresholds=Object.entries(rules.thresholds).map(([key,value])=>`${key==='likes'?'点赞':'收藏'} ≥ ${value}`).join('、');
        document.getElementById('dyq-rule-summary').textContent=`每位博主：${this.summary(rules)}${thresholds?' · '+thresholds:''}。保存：${types.join('、')||'未选择内容'}。`;
        document.getElementById('dyq-submit').disabled=!types.length||this.submitting;
    },
    async submit() {
        if(this.submitting)return;
        const rules=this.readRules();const error=document.getElementById('dyq-rule-error');error.textContent='';
        if(document.getElementById('dyq-days').value==='custom'&&(!rules.start_date||!rules.end_date)){error.textContent='请填写完整的起止日期';return;}
        if(rules.limit!==null&&(!Number.isInteger(rules.limit)||rules.limit<1)){error.textContent='数量须为正整数';return;}
        this.submitting=true;this.updateRules();
        try {
            await LinkWorkspace.preferenceWrite;
            await API.settings.save({save_media_text:rules.text,media_use_folders:rules.use_folders});
            LinkWorkspace.preferencesChanged({save_media_text:rules.text,media_use_folders:rules.use_folders});
            const result=await this.request('/queue',{authors:this.authors.map(a=>({sec_uid:a.sec_uid,nickname:a.nickname||''})),rules,mode:this.drawerMode});
            try { localStorage.setItem('dy_download_rules',JSON.stringify(rules)); } catch (_) {}
            this.close();Toast.show(result.added.length?`已添加 ${result.added.length} 位博主${result.existing.length?'，已在队列的任务未重复添加':''}`:'所选任务已在队列中','success');
            Router.navigate('dy_parse');if(Router.currentKey==='dy_parse')this.start();
        } catch(e) { if(error.isConnected)error.textContent=e.message;else Toast.show(e.message,'error'); }
        finally { this.submitting=false;if(document.getElementById('dyq-overlay'))this.updateRules(); }
    }
};
window.addEventListener('hashchange',()=>DyQueueUI.close());
