/**
 * 视频号「采集与队列」工作台（下载队列 · 浏览捕获池 · 互动采集库）
 */
const ChannelsHubPage = {
    activeTab: 'queue', // 'queue' | 'browse' | 'collections'
    queueFilter: 'all',
    queueState: { summary: {}, concurrency: 2, paused_all: false, tasks: [] },
    pollTimer: null,
    isVisible: false,

    browseItems: [],
    browseTotal: 0,
    browseSelected: new Set(),

    collectionBucket: 'liked', // 'liked' | 'collected' | 'play_history'
    collectionCounts: { liked: 0, collected: 0, play_history: 0 },
    collectionItems: [],
    collectionSelected: new Set(),

    downloadedIds: new Set(),

    render() {
        return `
            <div class="page-header animate-fade-in" style="display:flex;justify-content:space-between;align-items:center;gap:var(--spacing-md);flex-wrap:wrap;">
                <div>
                    <h2 class="page-title">采集与队列</h2>
                    <p class="page-description">管理后台断点续传下载队列、微信无感浏览捕获池与点赞/收藏/观看历史采集库</p>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap;">
                    <button class="btn btn-secondary" onclick="Router.navigate('channels_login')">🔒 同步助手与诊断</button>
                    <button class="btn btn-secondary" onclick="API.channels.openFolder().then(()=>Toast.success('已打开视频号下载目录')).catch(e=>Toast.error(e.message))">📂 打开下载目录</button>
                </div>
            </div>

            <div class="ch-tabs animate-fade-in">
                <button class="ch-tab active" data-hub-tab="queue" onclick="ChannelsHubPage.switchTab('queue')">
                    📥 下载队列 <span class="ch-tab-badge" id="hub-badge-queue">0</span>
                </button>
                <button class="ch-tab" data-hub-tab="browse" onclick="ChannelsHubPage.switchTab('browse')">
                    👀 浏览捕获池 <span class="ch-tab-badge" id="hub-badge-browse">0</span>
                </button>
                <button class="ch-tab" data-hub-tab="collections" onclick="ChannelsHubPage.switchTab('collections')">
                    ⭐ 互动采集库 <span class="ch-tab-badge" id="hub-badge-collections">0</span>
                </button>
            </div>

            <div id="hub-panel-queue"></div>
            <div id="hub-panel-browse" style="display:none;"></div>
            <div id="hub-panel-collections" style="display:none;"></div>
        `;
    },

    async init(params = {}) {
        this.isVisible = true;
        if (params.tab && ['queue', 'browse', 'collections'].includes(params.tab)) {
            this.activeTab = params.tab;
        }
        if (params.bucket && ['liked', 'collected', 'play_history'].includes(params.bucket)) {
            this.collectionBucket = params.bucket;
        }
        await this.refreshDownloadedIds();
        await this.switchTab(this.activeTab);
        this.refreshTabBadges();
    },

    onShow() {
        this.isVisible = true;
        this.refreshDownloadedIds().then(() => {
            if (this.activeTab === 'queue') this.loadQueue();
            else if (this.activeTab === 'browse') this.loadBrowse();
            else this.loadCollections();
            this.refreshTabBadges();
        });
    },

    async refreshTabBadges() {
        const tasks = [];
        if (this.activeTab !== 'queue') {
            tasks.push(
                API.channels.getQueue('all').then(res => {
                    const s = (res && res.summary) || {};
                    const el = document.getElementById('hub-badge-queue');
                    if (el) el.textContent = (s.downloading || 0) + (s.pending || 0);
                }).catch(() => {})
            );
        }
        if (this.activeTab !== 'browse') {
            tasks.push(
                API.channels.getBrowseHistory({ limit: 1 }).then(res => {
                    const el = document.getElementById('hub-badge-browse');
                    if (el) el.textContent = (res && res.total) || 0;
                }).catch(() => {})
            );
        }
        if (this.activeTab !== 'collections') {
            tasks.push(
                API.channels.getCollections(this.collectionBucket, '').then(res => {
                    const c = (res && res.counts) || {};
                    const el = document.getElementById('hub-badge-collections');
                    if (el) el.textContent = (c.liked || 0) + (c.collected || 0) + (c.play_history || 0);
                }).catch(() => {})
            );
        }
        await Promise.all(tasks);
    },

    onHide() {
        this.isVisible = false;
        this.stopPolling();
    },

    destroy() {
        this.isVisible = false;
        this.stopPolling();
        this.browseSelected.clear();
        this.collectionSelected.clear();
    },

    stopPolling() {
        if (this.pollTimer) {
            clearInterval(this.pollTimer);
            this.pollTimer = null;
        }
    },

    ensurePolling() {
        if (!this.isVisible || this.activeTab !== 'queue') {
            this.stopPolling();
            return;
        }
        const s = this.queueState.summary || {};
        const hasActive = (s.downloading || 0) > 0 || (s.pending || 0) > 0;
        if (hasActive && !this.pollTimer) {
            this.pollTimer = setInterval(() => {
                if (!this.isVisible || this.activeTab !== 'queue') {
                    this.stopPolling();
                    return;
                }
                this.loadQueue(true);
            }, 2500);
        } else if (!hasActive && this.pollTimer) {
            this.stopPolling();
        }
    },

    async switchTab(tab) {
        this.activeTab = tab;
        document.querySelectorAll('[data-hub-tab]').forEach(el => {
            el.classList.toggle('active', el.getAttribute('data-hub-tab') === tab);
        });
        ['queue', 'browse', 'collections'].forEach(t => {
            const p = document.getElementById(`hub-panel-${t}`);
            if (p) p.style.display = t === tab ? 'block' : 'none';
        });
        if (tab === 'queue') {
            await this.loadQueue();
        } else {
            this.stopPolling();
            if (tab === 'browse') await this.loadBrowse();
            else await this.loadCollections();
        }
    },

    async refreshDownloadedIds() {
        try {
            const res = await API.channels.getDownloadedIds();
            this.downloadedIds = new Set((res && res.ids ? res.ids : []).map(String));
        } catch (_) {}
    },

    // ── Tab 1: 下载队列 ───────────────────────────────────────

    async loadQueue(silent = false) {
        try {
            const data = await API.channels.getQueue(this.queueFilter);
            this.queueState = data || { summary: {}, concurrency: 2, tasks: [] };
            this.renderQueue();
            this.ensurePolling();
        } catch (err) {
            if (!silent) Toast.error('加载下载队列失败: ' + err.message);
        }
    },

    renderQueue() {
        const panel = document.getElementById('hub-panel-queue');
        if (!panel) return;
        const s = this.queueState.summary || {};
        const tasks = this.queueState.tasks || [];
        const badge = document.getElementById('hub-badge-queue');
        if (badge) badge.textContent = (s.downloading || 0) + (s.pending || 0);

        const statusLabel = {
            pending: '等待中',
            downloading: '下载中',
            paused: '已暂停',
            completed: '已完成',
            skipped: '已去重跳过',
            failed: '失败',
            cancelled: '已取消',
        };

        const filters = [
            ['all', `全部 (${s.total || 0})`],
            ['downloading', `下载中 (${s.downloading || 0})`],
            ['pending', `等待 (${s.pending || 0})`],
            ['paused', `暂停 (${s.paused || 0})`],
            ['completed', `完成 (${(s.completed || 0) + (s.skipped || 0)})`],
            ['failed', `失败 (${s.failed || 0})`],
        ];

        panel.innerHTML = `
            <div class="ch-stats-row">
                <div class="ch-stat-card"><div class="ch-stat-label">总任务</div><div class="ch-stat-val">${s.total || 0}</div></div>
                <div class="ch-stat-card"><div class="ch-stat-label">下载中</div><div class="ch-stat-val" style="color:#2b6cb0;">${s.downloading || 0}</div></div>
                <div class="ch-stat-card"><div class="ch-stat-label">等待 / 暂停</div><div class="ch-stat-val">${(s.pending || 0) + (s.paused || 0)}</div></div>
                <div class="ch-stat-card"><div class="ch-stat-label">已完成 / 跳过</div><div class="ch-stat-val" style="color:var(--primary);">${(s.completed || 0) + (s.skipped || 0)}</div></div>
                <div class="ch-stat-card"><div class="ch-stat-label">失败</div><div class="ch-stat-val" style="color:var(--error);">${s.failed || 0}</div></div>
            </div>

            <div class="card">
                <div class="ch-toolbar">
                    <div class="ch-toolbar-group">
                        <div class="ch-pills">
                            ${filters.map(([k, lbl]) => `<button class="ch-pill ${this.queueFilter === k ? 'active' : ''}" onclick="ChannelsHubPage.setQueueFilter('${k}')">${lbl}</button>`).join('')}
                        </div>
                    </div>
                    <div class="ch-toolbar-group">
                        <label style="font-size:0.82rem;color:var(--text-secondary);display:flex;align-items:center;gap:6px;">
                            并发数
                            <select class="form-select" style="width:68px;padding:4px 8px;font-size:0.82rem;" onchange="ChannelsHubPage.changeConcurrency(this.value)">
                                ${[1, 2, 3, 4].map(n => `<option value="${n}" ${Number(this.queueState.concurrency) === n ? 'selected' : ''}>${n}</option>`).join('')}
                            </select>
                        </label>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.pauseAll()">⏸ 全部暂停</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.resumeAll()">▶ 全部恢复</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.retryFailed()">🔄 重试失败</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.exportFailed()">📤 导出失败</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.clearFinished()">🧹 清空已完成</button>
                    </div>
                </div>

                ${tasks.length === 0 ? `
                    <div style="text-align:center;padding:48px 16px;color:var(--text-muted);">
                        <div style="font-size:2rem;margin-bottom:8px;">📥</div>
                        <div>当前筛选下暂无下载任务</div>
                        <div style="font-size:0.84rem;margin-top:6px;">可在「作者主页」「浏览捕获池」「互动采集库」或微信端「批量下载」加入队列</div>
                    </div>
                ` : `
                    <div class="ch-queue-list">
                        ${tasks.map(t => {
                            const st = t.status || 'pending';
                            const pct = Number(t.progress || 0);
                            const dur = this.formatDuration(t.duration);
                            const resPath = t.result && t.result.path ? t.result.path : '';
                            return `
                                <div class="ch-queue-item">
                                    ${t.cover_url ? `<img class="ch-queue-thumb" src="${this.esc(t.cover_url)}" onerror="this.style.display='none'">` : ''}
                                    <div class="ch-queue-main">
                                        <div class="ch-queue-title" title="${this.esc(t.title)}">${this.esc(t.title)}</div>
                                        <div class="ch-queue-meta">
                                            <span class="ch-status-pill ${this.esc(st)}">${statusLabel[st] || st}</span>
                                            ${t.author ? `<span>👤 ${this.esc(t.author)}</span>` : ''}
                                            <span>画质: ${this.esc(t.quality || 'default')}</span>
                                            ${t.resolution ? `<span>📐 ${this.esc(t.resolution)}</span>` : ''}
                                            ${dur ? `<span>⏱ ${dur}</span>` : ''}
                                            ${t.downloaded ? `<span>${this.esc(t.downloaded)}${t.total ? ' / ' + this.esc(t.total) : ''}</span>` : ''}
                                            ${t.speed ? `<span style="color:var(--primary);font-weight:600;">${this.esc(t.speed)}</span>` : ''}
                                        </div>
                                        ${(st === 'downloading' || st === 'paused' || pct > 0) ? `
                                            <div class="ch-progress-track"><div class="ch-progress-fill" style="width:${Math.min(100, Math.max(0, pct))}%"></div></div>
                                        ` : ''}
                                        ${t.error ? `<div style="font-size:0.78rem;color:var(--error);margin-top:4px;">错误: ${this.esc(t.error)}</div>` : ''}
                                    </div>
                                    <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
                                        ${(st === 'downloading' || st === 'pending') ? `<button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.queueAction('pause', '${this.esc(t.id)}')">暂停</button>` : ''}
                                        ${st === 'paused' ? `<button class="btn btn-primary btn-sm" onclick="ChannelsHubPage.queueAction('resume', '${this.esc(t.id)}')">继续</button>` : ''}
                                        ${(st === 'failed' || st === 'cancelled') ? `<button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.queueAction('retry', '${this.esc(t.id)}')">重试</button>` : ''}
                                        ${(st === 'downloading' || st === 'pending' || st === 'paused') ? `<button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.queueAction('cancel', '${this.esc(t.id)}')">取消</button>` : ''}
                                        ${resPath ? `<button class="btn btn-secondary btn-sm" onclick="API.channels.openParent(${JSON.stringify(resPath).replace(/"/g, '&quot;')}).catch(()=>{})">📂 定位</button>` : ''}
                                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.queueAction('delete', '${this.esc(t.id)}')" title="移除记录">🗑️</button>
                                    </div>
                                </div>
                            `;
                        }).join('')}
                    </div>
                `}
            </div>
        `;
    },

    async setQueueFilter(filter) {
        this.queueFilter = filter;
        await this.loadQueue();
    },

    async changeConcurrency(val) {
        try {
            await API.channels.setQueueConcurrency(Number(val));
            Toast.success(`队列并发数已设为 ${val}`);
            await this.loadQueue();
        } catch (err) {}
    },

    async queueAction(act, id) {
        try {
            if (act === 'pause') await API.channels.pauseQueueTask(id);
            else if (act === 'resume') await API.channels.resumeQueueTask(id);
            else if (act === 'cancel') await API.channels.cancelQueueTask(id);
            else if (act === 'retry') await API.channels.retryQueueTask(id);
            else if (act === 'delete') await API.channels.deleteQueueTask(id);
            await this.loadQueue();
        } catch (err) {}
    },

    async pauseAll() {
        await API.channels.pauseAllQueue();
        Toast.info('已暂停全部下载任务（保留断点续传分片）');
        await this.loadQueue();
    },

    async resumeAll() {
        await API.channels.resumeAllQueue();
        Toast.success('已恢复下载队列');
        await this.loadQueue();
    },

    async retryFailed() {
        const res = await API.channels.retryFailedQueue();
        Toast.success(`已重新排队 ${res.retried || 0} 个失败任务`);
        await this.loadQueue();
    },

    async clearFinished() {
        const res = await API.channels.clearFinishedQueue();
        Toast.success(`已清理 ${res.removed || 0} 条已完成记录`);
        await this.loadQueue();
    },

    async exportFailed() {
        try {
            await API.channels.exportData({ scope: 'queue_failed', format: 'json' });
            Toast.success('已导出失败任务清单');
        } catch (err) {
            Toast.error('导出失败: ' + err.message);
        }
    },

    // ── Tab 2: 浏览捕获池 ─────────────────────────────────────

    async loadBrowse() {
        const q = document.getElementById('hub-browse-q')?.value.trim() || '';
        const mediaType = document.getElementById('hub-browse-type')?.value || 'all';
        try {
            const res = await API.channels.getBrowseHistory({ q, media_type: mediaType, limit: 200 });
            this.browseItems = (res && res.items) || [];
            this.browseTotal = (res && res.total) || this.browseItems.length;
            const badge = document.getElementById('hub-badge-browse');
            if (badge) badge.textContent = this.browseTotal;
            this.renderBrowse();
        } catch (err) {
            Toast.error('加载浏览捕获池失败: ' + err.message);
        }
    },

    renderBrowse() {
        const panel = document.getElementById('hub-panel-browse');
        if (!panel) return;
        const curQ = document.getElementById('hub-browse-q')?.value || '';
        const curType = document.getElementById('hub-browse-type')?.value || 'all';

        panel.innerHTML = `
            <div class="card">
                <div class="ch-toolbar">
                    <div class="ch-toolbar-group">
                        <input id="hub-browse-q" class="form-input" value="${this.esc(curQ)}" placeholder="搜索标题、作者、ID..." style="width:220px;" onkeydown="if(event.key==='Enter') ChannelsHubPage.loadBrowse()">
                        <select id="hub-browse-type" class="form-select" style="width:110px;" onchange="ChannelsHubPage.loadBrowse()">
                            <option value="all" ${curType === 'all' ? 'selected' : ''}>全部类型</option>
                            <option value="video" ${curType === 'video' ? 'selected' : ''}>视频</option>
                            <option value="picture" ${curType === 'picture' ? 'selected' : ''}>图文</option>
                        </select>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.loadBrowse()">🔍 搜索</button>
                    </div>
                    <div class="ch-toolbar-group">
                        <select id="hub-browse-quality" class="form-select" style="width:130px;font-size:0.82rem;">
                            <option value="default">默认画质</option>
                            <option value="raw">原始原画</option>
                            <option value="h265">H265 极高</option>
                            <option value="h264">H264 兼容</option>
                        </select>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.selectAllIn('browse')">全选</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.selectUndownloadedIn('browse')">仅选未下载</button>
                        <button class="btn btn-primary btn-sm" onclick="ChannelsHubPage.enqueueSelectedFrom('browse')">📥 批量加入队列 (${this.browseSelected.size})</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.exportScope('browse', 'csv')">导出 CSV</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.exportScope('browse', 'json')">导出 JSON</button>
                        <button class="btn btn-secondary btn-sm" style="color:var(--error);" onclick="ChannelsHubPage.clearBrowse()">清空</button>
                    </div>
                </div>

                ${this.browseItems.length === 0 ? `
                    <div style="text-align:center;padding:48px 16px;color:var(--text-muted);">
                        <div style="font-size:2rem;margin-bottom:8px;">👀</div>
                        <div>暂无浏览捕获记录</div>
                        <div style="font-size:0.84rem;margin-top:6px;">开启「同步助手」并在 PC 微信浏览视频号时，刷过的作品会自动无感收录到此池中</div>
                    </div>
                ` : `
                    <div class="ch-media-grid">
                        ${this.browseItems.map(item => this.renderMediaCard(item, 'browse')).join('')}
                    </div>
                `}
            </div>
        `;
    },

    // ── Tab 3: 互动采集库 ─────────────────────────────────────

    async loadCollections() {
        const q = document.getElementById('hub-col-q')?.value.trim() || '';
        try {
            const res = await API.channels.getCollections(this.collectionBucket, q);
            this.collectionCounts = (res && res.counts) || { liked: 0, collected: 0, play_history: 0 };
            this.collectionItems = (res && res.items) || [];
            const totalAll = (this.collectionCounts.liked || 0) + (this.collectionCounts.collected || 0) + (this.collectionCounts.play_history || 0);
            const badge = document.getElementById('hub-badge-collections');
            if (badge) badge.textContent = totalAll;
            this.renderCollections();
        } catch (err) {
            Toast.error('加载互动采集库失败: ' + err.message);
        }
    },

    renderCollections() {
        const panel = document.getElementById('hub-panel-collections');
        if (!panel) return;
        const c = this.collectionCounts;
        const curQ = document.getElementById('hub-col-q')?.value || '';

        panel.innerHTML = `
            <div class="card">
                <div class="ch-toolbar">
                    <div class="ch-toolbar-group">
                        <div class="ch-pills">
                            <button class="ch-pill ${this.collectionBucket === 'liked' ? 'active' : ''}" onclick="ChannelsHubPage.switchBucket('liked')">👍 我的点赞 (${c.liked || 0})</button>
                            <button class="ch-pill ${this.collectionBucket === 'collected' ? 'active' : ''}" onclick="ChannelsHubPage.switchBucket('collected')">⭐ 我的收藏 (${c.collected || 0})</button>
                            <button class="ch-pill ${this.collectionBucket === 'play_history' ? 'active' : ''}" onclick="ChannelsHubPage.switchBucket('play_history')">🕘 观看历史 (${c.play_history || 0})</button>
                        </div>
                        <input id="hub-col-q" class="form-input" value="${this.esc(curQ)}" placeholder="搜索标题、作者..." style="width:200px;" onkeydown="if(event.key==='Enter') ChannelsHubPage.loadCollections()">
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.loadCollections()">🔍 搜索</button>
                    </div>
                    <div class="ch-toolbar-group">
                        <select id="hub-collections-quality" class="form-select" style="width:130px;font-size:0.82rem;">
                            <option value="default">默认画质</option>
                            <option value="raw">原始原画</option>
                            <option value="h265">H265 极高</option>
                            <option value="h264">H264 兼容</option>
                        </select>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.selectAllIn('collections')">全选</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.selectUndownloadedIn('collections')">仅选未下载</button>
                        <button class="btn btn-primary btn-sm" onclick="ChannelsHubPage.enqueueSelectedFrom('collections')">📥 加入队列 (${this.collectionSelected.size})</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.exportScope('collections', 'csv')">导出 CSV</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.exportScope('collections', 'json')">导出 JSON</button>
                        <button class="btn btn-secondary btn-sm" style="color:var(--error);" onclick="ChannelsHubPage.clearCollections()">清空当前分组</button>
                    </div>
                </div>

                ${this.collectionItems.length === 0 ? `
                    <div style="text-align:center;padding:48px 16px;color:var(--text-muted);">
                        <div style="font-size:2rem;margin-bottom:8px;">⭐</div>
                        <div>当前分组暂无已采集作品</div>
                        <div style="font-size:0.84rem;margin-top:6px;">开启同步助手并在微信内打开视频号后，点击右下角悬浮面板的「👍 点赞」「⭐ 收藏」或「🕘 历史」即可低风控增量采集</div>
                    </div>
                ` : `
                    <div class="ch-media-grid">
                        ${this.collectionItems.map(item => this.renderMediaCard(item, 'collections')).join('')}
                    </div>
                `}
            </div>
        `;
    },

    async switchBucket(bucket) {
        this.collectionBucket = bucket;
        this.collectionSelected.clear();
        await this.loadCollections();
    },

    // ── 共享卡片渲染与批量动作 ─────────────────────────────────

    renderMediaCard(item, scope) {
        const set = scope === 'browse' ? this.browseSelected : this.collectionSelected;
        const checked = set.has(item.id);
        const isDone = this.downloadedIds.has(String(item.id || ''));
        const dur = this.formatDuration(item.duration_ms || item.duration);
        const isPic = item.media_type === 'picture';
        const defaultCover = "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%23ccc'><path d='M21 3H3c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h18c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zM5 17l3.5-4.5 2.5 3.01L14.5 11l4.5 6H5z'/></svg>";

        return `
            <div class="ch-media-card ${checked ? 'selected' : ''}" onclick="ChannelsHubPage.toggleCard('${scope}', '${this.esc(item.id)}')">
                <div class="ch-cover-wrap">
                    <img src="${this.esc(item.cover_url)}" alt="${this.esc(item.description)}" onerror="this.src='${defaultCover}';">
                    <div class="ch-overlay-tl" onclick="event.stopPropagation()">
                        <input type="checkbox" ${checked ? 'checked' : ''} onchange="ChannelsHubPage.toggleCard('${scope}', '${this.esc(item.id)}')" style="width:18px;height:18px;cursor:pointer;">
                    </div>
                    <div class="ch-overlay-tr">
                        <span class="ch-overlay-pill ${isPic ? 'pic' : ''}">${isPic ? '图文' : '视频'}</span>
                        ${isDone ? '<span class="ch-overlay-pill ok">已下载</span>' : ''}
                    </div>
                    <div class="ch-overlay-bl">
                        ${dur ? `<span class="ch-overlay-pill">⏱ ${dur}</span>` : ''}
                        ${item.resolution ? `<span class="ch-overlay-pill">${this.esc(item.resolution)}</span>` : ''}
                    </div>
                </div>
                <div style="padding:12px;display:flex;flex-direction:column;flex:1;justify-content:space-between;">
                    <div>
                        <div style="font-size:0.9rem;font-weight:600;line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;" title="${this.esc(item.description)}">${this.esc(item.description || '无标题')}</div>
                        <div style="font-size:0.78rem;color:var(--text-secondary);margin-top:4px;">👤 ${this.esc(item.author || '未知作者')}</div>
                        <div class="ch-meta-stats">
                            ${item.like_count ? `<span>👍 ${item.like_count}</span>` : ''}
                            ${item.comment_count ? `<span>💬 ${item.comment_count}</span>` : ''}
                            ${item.fav_count ? `<span>❤️ ${item.fav_count}</span>` : ''}
                            ${item.seen_count > 1 ? `<span>👀 浏览${item.seen_count}次</span>` : ''}
                        </div>
                    </div>
                    <div style="display:flex;gap:6px;border-top:1px solid var(--border-color);padding-top:8px;" onclick="event.stopPropagation()">
                        <button class="btn btn-primary btn-sm" style="flex:1;" onclick="ChannelsHubPage.enqueueOne('${scope}', '${this.esc(item.id)}')">📥 加入队列</button>
                        ${item.username ? `<button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.favAuthor('${scope}', '${this.esc(item.id)}')" title="收藏作者">⭐ 作者</button>` : ''}
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHubPage.removeOne('${scope}', '${this.esc(item.id)}')" title="移除">🗑️</button>
                    </div>
                </div>
            </div>
        `;
    },

    toggleCard(scope, id) {
        const set = scope === 'browse' ? this.browseSelected : this.collectionSelected;
        if (set.has(id)) set.delete(id);
        else set.add(id);
        if (scope === 'browse') this.renderBrowse();
        else this.renderCollections();
    },

    selectAllIn(scope) {
        const items = scope === 'browse' ? this.browseItems : this.collectionItems;
        const set = scope === 'browse' ? this.browseSelected : this.collectionSelected;
        if (set.size === items.length) set.clear();
        else items.forEach(it => set.add(it.id));
        if (scope === 'browse') this.renderBrowse();
        else this.renderCollections();
    },

    selectUndownloadedIn(scope) {
        const items = scope === 'browse' ? this.browseItems : this.collectionItems;
        const set = scope === 'browse' ? this.browseSelected : this.collectionSelected;
        set.clear();
        items.forEach(it => {
            if (!this.downloadedIds.has(String(it.id || ''))) set.add(it.id);
        });
        if (scope === 'browse') this.renderBrowse();
        else this.renderCollections();
    },

    _buildQueuePayload(item, quality) {
        return {
            work_id: item.id,
            url: item.video_url || item.video_url_h265 || item.video_url_h264 || '',
            video_url: item.video_url || '',
            video_url_h264: item.video_url_h264 || '',
            video_url_h265: item.video_url_h265 || '',
            description: item.description || '',
            createtime: String(item.createtime || ''),
            decrypt_key: item.decode_key || '',
            author: item.author || '',
            type: item.media_type === 'picture' ? 'picture' : '',
            files: item.media_type === 'picture' ? (item.files || []) : undefined,
            bgm_url: item.bgm_url || '',
            cover_url: item.cover_url || '',
            duration: Number(item.duration_ms || 0),
            resolution: item.resolution || '',
            quality: quality || 'default',
        };
    },

    async enqueueOne(scope, id) {
        const items = scope === 'browse' ? this.browseItems : this.collectionItems;
        const item = items.find(it => it.id === id);
        if (!item) return;
        const quality = document.getElementById(`hub-${scope}-quality`)?.value || 'default';
        try {
            const res = await API.channels.enqueueQueue([this._buildQueuePayload(item, quality)], false);
            Toast.success(`已加入下载队列（新增 ${res.added || 0}，去重跳过 ${res.dedup_skipped || 0}）`);
        } catch (err) {}
    },

    async enqueueSelectedFrom(scope) {
        const items = scope === 'browse' ? this.browseItems : this.collectionItems;
        const set = scope === 'browse' ? this.browseSelected : this.collectionSelected;
        const chosen = items.filter(it => set.has(it.id));
        if (!chosen.length) {
            Toast.warning('请先勾选至少一个作品');
            return;
        }
        const quality = document.getElementById(`hub-${scope}-quality`)?.value || 'default';
        const payloads = chosen.map(it => this._buildQueuePayload(it, quality));
        try {
            const res = await API.channels.enqueueQueue(payloads, false);
            Toast.success(`已提交 ${res.added || 0} 个任务到下载队列（跳过重复 ${res.dedup_skipped || 0} 个）`);
            set.clear();
            await this.switchTab('queue');
        } catch (err) {}
    },

    async favAuthor(scope, id) {
        const items = scope === 'browse' ? this.browseItems : this.collectionItems;
        const item = items.find(it => it.id === id);
        if (!item || !item.username) return;
        try {
            await API.channels.addFavorite({
                username: item.username,
                nickname: item.author || item.username,
                head_img_url: item.avatar_url || '',
                video_url: item.video_url || '',
            });
            Toast.success(`已收藏作者: ${item.author || item.username}`);
        } catch (err) {}
    },

    async removeOne(scope, id) {
        if (scope === 'browse') {
            await API.channels.deleteBrowseHistory([id]);
            this.browseSelected.delete(id);
            await this.loadBrowse();
        } else {
            await API.channels.clearCollections(this.collectionBucket, [id]);
            this.collectionSelected.delete(id);
            await this.loadCollections();
        }
    },

    async clearBrowse() {
        Modal.confirm('清空浏览捕获池', '确定要清空所有浏览捕获记录吗？', async () => {
            await API.channels.clearBrowseHistory();
            this.browseSelected.clear();
            Toast.success('已清空浏览捕获池');
            await this.loadBrowse();
        });
    },

    async clearCollections() {
        Modal.confirm('清空采集分组', '确定要清空当前互动采集分组的所有记录吗？', async () => {
            await API.channels.clearCollections(this.collectionBucket);
            this.collectionSelected.clear();
            Toast.success('已清空当前分组');
            await this.loadCollections();
        });
    },

    async exportScope(scope, format) {
        try {
            await API.channels.exportData({
                scope,
                format,
                bucket: this.collectionBucket,
            });
            Toast.success(`已导出 ${format.toUpperCase()} 文件`);
        } catch (err) {
            Toast.error('导出失败: ' + err.message);
        }
    },

    formatDuration(ms) {
        const sec = Math.floor(Number(ms || 0) / 1000);
        if (!sec || sec <= 0) return '';
        const m = Math.floor(sec / 60);
        const s = sec % 60;
        return `${m}:${String(s).padStart(2, '0')}`;
    },

    esc(s) {
        if (!s) return '';
        const div = document.createElement('div');
        div.textContent = String(s);
        return div.innerHTML;
    },
};
