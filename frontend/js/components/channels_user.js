/**
 * 视频号作者主页组件
 */
const ChannelsUserPage = {
    username: '',
    authorInfo: null,
    videos: [],
    history: [],
    downloadedById: {},
    selectedIds: new Set(),
    filterQuery: '',
    filterType: 'all',
    filterStatus: 'all',
    sortBy: 'newest',
    isDownloadingBatch: false,
    isBatchDownloadingCanceled: false,

    render() {
        return `
            <div id="channels-user-page-container">
                <!-- 创作者详情视图 -->
                <div id="channels-user-profile-section" style="display: none;">
                    <div class="page-header animate-fade-in" style="display: flex; justify-content: space-between; align-items: center; gap: var(--spacing-md); flex-wrap: wrap;">
                        <div>
                            <h2 class="page-title">作者主页</h2>
                            <p class="page-description">查看创作者已解析的作品、批量粘贴视频链接进行解析 and 收藏管理。</p>
                        </div>
                        <button class="btn btn-secondary" onclick="Router.navigate('channels_user')" style="display: flex; align-items: center; gap: 6px; font-weight: 500;">
                            ⬅ 返回作者列表
                        </button>
                    </div>

                    <!-- 作者信息头部卡片 -->
                    <div id="channels-user-header-card" class="card animate-fade-in" style="margin-top: var(--spacing-lg); margin-bottom: var(--spacing-lg);">
                        <div style="display: flex; gap: var(--spacing-lg); align-items: center; flex-wrap: wrap; padding: var(--spacing-sm);">
                            <img id="channels-user-avatar" src="" alt="作者头像" 
                                 style="width: 80px; height: 80px; border-radius: 50%; object-fit: cover; border: 3px solid rgba(7, 193, 96, 0.2);"
                                 onerror="this.src='data:image/svg+xml;utf8,<svg xmlns=\\'http://www.w3.org/2000/svg\\' viewBox=\\'0 0 24 24\\' fill=\\'%23888\\'><path d=\\'M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4zm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z\\'/></svg>'">
                            <div style="flex: 1; min-width: 250px;">
                                <h2 id="channels-user-nickname" style="font-size: 1.4rem; font-weight: 700; margin: 0; display: flex; align-items: center; gap: 8px;">加载中...</h2>
                                <p id="channels-user-id-text" style="font-family: monospace; font-size: 0.85rem; color: var(--text-muted); margin: 6px 0 0 0; word-break: break-all;">ID: -</p>
                            </div>
                            <div style="display: flex; gap: var(--spacing-sm); align-items: center;">
                                <button class="btn btn-secondary" onclick="ChannelsUserPage.loadAuthorVideos()" style="font-weight: 500; display: flex; align-items: center; gap: 6px;">
                                    🔄 刷新作品
                                </button>
                                <button class="btn btn-secondary" onclick="ChannelsUserPage.toggleFavoriteStatus()" id="btn-user-fav-toggle" style="font-weight: 500;">
                                    💚 取消收藏
                                </button>
                                <button class="btn btn-primary" onclick="ChannelsUserPage.openFolder()" style="font-weight: 500;">
                                    📂 浏览本地文件
                                </button>
                            </div>
                        </div>
                    </div>

                    <!-- 作品管理卡片 -->
                    <div class="card animate-fade-in">
                        <!-- 头部操作栏 -->
                        <div class="ch-toolbar">
                            <div class="ch-toolbar-group">
                                <input type="checkbox" id="check-all-videos" onchange="ChannelsUserPage.toggleSelectAll(this)" style="width: 18px; height: 18px; cursor: pointer;">
                                <label for="check-all-videos" style="font-weight: 600; cursor: pointer; user-select: none;">全选</label>
                                <button class="btn btn-secondary btn-sm" onclick="ChannelsUserPage.selectUndownloaded()" style="font-size:0.8rem;">仅选未下载</button>
                                <span id="selected-summary-text" style="font-size: 0.85rem; color: var(--text-muted);">已选 0 个作品</span>
                            </div>
                            <div class="ch-toolbar-group">
                                <input type="text" id="user-filter-q" class="form-input" placeholder="搜索作品标题..." style="width:170px;padding:5px 10px;font-size:0.82rem;" oninput="ChannelsUserPage.onFilterChange()">
                                <select id="user-filter-type" class="form-select" style="width:96px;padding:5px 8px;font-size:0.82rem;" onchange="ChannelsUserPage.onFilterChange()">
                                    <option value="all">全部类型</option>
                                    <option value="video">视频</option>
                                    <option value="picture">图文</option>
                                </select>
                                <select id="user-filter-status" class="form-select" style="width:96px;padding:5px 8px;font-size:0.82rem;" onchange="ChannelsUserPage.onFilterChange()">
                                    <option value="all">全部状态</option>
                                    <option value="undownloaded">未下载</option>
                                    <option value="downloaded">已下载</option>
                                </select>
                                <select id="user-sort-by" class="form-select" style="width:105px;padding:5px 8px;font-size:0.82rem;" onchange="ChannelsUserPage.onFilterChange()">
                                    <option value="newest">最新发布</option>
                                    <option value="likes">最多点赞</option>
                                    <option value="duration">最长时长</option>
                                </select>
                                <select id="user-quality-select" class="form-select" style="font-size: 0.82rem; padding: 5px 8px; width: 138px;">
                                    <option value="raw">原始视频 (原画)</option>
                                    <option value="h265">H265 极高画质</option>
                                    <option value="h264">H264 标准兼容</option>
                                    <option value="default" selected>默认画质</option>
                                </select>
                                <label style="font-size:0.8rem;display:flex;align-items:center;gap:4px;color:var(--text-secondary);" title="勾选后忽略已下载记录强制重新入队">
                                    <input type="checkbox" id="user-force-redownload"> 强下
                                </label>
                                <button class="btn btn-primary btn-sm" id="btn-batch-download" onclick="ChannelsUserPage.downloadSelected()" style="font-size: 0.84rem; padding: 6px 14px; font-weight: 500;" disabled>
                                    📥 加入下载队列 (0)
                                </button>
                                <button class="btn btn-secondary btn-sm" onclick="ChannelsUserPage.exportAuthor('csv')" style="font-size:0.8rem;">导出 CSV</button>
                                <button class="btn btn-secondary btn-sm" onclick="ChannelsUserPage.exportAuthor('json')" style="font-size:0.8rem;">JSON</button>
                                <button class="btn btn-secondary btn-sm" onclick="ChannelsUserPage.exportAuthor('txt')" style="font-size:0.8rem;">TXT</button>
                            </div>
                        </div>


                        <!-- 视频作品网格 -->
                        <div id="channels-user-videos-grid" class="video-grid" style="display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: var(--spacing-md); margin-top: var(--spacing-md);">
                            <!-- 动态载入 -->
                        </div>

                        <!-- 空作品状态 -->
                        <div id="channels-user-videos-empty" class="empty-state" style="display: none; padding: 80px 24px; text-align: center;">
                            <div class="empty-state-icon" style="color: var(--text-muted); margin-bottom: 16px;">
                                <svg viewBox="0 0 24 24" fill="none" width="60" height="60" stroke="currentColor" stroke-width="1.5">
                                    <rect x="3" y="5" width="18" height="14" rx="2"/>
                                    <path d="M10 9l5 3-5 3V9z" fill="currentColor"/>
                                </svg>
                            </div>
                            <div class="empty-state-title" style="font-size: 1.1rem; font-weight: 600; color: var(--text-primary);">没有已解析的作品</div>
                            <div class="empty-state-desc" style="color: var(--text-muted); font-size: 0.9rem; margin-top: 4px;">
                                当前创作者还没有已解析的作品。请使用上方的批量导入工具粘贴其视频链接进行解析。
                            </div>
                        </div>
                    </div>
                </div>

                <!-- 创作者选择视图 (未提供 ID 时显示) -->
                <div id="channels-user-selector-section" style="display: none;">
                    <div class="page-header animate-fade-in">
                        <h2 class="page-title">作者主页</h2>
                        <p class="page-description">选择一个已收藏的视频号创作者，以查看其主页及作品列表。</p>
                    </div>

                    <div class="card animate-fade-in" style="margin-top: var(--spacing-lg);">
                        <div class="card-header" style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border-color); padding-bottom: var(--spacing-md); margin-bottom: var(--spacing-md);">
                            <h3 class="card-title" style="margin: 0; display: flex; align-items: center; gap: 8px;">
                                👥 已收藏创作者
                            </h3>
                            <button class="btn btn-secondary btn-sm" onclick="Router.navigate('channels_accounts')" style="font-size: 0.85rem; padding: 6px 12px; font-weight: 500;">
                                ➕ 管理创作者/添加新作者
                            </button>
                        </div>

                        <!-- 创作者选择列表 -->
                        <div id="selector-favorites-grid" class="card-grid" style="display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: var(--spacing-md); margin-top: var(--spacing-lg);">
                            <!-- 动态加载 -->
                        </div>

                        <!-- 空状态 -->
                        <div id="selector-favorites-empty" class="empty-state" style="display: none; padding: 60px 24px; text-align: center;">
                            <div class="empty-state-icon" style="color: var(--text-muted); margin-bottom: 16px;">
                                <svg viewBox="0 0 24 24" fill="none" width="60" height="60" stroke="currentColor" stroke-width="1.5">
                                    <path d="M17 21V19C17 16.79 15.21 15 13 15H5C2.79 15 1 16.79 1 19V21"/>
                                    <circle cx="9" cy="7" r="4"/>
                                </svg>
                            </div>
                            <div class="empty-state-title" style="font-size: 1.1rem; font-weight: 600; color: var(--text-primary);">暂无收藏的作者</div>
                            <div class="empty-state-desc" style="color: var(--text-muted); font-size: 0.9rem; margin-top: 4px;">请先去“视频号管理”页面解析并添加创作者。</div>
                            <button class="btn btn-primary" onclick="Router.navigate('channels_accounts')" style="margin-top: 16px;">
                                进入视频号管理
                            </button>
                        </div>
                    </div>
                </div>
            </div>
        `;
    },

    destroy() {
        this.username = '';
        this.authorInfo = null;
        this.videos = [];
        this.history = [];
        this.selectedIds.clear();
        this.isDownloadingBatch = false;
        this.isBatchDownloadingCanceled = false;
    },

    async onShow() {
        await this.init();
    },

    async init() {
        const hash = window.location.hash;
        const queryString = hash.includes('?') ? hash.split('?')[1] : '';
        const urlParams = new URLSearchParams(queryString || window.location.search);
        const username = urlParams.get('username');

        const profileSection = document.getElementById('channels-user-profile-section');
        const selectorSection = document.getElementById('channels-user-selector-section');

        if (!username) {
            if (profileSection) profileSection.style.display = 'none';
            if (selectorSection) selectorSection.style.display = 'block';
            await this.loadSelectorFavorites();
            return;
        }

        if (profileSection) profileSection.style.display = 'block';
        if (selectorSection) selectorSection.style.display = 'none';

        this.username = username;
        this.selectedIds.clear();
        this.isDownloadingBatch = false;
        this.isBatchDownloadingCanceled = false;
        await this.loadAuthorDetails();
        await this.loadHistory();
        await this.loadAuthorVideos();
    },

    async loadAuthorDetails() {
        try {
            // 从收藏列表中获取该作者的头像和昵称
            const favs = await API.channels.getFavorites();
            const author = favs.find(f => f.username === this.username);

            if (author) {
                this.authorInfo = author;
            } else {
                // 如果未在收藏中，可能是临时查看
                this.authorInfo = {
                    username: this.username,
                    nickname: '未收藏作者',
                    head_img_url: ''
                };
            }

            // 渲染头部信息
            const avatarEl = document.getElementById('channels-user-avatar');
            const nicknameEl = document.getElementById('channels-user-nickname');
            const idEl = document.getElementById('channels-user-id-text');
            const favBtn = document.getElementById('btn-user-fav-toggle');

            if (avatarEl && this.authorInfo.head_img_url) {
                avatarEl.src = this.authorInfo.head_img_url;
            }
            if (nicknameEl) {
                nicknameEl.textContent = this.authorInfo.nickname;
            }
            if (idEl) {
                idEl.textContent = `ID: ${this.username}`;
            }
            if (favBtn) {
                const isFav = favs.some(f => f.username === this.username);
                favBtn.textContent = isFav ? '🗑️ 删除作者' : '➕ 收藏作者';
                favBtn.className = isFav ? 'btn btn-danger' : 'btn btn-primary';
            }
        } catch (err) {
            console.error('加载作者详情失败:', err);
        }
    },

    async toggleFavoriteStatus() {
        if (!this.authorInfo) return;
        try {
            const favs = await API.channels.getFavorites();
            const isFav = favs.some(f => f.username === this.username);

            if (isFav) {
                Modal.open({
                    title: '删除作者确认',
                    content: `<p style="color: var(--text-secondary)">您确定要删除创作者“${this.esc(this.authorInfo.nickname)}”吗？<br><span style="font-size:0.8rem;color:var(--text-muted);display:block;margin-top:6px;">注意：确认后将删除该作者及其所有已同步的本地作品数据。</span></p>`,
                    footer: `
                        <button class="btn btn-secondary" onclick="Modal.close()">取消</button>
                        <button class="btn btn-danger" id="confirm-user-delete-btn" style="font-weight: 500;">确认删除</button>
                    `
                });
                const confirmBtn = document.getElementById('confirm-user-delete-btn');
                if (confirmBtn) {
                    confirmBtn.onclick = async () => {
                        Modal.close();
                        try {
                            await API.channels.removeFavorite(this.username);
                            Toast.success('删除作者成功');
                            Router.navigate('channels_accounts');
                        } catch (err) {
                            Toast.error('删除作者失败: ' + err.message);
                        }
                    };
                }
            } else {
                await API.channels.addFavorite(this.authorInfo);
                Toast.success('收藏作者成功！');
                await this.loadAuthorDetails();
            }
        } catch (err) {
            Toast.error('操作失败: ' + err.message);
        }
    },

    async loadHistory() {
        try {
            const [hist, dlRes] = await Promise.all([
                API.channels.getHistory(),
                API.channels.getDownloadedIds().catch(() => ({ by_id: {} })),
            ]);
            this.history = hist || [];
            this.downloadedById = (dlRes && dlRes.by_id) || {};
        } catch (e) {
            console.error('加载视频号历史失败:', e);
        }
    },

    onFilterChange() {
        this.filterQuery = (document.getElementById('user-filter-q')?.value || '').trim().toLowerCase();
        this.filterType = document.getElementById('user-filter-type')?.value || 'all';
        this.filterStatus = document.getElementById('user-filter-status')?.value || 'all';
        this.sortBy = document.getElementById('user-sort-by')?.value || 'newest';
        this.renderVideos();
    },

    _isVideoDownloaded(video) {
        if (this.downloadedById && video.id && this.downloadedById[video.id]) {
            return { downloaded: true, path: this.downloadedById[video.id] };
        }
        const hit = this.history.find(h => {
            if (h.work_id && video.id && h.work_id === video.id) return true;
            return h.title === (video.description || video.id) ||
                   (h.path && video.description && h.path.includes(video.description));
        });
        return { downloaded: !!hit, path: hit ? hit.path : '' };
    },

    _getFilteredVideos() {
        let list = this.videos.slice();
        if (this.filterQuery) {
            list = list.filter(v => `${v.description || ''} ${v.id || ''}`.toLowerCase().includes(this.filterQuery));
        }
        if (this.filterType !== 'all') {
            list = list.filter(v => (v.media_type || 'video') === this.filterType);
        }
        if (this.filterStatus !== 'all') {
            list = list.filter(v => {
                const isDl = this._isVideoDownloaded(v).downloaded;
                return this.filterStatus === 'downloaded' ? isDl : !isDl;
            });
        }
        if (this.sortBy === 'likes') {
            list.sort((a, b) => Number(b.like_count || 0) - Number(a.like_count || 0));
        } else if (this.sortBy === 'duration') {
            list.sort((a, b) => Number(b.duration_ms || 0) - Number(a.duration_ms || 0));
        } else {
            list.sort((a, b) => Number(b.createtime || 0) - Number(a.createtime || 0));
        }
        return list;
    },

    selectUndownloaded() {
        this.selectedIds.clear();
        this._getFilteredVideos().forEach(v => {
            if (!this._isVideoDownloaded(v).downloaded) {
                this.selectedIds.add(v.id);
            }
        });
        this.renderVideos();
    },

    async exportAuthor(format) {
        const ids = this.selectedIds.size > 0 ? Array.from(this.selectedIds) : [];
        try {
            await API.channels.exportData({
                scope: 'author',
                username: this.username,
                format,
                ids,
            });
            Toast.success(`已导出作者作品 (${format.toUpperCase()})`);
        } catch (err) {
            Toast.error('导出失败: ' + err.message);
        }
    },

    async loadAuthorVideos() {
        const grid = document.getElementById('channels-user-videos-grid');
        const empty = document.getElementById('channels-user-videos-empty');
        if (!grid || !empty) return;

        grid.innerHTML = '<div class="spinner" style="grid-column: 1/-1; margin: 40px auto;"></div>';
        empty.style.display = 'none';

        try {
            const vids = await API.channels.getAuthorVideos(this.username);
            // 按照发布时间降序排列
            this.videos = (vids || []).sort((a, b) => Number(b.createtime || 0) - Number(a.createtime || 0));
            this.renderVideos();
        } catch (err) {
            grid.innerHTML = '';
            empty.style.display = 'block';
            empty.querySelector('.empty-state-title').textContent = '加载作品列表失败';
            empty.querySelector('.empty-state-desc').textContent = err.message || '网络通讯异常';
        }
    },

    async loadSelectorFavorites() {
        const grid = document.getElementById('selector-favorites-grid');
        const empty = document.getElementById('selector-favorites-empty');
        if (!grid || !empty) return;

        grid.innerHTML = '<div class="spinner" style="grid-column: 1/-1; margin: 40px auto;"></div>';
        empty.style.display = 'none';

        try {
            const favs = await API.channels.getFavorites();
            if (!favs || favs.length === 0) {
                grid.style.display = 'none';
                empty.style.display = 'block';
                return;
            }

            empty.style.display = 'none';
            grid.style.display = 'grid';

            const defaultAvatar = "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%23888'><path d='M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4zm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z'/></svg>";

            grid.innerHTML = favs.map(fav => {
                return `
                    <div class="favorite-card card" 
                         style="display: flex; gap: var(--spacing-sm); align-items: center; padding: var(--spacing-md); cursor: pointer; transition: transform 0.2s, border-color 0.2s, box-shadow 0.2s; border-radius: 12px; border: 1.5px solid var(--border-color); background: var(--bg-card);"
                         onmouseenter="this.style.transform='translateY(-4px)'; this.style.borderColor='var(--primary)'; this.style.boxShadow='var(--shadow-md)';"
                         onmouseleave="this.style.transform=''; this.style.borderColor='var(--border-color)'; this.style.boxShadow='';"
                         onclick="Router.navigate('channels_user?username=${this.esc(fav.username)}')">
                        <img src="${this.esc(fav.head_img_url)}" alt="${this.esc(fav.nickname)}" 
                             style="width: 52px; height: 52px; border-radius: 50%; object-fit: cover; border: 1.5px solid rgba(0,0,0,0.05);" 
                             onerror="this.src='${defaultAvatar}'">
                        <div style="flex: 1; overflow: hidden;">
                            <h4 style="margin: 0; font-size: 1.05rem; font-weight: 600; color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${this.esc(fav.nickname)}</h4>
                            <p style="margin: 4px 0 0 0; font-family: monospace; font-size: 0.75rem; color: var(--text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" title="${this.esc(fav.username)}">ID: ${this.esc(fav.username)}</p>
                        </div>
                    </div>
                `;
            }).join('');
        } catch (err) {
            console.error('加载选择列表失败:', err);
            grid.innerHTML = `<div style="grid-column: 1/-1; text-align: center; color: var(--error); padding: var(--spacing-xl);">加载收藏作者列表失败: ${err.message}</div>`;
        }
    },

    renderVideos() {
        const grid = document.getElementById('channels-user-videos-grid');
        const empty = document.getElementById('channels-user-videos-empty');
        const defaultCover = "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%23ddd'><path d='M21 3H3c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h18c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zM5 17l3.5-4.5 2.5 3.01L14.5 11l4.5 6H5z'/></svg>";

        if (!grid || !empty) return;

        grid.innerHTML = '';

        const filtered = this._getFilteredVideos();
        if (filtered.length === 0) {
            grid.style.display = 'none';
            empty.style.display = 'block';
            this.updateBatchButtonState();
            return;
        }

        grid.style.display = 'grid';
        empty.style.display = 'none';

        grid.innerHTML = filtered.map(video => {
            const isChecked = this.selectedIds.has(video.id);
            const pubDate = this.formatDate(video.createtime);
            const dlState = this._isVideoDownloaded(video);
            const isDownloaded = dlState.downloaded;
            const dlPath = dlState.path;
            const isPic = video.media_type === 'picture';
            const durSec = Math.floor(Number(video.duration_ms || 0) / 1000);
            const durLabel = durSec > 0 ? `${Math.floor(durSec / 60)}:${String(durSec % 60).padStart(2, '0')}` : '';

            return `
                <div class="video-card card" 
                     style="display: flex; flex-direction: column; justify-content: space-between; border-radius: 12px; overflow: hidden; background: var(--bg-card); transition: transform 0.2s, box-shadow 0.2s; border: 1.5px solid ${isChecked ? 'var(--primary)' : 'var(--border-color)'}; cursor: pointer; position: relative;"
                     onmouseenter="this.style.transform='translateY(-4px)'; this.style.boxShadow='var(--shadow-md)';"
                     onmouseleave="this.style.transform=''; this.style.boxShadow='';"
                     onclick="ChannelsUserPage.handleCardClick(event, '${this.esc(video.id)}')"
                     >
                    
                    <!-- 卡片顶部 cover 图案及选择框 -->
                    <div style="position: relative; padding-top: 56.25%; background: rgba(0,0,0,0.05); overflow: hidden;">
                        <img src="${this.esc(video.cover_url)}" alt="${this.esc(video.description)}" 
                             style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; object-fit: cover;"
                             onerror="this.src='${defaultCover}';">
                        
                        <!-- 选取复选框 -->
                        <div style="position: absolute; top: 10px; left: 10px; z-index: 5;" onclick="event.stopPropagation()">
                            <input type="checkbox" class="video-item-checkbox" data-id="${this.esc(video.id)}" 
                                   ${isChecked ? 'checked' : ''} 
                                   onchange="ChannelsUserPage.toggleSelectVideo('${this.esc(video.id)}', this.checked)"
                                   style="width: 20px; height: 20px; cursor: pointer; filter: drop-shadow(0 2px 4px rgba(0,0,0,0.3));">
                        </div>

                        <div style="position:absolute;top:10px;right:10px;z-index:5;display:flex;gap:4px;">
                            <span class="ch-overlay-pill ${isPic ? 'pic' : ''}">${isPic ? '图文' : '视频'}</span>
                            ${isDownloaded ? `<span class="ch-overlay-pill ok">已下载</span>` : ''}
                        </div>

                        <div style="position:absolute;bottom:8px;left:8px;z-index:5;display:flex;gap:4px;">
                            ${durLabel ? `<span class="ch-overlay-pill">⏱ ${durLabel}</span>` : ''}
                            ${video.resolution ? `<span class="ch-overlay-pill">${this.esc(video.resolution)}</span>` : ''}
                        </div>
 
                        <!-- 播放角标 (如果已下载且有本地路径) -->
                        ${isDownloaded && dlPath ? `
                            <div class="action-btn" onclick="event.stopPropagation(); ChannelsUserPage.playLocalVideo(${JSON.stringify(dlPath).replace(/"/g, '&quot;')})" 
                                 style="position: absolute; top: calc(50% - 22px); left: calc(50% - 22px); width: 44px; height: 44px; background: rgba(7,193,96,0.9); border-radius: 50%; display: flex; align-items: center; justify-content: center; color: white; cursor: pointer; box-shadow: 0 4px 10px rgba(0,0,0,0.3); transition: transform 0.2s;"
                                 onmouseenter="this.style.transform='scale(1.1)';" onmouseleave="this.style.transform='scale(1)';">
                                <svg viewBox="0 0 24 24" fill="currentColor" width="24" height="24">
                                    <path d="M8 5v14l11-7z"/>
                                </svg>
                            </div>
                        ` : ''}
                    </div>

                    <!-- 视频文字部分 -->
                    <div style="padding: var(--spacing-md); display: flex; flex-direction: column; flex: 1; justify-content: space-between;">
                        <div>
                            <h3 style="font-size: 0.95rem; font-weight: 600; margin: 0 0 6px 0; color: var(--text-primary); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.4;" title="${this.esc(video.description || '无标题')}">
                                ${this.esc(video.description || '无标题')}
                            </h3>
                            <div style="font-size: 0.75rem; color: var(--text-muted); margin-bottom: 6px;">
                                📅 ${pubDate}
                            </div>
                            <div class="ch-meta-stats">
                                ${video.like_count ? `<span>👍 ${video.like_count}</span>` : ''}
                                ${video.comment_count ? `<span>💬 ${video.comment_count}</span>` : ''}
                                ${video.fav_count ? `<span>❤️ ${video.fav_count}</span>` : ''}
                            </div>
                        </div>

                        <!-- 底部动作条 -->
                        <div style="display: flex; gap: var(--spacing-xs); margin-top: auto; border-top: 1px solid rgba(0,0,0,0.05); padding-top: var(--spacing-sm);" onclick="event.stopPropagation()">
                            ${isDownloaded && dlPath ? `
                                <button class="btn btn-secondary btn-sm" onclick="ChannelsUserPage.openLocalParent(${JSON.stringify(dlPath).replace(/"/g, '&quot;')})" style="flex: 1; font-size: 0.8rem; padding: 6px; border-radius: 6px;">
                                    📂 定位文件夹
                                </button>
                            ` : `
                                <button class="btn btn-primary btn-sm" onclick="ChannelsUserPage.downloadSingleVideo('${this.esc(video.id)}')" style="flex: 1; font-size: 0.8rem; padding: 6px; border-radius: 6px; font-weight: 500;">
                                    📥 立即下载
                                </button>
                            `}
                            <button class="btn btn-secondary btn-sm" onclick="ChannelsUserPage.copyVideoUrl('${this.esc(video.id)}')" style="font-size: 0.8rem; padding: 6px; border-radius: 6px;" title="复制直链">
                                🔗 复制链接
                            </button>
                        </div>
                    </div>
                </div>
            `;
        }).join('');

        this.updateBatchButtonState();
    },

    handleCardClick(event, videoId) {
        if (event.target.closest('input[type="checkbox"]') || event.target.closest('button') || event.target.closest('.action-btn')) {
            return;
        }
        const checkbox = event.currentTarget.querySelector('.video-item-checkbox');
        if (checkbox) {
            checkbox.checked = !checkbox.checked;
            this.toggleSelectVideo(videoId, checkbox.checked);
        }
    },

    toggleSelectVideo(videoId, isChecked) {
        if (isChecked) {
            this.selectedIds.add(videoId);
        } else {
            this.selectedIds.delete(videoId);
        }
        this.updateBatchButtonState();
    },

    toggleSelectAll(checkbox) {
        const isChecked = checkbox.checked;
        const boxes = document.querySelectorAll('.video-item-checkbox');
        
        boxes.forEach(box => {
            box.checked = isChecked;
            const id = box.getAttribute('data-id');
            if (isChecked) {
                this.selectedIds.add(id);
            } else {
                this.selectedIds.delete(id);
            }
        });

        this.videos.forEach(video => {
            const isSel = this.selectedIds.has(video.id);
            const el = document.querySelector(`.video-item-checkbox[data-id="${video.id}"]`);
            if (el) {
                const card = el.closest('.video-card');
                if (card) {
                    card.style.borderColor = isSel ? 'var(--primary)' : 'var(--border-color)';
                }
            }
        });

        this.updateBatchButtonState();
    },

    updateBatchButtonState() {
        const btn = document.getElementById('btn-batch-download');
        const summary = document.getElementById('selected-summary-text');
        const checkAll = document.getElementById('check-all-videos');

        if (summary) {
            summary.textContent = `已选 ${this.selectedIds.size} / ${this.videos.length} 个视频`;
        }

        if (btn) {
            btn.disabled = this.selectedIds.size === 0;
            btn.textContent = `📥 加入下载队列 (${this.selectedIds.size})`;
        }

        if (checkAll) {
            checkAll.checked = this.videos.length > 0 && this.selectedIds.size === this.videos.length;
        }
    },

    async downloadSelected() {
        if (this.selectedIds.size === 0 || this.isDownloadingBatch) return;

        const selectedList = this.videos.filter(v => this.selectedIds.has(v.id));
        const chosenQuality = document.getElementById('user-quality-select')?.value || 'default';
        const forceRedownload = document.getElementById('user-force-redownload')?.checked === true;
        await LinkWorkspace.preferenceWrite;
        const useFolders = LinkWorkspace.savedPreferences?.media_use_folders === true;
        const authorName = this.authorInfo ? (this.authorInfo.nickname || this.authorInfo.username || '') : '';

        const items = selectedList.map(video => ({
            work_id: video.id || '',
            url: video.video_url || video.video_url_h265 || video.video_url_h264 || '',
            video_url: video.video_url || '',
            video_url_h264: video.video_url_h264 || '',
            video_url_h265: video.video_url_h265 || '',
            description: video.description || '',
            createtime: String(video.createtime || ''),
            decrypt_key: video.decode_key || '',
            author: authorName,
            type: video.media_type === 'picture' ? 'picture' : '',
            files: video.media_type === 'picture' ? (video.files || []) : undefined,
            bgm_url: video.bgm_url || '',
            cover_url: video.cover_url || '',
            duration: Number(video.duration_ms || 0),
            resolution: video.resolution || '',
            quality: chosenQuality,
            use_folders: useFolders,
            force: forceRedownload,
        }));

        try {
            const res = await API.channels.enqueueQueue(items, forceRedownload);
            Toast.success(`已加入后台并发队列：新增 ${res.added || 0} 个任务（跳过重复 ${res.dedup_skipped || 0} 个）`);
            this.selectedIds.clear();
            this.renderVideos();
            Modal.open({
                title: '📥 任务已入后台下载队列',
                content: `<p style="color:var(--text-secondary);line-height:1.6;">已将 <strong>${res.added || 0}</strong> 个作品加入持久化下载队列（支持断点续传、暂停恢复与失败自动重试），切换页面不会中断下载。</p>`,
                footer: `
                    <button class="btn btn-secondary" onclick="Modal.close()">留在当前页</button>
                    <button class="btn btn-primary" onclick="Modal.close(); Router.navigate('channels_hub?tab=queue')">前往查看队列进度 ➔</button>
                `,
            });
        } catch (err) {
            Toast.error('加入队列失败: ' + err.message);
        }
    },

    cancelBatchDownloading() {
        this.isBatchDownloadingCanceled = true;
        const cancelBtn = document.getElementById('btn-batch-cancel');
        if (cancelBtn) {
            cancelBtn.disabled = true;
            cancelBtn.textContent = '正在中止...';
        }
    },
    async downloadSingleVideo(videoId) {
        const video = this.videos.find(v => v.id === videoId);
        if (!video) return;

        const rawUrl = this.getRawVideoUrl(video.video_url || video.video_url_h265 || video.video_url_h264);
        const h265Url = video.video_url_h265 || "";
        const h264Url = video.video_url_h264 || "";
        const defaultUrl = video.video_url || "";
        const hasVideoUrl = Boolean(rawUrl || h265Url || h264Url || defaultUrl);
        const hasPictureFiles = Array.isArray(video.files) && video.files.length > 0;

        if (video.media_type === 'picture' || (!hasVideoUrl && hasPictureFiles)) {
            if (!hasPictureFiles) {
                Toast.warning('该图文作品暂无可下载图片资源');
                return;
            }
            if (typeof LinkWorkspace !== 'undefined' && LinkWorkspace.preferenceWrite) {
                await LinkWorkspace.preferenceWrite;
            }
            const useFolders = typeof LinkWorkspace !== 'undefined' && LinkWorkspace.savedPreferences?.media_use_folders === true;
            const authorName = this.authorInfo ? (this.authorInfo.nickname || this.authorInfo.username || '') : '';
            const payload = {
                work_id: video.id || '',
                type: 'picture',
                files: video.files || [],
                bgm_url: video.bgm_url || '',
                description: video.description || '',
                createtime: String(video.createtime || ''),
                author: authorName,
                cover_url: video.cover_url || '',
                use_folders: useFolders,
                force: false,
            };
            try {
                const res = await API.channels.enqueueQueue([payload], false);
                Toast.success(`图文已加入后台队列（新增 ${res.added || 0}，去重跳过 ${res.dedup_skipped || 0}）`);
                await this.loadHistory();
                this.renderVideos();
            } catch (err) {
                Toast.error('加入图文下载队列失败: ' + err.message);
            }
            return;
        }

        if (!hasVideoUrl) {
            Toast.warning('该作品暂无可下载链接');
            return;
        }

        Modal.open({
            title: '📥 选择下载画质',
            content: `
                <div style="padding: 10px 0; text-align: center;">
                    <p style="font-size: 0.95rem; color: var(--text-secondary); margin-bottom: 20px; line-height: 1.5; text-align: left;">
                        正在准备下载视频：<br><strong style="color: var(--text-primary); font-size: 1rem;">${this.esc(video.description || '无描述')}</strong>
                    </p>
                    <div style="display: flex; flex-direction: column; gap: 10px; max-width: 320px; margin: 0 auto;">
                        ${rawUrl ? `<button class="btn btn-primary" id="qs-raw" style="padding: 10px; font-weight: 500; font-size: 0.9rem;">原始无压缩原画 (最高画质)</button>` : ''}
                        ${h265Url ? `<button class="btn btn-secondary" id="qs-h265" style="padding: 10px; font-weight: 500; font-size: 0.9rem;">H265 (HEVC) 极高画质</button>` : ''}
                        ${h264Url ? `<button class="btn btn-secondary" id="qs-h264" style="padding: 10px; font-weight: 500; font-size: 0.9rem;">H264 (AVC) 标准兼容画质</button>` : ''}
                        ${defaultUrl ? `<button class="btn btn-secondary" id="qs-default" style="padding: 10px; font-weight: 500; font-size: 0.9rem;">默认最佳画质 (推荐)</button>` : ''}
                    </div>
                </div>
            `,
            footer: `
                <button class="btn btn-secondary" onclick="Modal.close()" style="font-weight: 500;">取消</button>
            `
        });

        document.getElementById('qs-raw')?.addEventListener('click', () => {
            this.submitSingleDownload(video, rawUrl);
        });
        document.getElementById('qs-h265')?.addEventListener('click', () => {
            this.submitSingleDownload(video, h265Url);
        });
        document.getElementById('qs-h264')?.addEventListener('click', () => {
            this.submitSingleDownload(video, h264Url);
        });
        document.getElementById('qs-default')?.addEventListener('click', () => {
            this.submitSingleDownload(video, defaultUrl);
        });
    },
    submitSingleDownload(video, downloadUrl) {
        App.downloadChannelsVideo(downloadUrl, video.description, video.createtime, video.decode_key, async () => {
            await this.loadHistory();
            this.renderVideos();
        }, {author:this.authorInfo?.nickname||'',work_id:video.id||''});
    },

    async playLocalVideo(path) {
        try {
            await API.articles.openFile(path);
            Toast.success('已拉起本地播放器播放视频');
        } catch (e) {
            Toast.error('拉起视频文件失败');
        }
    },

    async openLocalParent(path) {
        try {
            await API.articles.openParent(path);
            Toast.success('已在文件夹中定位视频文件');
        } catch (e) {
            Toast.error('定位文件夹失败');
        }
    },

    async openFolder() {
        try {
            await API.channels.openFolder();
            Toast.success('下载目录已打开');
        } catch (e) {
            Toast.error('打开下载目录失败');
        }
    },

    async copyVideoUrl(videoId) {
        const video = this.videos.find(v => v.id === videoId);
        if (!video) return;

        let downloadUrl = video.video_url || video.video_url_h264 || video.video_url_h265 || '';
        if (video.media_type === 'picture' || !downloadUrl) {
            downloadUrl = (Array.isArray(video.files) && video.files.length ? video.files.join('\n') : '') || video.cover_url || '';
        }
        if (!downloadUrl) {
            Toast.warning('暂无可复制的作品链接');
            return;
        }

        try {
            await navigator.clipboard.writeText(downloadUrl);
            Toast.success(video.media_type === 'picture' ? '图片直链已复制到剪贴板！' : '视频直链已成功复制到剪贴板！');
        } catch (e) {
            Toast.warning('复制链接失败，请手动选择复制');
        }
    },

    getRawVideoUrl(url) {
        if (!url) return "";
        try {
            const u = new URL(url);
            u.searchParams.delete("X-snsvideoflag");
            return u.toString();
        } catch (e) {
            return url.replace(/([?&])X-snsvideoflag=[^&]*(&|$)/, (m, p1, p2) => p1 === '?' && p2 ? '?' : '');
        }
    },

    formatDate(timestamp) {
        if (!timestamp) return '未知时间';
        try {
            const d = new Date(parseInt(timestamp) * 1000);
            const pad = (n) => String(n).padStart(2, '0');
            return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
        } catch (e) {
            return '时间格式错误';
        }
    },

    esc(s) {
        if (!s) return "";
        const div = document.createElement("div");
        div.textContent = s;
        return div.innerHTML;
    }
};
