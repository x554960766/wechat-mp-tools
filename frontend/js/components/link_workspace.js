/** One clipboard lifecycle and one inline history view for every link downloader. */
const LinkWorkspace = {
    states: {}, active: null, timer: null, epoch: 0, pending: null,
    configs() {
        return {
            dy_parse: {platform:'douyin', name:'抖音', input:'dy-url-input', api:API.douyin, history:'/api/douyin/history', route:'dy_downloads', parse:()=>DyParsePage.detectUrl()},
            ks_parse: {platform:'kuaishou', name:'快手', input:'ks-url-input', api:API.kuaishou, history:'/api/kuaishou/history', route:'ks_downloads', parse:()=>KsParsePage.parseUrl()},
            xhs_download: {platform:'xhs', name:'小红书', input:'xhs-urls-input', api:API.xhs, history:'/api/xhs/history?limit=100', route:'xhs_history', batch:true, start:'btn-xhs-start-download', parse:()=>XhsDownloadPage.parsePreview(), status:id=>API.xhs.downloadStatus(id), cancel:id=>API.xhs.cancelDownload(id)},
            bili_download: {platform:'bili', name:'B站', input:'bili-urls-input', api:API.bili, history:'/api/bilibili/history', route:'bili_history', batch:true, start:'btn-bili-start-download', parse:()=>BiliDownloadPage.parsePreview(), status:()=>API.bili.progress(), cancel:()=>API.bili.cancelDownload()},
            download: {platform:'wechat', name:'公众号', input:'url-input', api:API.articles, history:'/api/articles/history?limit=100', route:'history', batch:true, start:'btn-url-download', status:id=>API.articles.downloadStatus(id), cancel:id=>API.articles.cancelDownload(id)},
            channels: {platform:'channels', name:'视频号', input:'channels-url-input', api:API.channels, history:'/api/channels/history', route:'channels_history', parse:()=>ChannelsPage.fetchProfile(), status:id=>API.channels.getDownloadStatus(id), cancel:id=>API.channels.cancelDownload(id)}
        };
    },
    esc(v) { return String(v ?? '').replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); },
    storageGet(key) { try { return localStorage.getItem(key); } catch (_) { return null; } },
    storageSet(key, value) { try { value === null ? localStorage.removeItem(key) : localStorage.setItem(key, value); } catch (_) {} },
    enabled() { return this.storageGet('media-tools:auto-clipboard') !== 'off'; },
    visible() { return document.visibilityState === 'visible' && document.hasFocus(); },
    leave() {
        this.epoch++;
        clearTimeout(this.timer); this.timer = null;
        if (this.active) { clearTimeout(this.active.parseTimer); this.active.parseTimer=null; this.active.parseRun=(this.active.parseRun||0)+1; this.active.parsing=false; this.active.lastParsed=''; }
        this.active = null;
    },
    mount(key, root) {
        this.leave();
        const cfg = this.configs()[key];
        if (!root) return;
        if (!cfg) { this.mountMediaPreferences(key, root); return; }
        let st = this.states[key];
        if (!st || st.root !== root) {
            st = this.states[key] = {key, cfg, root, input:root.querySelector('#'+cfg.input), history:[], lastHistory:0, seen:'', autoText:'', parsing:false, task:null, pending:false};
            if (!st.input) return;
            root.classList.add('link-workspace');
            st.input.rows = 3;
            const firstCard = root.querySelector('.card');
            if(key==='dy_parse'){const panel=root.querySelector('#dyq-panel');if(panel){const fold=document.createElement('details');fold.className='lw-filter-settings';fold.id='lw-dy-queue-fold';fold.innerHTML='<summary>主页下载队列 · 点击展开</summary>';panel.before(fold);fold.append(panel);}}
            const bar = document.createElement('div');
            bar.className = 'lw-toolbar';
            bar.innerHTML = `<label><input type="checkbox" class="lw-auto-toggle" ${this.enabled()?'checked':''}>自动检测剪贴板</label><span class="lw-clipboard-state">正在连接剪贴板…</span><button class="btn btn-secondary btn-sm lw-read">读取剪贴板</button>`;
            firstCard.prepend(bar);
            if(key!=='download'){
                const opt=document.createElement('label');opt.innerHTML='<input class="lw-save-text" type="checkbox">同时保存文案';opt.title='默认只保存视频或图片包';bar.append(opt);
                opt.querySelector('input').onchange=e=>this.saveTextPreference(e.target.checked,e.target);

            }
            const notice = document.createElement('div'); notice.className = 'lw-notice'; notice.setAttribute('aria-live','polite');
            bar.after(notice); st.notice = notice;
            const progress = document.createElement('div'); progress.className='lw-progress'; progress.hidden=true;
            progress.innerHTML='<div class="lw-progress-line"><strong class="lw-progress-title"></strong><button class="btn btn-secondary btn-sm lw-cancel">停止下载</button></div><div class="lw-track"><div></div></div><div class="lw-progress-detail"></div>';
            st.progress=progress; root.append(progress);
            const hist=document.createElement('section'); hist.className='lw-history';
            hist.innerHTML=`<div class="lw-history-head"><div><h3>下载历史</h3><div class="lw-history-sub">完成后自动更新 · 文件保存在本机</div></div><div class="lw-history-actions"><input class="lw-history-search" placeholder="搜索标题或作者" aria-label="搜索下载历史"><button class="btn btn-secondary btn-sm lw-folder">打开下载目录</button><button class="btn btn-secondary btn-sm lw-refresh">刷新</button></div></div><div class="lw-history-list"><div class="lw-empty">正在加载历史…</div></div>`;
            root.append(hist); st.historyRoot=hist;
            // Keep the extensive article filter settings available without taking over the download page.
            if (key==='download') {
                const card=root.querySelector('#cf-enabled')?.closest('.card');
                if (card) { const details=document.createElement('details'); details.className='lw-filter-settings'; details.innerHTML='<summary>内容过滤设置</summary>'; card.before(details); details.append(card); root.append(details); }
            }
            bar.querySelector('.lw-auto-toggle').onchange=e=>{ this.storageSet('media-tools:auto-clipboard',e.target.checked?'on':'off'); this.clipboardState(st,e.target.checked?'正在连接剪贴板…':'自动检测已关闭'); if(e.target.checked) {st.seen=''; this.readClipboard(st,false);} };
            bar.querySelector('.lw-read').onclick=()=>this.readClipboard(st,true);
            hist.querySelector('.lw-refresh').onclick=()=>this.refreshHistory(st);
            hist.querySelector('.lw-folder').onclick=()=>cfg.api.openFolder().catch(()=>{});
            hist.querySelector('.lw-history-search').oninput=()=>this.renderHistory(st);
            hist.querySelector('.lw-history-list').onclick=e=>{ const b=e.target.closest('button[data-row]'); if(b) this.openHistory(st,Number(b.dataset.row),b.dataset.action); };
            progress.querySelector('.lw-cancel').onclick=async e=>{ e.target.disabled=true; try {await cfg.cancel(st.task?.id);} catch(_){e.target.disabled=false;} };
            st.input.addEventListener('input',()=>{
                st.lastParsed='';
                if(key==='xhs_download')XhsDownloadPage.closePreview();
                if(key==='bili_download')BiliDownloadPage.closePreview();
                if(key==='ks_parse')KsParsePage.clearPreview();
                if(key==='channels'){ChannelsPage.currentVideoData=null;const r=root.querySelector('#channels-result-container');if(r)r.style.display='none';}
                clearTimeout(st.parseTimer); st.parseTimer=setTimeout(()=>this.parseInput(st),650); });
            try { const old=JSON.parse(this.storageGet('media-tools:task:'+key)||'null'); if(old?.id) st.task={...old,running:true}; } catch(_){}
        }
        this.mountMediaPreferences(key, root);
        this.active=st;
        st.root.querySelector('.lw-auto-toggle').checked=this.enabled();
        this.refreshPreferences();
        if (!this._listeners) {
            this._listeners=true;
            const wake=()=>{if(this.active){clearTimeout(this.timer);this.tick();}};
            window.addEventListener('focus',wake); window.addEventListener('pywebviewready',wake);
            document.addEventListener('visibilitychange',wake);
        }
        const selected=this.pending;
        if(selected && selected.key===key){this.pending=null;this.useLinks(st,selected.links,true);}
        this.refreshHistory(st);
        if(key==='bili_download' && !st.task) this.checkBiliRunning(st);
        this.tick();
        if(st.input.value.trim())this.parseInput(st);
    },
    mediaPreferencePages: new Set(['dy_parse','dy_user','dy_liked','dy_collections','dy_recommend','dy_search',
        'ks_parse','ks_user','xhs_download','xhs_notes','bili_download','bili_videos','channels','channels_user']),
    mountMediaPreferences(key, root) {
        if(!this.mediaPreferencePages.has(key))return;
        if(!root.querySelector('.lw-use-folders')){
            let bar=root.querySelector('.lw-toolbar');
            if(!bar){bar=document.createElement('div');bar.className='media-save-options';root.prepend(bar);}
            const label=document.createElement('label');
            label.innerHTML='<input type="checkbox" class="lw-use-folders">是否使用文件夹下载';
            label.title='默认直接保存到本平台下载总目录；勾选后按作者分文件夹。图集始终保留图片包。';
            label.querySelector('input').onchange=e=>this.savePreference('media_use_folders',e.target.checked,e.target);
            bar.append(label);
            if(!root.querySelector('.lw-save-text')){
                const text=document.createElement('label');text.innerHTML='<input type="checkbox" class="lw-save-text">同时保存文案';
                text.querySelector('input').onchange=e=>this.saveTextPreference(e.target.checked,e.target);bar.append(text);
            }
        }
        this.applyPreferences(this.savedPreferences||{});
        this.refreshPreferences();
    },
    preferencesChanged(settings) {
        this.preferenceRevision=(this.preferenceRevision||0)+1;
        this.applyPreferences(settings);
    },
    applyPreferences(settings) {
        this.savedPreferences=this.savedPreferences||{};
        const selectors={save_media_text:'.lw-save-text, #setting-media-text, #dyq-text',media_use_folders:'.lw-use-folders, #setting-media-folders, #dyq-folders'};
        for(const [key,selector] of Object.entries(selectors)){
            if(!(key in settings))continue;
            const enabled=settings[key]===true;this.savedPreferences[key]=enabled;
            if(key==='save_media_text')this.savedTextPreference=enabled;
            document.querySelectorAll(selector).forEach(el=>{el.checked=enabled;});
        }
    },
    async refreshPreferences() {
        const revision=this.preferenceRevision||0;
        try{await this.preferenceWrite;const settings=await API.settings.get();if((this.preferenceRevision||0)===revision)this.applyPreferences(settings);}catch(_){}
    },
    saveTextPreference(enabled,input) { return this.savePreference('save_media_text',enabled,input); },
    async savePreference(key,enabled,input) {
        this.preferenceRevision=(this.preferenceRevision||0)+1;
        this.preferenceKeyRevision=this.preferenceKeyRevision||{};
        const revision=this.preferenceKeyRevision[key]=(this.preferenceKeyRevision[key]||0)+1;
        const previous=this.savedPreferences?.[key]===true;
        input.disabled=true;
        const write=(this.preferenceWrite||Promise.resolve()).then(()=>API.settings.save({[key]:enabled}));
        this.preferenceWrite=write.catch(()=>{});
        try{await write;if(this.preferenceKeyRevision[key]===revision)this.applyPreferences({[key]:enabled});}
        catch(_){if(this.preferenceKeyRevision[key]===revision)this.applyPreferences({[key]:previous});}
        finally{input.disabled=false;}
    },
    async tick() {
        const st=this.active, generation=this.epoch;
        if(!st) return;
        if(this.visible()) {
            if(this.enabled()) await this.readClipboard(st,false);
            else this.clipboardState(st,'自动检测已关闭');
            if(this.active===st && generation===this.epoch) {
                if(st.task?.running) await this.pollTask(st);
                const interval = st.task?.running ? 4500 : ((st.key === 'dy_parse' || st.key === 'ks_parse') ? 15000 : 0);
                if(interval && Date.now()-st.lastHistory>interval) await this.refreshHistory(st);
            }
        }
        if(this.active===st && generation===this.epoch){clearTimeout(this.timer);this.timer=setTimeout(()=>this.tick(),1300);}
    },
    clipboardState(st,text){const el=st.root.querySelector('.lw-clipboard-state');if(el) el.textContent=text;},
    async readClipboard(st,manual) {
        if(st.reading || this.active!==st || (!manual && !this.visible())) return;
        st.reading=true;
        const generation=this.epoch;
        try {
            let links;
            const native=window.pywebview?.api?.read_download_links;
            if(native) {
                const result=await native();
                if(!result.available) {this.clipboardState(st,'自动读取暂不可用，可手动粘贴');return;}
                if(!result.active) {this.clipboardState(st,'切回应用后继续检测');return;}
                links=(result.links||[]).filter(l=>DownloadLinks.platform(l.url)===l.platform);
                this.clipboardState(st,this.enabled()?'已开启 · 复制链接后自动解析':'已手动读取 · 自动检测已关闭');
            } else {
                if(!navigator.clipboard?.readText){this.clipboardState(st,'当前环境请手动粘贴链接');return;}
                if(!manual) {
                    let granted=false;
                    try{granted=(await navigator.permissions.query({name:'clipboard-read'})).state==='granted';}catch(_){}
                    if(!granted){this.clipboardState(st,'浏览器请点“读取剪贴板”授权，或手动粘贴');return;}
                }
                links=DownloadLinks.extract(await navigator.clipboard.readText());
                this.clipboardState(st,this.enabled()?'已开启 · 复制链接后自动解析':'已手动读取 · 自动检测已关闭');
            }
            if(this.active!==st || generation!==this.epoch || (!manual && !this.enabled())) return;
            const signature=JSON.stringify(links);
            if(!manual && signature===st.seen) return;
            st.seen=signature;
            if(!links.length){if(manual) this.notice(st,'剪贴板中没有支持的下载链接');return;}
            this.offerLinks(st,links,manual);
        } catch(_) {this.clipboardState(st,'读取受限，请手动粘贴链接');}
        finally {st.reading=false;}
    },
    allowedCandidateLinks(links) {
        if (!Array.isArray(links) || !links.length) return [];
        const allowed = typeof window !== 'undefined' && window.MP_MODE && Array.isArray(window.MP_MODE.allowed)
            ? new Set(window.MP_MODE.allowed)
            : null;
        if (!allowed) return links;
        const cfgs = this.configs();
        return links.filter(link => {
            const entry = Object.entries(cfgs).find(([, c]) => c.platform === link.platform);
            return entry && allowed.has(entry[0]);
        });
    },
    notice(st,text,links=[]) {
        links = this.allowedCandidateLinks(links);
        st.noticeLinks=links;
        st.notice.replaceChildren();
        const message=document.createElement('span');message.textContent=text;st.notice.append(message);
        if(links.length) {
            const choices=document.createElement('div');choices.className='lw-candidates';
            links.forEach((link,i)=>{const b=document.createElement('button');b.className='btn btn-secondary btn-sm';const cfg=Object.entries(this.configs()).find(([,c])=>c.platform===link.platform);b.textContent=`${cfg?.[1].name||''} ${i+1} · ${link.url}`;b.title=link.url;b.onclick=()=>{if(!cfg)return;if(cfg[0]===st.key)this.useLinks(st,[link],true);else {this.pending={key:cfg[0],links:[link]};Router.navigate(cfg[0]);}};choices.append(b);});
            const dismiss=document.createElement('button');dismiss.className='btn btn-secondary btn-sm';dismiss.textContent='忽略';dismiss.onclick=()=>st.notice.replaceChildren();choices.append(dismiss);st.notice.append(choices);
        }
    },
    offerLinks(st,links,manual=false) {
        links=this.allowedCandidateLinks(links);
        if(!links.length){if(manual)this.notice(st,'当前精简模式暂不支持剪贴板中的外平台链接');return;}
        const own=links.filter(l=>l.platform===st.cfg.platform);
        const edited=st.input.value.trim() && st.input.value.trim()!==st.autoText;
        if(!own.length){this.notice(st,'检测到其他平台链接，点击即可前往并解析',links);return;}
        if(!manual && (edited || this.isBusy(st.key))){this.notice(st,'检测到新链接，当前内容已保留；点击链接可切换解析',links);return;}
        this.useLinks(st,own,manual,links.filter(l=>l.platform!==st.cfg.platform));
    },
    useLinks(st,links,manual=false,others=[]) {
        if(this.active!==st)return;
        const own=links.filter(l=>l.platform===st.cfg.platform);if(!own.length)return;
        st.input.value=st.cfg.batch?own.map(l=>l.url).join('\n'):own[0].url;
        st.autoText=st.input.value.trim();
        if(manual)st.lastParsed='';
        if(st.key==='dy_parse')DyParsePage.onUrlInput();
        if(st.key==='ks_parse')KsParsePage.clearPreview();
        this.notice(st,`已检测到 ${own.length} 条${st.cfg.name}链接，正在自动解析${st.cfg.batch&&own.length>1?'首条预览（下载包含全部链接）':''}`,st.cfg.batch?others:[...own.slice(1),...others]);
        Toast.info(`已检测到${st.cfg.name}链接，正在解析`);
        this.parseInput(st);
    },
    async parseInput(st) {
        if(this.active!==st || !this.visible())return;
        const text=st.input.value.trim(), links=DownloadLinks.extract(text).filter(l=>l.platform===st.cfg.platform);
        if(!links.length || st.parsing || this.isBusy(st.key))return;
        if(text===st.lastParsed)return;
        st.lastParsed=text;st.parsing=true;const run=st.parseRun=(st.parseRun||0)+1;
        try {
            if(st.cfg.parse) {
                const result=await st.cfg.parse();
                if(this.active===st && st.input.value.trim()===text && result===true)this.notice(st,'已解析链接，请确认后点击下载。',st.noticeLinks||[]);
            }
            else this.notice(st,`已识别 ${links.length} 篇公众号文章链接，点击“开始下载”获取正文。`);
        } finally {
            if(st.parseRun!==run)return;
            st.parsing=false;
            if(this.active===st && st.input.value.trim()!==text) this.parseInput(st);
        }
    },
    async refreshHistory(st) {
        if(st.loadingHistory)return;st.loadingHistory=true;
        try {
            const data=await API.get(st.cfg.history,{showError:false});
            const items=Array.isArray(data)?data:(Array.isArray(data.history)?data.history:[]);
            const sig=JSON.stringify(items);
            st.lastHistory=Date.now();
            if(sig!==st.historySignature){st.history=items;st.historySignature=sig;this.renderHistory(st);}
        }
        catch(err){st.historyRoot.querySelector('.lw-history-list').innerHTML=`<div class="lw-empty">历史加载失败：${this.esc(err.message)}。点击刷新重试。</div>`;}
        finally{st.loadingHistory=false;}
    },
    renderHistory(st) {
        const query=st.historyRoot.querySelector('.lw-history-search').value.trim().toLowerCase();
        const selected=st.history.map((item,index)=>({item,index})).filter(({item})=>!query||[item.title,item.author,item.nickname,item.account,item.source].join(' ').toLowerCase().includes(query));
        const revealLabel=/Mac/.test((typeof navigator!=='undefined'&&navigator.platform)||'')?'在 Finder 中显示':'在文件夹中显示';
        st.historyRoot.querySelector('.lw-history-sub').textContent=`${st.history.length} 条记录${query?' · 筛选 '+selected.length+' 条':''} · 完成后自动更新`;
        st.historyRoot.querySelector('.lw-history-list').innerHTML=selected.length?selected.map(({item,index})=>{
            const failed=item.success===false||item.status==='failed';
            const title=item.title||item.description||item.filename||'未命名内容';
            const author=item.author||item.nickname||item.account||item.source||st.cfg.name;
            let date=item.time||item.download_time||'';
            if(typeof date==='number')date=new Date(date*1000).toLocaleString('zh-CN');
            const size=item.size||item.size_bytes;
            const meta=[author,item.type,date,typeof size==='number'&&size>0?this.formatSize(size):''].filter(Boolean).join(' · ');
            return `<article class="lw-row"><div><div class="lw-row-title" title="${this.esc(title)}">${this.esc(title)}</div><div class="lw-row-meta">${this.esc(meta)}</div>${failed?`<div class="lw-row-error">下载失败${item.error?'：'+this.esc(item.error):''}</div>`:'<div class="lw-row-meta lw-success">已下载</div>'}</div><div class="lw-row-actions">${!failed&&item.path?`<button class="btn btn-secondary" data-row="${index}" data-action="openFile">打开</button><button class="btn btn-secondary" data-row="${index}" data-action="openParent">${revealLabel}</button>`:''}</div></article>`;
        }).join(''):`<div class="lw-empty">${query?'没有符合条件的记录':'暂无下载历史，下载完成后会显示在这里'}</div>`;
    },
    formatSize(bytes) {if(bytes<1024)return bytes+' B';if(bytes<1048576)return (bytes/1024).toFixed(1)+' KB';if(bytes<1073741824)return (bytes/1048576).toFixed(1)+' MB';return (bytes/1073741824).toFixed(1)+' GB';},
    async openHistory(st,index,action) {const item=st.history[index];if(!item?.path||!['openFile','openParent'].includes(action))return;try{await st.cfg.api[action](item.path);}catch(_){}},
    isBusy(key) {const st=this.states[key];return !!(st?.pending||st?.task?.running);},
    begin(key) {const st=this.states[key];if(!st)return true;if(this.isBusy(key)){Toast.info('当前下载仍在进行，请在下方查看进度');return false;}st.pending=true;return true;},
    end(key) {const st=this.states[key];if(st){st.pending=false;this.syncStartButton(st);}},
    syncStartButton(st) {const b=st.cfg.start&&st.root.querySelector('#'+st.cfg.start);if(b){b.disabled=!!(st.pending||st.task?.running);if(st.task?.running)b.textContent='下载进行中 · 进度见下方';else b.textContent=st.key==='download'?'📥 开始下载':'📥 开始批量下载';}},
    track(key,id) {
        const st=this.states[key];if(!st)return;
        st.task={id:id||'current',running:true};st.pending=false;
        this.storageSet('media-tools:task:'+key,JSON.stringify({id:st.task.id}));
        st.progress.hidden=false;st.progress.querySelector('.lw-progress-title').textContent='正在下载';
        this.syncStartButton(st);this.pollTask(st);
    },
    async checkBiliRunning(st){try{const status=await st.cfg.status();if(status.status==='running')this.track(st.key,'current');}catch(_){}},
    async pollTask(st) {
        if(st.polling||!st.task?.running||!st.cfg.status)return;st.polling=true;
        try{
            const data=await st.cfg.status(st.task.id), status=data.status;
            const running=['running','pending','downloading','cancelling','starting'].includes(status);
            const completed=data.completed??data.downloaded_count??0, failed=data.failed??data.failed_count??0, skipped=data.skipped||0, total=Number(data.total)||0;
            const pct=typeof data.progress==='number'?data.progress:(st.key==='bili_download'&&total?((completed+failed+(data.current_percent||0)/100)/total)*100:(total?((completed+failed+skipped)/total)*100:(status==='success'?100:0)));
            st.progress.hidden=false;
            st.progress.querySelector('.lw-progress-title').textContent=running?'正在下载':status==='cancelled'?'已停止':status==='failed'?'下载失败':failed?'本批下载结束 · 有失败项':'下载完成';
            st.progress.querySelector('.lw-track > div').style.width=Math.min(100,Math.max(0,pct))+'%';
            const detail=data.error||data.current||data.current_title||data.message||'';
            st.progress.querySelector('.lw-progress-detail').textContent=(total?`成功 ${completed} · 失败 ${failed} · 跳过 ${skipped} / 共 ${total} 项`:`进度 ${Math.round(pct)}%`)+(detail?' · '+detail:'');
            const cancel=st.progress.querySelector('.lw-cancel');cancel.hidden=!running;if(status!=='cancelling')cancel.disabled=false;
            if(!running){st.task.running=false;this.storageSet('media-tools:task:'+st.key,null);this.syncStartButton(st);await this.refreshHistory(st);}
        }catch(err){
            if(err.status===404){st.task.running=false;this.storageSet('media-tools:task:'+st.key,null);st.progress.hidden=false;st.progress.querySelector('.lw-progress-title').textContent='上次任务已结束或服务已重启';st.progress.querySelector('.lw-progress-detail').textContent='已保存的文件请查看下方下载历史。';st.progress.querySelector('.lw-cancel').hidden=true;this.syncStartButton(st);}
            else {st.progress.hidden=false;st.progress.querySelector('.lw-progress-detail').textContent='暂时无法获取进度，正在重试；任务不会重新提交。';}
        }finally{st.polling=false;}
    }
};
