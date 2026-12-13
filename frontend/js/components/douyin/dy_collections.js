const DyCollectionsPage = {
    videos: [], cursor: 0, loading: false, hasMore: true, selectedFolderId: '', folders: [],
    locations: {}, downloads: new Map(), generation: 0, controller: null,

    escape(value) { return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); },
    validId(value) { return /^[0-9]{6,32}$/.test(String(value ?? '')); },
    imageUrl(value) {
        try { const url = new URL(value); return ['https:', 'http:'].includes(url.protocol) ? this.escape(url.href) : ''; }
        catch (_) { return ''; }
    },
    async request(path, body, signal) {
        const res = await fetch('/api/douyin' + path, {method: body === undefined ? 'GET' : 'POST',
            headers: body === undefined ? {} : {'Content-Type':'application/json'},
            body: body === undefined ? undefined : JSON.stringify(body), signal});
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || '请求失败，请重试');
        return data;
    },
    render() {
        return `<section class="dyc-page">
            <div class="page-header dyc-header"><div><h2 class="page-title">收藏视频</h2>
                <p class="page-description">浏览收藏，下载后可直接定位本地文件</p></div>
                <div class="dyc-header-actions"><button class="btn btn-secondary btn-sm" onclick="DyCollectionsPage.openFolder()">打开下载文件夹</button>
                    <button class="btn btn-primary btn-sm" onclick="DyCollectionsPage.refresh()">刷新</button></div></div>
            <div class="dyc-controls"><label for="dy-collection-folder-select">当前收藏夹</label>
                <select id="dy-collection-folder-select" onchange="DyCollectionsPage.onFolderChange(this.value)"><option value="">全部收藏</option></select>
                <span id="dyc-count" class="dyc-count"></span></div>
            <div id="dyc-notice" class="dyc-notice" role="status"></div>
            <div id="dyc-grid" class="dyc-grid"></div>
            <div id="dyc-loading" class="dyc-empty" hidden><div class="spinner"></div><p>正在加载收藏…</p></div>
            <div id="dyc-empty" class="dyc-empty" hidden>当前收藏夹暂无内容</div>
            <div id="dyc-loadmore" class="dyc-loadmore" hidden><button class="btn btn-secondary" onclick="DyCollectionsPage.loadMore()">加载更多</button></div>
        </section>`;
    },
    async init() {
        this.videos = []; this.cursor = 0; this.hasMore = true; this.locations = {};
        await this.loadFolders();
        await this.loadFeed(true);
    },
    onShow() { return this.videos.length ? this.refreshLocations() : this.loadFeed(true); },
    onHide() { this.controller?.abort(); },
    notice(message) { const el = document.getElementById('dyc-notice'); if (el) el.textContent = message; },
    async loadFolders() {
        try {
            const data = await this.request('/collects/list?count=50');
            this.folders = data.collects_list || data.collect_list || [];
            const select = document.getElementById('dy-collection-folder-select');
            if (!select) return;
            select.innerHTML = '<option value="">全部收藏</option>' + this.folders.map(folder => {
                const id = folder.collects_id_str || folder.collect_id_str || folder.id_str || folder.collects_id || folder.collect_id || folder.id;
                const name = folder.collects_name || folder.collect_name || folder.name || folder.title || '未命名收藏夹';
                return `<option value="${this.escape(id)}">${this.escape(name)}</option>`;
            }).join('');
            select.value = this.selectedFolderId;
            if (select.value !== this.selectedFolderId) this.selectedFolderId = '';
        } catch (_) { this.notice('收藏夹列表暂时不可用，仍可浏览全部收藏。'); }
    },
    onFolderChange(id) { this.selectedFolderId = id; return this.loadFeed(true); },
    async refresh() { await this.loadFolders(); await this.loadFeed(true); },
    loadMore() { if (!this.loading && this.hasMore) return this.loadFeed(false); },
    async loadFeed(reset) {
        if (!reset && this.loading) return;
        this.controller?.abort(); this.controller = new AbortController();
        const generation = ++this.generation;
        if (reset) { this.videos = []; this.cursor = 0; this.hasMore = true; this.renderVideos(); }
        this.loading = true;
        document.getElementById('dyc-loading').hidden = false;
        const more = document.querySelector('#dyc-loadmore button'); if (more) more.disabled = true;
        this.notice('');
        try {
            const path = this.selectedFolderId
                ? `/collects/video/list?collect_id=${encodeURIComponent(this.selectedFolderId)}&count=18&cursor=${encodeURIComponent(this.cursor)}`
                : `/collected?count=18&cursor=${encodeURIComponent(this.cursor)}`;
            const data = await this.request(path, undefined, this.controller.signal);
            if (generation !== this.generation) return;
            const seen = new Set(this.videos.map(v => String(v.aweme_id)));
            this.videos.push(...(data.aweme_list || []).filter(v => this.validId(v.aweme_id) && !seen.has(String(v.aweme_id))));
            this.cursor = data.max_cursor || 0; this.hasMore = Boolean(data.has_more);
            this.renderVideos();
            await this.refreshLocations();
        } catch (error) {
            if (error.name !== 'AbortError' && generation === this.generation) this.notice(error.message + '；可以点击刷新重试。');
        } finally {
            if (generation === this.generation) {
                this.loading = false;
                const loading = document.getElementById('dyc-loading'); if (loading) loading.hidden = true;
                if (more) more.disabled = false;
                this.renderVideos();
            }
        }
    },
    async refreshLocations() {
        const ids = [...new Set(this.videos.map(v => String(v.aweme_id)))];
        if (!ids.length) return;
        try {
            for (let start = 0; start < ids.length; start += 100) {
                const data = await this.request('/download-locations', {aweme_ids: ids.slice(start, start + 100)});
                Object.assign(this.locations, data.locations);
            }
            this.renderVideos();
        } catch (_) { this.notice('本地下载状态读取失败；请刷新后再定位文件。'); }
    },
    renderVideos() {
        const grid = document.getElementById('dyc-grid'); if (!grid) return;
        grid.innerHTML = this.videos.map(v => this.renderVideoCard(v)).join('');
        document.getElementById('dyc-empty').hidden = this.videos.length > 0 || this.loading;
        document.getElementById('dyc-loadmore').hidden = !this.hasMore || !this.videos.length;
        document.getElementById('dyc-count').textContent = this.videos.length ? `已显示 ${this.videos.length} 条` : '';
    },
    renderVideoCard(video) {
        const id = String(video.aweme_id), title = video.desc || '无标题';
        const cover = this.imageUrl(video.video?.cover?.url_list?.[0] || video.images?.[0]?.url_list?.[0]);
        const location = this.locations[id], download = this.downloads.get(id);
        const busy = download?.state === 'downloading';
        const available = Boolean(location?.available);
        const isImage = Boolean(video.images?.length);
        let status = location?.state === 'missing' ? '文件已移动或删除' : location?.state === 'partial' ? `部分文件缺失 · 剩余 ${location.file_count} 个` :
            available ? (location.kind === 'directory' ? `已下载 · ${location.file_count} 个文件` : '已下载') : '未下载';
        if (download) status = download.state === 'downloading' ? '下载中…' : download.state === 'failed' ? '下载失败，请重试' : status;
        const locateLabel = location?.kind === 'directory' ? '打开图集文件夹' : /Mac/.test(navigator.platform) ? '在 Finder 中显示' : '在文件夹中显示';
        return `<article class="dyc-card" data-aweme-id="${id}">
            <a class="dyc-cover" href="https://www.douyin.com/${isImage ? 'note' : 'video'}/${id}" target="_blank" rel="noopener noreferrer" aria-label="查看原作品：${this.escape(title)}">
                ${cover ? `<img src="${cover}" alt="" loading="lazy" onerror="this.hidden=true">` : '<span>暂无封面</span>'}
                <span class="dyc-duration">${isImage ? `${video.images.length} 张图片` : this.formatDuration(video.video?.duration)}</span></a>
            <div class="dyc-card-body"><button class="dyc-title" onclick="DyCollectionsPage.showTitle('${id}')" title="${this.escape(title)}">${this.escape(title)}</button>
                <div class="dyc-author" title="${this.escape(video.author?.nickname || '未知作者')}">${this.escape(video.author?.nickname || '未知作者')}</div>
                <div class="dyc-stats"><span>点赞 ${this.formatNumber(video.statistics?.digg_count)}</span><span>评论 ${this.formatNumber(video.statistics?.comment_count)}</span></div>
                <div class="dyc-status ${available ? 'is-saved' : ''}" role="status" title="${this.escape(download?.error || status)}">${this.escape(status)}</div>
                <div class="dyc-actions"><button class="btn btn-primary btn-sm" onclick="DyCollectionsPage.downloadVideo('${id}')" ${busy ? 'disabled' : ''}>${busy ? '正在下载…' : available ? '重新下载' : location?.state === 'missing' || download?.state === 'failed' ? '重新下载' : isImage ? '下载图集' : '下载视频'}</button>
                    <button class="btn btn-secondary btn-sm" onclick="DyCollectionsPage.reveal('${id}')" ${!available || busy ? 'disabled' : ''}>${locateLabel}</button></div>
            </div></article>`;
    },
    showTitle(id) {
        const item = this.videos.find(v => String(v.aweme_id) === id); if (!item) return;
        Modal.open({title:'作品完整标题', content:`<p style="white-space:pre-wrap;overflow-wrap:anywhere">${this.escape(item.desc || '无标题')}</p>`});
    },
    async downloadVideo(id) {
        if (!this.validId(id) || this.downloads.get(id)?.state === 'downloading') return;
        this.downloads.set(id, {state:'downloading'}); this.renderVideos();
        try {
            const data = await this.request('/download-single', {url:id});
            if (data.task_started) throw new Error('任务已在后台启动，请到下载页面查看进度');
            if (data.data?.location) this.locations[id] = data.data.location;
            this.downloads.delete(id);
            await this.refreshLocations();
            Toast.show(this.locations[id]?.available ? '下载完成，可在卡片中定位文件' : '下载完成，请到下载历史查看保存位置', 'success');
        } catch (error) {
            this.downloads.set(id, {state:'failed', error:error.message});
            Toast.show(this.escape(error.message), 'error');
        } finally { this.renderVideos(); }
    },
    async reveal(id) {
        try { const data = await this.request('/reveal-download', {aweme_id:id}); Toast.show(data.message, 'success'); }
        catch (error) { Toast.show(this.escape(error.message), 'error'); }
        finally { await this.refreshLocations(); }
    },
    async openFolder() {
        try { await this.request('/open-folder', {}); }
        catch (error) { Toast.show(this.escape(error.message), 'error'); }
    },
    formatNumber(value) {
        const n = Number(value) || 0;
        return n >= 10000 ? `${(n / 10000).toFixed(1)}万` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
    },
    formatDuration(ms) {
        const total = Math.floor((Number(ms) || 0) / 1000), mins = Math.floor(total / 60), secs = total % 60;
        return `${String(mins).padStart(2,'0')}:${String(secs).padStart(2,'0')}`;
    }
};
