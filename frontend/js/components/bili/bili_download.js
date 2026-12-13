/**
 * B站链接下载组件
 */
const BiliDownloadPage = {
    _pollTimer: null,

    render() {
        return `
            <div class="page-header">
                <div>
                    <h2 class="page-title">B站链接下载</h2>
                    <p class="page-description">支持粘贴B站分享文本、BV/AV号、视频链接进行单链接或批量多行解析下载。</p>
                </div>
            </div>

            <div class="card" style="margin-bottom: 24px; padding: 20px; background: var(--bg-card); border: 1px solid var(--border-color); border-radius: 12px;">
                <h3 style="margin-bottom: 12px; font-size: 1.1rem; color: var(--text-primary);">粘贴B站视频链接</h3>
                <div style="margin-bottom: 16px;">
                    <textarea id="bili-urls-input" class="form-control" rows="6" placeholder="支持每行一个链接，例如：
https://www.bilibili.com/video/BV1G3HEz5ETU
也可以是带文字口令的分享段落：
“这个视频超赞！【精选】XXX... BV1G3HEz5ETU... 复制打开B站”" style="width: 100%; padding: 12px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-input); color: var(--text-primary); resize: vertical; line-height: 1.5; font-size: 0.9rem;"></textarea>
                </div>
                
                <div style="display: flex; gap: 12px; flex-wrap: wrap;">
                    <button class="btn btn-primary" id="btn-bili-start-download" onclick="BiliDownloadPage.startDownload()">📥 开始批量下载</button>
                    <button class="btn btn-secondary" id="btn-bili-parse-preview" onclick="BiliDownloadPage.parsePreview()">🔍 解析首个链接预览</button>
                </div>
            </div>

            <div id="bili-download-preview-container" style="margin-bottom: 24px; display: none;"></div>
        `;
    },

    async init() {
        this.destroy();
    },

    destroy() {
        this.clearTimer();
    },

    clearTimer() {
        if (this._pollTimer) {
            clearInterval(this._pollTimer);
            this._pollTimer = null;
        }
    },

    async parsePreview() {
        const text = document.getElementById('bili-urls-input').value.trim();
        const previewBtn = document.getElementById('btn-bili-parse-preview');
        const previewContainer = document.getElementById('bili-download-preview-container');
        
        if (!text) {
            Toast.error('请输入或粘贴B站链接');
            return;
        }

        if (previewBtn) {
            previewBtn.disabled = true;
            previewBtn.innerHTML = '<div class="spinner" style="width: 14px; height: 14px; border-width: 2px;"></div> 解析中...';
        }

        const requestToken = this._parseToken = (this._parseToken || 0) + 1;
        const requestInput = document.getElementById('bili-urls-input');
        const requestEpoch = LinkWorkspace.epoch;
        const currentRequest = () => this._parseToken === requestToken && LinkWorkspace.epoch === requestEpoch && Router.currentKey === 'bili_download' && document.getElementById('bili-urls-input') === requestInput && requestInput.value.trim() === text;
        try {
            const res = await API.bili.detectUrl(text);
            if (!currentRequest()) return;
            if (Router.currentKey !== 'bili_download' || document.getElementById('bili-urls-input')?.value.trim() !== text) return;
            
            previewContainer.style.display = 'block';
            
            if (res.type === 'space') {
                previewContainer.innerHTML = `
                    <div style="background: var(--bg-card); border: 1px solid var(--primary); border-radius: 12px; padding: 20px; display: flex; flex-direction: column; gap: 16px; box-shadow: var(--shadow-sm);">
                        <div style="display: flex; justify-content: space-between; align-items: flex-start;">
                            <h4 style="margin: 0; color: var(--primary); font-size: 1rem; font-weight: 700;">🔍 链接解析: 个人空间</h4>
                            <button class="btn btn-secondary btn-sm" onclick="BiliDownloadPage.closePreview()" style="padding: 2px 8px; font-size: 0.75rem;">关闭</button>
                        </div>
                        
                        <div style="display: flex; gap: 16px; align-items: center;">
                            ${res.avatar
                                ? `<img src="${res.avatar}" alt="" style="width: 60px; height: 60px; border-radius: 50%; object-fit: cover; border: 2px solid white; box-shadow: var(--shadow-sm);" referrerpolicy="no-referrer"
                                     onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';" />
                                   <div style="display: none; width: 60px; height: 60px; border-radius: 50%; background: var(--primary); color: white; align-items: center; justify-content: center; font-size: 1.5rem; font-weight: 700; flex-shrink: 0;">${res.nickname.charAt(0)}</div>`
                                : `<div style="width: 60px; height: 60px; border-radius: 50%; background: var(--primary); color: white; display: flex; align-items: center; justify-content: center; font-size: 1.5rem; font-weight: 700; flex-shrink: 0;">${res.nickname.charAt(0)}</div>`
                            }
                            <div style="flex: 1; min-width: 0;">
                                <h4 style="margin: 0 0 4px; font-size: 1.1rem; color: var(--text-primary); font-weight: 700;">${this._esc(res.nickname)}</h4>
                                <p style="margin: 0; font-size: 0.8rem; color: var(--text-muted);">MID: ${res.id}</p>
                                <p style="margin: 4px 0 0; font-size: 0.82rem; color: var(--text-secondary);">${this._esc(res.desc || '暂无简介')}</p>
                            </div>
                        </div>
                        <div style="display: flex; justify-content: flex-end;">
                            <button class="btn btn-primary btn-sm" onclick="BiliDownloadPage.subscribeUser('${res.id}', '${this._esc(res.nickname).replace(/'/g, "\\'")}', '${(res.avatar || '').replace(/'/g, "\\'")}', '${(res.desc || '').replace(/'/g, "\\'")}')">➕ 关注此UP主</button>
                        </div>
                    </div>
                `;
            } else {
                const pages=res.pages||[];
                previewContainer.innerHTML = `<div class="lw-compact-preview"><div class="lw-preview-line">
                    ${res.cover?`<img src="${LinkWorkspace.esc(res.cover)}" alt="" referrerpolicy="no-referrer">`:''}
                    <div style="flex:1;min-width:0"><strong class="lw-row-title">${this._esc(res.title||'B站视频')}</strong><div class="lw-row-meta">${this._esc(res.author||'未知UP主')} · ${pages.length} 项</div></div>
                    <button class="btn btn-secondary btn-sm" onclick="BiliDownloadPage.closePreview()">收起</button>
                    </div><details class="lw-preview-options"><summary>选择分P / 下载选项（${pages.length} 项）</summary>
                    <div style="padding:8px 0"><button class="btn btn-secondary btn-sm" onclick="BiliDownloadPage.selectPreviewAll(true)">全选</button> <button class="btn btn-secondary btn-sm" onclick="BiliDownloadPage.selectPreviewAll(false)">全不选</button></div>
                    ${pages.map(p=>`<label style="display:flex;gap:8px;align-items:center;margin:8px 0"><input class="bili-preview-check" type="checkbox" checked data-page="${p.page}" data-bvid="${LinkWorkspace.esc(p.bvid||res.id)}" data-title="${LinkWorkspace.esc(p.part||p.title||res.title)}" data-cid="${LinkWorkspace.esc(p.cid||'')}" data-bangumi="${p.is_bangumi?'true':'false'}" data-bangumi-title="${LinkWorkspace.esc(p.bangumi_title||'')}" data-published="${LinkWorkspace.esc(p.published||'')}"><span>P${p.page}. ${this._esc(p.part||p.title||res.title)}</span></label>`).join('')}
                    <button id="btn-bili-download-parsed" class="btn btn-primary" onclick="BiliDownloadPage.downloadParsedSelection()">📥 下载所选分P</button>
                    </details></div>`;
            }
            return true;
        } catch (err) {
            if (!currentRequest()) return;
            if(LinkWorkspace.active)LinkWorkspace.notice(LinkWorkspace.active, "解析失败：" + err.message);
            Toast.error('解析失败: ' + err.message);
        } finally {
            if (previewBtn) {
                previewBtn.disabled = false;
                previewBtn.innerHTML = '🔍 解析首个链接预览';
            }
        }
    },

    closePreview() {
        const previewContainer = document.getElementById('bili-download-preview-container');
        if (previewContainer) {
            previewContainer.style.display = 'none';
            previewContainer.innerHTML = '';
        }
    },

    selectPreviewAll(checked) {
        const checkboxes = document.querySelectorAll('.bili-preview-check');
        checkboxes.forEach(cb => {
            cb.checked = !!checked;
        });
    },

    promptQuality(items, onConfirm, onCancel) {
        Modal.open({
            title: '📺 选择下载视频清晰度',
            preventClose: false,
            content: `
                <div style="padding: 10px 0;">
                    <p style="margin-bottom: var(--spacing-md); color: var(--text-muted); font-size: 0.9rem;">请选择本次任务的下载画质：</p>
                    <div style="display: flex; flex-direction: column; gap: 12px;">
                        <label style="display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 0.92rem; color: var(--text-primary);">
                            <input type="radio" name="bili-dl-quality" value="vip" style="width: 16px; height: 16px; accent-color: var(--primary);" checked />
                            <span><strong>1080P 高码率 / 4K</strong> <span style="font-size: 0.78rem; color: var(--text-muted);">(需要登录大会员)</span></span>
                        </label>
                        <label style="display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 0.92rem; color: var(--text-primary);">
                            <input type="radio" name="bili-dl-quality" value="1080p" style="width: 16px; height: 16px; accent-color: var(--primary);" />
                            <span><strong>1080P 普通</strong> <span style="font-size: 0.78rem; color: var(--text-muted);">(需要登录普通账号)</span></span>
                        </label>
                        <label style="display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 0.92rem; color: var(--text-primary);">
                            <input type="radio" name="bili-dl-quality" value="720p" style="width: 16px; height: 16px; accent-color: var(--primary);" />
                            <span><strong>720P 高清</strong> <span style="font-size: 0.78rem; color: var(--text-muted);">(未登录默认)</span></span>
                        </label>
                        <label style="display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 0.92rem; color: var(--text-primary);">
                            <input type="radio" name="bili-dl-quality" value="360p" style="width: 16px; height: 16px; accent-color: var(--primary);" />
                            <span><strong>360P 标清</strong> <span style="font-size: 0.78rem; color: var(--text-muted);">(省流画质)</span></span>
                        </label>
                    </div>
                </div>
            `,
            footer: `
                <button class="btn btn-secondary" id="btn-bili-cancel-dl">取消</button>
                <button class="btn btn-primary" id="btn-bili-confirm-dl">确认下载</button>
            `,
            onOpen: () => {
                document.getElementById('btn-bili-confirm-dl').onclick = async () => {
                    const quality = document.querySelector('input[name="bili-dl-quality"]:checked').value;
                    
                    if (quality === 'vip') {
                        try {
                            const loginStatus = await API.bili.auth.status();
                            if (!loginStatus.logged_in) {
                                Toast.error('下载 VIP / 4K 画质需要登录B站账号，请在右上角“账号登录”中扫码登录');
                                return;
                            }
                            if (!loginStatus.account_info || !loginStatus.account_info.vip_status) {
                                Toast.warning('提示: 您当前登录的账号不是大会员，下载 VIP 画质可能会自动降级');
                            }
                        } catch (e) {
                            console.error('Check login failed', e);
                        }
                    }
                    
                    Modal.close(true);
                    onConfirm(quality);
                };
                document.getElementById('btn-bili-cancel-dl').onclick = () => {
                    Modal.close();
                    if (onCancel) onCancel();
                };
            },
            onClose: () => {
                if (onCancel) onCancel();
            }
        });
    },

    async downloadParsedSelection() {
        App.ensureFFmpeg(() => {
            const root=Router.pageCache.bili_download?.el;
            const boxes=[...(root?.querySelectorAll('.bili-preview-check:checked')||[])];
            if(!boxes.length){Toast.error('请至少选择一个视频进行下载');return;}
            if(!LinkWorkspace.begin('bili_download'))return;
            const items=boxes.map(cb=>({bvid:cb.dataset.bvid,page_num:parseInt(cb.dataset.page,10)||1,title:cb.dataset.title,cid:cb.dataset.cid||'',is_bangumi:cb.dataset.bangumi==='true',bangumi_title:cb.dataset.bangumiTitle||'',published:cb.dataset.published||null,p_title:cb.dataset.title}));
            this.chooseAndStart(items);
        });
    },

    chooseAndStart(items) {
        this.promptQuality(items, async quality=>{
            try {
                const result=await API.bili.downloadBatch(items,quality);
                if(!result.task_started)throw new Error(result.error||'无法启动任务');
                this.closePreview();this.showProgressModal();
            } catch(err){Toast.error('启动下载失败：'+err.message);}
            finally{LinkWorkspace.end('bili_download');}
        },()=>LinkWorkspace.end('bili_download'));
    },

    async subscribeUser(mid, name, avatar, desc) {
        try {
            await API.bili.addAccount({
                mid: mid,
                nickname: name,
                avatar: avatar,
                desc: desc,
                url: `https://space.bilibili.com/${mid}`
            });
            Toast.success('已添加关注UP主');
            this.closePreview();
        } catch (e) {
            Toast.error('关注失败: ' + e.message);
        }
    },

    async startDownload() {
        App.ensureFFmpeg(async () => {
            const text=document.getElementById('bili-urls-input').value.trim();
            if(!text){Toast.error('请输入B站链接');return;}
            if(!LinkWorkspace.begin('bili_download'))return;
            LinkWorkspace.syncStartButton(LinkWorkspace.states.bili_download);
            try {
                const links=DownloadLinks.extract(text).filter(link=>link.platform==='bili');
                const items=[], seen=new Set();
                for(const link of links){
                    const direct=DownloadLinks.biliItem(link.url);
                    let entries=direct?[direct]:[];
                    if(!direct){
                        const detail=await API.bili.detectUrl(link.url);
                        entries=(detail.pages||[]).map(p=>({...p,bvid:p.bvid||detail.id,page_num:p.page||1,title:p.title||p.part||detail.title}));
                        if(!entries.length&&detail.id&&detail.type!=='space')entries=[{bvid:detail.id,page_num:1,title:detail.title}];
                    }
                    for(const item of entries){const id=item.bvid+':'+item.page_num;if(!seen.has(id)){seen.add(id);items.push(item);}}
                }
                if(!items.length)throw new Error('未检测到可下载的视频或分P链接');
                this.chooseAndStart(items);
            } catch(err){Toast.error('启动下载失败：'+err.message);LinkWorkspace.end('bili_download');}
        });
    },

    showProgressModal() {
        this.clearTimer();
        Modal.close();
        LinkWorkspace.track('bili_download', 'current');
    },

    async cancelDownload() {
        try {
            await API.bili.cancelDownload();
            Toast.show('已提交取消请求', 'info');
        } catch (err) {
            Toast.error('取消任务失败: ' + err.message);
        }
    },

    _esc(s) {
        if (!s) return '';
        const div = document.createElement('div');
        div.textContent = s;
        return div.innerHTML;
    }
};
