/**
 * 视频号下载历史页面组件
 */
const ChannelsHistoryPage = {
    history: [],
    loading: false,

    render() {
        return `
            <div class="page-header animate-fade-in">
                <div style="display: flex; justify-content: space-between; align-items: center;">
                    <div>
                        <h2 class="page-title">下载历史</h2>
                        <p class="page-description">查看和管理已成功下载的微信视频号短视频历史记录</p>
                    </div>
                    <div class="btn-group" style="display: flex; gap: 8px; flex-wrap: wrap;">
                        <button class="btn btn-secondary" onclick="ChannelsHistoryPage.exportHistory('csv')">📤 导出 CSV</button>
                        <button class="btn btn-secondary" onclick="ChannelsHistoryPage.exportHistory('json')">📤 导出 JSON</button>
                        <button class="btn btn-secondary" onclick="ChannelsHistoryPage.openFolder()">
                            <svg viewBox="0 0 24 24" fill="none" style="width: 16px; height: 16px; margin-right: 6px;">
                                <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                            </svg>
                            打开下载文件夹
                        </button>
                        <button class="btn btn-secondary" onclick="ChannelsHistoryPage.refresh()">
                            <svg viewBox="0 0 24 24" fill="none" style="width: 16px; height: 16px; margin-right: 6px;">
                                <polyline points="23 4 23 10 17 10" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                                <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                            </svg>
                            刷新
                        </button>
                        <button class="btn btn-error" onclick="ChannelsHistoryPage.clearHistory()">
                            <svg viewBox="0 0 24 24" fill="none" style="width: 16px; height: 16px; margin-right: 6px; color: var(--error);">
                                <polyline points="3 6 5 6 21 6" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                                <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                            </svg>
                            清空历史
                        </button>
                    </div>
                </div>
            </div>

            <div id="channels-downloads-container" class="animate-fade-in">
                <!-- 统计卡片 -->
                <div class="ch-stats-row">
                    <div class="ch-stat-card"><div class="ch-stat-label">已下载项目</div><div class="ch-stat-val" style="color: var(--primary);" id="channels-dl-stat-count">0 个</div></div>
                    <div class="ch-stat-card"><div class="ch-stat-label">视频文件</div><div class="ch-stat-val" id="channels-dl-stat-videos">0 个</div></div>
                    <div class="ch-stat-card"><div class="ch-stat-label">图文 / 音频 / 封面</div><div class="ch-stat-val" id="channels-dl-stat-others">0 个</div></div>
                    <div class="ch-stat-card"><div class="ch-stat-label">累计大小</div><div class="ch-stat-val" id="channels-dl-stat-size">0 MB</div></div>
                </div>

                <!-- 历史记录表格 -->
                <div class="card">
                    <div class="ch-toolbar">
                        <div class="ch-toolbar-group">
                            <input type="text" id="channels-history-search" class="form-input" placeholder="搜索标题、作者或文件名..." style="width:240px;" oninput="ChannelsHistoryPage.renderHistory()">
                            <select id="channels-history-type" class="form-select" style="width:120px;" onchange="ChannelsHistoryPage.renderHistory()">
                                <option value="all">全部类型</option>
                                <option value="视频">视频</option>
                                <option value="图文">图文</option>
                                <option value="音频">音频</option>
                                <option value="封面">封面</option>
                            </select>
                        </div>
                    </div>
                    <div id="channels-downloads-loading" style="text-align: center; padding: var(--spacing-2xl);">
                        <div class="spinner"></div>
                        <p style="margin-top: var(--spacing-md); color: var(--text-muted);">加载中...</p>
                    </div>

                    <div id="channels-downloads-empty" style="display: none; text-align: center; padding: var(--spacing-2xl);">
                        <div style="width: 64px; height: 64px; margin: 0 auto var(--spacing-md); background: rgba(7, 193, 96, 0.1); border-radius: 20px; display: flex; align-items: center; justify-content: center;">
                            <svg viewBox="0 0 24 24" fill="none" style="width: 32px; height: 32px; color: var(--primary);">
                                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                                <polyline points="7 10 12 15 17 10" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                                <line x1="12" y1="15" x2="12" y2="3" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                            </svg>
                        </div>
                        <p style="font-size: 1.1rem; margin-bottom: 8px;">暂无下载历史记录</p>
                        <p style="color: var(--text-muted);">您可以在“网址下载”中输入视频号链接来解析并下载视频</p>
                    </div>

                    <div id="channels-downloads-content" style="display: none; overflow-x: auto;">
                        <table class="table" style="width: 100%; border-collapse: collapse; text-align: left;">
                            <thead>
                                <tr style="border-bottom: 1px solid var(--border-color);">
                                    <th style="padding: 12px var(--spacing-md); color: var(--text-muted); font-weight: 600;">标题</th>
                                    <th style="padding: 12px var(--spacing-md); color: var(--text-muted); font-weight: 600; width: 100px;">类型</th>
                                    <th style="padding: 12px var(--spacing-md); color: var(--text-muted); font-weight: 600; width: 120px;">大小</th>
                                    <th style="padding: 12px var(--spacing-md); color: var(--text-muted); font-weight: 600; width: 180px;">下载时间</th>
                                    <th style="padding: 12px var(--spacing-md); color: var(--text-muted); font-weight: 600; width: 120px; text-align: right;">操作</th>
                                </tr>
                            </thead>
                            <tbody id="channels-downloads-tbody"></tbody>
                        </table>
                    </div>
                </div>
            </div>
        `;
    },

    async init() {
        await this.loadHistory();
    },

    onShow() {
        this.loadHistory();
    },

    async loadHistory() {
        this.loading = true;
        this.showLoading();

        try {
            const data = await API.channels.getHistory();
            this.history = data || [];
            this.renderHistory();
        } catch (err) {
            Toast.error('加载视频号历史记录失败: ' + err.message);
            this.showEmpty();
        } finally {
            this.loading = false;
            this.hideLoading();
        }
    },

    renderHistory() {
        const tbody = document.getElementById('channels-downloads-tbody');
        const empty = document.getElementById('channels-downloads-empty');
        const content = document.getElementById('channels-downloads-content');

        const total = this.history.length;
        const videos = this.history.filter(item => item.type === '视频').length;
        const others = total - videos;
        const totalBytes = this.history.reduce((acc, it) => acc + Number(it.size_bytes || 0), 0);
        const totalSizeLabel = totalBytes >= 1024 * 1024 * 1024
            ? `${(totalBytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
            : `${(totalBytes / (1024 * 1024)).toFixed(1)} MB`;

        document.getElementById('channels-dl-stat-count').textContent = total + ' 个';
        document.getElementById('channels-dl-stat-videos').textContent = videos + ' 个';
        const othersEl = document.getElementById('channels-dl-stat-others');
        if (othersEl) othersEl.textContent = others + ' 个';
        const sizeEl = document.getElementById('channels-dl-stat-size');
        if (sizeEl) sizeEl.textContent = totalSizeLabel;

        const q = (document.getElementById('channels-history-search')?.value || '').trim().toLowerCase();
        const typeFilter = document.getElementById('channels-history-type')?.value || 'all';
        const filtered = this.history.map((item, idx) => ({ item, idx })).filter(({ item }) => {
            if (typeFilter !== 'all' && item.type !== typeFilter) return false;
            if (q && !`${item.title || ''} ${item.author || ''} ${item.path || ''}`.toLowerCase().includes(q)) return false;
            return true;
        });

        if (filtered.length === 0) {
            empty.style.display = 'block';
            content.style.display = 'none';
            return;
        }

        empty.style.display = 'none';
        content.style.display = 'block';

        const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
        tbody.innerHTML = filtered.map(({ item, idx: index }) => {
            const typeStyle = 'background: rgba(7, 193, 96, 0.1); color: var(--primary); padding: 4px 8px; border-radius: 4px; font-size: 0.8rem; font-weight: 500;';

            return `
                <tr style="border-bottom: 1px solid var(--border-color); vertical-align: middle; transition: background 0.2s;" onmouseenter="this.style.background='var(--bg-glass-hover)';" onmouseleave="this.style.background='transparent';">
                    <td style="padding: var(--spacing-md); max-width: 350px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
                        <div style="font-weight: 500; color: var(--text-primary); overflow: hidden; text-overflow: ellipsis;" title="${esc(item.title)}">${esc(item.title)}</div>
                        ${(item.author || item.resolution) ? `<div style="font-size:0.76rem;color:var(--text-muted);margin-top:2px;">${item.author ? `👤 ${esc(item.author)} ` : ''}${item.resolution ? `📐 ${esc(item.resolution)}` : ''}</div>` : ''}
                    </td>
                    <td style="padding: var(--spacing-md);">
                        <span style="${typeStyle}">${esc(item.type)}</span>
                    </td>
                    <td style="padding: var(--spacing-md); color: var(--text-muted); font-size: 0.9rem;">
                        ${esc(item.size || '未知')}
                    </td>
                    <td style="padding: var(--spacing-md); color: var(--text-muted); font-size: 0.9rem;">
                        ${esc(item.time)}
                    </td>
                    <td style="padding: var(--spacing-md); text-align: right; white-space: nowrap;">
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHistoryPage.openFile('${index}')" style="padding: 4px 10px; font-size: 0.85rem; margin-right: 4px;">
                            播放/打开
                        </button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHistoryPage.openParent('${index}')" style="padding: 4px 10px; font-size: 0.85rem; margin-right: 4px;">
                            📂 打开目录
                        </button>
                        ${(item.type === '视频' && App.ffmpegAvailable) ? `
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsHistoryPage.importToTranscode('${index}')" style="padding: 4px 10px; font-size: 0.85rem; background: var(--gradient-primary); color: white;">
                            导入转码
                        </button>
                        ` : ''}
                    </td>
                </tr>
            `;
        }).join('');
    },

    async openFolder() {
        try {
            await API.channels.openFolder();
            Toast.success('已打开视频号下载文件夹');
        } catch (err) {
            Toast.error('打开失败: ' + err.message);
        }
    },

    async openFile(index) {
        const item = this.history[index];
        if (!item || !item.path) {
            Toast.error('无效的下载记录');
            return;
        }

        try {
            await API.channels.openFile(item.path);
            Toast.info('正在打开文件...');
        } catch (err) {
            Toast.error(err.message);
        }
    },

    async openParent(index) {
        const item = this.history[index];
        if (!item || !item.path) {
            Toast.error('无效的下载记录');
            return;
        }

        try {
            await API.channels.openParent(item.path);
            Toast.info('正在打开目录...');
        } catch (err) {
            Toast.error(err.message);
        }
    },

    async clearHistory() {
        Modal.confirm('清空下载历史', '您确定要清空微信视频号下载历史记录吗？（注意：这不会删除您本地已下载的视频文件）', () => {
            Modal.confirm('确认清空', '此操作将永久删除视频号下载历史记录，且不可恢复！确定要继续吗？', async () => {
                try {
                    await API.channels.clearHistory();
                    Toast.success('历史记录已清空');
                    await ChannelsHistoryPage.refresh();
                } catch (err) {
                    Toast.error('清空失败: ' + err.message);
                }
            });
        });
    },

    async refresh() {
        await this.loadHistory();
    },

    async exportHistory(format) {
        try {
            await API.channels.exportData({ scope: 'history', format });
            Toast.success(`已导出下载历史 (${format.toUpperCase()})`);
        } catch (err) {
            Toast.error('导出失败: ' + err.message);
        }
    },

    showLoading() {
        const loading = document.getElementById('channels-downloads-loading');
        if (loading) loading.style.display = 'block';
        const content = document.getElementById('channels-downloads-content');
        if (content) content.style.display = 'none';
        const empty = document.getElementById('channels-downloads-empty');
        if (empty) empty.style.display = 'none';
    },

    hideLoading() {
        const loading = document.getElementById('channels-downloads-loading');
        if (loading) loading.style.display = 'none';
    },

    showEmpty() {
        const empty = document.getElementById('channels-downloads-empty');
        if (empty) empty.style.display = 'block';
        const content = document.getElementById('channels-downloads-content');
        if (content) content.style.display = 'none';
    },

    async importToTranscode(index) {
        const item = this.history[index];
        if (!item || !item.path) {
            Toast.error('无效的视频路径');
            return;
        }
        
        Toast.info('正在解析视频路径...');
        try {
            const res = await API.post('/api/transcode/resolve-path', { path: item.path });
            if (res && res.success && res.path) {
                Toast.success('解析成功，正在跳转到转码页面...');
                setTimeout(() => {
                    Router.navigate(`transcode?path=${encodeURIComponent(res.path)}&name=${encodeURIComponent(res.name)}`);
                }, 500);
            } else {
                Toast.error(res.error || '该下载未包含支持的视频文件');
            }
        } catch (err) {
            Toast.error(err.message || '解析视频路径失败，可能不包含视频文件');
        }
    },

    destroy() {
        this.history = [];
    }
};
