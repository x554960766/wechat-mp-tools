/**
 * 小红书链接下载组件
 */
const XhsDownloadPage = {
    _pollTimer: null,

    render() {
        return `
            <div class="page-header">
                <div>
                    <h2 class="page-title">小红书链接下载</h2>
                    <p class="page-description">直接粘贴小红书分享文本或笔记链接进行解析并提取下载无水印视频/图片资源。</p>
                </div>
            </div>

            <div class="card" style="margin-bottom: 24px; padding: 20px; background: var(--bg-card); border: 1px solid var(--border-color); border-radius: 12px;">
                <h3 style="margin-bottom: 12px; font-size: 1.1rem; color: var(--text-primary);">粘贴链接进行下载</h3>
                <div style="margin-bottom: 16px;">
                    <textarea id="xhs-urls-input" class="form-control" rows="6" placeholder="支持每行一个链接，例如：
https://www.xiaohongshu.com/explore/65f1a2b3...
也支持直接粘贴带分享文案的文字口令：
“39 复制打开小红书网页版，或者复制这整段话，打开小红书App... http://xhslink.com/xxxxxx”" style="width: 100%; padding: 12px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-input); color: var(--text-primary); resize: vertical; line-height: 1.5; font-size: 0.9rem;"></textarea>
                </div>
                
                <div style="display: flex; gap: 12px; flex-wrap: wrap;">
                    <button class="btn btn-primary" id="btn-xhs-start-download" onclick="XhsDownloadPage.startDownload()">📥 开始批量下载</button>
                    <button class="btn btn-secondary" id="btn-xhs-parse-preview" onclick="XhsDownloadPage.parsePreview()">🔍 解析首个链接预览</button>
                </div>
            </div>

            <div id="xhs-download-preview-container" style="margin-bottom: 24px; display: none;"></div>
        `;
    },

    async init() {
        this.destroy();
    },

    destroy() {
        if (this._pollTimer) {
            clearInterval(this._pollTimer);
            this._pollTimer = null;
        }
    },

    async parsePreview() {
        const input = document.getElementById('xhs-urls-input');
        const text = input.value.trim();
        if (!text) { Toast.error('请输入或粘贴小红书链接'); return false; }
        const token = this._parseToken = (this._parseToken || 0) + 1;
        const epoch = LinkWorkspace.epoch;
        const valid = () => this._parseToken === token && LinkWorkspace.epoch === epoch && Router.currentKey === 'xhs_download' && document.getElementById('xhs-urls-input') === input && input.value.trim() === text;
        const button = document.getElementById('btn-xhs-parse-preview');
        const box = document.getElementById('xhs-download-preview-container');
        button.disabled = true; button.textContent = '解析中…';
        try {
            const res = await API.xhs.parse(text, {showError:false});
            if (!valid()) return;
            const isVideo = res.type === '视频';
            const label = isVideo ? (res.video_watermarked ? '视频（带水印）' : '无水印视频') : `图集 · ${(res.images || []).length} 张`;
            const cover = typeof res.cover === 'string' ? res.cover : '';
            const tagsLine = Array.isArray(res.tags) && res.tags.length
                ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin:6px 0">${res.tags.map(t => `<span style="background:var(--bg-tertiary);color:var(--text-secondary);padding:1px 6px;border-radius:4px;font-size:11px">#${this._esc(t)}</span>`).join('')}</div>`
                : '';
            const statsLine = res.stats && (res.stats.liked !== undefined || res.stats.collected !== undefined)
                ? `<div class="lw-row-meta">赞 ${this._esc(res.stats.liked ?? 0)} · 藏 ${this._esc(res.stats.collected ?? 0)}</div>`
                : '';
            box.style.display = 'block';
            box.innerHTML = `<div class="lw-compact-preview"><div class="lw-preview-line">${cover ? `<img src="${LinkWorkspace.esc(cover)}" alt="" referrerpolicy="no-referrer">` : ''}<div style="flex:1;min-width:0"><strong class="lw-row-title">${this._esc(res.title || '未命名笔记')}</strong><div class="lw-row-meta">${this._esc(res.author?.nickname || '未知作者')} · ${label}${res.publish_time ? ' · '+this._esc(res.publish_time) : ''}</div><details><summary>查看文案与详情</summary><p style="font-size:12px;white-space:pre-wrap">${this._esc(res.desc || '暂无文案')}</p>${tagsLine}${statsLine}</details></div><button class="btn btn-secondary btn-sm" onclick="XhsDownloadPage.closePreview()">收起</button></div>${res.login_required ? `<div class="lw-row-meta">${this._esc(res.login_hint || '未登录时画质可能受限，登录后可获取高清资源。')} <a href="#xhs_login">去登录</a></div>` : ''}</div>`;
            return true;
        } catch (err) {
            if (!valid()) return;
            const loginBtn = err.code === 'login_required'
                ? ' <button class="btn btn-primary btn-sm" style="margin-left:8px" onclick="Router.navigate(\'xhs_login\')">去扫码登录</button>'
                : '';
            box.style.display='block';box.innerHTML=`<div class="lw-notice lw-row-error">解析失败：${this._esc(err.message)}。可登录或更换链接后重试。${loginBtn}</div>`;
            LinkWorkspace.notice(LinkWorkspace.active, '解析失败，请查看下方说明。');
            return false;
        } finally {
            if(this._parseToken===token){button.disabled=false;button.textContent='🔍 解析首个链接预览';}
        }
    },

    closePreview() {
        const previewContainer = document.getElementById('xhs-download-preview-container');
        if (previewContainer) {
            previewContainer.style.display = 'none';
            previewContainer.innerHTML = '';
        }
    },

    async startDownload() {
        const text = document.getElementById('xhs-urls-input').value.trim();
        if (!text) {
            Toast.error('请输入小红书链接');
            return;
        }

        if (!LinkWorkspace.begin('xhs_download')) return;
        const btn = document.getElementById('btn-xhs-start-download');
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<div class="spinner" style="width: 16px; height: 16px; border-width: 2px;"></div> 初始化下载...';
        }

        try {
            const res = await API.xhs.download(text, { showError: false });
            if (res.task_id) {
                // 未登录只给带水印版：不阻断下载，但必须显式告知
                if (res.warning) {
                    Toast.show(this._esc(res.warning), 'warning', 6000, '未登录小红书');
                }
                this.closePreview();
                this.showProgressModal(res.task_id, res.count);
            } else {
                throw new Error('启动任务失败');
            }
        } catch (err) {
            if (err.code === 'login_required') {
                Modal.confirm(
                    '需要登录小红书',
                    `${this._esc(err.message || '未登录小红书，请先扫码登录。')}<br><br>是否立即前往扫码登录页面？`,
                    () => { Router.navigate('xhs_login'); }
                );
            } else {
                Toast.error('启动下载失败: ' + err.message);
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = '📥 开始批量下载';
            }
            LinkWorkspace.end('xhs_download');
        }
    },

    showProgressModal(taskId, total) {
        LinkWorkspace.track('xhs_download', taskId);
    },

    _esc(s) {
        if (!s) return '';
        const div = document.createElement('div');
        div.textContent = s;
        return div.innerHTML;
    }
};
